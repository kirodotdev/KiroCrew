"""The gateway's reports on a worker's dead turn: their texts, the switch-off report filed
once per death, and the sign-in wait's poll under its guard.

The give-up and the switch-off reports lead with the cause in plain words and say that
sending the step again resumes the turn. With ``work_ledger.auto_resume`` off each death
files one ``blocked`` report; a restart's replay of the same death files nothing more.
The loop runs on a fake clock (``wr.time`` and ``wr.asyncio``'s two waits).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from test_worker_recovery import (
    _bound_item,
    _counting_harness,
    _parked,
    _patch_ring,
    _Slot,
    _turn,
    is_setup_failure_write,
)
from work_ledger_helpers import CONDUCTOR, WORKER

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.worker_recovery import RECOVERY_SIGN_IN_WAIT
from kiro_crew.testing.wait import finished

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home

ERROR = "Error: the model stream broke (Request ID: rfr-seam-292)."


class _Clock:
    """``monotonic`` and ``time`` that move only when the loop waits."""

    def __init__(self) -> None:
        self.mono = 1000.0
        self.slept = 0.0  # wall seconds the host spent suspended (monotonic did not move)
        self.started: asyncio.Event | None = None  # set once every death is handled
        self.wall0 = datetime.now(timezone.utc).timestamp()

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall0 + self.mono - 1000.0 + self.slept


def _fake_clock(monkeypatch, rec: Any) -> _Clock:
    clock = _Clock()
    real = asyncio

    class _Aio:
        def __getattr__(self, name: str) -> Any:
            return getattr(real, name)

        async def sleep(self, secs: float) -> None:
            clock.mono += max(0.0, secs)
            await real.sleep(0)

        async def wait_for(self, aw: Any, timeout: float) -> None:
            aw.close()  # the kick's wait: the fake clock moves to the timeout instead
            if clock.started is not None:
                await clock.started.wait()
            # Only the unfinished: a finished task stays in ``inflight`` until its done
            # callback runs, and gathering it again does not yield, so this would spin.
            while pending := [task for task in rec.inflight if not task.done()]:
                await real.gather(*pending, return_exceptions=True)
            # A wait with no deadline (a picked resume's own entry) ends on the kick its
            # resume sets once it returns: no time passes.
            clock.mono += timeout if timeout != float("inf") else 0.0
            raise real.TimeoutError

    monkeypatch.setattr(wr, "time", SimpleNamespace(monotonic=clock.monotonic, time=clock.time))
    monkeypatch.setattr(wr, "asyncio", _Aio())
    return clock


def _ledger(monkeypatch) -> list[str]:
    """Reports land on the real ledger; the give-ups (setup-failure writes) are listed."""
    import kiro_crew.dashboard.memory_guard_report as mgr

    filed: list[str] = []

    async def fake_record(
        state, worker_key, conductor_key, item, summary, *, apply, operation, **_kw
    ):
        got = apply(conductor_key, item, summary=summary)
        # A person's Stop binds reason needs_human onto the same write.
        if is_setup_failure_write(apply):
            filed.append(summary)
        return item if got is not None else ""

    monkeypatch.setattr(mgr, "record_gateway_report", fake_record)
    monkeypatch.setattr(wr, "_session_key", lambda s: s.key)
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    return filed


def _error_slot(key: str, text: str = ERROR) -> _Slot:
    slot = _Slot(key)
    slot.messages = [
        {"role": "user", "content": "do step 1", "ts": "2026-12-07T17:30:00+00:00"},
        {"role": "error", "content": text},
    ]
    return slot


def _fleet(n: int) -> tuple[Any, dict[str, Any], dict[str, str]]:
    """*n* workers bound to one live conductor: (state, slots by name, item by name)."""
    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    slots: dict[str, Any] = {"c": _Slot(CONDUCTOR)}
    items: dict[str, str] = {}
    for i in range(n):
        name = f"chat-{100 + i}-w"
        item = wl.apply_conductor_action(
            CONDUCTOR, "create", title=f"t{i}", acceptance={"kind": "human_approval"}
        )["item"].item_id
        wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=name)
        slots[name], items[name] = _error_slot(name), item
    return SimpleNamespace(_slots=slots), slots, items


def _dies(rec: Any, slot: Any) -> Any:
    turn = SimpleNamespace(state=rec.state, session_key=slot.key, slot=slot, client=object())
    return rec.on_dead_turn(turn, "error", wr._last_error_text(slot), "chat_stopped_error")


# -- the texts ------------------------------------------------------------------------


def test_the_give_up_leads_with_the_cause_and_says_a_resend_resumes_it(monkeypatch) -> None:
    filed = _ledger(monkeypatch)
    _patch_ring(monkeypatch, [])
    state, slots, items = _fleet(1)
    name = next(n for n in slots if n != "c")
    slots[name] = _error_slot(name, "Error: the model stream broke")
    item_id = items[name]
    wl.apply_recovery_report(
        CONDUCTOR, item_id, summary=f"{wr.TRACE_PREFIX} 6/6: x", wake_at=wr._iso_in(60)
    )
    asyncio.run(_dies(wr._Recovery(state), slots[name]))
    want = (
        f"Cause: {wr.WHY['error']}. {wr.GAVE_UP_PREFIX} 6 tries; sending the step again "
        "resumes it. Last error: Error: the model stream broke"
    )
    assert filed == [want] and wr.tries_spent(want, blocked=True) == wr.MAX_TRIES
    # An earlier build's give-up, prefix first, still counts as every try spent.
    assert wr.tries_spent(f"{wr.GAVE_UP_PREFIX} 6 tries. Last: x", blocked=True) == 6
    assert wr.tries_spent(f"Cause: x. {wr.GAVE_UP_PREFIX} 6", blocked=False) == 0


def test_the_off_reports_log_line_does_not_say_gave_up(monkeypatch, caplog) -> None:
    _ledger(monkeypatch)
    _patch_ring(monkeypatch, [])
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    state, slots, _items = _fleet(1)
    name = next(n for n in slots if n != "c")
    with caplog.at_level(logging.WARNING, logger=wr.logger.name):
        asyncio.run(_dies(wr._Recovery(state), slots[name]))
    lines = [r.getMessage() for r in caplog.records if r.name == wr.logger.name]
    assert len(lines) == 1 and "gave up" not in lines[0] and wr.STOPPED_PREFIX in lines[0]


@pytest.mark.parametrize("auto_resume", [True, False], ids=["give-up", "off"])
def test_a_reports_log_line_leaves_the_last_error_to_the_item(
    monkeypatch, caplog, auto_resume
) -> None:
    """The item's summary ends on the turn's last error; the log line is that summary
    without it: the report and its cause, in this module's own words."""
    filed = _ledger(monkeypatch)
    _patch_ring(monkeypatch, [])
    monkeypatch.setattr(wr, "auto_resume_on", lambda: auto_resume)
    state, slots, items = _fleet(1)
    name = next(n for n in slots if n != "c")
    if auto_resume:  # every try spent, so this death gives up
        wl.apply_recovery_report(
            CONDUCTOR, items[name], summary=f"{wr.TRACE_PREFIX} 6/6: x", wake_at=wr._iso_in(60)
        )
    with caplog.at_level(logging.WARNING, logger=wr.logger.name):
        asyncio.run(_dies(wr._Recovery(state), slots[name]))
    tail = f" Last error: {ERROR}"
    [summary] = filed
    assert summary.endswith(tail)
    lines = [r.getMessage() for r in caplog.records if r.name == wr.logger.name]
    pointer = " (its last error is on the item)"
    assert lines == [
        f"worker recovery: item {items[name]} blocked: {summary[: -len(tail)]}{pointer}"
    ]
    assert "rfr-seam-292" not in lines[0]


