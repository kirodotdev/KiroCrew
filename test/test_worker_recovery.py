"""A dispatched worker's interrupted turn goes on by itself (dashboard/worker_recovery.py).

Covers the decisions the gateway makes without a person: which sessions are the
recovery's (bound to an open item) and which keep today's bell, the retry bound
read back from the item's own trace, the trace itself, the throttle hold that
ends the turn instead of sleeping in it, and the ``blocked`` report once the
tries are spent.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR, WORKER, _new_item

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import chat_recovery_fabric
from kiro_crew.dashboard import setup_failure_report as sfr
from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_utils import TRANSIENT_GIVE_UP_TEXT, TRANSIENT_THROTTLE_GIVE_UP_TEXT
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import finished

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home


def is_setup_failure_write(apply: Any) -> bool:
    """Whether *apply* writes ``apply_setup_failure_report``: bound with its arguments, or
    called by ``record_setup_failure``'s own step."""
    write = getattr(apply, "func", apply)
    return (
        write is wl.apply_setup_failure_report
        or write.__module__ == "kiro_crew.dashboard.setup_failure_report"
    )


def _bound_item() -> str:
    item_id = _new_item()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER)
    return item_id


class _Slot:
    """Like ``_ChatSlot``, it takes no attribute it does not declare."""

    __slots__ = (
        "key",
        "messages",
        "_queue",
        "running",
        "turn_running",
        "_last_turn_auth_required",
        "_chunk_seq",
        "_recovery_notes",
    )

    def __init__(self, key: str) -> None:
        self.key, self.messages, self._queue, self.running = key, [], [], False
        self.turn_running, self._chunk_seq = False, 0
        self._last_turn_auth_required = False


def _turn(session_key: str, **kw: Any) -> SimpleNamespace:
    slot = _Slot("chat-w")
    base = {
        "state": SimpleNamespace(),
        "session_key": session_key,
        "slot": slot,
        "client": object(),
        "worker_bound": wr.is_bound(session_key),  # as ``read_bound`` leaves it
    }
    turn = SimpleNamespace(**(base | kw))
    # Its chat is open: a closed one rings nothing (``test_worker_recovery_closed_chats``).
    vars(turn.state).setdefault("_slots", {})[turn.slot.key] = turn.slot
    return turn


def _parked(rec: Any) -> dict[str, str]:
    """Every parked name and the wait it is in (the sign-in wait is the only one)."""
    return dict.fromkeys(rec.signed_out, "signed_out")


def _patch_ring(monkeypatch, rung: list[str]) -> None:
    # chat_runner composes the turn owners onto its own globals, so the bell is
    # looked up there once it is imported.
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    for mod in (seams, chat_runner):
        monkeypatch.setattr(
            mod, "_ring_turn_died", lambda turn, note: rung.append(note), raising=False
        )


def test_the_trace_is_the_retry_count() -> None:
    assert wr.tries_spent("") == 0
    assert wr.tries_spent("wrote w1") == 0
    assert wr.tries_spent(f"{wr.TRACE_PREFIX} 3/{wr.MAX_TRIES}: the agent process died") == 3


def test_backoff_doubles_with_jitter_under_the_cap() -> None:
    for tries in range(10):
        base = min(wr.MAX_DELAY_SECS, wr.FIRST_DELAY_SECS * 2**tries)
        for _ in range(20):
            assert 0.5 * base <= wr.backoff_secs(tries) <= 1.5 * base


def test_the_resume_body_says_why_and_to_check_side_effects() -> None:
    body = wr.resume_body("restart", 2)
    assert "gateway restarted" in body and "try 2 of" in body and "work_brief" in body
    assert "nobody pressed Resume" in body


def test_a_persons_chat_keeps_its_bell(monkeypatch) -> None:
    rung: list[str] = []
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    _patch_ring(monkeypatch, rung)
    seams._notify_turn_died(_turn("dashboard:a-person"), "chat_stopped_error")
    assert rung == ["chat_stopped_error"]
    assert (
        wr.retries_start(_turn("dashboard:a-person", died_notice="chat_stopped_error"), "e")
        is False
    )


def test_a_bound_workers_dead_turn_is_scheduled_not_rung(monkeypatch) -> None:
    _bound_item()
    rung: list[str] = []
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    _patch_ring(monkeypatch, rung)
    tracked: list[asyncio.Task[Any]] = []
    monkeypatch.setattr(wr, "_track", lambda _s, task: tracked.append(task))
    conductor = _Slot(CONDUCTOR.split(":")[-1])
    turn = _turn(WORKER, state=SimpleNamespace(_slots={"c": conductor}))

    async def main() -> wr._Recovery:
        seams._notify_turn_died(turn, "chat_stopped_connection_dropped")
        await finished(tracked[0], "tracked[0]")
        rec = wr.recovery(turn.state)
        if rec.task:
            rec.task.cancel()
        return rec

    rec = asyncio.run(main())
    assert rung == []
    assert rec.due["chat-w"][1] == "runtime_died"


def test_a_refusal_note_is_not_retried() -> None:
    _bound_item()
    assert wr.takes_dead_turn(_turn(WORKER), "chat_stopped_refused") is False


def test_the_recovery_trace_is_progress_with_wake_at_and_keeps_artifacts() -> None:
    item_id = _bound_item()
    wl.apply_worker_report(
        CONDUCTOR, item_id, status="progress", summary="mine", artifacts={"a": "b"}
    )
    got = wl.apply_recovery_report(
        CONDUCTOR, item_id, summary="Auto-resume 1/6: x", wake_at=wr._iso_in(600)
    )
    assert got is not None
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert (item.status, item.artifacts, item.wake_at is not None) == ("progress", {"a": "b"}, True)


def test_a_done_or_reasoned_item_is_not_resumed() -> None:
    item_id = _bound_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="theirs")
    assert wl.apply_recovery_report(CONDUCTOR, item_id, summary="x", wake_at=wr._iso_in(60)) is None
    assert wr.open_item(WORKER) is None


def test_past_the_bound_the_item_is_blocked_with_the_error(monkeypatch) -> None:
    item_id = _bound_item()
    wl.apply_recovery_report(
        CONDUCTOR,
        item_id,
        summary=f"{wr.TRACE_PREFIX} {wr.MAX_TRIES}/{wr.MAX_TRIES}: x",
        wake_at=wr._iso_in(60),
    )
    calls: list[tuple[str, Any]] = []

    async def fake_record(
        state, worker_key, conductor_key, item, summary, *, apply, operation, **_kw
    ):
        calls.append((summary, apply))
        return item

    import kiro_crew.dashboard.memory_guard_report as mgr

    monkeypatch.setattr(mgr, "record_gateway_report", fake_record)
    slot = SimpleNamespace(key="chat-w", running=False, _queue=[], messages=[])
    conductor = SimpleNamespace(key=CONDUCTOR.split(":")[-1])
    state = SimpleNamespace(_slots={"chat-w": slot, "c": conductor})
    monkeypatch.setattr(wr, "_session_key", lambda s: WORKER if s is slot else CONDUCTOR)
    asyncio.run(wr._Recovery(state)._resume("chat-w", "start_failed", "readiness timed out"))
    assert len(calls) == 1
    summary, apply = calls[0]
    assert apply.func is wl.apply_setup_failure_report
    assert "gave up after" in summary and "readiness timed out" in summary


