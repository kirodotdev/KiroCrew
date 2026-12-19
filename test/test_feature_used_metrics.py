"""``kirocrew.feature.used``: one point per home, per feature, per local day of use.

Driven through the real milestones queue, state file and lock, and, where a test
says "recorded" or "sent", the real provider and recorder with the build's Kiro
telemetry destination pointed at a loopback receiver. The clock and the local day
are stubbed in every test (``clock``), and each test starts as a new process
(``conftest_resets_feature_days``).

The outcomes, each a named test:

a. usage data off by any switch: nothing recorded, sent or written to the new
   state keys, also for an operation queued before the switch;
b. at most one point per home, per feature, per local day, across restarts and
   across two processes on one home; ``use=first`` once ever per feature;
c. a home that existed before this counter is never read as new;
d. every point carries only the closed fields with closed values;
e. the build's Kiro destination receives the points the machine recorded,
   with the four closed fields and the destination's own two labels only;
f. 1,000 calls for one feature in one day queue one operation.
"""

from __future__ import annotations

import contextvars
import gzip
import http.server
import json
import socketserver
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew import beacon, feature_days, milestones, skills_body_reads, webhooks
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.metrics import kiro_export
from kiro_crew.metrics import provider as pm
from kiro_crew.metrics import turn_completed, voice
from kiro_crew.metrics.recorder import MetricsRecorder
from kiro_crew.platform.defaults import DefaultTelemetryProvider
from kiro_crew.testing.links import make_dir_link

_ENV_VARS = (
    "KIROCREW_TELEMETRY",
    "KIROCREW_TELEMETRY_DISABLED",
    "DO_NOT_TRACK",
    "OTEL_EXPORTER_OTLP_HEADERS",
    "OTEL_EXPORTER_OTLP_METRICS_HEADERS",
    *beacon._CI_ENV_VARS,
)

_NEW_STATE = {"first_start": {}, "tracking_since": "", "feature_days": {}}


class _Clock:
    """The one clock: wall seconds for ``age`` and the local day for dates."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0
        self.today = date(2027, 1, 4)

    def days(self, n: int) -> None:
        self.now += n * 86400
        self.today += timedelta(days=n)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(feature_days, "_now", lambda: c.now)
    monkeypatch.setattr(feature_days, "_today", lambda: c.today)
    monkeypatch.setattr(milestones, "local_today", lambda: c.today)
    return c


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock) -> Path:
    """A new, private data home with no telemetry env vars and milestones allowed."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(milestones, "_catalog_cache", None)
    # No platform context is installed in a unit test, and the first flush runs
    # the backfill probes: keep both off the real policy and audit log.
    monkeypatch.setattr(milestones, "_policy_permits", lambda: True)
    monkeypatch.setattr(milestones, "_probe", lambda _signal: False)
    _write_config(tmp_path)
    return tmp_path


def _write_config(home: Path, *, telemetry: "dict | None" = None) -> None:
    doc = {"telemetry": {"export_interval_seconds": 3600, **(telemetry or {})}}
    (home / "config.json").write_text(json.dumps(doc), encoding="utf-8")


class _Consent:
    on = True


@pytest.fixture
def consent(monkeypatch: pytest.MonkeyPatch) -> type[_Consent]:
    """Usage data, as ``milestones._recommendation_consent`` reads it, switchable."""
    _Consent.on = True
    monkeypatch.setattr(milestones, "_recommendation_consent", lambda: _Consent.on)
    return _Consent


@pytest.fixture
def points(home, consent, monkeypatch: pytest.MonkeyPatch) -> "list[dict]":
    """Every ``kirocrew.feature.used`` point emitted, with no recorder built."""
    seen: "list[dict]" = []

    def spy(name, attrs):
        if name == feature_days.FEATURE_USED:
            seen.append(dict(attrs))

    monkeypatch.setattr("kiro_crew.metrics.events.emit_counter", spy)
    monkeypatch.setattr(milestones, "emit_counter", spy)
    return seen


def _state(home: Path) -> dict:
    """The three feature-day keys as they are on disk (the empty form when absent)."""
    path = home / "milestones.json"
    raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {key: raw.get(key, empty) for key, empty in _NEW_STATE.items()}


def _new_process() -> None:
    feature_days.reset_for_testing()


def _use(feature: str) -> None:
    feature_days.record_feature(feature)


def _features(seen: "list[dict]") -> "list[tuple[str, str]]":
    return [(p["feature"], p["use"]) for p in seen]


# ── a. usage data off ─────────────────────────────────────────────────────────


def test_an_op_queued_before_an_opt_out_writes_and_sends_nothing(home, points, consent):
    # Hold the queue, as an executor flush that has not run yet does.
    with patch.object(milestones, "_flush_scheduled", True):
        _use("chat")
        assert len(milestones._pending) == 1
        consent.on = False
        milestones._flush()

    assert points == []
    assert _state(home) == _NEW_STATE

    # On again the same day: the feature is counted, so the opt-out cost no day.
    consent.on = True
    _use("chat")
    assert _features(points) == [("install", "first"), ("chat", "first")]


