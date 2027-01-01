"""``kirocrew.onboarding.step``: first run's funnel, one count per finished step.

Driven through the real pieces: the ``POST /api/telemetry/onboarding-step`` handler
(only its owner check is stubbed), the milestones counter that owns the first
message, the real provider and recorder, and the build's Kiro telemetry
destination pointed at a loopback receiver. "Recorded" is read off the local JSONL
shards and "sent" off what reached that receiver.

The four rules, each a named test:

1. each step records one event, in order;
2. usage data off by any switch: nothing is recorded or sent;
3. usage data on: each step is recorded once and sent once, also across a restart;
4. every event carries only fixed, closed fields.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import http.server
import json
import socketserver
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp.test_utils import make_mocked_request
from body_stream_helpers import BodyStreamPayload
from metric_shard_helpers import shard_lines, shard_paths
from multidict import CIMultiDict

from kiro_crew import beacon, milestones
from kiro_crew.dashboard.handlers import telemetry_onboarding_step as mod
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.metrics import kiro_export
from kiro_crew.metrics import provider as pm
from kiro_crew.metrics.behavioral_metrics import BEHAVIORAL_SCOPE
from kiro_crew.platform.defaults import DefaultTelemetryProvider

_ENV_VARS = (
    "KIROCREW_TELEMETRY",
    "KIROCREW_TELEMETRY_DISABLED",
    "DO_NOT_TRACK",
    "OTEL_EXPORTER_OTLP_HEADERS",
    "OTEL_EXPORTER_OTLP_METRICS_HEADERS",
    *beacon._CI_ENV_VARS,
)

#: The four steps of a first run that skips the sign-in, in order.
SKIPPED_SIGN_IN_RUN = [
    ("start", "skip"),
    ("import", "done"),
    ("tour", "done"),
    ("first_message", "done"),
]


class _LoopbackServer(http.server.HTTPServer):
    # Reached by port, never by name: skip the getfqdn lookup on bind.
    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
        self.server.received.append(body)  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.end_headers()

    def log_message(self, *args):
        return


@pytest.fixture
def receiver(monkeypatch: pytest.MonkeyPatch):
    """A loopback listener standing in for the Kiro telemetry endpoint."""
    server = _LoopbackServer(("127.0.0.1", 0), _Handler)
    server.received = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    monkeypatch.setattr(kiro_export, "ENDPOINT", f"http://{host}:{port}/v1/metrics")
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, receiver) -> Path:
    """A new install: a private data home, no telemetry env vars, the destination on."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(kiro_export, "_suppressed_for_tests", False)
    monkeypatch.setattr(kiro_export, "_session", None)
    monkeypatch.setattr(pm, "_telemetry_provider", DefaultTelemetryProvider)
    monkeypatch.setattr(pm, "_policy_ceiling", lambda: None)
    monkeypatch.setattr(milestones, "_catalog_cache", None)
    # No platform context is installed in a unit test, and the first flush runs
    # the backfill probes: keep both off the real policy and audit log.
    monkeypatch.setattr(milestones, "_policy_permits", lambda: True)
    monkeypatch.setattr(milestones, "_probe", lambda _signal: False)
    _write_config(tmp_path)
    pm.reset_for_testing()
    yield tmp_path
    pm.reset_for_testing()


def _write_config(home: Path, *, telemetry: "dict | None" = None, **dashboard: object) -> None:
    """Write the whole config file: *telemetry* and the first-run flags in *dashboard*."""
    doc = {
        "telemetry": {"export_interval_seconds": 3600, **(telemetry or {})},
        "dashboard": dashboard,
    }
    (home / "config.json").write_text(json.dumps(doc), encoding="utf-8")


@contextmanager
def _gateway_run(home: Path):
    """One gateway process: built on entry, flushed and stopped on exit, as a restart does."""
    with patch.object(pm, "_default_metrics_dir", return_value=home / "metrics"):
        with patch("kiro_crew.sel.sel"):
            pm.get_recorder()
            try:
                yield
                if pm._provider is not None:
                    pm._provider.force_flush()
            finally:
                pm.reset_for_testing()


def _report(step: str, action: str):
    """The dashboard reports one finished step, through the real handler."""
    return _post({"step": step, "action": action})


def _post(body: dict):
    raw = json.dumps(body).encode()
    request = make_mocked_request(
        "POST",
        "/api/telemetry/onboarding-step",
        headers=CIMultiDict({"Content-Length": str(len(raw)), "Content-Type": "application/json"}),
        payload=BodyStreamPayload(raw),
    )
    with patch.object(mod, "require_owner_dashboard_request", AsyncMock(return_value=None)):
        return asyncio.run(mod.api_onboarding_step(request))