def test_a_throttled_worker_holds_its_retry_outside_the_turn(monkeypatch) -> None:
    _bound_item()
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    ManualClock().install(monkeypatch, wr)  # the hold is as fresh when it is read
    turn = _turn(WORKER)
    person = _turn("dashboard:a-person")

    async def main() -> tuple[bool, bool]:
        held = await wr.hold_instead_of_sleep(turn, 5.0)
        mine = await wr.hold_instead_of_sleep(person, 5.0)
        rec = wr.recovery(turn.state)
        if rec.task:
            rec.task.cancel()
        return held, mine

    held, mine = asyncio.run(main())
    assert (held, mine) == (True, False)
    assert wr.holding(turn.state, turn.slot) and not wr.holding(person.state, person.slot)


def test_a_bound_start_failure_goes_to_the_recovery_not_blocked(monkeypatch) -> None:
    _bound_item()
    seen: list[str] = []

    async def fake_record(state: Any, key: str, text: str, owes: Any = None) -> str:
        seen.append(key)
        return ""

    monkeypatch.setattr(sfr, "record_setup_failure", fake_record)
    handed: list[tuple[str, str]] = []

    async def fake_dead(self, turn, reason, detail, note):
        handed.append((reason, detail))

    monkeypatch.setattr(wr._Recovery, "on_dead_turn", fake_dead)
    tracked: list[asyncio.Task[Any]] = []
    monkeypatch.setattr(wr, "_track", lambda _s, task: tracked.append(task))

    async def main() -> None:
        # A start a retry can cure (the turn rang the bell) goes to the recovery.
        await sfr.note_turn_failure(
            _turn(WORKER, client=None, died_notice="chat_stopped_error"), "MCP timeout"
        )
        # A deterministic refusal (no bell) is reported blocked at once, as before.
        await sfr.note_turn_failure(_turn(WORKER, client=None, died_notice=None), "refused")
        await finished(
            asyncio.gather(*tracked, *list(sfr._IN_FLIGHT)),
            "asyncio.gather(*tracked, *list(sfr._IN_FLIGHT))",
        )

    asyncio.run(main())
    assert handed == [("start_failed", "MCP timeout")]
    assert seen == [WORKER]


def test_a_sign_out_sends_one_canary_then_resumes_the_rest(monkeypatch) -> None:
    monkeypatch.setattr(
        wr, "SIGN_IN_POLL_SECS", 0.01
    )  # flake-ok: a poll interval shortened so the test runs fast; no assertion rides on it
    monkeypatch.setattr(
        wr, "RESUMES_PER_SEC", 1000.0
    )  # flake-ok: a rate, raised so the resumes do not pace the test
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    resumed: list[str] = []
    rec = wr._Recovery(SimpleNamespace())
    still_out = {"round": 0}

    async def fake_resume(name: str, reason: str, detail: str, picked: Any = None) -> None:
        resumed.append(name)
        if still_out["round"] == 0:
            # The first canary comes back signed out: parked again.
            still_out["round"] = 1
            rec.signed_out.add(name)

    monkeypatch.setattr(rec, "_resume", fake_resume)
    rec.signed_out.update("abc")
    asyncio.run(finished(rec._run(), "rec._run()"))
    # a comes back signed out, b is the next canary and fine, then the rest together.
    assert resumed == ["a", "b", "a", "c"]
    assert not _parked(rec)


def test_an_item_whose_worker_session_is_gone_after_a_restart_is_told(monkeypatch) -> None:
    # The fleet drill: after a restart the worker's session was not open, and its
    # item stayed open with no status and no reason for an hour.
    item_id = _bound_item()
    kept = _new_item()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=kept, worker_session_key="dashboard:alive")
    calls: list[tuple[str, str, Any]] = []

    async def fake_record(
        state, worker_key, conductor_key, item, summary, *, apply, operation, **_kw
    ):
        got = await asyncio.to_thread(apply, conductor_key, item, summary=summary)
        calls.append((item, summary, got))
        return item

    import kiro_crew.dashboard.memory_guard_report as mgr

    monkeypatch.setattr(mgr, "record_gateway_report", fake_record)
    monkeypatch.setattr(worker_orphans, "ORPHAN_GRACE_SECS", 0.0)
    alive, conductor = _Slot("alive"), _Slot(CONDUCTOR.split(":")[-1])
    alive.messages = [{"role": "user", "content": "seed"}]
    conductor.messages = [{"role": "user", "content": "goal"}]
    state = SimpleNamespace(_slots={"alive": alive, "c": conductor})
    monkeypatch.setattr(wr, "_session_key", lambda s: "dashboard:" + s.key)
    # A conductor that is gone too has nobody to tell.
    gone = SimpleNamespace(_slots={"alive": _Slot("alive")})
    assert worker_orphans.orphaned_items(worker_orphans._live_keys(gone)) == []
    assert asyncio.run(worker_orphans.report_orphans(state)) == 1
    assert [i for i, _s, _a in calls] == [item_id]
    assert "not open after" in calls[0][1]
    # Told once: a blocked item already says why, so the next start leaves it.
    assert calls[0][2]["item"].status == "blocked"
    assert asyncio.run(worker_orphans.report_orphans(state)) == 0


def test_a_bound_worker_whose_seed_never_ran_is_told(monkeypatch) -> None:
    """A restart between the bind and the seed (a batch start's create, bind, seed)
    leaves a live session with no row at all: not interrupted, so nothing resumes it,
    and not gone, so the orphan sweep passed it. Its item stayed open with no reason."""
    item_id = _bound_item()
    seeded = _new_item()
    wl.apply_conductor_action(
        CONDUCTOR, "bind", item_id=seeded, worker_session_key="dashboard:seeded"
    )
    calls: list[tuple[str, str]] = []

    async def fake_record(
        state, worker_key, conductor_key, item, summary, *, apply, operation, **_kw
    ):
        calls.append((item, summary))
        return item

    import kiro_crew.dashboard.memory_guard_report as mgr

    monkeypatch.setattr(mgr, "record_gateway_report", fake_record)
    monkeypatch.setattr(worker_orphans, "ORPHAN_GRACE_SECS", 0.0)
    unseeded = _Slot(WORKER.split(":")[-1])
    ran = _Slot("seeded")
    ran.messages = [{"role": "user", "content": "seed"}]
    conductor = _Slot(CONDUCTOR.split(":")[-1])
    conductor.messages = [{"role": "user", "content": "goal"}]
    state = SimpleNamespace(_slots={"w": unseeded, "s": ran, "c": conductor})
    monkeypatch.setattr(wr, "_session_key", lambda s: "dashboard:" + s.key)
    assert asyncio.run(worker_orphans.report_orphans(state)) == 1
    assert calls[0][0] == item_id and "seed" in calls[0][1]
    # A session running its first turn, or holding a queued one, is not told.
    calls.clear()
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    busy = _bound_item()
    unseeded.running = True
    assert asyncio.run(worker_orphans.report_orphans(state)) == 0
    unseeded.running = False
    unseeded._queue = [{"content": "seed"}]
    assert asyncio.run(worker_orphans.report_orphans(state)) == 0
    assert busy and not calls


