"""The sign-in send (two points): what it sends, when, and that it can never hurt the sign-in.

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

from kiro_crew import _ssl_compat
from kiro_crew.metrics import kiro_export, provider, signin_event

_ACCESS = "aoaTestAccessToken0123456789"
_DEVICE = "a1b2c3d4-e5f6-7890-abcd-ef0123456789R"
_MACHINE = "f" * 64
_CA_FILE = "/pinned/test-ca.pem"
_PROFILE = "arn:aws:codewhisperer:us-east-1:111111111111:profile/TESTPROFILE"


def _attrs(kvs) -> dict:
    return {kv.key: kv.value.string_value for kv in kvs}


def _points(body: bytes) -> "dict[str, dict]":
    """name -> attributes of each point in one request, which carries one resource."""
    request = ExportMetricsServiceRequest()
    request.ParseFromString(body)
    [resource_metrics] = request.resource_metrics
    [scope_metrics] = resource_metrics.scope_metrics
    out = {}
    for metric in scope_metrics.metrics:
        [point] = metric.sum.data_points
        out[metric.name] = _attrs(point.attributes)
    return out


def test_the_payload_is_two_delta_points_with_exactly_these_attributes():
    request = ExportMetricsServiceRequest()
    request.ParseFromString(signin_event.encode(_DEVICE, _MACHINE))
    [resource_metrics] = request.resource_metrics
    assert set(_attrs(resource_metrics.resource.attributes)) == {"service.name", "service.version"}
    assert _attrs(resource_metrics.resource.attributes)["service.name"] == provider._SERVICE_NAME
    [scope_metrics] = resource_metrics.scope_metrics
    assert scope_metrics.scope.name == "kiro.crew"
    assert [m.name for m in scope_metrics.metrics] == [
        "kirocrew.auth.signed_in",
        "kirocrew.auth.identified",
    ]
    for metric in scope_metrics.metrics:
        assert metric.sum.is_monotonic
        assert metric.sum.aggregation_temporality == metrics_pb2.AGGREGATION_TEMPORALITY_DELTA
        [point] = metric.sum.data_points
        assert point.as_int == 1
        assert point.time_unix_nano > 0
    assert _points(signin_event.encode(_DEVICE, _MACHINE)) == {
        "kirocrew.auth.signed_in": {
            "Feature": "auth",
            "Activity": "signed_in",
            "amplitude_device_id": _DEVICE,
            "ClientType": "kiro-crew",
            "machineId": _MACHINE,
        },
        "kirocrew.auth.identified": {
            "Feature": "auth",
            "Activity": "identified",
            "ClientType": "kiro-crew",
            "machineId": _MACHINE,
        },
    }


def test_the_identified_point_never_carries_the_device_id():
    """Without it the receiving side keys the point on machineId: the install link."""
    attrs = signin_event.attributes(signin_event.IDENTIFIED, _DEVICE, _MACHINE)
    assert signin_event.DEVICE_ID_KEY not in attrs
    assert _DEVICE not in attrs.values()


def test_neither_name_is_a_product_metric_or_recorded():
    """No destination exports them, so listing them in PRODUCT_METRICS would be a no-op."""
    from kiro_crew.metrics.behavioral_metrics import BEHAVIORAL_METRICS
    from kiro_crew.metrics.product_metrics import PRODUCT_METRICS

    assert signin_event.METRICS == ("kirocrew.auth.signed_in", "kirocrew.auth.identified")
    for name in signin_event.METRICS:
        assert name not in PRODUCT_METRICS
        assert name not in BEHAVIORAL_METRICS


def test_the_names_and_the_device_id_attribute_are_set_nowhere_else():
    """Only this module may put either name, or the device ID, on a point.

    A new source file that spells one of them fails here and has to be added to
    the list in a reviewed change.
    """
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    allowed = {
        "src/kiro_crew/metrics/signin_event.py",
        # Reads the device ID off the callback and hands it to the send.
        "src/kiro_crew/auth/login/portal.py",
        "src/kiro_crew/auth/service.py",
        # Describes the send in its docstring.
        "src/kiro_crew/metrics/kiro_export.py",
    }
    needles = (*signin_event.METRICS, signin_event.DEVICE_ID_KEY)
    spelled = set()
    for path in sorted((root / "src").rglob("*")):
        if path.suffix not in {".py", ".json", ".ts", ".tsx", ".js", ".mjs"}:
            continue
        if "__pycache__" in path.parts or "node_modules" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if any(needle in text for needle in needles):
            spelled.add(path.relative_to(root).as_posix())
    assert spelled <= allowed, sorted(spelled - allowed)
    assert "src/kiro_crew/metrics/signin_event.py" in spelled, "the scan saw nothing"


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


@pytest.fixture(autouse=True)
def _own_in_flight(_floor_monkeypatch):
    """Each test gets its own ``_IN_FLIGHT``, so a task another test left behind
    cannot change the count this one asserts."""
    _floor_monkeypatch.setattr(signin_event, "_IN_FLIGHT", set())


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
    # The session verifies against the host's CA file when one exists; pin it so the
    # asserted ``verify`` does not depend on the machine.
    monkeypatch.setattr(_ssl_compat, "requests_trust_file", lambda: _CA_FILE)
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
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is True
    _install_policy(monkeypatch, _otlp_hosts_only("otel.corp.example"))
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is False
    assert len(wire.sent) == 1, "nothing is posted once the policy refuses the host"
    rows = [c[1] for c in fake_sel.log_governance_decision.call_args_list]
    # Each send is one audited decision: permitted with no policy, then refused.
    assert [(r["item"], r["outcome"]) for r in rows] == [
        ("otlp_hosts:telemetry.us-east-1.kiro.dev", "allowed"),
        ("otlp_hosts:telemetry.us-east-1.kiro.dev", "denied"),
    ]


def test_a_policy_that_permits_the_host_lets_it_through(wire, monkeypatch, fake_sel):
    _install_policy(monkeypatch, _otlp_hosts_only("*.kiro.dev"))
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is True
    assert len(wire.sent) == 1


def test_an_unreadable_policy_stops_the_send(wire, monkeypatch, fake_sel):
    from kiro_crew.metrics import otlp_governance

    monkeypatch.setattr(provider, "_policy_ceiling", lambda: otlp_governance.UNEVALUABLE)
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is False
    assert wire.sent == []


def test_it_posts_the_token_and_the_device_id_to_the_kiro_endpoint(wire):
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is True
    [sent] = wire.sent
    assert sent.url == kiro_export.ENDPOINT
    assert sent.method == "POST"
    assert sent.headers["Authorization"] == f"Bearer {_ACCESS}"
    assert sent.headers[kiro_export.HEADER_MACHINE_ID] == _MACHINE
    # The endpoint validates a Google or GitHub token only against its profile.
    assert sent.headers["x-kiro-profile-arn"] == _PROFILE
    assert sent.headers["Content-Type"] == "application/x-protobuf"
    points = _points(sent.body)
    # Both points, in the one request that carries the bearer.
    assert set(points) == {signin_event.SIGNED_IN, signin_event.IDENTIFIED}
    assert points[signin_event.SIGNED_IN]["amplitude_device_id"] == _DEVICE
    assert "amplitude_device_id" not in points[signin_event.IDENTIFIED]
    assert points[signin_event.IDENTIFIED]["machineId"] == _MACHINE
    [kwargs] = wire.kwargs
    assert kwargs["timeout"] == signin_event.TIMEOUT_SECS
    assert kwargs["verify"] == _CA_FILE


def test_a_netrc_login_for_the_host_cannot_replace_the_bearer(wire, tmp_path, monkeypatch):
    netrc = tmp_path / "netrc"
    netrc.write_text("machine telemetry.us-east-1.kiro.dev login someone password hunter2\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is True
    assert wire.sent[0].headers["Authorization"] == f"Bearer {_ACCESS}"


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_refused_send_is_false_and_logs_neither_secret(wire, status, caplog):
    wire.status = status
    with caplog.at_level(logging.DEBUG):
        assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is False
    assert _ACCESS not in caplog.text and _DEVICE not in caplog.text


def test_a_transport_error_is_false_never_raised_and_logs_neither_secret(wire, caplog):
    def _boom(prepared, **kwargs):
        raise requests.ConnectionError(f"failed for {prepared.headers['Authorization']}")

    wire.send = _boom  # type: ignore[method-assign]
    with caplog.at_level(logging.DEBUG):
        assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is False
    assert _ACCESS not in caplog.text and _DEVICE not in caplog.text
    assert "ConnectionError" in caplog.text


@pytest.mark.parametrize("profile_arn", [None, ""])
def test_a_token_without_a_profile_arn_sends_nothing(wire, profile_arn):
    """The endpoint refuses the token without its profile, so nothing is posted."""
    assert signin_event.send_now(_ACCESS, _DEVICE, profile_arn) is False
    assert wire.sent == []


def test_nothing_is_sent_while_the_kiro_destination_is_off(wire, monkeypatch):
    monkeypatch.setattr(signin_event, "enabled", lambda: False)
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is False
    assert wire.sent == []


def test_a_privacy_hold_on_both_names_stops_the_send(wire, monkeypatch):
    from kiro_crew.metrics import product_metrics

    monkeypatch.setattr(product_metrics, "HELD_FROM_EXPORT", frozenset(signin_event.METRICS))
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is False
    assert wire.sent == []


@pytest.mark.parametrize("held", ["kirocrew.auth.signed_in", "kirocrew.auth.identified"])
def test_a_privacy_hold_on_one_name_leaves_only_that_point_out(wire, monkeypatch, held):
    from kiro_crew.metrics import product_metrics

    monkeypatch.setattr(product_metrics, "HELD_FROM_EXPORT", frozenset({held}))
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is True
    [sent] = wire.sent
    assert set(_points(sent.body)) == set(signin_event.METRICS) - {held}


def test_nothing_is_sent_without_an_install_id(wire, monkeypatch):
    monkeypatch.setattr(kiro_export, "machine_id_hash", lambda: "")
    assert signin_event.send_now(_ACCESS, _DEVICE, _PROFILE) is False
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

    def _blocking(token, device_id, profile_arn):
        calls.append((token, device_id, profile_arn))
        assert release.wait(5), "the test never released the send"
        return True

    monkeypatch.setattr(signin_event, "send_now", _blocking)
    signin_event.schedule(_ACCESS, _DEVICE, _PROFILE)
    assert len(signin_event._IN_FLIGHT) == 1
    try:
        await asyncio.wait_for(_until(lambda: calls), 5)
        assert calls == [(_ACCESS, _DEVICE, _PROFILE)]
    finally:
        release.set()
        await asyncio.gather(*signin_event._IN_FLIGHT)
    assert signin_event._IN_FLIGHT == set()


@pytest.mark.asyncio
async def test_a_send_that_raises_is_swallowed(monkeypatch):
    def _raises(token, device_id, profile_arn):
        raise RuntimeError("boom")

    monkeypatch.setattr(signin_event, "send_now", _raises)
    signin_event.schedule(_ACCESS, _DEVICE, _PROFILE)
    await asyncio.gather(*signin_event._IN_FLIGHT)
    assert signin_event._IN_FLIGHT == set()


@pytest.mark.parametrize(
    ("token", "device_id", "profile_arn"),
    [
        ("", _DEVICE, _PROFILE),
        (_ACCESS, "", _PROFILE),
        (_ACCESS, _DEVICE, None),
        (_ACCESS, _DEVICE, ""),
        ("", "", None),
    ],
)
def test_schedule_without_a_token_a_device_id_or_a_profile_arn_does_nothing(
    monkeypatch, token, device_id, profile_arn
):
    monkeypatch.setattr(signin_event, "send_now", lambda *a: pytest.fail("sent"))
    signin_event.schedule(token, device_id, profile_arn)  # no running loop needed: it returns first
    assert signin_event._IN_FLIGHT == set()


async def _until(predicate) -> None:
    while not predicate():
        await asyncio.sleep(0.01)