def test_a_reports_log_line_points_to_no_last_error_when_there_is_none(monkeypatch, caplog) -> None:
    """With no error text the item's summary has no ``Last error:``, and the log line
    says nothing of one."""
    filed = _ledger(monkeypatch)
    _patch_ring(monkeypatch, [])
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    state, slots, items = _fleet(1)
    name = next(n for n in slots if n != "c")
    turn = SimpleNamespace(
        state=state, session_key=slots[name].key, slot=slots[name], client=object()
    )
    with caplog.at_level(logging.WARNING, logger=wr.logger.name):
        asyncio.run(wr._Recovery(state).on_dead_turn(turn, "error", "", "chat_stopped_error"))
    [summary] = filed
    assert "Last error" not in summary
    lines = [r.getMessage() for r in caplog.records if r.name == wr.logger.name]
    assert lines == [f"worker recovery: item {items[name]} blocked: {summary}"]


# -- off: one report per death, not per item state ----------------------------------------


def _off_worker(monkeypatch):
    """A switched-off worker whose reports are stamped by a ledger clock the test moves."""
    from kiro_crew import work_ledger_records
    from kiro_crew.testing.clock import ManualClock

    item_id = _bound_item()
    rec, resumed, filed = _counting_harness(monkeypatch)
    _patch_ring(monkeypatch, [])
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    clock = ManualClock()
    clock.install(monkeypatch, work_ledger_records, time=False, datetime=True)
    return item_id, rec, rec.state._slots["w"], resumed, filed, clock