def _resume_harness(monkeypatch, slots: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Run ``_resume`` with no engine: record each resume and each filed report."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard import chat_resume_all as cra
    from kiro_crew.dashboard import state as dstate

    resumed: list[str] = []
    filed: list[str] = []

    async def fake_record(
        state, worker_key, conductor_key, item, summary, *, apply, operation, **_kw
    ):
        # As the real one answers: the item id when the write landed, "" when refused.
        got = await asyncio.to_thread(apply, conductor_key, item, summary=summary)
        # A person's Stop binds reason needs_human onto the same write.
        if is_setup_failure_write(apply):
            filed.append(summary)
        return item if got is not None else ""

    async def settled(_state):
        return None

    async def window(_slot):
        return None

    async def fake_continue(state, slot, *, prepare_dispatch=None, before_dispatch=None, **_kw):
        if prepare_dispatch is not None:
            await prepare_dispatch()  # where the real one traces the resume
        if before_dispatch is not None:
            before_dispatch()  # where the real one checks, with no await before the insert
        resumed.append(slot.key)

    import kiro_crew.dashboard.memory_guard_report as mgr

    monkeypatch.setattr(mgr, "record_gateway_report", fake_record)
    monkeypatch.setattr(cra, "_memory_preparation_settled", settled)
    monkeypatch.setattr(dstate, "load_window_off_loop", window)
    monkeypatch.setattr(ch, "continue_slot_turn", fake_continue)
    monkeypatch.setattr(wr, "_session_key", lambda s: "dashboard:" + s.key)
    return resumed, filed


def test_a_worker_of_a_gone_conductor_is_filed_once_and_left_alone(monkeypatch) -> None:
    """A restart drill: recovery resumed the workers of a conductor whose chat
    was closed, 603 times. A worker is resumed only while its conductor's session is
    live; one whose conductor is gone is filed once, with the reason, and left."""
    item_id = _bound_item()
    state = SimpleNamespace(_slots={"w": _Slot(WORKER.split(":")[-1])})  # closed before the restart
    resumed, filed = _resume_harness(monkeypatch, state._slots)
    rec = wr._Recovery(state)
    asyncio.run(rec._resume("w", "restart", ""))
    asyncio.run(rec._resume("w", "restart", ""))
    assert resumed == []
    assert len(filed) == 1 and "conductor" in filed[0]
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.status == "blocked" and item.summary == filed[0]
    # A dead turn of that worker schedules nothing and rings nothing.
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    asyncio.run(rec.on_dead_turn(_turn(WORKER, state=state), "restart", "", "chat_stopped_error"))
    assert "chat-w" not in rec.due and rung == [] and len(filed) == 1


def test_a_worker_of_a_live_conductor_is_resumed(monkeypatch) -> None:
    """Live means the conductor's session has a slot here: one archived and revived
    is live again, one closed after the restart is gone from then on. A nested
    conductor is a live conductor to its own workers whatever its parent is."""
    _bound_item()
    worker = _Slot(WORKER.split(":")[-1])
    conductor = _Slot(CONDUCTOR.split(":")[-1])
    slots = {"w": worker, "c": conductor}
    state = SimpleNamespace(_slots=slots)
    resumed, filed = _resume_harness(monkeypatch, slots)
    rec = wr._Recovery(state)
    asyncio.run(rec._resume("w", "restart", ""))
    assert resumed == [worker.key] and filed == []
    del slots["c"]  # closed after the restart
    asyncio.run(rec._resume("w", "restart", ""))
    assert resumed == [worker.key] and len(filed) == 1
    slots["c"] = conductor  # revived: its blocked item is resumed again
    asyncio.run(rec._resume("w", "restart", ""))
    assert resumed == [worker.key] * 2


@pytest.mark.parametrize("stop_at", ["", "before_trace", "during_trace"])
def test_a_stop_before_the_real_dispatch_sends_nothing(monkeypatch, stop_at) -> None:
    """The real ``_resume`` with a picked entry: a Stop that drops the entry after the
    resume's reads, before ``continue_slot_turn`` dispatches or while the resume's trace
    is written, sends nothing; with no Stop it is sent."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    worker = _Slot(WORKER.split(":")[-1])
    slots = {"w": worker, "c": _Slot(CONDUCTOR.split(":")[-1])}
    resumed, filed = _resume_harness(monkeypatch, slots)
    rec = wr._Recovery(SimpleNamespace(_slots=slots))
    picked = (float("inf"), "restart", "")
    rec.due["w"] = picked
    real_trace = rec._trace

    async def trace(*args, **kwargs):
        if stop_at == "during_trace":
            rec.due.pop("w", None)  # what ``stop_waits`` does to a due entry
        return await real_trace(*args, **kwargs)

    async def dispatch(state, slot, *, prepare_dispatch=None, before_dispatch=None, **_kw):
        if stop_at == "before_trace":
            rec.due.pop("w")
        await prepare_dispatch()
        before_dispatch()
        resumed.append(slot.key)

    monkeypatch.setattr(rec, "_trace", trace)
    monkeypatch.setattr(ch, "continue_slot_turn", dispatch)
    monkeypatch.setattr(ch, "_is_interrupted", lambda _slot: True)  # so the trace is written
    monkeypatch.setattr(ch, "_has_conversation", lambda _slot: True)
    asyncio.run(rec._resume("w", "restart", "", picked))
    assert resumed == ([] if stop_at else [worker.key])
    assert filed == [] and "w" not in rec.due


def test_after_the_update_boots_own_resume_the_recovery_starts_no_second_turn(
    monkeypatch,
) -> None:
    """After an update stop, main's boot resume (``restart_resume.resume_after_restart``,
    through ``start_resume_all``) and this recovery can both reach a bound worker.
    Both call ``continue_slot_turn`` with ``require_interrupted=True``, which refuses
    under the slot lock a slot that runs, holds a queued entry or whose last turn
    ended cleanly, so whichever comes second starts nothing, and the recovery files no
    trace for a resume that did not run."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard import memory_guard_report as mgr
    from kiro_crew.dashboard.chat_handlers import SlotContinueRefusal

    _bound_item()
    worker = _Slot(WORKER.split(":")[-1])
    slots = {"w": worker, "c": _Slot(CONDUCTOR.split(":")[-1])}
    state = SimpleNamespace(_slots=slots)
    resumed, filed = _resume_harness(monkeypatch, slots)
    traces: list[str] = []

    async def record(state, worker_key, conductor_key, item, summary, *, apply, operation, **_kw):
        traces.append(summary)

    monkeypatch.setattr(mgr, "record_gateway_report", record)
    rec = wr._Recovery(state)

    # The boot's resume has started the worker's turn: the recovery leaves it.
    worker.running = True
    asyncio.run(rec._resume("w", "restart", ""))
    assert resumed == [] and traces == []

    # The boot's resumed turn ended cleanly: the recovery's continue is refused.
    worker.running = False
    refused: list[str] = []

    async def not_interrupted(state, slot, **_kw):
        refused.append(slot.key)
        raise SlotContinueRefusal("the turn did not fail", "turn_not_failed")

    monkeypatch.setattr(ch, "continue_slot_turn", not_interrupted)
    asyncio.run(rec._resume("w", "restart", ""))
    assert refused == [worker.key] and resumed == [] and filed == []
    assert traces == []
    assert "w" not in rec.due


# -- the retry count matches the resumes that ran -----------------------------------