def test_consent_flipping_mid_day_keeps_no_date_for_the_off_period(home, points, consent, clock):
    _use("chat")
    clock.days(1)
    consent.on = False
    _use("chat")
    _use("subagent")
    clock.days(1)
    consent.on = True
    _use("chat")

    days = _state(home)["feature_days"]
    first, third = date(2027, 1, 4).isoformat(), date(2027, 1, 6).isoformat()
    assert days["chat"]["dates"] == [first, third]
    assert "subagent" not in days
    assert _features(points) == [("install", "first"), ("chat", "first"), ("chat", "again")]


def test_milestones_policy_denied_counts_nothing(home, points, monkeypatch):
    monkeypatch.setattr(milestones, "_policy_permits", lambda: False)
    _use("chat")
    milestones.record_user_turn(mate_thread=False, crew_mode=False)
    assert points == []
    assert not (home / "milestones.json").exists()


# ── b. one point per feature per local day ────────────────────────────────────


def test_one_point_per_feature_per_local_day_across_restarts_and_processes(home, points, clock):
    for _ in range(3):
        _use("chat")
    _new_process()  # a restart
    _use("chat")
    _new_process()  # a second process on the same home, same day
    _use("chat")
    assert _features(points) == [("install", "first"), ("chat", "first")]

    clock.days(1)
    _use("chat")
    _new_process()
    _use("chat")
    clock.days(1)
    _use("chat")
    assert _features(points)[2:] == [("chat", "again"), ("chat", "again")]


def test_each_feature_has_its_own_first_day(home, points, clock):
    _use("chat")
    clock.days(2)
    _use("subagent")
    _use("chat")
    assert _features(points) == [
        ("install", "first"),
        ("chat", "first"),
        ("subagent", "first"),
        ("chat", "again"),
    ]


# ── c. homes that existed before ──────────────────────────────────────────────


def _install_id(home: Path) -> None:
    (home / beacon.INSTALL_ID_FILE).write_text("0" * 32, encoding="utf-8")


def _milestones_file(home: Path) -> None:
    (home / "milestones.json").write_text(json.dumps({"version": 1}), encoding="utf-8")


def _dashboard_chat(home: Path) -> None:
    sessions = home / "sessions"
    sessions.mkdir()
    header = json.dumps({"_type": "metadata"}) + "\n"
    (sessions / "dashboard_chat-1-1.jsonl").write_text(header, encoding="utf-8")


@pytest.mark.parametrize(
    "existed",
    [
        pytest.param([_install_id], id="install_id_only"),
        pytest.param([_milestones_file], id="milestones_file_only"),
        pytest.param([_dashboard_chat], id="dashboard_chat_only"),
        pytest.param([_install_id, _milestones_file, _dashboard_chat], id="all_three"),
    ],
)
def test_a_home_that_existed_before_is_never_read_as_new(home, points, existed):
    for make in existed:
        make(home)
    _use("chat")
    assert points == [{"feature": "chat", "use": "first", "age": "unknown", "days_28": "unknown"}]
    assert _state(home)["first_start"] == {}  # no process decided a start


def test_a_new_home_sends_install_once_and_ages_from_its_start(home, points, clock):
    _use("chat")
    clock.now += 20 * 60
    _use("subagent")
    _new_process()
    clock.days(3)
    _use("chat")
    assert points == [
        {"feature": "install", "use": "first", "age": "lt_15m", "days_28": "1"},
        {"feature": "chat", "use": "first", "age": "lt_15m", "days_28": "1"},
        {"feature": "subagent", "use": "first", "age": "15m_1h", "days_28": "1"},
        {"feature": "chat", "use": "again", "age": "2d_7d", "days_28": "2_3"},
    ]


def _crons_file(home: Path) -> None:
    (home / "crons.json").write_text("[]", encoding="utf-8")


def _cron_store_file(home: Path) -> None:
    (home / "cron-store").mkdir()
    (home / "cron-store" / "crons.json").write_text("[]", encoding="utf-8")


def _channel_chat(home: Path) -> None:
    (home / "sessions").mkdir(exist_ok=True)
    (home / "sessions" / "slack_C0123.jsonl").write_text('{"role":"user"}\n', encoding="utf-8")


def _incognito_chat(home: Path) -> None:
    (home / "sessions").mkdir(exist_ok=True)
    header = json.dumps({"_type": "metadata", "memory_mode": "incognito"}) + "\n"
    (home / "sessions" / "dashboard_chat-2-2.jsonl").write_text(header, encoding="utf-8")


def _archived_segment(home: Path) -> None:
    archive = home / "sessions" / "archive"
    archive.mkdir(parents=True)
    (archive / "cron_daily.1.jsonl").write_text('{"role":"user"}\n', encoding="utf-8")


def _milestones_lock_only(home: Path) -> None:
    (home / "milestones.json.lock").write_bytes(b"")


def _dangling_install_id(home: Path) -> None:
    # A junction on Windows, so no symlink privilege is needed; then the target goes.
    target = home / "gone"
    target.mkdir()
    make_dir_link(home / beacon.INSTALL_ID_FILE, target)
    target.rmdir()


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(_crons_file, id="schedules"),
        pytest.param(_cron_store_file, id="schedules-in-the-store-directory"),
        pytest.param(_channel_chat, id="channel_chat"),
        pytest.param(_incognito_chat, id="incognito_chat"),
        pytest.param(_archived_segment, id="archived_transcript"),
        pytest.param(_milestones_lock_only, id="milestones_lock_left_behind"),
        pytest.param(_dangling_install_id, id="dangling_install_id_link"),
    ],
)
def test_a_trace_of_earlier_use_marks_the_home_as_not_new(home, points, make):
    make(home)
    _use("chat")
    assert _features(points) == [("chat", "first")]
    assert _state(home)["first_start"] == {}  # no process decided a start