def _sent_again(slot: Any, clock: Any) -> None:
    """The conductor sends the step again: a turn opens 5 s after the item's report,
    and the clock moves on 10 s before the next death is handled."""
    at = (clock.now(timezone.utc) + timedelta(seconds=5)).isoformat()
    slot.messages.append({"role": "user", "content": "do step 1 again", "ts": at})
    clock.advance(10)


def test_off_each_live_death_files_its_own_report(monkeypatch) -> None:
    """``on_dead_turn`` runs once per death, so each live death is news (R3a), with
    or without a turn-opening row since the last report."""
    _item, rec, slot, resumed, filed, clock = _off_worker(monkeypatch)
    turn = _turn(WORKER, state=rec.state, slot=slot)
    asyncio.run(rec.on_dead_turn(turn, "runtime_died", "", "chat_stopped_connection_dropped"))
    clock.advance(10)
    asyncio.run(rec.on_dead_turn(turn, "runtime_died", "", "chat_stopped_connection_dropped"))
    _sent_again(slot, clock)
    asyncio.run(rec.on_dead_turn(turn, "runtime_died", "", "chat_stopped_connection_dropped"))
    assert len(filed) == 3 and resumed == []


def test_off_a_kill_after_a_resend_seen_at_the_restart_files_a_new_report(monkeypatch) -> None:
    _item, rec, slot, resumed, filed, clock = _off_worker(monkeypatch)
    asyncio.run(rec._resume("w", "restart", ""))
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    assert len(filed) == 1  # two restarts over one death
    _sent_again(slot, clock)
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    assert len(filed) == 2 and resumed == []  # the new death, once


def test_off_a_turn_opened_before_the_report_is_the_same_death(monkeypatch) -> None:
    _item, rec, slot, _resumed, filed, clock = _off_worker(monkeypatch)
    asyncio.run(rec._resume("w", "restart", ""))
    # Opened in the report's own second (the stamp's grain): not after it.
    second = clock.now(timezone.utc).replace(microsecond=0)
    at = (second + timedelta(milliseconds=900)).isoformat()
    slot.messages.append({"role": "user", "content": "step", "ts": at})
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    assert len(filed) == 1


