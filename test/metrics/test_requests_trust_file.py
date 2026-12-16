"""The ``requests``-based exporters verify TLS against the CA file ``ssl`` clients load.

``requests`` reads neither ``SSL_CERT_FILE`` nor OpenSSL's default paths:
``verify=True`` trusts ``REQUESTS_CA_BUNDLE``, then ``CURL_CA_BUNDLE``, then
certifi. So the OTLP metric and span exporters and the Kiro telemetry session take
``_ssl_compat.requests_trust_file()``. The transport adapter is stubbed: each case
reads the ``verify`` value ``requests`` settled on, after its own environment
merge, and opens no socket.

The exporter cases need the optional ``otlp`` extra, like the other OTLP wire tests.
"""

from __future__ import annotations

import ssl
import sys
from unittest.mock import patch

import pytest
import requests

from kiro_crew import _ssl_compat
from kiro_crew.metrics import kiro_export
from kiro_crew.metrics import provider as pm
from kiro_crew.platform.interfaces import OtlpDestination
from kiro_crew.tracing import otlp

_TRUST_VARS = (
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "OTEL_EXPORTER_OTLP_CERTIFICATE",
    "OTEL_EXPORTER_OTLP_METRICS_CERTIFICATE",
    "OTEL_EXPORTER_OTLP_TRACES_CERTIFICATE",
)


def _otlp_available() -> bool:
    try:
        import opentelemetry.exporter.otlp.proto.http.metric_exporter  # noqa: F401
        import opentelemetry.exporter.otlp.proto.http.trace_exporter  # noqa: F401
        import opentelemetry.sdk.metrics  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


@pytest.fixture
def bundles(tmp_path, monkeypatch):
    """Three CA files, no trust variable set, and ``default`` as the interpreter's cafile."""
    for name in _TRUST_VARS:
        monkeypatch.delenv(name, raising=False)
    files = {}
    for name in ("default", "operator", "other"):
        files[name] = tmp_path / f"{name}.pem"
        files[name].write_text("never parsed: the adapter is stubbed\n", encoding="utf-8")
    env_file, _file, env_dir, directory = ssl._ssl.get_default_verify_paths()
    monkeypatch.setattr(
        ssl._ssl,
        "get_default_verify_paths",
        lambda: (env_file, str(files["default"]), env_dir, directory),
    )
    return files


def _set(monkeypatch, bundles, env: dict, missing) -> None:
    for name, which in env.items():
        monkeypatch.setenv(name, str(bundles.get(which, missing)))


@pytest.mark.parametrize(
    ("platform", "env", "expected"),
    [
        ("linux", {}, "default"),
        ("linux", {"SSL_CERT_FILE": "operator"}, "operator"),
        ("linux", {"SSL_CERT_FILE": "missing"}, None),
        ("linux", {"SSL_CERT_FILE": "operator", "REQUESTS_CA_BUNDLE": "other"}, None),
        ("linux", {"CURL_CA_BUNDLE": "other"}, None),
        ("win32", {}, None),
        ("win32", {"SSL_CERT_FILE": "operator"}, "operator"),
    ],
)
def test_requests_trust_file_names_the_file_ssl_trusts(
    bundles, tmp_path, monkeypatch, platform, env, expected
):
    monkeypatch.setattr(sys, "platform", platform)
    _set(monkeypatch, bundles, env, tmp_path / "missing.pem")
    want = str(bundles[expected]) if expected else None
    assert _ssl_compat.requests_trust_file() == want


