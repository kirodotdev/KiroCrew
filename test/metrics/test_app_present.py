"""``kirocrew.app.present``: one row per installed app per UTC day (``metrics/app_present.py``)."""

from __future__ import annotations

import asyncio
import http.server
import threading
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from loopback_servers import LoopbackHTTPServer

from kiro_crew import beacon
from kiro_crew.metrics import app_present
from kiro_crew.metrics import feature_usage as fu

_APPS = [
    # A backend process this gateway runs.
    {"name": "weather-app", "enabled": True, "manifest": {"backend": {"entryPoint": "b.py"}}},
    # A backend process that is not running, on a disabled app.
    {"name": "notes", "enabled": False, "manifest": {"backend": {"entryPoint": "b.py"}}},
    # No backend process at all (in-gateway hooks only).
    {"name": "mine", "enabled": True, "manifest": {"backend": {"hooks": {}}}},
]
_IDS = {"weather-app": "1.2.0", "notes": "2.0.0-beta"}


class _Rec:
    enabled = True

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def counter(self, name, value=1, *, attrs=None, **kwargs) -> None:
        if name == fu.APP_PRESENT:
            self.rows.append(dict(attrs or {}))


@pytest.fixture
def day(monkeypatch, tmp_path):
    """The UTC day the stamp compares against; set ``day[0]`` to move it."""
    today = ["2026-11-20"]
    monkeypatch.setattr(beacon, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(beacon, "_today", lambda: today[0])
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: dict(_IDS))
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda: [dict(a) for a in _APPS])
    monkeypatch.setattr(
        "kiro_crew.apps.backend.list_app_processes",
        lambda: [{"app_name": "weather-app", "running": True}],
    )
    return today


@pytest.fixture
def rec():
    r = _Rec()
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=r):
        yield r


def test_one_row_per_app_with_status_backend_and_version(day, rec):
    assert app_present.record_today() == 3
    assert rec.rows == [
        {
            "app": "weather-app",
            "entity_version": "1.2.0",
            "status": "enabled",
            "backend": "running",
        },
        {"app": "notes", "entity_version": "other", "status": "disabled", "backend": "stopped"},
        {"app": "private", "entity_version": "private", "status": "enabled", "backend": "none"},
    ]


def test_two_restarts_on_one_day_record_one_row_per_app(day, rec):
    """The day is read from the stamp on disk, so a new process the same day records nothing."""
    assert app_present.record_today() == 3
    assert (beacon.config_dir() / beacon.APP_PRESENT_STAMP_FILE).read_text() == "2026-11-20"
    assert app_present.record_today() == 0
    assert app_present.record_today() == 0
    assert len(rec.rows) == 3


def test_a_long_running_gateway_records_once_more_after_utc_midnight(day, rec, monkeypatch):
    """The task itself: a check after UTC midnight records the new day, a later one nothing."""
    waits: list[int] = []

    def next_wait(now=None):
        waits.append(1)
        if len(waits) == 1:
            day[0] = "2026-11-21"  # the wait crossed UTC midnight
        elif len(waits) == 3:
            raise asyncio.CancelledError
        return 0.0

    monkeypatch.setattr(app_present, "FIRST_PASS_DELAY_SECS", 0.0)
    monkeypatch.setattr(app_present, "seconds_until_next_check", next_wait)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(app_present.run_daily())
    # Day 1 once, day 2 once, and the third pass (still day 2) nothing.
    assert len(rec.rows) == 6
    assert [r["app"] for r in rec.rows[3:]] == ["weather-app", "notes", "private"]


def test_a_pass_that_crosses_utc_midnight_stamps_the_day_it_recorded(day, rec, monkeypatch):
    """The clock moves to the next day mid-pass: the next day is still due afterwards."""

    def listing_across_midnight():
        day[0] = "2026-11-21"
        return [dict(a) for a in _APPS]

    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", listing_across_midnight)
    assert app_present.record_today() == 3
    assert (beacon.config_dir() / beacon.APP_PRESENT_STAMP_FILE).read_text() == "2026-11-20"
    assert app_present.record_today() == 3