@pytest.mark.parametrize(("steps", "reports"), [(10, 2), (600, 1)])
def test_off_a_restart_after_a_turn_past_the_window_files_no_new_report(
    tmp_path, monkeypatch, steps, reports
) -> None:
    """Known limit: a restored slot holds only its newest rows. When the turn that
    followed the off report outgrew that window and reported nothing, its opening row
    is not in memory, so the restart reads the death as the one already filed: the
    bell rings, and no new report is filed."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history

    item_id, rec, _slot, resumed, filed, _clock = _off_worker(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    asyncio.run(rec._resume("w", "restart", ""))
    told = wl.read_work_item(CONDUCTOR, item_id)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    log_state = _make_state(tmp_path)
    key = f"dashboard:{WORKER}"
    log_state.conversation_log.append(key, "user", "do step 1 again")
    for i in range(steps):
        log_state.conversation_log.append(key, "assistant", f"step {i}")
    log_state.conversation_log.append(key, "error", "died")
    restored = _rehydrate_slot_from_history(log_state, key)
    assert restored is not None
    rec.state._slots["w"] = restored
    monkeypatch.setattr(wr, "_session_key", lambda _s: WORKER)
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    got = wl.read_work_item(CONDUCTOR, item_id)
    assert len(rung) == 2 and len(filed) == reports and resumed == []
    if reports == 1:
        assert (got.status, got.summary) == (told.status, told.summary)


def test_a_sign_in_wait_keeps_its_60_s_poll(monkeypatch) -> None:
    """The sign-in wait polls every 60 s, as on the trunk."""
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    rec = wr._Recovery(SimpleNamespace())
    clock = _fake_clock(monkeypatch, rec)
    probes: list[float] = []

    async def fake_resume(name: str, reason: str, detail: str, picked: Any = None) -> None:
        probes.append(clock.mono)
        if len(probes) < 4:
            rec.signed_out.add(name)  # still signed out: parked again

    monkeypatch.setattr(rec, "_resume", fake_resume)
    rec.signed_out.update("ab")
    asyncio.run(finished(rec._run(), "rec._run()"))
    gaps = {round(b - a) for a, b in zip(probes, probes[1:4])}
    assert gaps == {wr.SIGN_IN_POLL_SECS} and not _parked(rec)


# -- R1: off, the replay runs the on path's refusals first ---------------------------------


@pytest.mark.parametrize("state", ["running", "reported"])
def test_off_a_replay_of_a_worker_that_went_on_files_and_rings_nothing(monkeypatch, state) -> None:
    """A person's Resume (or the conductor's resend) after the restart: when the old
    replay fires the worker is running, or it finished and reported (not interrupted)."""
    item_id = _bound_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="progress", summary="on step 2")
    rec, resumed, filed = _counting_harness(monkeypatch, interrupted=state == "running")
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    rec.state._slots["w"].running = state == "running"
    from kiro_crew.dashboard import state as dstate

    loaded: list[Any] = []

    async def window(slot: Any) -> None:
        loaded.append(slot)  # the refusals read the whole window, not a restored tail

    monkeypatch.setattr(dstate, "load_window_off_loop", window)
    asyncio.run(rec._resume("w", "restart", ""))
    assert resumed == [] and filed == [] and rung == [] and loaded == [rec.state._slots["w"]]
    assert wl.read_work_item(CONDUCTOR, item_id).summary == "on step 2"


# -- R2: off, a client-less death keeps the base answer -----------------------------------


@pytest.mark.parametrize("note", ["chat_stopped_signed_out", "chat_stopped_error"])
def test_off_a_failed_start_files_one_report_for_one_death(monkeypatch, note) -> None:
    """The start failed before it had a client: the setup report is the one report, and
    the bell rings inline, as for an unbound session."""
    from kiro_crew.dashboard import setup_failure_report as sfr
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    filed = _ledger(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    tracked: list[Any] = []
    monkeypatch.setattr(wr, "_track", lambda _s, task: tracked.append(task))
    state, slots, items = _fleet(1)
    name = next(n for n in slots if n != "c")
    turn = SimpleNamespace(
        state=state, session_key=name, slot=slots[name], client=None, died_notice=note
    )

    async def main() -> None:
        await sfr.note_turn_failure(turn, "Kiro sign-in expired")
        seams._notify_turn_died(turn, note)
        await asyncio.gather(*list(sfr._IN_FLIGHT), *tracked)

    asyncio.run(main())
    assert rung == [note] and tracked == []
    assert len(filed) == 1 and not filed[0].startswith(wr.STOPPED_PREFIX)


# -- the three mutations the check found surviving (M7, M8, M9) ---------------------------


def test_off_the_report_carries_the_deaths_error(monkeypatch) -> None:
    """M7: the death's own error text is in the report, after the cause."""
    _item, rec, slot, _resumed, filed, _clock = _off_worker(monkeypatch)
    turn = _turn(WORKER, state=rec.state, slot=slot)
    asyncio.run(
        rec.on_dead_turn(turn, "error", "Error: stream reset by peer", "chat_stopped_error")
    )
    assert filed == [
        f"{wr.STOPPED_PREFIX} Cause: {wr.WHY['error']}. Last error: Error: stream reset by peer"
    ]