def test_a_home_used_with_usage_data_off_before_milestones_existed_is_not_new(home, points):
    """Memory, schedules, a channel chat and an incognito chat; no install id."""
    sqlite3.connect(home / "memory.db").close()
    _crons_file(home)
    _channel_chat(home)
    _incognito_chat(home)
    (home / "workspace" / "memory").mkdir(parents=True)
    (home / "workspace" / "memory" / "preferences.md").write_text("x\n", encoding="utf-8")
    _use("chat")
    assert _state(home)["first_start"] == {}  # no process decided a start
    assert ("install", "first") not in _features(points)


def test_a_process_that_started_with_usage_data_off_reads_its_home_as_not_new(
    home, points, consent
):
    _write_config(home, telemetry={"enabled": False})
    consent.on = False
    milestones.load()  # this process's first read takes the reading
    milestones.record_user_turn(mate_thread=False, crew_mode=False)
    assert (home / "milestones.json").exists()
    # Switched on later, in the same process.
    _write_config(home, telemetry={"enabled": True})
    consent.on = True
    _use("chat")
    assert _state(home)["first_start"] == {}  # no process decided a start
    assert ("install", "first") not in _features(points)


def test_what_a_first_boot_writes_leaves_a_new_home_new(home, points):
    """The files a first gateway boot writes before the reading are no sign of use."""
    sqlite3.connect(home / "memory.db").close()
    (home / "sessions" / ".index").mkdir(parents=True)
    sqlite3.connect(home / "sessions" / ".index" / "session_index.db").close()
    (home / "tasks").mkdir()
    sqlite3.connect(home / "tasks" / "tasks.db").close()
    (home / "workspace" / "memory").mkdir(parents=True)
    (home / "workspace" / "memory" / "preferences.md").write_text("x\n", encoding="utf-8")
    (home / "config.json.bak").write_text("{}", encoding="utf-8")
    (home / "config.json.lock").write_bytes(b"")
    (home / "config-provenance").mkdir()
    _use("chat")
    _new_process()
    _use("chat")
    assert _features(points) == [("install", "first"), ("chat", "first")]


def test_a_home_that_left_only_config_files_reads_as_new(home, points):
    """The named limit: config load writes these on a new home too."""
    (home / "config.json.bak").write_text("{}", encoding="utf-8")
    (home / "config.json.lock").write_bytes(b"")
    (home / "config-provenance").mkdir()
    (home / "connections_ui_migrated.json").write_text("{}", encoding="utf-8")
    _use("chat")
    assert _features(points)[0] == ("install", "first")


def test_a_new_home_is_still_new_when_the_beacon_mints_the_id_first(home, points):
    """Whoever mints the install id reads the home first."""
    assert beacon.install_id(create=True)
    assert (home / beacon.INSTALL_ID_FILE).exists()
    _use("chat")
    assert _features(points) == [("install", "first"), ("chat", "first")]


def _process(reading: "bool | None" = None) -> None:
    """Another process on the same home; *reading* stands in for one it took earlier."""
    feature_days.reset_for_testing()
    if reading is not None:
        feature_days._home_new_at_start = reading


def _installs(seen: "list[dict]") -> int:
    return sum(1 for p in seen if p["feature"] == "install")


@pytest.mark.parametrize("not_new_counts_first", [True, False], ids=["not_new_first", "new_first"])
def test_two_processes_on_a_fresh_home_send_install_once_in_either_order(
    home, points, not_new_counts_first
):
    _process()
    beacon.install_id(create=True)  # A mints the id: it read the home as new
    assert feature_days._home_new_at_start is True
    _process()
    milestones.load()  # B starts after the mint: it reads the home as not new
    assert feature_days._home_new_at_start is False

    def b_counts() -> None:
        _process(False)
        _use("chat")
        _use("memory_recall")

    def a_counts() -> None:
        _process(True)
        _use("chat")
        _use("subagent")

    for step in (b_counts, a_counts) if not_new_counts_first else (a_counts, b_counts):
        step()
    assert _state(home)["first_start"]["known"] is True
    assert _installs(points) == 1
    ages = {(p["feature"], p["age"]) for p in points}
    if not_new_counts_first:
        # B counted before the start was set: its points carry no age.
        assert ages == {
            ("chat", "unknown"),
            ("memory_recall", "unknown"),
            ("install", "lt_15m"),
            ("subagent", "lt_15m"),
        }
    else:
        assert {age for _, age in ages} == {"lt_15m"}


def test_of_three_processes_two_that_read_new_still_send_install_once(home, points):
    _process()
    milestones.load()  # A reads the empty home as new
    _process()
    milestones.load()  # so does C, before anything is written
    _process()
    beacon.install_id(create=True)  # B mints: B read new too
    _process()
    milestones.load()  # D starts after the mint
    assert feature_days._home_new_at_start is False
    for reading, feature in ((False, "chat"), (True, "subagent"), (True, "lesson"), (True, "chat")):
        _process(reading)
        _use(feature)
    assert _state(home)["first_start"]["known"] is True
    assert _installs(points) == 1
    assert _features(points) == [
        ("chat", "first"),
        ("install", "first"),
        ("subagent", "first"),
        ("lesson", "first"),
    ]