def _counting_harness(monkeypatch, *, refuse: str = "", interrupted: bool = True):
    """``_resume`` against the real ledger: the trace is the real recovery report, and
    the continue runs the recovery's own checks the way ``continue_slot_turn`` does."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard.chat_handlers import SlotContinueRefusal

    resumed, filed = _resume_harness(monkeypatch, {})

    async def fake_continue(state, slot, *, prepare_dispatch=None, **_kw):
        if refuse == "slot_subagents_running":
            raise SlotContinueRefusal("sub-agents are running", refuse)
        if prepare_dispatch is not None:
            await prepare_dispatch()
        if not interrupted:
            raise SlotContinueRefusal("the last turn did not fail", "turn_not_failed")
        resumed.append(slot.key)

    monkeypatch.setattr(ch, "continue_slot_turn", fake_continue)
    monkeypatch.setattr(ch, "_is_interrupted", lambda _slot: interrupted)
    monkeypatch.setattr(ch, "_has_conversation", lambda _slot: True)
    worker = _Slot(WORKER.split(":")[-1])
    state = SimpleNamespace(_slots={"w": worker, "c": _Slot(CONDUCTOR.split(":")[-1])})
    return wr._Recovery(state), resumed, filed


def test_an_item_closed_while_the_resume_waits_gets_no_resume(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_resume_all as cra

    item_id = _bound_item()
    rec, resumed, _filed = _counting_harness(monkeypatch)

    async def closes_meanwhile(_state):
        wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="finished")

    monkeypatch.setattr(cra, "_memory_preparation_settled", closes_meanwhile)
    asyncio.run(rec._resume("w", "restart", ""))
    assert resumed == []
    assert wl.read_work_item(CONDUCTOR, item_id).summary == "finished"


def test_a_refused_resume_spends_no_try(monkeypatch) -> None:
    item_id = _bound_item()
    for refuse, interrupted in (("slot_subagents_running", True), ("", False)):
        rec, resumed, _filed = _counting_harness(
            monkeypatch, refuse=refuse, interrupted=interrupted
        )
        asyncio.run(rec._resume("w", "restart", ""))
        if rec.task:
            rec.task.cancel()
        assert resumed == []
        assert wr.tries_spent(wl.read_work_item(CONDUCTOR, item_id).summary) == 0
    rec, resumed, _filed = _counting_harness(monkeypatch)
    asyncio.run(rec._resume("w", "restart", ""))
    assert resumed == [WORKER.split(":")[-1]]
    assert wr.tries_spent(wl.read_work_item(CONDUCTOR, item_id).summary) == 1


def test_a_worker_given_up_on_stays_given_up_across_a_restart(monkeypatch) -> None:
    item_id = _bound_item()
    wl.apply_recovery_report(
        CONDUCTOR,
        item_id,
        summary=f"{wr.TRACE_PREFIX} {wr.MAX_TRIES}/{wr.MAX_TRIES}: x",
        wake_at=wr._iso_in(60),
    )
    rec, resumed, filed = _counting_harness(monkeypatch)
    asyncio.run(rec._resume("w", "restart", ""))
    assert len(filed) == 1 and wr.tries_spent(filed[0], blocked=True) == wr.MAX_TRIES
    # The next gateway start finds the item blocked with no reason: still spent.
    assert wr.open_item(WORKER) is not None
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    assert resumed == [] and len(filed) == 1


def _given_up(monkeypatch):
    """A worker the recovery gave up on, its slot under its own key."""
    item_id = _bound_item()
    wl.apply_recovery_report(
        CONDUCTOR,
        item_id,
        summary=f"{wr.TRACE_PREFIX} {wr.MAX_TRIES}/{wr.MAX_TRIES}: x",
        wake_at=wr._iso_in(60),
    )
    rec, resumed, filed = _counting_harness(monkeypatch)
    slot = rec.state._slots.pop("w")
    rec.state._slots[slot.key] = slot
    asyncio.run(rec._resume(slot.key, "restart", ""))
    assert len(filed) == 1
    return rec, slot, resumed, filed


def _dies(rec, slot, reason: str) -> None:
    async def main() -> None:
        await rec.on_dead_turn(_turn(WORKER, state=rec.state, slot=slot), reason, "", None)
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())


@pytest.mark.parametrize("reason", ["error", "runtime_died", "start_failed"])
def test_a_death_after_the_give_up_is_reported_before_a_restart_can_lose_it(
    monkeypatch, reason
) -> None:
    rec, slot, resumed, filed = _given_up(monkeypatch)
    _dies(rec, slot, reason)
    assert slot.key not in rec.due  # reported at the death; no resume is left to run
    # The gateway restarts before any resume is due: a new recovery, its restart pass.
    asyncio.run(wr._Recovery(rec.state)._resume(slot.key, "restart", ""))
    assert resumed == [] and len(filed) == 2
    assert wr.tries_spent(filed[-1], blocked=True) == wr.MAX_TRIES


@pytest.mark.parametrize("on", [True, False], ids=["auto_resume on", "off after the take"])
def test_a_death_after_the_give_up_rings_the_switch_bell_once_off(monkeypatch, on) -> None:
    """On, the death files the give-up; off, the bell rings and the item gets the
    switch's own report, which names the new death."""
    rec, slot, resumed, filed = _given_up(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: on)
    _dies(rec, slot, "error")
    for name, (_when, reason, detail) in list(rec.due.items()):
        del rec.due[name]
        asyncio.run(rec._resume(name, reason, detail))
    assert resumed == []
    assert (len(filed) - 1, len(rung)) == ((1, 0) if on else (1, 1))
    if on:  # the cause first; it still counts as every try spent
        assert filed[-1].startswith("Cause: ") and wr.tries_spent(filed[-1], blocked=True) == 6
    else:
        assert filed[-1].startswith(wr.STOPPED_PREFIX)