def test_off_a_replay_after_the_workers_own_text_files_the_report(monkeypatch) -> None:
    """M8: a progress (not blocked) whose text happens to start with the off prefix is the
    worker's own, so the replay of the death that followed it files the report."""
    item_id, rec, _slot, _resumed, filed, _clock = _off_worker(monkeypatch)
    wl.apply_worker_report(CONDUCTOR, item_id, status="progress", summary=wr.STOPPED_PREFIX + " x")
    asyncio.run(rec._resume("w", "restart", ""))
    assert len(filed) == 1 and wl.read_work_item(CONDUCTOR, item_id).status == "blocked"


def test_off_a_gone_conductors_worker_still_rings_on_a_live_death(monkeypatch) -> None:
    """M9: the off branch comes before the gone-conductor check, so the bell rings."""
    item_id, rec, slot, _resumed, filed, _clock = _off_worker(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    del rec.state._slots["c"]
    turn = _turn(WORKER, state=rec.state, slot=slot)
    asyncio.run(rec.on_dead_turn(turn, "runtime_died", "", "chat_stopped_connection_dropped"))
    assert rung == ["chat_stopped_connection_dropped"] and filed == [wr.GONE_CONDUCTOR_SUMMARY]


# -- the sign-in poll under its guard ---------------------------------------------------


def _parks_run(monkeypatch, fake_resume: Any, setup: Any) -> tuple[Any, _Clock, list[float]]:
    """Drive ``_run`` on the fake clock with *fake_resume* as the engine."""
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    rec = wr._Recovery(SimpleNamespace(_slots={}))
    clock = _fake_clock(monkeypatch, rec)
    waits: list[float] = []
    wait_for = wr.asyncio.wait_for

    async def counted(aw: Any, timeout: float) -> None:
        waits.append(timeout)
        await wait_for(aw, timeout)

    monkeypatch.setattr(wr.asyncio, "wait_for", counted, raising=False)
    monkeypatch.setattr(rec, "_resume", lambda n, r, d, *_p: fake_resume(rec, clock, n, r))
    setup(rec, clock)
    asyncio.run(finished(rec._run(), "rec._run()"))
    return rec, clock, waits


def _broken_paced(rec: Any, why: str, times: int, clock: _Clock, raised: list[float]) -> None:
    """A send for *why* raises the first *times* passes (a bug in the poll)."""
    paced = rec._paced

    async def broken(coro: Any, **kw: Any) -> None:
        local = coro.cr_frame.f_locals  # the engine's own send, or one picked into ``due``
        sent_for = local.get("why") or (local.get("picked") or ("", ""))[1]
        if sent_for == why and len(raised) < times:
            raised.append(clock.mono)
            coro.close()
            raise RuntimeError("a bug in a probe")
        await paced(coro, **kw)

    rec._paced = broken


def test_a_sign_in_poll_that_raises_once_is_logged_and_the_worker_stays_parked(
    monkeypatch, caplog
) -> None:
    """The poll's guard: a raise is logged and the loop goes on; the canary whose send
    raised stays in the wait and goes at the next poll."""
    sent: list[tuple[str, float]] = []
    raised: list[float] = []

    async def engine(rec: Any, clock: _Clock, name: str, why: str) -> None:
        sent.append((name, clock.mono))

    def setup(rec: Any, clock: _Clock) -> None:
        rec.signed_out.add("s1")
        _broken_paced(rec, "signed_out", 1, clock, raised)

    with caplog.at_level(logging.WARNING, logger=wr.logger.name):
        rec, _clock, _waits = _parks_run(monkeypatch, engine, setup)
    assert "the sign-in poll raised" in caplog.text and "a bug in a probe" in caplog.text
    assert [n for n, _t in sent] == ["s1"] and len(raised) == 1 and not _parked(rec)
    assert dict(sent)["s1"] - raised[0] >= wr.SIGN_IN_POLL_SECS


def test_a_poll_that_raises_every_pass_does_not_spin(monkeypatch) -> None:
    """The next poll is set before anything can raise, so the passes are at least
    ``SIGN_IN_POLL_SECS`` apart on the injected clock (no hot loop, no real sleep)."""
    raised: list[float] = []

    async def engine(rec: Any, clock: _Clock, name: str, why: str) -> None:
        return None

    def setup(rec: Any, clock: _Clock) -> None:
        rec.signed_out.add("s1")
        _broken_paced(rec, "signed_out", 20, clock, raised)

    _rec, _clock, waits = _parks_run(monkeypatch, engine, setup)
    gaps = [b - a for a, b in zip(raised, raised[1:])]
    assert len(raised) == 20 and min(gaps) >= wr.SIGN_IN_POLL_SECS
    assert min(waits) >= wr.SIGN_IN_POLL_SECS  # each raise moved the wake on: no hot loop


# -- the miss cap, as on the trunk (X3 and Y1 belong to the waits item) ---------------------


def _missing_fleet(monkeypatch, n: int) -> tuple[Any, _Clock, list[str], list[str]]:
    _ledger(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    state, slots, _items = _fleet(n)
    names = sorted(x for x in slots if x != "c")
    rec = wr._Recovery(state)
    return rec, _fake_clock(monkeypatch, rec), rung, names


def _drive(rec: Any, stop: Any) -> None:
    """Run the gateway's loop across its restarts (a lone worker's loop ends while its
    resume is out and ``_missed`` starts it again); every await is bounded, so it ends
    whether the loop goes on or not."""

    async def main() -> None:
        rec._ensure_running()
        for _pass in range(400):
            pending = {t for t in (rec.task, *rec.inflight) if t is not None and not t.done()}
            if not pending or stop():
                break
            await asyncio.wait(pending, timeout=5, return_when=asyncio.FIRST_COMPLETED)
        if rec.task is not None:
            rec.task.cancel()

    asyncio.run(main())


def test_a_lone_worker_whose_traces_never_land_is_dropped_at_the_cap(monkeypatch) -> None:
    """The trunk's behaviour: six sends 60 s apart, then the cap's bell and the worker
    leaves the wait; the loop ends. (Keeping it parked is the waits item's.)"""
    rec, clock, rung, (name,) = _missing_fleet(monkeypatch, 1)
    sends: list[float] = []

    async def engine(n: str, reason: str, detail: str, picked: Any = None) -> None:
        sends.append(clock.mono - 1000)
        await rec._missed(n, reason, detail)  # what _resume does when its trace misses

    monkeypatch.setattr(rec, "_resume", engine)
    rec.signed_out.add(name)
    _drive(rec, lambda: clock.mono - 1000 > 3600)
    assert sends == [60.0, 120.0, 180.0, 240.0, 300.0, 360.0]
    assert name not in rec.signed_out
    assert wr.notes(rec.state._slots[name]).trace_misses == wr.max_tries()
    assert rung == ["chat_stopped_error"]


def test_a_capped_canary_does_not_hold_the_other_worker(monkeypatch) -> None:
    """Check r4 Y1's shape: a's traces never land, b is fine, the sign-in is back at
    120 s. a is dropped at the cap with one bell, and b, tried in its turn, resumes then."""
    rec, clock, rung, names = _missing_fleet(monkeypatch, 2)
    a, b = names
    resumed: dict[str, float] = {}

    async def engine(n: str, reason: str, detail: str, picked: Any = None) -> None:
        if n == a:
            await rec._missed(n, reason, detail)
        elif clock.mono - 1000 < 120:
            rec.signed_out.add(n)  # still signed out: parked again
        else:
            resumed[n] = clock.mono - 1000

    monkeypatch.setattr(rec, "_resume", engine)
    rec.signed_out.update(names)
    _drive(rec, lambda: clock.mono - 1000 > 3600)
    assert resumed == {b: 120.0} and a not in rec.signed_out
    assert rung == ["chat_stopped_error"]
    assert wr.notes(rec.state._slots[a]).trace_misses == wr.max_tries()


def test_a_lift_send_that_raises_leaves_that_worker_parked(monkeypatch) -> None:
    """The lift discards a name only after its send (check r4 S1): a send that raises
    leaves it in the wait, and the next poll sends it."""
    sent: list[str] = []
    raised: list[float] = []

    async def engine(rec: Any, clock: _Clock, name: str, why: str) -> None:
        sent.append(name)

    def setup(rec: Any, clock: _Clock) -> None:
        rec.signed_out.update(["s1", "s2"])
        rec.canary = "s0"  # sent earlier and not refused: this poll is the lift
        _broken_paced(rec, "signed_out", 1, clock, raised)

    rec, _clock, _waits = _parks_run(monkeypatch, engine, setup)
    assert len(raised) == 1 and sorted(sent) == ["s1", "s2"] and not _parked(rec)


# -- the trunk's sign-in lines the removal restored, each pinned ----------------------------


def _sign_in_deaths(monkeypatch, n: int) -> tuple[Any, list[str], dict[str, str]]:
    _ledger(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    state, slots, items = _fleet(n)
    rec = wr._Recovery(state)
    rec._ensure_running = lambda: None  # type: ignore[method-assign]
    for name in sorted(x for x in slots if x != "c"):
        turn = SimpleNamespace(state=state, session_key=name, slot=slots[name], client=object())
        asyncio.run(rec.on_dead_turn(turn, "signed_out", "", "chat_stopped_signed_out"))
    return rec, rung, items


def test_a_signed_out_death_parks_the_worker_with_the_sign_in_wait(monkeypatch) -> None:
    rec, _rung, items = _sign_in_deaths(monkeypatch, 1)
    (name,) = items
    assert rec.signed_out == {name} and name not in rec.due
    assert wl.read_work_item(CONDUCTOR, items[name]).summary == RECOVERY_SIGN_IN_WAIT


def test_one_bell_for_the_whole_sign_out(monkeypatch) -> None:
    rec, rung, items = _sign_in_deaths(monkeypatch, 3)
    assert rung == ["chat_stopped_signed_out"] and rec.signed_out == set(items)


def test_the_lift_clears_the_canary_and_the_next_sign_out_rings_again(monkeypatch) -> None:
    async def engine(rec: Any, clock: _Clock, name: str, why: str) -> None:
        return None  # not refused: the sign-in is back

    rec, _clock, _waits = _parks_run(
        monkeypatch,
        engine,
        lambda rec, _c: (
            rec.signed_out.update(["s1", "s2"]),
            setattr(rec, "noticed_sign_out", True),
        ),
    )
    assert (rec.canary, rec.noticed_sign_out, rec.signed_out) == ("", False, set())
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    rec._ensure_running = lambda: None  # type: ignore[method-assign]
    slot = rec.state._slots["s3"] = _Slot("s3")
    rec.park_signed_out(
        SimpleNamespace(slot=slot, state=rec.state, session_key="s3"),
        "chat_stopped_signed_out",
    )
    assert rung == ["chat_stopped_signed_out"]


def test_off_a_replay_after_the_workers_own_blocked_files_the_report_and_wakes(
    monkeypatch,
) -> None:
    """The worker reported its own ``blocked``; its turn was then cut by a kill seen only
    at the restart's replay: the replay files the off report and the conductor is woken.
    Beside it, an item whose last report is the gateway's own off report: a replay files
    none. (Only a ``blocked`` that is the off report counts as said.)"""
    from test_probe_work_ledger import _ctx, _observe, _probe

    def wakes() -> list[str]:
        tick = _observe(_probe(), _ctx(CONDUCTOR))
        return [o.brief for o in tick.observations if "status=blocked" in o.brief]

    item_id, rec, _slot, resumed, filed, clock = _off_worker(monkeypatch)
    wl.apply_worker_report(CONDUCTOR, item_id, status="blocked", summary="waiting on CI")
    assert len(wakes()) == 1  # the worker's own blocked
    clock.advance(60)
    asyncio.run(rec._resume("w", "restart", ""))
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert len(filed) == 1 and item.summary.startswith(wr.STOPPED_PREFIX) and resumed == []
    assert len(wakes()) == 1, "the off report after the worker's own blocked wakes"
    clock.advance(60)
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    assert len(filed) == 1 and wakes() == []  # the gateway's own report: said, nothing more