def test_the_new_reader_counting_days_later_ages_from_its_own_first_count(home, points, clock):
    _process()
    beacon.install_id(create=True)  # A reads new
    _process(False)
    _use("chat")  # B, on day 0
    clock.days(3)
    _process(True)
    _use("subagent")  # A, three days later: it sets the start now
    clock.days(1)
    _process(False)
    _use("chat")  # B again, a day after the start
    assert points == [
        {"feature": "chat", "use": "first", "age": "unknown", "days_28": "unknown"},
        {"feature": "install", "use": "first", "age": "lt_15m", "days_28": "1"},
        {"feature": "subagent", "use": "first", "age": "lt_15m", "days_28": "1"},
        {"feature": "chat", "use": "again", "age": "1d_2d", "days_28": "2_3"},
    ]


def test_a_fresh_home_whose_new_reader_never_counts_sends_no_install(home, points, clock):
    """The named limit: a first boot that ends before any use, then a restart."""
    _process()
    beacon.install_id(create=True)  # the first process reads new, mints, and exits
    _process()
    _use("chat")  # the next process finds the id
    clock.days(1)
    _process()
    _use("chat")
    assert _installs(points) == 0
    assert _state(home)["first_start"] == {}
    assert {p["age"] for p in points} == {"unknown"}


def test_an_existing_home_stays_undecided_across_processes_and_days(home, points, clock):
    _crons_file(home)
    for _ in range(3):
        _process()
        _use("chat")
        _use("subagent")
        clock.days(1)
    assert _installs(points) == 0
    assert _state(home)["first_start"] == {}
    assert {p["age"] for p in points} == {"unknown"}


@pytest.mark.parametrize("content", [b"", b"not-a-valid-id\n"], ids=["empty", "garbage"])
def test_a_corrupt_install_id_file_marks_the_home_as_not_new(home, points, content):
    (home / beacon.INSTALL_ID_FILE).write_bytes(content)
    fresh = beacon.install_id(create=True)  # the recorder's mint replaces it
    assert len(fresh) == 32
    _use("chat")
    assert _installs(points) == 0
    assert _state(home)["first_start"] == {}


def test_a_read_only_id_call_leaves_a_corrupt_file_for_the_next_process(home, points):
    path = home / beacon.INSTALL_ID_FILE
    path.write_bytes(b"not-a-valid-id")
    assert beacon.install_id(create=False) == ""
    assert path.read_bytes() == b"not-a-valid-id"
    _process()
    _use("chat")
    assert _installs(points) == 0


def test_the_install_id_is_read_before_the_recorder_mints_it(home, consent):
    """The recorder build's mint reads the home before ``beacon.install_id`` creates the file."""
    with patch.object(pm, "_default_metrics_dir", return_value=home / "metrics"):
        with patch("kiro_crew.sel.sel"), patch.object(pm, "_policy_ceiling", lambda: None):
            with patch.object(pm, "_telemetry_provider", DefaultTelemetryProvider):
                pm.reset_for_testing()
                try:
                    assert pm.get_recorder().enabled
                finally:
                    pm.reset_for_testing()
    assert (home / beacon.INSTALL_ID_FILE).exists()
    assert feature_days._home_new_at_start is True


def test_an_upgraded_home_sends_days_28_unknown_until_its_28th_day(home, points, clock):
    _install_id(home)
    for _ in range(28):
        _use("chat")
        _new_process()
        clock.days(1)
    buckets = [p["days_28"] for p in points]
    assert buckets[:27] == ["unknown"] * 27
    assert buckets[27] == "15_28"
    assert {p["age"] for p in points} == {"unknown"}


def test_a_deleted_state_file_reads_first_again_with_no_age(home, points, clock):
    _use("chat")
    _install_id(home)  # what the recorder build mints while usage data is on
    (home / "milestones.json").unlink()
    _new_process()
    clock.days(1)
    _use("chat")
    assert points[-1] == {"feature": "chat", "use": "first", "age": "unknown", "days_28": "unknown"}
    assert [p["feature"] for p in points].count("install") == 1


# ── the clock ─────────────────────────────────────────────────────────────────


def test_age_bucket_edges():
    st = {"first_start": {"known": True, "at": 1000.0}}
    cases = {
        0: "lt_15m",
        15 * 60 - 1: "lt_15m",
        15 * 60: "15m_1h",
        3600: "1h_1d",
        86400: "1d_2d",
        2 * 86400: "2d_7d",
        7 * 86400: "7d_30d",
        30 * 86400: "30d_90d",
        90 * 86400: "gt_90d",
    }
    for elapsed, label in cases.items():
        assert feature_days.age_bucket(st, 1000.0 + elapsed) == label, elapsed
    assert feature_days.age_bucket({"first_start": {"known": False}}, 5000.0) == "unknown"


def test_a_clock_moved_back_reads_unknown_age(home, points, clock):
    _use("chat")
    clock.now -= 3600
    clock.days(1)
    clock.now -= 2 * 86400
    _use("chat")
    assert points[-1]["age"] == "unknown"