def _send_a_message() -> None:
    """A person sends a message in a persistent chat, as the turn dispatch records it."""
    milestones.record_user_turn(mate_thread=False, crew_mode=False)


def _first_run(home: Path, start_action: str = "skip") -> None:
    """A person goes from the first page to a first message, in one gateway run."""
    with _gateway_run(home):
        _report("start", start_action)
        _report("import", "done")
        # What the import route writes when the chapter finishes.
        _write_config(home, import_onboarded=True)
        _report("tour", "done")
        milestones.record("chats-opened")
        _send_a_message()


def _sent(server) -> "list[tuple[str, dict[str, str], int]]":
    """Every onboarding data point that reached the endpoint: (scope, attributes, value)."""
    from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2

    points = []
    for body in server.received:
        request = metrics_service_pb2.ExportMetricsServiceRequest()
        request.ParseFromString(body)
        for rm in request.resource_metrics:
            for sm in rm.scope_metrics:
                for metric in sm.metrics:
                    if metric.name != fu.ONBOARDING_STEP:
                        continue
                    for point in metric.sum.data_points:
                        attrs = {a.key: a.value.string_value for a in point.attributes}
                        points.append((sm.scope.name, attrs, point.as_int))
    return points


def _sent_counts(server) -> "dict[tuple[str, str], int]":
    """(step, action) -> how many times it was sent, summed over every request."""
    counts: "dict[tuple[str, str], int]" = {}
    for _scope, attrs, value in _sent(server):
        key = (attrs["Entity"], attrs["Activity"])
        counts[key] = counts.get(key, 0) + value
    return counts


def _recorded(home: Path) -> "dict[tuple[str, str], int]":
    """(step, action) -> how many times the local JSONL shards recorded it (they hold deltas)."""
    counts: "dict[tuple[str, str], int]" = {}
    for shard in shard_paths(home / "metrics"):
        for line in shard_lines(shard):
            if not line.strip():
                continue
            for rm in json.loads(line).get("resource_metrics") or []:
                for sm in rm.get("scope_metrics") or []:
                    for metric in sm.get("metrics") or []:
                        if metric["name"] != fu.ONBOARDING_STEP:
                            continue
                        for point in (metric.get("data") or {}).get("data_points") or []:
                            attrs = point.get("attributes") or {}
                            key = (attrs["Entity"], attrs["Activity"])
                            counts[key] = counts.get(key, 0) + int(point["value"])
    return counts


# ── rule 1 ──────────────────────────────────────────────────────────────────


@pytest.fixture
def emitted(home, monkeypatch: pytest.MonkeyPatch) -> "list[tuple[str, dict]]":
    """Every counter the code emits, in order, with no recorder built."""
    seen: "list[tuple[str, dict]]" = []

    def spy(name, attrs):
        seen.append((name, dict(attrs)))

    monkeypatch.setattr("kiro_crew.metrics.events.emit_counter", spy)
    monkeypatch.setattr(milestones, "emit_counter", spy)
    return seen


def test_each_onboarding_step_records_one_event_in_order(home, emitted):
    _report("start", "skip")
    _report("import", "done")
    _write_config(home, import_onboarded=True)
    _report("tour", "done")
    milestones.record("chats-opened")
    _send_a_message()

    steps = [(a["step"], a["action"]) for name, a in emitted if name == fu.ONBOARDING_STEP]
    assert steps == SKIPPED_SIGN_IN_RUN


# ── rule 2 ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "switch",
    [
        # What Settings > Privacy and `kirocrew telemetry disable` write.
        "written_false",
        "KIROCREW_TELEMETRY=0",
        "DO_NOT_TRACK=1",
    ],
)
def test_usage_data_off_by_any_switch_records_and_sends_nothing(
    home, receiver, monkeypatch, switch
):
    if switch == "written_false":
        _write_config(home, telemetry={"enabled": False})
    else:
        name, value = switch.split("=")
        monkeypatch.setenv(name, value)

    _first_run(home)

    assert _recorded(home) == {}
    assert receiver.received == []


# ── rule 3 ──────────────────────────────────────────────────────────────────


def test_usage_data_on_each_step_is_recorded_once_and_sent_once_across_a_restart(home, receiver):
    with _gateway_run(home):
        _report("start", "sign_in")
        _report("import", "done")
        _write_config(home, import_onboarded=True)
    # Restarted in the middle of the flow: the tour and the first message are left.
    with _gateway_run(home):
        _report("tour", "done")
        milestones.record("chats-opened")
        _send_a_message()
    # Restarted again, after first run: a later message is not a first message.
    with _gateway_run(home):
        _send_a_message()

    once_each = dict.fromkeys(
        [("start", "sign_in"), ("import", "done"), ("tour", "done"), ("first_message", "done")], 1
    )
    assert _recorded(home) == once_each
    assert _sent_counts(receiver) == once_each


