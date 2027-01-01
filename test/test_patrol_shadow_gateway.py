"""The gateway's half of the patrol shadow: off by default, read-only on the loop table.

Fakes stand in for the AutoNudge service and its loops; the shadow's own source is the
real one or a recorder. Nothing here starts a gateway.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard import patrol_shadow
from kiro_crew.events.ledger_source import OldFire
from kiro_crew.testing.wait import default_timeout


@pytest.fixture(autouse=True)
def _isolated(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.delenv(patrol_shadow.ENV, raising=False)
    yield
    patrol_shadow.stop()


def _loop(loop_id="nl-1", board="chat-conductor", **over):
    monitor = SimpleNamespace(
        kind="work-ledger",
        version=1,
        wakes=over.pop("wakes", 0),
        floor_ticks=over.pop("floor_ticks", 0),
        gate_fallbacks=over.pop("gate_fallbacks", 0),
        quiet_streak=over.pop("quiet_streak", 0),
        ledger_delivered_revision="",
    )
    fields = dict(
        id=loop_id,
        slot_key=board,
        active=True,
        stopped_reason="",
        approval_stalled=False,
        last_fire_ts=100.0,
        created_ts=50.0,
        next_due_ts=0.0,
        ledger_seen_fp="",
        consecutive_start_failures=0,
        consecutive_failed_cycles=0,
        monitor=monitor,
    )
    fields.update(over)
    return SimpleNamespace(**fields)


class _Svc:
    def __init__(self, loops):
        self.loops = loops
        self.observers = []

    _memory_held: dict = {}
    _rearm_fail_count: dict = {}

    def list_all(self):
        return list(self.loops)

    def subscribe(self, cb):
        self.observers.append(cb)


class _Recorder:
    def __init__(self):
        self.fires: list[OldFire] = []
        self.notes: list[tuple] = []

    def note_old_fire(self, fire):
        self.fires.append(fire)

    def note_turn_end(self, board, at):
        self.notes.append(("turn_end", board, at > 0))

    def note_old_tick(self, board, kind):
        self.notes.append(("tick", board, kind))

    def note_old_charge(self, *_args):
        pass


def test_off_by_default_nothing_is_made(tmp_path):
    svc = _Svc([_loop()])

    async def run():
        patrol_shadow.start(svc)

    asyncio.run(run())
    assert svc.observers == []
    assert patrol_shadow._ACTIVE is None
    assert not (tmp_path / "home" / "events").exists()


def test_a_delivered_turn_is_named_by_the_counters_that_moved():
    loop = _loop(wakes=2, floor_ticks=1)
    recorder = _Recorder()
    shadow = patrol_shadow.PatrolShadow(_Svc([loop]), recorder)  # type: ignore[arg-type]
    loop.monitor.wakes, loop.last_fire_ts = 3, 400.0
    shadow.on_event("fired", loop)
    loop.monitor.floor_ticks, loop.monitor.gate_fallbacks, loop.last_fire_ts = 2, 1, 900.0
    shadow.on_event("fired", loop)
    shadow.on_event("updated", loop)
    shadow._pool.shutdown(wait=True)
    assert recorder.fires == [
        OldFire("chat-conductor", 400.0, 100.0, frozenset({"wake"})),
        OldFire("chat-conductor", 900.0, 400.0, frozenset({"floor", "fallback"})),
    ]


def test_a_loop_made_after_the_start_counts_from_zero():
    recorder = _Recorder()
    svc = _Svc([])
    shadow = patrol_shadow.PatrolShadow(svc, recorder)  # type: ignore[arg-type]
    shadow.on_event("fired", _loop(wakes=1, last_fire_ts=70.0))
    shadow.on_event("fired", _loop(loop_id="nl-2", monitor=SimpleNamespace(kind="gh-pr")))
    shadow._pool.shutdown(wait=True)
    assert recorder.fires == [OldFire("chat-conductor", 70.0, 50.0, frozenset({"wake"}))]


def test_the_old_patrols_state_is_read_not_written():
    svc = _Svc(
        [
            _loop(),
            _loop(loop_id="nl-2", board="chat-b", active=False, stopped_reason="user-stopped"),
            _loop(loop_id="nl-3", board="chat-c", approval_stalled=True),
            _loop(loop_id="nl-4", board="chat-d", consecutive_failed_cycles=2),
        ]
    )
    svc._memory_held = {"nl-4": "critical"}
    before = [vars(loop).copy() for loop in svc.loops]
    shadow = patrol_shadow.PatrolShadow(svc, _Recorder())  # type: ignore[arg-type]
    patrols = shadow.patrols()
    shadow.close()
    assert {board: (old.state, old.loop_id) for board, old in patrols.items()} == {
        "chat-conductor": ("active", "nl-1"),
        "chat-b": ("stopped:user-stopped", "nl-2"),
        "chat-c": ("held:approval", "nl-3"),
        "chat-d": ("held:memory", "nl-4"),
    }
    assert patrols["chat-d"].failures == 2
    assert [vars(loop) for loop in svc.loops] == before


def test_closing_removes_the_charge_observer():
    from kiro_crew import ledger_wake

    shadow = patrol_shadow.PatrolShadow(_Svc([]), _Recorder())  # type: ignore[arg-type]
    assert len(ledger_wake._CHARGE_OBSERVERS) == 1
    shadow.close()
    assert ledger_wake._CHARGE_OBSERVERS == []


def test_an_observer_fault_never_reaches_the_service(monkeypatch):
    class _Broken:
        def on_event(self, *_args):
            raise RuntimeError("shadow defect")

    monkeypatch.setattr(patrol_shadow, "_ACTIVE", _Broken())
    patrol_shadow._observe("fired", _loop())


def test_on_it_installs_one_observer_and_one_task_and_stops(monkeypatch):
    monkeypatch.setenv(patrol_shadow.ENV, "1")
    svc = _Svc([_loop()])
    svc._worker_running = svc._worker_closed = lambda _k: False
    svc._worker_looping = svc._worker_loop_held = lambda _k: False
    svc._worker_background = lambda _k: None

    async def run():
        patrol_shadow.start(svc)
        patrol_shadow.start(svc)
        task = patrol_shadow._ACTIVE.task
        patrol_shadow.stop()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(svc.observers) == 1
    assert patrol_shadow._ACTIVE is None


class _StopRun(BaseException):
    """Ends a ``run`` loop from inside a tick; not an ``Exception``, so not swallowed."""


class _Steps:
    """A source whose first look fails and whose next one ends the run."""

    def __init__(self):
        self.calls: list[str] = []

    def poll(self, _patrols):
        self.calls.append("poll")
        if len(self.calls) == 1:
            raise RuntimeError("tick defect")
        raise _StopRun()

    def note_old_charge(self, *_args):
        pass


def test_a_failed_tick_is_logged_and_the_next_one_still_runs(monkeypatch):
    from kiro_crew.events import ledger_source

    monkeypatch.setattr(ledger_source, "PUSH_POLL_SECS", 0.0)
    source = _Steps()
    shadow = patrol_shadow.PatrolShadow(_Svc([_loop()]), source)  # type: ignore[arg-type]

    async def run():
        with pytest.raises(_StopRun):
            await asyncio.wait_for(shadow.run(), timeout=default_timeout())

    asyncio.run(run())
    shadow.close()
    assert source.calls == ["poll", "poll"], "a failed look, then the next window"


def test_a_delivered_turns_end_is_the_first_deadline_after_its_fire():
    loop = _loop()
    recorder = _Recorder()
    shadow = patrol_shadow.PatrolShadow(_Svc([loop]), recorder)  # type: ignore[arg-type]
    shadow.on_event("updated", loop)
    loop.monitor.wakes = 1
    shadow.on_event("fired", loop)
    shadow.on_event("updated", loop)
    loop.next_due_ts = 4000.0
    shadow.on_event("updated", loop)
    shadow.on_event("updated", loop)
    shadow._pool.shutdown(wait=True)
    assert recorder.notes == [("turn_end", "chat-conductor", True)], "one end per delivered turn"


def test_the_old_sides_quiet_and_refused_ticks_are_handed_on():
    loop = _loop(quiet_streak=3)
    svc = _Svc([loop])
    svc._rearm_fail_count = {}
    recorder = _Recorder()
    shadow = patrol_shadow.PatrolShadow(svc, recorder)  # type: ignore[arg-type]
    shadow.on_event("updated", loop)
    loop.monitor.quiet_streak = 4
    shadow.on_event("updated", loop)
    svc._rearm_fail_count = {"nl-1": 1}
    shadow.note_refusals()
    shadow.note_refusals()
    svc._rearm_fail_count = {"nl-1": 2}
    shadow.note_refusals()
    svc._rearm_fail_count = {}
    shadow.note_refusals()
    shadow._pool.shutdown(wait=True)
    assert recorder.notes == [
        ("tick", "chat-conductor", "quiet"),
        ("tick", "chat-conductor", "refused"),
        ("tick", "chat-conductor", "refused"),
    ]


def test_a_record_that_fails_is_dropped_not_raised():
    def broken():
        raise RuntimeError("store locked")

    patrol_shadow._guarded(broken)


def test_a_shadow_that_cannot_start_leaves_nothing(monkeypatch):
    monkeypatch.setenv(patrol_shadow.ENV, "1")
    svc = _Svc([_loop()])  # no liveness resolvers: the start fails

    async def run():
        patrol_shadow.start(svc)

    asyncio.run(run())
    assert patrol_shadow._ACTIVE is None
    assert svc.observers == []


def test_a_stop_that_fails_still_clears_the_shadow(monkeypatch):
    class _Broken:
        def close(self):
            raise RuntimeError("close defect")

    monkeypatch.setattr(patrol_shadow, "_ACTIVE", _Broken())
    patrol_shadow.stop()
    assert patrol_shadow._ACTIVE is None


def test_one_board_reads_its_active_loop_and_skips_loops_without_a_board():
    svc = _Svc(
        [
            _loop(loop_id="nl-1"),
            _loop(loop_id="nl-2", active=False, stopped_reason="cycle_cap"),
            _loop(loop_id="nl-3", board=""),
            _loop(loop_id="nl-4", board="chat-new"),
        ]
    )
    svc.loops[-1].monitor.version = 99
    shadow = patrol_shadow.PatrolShadow(svc, _Recorder())  # type: ignore[arg-type]
    patrols = shadow.patrols()
    shadow.close()
    assert {board: (old.state, old.loop_id) for board, old in patrols.items()} == {
        "chat-conductor": ("active", "nl-1"),
        "chat-new": ("held:version", "nl-4"),
    }


def test_the_shadow_wakes_nobody(tmp_path):
    """A real shadow tick over a board with a waking report: it reads the loop table and
    records, and asks the service for nothing else (no fire, no push, no write)."""
    from kiro_crew import work_ledger
    from kiro_crew.events.ledger_shadow_store import ShadowStore, read_wakes
    from kiro_crew.events.ledger_source import LedgerShadow, Liveness

    work_ledger.ensure_conductor("chat-conductor", goal="ship it")
    created = work_ledger.apply_conductor_action(
        "chat-conductor", "create", title="t", acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    work_ledger.apply_conductor_action(
        "chat-conductor", "bind", item_id=item_id, worker_session_key="chat-worker"
    )
    work_ledger.apply_worker_report("chat-conductor", item_id, status="question", summary="?")

    asked: list[str] = []

    class _Strict(_Svc):
        def __getattr__(self, name):
            asked.append(name)
            raise AttributeError(name)

    svc = _Strict([_loop()])
    source = LedgerShadow(ShadowStore(tmp_path / "shadow.db"), Liveness())
    shadow = patrol_shadow.PatrolShadow(svc, source)
    source.tick(shadow.patrols())
    shadow.close()
    assert [(r.item, r.reason) for r in read_wakes(tmp_path / "shadow.db") if r.item] == [
        (item_id, "report:question")
    ]
    assert asked == [], "the shadow asked the service for something besides its loops"


def test_the_service_fields_the_shadow_reads_exist(tmp_path):
    """The shadow reads two service fields by name; a rename must fail here, not turn
    its refused-tick count and busy check silently to zero."""
    from kiro_crew.autonudge import AutoNudgeService

    svc = AutoNudgeService(base_dir=tmp_path / "nudges", slot_running=lambda key: key == "busy")
    assert svc._rearm_fail_count == {}
    assert patrol_shadow._turn_running(svc, "busy") and not patrol_shadow._turn_running(svc, "x")