def test_dates_more_than_a_day_ahead_are_dropped_when_the_clock_comes_back(home, points, clock):
    clock.days(5)
    _use("chat")
    clock.days(-5)
    _new_process()
    _use("chat")
    dates = _state(home)["feature_days"]["chat"]["dates"]
    assert dates == [clock.today.isoformat()]


def test_a_time_zone_step_west_never_counts_a_date_twice(home, points, clock):
    _use("chat")
    counted = clock.today
    clock.today -= timedelta(days=1)  # the configured zone moved west
    _new_process()
    _use("chat")
    clock.today = counted
    _new_process()
    _use("chat")
    dates = _state(home)["feature_days"]["chat"]["dates"]
    assert dates == [(counted - timedelta(days=1)).isoformat(), counted.isoformat()]
    assert [p["feature"] for p in points].count("chat") == 2


# ── d. closed fields only ─────────────────────────────────────────────────────


def test_every_point_carries_only_closed_fields(home, points, clock):
    for step in range(40):
        for feature in feature_days.COUNTED_FEATURES:
            _use(feature)
        _use("not-a-feature")
        _new_process()
        clock.days(1 + step % 3)
    assert points
    lists = {
        "feature": feature_days.FEATURE_VALUES,
        "use": feature_days.USE_VALUES,
        "age": feature_days.AGE_VALUES,
        "days_28": feature_days.DAYS28_VALUES,
    }
    for point in points:
        assert set(point) == set(lists)
        for key, value in point.items():
            assert value in lists[key], (key, value)
    assert "not-a-feature" not in {p["feature"] for p in points}


def test_an_unchecked_value_is_closed_at_the_emit_site():
    closed = feature_days.closed_point_attrs(
        {"feature": "chat", "use": "first", "age": "1700000000", "days_28": 5, "path": "/x"}
    )
    assert closed == {"feature": "chat", "use": "first", "age": "other", "days_28": "other"}


class _EqualsAnything(str):
    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = str.__hash__


def test_only_an_exact_str_passes_a_closed_check(home, points):
    sly = _EqualsAnything("private-project-name")
    closed = feature_days.closed_point_attrs(
        {"feature": sly, "use": sly, "age": sly, "days_28": sly}
    )
    assert closed == {"feature": "other", "use": "other", "age": "other", "days_28": "other"}
    _use(sly)
    assert points == []
    assert not (home / "milestones.json").exists()


@pytest.mark.parametrize("value", [["completed"], {"outcome": "completed"}, {"completed"}])
def test_the_webhook_and_milestone_hooks_never_raise_on_an_unhashable_value(home, points, value):
    webhooks.count_request(value)
    milestones.record(value)
    assert points == []


class _UnhashableStr(str):
    __hash__ = None  # type: ignore[assignment]


def test_the_milestone_hook_never_raises_on_an_unhashable_str_subclass(home, points):
    milestones.record(_UnhashableStr("widgets"))
    assert points == []


def test_every_outcome_that_counts_a_webhook_day_survives_the_outcome_fold():
    assert {webhooks.metric_outcome(o) for o in webhooks.FEATURE_DAY_OUTCOMES} == set(
        webhooks.FEATURE_DAY_OUTCOMES
    )


def test_a_hand_edited_state_file_is_read_back_closed(home):
    (home / "milestones.json").write_text(
        json.dumps(
            {
                "first_start": {"known": True, "at": "yesterday"},
                "tracking_since": "soon",
                "feature_days": {
                    "chat": {
                        "first": "2027-01-01",
                        "dates": ["2027-01-02", "bad", 7, "2027-01-02"],
                    },
                    "my-secret-project": {"first": "2027-01-01", "dates": []},
                    "subagent": {"first": "nope", "dates": ["2027-01-02"]},
                },
            }
        ),
        encoding="utf-8",
    )
    st = milestones.load()
    assert st["first_start"] == {"known": False}
    assert st["tracking_since"] == ""
    assert st["feature_days"] == {"chat": {"first": "2027-01-01", "dates": ["2027-01-02"]}}


# ── e. what the Kiro destination receives ─────────────────────────────────────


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
def receiver(home, monkeypatch: pytest.MonkeyPatch):
    """A loopback listener standing in for the Kiro telemetry endpoint."""
    server = _LoopbackServer(("127.0.0.1", 0), _Handler)
    server.received = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    monkeypatch.setattr(kiro_export, "ENDPOINT", f"http://{host}:{port}/v1/metrics")
    monkeypatch.setattr(kiro_export, "_suppressed_for_tests", False)
    monkeypatch.setattr(kiro_export, "_session", None)
    monkeypatch.setattr(pm, "_telemetry_provider", DefaultTelemetryProvider)
    monkeypatch.setattr(pm, "_policy_ceiling", lambda: None)
    pm.reset_for_testing()
    try:
        yield server
    finally:
        pm.reset_for_testing()
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


@contextmanager
def _gateway_run(home: Path):
    """One gateway process: built on entry, flushed and stopped on exit."""
    with patch.object(pm, "_default_metrics_dir", return_value=home / "metrics"):
        with patch("kiro_crew.sel.sel"):
            pm.get_recorder()
            try:
                yield
                if pm._provider is not None:
                    pm._provider.force_flush()
            finally:
                pm.reset_for_testing()


