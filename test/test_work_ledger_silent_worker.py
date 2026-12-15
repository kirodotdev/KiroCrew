"""A worker whose turn runs but adds no transcript row is a stalled worker.

The case seen live: a worker sat for thirty minutes in
``until ! pgrep -f run_many.py; do sleep 30; done``. ``pgrep`` matched the loop's own
command line, so it never ended, and the session read as running the whole time, so
``is_stale`` never flagged it and the conductor heard nothing until its hourly floor.
"""

from __future__ import annotations

import json
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from kiro_crew import work_ledger
from kiro_crew.config.loader import KiroCrewConfig

CONDUCTOR = "chat-conductor"
WORKER = "chat-worker"
SILENT_16_MIN = 16 * 60.0


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


def _item(**fields) -> work_ledger.WorkItem:
    long_ago = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    base = {
        "item_id": "it_abcd1234",
        "title": "run the eval",
        "state": "open",
        "status": "progress",
        "created_at": long_ago,
        "last_report_at": long_ago,
        "worker_session_key": WORKER,
    }
    base.update(fields)
    return work_ledger.WorkItem.from_dict(base)


# ── the rule ───────────────────────────────────────────────────────────────


def test_a_running_worker_silent_past_the_window_is_stale():
    item = _item()
    assert not work_ledger.is_stale(item, worker_running=True)
    assert work_ledger.is_stale(item, worker_running=True, worker_silent=True)


def test_a_silent_worker_whose_wake_at_is_still_ahead_is_not_stale():
    ahead = (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()
    item = _item(wake_at=ahead)
    assert not work_ledger.is_stale(item, worker_running=True, worker_silent=True)


def test_a_silent_worker_that_reported_recently_is_not_stale():
    item = _item(last_report_at=datetime.now(timezone.utc).isoformat())
    assert not work_ledger.is_stale(item, worker_running=True, worker_silent=True)


@pytest.mark.parametrize(
    ("secs", "window", "silent"),
    [(None, 900.0, False), (899.0, 900.0, False), (SILENT_16_MIN, 900.0, True), (1e9, 0.0, False)],
)
def test_is_silent_needs_a_known_age_past_a_window_that_is_on(secs, window, silent):
    assert work_ledger.is_silent(secs, window_secs=window) is silent


def _write_config(tmp_path: Path, work_ledger_section: dict) -> None:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"work_ledger": work_ledger_section}))


@pytest.mark.parametrize(("raw", "minutes"), [(0, 0.0), (5, 5.0), (-1, 15.0), ("x", 15.0)])
def test_the_window_setting_keeps_zero_as_off_and_refuses_a_negative(tmp_path, raw, minutes):
    _write_config(tmp_path, {"silent_worker_minutes": raw})
    assert KiroCrewConfig.load().work_ledger.silent_worker_minutes == minutes
    assert work_ledger.silent_window_secs() == minutes * 60.0


# ── the wake ───────────────────────────────────────────────────────────────


class _Job:
    id = "loop-1"


class _Ctx:
    def __init__(self) -> None:
        self.message = json.dumps({"conductor": CONDUCTOR})
        self.job = _Job()


def _stalls(probe) -> list[str]:
    ctx = _Ctx()
    probe.identity(ctx)
    return [o.brief for o in probe.observe(ctx).observations if "reason=stall" in o.brief]


def _bound_item(monkeypatch, *, wake_at: str = "") -> str:
    """An item bound to a worker that reported ``progress`` sixteen minutes ago."""
    from kiro_crew import work_ledger_records
    from kiro_crew.testing.clock import ManualClock

    work_ledger.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    item = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title="run the eval", acceptance={"kind": "human_approval"}
    )["item"].item_id
    work_ledger.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=WORKER)
    clock = ManualClock(start=time.time() - SILENT_16_MIN)
    clock.install(monkeypatch, work_ledger_records, time=False, datetime=True)
    extra = {"wake_at": wake_at} if wake_at else {}
    work_ledger.apply_worker_report(
        CONDUCTOR, item, status="progress", summary="waiting on run_many.py", **extra
    )
    return str(item)


def _probe(silent_secs: float | None):
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    return WorkLedgerProbe(
        worker_running=lambda key: key == WORKER,
        worker_silent_secs=lambda key: silent_secs if key == WORKER else None,
    )


def test_a_running_worker_with_no_row_for_16_minutes_wakes_the_conductor_once(monkeypatch):
    item = _bound_item(monkeypatch)
    probe = _probe(SILENT_16_MIN)
    assert _stalls(probe) == [
        f"[work-ledger wake] item={item} reason=stall last_status=progress worker=silent"
    ]
    assert _stalls(probe) == [], "the same silence wakes the conductor once"
    assert _stalls(_probe(SILENT_16_MIN)) == [], "and once across probes too"


def test_a_running_worker_that_keeps_writing_rows_is_not_woken_for(monkeypatch):
    _bound_item(monkeypatch)
    assert _stalls(_probe(60.0)) == []
    assert _stalls(_probe(None)) == []


def test_a_silent_worker_whose_wake_at_is_ahead_is_not_woken_for(monkeypatch):
    ahead = (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()
    _bound_item(monkeypatch, wake_at=ahead)
    assert _stalls(_probe(SILENT_16_MIN)) == []


# ── the session input ──────────────────────────────────────────────────────


def _state(slot) -> types.SimpleNamespace:
    return types.SimpleNamespace(get_slot=lambda key: slot if key == WORKER else None)


def _slot(*, minutes_ago: float, **attrs) -> types.SimpleNamespace:
    ts = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()
    base = {
        "key": WORKER,
        "turn_running": True,
        "running": True,
        "messages": [{"role": "tool", "ts": ts}],
        "created_at": ts,
    }
    base.update(attrs)
    return types.SimpleNamespace(**base)


def test_the_session_input_is_the_age_of_the_newest_transcript_row():
    from kiro_crew.dashboard.session_activity import session_silent_secs

    secs = session_silent_secs(_state(_slot(minutes_ago=16)), WORKER)
    assert secs is not None and 15 * 60 < secs < 17 * 60


def test_the_session_input_is_unknown_without_a_turn_or_with_work_that_keeps_no_rows():
    from kiro_crew.dashboard.session_activity import session_silent_secs

    idle = _slot(minutes_ago=16, turn_running=False, running=False)
    assert session_silent_secs(_state(idle), WORKER) is None
    synthesis = _slot(minutes_ago=16, _pending_synthesis=True)
    assert session_silent_secs(_state(synthesis), WORKER) is None
    assert session_silent_secs(_state(None), WORKER) is None