def test_the_wait_ends_just_after_utc_midnight_and_never_exceeds_an_hour():
    late = datetime(2026, 11, 20, 23, 59, 30, tzinfo=timezone.utc)
    early = datetime(2026, 11, 21, 0, 0, 1, tzinfo=timezone.utc)
    assert app_present.seconds_until_next_check(late) == 31.0
    assert app_present.seconds_until_next_check(early) == app_present.MAX_SLEEP_SECS


def test_telemetry_off_records_nothing_and_writes_no_stamp(day, rec):
    rec.enabled = False
    assert app_present.record_today() == 0
    assert rec.rows == []
    assert not (beacon.config_dir() / beacon.APP_PRESENT_STAMP_FILE).exists()


def test_a_raising_recorder_never_breaks_the_pass(day, rec, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("recorder down")

    monkeypatch.setattr(rec, "counter", boom)
    assert app_present.record_today() == 3
    assert app_present.record_today() == 0  # the stamp was still written


def test_a_failed_listing_writes_no_stamp_and_retries(day, rec, monkeypatch):
    def broken():
        raise OSError("apps dir unreadable")

    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", broken)
    assert app_present.record_today() == 0
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda: [dict(a) for a in _APPS])
    assert app_present.record_today() == 3


# -- the day is stamped only once an export carried the rows -----------------------


class _Collector(LoopbackHTTPServer):
    """A loopback OTLP receiver that answers each POST with the next status in ``statuses``."""

    def __init__(self, statuses: list[int]) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.statuses = statuses
        self.posts = 0


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - the handler's required spelling
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        server = self.server
        status = server.statuses.pop(0) if server.statuses else 200
        server.posts += 1
        self.send_response(status)
        self.end_headers()

    def log_message(self, *args):
        return


@pytest.fixture
def wire(day, monkeypatch):
    """A real OTLP reader on the production builder, a counter feeding it, and a collector.

    Yields ``(collector, flush, emit_other)``: ``flush()`` collects and exports once,
    ``emit_other()`` adds one point of an unrelated counter to the next export.
    """
    pytest.importorskip("opentelemetry.exporter.otlp.proto.http.metric_exporter")
    from opentelemetry.sdk.metrics import MeterProvider

    from kiro_crew.metrics import provider as pm
    from kiro_crew.platform.interfaces import OtlpDestination

    class _Cfg:
        export_interval_seconds = 3600  # only flush() exports

    collector = _Collector([])
    thread = threading.Thread(target=collector.serve_forever, daemon=True)
    thread.start()
    host, port = collector.server_address[:2]
    dest = OtlpDestination("test", f"http://{host}:{port}/v1/metrics", frozenset({"metrics"}))
    reader = pm._build_otlp_reader(dest, _Cfg())
    assert reader is not None
    meter = MeterProvider(metric_readers=[reader]).get_meter("test")
    counters = {}

    class _Wire(_Rec):
        def counter(self, name, value=1, *, attrs=None, **kwargs):
            super().counter(name, value, attrs=attrs)
            if name not in counters:
                counters[name] = meter.create_counter(name)
            counters[name].add(value, dict(attrs or {}))

    recorder = _Wire()
    monkeypatch.setattr("kiro_crew.metrics.provider.live_recorder_state", lambda: (True, True))
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=recorder):
        yield collector, reader.force_flush, lambda: recorder.counter("kirocrew.other")
    reader.shutdown()
    collector.shutdown()
    collector.server_close()
    thread.join(timeout=10)


def _stamp():
    path = beacon.config_dir() / beacon.APP_PRESENT_STAMP_FILE
    return path.read_text() if path.exists() else None


def test_a_lost_export_is_recorded_again_the_same_day(wire):
    """Export 1 is refused (no token): the day stays open, and the next pass sends the rows."""
    collector, flush, _ = wire
    collector.statuses[:] = [401, 200]
    assert app_present.record_today() == 3
    assert _stamp() is None  # nothing has left the machine yet
    flush()
    assert collector.posts == 1
    assert _stamp() is None  # the export was refused: the rows are lost
    assert app_present.record_today() == 3  # so the same day records them again
    flush()
    assert collector.posts == 2
    assert _stamp() == "2026-11-20"
    assert app_present.record_today() == 0


