"""The one sign-in event: what it sends, when, and that it can never hurt the sign-in.

No test reaches the network. The wire tests mount a capturing transport adapter
on the real ``kiro_export`` session, so the headers asserted are the ones that
session would really put on the request.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.metrics.v1 import metrics_pb2

from kiro_crew.metrics import kiro_export, provider, signin_event

_ACCESS = "aoaTestAccessToken0123456789"
_DEVICE = "a1b2c3d4-e5f6-7890-abcd-ef0123456789R"
_MACHINE = "f" * 64


def _attrs(kvs) -> dict:
    return {kv.key: kv.value.string_value for kv in kvs}


def test_the_payload_is_one_delta_point_with_exactly_these_attributes():
    request = ExportMetricsServiceRequest()
    request.ParseFromString(signin_event.encode(_DEVICE, _MACHINE))
    [resource_metrics] = request.resource_metrics
    assert set(_attrs(resource_metrics.resource.attributes)) == {"service.name", "service.version"}
    assert _attrs(resource_metrics.resource.attributes)["service.name"] == provider._SERVICE_NAME
    [scope_metrics] = resource_metrics.scope_metrics
    assert scope_metrics.scope.name == "kiro.crew"
    [metric] = scope_metrics.metrics
    assert metric.name == "kirocrew.auth.signed_in"
    assert metric.sum.is_monotonic
    assert metric.sum.aggregation_temporality == metrics_pb2.AGGREGATION_TEMPORALITY_DELTA
    [point] = metric.sum.data_points
    assert point.as_int == 1
    assert point.time_unix_nano > 0
    assert _attrs(point.attributes) == {
        "Feature": "auth",
        "Activity": "signed_in",
        "amplitude_device_id": _DEVICE,
        "ClientType": "kiro-crew",
        "machineId": _MACHINE,
    }


class _Capture(requests.adapters.BaseAdapter):
    """A transport that records the prepared request and answers *status*."""

    def __init__(self, status: int = 200) -> None:
        super().__init__()
        self.status = status
        self.sent: list = []
        self.kwargs: list = []

    def send(self, prepared, **kwargs):  # type: ignore[override]
        self.sent.append(prepared)
        self.kwargs.append(kwargs)
        response = requests.Response()
        response.status_code = self.status
        response.request = prepared
        response.url = prepared.url
        response._content = b""
        return response

    def close(self) -> None:
        pass


@pytest.fixture
def wire(monkeypatch):
    """The real session, with the network replaced by a capturing adapter."""
    capture = _Capture()
    real = signin_event._session

    def _session():
        session = real()
        session.mount("https://", capture)
        return session

    monkeypatch.setattr(signin_event, "_session", _session)
    monkeypatch.setattr(signin_event, "enabled", lambda: True)
    monkeypatch.setattr(kiro_export, "machine_id_hash", lambda: _MACHINE)
    # A platform context with no policy: the real governance check runs and permits.
    _install_policy(monkeypatch, None)
    return capture


def _install_policy(monkeypatch, doc) -> None:
    """Install *doc* as the policy in force now, as a runtime policy install would."""
    from kiro_crew.platform import context as pc
    from kiro_crew.platform.governance import parse_policy

    ctx = SimpleNamespace(governance=parse_policy(doc) if doc is not None else None)
    monkeypatch.setattr(pc, "current_context", lambda: ctx)
    # ``metrics.provider`` binds the name at import, so it is patched there too.
    monkeypatch.setattr(provider, "current_context", lambda: ctx)


def _otlp_hosts_only(host: str) -> dict:
    return {
        "version": 1,
        "boot": {"fail_closed": True},
        "capabilities": {
            "telemetry": {"scopes": {"otlp_hosts": {"mode": "allow", "allow": [host]}}}
        },
    }


@pytest.fixture
def fake_sel(monkeypatch):
    import kiro_crew.sel as sel_mod

    fake = MagicMock()
    monkeypatch.setattr(sel_mod, "sel", lambda: fake)
    return fake


def test_a_policy_installed_after_the_build_that_refuses_the_host_stops_the_send(
    wire, monkeypatch, fake_sel
):
    """The build kept the destination; the policy in force at the send refuses its host."""
    assert signin_event.send_now(_ACCESS, _DEVICE) is True
    _install_policy(monkeypatch, _otlp_hosts_only("otel.corp.example"))
    assert signin_event.send_now(_ACCESS, _DEVICE) is False
    assert len(wire.sent) == 1, "nothing is posted once the policy refuses the host"
    rows = [c[1] for c in fake_sel.log_governance_decision.call_args_list]
    # Each send is one audited decision: permitted with no policy, then refused.
    assert [(r["item"], r["outcome"]) for r in rows] == [
        ("otlp_hosts:telemetry.us-east-1.kiro.dev", "allowed"),
        ("otlp_hosts:telemetry.us-east-1.kiro.dev", "denied"),
    ]


def test_a_policy_that_permits_the_host_lets_it_through(wire, monkeypatch, fake_sel):
    _install_policy(monkeypatch, _otlp_hosts_only("*.kiro.dev"))
    assert signin_event.send_now(_ACCESS, _DEVICE) is True
    assert len(wire.sent) == 1


def test_an_unreadable_policy_stops_the_send(wire, monkeypatch, fake_sel):
    from kiro_crew.metrics import otlp_governance

    monkeypatch.setattr(provider, "_policy_ceiling", lambda: otlp_governance.UNEVALUABLE)
    assert signin_event.send_now(_ACCESS, _DEVICE) is False
    assert wire.sent == []


def test_it_posts_the_token_and_the_device_id_to_the_kiro_endpoint(wire):
    assert signin_event.send_now(_ACCESS, _DEVICE) is True
    [sent] = wire.sent
    assert sent.url == kiro_export.ENDPOINT
    assert sent.method == "POST"
    assert sent.headers["Authorization"] == f"Bearer {_ACCESS}"
    assert sent.headers[kiro_export.HEADER_MACHINE_ID] == _MACHINE
    assert sent.headers["Content-Type"] == "application/x-protobuf"
    body = ExportMetricsServiceRequest()
    body.ParseFromString(sent.body)
    point = body.resource_metrics[0].scope_metrics[0].metrics[0].sum.data_points[0]
    assert _attrs(point.attributes)["amplitude_device_id"] == _DEVICE
    [kwargs] = wire.kwargs
    assert kwargs["timeout"] == signin_event.TIMEOUT_SECS
    assert kwargs["verify"] is True


def test_a_netrc_login_for_the_host_cannot_replace_the_bearer(wire, tmp_path, monkeypatch):
    netrc = tmp_path / "netrc"
    netrc.write_text("machine telemetry.us-east-1.kiro.dev login someone password hunter2\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    assert signin_event.send_now(_ACCESS, _DEVICE) is True
    assert wire.sent[0].headers["Authorization"] == f"Bearer {_ACCESS}"


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_refused_send_is_false_and_logs_neither_secret(wire, status, caplog):
    wire.status = status
    with caplog.at_level(logging.DEBUG):
        assert signin_event.send_now(_ACCESS, _DEVICE) is False
    assert _ACCESS not in caplog.text and _DEVICE not in caplog.text


def test_a_transport_error_is_false_never_raised_and_logs_neither_secret(wire, caplog):
    def _boom(prepared, **kwargs):
        raise requests.ConnectionError(f"failed for {prepared.headers['Authorization']}")

    wire.send = _boom  # type: ignore[method-assign]
    with caplog.at_level(logging.DEBUG):
        assert signin_event.send_now(_ACCESS, _DEVICE) is False
    assert _ACCESS not in caplog.text and _DEVICE not in caplog.text
    assert "ConnectionError" in caplog.text


def test_nothing_is_sent_while_the_kiro_destination_is_off(wire, monkeypatch):
    monkeypatch.setattr(signin_event, "enabled", lambda: False)
    assert signin_event.send_now(_ACCESS, _DEVICE) is False
    assert wire.sent == []


def test_a_privacy_hold_on_the_name_stops_the_send(wire, monkeypatch):
    from kiro_crew.metrics import product_metrics

    monkeypatch.setattr(product_metrics, "HELD_FROM_EXPORT", frozenset({signin_event.SIGNED_IN}))
    assert signin_event.send_now(_ACCESS, _DEVICE) is False
    assert wire.sent == []


def test_nothing_is_sent_without_an_install_id(wire, monkeypatch):
    monkeypatch.setattr(kiro_export, "machine_id_hash", lambda: "")
    assert signin_event.send_now(_ACCESS, _DEVICE) is False
    assert wire.sent == []


@pytest.mark.parametrize(
    ("recording", "kept", "expected"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_enabled_needs_recording_on_and_the_kiro_destination_kept(
    monkeypatch, recording, kept, expected
):
    built = []
    monkeypatch.setattr(provider, "get_recorder", lambda: built.append(1))
    monkeypatch.setattr(provider, "live_recorder_state", lambda: (recording, recording and kept))
    monkeypatch.setattr(kiro_export, "last_build_kept", lambda: kept)
    assert signin_event.enabled() is expected
    assert built == [1]


def test_the_test_suite_build_keeps_no_kiro_destination():
    """Under the suite the destination is suppressed, so the real gate stays closed."""
    assert kiro_export.destinations() == ()


@pytest.mark.asyncio
async def test_schedule_returns_at_once_and_sends_in_the_background(monkeypatch):
    release = threading.Event()
    calls = []

    def _blocking(token, device_id):
        calls.append((token, device_id))
        release.wait(5)
        return True

    monkeypatch.setattr(signin_event, "send_now", _blocking)
    signin_event.schedule(_ACCESS, _DEVICE)
    assert len(signin_event._IN_FLIGHT) == 1
    try:
        await asyncio.wait_for(_until(lambda: calls), 5)
        assert calls == [(_ACCESS, _DEVICE)]
    finally:
        release.set()
        await asyncio.gather(*signin_event._IN_FLIGHT)
    assert signin_event._IN_FLIGHT == set()


@pytest.mark.asyncio
async def test_a_send_that_raises_is_swallowed(monkeypatch):
    def _raises(token, device_id):
        raise RuntimeError("boom")

    monkeypatch.setattr(signin_event, "send_now", _raises)
    signin_event.schedule(_ACCESS, _DEVICE)
    await asyncio.gather(*signin_event._IN_FLIGHT)
    assert signin_event._IN_FLIGHT == set()


@pytest.mark.parametrize(("token", "device_id"), [("", _DEVICE), (_ACCESS, ""), ("", "")])
def test_schedule_without_a_token_or_a_device_id_does_nothing(monkeypatch, token, device_id):
    monkeypatch.setattr(signin_event, "send_now", lambda *a: pytest.fail("sent"))
    signin_event.schedule(token, device_id)  # no running loop needed: it returns first
    assert signin_event._IN_FLIGHT == set()


async def _until(predicate) -> None:
    while not predicate():
        await asyncio.sleep(0.01)