def _a_working_day() -> None:
    """A person chats, recalls a memory and opens an App, as the hooks record them."""
    milestones.record_user_turn(mate_thread=False, crew_mode=False)
    fu.record_memory_recalled("tool", hit=True)
    fu.record_app_opened("some-app", "page")


def _recorded(home: Path) -> "list[dict]":
    """Every feature-day point the local JSONL shards recorded."""
    found: "list[dict]" = []
    for shard in sorted((home / "metrics").glob("metrics-*.jsonl")):
        for line in shard.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            for rm in json.loads(line).get("resource_metrics") or []:
                for sm in rm.get("scope_metrics") or []:
                    for metric in sm.get("metrics") or []:
                        if metric["name"] != feature_days.FEATURE_USED:
                            continue
                        for point in (metric.get("data") or {}).get("data_points") or []:
                            found.append(dict(point.get("attributes") or {}))
    return found


def _sent_metrics(server) -> "list":
    from opentelemetry.proto.collector.metrics.v1 import metrics_service_pb2

    found: list = []
    for body in server.received:
        request = metrics_service_pb2.ExportMetricsServiceRequest()
        request.ParseFromString(body)
        for rm in request.resource_metrics:
            for sm in rm.scope_metrics:
                found.extend((sm.scope.name, metric) for metric in sm.metrics)
    return found


def _sent_names(server) -> "set[str]":
    return {metric.name for _, metric in _sent_metrics(server)}


def _sent_points(server) -> "list[dict]":
    """Every feature-day point the receiver decoded, attributes as plain strings."""
    return [
        {kv.key: kv.value.string_value for kv in point.attributes}
        for _, metric in _sent_metrics(server)
        if metric.name == feature_days.FEATURE_USED
        for point in metric.sum.data_points
    ]


def test_recorded_on_the_machine_and_sent_to_the_kiro_destination(home, receiver):
    with _gateway_run(home):
        _a_working_day()

    recorded = _recorded(home)
    assert {(p["feature"], p["use"]) for p in recorded} == {
        ("install", "first"),
        ("chat", "first"),
        ("memory_recall", "first"),
        ("app_open", "first"),
    }
    for point in recorded:
        assert set(point) == {"feature", "use", "age", "days_28"}
    assert fu.ONBOARDING_STEP in _sent_names(receiver)
    sent = _sent_points(receiver)
    # What the machine recorded, point for point, under the kiro_crew scope ...
    assert sorted((p["feature"], p["use"]) for p in sent) == sorted(
        (p["feature"], p["use"]) for p in recorded
    )
    assert {
        scope for scope, m in _sent_metrics(receiver) if m.name == feature_days.FEATURE_USED
    } == {pm._SCOPE}
    # ... with the four closed fields, plus only the labels the destination adds.
    for point in sent:
        assert {"feature", "use", "age", "days_28", kiro_export.CLIENT_TYPE_KEY} <= set(point)
        assert set(point) <= {
            "feature",
            "use",
            "age",
            "days_28",
            kiro_export.CLIENT_TYPE_KEY,
            kiro_export.MACHINE_ID_KEY,
        }


@pytest.mark.parametrize(
    "switch",
    [
        "written_false",
        "KIROCREW_TELEMETRY=0",
        "DO_NOT_TRACK=1",
        "DO_NOT_TRACK=true",
        "KIROCREW_TELEMETRY_DISABLED=1",
    ],
)
def test_usage_data_off_by_any_switch_records_sends_and_stores_nothing(
    home, receiver, monkeypatch, switch
):
    if switch == "written_false":
        _write_config(home, telemetry={"enabled": False})
    else:
        name, value = switch.split("=")
        monkeypatch.setenv(name, value)

    with _gateway_run(home):
        _a_working_day()

    assert _recorded(home) == []
    assert receiver.received == []
    assert _state(home) == _NEW_STATE


# ── f. hot paths ──────────────────────────────────────────────────────────────


_PAUSE = feature_days._RETRY_PAUSE_SECONDS


def _fail_saves(monkeypatch: pytest.MonkeyPatch, times: int, *, after_write: bool = False):
    """Make the next *times* saves raise; *after_write* replaces the file first."""
    real_save = milestones._save
    left = [times]

    def save(st):
        if left[0] > 0:
            left[0] -= 1
            if after_write:
                real_save(st)
            raise OSError("No space left on device")
        real_save(st)

    monkeypatch.setattr(milestones, "_save", save)
    return left


def _count_locked_writes(monkeypatch: pytest.MonkeyPatch) -> "list[int]":
    real_lock = milestones._file_lock
    attempts: "list[int]" = []

    @contextmanager
    def counting_lock():
        attempts.append(1)
        with real_lock():
            yield

    monkeypatch.setattr(milestones, "_file_lock", counting_lock)
    return attempts