def test_a_give_up_write_that_raises_before_it_lands_is_reported_once(monkeypatch) -> None:
    import kiro_crew.dashboard.memory_guard_report as mgr

    rec, slot, resumed, filed = _given_up(monkeypatch)
    record = mgr.record_gateway_report
    calls: list[int] = []

    async def raises_first(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("ledger down")
        return await record(*args, **kwargs)

    monkeypatch.setattr(mgr, "record_gateway_report", raises_first)
    _dies(rec, slot, "error")
    assert slot.key in rec.due and len(filed) == 1  # the miss tries again later
    _when, reason, detail = rec.due.pop(slot.key)
    asyncio.run(rec._resume(slot.key, reason, detail))
    assert resumed == [] and len(filed) == 2


def test_a_new_death_after_the_give_up_files_the_report_again(monkeypatch) -> None:
    """A death after the give-up had its bell silenced (``takes_dead_turn``), so the
    report is what reaches the conductor; only a restart finds it already said."""
    item_id = _bound_item()
    wl.apply_recovery_report(
        CONDUCTOR,
        item_id,
        summary=f"{wr.TRACE_PREFIX} {wr.MAX_TRIES}/{wr.MAX_TRIES}: x",
        wake_at=wr._iso_in(60),
    )
    rec, resumed, filed = _counting_harness(monkeypatch)
    asyncio.run(rec._resume("w", "restart", ""))
    deaths = ("error", "runtime_died", "signed_out", "start_failed")
    for reason in deaths:
        asyncio.run(wr._Recovery(rec.state)._resume("w", reason, ""))
    assert resumed == [] and len(filed) == 1 + len(deaths)
    assert all(wr.tries_spent(s, blocked=True) == wr.MAX_TRIES for s in filed)


def test_a_remotely_dispatched_worker_keeps_its_bell(monkeypatch) -> None:
    """Its conductor is on a hub: no slot here holds it, so it is not read as gone."""
    from kiro_crew import remote_dispatch_mailbox as mailbox
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    request = mailbox.parse_work_item(
        {
            "conductor_key": "dashboard:chat-9-hub-conductor",
            "item_id": "it_0000abcd",
            "title": "port the gate",
            "acceptance": {"kind": "human_approval"},
        }
    )
    mailbox.open_mailbox(request, WORKER)
    assert wr.is_bound(WORKER)
    filed: list[str] = []
    import kiro_crew.dashboard.memory_guard_report as mgr

    async def record(state, worker_key, conductor_key, item, summary, *, apply, operation, **_kw):
        filed.append(summary)
        return item

    monkeypatch.setattr(mgr, "record_gateway_report", record)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    tracked: list[asyncio.Task[Any]] = []
    monkeypatch.setattr(wr, "_track", lambda _s, task: tracked.append(task))
    turn = _turn(WORKER, state=SimpleNamespace(_slots={}))

    async def main() -> None:
        seams._notify_turn_died(turn, "chat_stopped_connection_dropped")
        if tracked:
            await finished(tracked[0], "tracked[0]")

    asyncio.run(main())
    assert rung == ["chat_stopped_connection_dropped"] and filed == []


def test_a_death_before_the_client_that_nothing_took_keeps_its_bell(monkeypatch) -> None:
    """Only a start ``retries_start`` handed over is silenced; any other client-less
    death (the process died during its start, past the requeues) still rings."""
    _bound_item()

    async def fake_dead(self, turn, reason, detail, note):
        return None

    monkeypatch.setattr(wr._Recovery, "on_dead_turn", fake_dead)
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    died = _turn(WORKER, client=None)
    assert wr.takes_dead_turn(died, "chat_stopped_connection_dropped") is False
    failed = _turn(WORKER, client=None, died_notice="chat_stopped_error")

    async def main() -> bool:
        return wr.retries_start(failed, "MCP timeout")

    assert asyncio.run(main()) is True
    assert wr.takes_dead_turn(failed, "chat_stopped_error") is True


def _held_slot() -> SimpleNamespace:
    from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND

    rows: list[tuple[str, str]] = []
    slot = SimpleNamespace(
        key="chat-w",
        running=False,
        _stopping=False,
        _stop_generation=0,
        _queue=[{"kind": SYNTHETIC_RECOVERY_KIND, "content": "the person's request"}],
        rows=rows,
        _transient_5xx_retries=2,
    )
    slot.queue_pop = lambda index=0: slot._queue.pop(index)
    slot.append = lambda role, text, *_a, **_k: rows.append((role, text))
    return slot


def _held_turn(slot: SimpleNamespace) -> SimpleNamespace:
    owner = object()
    return SimpleNamespace(
        state=SimpleNamespace(_slots={slot.key: slot}, push_slots_update=lambda: None),
        session_key=WORKER,
        sessions=SimpleNamespace(stop_generation=lambda _key: 0),
        slot=slot,
        client=object(),
        _responsive_owner=owner,
        _responsive_turn=SimpleNamespace(owner=None, interrupted=False),
        _session_stop_gen_at_entry=0,
        _stop_gen_at_entry=0,
    )


def test_a_stop_during_the_throttle_hold_drops_the_held_retry(monkeypatch) -> None:
    """The turn hands its own Stop re-read to the hold, as the transient arm does."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard import chat_runner

    _bound_item()
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    started: list[str] = []

    async def start_next(state, slot, **_kw):
        started.append(slot.key)

    monkeypatch.setattr(ch, "_start_next_queued_turn", start_next)

    throttle = RuntimeError("throttled")

    async def hold_then_release(stop: bool, error: Exception = throttle) -> SimpleNamespace:
        slot = _held_slot()
        turn = _held_turn(slot)

        def on_stop(stopped: bool) -> bool:
            if not (stopped or chat_runner._stop_pressed(turn)):
                return False
            chat_recovery_fabric.end_dropped_transient_replay(slot, error)
            return True

        assert await wr.hold_instead_of_sleep(turn, 5.0, on_stop=on_stop)
        rec = wr.recovery(turn.state)
        if rec.task:
            rec.task.cancel()
        if stop:
            slot._stop_generation += 1  # the person pressed Stop while it was held
        await rec._release_hold(slot.key)
        return slot

    stopped = asyncio.run(hold_then_release(True))
    assert stopped._queue == [] and started == []
    assert stopped.rows == [("error", TRANSIENT_THROTTLE_GIVE_UP_TEXT)]
    assert stopped._transient_5xx_retries == 0
    dropped = asyncio.run(hold_then_release(True, ConnectionResetError("reset by peer")))
    assert dropped.rows == [("error", TRANSIENT_GIVE_UP_TEXT)]
    kept = asyncio.run(hold_then_release(False))
    assert len(kept._queue) == 1 and started == ["chat-w"] and kept.rows == []


# -- a dead worker turn never ends in silence ----------------------------------------


def _trace_fails(monkeypatch) -> None:
    """Every resume trace fails (a ledger write that does not land); reports still do."""
    import kiro_crew.dashboard.memory_guard_report as mgr

    real = mgr.record_gateway_report

    async def record(state, worker_key, conductor_key, item, summary, *, apply, operation, **_kw):
        if summary.startswith(wr.TRACE_PREFIX):
            raise OSError("transient ledger failure")
        return await real(
            state, worker_key, conductor_key, item, summary, apply=apply, operation=operation
        )

    monkeypatch.setattr(mgr, "record_gateway_report", record)


def test_a_trace_that_does_not_land_is_tried_again_then_rings(monkeypatch) -> None:
    _bound_item()
    rec, resumed, _filed = _counting_harness(monkeypatch)
    _trace_fails(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)

    async def main() -> list[bool]:
        scheduled = []
        for _ in range(wr.MAX_TRIES):
            await rec._resume("w", "runtime_died", "")
            scheduled.append(rec.due.pop("w", None) is not None)
        if rec.task:
            rec.task.cancel()
        return scheduled

    scheduled = asyncio.run(main())
    assert resumed == []
    assert scheduled == [True] * (wr.MAX_TRIES - 1) + [False]
    assert rung == ["chat_stopped_error"]


def test_a_signed_out_release_whose_trace_fails_waits_with_the_signed_out(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    _trace_fails(monkeypatch)
    worker = SimpleNamespace(
        key=WORKER.split(":")[-1],
        running=False,
        messages=[],
        _queue=[{"kind": "", "content": "do the thing"}],
        _last_turn_auth_required=True,
    )
    rec.state._slots["w"] = worker
    rec.state.push_slots_update = lambda: None
    released: list[str] = []

    async def start_next(_state, slot, **_kw):
        released.append(slot.key)

    monkeypatch.setattr(ch, "_start_next_queued_turn", start_next)

    async def main() -> None:
        await rec._resume("w", "signed_out", "")
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert released == [] and worker._last_turn_auth_required is True
    assert "w" in _parked(rec)


def test_a_workers_own_text_like_the_give_up_still_resumes(monkeypatch) -> None:
    item_id = _bound_item()
    wl.apply_worker_report(
        CONDUCTOR,
        item_id,
        status="progress",
        summary=f"{wr.GAVE_UP_PREFIX} 6 tries earlier; I picked it up by hand.",
    )
    rec, resumed, filed = _counting_harness(monkeypatch)
    asyncio.run(rec._resume("w", "runtime_died", ""))
    assert resumed == [WORKER.split(":")[-1]] and filed == []


@pytest.mark.parametrize("closed", ["removed", "replaced"])
def test_a_chat_closed_while_the_resume_waits_starts_no_turn(monkeypatch, closed) -> None:
    """The chat is closed (or its name registers a new chat) during the resume's
    awaits: the dispatch finds a slot that is not the registered one, and no
    turn starts outside the registry."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    worker = _Slot(WORKER.split(":")[-1])
    slots = {"w": worker, "c": _Slot(CONDUCTOR.split(":")[-1])}
    resumed, filed = _resume_harness(monkeypatch, slots)
    rec = wr._Recovery(SimpleNamespace(_slots=slots))
    picked = (float("inf"), "restart", "")
    rec.due["w"] = picked

    async def dispatch(state, slot, *, prepare_dispatch=None, before_dispatch=None, **_kw):
        await prepare_dispatch()
        if closed == "removed":
            del slots["w"]
        else:
            slots["w"] = _Slot(worker.key)
        before_dispatch()
        resumed.append(slot.key)

    monkeypatch.setattr(ch, "continue_slot_turn", dispatch)
    monkeypatch.setattr(ch, "_is_interrupted", lambda _slot: True)
    monkeypatch.setattr(ch, "_has_conversation", lambda _slot: True)
    asyncio.run(rec._resume("w", "restart", "", picked))
    assert resumed == [] and filed == [] and "w" not in rec.due


def test_a_stop_that_found_no_wait_still_stops_the_resume_scheduled_after_it(monkeypatch) -> None:
    """A Stop on the idle worker before its resume is scheduled (a gateway start still
    reading the items, or a dead turn still being read) finds no wait to drop. It is
    told at once as one that found a wait, and the resume scheduled after it starts no
    turn and tells nothing more."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    worker = _Slot(WORKER.split(":")[-1])
    slots = {worker.key: worker, "c": _Slot(CONDUCTOR.split(":")[-1])}
    resumed, filed = _resume_harness(monkeypatch, slots)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    monkeypatch.setattr(ch, "_is_interrupted", lambda _slot: True)
    monkeypatch.setattr(ch, "_has_conversation", lambda _slot: True)
    rec = wr._Recovery(SimpleNamespace(_slots=slots))

    async def settled(what: str) -> None:
        here = asyncio.current_task()
        await finished(asyncio.gather(*[t for t in asyncio.all_tasks() if t is not here]), what)

    async def main() -> tuple[list[str], int]:
        told = rec.stop_waits(worker, False)
        assert told is not None and await told is None  # no wait: the route says "not running"
        await settled("the tell")
        told = (list(rung), len(filed))
        picked = rec.due[worker.key] = (float("inf"), "restart", "")
        await rec._send_due(worker.key, picked)  # as the scheduler sends it
        await settled("the resume")
        return told

    assert asyncio.run(main()) == (["chat_stopped_error"], 1)  # told at the Stop itself
    assert resumed == [] and worker.key not in rec.due
    assert rung == ["chat_stopped_error"] and len(filed) == 1


def test_the_switch_turned_off_while_the_resume_waits_starts_no_turn(monkeypatch) -> None:
    """``work_ledger.auto_resume`` is read again at the dispatch: turned off during the
    resume's awaits, it starts no turn, and the death is told as off."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    worker = _Slot(WORKER.split(":")[-1])
    slots = {worker.key: worker, "c": _Slot(CONDUCTOR.split(":")[-1])}
    resumed, filed = _resume_harness(monkeypatch, slots)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    monkeypatch.setattr(ch, "_is_interrupted", lambda _slot: True)
    monkeypatch.setattr(ch, "_has_conversation", lambda _slot: True)
    rec = wr._Recovery(SimpleNamespace(_slots=slots))
    switch = [True]
    monkeypatch.setattr(wr, "auto_resume_on", lambda: switch[0])

    async def dispatch(state, slot, *, prepare_dispatch=None, before_dispatch=None, **_kw):
        await prepare_dispatch()
        switch[0] = False  # turned off during the resume's awaits
        before_dispatch()
        resumed.append(slot.key)

    monkeypatch.setattr(ch, "continue_slot_turn", dispatch)

    async def main() -> None:
        picked = rec.due[worker.key] = (float("inf"), "restart", "")
        await rec._resume(worker.key, "restart", "", picked)
        here = asyncio.current_task()
        await finished(
            asyncio.gather(*[t for t in asyncio.all_tasks() if t is not here]), "the tell"
        )

    asyncio.run(main())
    assert resumed == [] and worker.key not in rec.due
    assert rung == ["chat_stopped_error"] and len(filed) == 1


def test_a_restored_worker_whose_seed_left_its_window_is_seeded(tmp_path, monkeypatch) -> None:
    """A restored slot holds only its newest rows. A worker whose last turn alone
    outgrew that window has no opening row in memory, yet it was seeded: the rows
    before the window are on disk, so it is neither unseeded nor orphaned."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    key = f"dashboard:{WORKER}"
    state.conversation_log.append(key, "user", "seed")
    for i in range(600):
        state.conversation_log.append(key, "assistant", f"step {i}")
    slot = _rehydrate_slot_from_history(state, key)
    assert slot is not None and slot._disk_older_count > 0
    assert not any(r.get("role") == "user" for r in slot.messages)
    assert worker_orphans._never_seeded(slot) is False


def test_a_conductor_whose_tab_waits_for_its_restore_is_not_gone() -> None:
    state = SimpleNamespace(_slots={}, unrestored_slot_keys={"chat-1"})
    assert wr._conductor_live(state, "dashboard:chat-1") is True
    assert wr._conductor_live(state, "chat-2") is False


def test_a_binding_another_handle_holds_for_a_moment_is_still_swept(monkeypatch) -> None:
    """Windows refuses a read while a writer replaces the file: a pass that skipped it
    would leave the item with no worker and no word."""
    from kiro_crew import atomic_write

    _bound_item()
    held = [PermissionError(13, "sharing violation")]
    real = atomic_write._read_bytes

    def read(path: Any, cap: Any) -> bytes:
        if held and path.parent == wl.bindings_dir():
            raise held.pop()
        return real(path, cap)

    monkeypatch.setattr(atomic_write, "_read_bytes", read)
    monkeypatch.setattr(Path, "read_text", lambda self, **_kw: read(self, None).decode())
    monkeypatch.setattr(atomic_write, "retry_read_sharing_window", _twice)
    assert len(worker_orphans.orphaned_items({wr._worker_key(CONDUCTOR)})) == 1 and not held


def _twice(read: Any, _path: Any) -> Any:
    try:
        return read()
    except PermissionError:
        return read()


def test_a_worker_that_holds_only_a_note_was_never_seeded() -> None:
    """A ``/note`` row shows text and starts no turn; the seed's own row does."""
    slot = _Slot("w")
    slot.messages = [{"role": "inject", "content": "a note", "meta": {"injectKind": "note"}}]
    assert worker_orphans._never_seeded(slot) is True
    slot.messages.append({"role": "user", "content": "the seed"})
    assert worker_orphans._never_seeded(slot) is False


@pytest.mark.parametrize(
    "text",
    [
        "Auto-resume 6/6: copied from the brief",
        "Automatic resume gave up after 6 tries",
        "Cause: x. Automatic resume gave up after 6 tries",
    ],
)
def test_a_workers_own_text_never_counts_as_tries(text: str) -> None:
    said = wr.worker_words(text)
    assert wr.tries_spent(said, blocked=True) == 0
    assert said.replace("\u00a0", " ") == text
    assert wr.worker_words("wrote w1") == "wrote w1"
    full = text.ljust(wl.MAX_SUMMARY_CHARS, "x")
    kept = wr.worker_words(full)
    assert kept.replace("\u00a0", " ") == full, "a summary at the limit lost its end"


def test_a_stop_whose_tell_was_cancelled_is_not_answered_as_saved(monkeypatch) -> None:
    async def run() -> bool:
        slot = _Slot("w")
        rec = wr._Recovery(SimpleNamespace(_slots={"w": slot}, _background_tasks=set()))
        told: list[asyncio.Task[Any]] = []
        monkeypatch.setattr(wr, "_track", lambda _s, task: told.append(task))

        async def parked(*_a: Any) -> None:
            await asyncio.Event().wait()

        monkeypatch.setattr(rec, "_resume", parked)
        saved = rec.stop_waits(slot, True)
        assert saved is not None
        await asyncio.sleep(0)
        told[0].cancel()
        return await saved

    assert asyncio.run(run()) is False


def test_a_stop_during_a_signed_out_start_is_told_to_the_item(monkeypatch) -> None:
    """The start handed its sign-out to the bell's choke point; the Stop changes why."""
    from kiro_crew.dashboard import chat_runner

    _bound_item()
    seen: list[str] = []

    async def dead(self, turn, reason, detail, note):
        seen.append(reason)

    monkeypatch.setattr(wr._Recovery, "on_dead_turn", dead)
    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda _t: True)
    turn = _turn(
        WORKER,
        client=None,
        died_notice="chat_stopped_signed_out",
        _session_stop_gen_at_entry=0,
    )
    tasks: list[asyncio.Task[Any]] = []
    monkeypatch.setattr(wr, "_track", lambda _s, task: tasks.append(task))

    async def main() -> bool:
        assert wr.retries_start(turn, "signed out")
        took = wr.takes_dead_turn(turn, "chat_stopped_signed_out")
        await asyncio.gather(*tasks)
        return took

    assert asyncio.run(main()) is True and seen == ["stopped"]