# ── rule 4 ──────────────────────────────────────────────────────────────────


def test_every_event_carries_only_fixed_closed_fields(home, receiver):
    with _gateway_run(home):
        # A value outside the lists is one bucket, whatever the client sent.
        _report("/home/user/secret-project", "someone@example.com")
        refused = _post(
            {"step": "start", "action": "skip", "account": "123456789012", "prompt": "hi"}
        )
    _first_run(home)

    assert refused.status == 400
    points = _sent(receiver)
    assert points, "nothing reached the endpoint"
    machine_id = hashlib.sha256(
        ("kirocrew-metrics-machine-id-v1:" + beacon.install_id(create=False)).encode("utf-8")
    ).hexdigest()
    for scope, attrs, _value in points:
        assert scope == BEHAVIORAL_SCOPE
        # Feature / Activity / Entity are the event. ClientType and machineId (a
        # hash of the random install id) are what the destination puts on every
        # product metric; the event adds no identity of its own.
        assert set(attrs) == {"Feature", "Activity", "Entity", "ClientType", "machineId"}
        assert attrs["Feature"] == "onboarding"
        assert attrs["Entity"] in fu.ONBOARDING_STEP_VALUES
        assert attrs["Activity"] in fu.ONBOARDING_ACTION_VALUES
        assert attrs["ClientType"] == "kiro-crew"
        assert attrs["machineId"] == machine_id
    assert _sent_counts(receiver)[("other", "other")] == 1


# ── the reported case, and its twin ─────────────────────────────────────────


def test_a_person_who_skips_sign_in_with_usage_data_off_and_reaches_a_first_session_is_not_counted(
    home, receiver
):
    _write_config(home, telemetry={"enabled": False})

    _first_run(home, start_action="skip")

    assert _recorded(home) == {}
    assert receiver.received == []


def test_a_person_who_skips_sign_in_with_usage_data_on_has_each_step_counted_once_in_order(
    home, receiver, monkeypatch
):
    order: "list[tuple[str, str]]" = []
    real_emit = fu._emit

    def emit(name, attrs):
        if name == fu.ONBOARDING_STEP:
            order.append((attrs["step"], attrs["action"]))
        real_emit(name, attrs)

    monkeypatch.setattr(fu, "_emit", emit)

    _first_run(home, start_action="skip")

    assert order == SKIPPED_SIGN_IN_RUN
    assert _recorded(home) == dict.fromkeys(SKIPPED_SIGN_IN_RUN, 1)
    assert _sent_counts(receiver) == dict.fromkeys(SKIPPED_SIGN_IN_RUN, 1)


# ── nearby inputs that reach the same code ──────────────────────────────────


def test_a_person_who_quits_halfway_sends_only_the_steps_they_finished(home, receiver):
    with _gateway_run(home):
        _report("start", "skip")
        _report("import", "skip")

    assert _sent_counts(receiver) == {("start", "skip"): 1, ("import", "skip"): 1}


def test_usage_data_turned_off_halfway_stops_the_later_steps(home, receiver):
    with _gateway_run(home):
        _report("start", "skip")
        _report("import", "done")
    _write_config(home, telemetry={"enabled": False}, import_onboarded=True)
    with _gateway_run(home):
        _report("tour", "done")
        milestones.record("chats-opened")
        _send_a_message()

    assert _sent_counts(receiver) == {("start", "skip"): 1, ("import", "done"): 1}


def test_the_first_page_answered_after_first_run_is_finished_is_not_counted(home, receiver):
    """The page comes back on every load for a person who set up no harness."""
    _write_config(home, import_onboarded=True, onboarded=True)
    with _gateway_run(home):
        _report("start", "skip")

    assert _sent_counts(receiver) == {}


def test_the_first_page_is_counted_when_import_setup_finished_by_itself_behind_it(home, receiver):
    """With nothing to import that chapter is done before the person answers the first page."""
    _write_config(home, import_onboarded=True)
    with _gateway_run(home):
        _report("start", "sign_in")

    assert _sent_counts(receiver) == {("start", "sign_in"): 1}


def test_the_first_page_skipped_again_before_first_run_is_finished_is_counted_again(home, receiver):
    """A skip saves nothing, so a restart asks again; the second answer is its own event."""
    with _gateway_run(home):
        _report("start", "skip")
    with _gateway_run(home):
        _report("start", "skip")

    assert _sent_counts(receiver) == {("start", "skip"): 2}


def test_two_chats_opened_before_the_first_message_still_count_it(home, emitted):
    milestones.record("chats-opened")
    milestones.record("chats-opened")

    _send_a_message()
    _send_a_message()

    steps = [a for name, a in emitted if name == fu.ONBOARDING_STEP]
    assert steps == [{"step": "first_message", "action": "done"}]