def test_a_restart_after_a_delivered_export_records_nothing(wire):
    collector, flush, _ = wire
    assert app_present.record_today() == 3
    flush()
    assert _stamp() == "2026-11-20"
    app_present._pending = None  # a new process starts with no memory of the pass
    assert app_present.record_today() == 0
    flush()
    assert collector.posts == 1


def test_a_successful_export_without_the_rows_does_not_stamp(wire):
    """The refused export took the rows with it; a later export of other metrics must not stamp."""
    collector, flush, emit_other = wire
    collector.statuses[:] = [401, 200]
    app_present.record_today()
    flush()
    emit_other()
    flush()
    assert collector.posts == 2
    assert _stamp() is None


def test_an_export_collected_before_the_pass_does_not_stamp_it(wire):
    """A success that left before the pass recorded its rows cannot have carried them."""
    collector, flush, _ = wire
    app_present.record_today()
    day_, recorded_ns = app_present._pending
    app_present._pending = (day_, recorded_ns + 60_000_000_000)  # the pass is after the flush
    flush()
    assert collector.posts == 1
    assert _stamp() is None


def test_an_install_with_no_apps_waits_for_an_export_to_carry_the_arm_point(wire, monkeypatch):
    """No app rows still leaves the arm point to deliver: the day is stamped on its export."""
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda: [])
    collector, flush, _ = wire
    collector.statuses[:] = [401, 200]
    assert app_present.record_today() == 0
    assert _stamp() is None
    flush()
    assert _stamp() is None  # the export was refused, so the arm point is lost
    assert app_present.record_today() == 0
    flush()
    assert collector.posts == 2
    assert _stamp() == "2026-11-20"


def test_app_rows_are_not_sent_again_while_the_arm_point_is_still_owed(wire, monkeypatch):
    """An export that carried the app rows but not the arm point keeps the day open for the arm point only."""
    collector, flush, _ = wire
    real_record = app_present.tips_arm.record
    monkeypatch.setattr(app_present.tips_arm, "record", lambda: True)  # owed, but never emitted
    assert app_present.record_today() == 3
    flush()
    assert _stamp() is None  # the arm point has not left the machine
    monkeypatch.setattr(app_present.tips_arm, "record", real_record)
    assert (
        app_present.record_today() == 0
    )  # the rows were carried: only the arm point is recorded again
    flush()
    assert _stamp() == "2026-11-20"
    assert app_present.record_today() == 0


def test_two_exporters_confirming_at_once_keep_both_confirmations(day, monkeypatch):
    """A callback that finishes while another is between its read and its write is not erased."""
    from opentelemetry.sdk.metrics.export import MetricExportResult

    both = frozenset({fu.APP_PRESENT, fu.TIPS_ARM})
    app_present._pending = ("2026-11-20", 0)
    app_present._required = both

    def other_exporter_lands_first(data, ns, wanted):
        app_present._confirmed = ("2026-11-20", frozenset({fu.APP_PRESENT}))
        return frozenset({fu.TIPS_ARM})

    monkeypatch.setattr(app_present, "_carried_families", other_exporter_lands_first)
    app_present._note_export(object(), MetricExportResult.SUCCESS)
    assert _stamp() == "2026-11-20"


def test_no_destination_stamps_at_once(day, rec, monkeypatch):
    """Without a network destination there is nothing to wait for: the old behavior."""
    monkeypatch.setattr("kiro_crew.metrics.provider.live_recorder_state", lambda: (True, False))
    assert app_present.record_today() == 3
    assert _stamp() == "2026-11-20"


def test_an_export_that_never_carries_the_rows_stops_the_retries(wire):
    """A destination that cannot carry app.present (an allowlist without it) costs a bounded number of rows."""
    collector, flush, _ = wire
    for _ in range(app_present.MAX_PASSES_PER_DAY):
        assert app_present.record_today() == 3
    assert _stamp() == "2026-11-20"
    assert app_present.record_today() == 0