def test_a_dead_turn_whose_item_cannot_be_read_is_tried_again(monkeypatch) -> None:
    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    slot = rec.state._slots["w"]
    rec.state._slots[slot.key] = slot
    real, down = wl.read_work_item, [True]

    def read(*args: Any, strict: bool = False, **kw: Any) -> Any:
        if down[0]:
            if strict:
                raise OSError("ledger down")
            return None
        return real(*args, strict=strict, **kw)

    monkeypatch.setattr(wl, "read_work_item", read)
    rec._ensure_running = lambda: None  # type: ignore[method-assign]
    turn = _turn(WORKER, state=rec.state, slot=slot)
    assert wr._start_reason(WORKER) == "restart", "a start keeps an item it cannot read"
    asyncio.run(rec.on_dead_turn(turn, "runtime_died", "", "chat_stopped_error"))
    assert slot.key in rec.due and rung == []


def _orphan_world(monkeypatch) -> tuple[Any, str, tuple[str, str], list[asyncio.Task[Any]]]:
    item_id = _bound_item()
    _counting_harness(monkeypatch)
    conductor = _Slot(CONDUCTOR.split(":")[-1])
    conductor.messages = [{"role": "user", "content": "goal"}]
    state = SimpleNamespace(_slots={conductor.key: conductor})
    tasks: list[asyncio.Task[Any]] = []
    monkeypatch.setattr(wr, "_track", lambda _s, task: tasks.append(task))
    owes = wl.read_binding(wr._worker_key(WORKER))
    assert owes is not None and owes[1] == item_id
    return state, wr._worker_key(WORKER), owes, tasks