def test_a_failed_save_releases_the_day_so_the_next_use_counts(home, points, monkeypatch, clock):
    _fail_saves(monkeypatch, 1)
    _use("chat")
    assert points == []  # nothing is published for a write that did not land
    assert not (home / "milestones.json").exists()
    assert "chat" not in feature_days._counted
    clock.now += _PAUSE + 1  # the disk recovered, the same day
    _use("chat")
    assert _features(points) == [("install", "first"), ("chat", "first")]
    assert _state(home)["feature_days"]["chat"]["dates"] == ["2027-01-04"]
    _use("chat")
    assert len(points) == 2  # claimed again once it is on disk


@pytest.mark.parametrize("broken", ["disk_full", "unreadable_file"])
def test_while_saves_keep_failing_hot_paths_cost_one_locked_write_a_pause(
    home, points, monkeypatch, clock, broken
):
    if broken == "disk_full":
        _fail_saves(monkeypatch, 10**6)
    else:
        (home / "milestones.json").write_text("{not json", encoding="utf-8")
    attempts = _count_locked_writes(monkeypatch)
    hot = ("schedule_run", "subagent", "skill_custom", "chat")
    for _ in range(1000):
        for feature in hot:
            _use(feature)
        clock.now += 0.01  # 4,000 uses over 10 seconds
    assert len(attempts) == 1
    assert feature_days._counted == set()  # no claim survives the failed save
    clock.now += _PAUSE
    for _ in range(1000):
        _use("subagent")
    assert len(attempts) == 2  # one more attempt after the pause, then paused again
    assert points == []


def test_a_policy_drop_releases_the_claim(home, points, monkeypatch, clock):
    monkeypatch.setattr(milestones, "_policy_permits", lambda: False)
    _use("chat")
    assert feature_days._counted == set()
    assert not (home / "milestones.json").exists()
    monkeypatch.setattr(milestones, "_policy_permits", lambda: True)
    _use("chat")
    assert points == []  # still inside the pause
    clock.now += _PAUSE + 1
    _use("chat")
    assert _features(points) == [("install", "first"), ("chat", "first")]


def test_an_op_that_raises_releases_its_claim(home, points, monkeypatch, clock):
    real_settle = feature_days._settle_start
    left = [1]

    def settle(*args):
        if left[0]:
            left[0] -= 1
            raise RuntimeError("boom")
        real_settle(*args)

    monkeypatch.setattr(feature_days, "_settle_start", settle)
    _use("chat")
    assert points == []
    assert feature_days._counted == set()
    clock.now += _PAUSE + 1
    _use("chat")
    assert _features(points) == [("install", "first"), ("chat", "first")]


def test_a_submit_that_raises_releases_the_claim(home, points, monkeypatch, clock):
    real_submit = milestones._submit
    left = [1]

    def submit(op):
        if left[0]:
            left[0] -= 1
            raise RuntimeError("boom")
        real_submit(op)

    monkeypatch.setattr(milestones, "_submit", submit)
    _use("chat")
    assert feature_days._counted == set()
    clock.now += _PAUSE + 1
    _use("chat")
    assert _features(points) == [("install", "first"), ("chat", "first")]


def test_a_save_that_raises_after_replacing_the_file_sends_no_second_point(
    home, points, monkeypatch, clock
):
    _fail_saves(monkeypatch, 1, after_write=True)
    _use("chat")
    assert points == []  # the write landed but was reported failed: nothing published
    assert _state(home)["feature_days"]["chat"]["dates"] == ["2027-01-04"]
    clock.now += _PAUSE + 1
    _use("chat")
    _use("chat")
    assert points == []  # the date is on disk, so the day is not counted twice
    assert _state(home)["feature_days"]["chat"]["dates"] == ["2027-01-04"]
    assert _state(home)["first_start"]["known"] is True
    clock.days(1)
    _use("chat")
    assert _features(points) == [("chat", "again")]


def test_a_clock_moved_back_ends_the_pause(home, points, monkeypatch, clock):
    _fail_saves(monkeypatch, 1)
    _use("chat")
    clock.now -= 3 * _PAUSE
    _use("chat")
    assert _features(points) == [("install", "first"), ("chat", "first")]


def test_a_thousand_calls_in_one_day_queue_one_operation(home, consent, monkeypatch, clock):
    queued: list = []
    monkeypatch.setattr(milestones, "_submit", queued.append)
    for _ in range(1000):
        _use("subagent")
    assert len(queued) == 1
    clock.days(1)
    for _ in range(1000):
        _use("subagent")
    assert len(queued) == 2


# ── the hooks ─────────────────────────────────────────────────────────────────


@pytest.fixture
def counted(home, consent, monkeypatch: pytest.MonkeyPatch) -> "list[str]":
    """The features each hook asks to count, with no recorder and no state write."""
    seen: "list[str]" = []

    def op(feature, _today):
        seen.append(feature)
        return lambda st, now, events: None

    monkeypatch.setattr(feature_days, "_op_feature_day", op)
    monkeypatch.setattr("kiro_crew.metrics.events.emit_counter", lambda name, attrs: None)
    monkeypatch.setattr(milestones, "emit_counter", lambda name, attrs: None)
    off = MetricsRecorder(None)
    monkeypatch.setattr(turn_completed, "get_recorder", lambda: off)
    # Through the skills facade: it mirrors the name to every owner that binds it.
    monkeypatch.setattr("kiro_crew.skills.get_recorder", lambda: off)
    return seen


