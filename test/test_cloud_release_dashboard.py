"""``release_dashboard.signed_wheel``: the signed prebuilt dashboard a release launch passes.

A packaged install's cloud crew clones its release tag and would build the dashboard
on the instance. The release's pure wheel already carries that build, so the launcher
reads the release's per-version manifest from the default CDN, validates it with the
REAL ``wheel_engine.parse_and_validate_manifest`` and requires
``feed_trust.verify_manifest_signature``, and only then answers the wheel's URL and
SHA-256. Every failure answers ``("", "")`` and the instance builds as before.

No test reaches the network: the fetch seam (``release_dashboard._fetch_manifest``) is
fenced suite-wide (``conftest_resets._no_release_feed_network``) and stubbed here;
the signature check is stubbed because no test holds the release key.
"""

from __future__ import annotations

import json
import logging
import urllib.error

import pytest

from kiro_crew.cloud import ec2, release_dashboard
from kiro_crew.platform import feed_trust, update_layout, wheel_engine

_BASE = "https://download.crew.kiro.dev"
_SHA = "0e6b825acedf473f49f4b7f4112d25198bcbe4d8f9c630430ea943675442d125"


def _manifest(version: str = "0.14.2", **overrides: str) -> dict[str, str]:
    doc = {
        "algorithm": "RSASSA_PKCS1_V1_5_SHA_256",
        "channel": "stable",
        "key_id": wheel_engine.CLI_MANIFEST_KEY_ID,
        "pub_date": "2026-12-04T20:53:59Z",
        "python_requires": ">=3.12",
        "schema": "kirocrew-cli-artifact-manifest-v1",
        "sha256": _SHA,
        "signature": "bm90LWEtcmVhbC1zaWduYXR1cmU=",
        "version": version,
        "wheel_url": f"{_BASE}/cli/stable/{version}/kirocrew-{version}-py3-none-any.whl",
    }
    doc.update(overrides)
    return doc


@pytest.fixture
def release(monkeypatch):
    """A stable 0.14.2 build on the default CDN whose manifest fetch and signature pass."""
    monkeypatch.setattr(release_dashboard, "__version__", "0.14.2")
    monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
    fetched: list[str] = []
    state = {"raw": json.dumps(_manifest()).encode()}

    def fetch(url: str, timeout: float) -> bytes:
        fetched.append(url)
        return state["raw"]

    monkeypatch.setattr(release_dashboard, "_fetch_manifest", fetch)
    monkeypatch.setattr(feed_trust, "verify_manifest_signature", lambda manifest: True)
    return state, fetched


def test_a_signed_manifest_answers_its_wheel_and_digest(release) -> None:
    _, fetched = release

    assert release_dashboard.signed_wheel(1.0) == (
        f"{_BASE}/cli/stable/0.14.2/kirocrew-0.14.2-py3-none-any.whl",
        _SHA,
    )
    assert fetched == [f"{_BASE}/cli/stable/0.14.2/cli-manifest.json"]


def test_the_signature_is_checked_over_the_fetched_manifest(release, monkeypatch) -> None:
    seen: list[dict] = []
    monkeypatch.setattr(
        feed_trust, "verify_manifest_signature", lambda manifest: seen.append(manifest) or True
    )

    release_dashboard.signed_wheel(1.0)

    assert seen == [_manifest()]


def test_the_default_base_is_the_cdn_the_template_admits(monkeypatch) -> None:
    monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)
    text = ec2.load_template()
    assert update_layout.cdn_bases()[1] == release_dashboard._DEFAULT_ARTIFACT_BASE
    assert release_dashboard._DEFAULT_ARTIFACT_BASE.replace(".", "\\\\.") in text


def _bad_signature(state, monkeypatch) -> None:
    monkeypatch.setattr(feed_trust, "verify_manifest_signature", lambda manifest: False)


def _other_version(state, monkeypatch) -> None:
    state["raw"] = json.dumps(_manifest("0.14.3")).encode()


def _foreign_wheel_url(state, monkeypatch) -> None:
    state["raw"] = json.dumps(
        _manifest(wheel_url="https://example.com/kirocrew-0.14.2-py3-none-any.whl")
    ).encode()


def _not_json(state, monkeypatch) -> None:
    state["raw"] = b"<html>not a manifest</html>"


def _too_deeply_nested(state, monkeypatch) -> None:
    state["raw"] = b"[" * 60_000


def _http_404(state, monkeypatch) -> None:
    def fetch(url: str, timeout: float) -> bytes:
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(release_dashboard, "_fetch_manifest", fetch)


def _timeout(state, monkeypatch) -> None:
    def fetch(url: str, timeout: float) -> bytes:
        raise TimeoutError("timed out")

    monkeypatch.setattr(release_dashboard, "_fetch_manifest", fetch)


def _nightly(state, monkeypatch) -> None:
    monkeypatch.setattr(release_dashboard, "__version__", "0.15.0.dev20261201")


def _cdn_override(state, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_CDN_BASE", "https://mirror.example.com")


def _unsafe_cdn_base(state, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_CDN_BASE", "https://x.example.com/$(id)")


def _version_outside_the_grammar(state, monkeypatch) -> None:
    monkeypatch.setattr(release_dashboard, "__version__", "0.14.2/../x")


@pytest.mark.parametrize(
    "arrange",
    [
        _bad_signature,
        _other_version,
        _foreign_wheel_url,
        _not_json,
        _too_deeply_nested,
        _http_404,
        _timeout,
        _nightly,
        _cdn_override,
        _unsafe_cdn_base,
        _version_outside_the_grammar,
    ],
)
def test_any_failure_builds_on_the_instance(release, monkeypatch, caplog, arrange) -> None:
    state, _ = release
    arrange(state, monkeypatch)

    with caplog.at_level(logging.WARNING, logger=release_dashboard.logger.name):
        assert release_dashboard.signed_wheel(1.0) == ("", "")


@pytest.mark.parametrize(
    "arrange", [_bad_signature, _other_version, _http_404, _timeout, _cdn_override]
)
def test_a_failure_says_why_in_one_warning(release, monkeypatch, caplog, arrange) -> None:
    state, _ = release
    arrange(state, monkeypatch)

    with caplog.at_level(logging.WARNING, logger=release_dashboard.logger.name):
        release_dashboard.signed_wheel(1.0)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "dashboard" in warnings[0].getMessage()


def test_a_nightly_never_fetches(release, monkeypatch) -> None:
    monkeypatch.setattr(release_dashboard, "__version__", "0.15.0.dev20261201")
    monkeypatch.setattr(
        release_dashboard,
        "_fetch_manifest",
        lambda url, timeout: pytest.fail("a nightly has no manifest"),
    )

    assert release_dashboard.signed_wheel(1.0) == ("", "")


def test_the_suite_fence_answers_no_dashboard(monkeypatch) -> None:
    """With the seam unstubbed, the conftest fence refuses and the lookup absorbs it."""
    monkeypatch.setattr(release_dashboard, "__version__", "0.14.2")
    monkeypatch.delenv("KIROCREW_CDN_BASE", raising=False)

    assert release_dashboard.signed_wheel(1.0) == ("", "")