def test_an_orphan_report_never_replaces_a_report_made_meanwhile(monkeypatch) -> None:
    import kiro_crew.dashboard.memory_guard_report as mgr

    state, worker, owes, _tasks = _orphan_world(monkeypatch)
    real = mgr.record_gateway_report

    async def late(*args: Any, **kwargs: Any) -> Any:  # the board lock came late
        wl.apply_worker_report(CONDUCTOR, owes[1], status="done", summary="it is done")
        return await real(*args, **kwargs)

    monkeypatch.setattr(mgr, "record_gateway_report", late)
    assert worker_orphans._orphan(worker, worker_orphans._live_keys(state)) == owes
    assert (
        asyncio.run(worker_orphans._tell_orphan(state, worker, owes, worker_orphans.ORPHAN_SUMMARY))
        is None
    )
    assert wl.read_work_item(CONDUCTOR, owes[1]).summary == "it is done"


def test_a_worker_that_starts_while_the_sweep_waits_for_the_board_keeps_its_report(
    monkeypatch,
) -> None:
    """The sweep judged the worker unseeded, then waited for the board lock. The worker
    ran its seed and reported meanwhile: under the lock it is live, so its report stays."""
    import kiro_crew.dashboard.memory_guard_report as mgr

    state, worker, owes, _tasks = _orphan_world(monkeypatch)
    state._slots["w"] = slot = _Slot(worker)
    real, live_keys, read_on = mgr.record_gateway_report, worker_orphans._live_keys, []

    def noting(got: Any) -> set[str]:
        read_on.append(threading.get_ident())
        return live_keys(got)

    async def late(*args: Any, **kwargs: Any) -> Any:  # the board lock came late
        slot.messages = [{"role": "user", "content": "seed"}]
        wl.apply_worker_report(CONDUCTOR, owes[1], status="progress", summary="half done")
        return await real(*args, **kwargs)

    monkeypatch.setattr(worker_orphans, "_live_keys", noting)
    monkeypatch.setattr(mgr, "record_gateway_report", late)
    assert worker_orphans._orphan(worker, live_keys(state)) == owes
    assert (
        asyncio.run(
            worker_orphans._tell_orphan(state, worker, owes, worker_orphans.UNSEEDED_SUMMARY)
        )
        is None
    )
    item = wl.read_work_item(CONDUCTOR, owes[1])
    assert (item.status, item.summary) == ("progress", "half done")
    assert set(read_on) == {threading.get_ident()}, "the slots are read on the event loop"


def test_an_orphan_seeded_by_hand_meanwhile_is_not_told(monkeypatch) -> None:
    state, worker, owes, _tasks = _orphan_world(monkeypatch)
    state._slots["w"] = back = _Slot(worker)
    back.running = True
    assert (
        asyncio.run(worker_orphans._tell_orphan(state, worker, owes, worker_orphans.ORPHAN_SUMMARY))
        is None
    )
    assert wl.read_work_item(CONDUCTOR, owes[1]).status is None


@pytest.mark.parametrize("answers", [True, False])
def test_a_worker_the_start_could_not_read_is_read_again_before_it_is_an_orphan(
    monkeypatch, answers
) -> None:
    """Its open item names it: it comes back like the others, or the conductor is told."""
    from kiro_crew.dashboard import owed_tabs, transient_resume

    state, _worker, owes, _tasks = _orphan_world(monkeypatch)
    name, read = WORKER.split(":")[-1], []
    state.unrestored_slot_keys = {name, "chat-of-a-person"}

    async def again(_state: Any, key: str, _timeout: float) -> str:
        read.append(key)
        if answers:
            state._slots[key] = slot = _Slot(key)
            slot.messages = [{"role": "user", "content": "seed"}]
        return owed_tabs.BUILT if answers else owed_tabs.LOADING

    monkeypatch.setattr(owed_tabs, "wait_for_tab", again)
    monkeypatch.setattr(worker_orphans, "ORPHAN_GRACE_SECS", 0.0)

    async def main() -> int:
        await transient_resume.read_workers_again(state)
        return await worker_orphans.report_orphans(state)

    assert asyncio.run(main()) == (0 if answers else 1)
    assert read == [name], "only a worker with an open item is read again"
    assert wl.read_work_item(CONDUCTOR, owes[1]).status == (None if answers else "blocked")


def test_a_conductor_whose_tab_is_still_coming_back_is_not_gone(monkeypatch) -> None:
    from kiro_crew.dashboard import owed_tabs

    class _State(SimpleNamespace):
        __hash__ = object.__hash__

    state = _State(_slots={}, restoring_open_slot_keys=frozenset())
    assert wr._conductor_live(state, CONDUCTOR) is False
    owed_tabs.expect(state)
    assert wr._conductor_live(state, CONDUCTOR) is True
    owed_tabs.end(state)
    assert wr._conductor_live(state, CONDUCTOR) is False