_HOOKS = [
    (
        "user_turn",
        lambda: milestones.record_user_turn(mate_thread=True, crew_mode=True),
        ["chat", "bot_chat", "crew_mode"],
    ),
    ("artifact", lambda: milestones.record("widgets"), ["artifact_create"]),
    ("schedule", lambda: milestones.record("scheduled-task"), ["schedule_create"]),
    ("parallel", lambda: milestones.record("parallel-chats"), ["parallel_chats"]),
    ("monitor", lambda: milestones.record("pr-watch"), ["monitor_loop"]),
    ("chats_opened", lambda: milestones.record("chats-opened"), []),
    ("recall_hit", lambda: fu.record_memory_recalled("tool", hit=True), ["memory_recall"]),
    ("recall_miss", lambda: fu.record_memory_recalled("tool", hit=False), []),
    ("recall_context", lambda: fu.record_memory_recalled("context", hit=True), []),
    (
        "lesson",
        lambda: fu.record_context_composition({"lessons": 9}, {"lessons": {"ids": ["k"]}}),
        ["lesson"],
    ),
    ("no_lesson", lambda: fu.record_context_composition({}, {"lessons": {"ids": []}}), []),
    ("app_install", lambda: fu.record_app_installed("some-app", "store"), ["app_install"]),
    ("app_update", lambda: fu.record_app_updated("some-app", "store"), []),
    ("app_open", lambda: fu.record_app_opened("some-app", "page"), ["app_open"]),
    (
        "channel",
        lambda: fu.record_channel_message("slack:x", admitted=True, automation=False),
        ["channel_message"],
    ),
    (
        "channel_automation",
        lambda: fu.record_channel_message("slack:x", admitted=True, automation=True),
        [],
    ),
    (
        "channel_refused",
        lambda: fu.record_channel_message("slack:x", admitted=False, automation=False),
        [],
    ),
    ("control", lambda: fu.record_ui_control_clicked("question_card_answer"), ["followup_card"]),
    ("control_unknown", lambda: fu.record_ui_control_clicked("free text"), []),
    ("own_harness", lambda: _turn("user", "codex"), ["own_harness"]),
    ("kiro_engine", lambda: _turn("user", "kas"), []),
    ("kiro_cli", lambda: _turn("user", "kiro"), []),
    ("scheduled_turn", lambda: _turn("cron", "codex"), []),
    (
        "custom_skill",
        lambda: skills_body_reads._emit_lazy_load_metric(0.0, hit=True, skill="my-own-thing"),
        ["skill_custom"],
    ),
    (
        "custom_skill_miss",
        lambda: skills_body_reads._emit_lazy_load_metric(0.0, hit=False, skill="my-own-thing"),
        [],
    ),
    (
        "dictation",
        lambda: contextvars.copy_context().run(voice.stt_session_begin, "x"),
        ["voice_dictation"],
    ),
    ("webhook_run", lambda: webhooks.count_request(webhooks.OUTCOME_COMPLETED), ["webhook"]),
    ("webhook_refused", lambda: webhooks.count_request(webhooks.OUTCOME_UNAUTHORIZED), []),
    ("webhook_throttled", lambda: webhooks.count_request(webhooks.METRIC_OUTCOME_THROTTLED), []),
]


def _turn(trigger: str, harness: str) -> None:
    turn_completed.emit_turn_completed(
        1000, session_key="dashboard:x", outcome="ok", trigger=trigger, harness=harness
    )


@pytest.mark.parametrize(
    "call,expected", [(c, e) for _, c, e in _HOOKS], ids=[n for n, _, _ in _HOOKS]
)
def test_each_hook_counts_its_feature(counted, call, expected):
    call()
    assert counted == expected


@pytest.mark.parametrize(
    "path,emit,feature",
    [
        ("cron_service/service/run_execution.py", "seams.emit_counter(CRON_FIRES", "schedule_run"),
        ("subagent_manager/admission/pump.py", "SUBAGENTS_SPAWNED,", "subagent"),
        ("workflows/runner.py", "WORKFLOW_RUNS,", "workflow_run"),
    ],
)
def test_the_hooks_in_large_modules_follow_their_counter(path, emit, feature):
    """Read off the source: these sit beside a counter in a module too heavy to drive here."""
    source = (Path(feature_days.__file__).parent / path).read_text(encoding="utf-8")
    assert source.count(f'record_feature("{feature}")') == 1
    assert source.index(emit) < source.index(f'record_feature("{feature}")')


def test_every_counted_feature_has_a_hook():
    """A value joins the list only with the change that sends it."""
    sent = {f for _, _, e in _HOOKS for f in e} | {"schedule_run", "subagent", "workflow_run"}
    assert sent == set(feature_days.PUBLIC_FEATURES)


def test_the_edition_features_have_no_public_hook_and_are_counted_when_sent(home, points):
    """An edition's own hook counts these through ``record_feature``; the public build sends none."""
    hooks = {f for _, _, e in _HOOKS for f in e}
    assert not hooks & set(feature_days.EDITION_FEATURES)
    assert set(feature_days.COUNTED_FEATURES) == (
        set(feature_days.PUBLIC_FEATURES) | set(feature_days.EDITION_FEATURES)
    )
    for feature in feature_days.EDITION_FEATURES:
        _use(feature)
    assert {p["feature"] for p in points} >= set(feature_days.EDITION_FEATURES)