@pytest.mark.parametrize(("injected", "expected"), [(True, None), (False, "default")])
def test_requests_trust_file_leaves_injected_macos_trust_to_truststore(
    bundles, monkeypatch, injected, expected
):
    """An injected truststore evaluates through Security.framework; a file would add anchors."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(_ssl_compat, "_TRUSTSTORE_INJECTED", injected)
    want = str(bundles[expected]) if expected else None
    assert _ssl_compat.requests_trust_file() == want


def _sent_verify(monkeypatch) -> list:
    """Every ``verify`` the transport adapter is handed; each request answers 200."""
    seen: list = []

    def send(self, request, **kwargs):
        seen.append(kwargs["verify"])
        response = requests.Response()
        response.status_code = 200
        response._content = b""
        response.request = request
        response.url = request.url
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return seen


class _Cfg:
    export_interval_seconds = 3600  # only the flush exports


def _export_metrics(monkeypatch) -> None:
    from opentelemetry.sdk.metrics import MeterProvider

    dest = OtlpDestination(
        "legacy", "https://collector.example.test/v1/metrics", frozenset({"metrics"})
    )
    reader = pm._build_otlp_reader(dest, _Cfg())
    assert reader is not None, "the extra is installed, so the builder must produce a reader"
    provider = MeterProvider(metric_readers=[reader])
    try:
        provider.get_meter("trust-test").create_counter("kirocrew.test.trust").add(1)
        provider.force_flush()
    finally:
        provider.shutdown()


def _export_spans(monkeypatch) -> None:
    from opentelemetry.sdk.trace import TracerProvider

    dest = otlp.Destination(endpoint="https://collector.example.test/v1/traces", source="config")
    exporter = otlp.build_exporter(dest)
    assert exporter is not None, "the extra is installed, so the builder must produce an exporter"
    span = TracerProvider().get_tracer("trust-test").start_span("kirocrew.test.trust")
    span.end()
    exporter.export([span])


def _export_kiro(monkeypatch) -> None:
    identity = {kiro_export.HEADER_MACHINE_ID: "0" * 64}
    monkeypatch.setattr(kiro_export, "identity_headers", lambda: identity)
    # The SDK's own call, which hands every post the exporter's certificate choice.
    kiro_export.build_session().post(kiro_export.ENDPOINT, data=b"", verify=True)


@pytest.mark.skipif(
    not _otlp_available(), reason='needs the optional extra: pip install "kirocrew[otlp]"'
)
@pytest.mark.parametrize("site", ["metrics", "traces", "kiro"])
@pytest.mark.parametrize(
    ("env", "otlp_expected", "kiro_expected"),
    [
        ({}, "default", "default"),
        ({"SSL_CERT_FILE": "operator"}, "operator", "operator"),
        ({"SSL_CERT_FILE": "operator", "REQUESTS_CA_BUNDLE": "other"}, "other", "other"),
        (
            {"SSL_CERT_FILE": "operator", "OTEL_EXPORTER_OTLP_CERTIFICATE": "other"},
            "other",
            "operator",
        ),
        (
            {
                "SSL_CERT_FILE": "operator",
                "OTEL_EXPORTER_OTLP_METRICS_CERTIFICATE": "other",
                "OTEL_EXPORTER_OTLP_TRACES_CERTIFICATE": "other",
            },
            "other",
            "operator",
        ),
    ],
)
def test_each_exporter_verifies_against_the_trusted_file(
    bundles, tmp_path, monkeypatch, site, env, otlp_expected, kiro_expected
):
    # The real platform runs the export path, so a macOS runner must not read the
    # truststore injection another test, or the prelude, left behind.
    monkeypatch.setattr(_ssl_compat, "_TRUSTSTORE_INJECTED", False)
    _set(monkeypatch, bundles, env, tmp_path / "missing.pem")
    seen = _sent_verify(monkeypatch)
    export = {"metrics": _export_metrics, "traces": _export_spans, "kiro": _export_kiro}[site]
    with patch.object(pm, "_policy_ceiling", lambda: None), patch("kiro_crew.sel.sel"):
        export(monkeypatch)
    expected = kiro_expected if site == "kiro" else otlp_expected
    if sys.platform == "win32" and "SSL_CERT_FILE" not in env:
        want: object = True  # Windows ssl clients load the system store; requests keeps its own
    else:
        want = str(bundles[expected])
    assert seen, "no request reached the transport"
    assert set(seen) == {want}
