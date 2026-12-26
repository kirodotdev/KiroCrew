"""The release's signed prebuilt dashboard, for a cloud crew a packaged install launches.

A packaged install has no checkout, so its cloud crew clones the release tag its own
version names (``ec2.resolve_public_ref``) and would build the dashboard on the
instance. The release's own pure wheel already carries that build, so
:func:`signed_wheel` reads the release's per-version manifest from the default CDN,
validates it and verifies its signature against the pinned release key, and only
then answers the wheel's URL and SHA-256 for ``ec2.deploy`` to pass to the bootstrap.
Any failure answers ``("", "")`` and the instance builds the dashboard as before.
"""

from __future__ import annotations

import http.client
import json
import logging
import urllib.request

from kiro_crew import __version__, release_channel

logger = logging.getLogger(__name__)

#: The project CDN's artifact base with no ``KIROCREW_CDN_BASE`` override
#: (``update_layout.cdn_bases``). Only a wheel URL under it can pass the
#: template's ``DashboardWheelUrl`` AllowedPattern, so a launch whose CDN is
#: overridden never offers one (``test_cloud_release_dashboard.py`` pins both).
_DEFAULT_ARTIFACT_BASE = "https://download.crew.kiro.dev"
#: One byte past ``wheel_engine``'s manifest ceiling: a longer answer is refused
#: by ``parse_and_validate_manifest`` without being read whole.
_MANIFEST_READ_CAP = 65_536 + 1
_USER_AGENT = "kirocrew-cloud-launch/1"


def _fetch_manifest(url: str, timeout: float) -> bytes:
    """GET one release manifest from the project CDN: the network seam tests stub.

    Reads at most ``_MANIFEST_READ_CAP`` bytes, each read bounded by *timeout*.
    """
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected -- the URL is the default https CDN base plus a release-grammar version
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return bytes(response.read(_MANIFEST_READ_CAP))


def signed_wheel(timeout: float) -> tuple[str, str]:
    """``(wheel_url, sha256)`` of this release's pure wheel, or ``("", "")``.

    The pair comes from the release's per-version manifest on the default CDN,
    structurally validated and signature-verified against the pinned release key
    before anything is returned, so the bootstrap can trust the SHA-256 it checks
    the wheel against. A nightly publishes no per-version manifest and answers
    ``("", "")`` at once. A ``KIROCREW_CDN_BASE`` override, a version outside the
    release grammar, a missing or invalid manifest, a signature that does not
    verify (no trusted openssl included) and a version mismatch each log one
    WARNING and answer ``("", "")``. Never raises.
    """
    # Imported on first use: wheel_engine pulls in the update and governance
    # modules, which only a release launch needs.
    from kiro_crew.platform import feed_trust, update_layout, wheel_engine

    version = __version__
    channel = release_channel.channel(version)
    if channel == "nightly":
        return "", ""
    _, artifact_base = update_layout.cdn_bases()
    if artifact_base != _DEFAULT_ARTIFACT_BASE:
        logger.warning("CDN base overridden; the instance will build the dashboard")
        return "", ""
    url = f"{artifact_base}/cli/{channel}/{version}/cli-manifest.json"
    try:
        wheel_engine.check_release_version(version)
        raw = _fetch_manifest(url, timeout)
        payload, _, _ = wheel_engine.parse_and_validate_manifest(
            raw, channel=channel, artifact_base=artifact_base
        )
        if payload["version"] != version:
            raise wheel_engine.WheelUpdateError(f"manifest names version {payload['version']!r}")
        if not feed_trust.verify_manifest_signature(json.loads(raw)):
            raise wheel_engine.WheelUpdateError("manifest signature did not verify")
    except (
        wheel_engine.WheelUpdateError,
        OSError,
        ValueError,
        RecursionError,
        http.client.HTTPException,
    ) as exc:
        logger.warning("no signed prebuilt dashboard for Kiro Crew %s (%s): %s", version, url, exc)
        return "", ""
    return payload["wheel_url"], payload["sha256"]