def test_an_orphan_report_that_did_not_land_is_tried_again(monkeypatch) -> None:
    import kiro_crew.dashboard.memory_guard_report as mgr

    state, worker, owes, tasks = _orphan_world(monkeypatch)
    real, fails = mgr.record_gateway_report, [2]

    async def record(*args: Any, **kwargs: Any) -> Any:
        if fails[0]:
            fails[0] -= 1
            return ""
        return await real(*args, **kwargs)

    monkeypatch.setattr(mgr, "record_gateway_report", record)
    monkeypatch.setattr(worker_orphans, "ORPHAN_GRACE_SECS", 0.0)
    monkeypatch.setattr(wr, "backoff_secs", lambda _n: 0.0)  # flake-ok: no wait between tries

    async def main() -> int:
        told = await worker_orphans.report_orphans(state)
        await asyncio.gather(*tasks)
        return told

    assert asyncio.run(main()) == 0 and len(tasks) == 1
    item = wl.read_work_item(CONDUCTOR, owes[1])
    assert item.status == "blocked" and item.summary.startswith(worker_orphans.ORPHAN_SUMMARY)


def test_work_handed_back_by_a_fail_verdict_is_resumed_and_told(monkeypatch) -> None:
    """``done``, ruled ``fail``: the correction's turn is the worker's again. The verdict
    leaves the status, so the recovery and its reports read the verdict beside it."""
    item_id = _bound_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="did it")
    assert wr.open_item(WORKER) is None and wr._start_reason(WORKER) == ""
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict="fail", fails=1)
    rec, resumed, _filed = _counting_harness(monkeypatch)
    assert wr._start_reason(WORKER) == "restart"
    asyncio.run(rec._resume("w", "restart", ""))
    assert len(resumed) == 1
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.status == "progress" and wr.tries_spent(item.summary) == 1


def test_a_start_leaves_a_parked_worker_to_the_sign_in_probe(monkeypatch) -> None:
    """Every parked worker would start on the engine that is still signed out."""
    from kiro_crew.dashboard import chat_resume_all as cra
    from kiro_crew.dashboard import transient_resume

    item_id = _bound_item()
    wl.apply_recovery_report(
        CONDUCTOR, item_id, summary=wr.RECOVERY_SIGN_IN_WAIT, wake_at=wr._iso_in(60)
    )
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    state = rec.state
    setattr(state, wr._ATTR, rec)
    rec._ensure_running = lambda: None  # type: ignore[method-assign]

    async def nothing(*_a: Any) -> int:
        return 0

    monkeypatch.setattr(cra, "_memory_preparation_settled", nothing)
    monkeypatch.setattr(
        cra, "collect_interrupted_idle", lambda *_a, **_k: [("w", state._slots["w"])]
    )
    monkeypatch.setattr(transient_resume, "reschedule_after_start", nothing)
    monkeypatch.setattr(worker_orphans, "report_orphans", nothing)
    monkeypatch.setattr("kiro_crew.dashboard.work_dispatch_batch.restart_unstarted", nothing)
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    real = wr._start_reason
    gone = _Slot("gone")

    def reason(key: str) -> str:  # this one's chat closes while the items are read
        state._slots.pop("gone", None)
        return real(WORKER)

    state._slots["gone"] = gone
    monkeypatch.setattr(wr, "_start_reason", reason)
    monkeypatch.setattr(wr, "is_bound", lambda _key: True)
    monkeypatch.setattr(
        cra,
        "collect_interrupted_idle",
        lambda *_a, **_k: [("gone", gone), ("w", state._slots["w"])],
    )
    asyncio.run(wr.resume_after_start(state))
    assert rec.signed_out == {"w"} and "w" not in rec.due


@pytest.mark.parametrize("gone", ["chat", "item"])
def test_a_canary_that_sent_no_turn_tests_nothing(monkeypatch, gone) -> None:
    """Its chat or its item closed while it was parked: the sign-in is still unknown."""
    item_id = _bound_item()
    rec, resumed, _filed = _counting_harness(monkeypatch)
    rec.signed_out, rec.canary, rec.noticed_sign_out = {"other"}, "w", True
    if gone == "chat":
        del rec.state._slots["w"]
    else:
        wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    asyncio.run(rec._resume("w", "signed_out", ""))
    assert resumed == [] and rec.canary == ""
    assert rec.noticed_sign_out and rec.signed_out == {"other"}


def test_an_unanswered_question_is_not_resumed_over(monkeypatch) -> None:
    """The worker asked and its process died: the question stays for the conductor, and
    the death rings the bell. Answered, the worker's next death is resumed again."""
    item_id = _bound_item()
    wl.apply_worker_report(CONDUCTOR, item_id, status="question", summary="a or b?")
    rec, resumed, filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    turn = _turn(WORKER, state=rec.state, slot=rec.state._slots["w"])
    asyncio.run(rec.on_dead_turn(turn, "runtime_died", "", "chat_stopped_error"))
    assert wr._start_reason(WORKER) == "" and rec.due == {} and filed == []
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert (item.status, item.summary, rung) == ("question", "a or b?", ["chat_stopped_error"])
    asyncio.run(rec.on_dead_turn(turn, "start_failed", "no process", None))
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert (item.status, item.summary, len(rung)) == ("question", "a or b?", 2)
    wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="b")
    assert wr._start_reason(WORKER) == "restart"


@pytest.mark.parametrize("answer_first", (True, False))
def test_a_question_is_answered_by_what_follows_it(monkeypatch, answer_first) -> None:
    """In one second the order decides, and a person's answer typed into the worker
    counts: after it a gateway start resumes the interrupted worker."""
    from kiro_crew import work_ledger_writes as writes

    item_id = _bound_item()
    monkeypatch.setattr(wl, "_now_iso", lambda: "2026-01-01T00:00:00+00:00")
    if answer_first:
        wl.apply_conductor_action(CONDUCTOR, "decide", item_id=item_id, decision="b")
        wl.apply_worker_report(CONDUCTOR, item_id, status="question", summary="and c?")
        assert wr._start_reason(WORKER) == ""
        return
    wl.apply_worker_report(CONDUCTOR, item_id, status="question", summary="a or b?")
    writes.apply_person_steer(CONDUCTOR, item_id, "take b")
    assert wr._start_reason(WORKER) == "restart"


@pytest.mark.parametrize("restored", [True, False], ids=["restored cards", "own retry"])
def test_a_parked_workers_queue_is_released_only_when_it_can_start(monkeypatch, restored) -> None:
    """After a restart the queue holds cards that wait for a person: the drain starts
    none, so the worker's own turn is resumed instead."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

    _bound_item()
    rec, resumed, _filed = _counting_harness(monkeypatch)
    drained: list[str] = []

    async def drain(_state, slot, *, before_dispatch) -> bool:
        drained.append(slot.key)
        return bool(before_dispatch())

    monkeypatch.setattr(ch, "_start_next_queued_turn", drain)
    rec.state.push_slots_update = lambda: None
    slot = rec.state._slots["w"]
    slot._queue = [{"content": "next", **({RESTORED_QUEUE_KEY: True} if restored else {})}]
    asyncio.run(rec._resume("w", "signed_out", ""))
    assert (resumed, drained) == (([slot.key], []) if restored else ([], [slot.key]))
