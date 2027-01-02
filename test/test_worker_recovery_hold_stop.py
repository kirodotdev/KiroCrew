"""A person's Stop while a bound worker's throttle retry is held off the turn.

The transient arm (``chat_runner._on_acp_transient_retry``) ends a dispatched worker's
turn and holds its retry in the queue (``worker_recovery.hold_instead_of_sleep``), so the
slot is idle while it waits. A Stop then finds no turn to cancel. It must still drop the
held retry and end the ladder as a Stop in the turn does, by the Stop button and by the
session-scoped stop, and leave a person's own queued message alone.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import work_ledger_helpers
from compaction_stop_declined_helpers import _dashboard_state
from work_ledger_helpers import CONDUCTOR, WORKER, _new_item

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND
from kiro_crew.testing.clock import ManualClock

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home


def _insert_recovery(turn, index, message, *, kind, payload=None, **_kw):
    # shortcut: the real _queue_recovery needs a whole running turn; this inserts the
    # same head entry, which is all the hold, the Stop and the release read.
    turn.slot.queue_insert(index, message, kind=kind, payload=payload or "")


def _setup(tmp_path, monkeypatch, clock: ManualClock | None = None):
    """A held worker turn's world. The recovery's clock is frozen, so a hold ends
    only when the test moves *clock* past it."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import acp_recovery

    (clock or ManualClock()).install(monkeypatch, wr)
    item = _new_item()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=WORKER)
    state = _dashboard_state(tmp_path)
    state.sessions.stop_generation = MagicMock(return_value=0)
    state.sessions.stop_turn = AsyncMock(return_value="soft")
    slot = state.get_or_create_slot(WORKER)
    slot.append("user", "do the thing")
    for mod in (chat_runner, acp_recovery):
        monkeypatch.setattr(mod, "acp_error_is_throttle", lambda _e: True, raising=False)
        monkeypatch.setattr(mod, "acp_error_is_connection_failure", lambda _e: False, raising=False)
        monkeypatch.setattr(mod, "_shared_dependency_delay", lambda *_a, **_k: 10.0, raising=False)
        monkeypatch.setattr(mod, "_discard_unanswered_attempt", AsyncMock(), raising=False)
        monkeypatch.setattr(mod, "_turn_account", lambda _t: "", raising=False)
        monkeypatch.setattr(mod, "_queue_recovery", _insert_recovery, raising=False)
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    started: list[str] = []

    async def start_next(_state, s, **_kw):
        started.append(s.key)

    monkeypatch.setattr(ch, "_start_next_queued_turn", start_next)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: MagicMock())
    turn = SimpleNamespace(
        state=state,
        sessions=state.sessions,
        session_key=WORKER,
        slot=slot,
        client=object(),
        _is_synthetic=False,
        _message_without_merge_cards="do the thing",
        _msg="do the thing",
        _prompt_depth=0,
        _responsive_owner=object(),
        _responsive_turn=SimpleNamespace(owner=None, interrupted=False),
        _session_stop_gen_at_entry=0,
        _stop_gen_at_entry=slot._stop_generation,
        _current_message="do the thing",
        _current_recovery_provenance=None,
    )
    return state, slot, turn, started


async def _held(turn) -> wr._Recovery:
    from kiro_crew.dashboard import chat_runner

    await chat_runner._on_acp_transient_retry(turn, RuntimeError("ThrottlingException"))
    rec = wr.recovery(turn.state)
    if rec.task:
        rec.task.cancel()
    assert wr.holding(turn.state, turn.slot)
    return rec


def _kinds(slot) -> list[str]:
    return [e.get("kind") for e in slot._queue]


def _errors(slot) -> int:
    return sum(1 for m in slot.messages if m.get("role") == "error")


def test_with_no_stop_the_held_retry_runs(tmp_path, monkeypatch):
    _state, slot, turn, started = _setup(tmp_path, monkeypatch)

    async def main():
        rec = await _held(turn)
        await rec._release_hold(slot.key)

    asyncio.run(main())
    assert started == [slot.key] and _kinds(slot) == [SYNTHETIC_RECOVERY_KIND]


def test_the_stop_button_while_held_drops_the_retry_and_keeps_a_persons_message(
    tmp_path, monkeypatch
):
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    state, slot, turn, started = _setup(tmp_path, monkeypatch)

    async def main() -> dict:
        rec = await _held(turn)
        slot.queue_append("a person's next message")
        before = _errors(slot)
        reply = await stop_slot_turn(state, slot)
        assert _errors(slot) == before + 1  # the ladder's give-up row
        await rec._release_hold(slot.key)
        return reply

    audited = MagicMock()
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: audited)
    reply = asyncio.run(main())
    assert reply == {"ok": True, "info": wr.RETRY_DROPPED}
    assert _kinds(slot) == [""] and started == [slot.key]
    [row] = [c.kwargs for c in audited.log_tool_invocation.call_args_list]
    assert row["outcome"] == "held_retry_dropped"


def test_a_bot_that_drops_a_held_retry_is_not_told_nothing_was_stopped():
    from mcp_dashboard_folders_helpers import _call

    from kiro_crew.mcp_tools.table import Caller

    out, _ = _call(
        "session_stop",
        {"target": "peer"},
        {
            "POST /api/session-control/stop": {
                "ok": True,
                "target": "peer",
                "info": wr.RETRY_DROPPED,
            }
        },
        Caller.strict("dashboard:chat-verified"),
    )
    assert "nothing to stop" not in out and "held automatic retry was dropped" in out


def test_the_session_stop_while_held_drops_the_retry(tmp_path, monkeypatch):
    from kiro_crew.dashboard import session_control as sc

    state, slot, turn, started = _setup(tmp_path, monkeypatch)
    caller = state.get_or_create_slot(CONDUCTOR)

    async def warm() -> None:
        return None

    monkeypatch.setattr(sc, "sel", lambda: MagicMock())
    monkeypatch.setattr(sc, "prewarm_enabled_check", warm)
    monkeypatch.setattr(sc, "authorize_target", lambda *_a, **_k: slot)

    async def main() -> dict:
        rec = await _held(turn)
        out = await sc.stop_target(
            state, caller_session_key=f"dashboard:{caller.key}", target=slot.key
        )
        await rec._release_hold(slot.key)
        return out

    asyncio.run(main())
    assert _kinds(slot) == [] and started == [] and _errors(slot) >= 1


def test_a_stop_while_held_never_drops_a_persons_message_at_the_head(tmp_path, monkeypatch):
    """Only the held retry is dropped: a head that is not the recovery entry stays."""
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    state, slot, turn, _started = _setup(tmp_path, monkeypatch)

    async def main() -> dict:
        await _held(turn)
        slot.queue_pop(0)
        slot.queue_append("a person's next message")
        return await stop_slot_turn(state, slot)

    reply = asyncio.run(main())
    assert reply["info"] == "not running" and _kinds(slot) == [""]


def test_a_stop_while_held_drops_the_retry_behind_a_persons_card(tmp_path, monkeypatch):
    """A steer the turn left can stand ahead of the replay: the retry still goes, the
    person's card stays, and no give-up row is written while a retry can still run."""
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    state, slot, turn, started = _setup(tmp_path, monkeypatch)

    async def main() -> dict:
        rec = await _held(turn)
        slot.queue_insert(0, "a person's card")
        reply = await stop_slot_turn(state, slot)
        await rec._release_hold(slot.key)
        return reply

    audited = MagicMock()
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: audited)
    reply = asyncio.run(main())
    assert reply == {"ok": True, "info": wr.RETRY_DROPPED}
    assert _kinds(slot) == [""] and started == [slot.key]
    [row] = [c.kwargs for c in audited.log_tool_invocation.call_args_list]
    assert row["outcome"] == "held_retry_dropped"


def test_a_stop_while_a_retry_is_held_again_drops_it(tmp_path, monkeypatch):
    """The release raised, so the retry is held again: a Stop still drops it."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    state, slot, turn, _started = _setup(tmp_path, monkeypatch)

    async def fails(_state, _slot, **_kw):
        raise RuntimeError("drain failed")

    async def main() -> dict:
        rec = await _held(turn)
        monkeypatch.setattr(ch, "_start_next_queued_turn", fails)
        await rec._release_hold(slot.key)
        assert slot.key in rec.holds  # held again
        reply = await stop_slot_turn(state, slot)
        if rec.task:
            rec.task.cancel()
        return reply

    reply = asyncio.run(main())
    assert reply["info"] == "held retry dropped" and _kinds(slot) == []


def test_a_handled_stop_never_drops_a_persons_resume_at_a_later_release(tmp_path, monkeypatch):
    """Release 1 dequeues the retry, then raises. The retry turn runs, the person
    stops it and presses Resume. The next release must not act on that old Stop."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard.chat_handlers import continue_slot_turn

    state, slot, turn, started = _setup(tmp_path, monkeypatch)

    async def dequeue_then_raise(_state, s, **_kw):
        s.queue_pop(0)
        raise RuntimeError("raised after the dequeue")

    async def main() -> int:
        rec = await _held(turn)
        monkeypatch.setattr(ch, "_start_next_queued_turn", dequeue_then_raise)
        await rec._release_hold(slot.key)
        monkeypatch.setattr(ch, "_start_next_queued_turn", _record_start(started))
        slot._stop_state = "soft_pending"  # the person stops the retry turn
        slot._stop_state = "idle"
        slot.append("error", "stopped")
        await continue_slot_turn(state, slot, directive_user_origin=True)
        before = _errors(slot)
        rec.holds.pop(slot.key, None)
        await rec._release_hold(slot.key)
        if rec.task:
            rec.task.cancel()
        return _errors(slot) - before

    assert asyncio.run(main()) == 0  # no give-up row
    assert started == [SYNTHETIC_RECOVERY_KIND]  # the person's Resume ran


def _record_start(started):
    async def start(state, s, **_kw):
        if not s._queue or wr.holding(state, s):
            return False  # held, or nothing queued: as the real drain answers
        started.append(s._queue[0].get("kind"))
        s.queue_pop(0)
        return True

    return start


def test_a_release_that_holds_nothing_leaves_no_stop_handler(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    state, slot, turn, _started = _setup(tmp_path, monkeypatch)

    async def release(prep) -> int:
        rec = await _held(turn)
        await prep(rec)
        await rec._release_hold(slot.key)
        if rec.task:
            rec.task.cancel()
        return len(rec.held_stops)

    async def empty(rec):
        slot._queue.clear()

    async def gone(rec):
        state._slots.pop(slot.key, None)

    async def stopped(rec):
        rec.holds[slot.key] = float("inf")  # still held while the Stop lands
        await stop_slot_turn(state, slot)
        rec.holds.pop(slot.key, None)

    assert asyncio.run(release(empty)) == 0
    assert asyncio.run(release(stopped)) == 0
    assert asyncio.run(release(gone)) == 0


def test_a_release_on_a_running_slot_leaves_no_stop_handler(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    _state, slot, turn, _started = _setup(tmp_path, monkeypatch)

    async def main() -> int:
        rec = await _held(turn)
        task = MagicMock()
        task.done.return_value = False
        slot.task = task  # running: the slot's turn is in flight
        await rec._release_hold(slot.key)
        if rec.task:
            rec.task.cancel()
        return len(rec.held_stops)

    assert asyncio.run(main()) == 0


# -- a Stop at every point of a held retry's life ------------------------------------
#
# The rule: a person's Stop on a worker whose retry is held drops that retry and ends
# the ladder (one give-up row); the person's own queued message stays and runs. A
# Stop once the retry runs is an ordinary Stop of that turn; with nothing held it is
# "not running" and changes nothing. One row is parked short of the rule and pins
# today's answer ("release running"). The clock is frozen, so no row waits.

_DROPPED = "held retry dropped"


async def _stop(state, slot, replies: list[str]) -> None:
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    reply = await stop_slot_turn(state, slot)
    replies.append(reply.get("info") or str(sorted(reply.items())))


async def _run_releases(rec, before_each=None) -> None:
    """The recovery's own loop over a hold whose deadline passed: it drops the hold,
    then starts the release (``_paced``); *before_each* runs in that gap."""

    async def paced(coro) -> None:
        if before_each is not None:
            await before_each()
        await coro

    rec._paced = paced
    await rec._run()


async def _row_hold_live(clock, state, slot, rec, replies):
    await _stop(state, slot, replies)
    clock.advance(60.0)
    await _run_releases(rec)


async def _row_deadline_passed(clock, state, slot, rec, replies):
    clock.advance(60.0)
    await _run_releases(rec, lambda: _stop(state, slot, replies))


async def _row_release_running(clock, state, slot, rec, replies):
    from kiro_crew.dashboard import chat_handlers as ch

    drain = ch._start_next_queued_turn

    async def stopped_during_the_drain(st, s, **kw):
        await _stop(st, s, replies)  # at the drain's own awaits, before its dequeue
        return await drain(st, s, **kw)

    ch._start_next_queued_turn = stopped_during_the_drain
    try:
        clock.advance(60.0)
        await _run_releases(rec)
    finally:
        ch._start_next_queued_turn = drain
    await _stop(state, slot, replies)  # a second Stop, on the retry now running


async def _row_held_again(clock, state, slot, rec, replies):
    from kiro_crew.dashboard import chat_handlers as ch

    drain = ch._start_next_queued_turn

    async def fails(_st, _s, **_kw):
        raise RuntimeError("drain failed")

    ch._start_next_queued_turn = fails
    try:
        clock.advance(60.0)
        del rec.holds[slot.key]
        await rec._release_hold(slot.key)
    finally:
        ch._start_next_queued_turn = drain
    if rec.task:
        rec.task.cancel()
    assert wr.holding(state, slot)  # held again
    await _stop(state, slot, replies)
    clock.advance(3600.0)
    await _run_releases(rec)


async def _row_miss_reads_the_item(clock, state, slot, rec, replies):
    from kiro_crew.dashboard import chat_handlers as ch

    drain, read = ch._start_next_queued_turn, wr.open_item
    loop = asyncio.get_running_loop()

    async def fails(_st, _s, **_kw):
        raise RuntimeError("drain failed")

    sent: list[bool] = []

    def stopped_during_the_read(*a, **k):
        # Off the loop, where ``_missed`` reads the item: the Stop runs on the loop. Only
        # that first read sends one; the Stop's own report reads the item too.
        if not sent:
            sent.append(True)
            asyncio.run_coroutine_threadsafe(_stop(state, slot, replies), loop).result(timeout=30)
        return read(*a, **k)

    ch._start_next_queued_turn, wr.open_item = fails, stopped_during_the_read
    try:
        clock.advance(60.0)
        del rec.holds[slot.key]
        await rec._release_hold(slot.key)
    finally:
        ch._start_next_queued_turn, wr.open_item = drain, read
    if rec.task:
        rec.task.cancel()
    assert not wr.holding(state, slot)  # the Stop in the read took the hold and its retry
    await _stop(state, slot, replies)  # a second Stop: nothing left to stop


async def _row_retry_running(clock, state, slot, rec, replies):
    clock.advance(60.0)
    await _run_releases(rec)
    await _stop(state, slot, replies)


_STOP_ROWS = {
    "hold live": _row_hold_live,
    "deadline passed, release not yet run": _row_deadline_passed,
    "release running": _row_release_running,
    "retry held again": _row_held_again,
    "failed release, its miss reads the item": _row_miss_reads_the_item,
    "retry started and running": _row_retry_running,
}


@pytest.mark.parametrize("point", [*_STOP_ROWS, "no hold at all"])
def test_a_stop_at_every_point_of_a_held_retry(point, tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from kiro_crew.dashboard import chat_handlers as ch

    clock = ManualClock()
    state, slot, turn, _ = _setup(tmp_path, monkeypatch, clock)
    started: list[str] = []
    record = _record_start(started)

    async def start(st, s, **_kw) -> bool:
        if not await record(st, s):
            return False
        task = MagicMock()
        task.done.return_value = False
        s.task = task  # the started turn is in flight
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", start)
    replies: list[str] = []

    async def main() -> int:
        if point == "no hold at all":
            # The Stop is told to the item, which this world's board cannot record.
            monkeypatch.setattr(wr._Recovery, "_give_up", AsyncMock())
            slot.queue_append("a person's next message")
            await _stop(state, slot, replies)
            return 0
        rec = await _held(turn)
        slot.queue_append("a person's next message")
        before = _errors(slot)
        await _STOP_ROWS[point](clock, state, slot, rec, replies)
        if rec.task:
            rec.task.cancel()
        return _errors(slot) - before

    give_up_rows = asyncio.run(main())
    ran = started + _kinds(slot)
    turn_stops = state.sessions.stop_turn.await_count  # a Stop that reached a running turn
    if point == "no hold at all":
        assert (replies, give_up_rows, ran, turn_stops) == (["not running"], 0, [""], 0)
    elif point == "release running":
        # A Stop while the release awaits inside the drain finds the handler the
        # release keeps until the drain returns: the retry is dropped, and the drain
        # then starts the person's message, which a second Stop stops.
        assert replies[0] == _DROPPED and give_up_rows == 1
        assert replies[1] not in ("not running", _DROPPED) and turn_stops == 1
        assert started == [""] and _kinds(slot) == []
    elif point == "failed release, its miss reads the item":
        # A Stop while a failed release's miss reads the item finds the handler the
        # miss keeps across that read: the retry is dropped and no new hold is set.
        assert replies[0] == _DROPPED and give_up_rows == 1
        assert SYNTHETIC_RECOVERY_KIND not in ran and turn_stops == 0
    elif point == "retry started and running":
        assert replies[0] not in ("not running", _DROPPED) and turn_stops == 1
        assert started == [SYNTHETIC_RECOVERY_KIND] and _kinds(slot) == [""]
    else:
        assert replies == [_DROPPED], f"{point}: the Stop was {replies}"
        assert SYNTHETIC_RECOVERY_KIND not in ran, f"{point}: the held retry ran"
        assert give_up_rows == 1 and ran == [""]  # the ladder ended; the person's message ran
        assert turn_stops == 0


# -- a Stop handler exists only while a release is pending ----------------------------


def _failing_releases(monkeypatch, rec, slot, n, *, before_raise=None):
    """Run *n* releases whose drain raises, as ``_run`` would after each deadline."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard import chat_runner

    rung: list[int] = []
    monkeypatch.setattr(chat_runner, "_ring_turn_died", lambda *_a: rung.append(1))

    async def fails(st, s, **_kw):
        if before_raise is not None:
            before_raise(st, s)
        raise RuntimeError("drain failed")

    async def run() -> None:
        drain = ch._start_next_queued_turn
        ch._start_next_queued_turn = fails
        try:
            for _ in range(n):
                rec.holds.pop(slot.key, None)
                await rec._release_hold(slot.key)
                if rec.task:
                    rec.task.cancel()
        finally:
            ch._start_next_queued_turn = drain

    return run, rung


def test_a_stop_after_the_failed_releases_rang_the_bell_drops_nothing(tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_handlers as ch

    state, slot, turn, _ = _setup(tmp_path, monkeypatch)
    started: list[str] = []
    monkeypatch.setattr(ch, "_start_next_queued_turn", _record_start(started))
    replies: list[str] = []

    async def main() -> int:
        rec = await _held(turn)
        slot.queue_append("a person's next message")
        run, rung = _failing_releases(monkeypatch, rec, slot, wr.MAX_TRIES)
        await run()
        assert rung and not wr.holding(state, slot)  # the bell rang; nothing held
        before = _errors(slot)
        await _stop(state, slot, replies)
        await ch._start_next_queued_turn(state, slot)
        return _errors(slot) - before

    assert asyncio.run(main()) == 0
    assert replies == ["not running"] and started == [SYNTHETIC_RECOVERY_KIND]


def test_a_stop_after_the_item_closed_during_a_failed_release_drops_nothing(tmp_path, monkeypatch):
    state, slot, turn, _ = _setup(tmp_path, monkeypatch)
    replies: list[str] = []

    def closes(_st, _s):
        binding = wl.read_binding(wr._worker_key(WORKER))
        wl.apply_worker_report(binding[0], binding[1], status="done", summary="finished")

    async def main() -> int:
        rec = await _held(turn)
        run, _rung = _failing_releases(monkeypatch, rec, slot, 1, before_raise=closes)
        await run()
        assert not wr.holding(state, slot)
        before = _errors(slot)
        await _stop(state, slot, replies)
        return _errors(slot) - before

    assert asyncio.run(main()) == 0
    assert replies == ["not running"] and _kinds(slot) == [SYNTHETIC_RECOVERY_KIND]


def _end_bell(monkeypatch, state, slot, rec):
    run, _rung = _failing_releases(monkeypatch, rec, slot, wr.MAX_TRIES)
    return run()


def _end_closed(monkeypatch, state, slot, rec):
    def closes(_st, _s):
        binding = wl.read_binding(wr._worker_key(WORKER))
        wl.apply_worker_report(binding[0], binding[1], status="done", summary="finished")

    run, _rung = _failing_releases(monkeypatch, rec, slot, 1, before_raise=closes)
    return run()


def _end_chat_closed(monkeypatch, state, slot, rec):
    run, _rung = _failing_releases(
        monkeypatch, rec, slot, 1, before_raise=lambda st, s: st._slots.pop(s.key)
    )
    return run()


def _end_held_again(monkeypatch, state, slot, rec):
    run, _rung = _failing_releases(monkeypatch, rec, slot, 1)
    return run()


async def _end_message_while_held(monkeypatch, state, slot, rec):
    from kiro_crew.dashboard import chat_handlers as ch

    slot.queue_append("a person's next message")
    assert not await ch._start_next_queued_turn(state, slot)  # the hold keeps it


async def _end_message_then_release(monkeypatch, state, slot, rec):
    slot.queue_append("a person's next message")
    rec.holds.pop(slot.key, None)  # the deadline passed
    await rec._release_hold(slot.key)


#: How each path ends, and whether its handler must still be there (a release pending).
_HANDLER_ENDS = {
    "bell after MAX_TRIES failed releases": (_end_bell, False),
    "item read closed after a failed release": (_end_closed, False),
    "chat closed during a failed release": (_end_chat_closed, False),
    "failed release, held again": (_end_held_again, True),
    "a person's message while held": (_end_message_while_held, True),
    "a person's message, then the release": (_end_message_then_release, False),
}


@pytest.mark.parametrize("end", list(_HANDLER_ENDS))
def test_a_stop_handler_is_kept_only_while_a_release_is_pending(end, tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_handlers as ch

    state, slot, turn, _ = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(ch, "_start_next_queued_turn", _record_start([]))
    step, pending = _HANDLER_ENDS[end]

    async def main() -> tuple[bool, bool]:
        rec = await _held(turn)
        await step(monkeypatch, state, slot, rec)
        if rec.task:
            rec.task.cancel()
        return slot.key in rec.held_stops, slot.key in rec.holds

    assert asyncio.run(main()) == (pending, pending), end


def test_a_miss_of_a_resume_keeps_the_handler_of_a_retry_held_meanwhile(tmp_path, monkeypatch):
    """Only a failed release's miss takes the hold's Stop handler: a resume's miss
    on a slot whose retry is held leaves it, so a Stop still drops that retry."""
    state, slot, turn, _ = _setup(tmp_path, monkeypatch)
    replies: list[str] = []

    async def main() -> None:
        rec = await _held(turn)
        await rec._missed(slot.key, "error", "")
        if rec.task:
            rec.task.cancel()
        assert slot.key in rec.held_stops and wr.holding(state, slot)
        await _stop(state, slot, replies)

    asyncio.run(main())
    assert replies == [_DROPPED] and SYNTHETIC_RECOVERY_KIND not in _kinds(slot)


#: Kiro's per-user request limit, as the transport frames it (tagged a throttle).
_USER_RATE_FRAME = {
    "code": -32603,
    "message": "You're sending requests faster than your rate limit allows.",
    "data": {
        "errorType": "ClientThrottleError",
        "throttleReason": "USER_REQUEST_RATE_EXCEEDED",
        "retryErrorType": "THROTTLING",
    },
}


#: The Stop shapes: the count alone, the Stop card, and ``stop_slot_turn`` from the three
#: sources that are not a person's button (an agent or conductor, the API caller gone, a
#: steer's containment).
_STOPS = ["generation", "card", "session_control", "crew_api", "session_send_steer_containment"]


@pytest.mark.asyncio
@pytest.mark.parametrize("first_report", [True, False], ids=["filed", "missed-once"])
@pytest.mark.parametrize("stop", _STOPS)
async def test_a_bound_turn_a_stop_already_ended_rings_the_bell_and_is_not_resumed(
    stop, first_report, tmp_path, monkeypatch
):
    """A bound worker's turn with output; a Stop lands during its last attempt and the
    throttle ends it on the card. The recovery must not resume what the Stop ended: the
    bell rings as on main, and the item is told. A report that is not recorded is tried
    again at the scheduled time, and that try still sends nothing."""
    from test_dashboard_chat import TestRunChatTransientRetry as suite

    from kiro_crew.acp.client import AcpError, _raise_acp_error
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard import memory_guard_report as mgr
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_api import turn_stop
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    item = SimpleNamespace(status="progress", summary="x", last_report_at="")
    monkeypatch.setattr(wr, "is_bound", lambda _key: True)
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: (CONDUCTOR, "it_x", item))
    monkeypatch.setattr(wr, "_conductor_live", lambda *_a, **_k: True)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    rung: list[str] = []
    monkeypatch.setattr(chat_runner, "_ring_turn_died", lambda _t, note: rung.append(note))
    filed: list[str] = []

    async def _report(_state, _worker, _conductor, _item, summary, **_kw):
        filed.append(summary)
        return first_report or len(filed) > 1

    monkeypatch.setattr(mgr, "record_gateway_report", _report)
    state = suite._make_state(tmp_path, monkeypatch)
    state.sessions.stop_turn = AsyncMock(return_value="soft")
    calls: list[int] = []
    stops: list[asyncio.Future] = []

    async def _stream(_msg):
        calls.append(1)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"work {len(calls)}")
        if len(calls) == 2:  # the last attempt: the one post-token continue
            if stop == "card":
                turn_stop._open_stop_event_card(slot, "soft")
            if stop in ("generation", "card"):
                slot._stop_generation += 1
            else:
                stops.append(
                    asyncio.ensure_future(
                        turn_stop.stop_slot_turn(state, slot, source=stop, escalate=False)
                    )
                )
                await asyncio.sleep(0)
        try:
            _raise_acp_error(_USER_RATE_FRAME)
        except AcpError as exc:
            raise exc from None

    suite._wire_sessions(state, suite._client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        await asyncio.gather(*stops)
        rec = getattr(state, wr._ATTR, None)
        if not first_report:  # the miss is tried again as a "stopped" step, not a resume
            assert rec.due["s1"][1] == "stopped"
            await rec._resume("s1", *rec.due.pop("s1")[1:])
            await suite._drain_bg(state)
    assert len(calls) == 2
    assert "s1" not in (rec.due if rec else {})
    assert rung == ["chat_stopped_error"] * (1 if first_report else 2)
    assert len(filed) == (1 if first_report else 2), filed
    assert all(wr.WHY["stopped"] in summary for summary in filed), filed


def _bound_world(monkeypatch) -> tuple[list[str], list[str]]:
    """A bound worker with a live conductor; the bells rung and the reports filed."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard import memory_guard_report as mgr
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    item = SimpleNamespace(status="progress", summary="x", last_report_at="")
    monkeypatch.setattr(wr, "is_bound", lambda _key: True)
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: (CONDUCTOR, "it_x", item))
    monkeypatch.setattr(wr, "_conductor_live", lambda *_a, **_k: True)
    rung: list[str] = []
    for mod in (chat_runner, seams):
        monkeypatch.setattr(mod, "_ring_turn_died", lambda _t, note: rung.append(note))
    filed: list[str] = []

    async def _report(_state, _worker, _conductor, _item, summary, **_kw):
        filed.append(summary)
        return True

    monkeypatch.setattr(mgr, "record_gateway_report", _report)
    return rung, filed


@pytest.mark.asyncio
async def test_a_bound_start_that_fails_after_a_stop_is_not_started_again(monkeypatch):
    """The Stop lands while the session is being acquired, and the start then fails:
    the recovery must not start it again. The bell rings once and the item is told."""
    from turn_harness import TurnContext, TurnScript, run_turn

    rung, filed = _bound_world(monkeypatch)
    seen: dict = {}

    def _setup(ctx: TurnContext) -> None:
        seen["ctx"] = ctx
        acquire = ctx.state.sessions.get_or_create.side_effect

        async def _stopped_then_failed(*args, **kwargs):
            ctx.slot._stop_generation += 1  # a Stop while the start is under way
            return await acquire(*args, **kwargs)

        ctx.state.sessions.get_or_create.side_effect = _stopped_then_failed

    await run_turn(TurnScript(setup=_setup, allocation_error=RuntimeError("MCP server timed out")))
    await asyncio.sleep(0)
    rec = wr.recovery(seen["ctx"].state)
    for task in list(getattr(seen["ctx"].state, "_background_tasks", ()) or ()):
        await task
    assert seen["ctx"].slot.key not in rec.due
    assert rung == ["chat_stopped_error"]
    assert len(filed) == 1 and wr.WHY["stopped"] in filed[0], filed


@pytest.mark.asyncio
@pytest.mark.parametrize("resumes", [True, False], ids=["resumed", "resume-off"])
async def test_a_failed_start_is_told_as_not_started_only_when_nothing_starts_it_again(
    monkeypatch, resumes
):
    from turn_harness import TurnContext, TurnScript, run_turn

    from kiro_crew import undelivered_call_watch

    _bound_world(monkeypatch)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: resumes)
    told: list[str] = []

    async def _record(session_key, _task, _earlier):
        told.append(session_key)

    monkeypatch.setattr(undelivered_call_watch, "worker_turn_not_started", _record)
    seen: dict = {}

    def _keep(ctx: TurnContext) -> None:
        seen["ctx"] = ctx

    await run_turn(TurnScript(setup=_keep, allocation_error=RuntimeError("MCP server timed out")))
    ctx = seen["ctx"]
    for task in list(ctx.state._background_tasks):
        await task
    assert (ctx.slot.key in wr.recovery(ctx.state).due) is resumes
    assert len(told) == (0 if resumes else 1)


@pytest.mark.asyncio
async def test_a_stop_on_the_idle_bound_worker_drops_its_scheduled_resume(tmp_path, monkeypatch):
    """A bound worker's turn dies on the throttle and its resume is scheduled; the
    worker is idle when a Stop comes, which finds no turn to cancel. The resume must
    not run when it is due: the bell rings and the item is told, once."""
    from test_dashboard_chat import TestRunChatTransientRetry as suite

    from kiro_crew.acp.client import AcpError, _raise_acp_error
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_api import turn_stop
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    rung, filed = _bound_world(monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    state = suite._make_state(tmp_path, monkeypatch)
    calls: list[int] = []

    async def _stream(_msg):
        calls.append(1)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"work {len(calls)}")
        try:
            _raise_acp_error(_USER_RATE_FRAME)
        except AcpError as exc:
            raise exc from None

    suite._wire_sessions(state, suite._client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        rec = wr.recovery(state)
        assert rec.due["s1"][1] == "error"  # the death scheduled its resume
        out = await turn_stop.stop_slot_turn(state, slot, source="dashboard", escalate=False)
        await suite._drain_bg(state)
        for name, (_due, reason, detail) in list(rec.due.items()):  # what is due fires
            rec.due.pop(name)
            await rec._resume(name, reason, detail)
        await suite._drain_bg(state)
    assert out["info"] == "held retry dropped"
    assert len(calls) == 2 and "s1" not in rec.due
    assert rung == ["chat_stopped_error"]
    assert len(filed) == 1 and wr.WHY["stopped"] in filed[0], filed


class _HeldSave:
    """The strict save a Stop answers after (``save_slot_off_loop(best_effort=False)``),
    held open until the test lets it return or fail; every other save goes on."""

    def __init__(self, monkeypatch, fails: bool) -> None:
        from kiro_crew.dashboard import chat_persistence

        self.entered, self.release, self.fails = asyncio.Event(), asyncio.Event(), fails
        real = chat_persistence.save_slot_off_loop

        async def save(state, slot, *args, best_effort: bool = True, **kwargs):
            if best_effort:
                return await real(state, slot, *args, best_effort=best_effort, **kwargs)
            self.entered.set()
            await self.release.wait()
            if self.fails:
                raise OSError("disk full")
            return True

        monkeypatch.setattr(chat_persistence, "save_slot_off_loop", save)

    async def answer_after(self, stop) -> dict:
        """Run *stop*; it must not answer while the save is held open."""
        task = asyncio.ensure_future(stop)
        await asyncio.wait_for(self.entered.wait(), 30)
        await asyncio.sleep(0)
        assert not task.done(), "the Stop answered before its save returned"
        self.release.set()
        return await asyncio.wait_for(task, 30)


def _not_saved(out: dict) -> bool:
    return out.get("ok") is False and out.get("code") == "stop_not_saved"


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True], ids=["saved", "not-saved"])
async def test_an_idle_stop_answers_after_its_mark_is_saved(tmp_path, monkeypatch, fails):
    """A due resume dropped by Stop: the answer waits for the save of the row it marks.
    A save that fails is answered as not saved; the resume stays dropped, the slot dirty."""
    from test_dashboard_chat import TestRunChatTransientRetry as suite

    from kiro_crew.acp.client import AcpError, _raise_acp_error
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_api import turn_stop
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    _bound_world(monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    state = suite._make_state(tmp_path, monkeypatch)

    async def _stream(_msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="work")
        try:
            _raise_acp_error(_USER_RATE_FRAME)
        except AcpError as exc:
            raise exc from None

    suite._wire_sessions(state, suite._client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        rec = wr.recovery(state)
        assert rec.due["s1"][1] == "error"
        held = _HeldSave(monkeypatch, fails)
        slot._dirty = False
        out = await held.answer_after(
            turn_stop.stop_slot_turn(state, slot, source="dashboard", escalate=False)
        )
        await suite._drain_bg(state)
    assert _not_saved(out) is fails and (fails or out["info"] == "held retry dropped")
    assert "s1" not in rec.due and slot._dirty is fails


@pytest.mark.parametrize("fails", [False, True], ids=["saved", "not-saved"])
def test_a_stop_while_held_answers_after_its_mark_is_saved(tmp_path, monkeypatch, fails):
    """The held retry dropped by Stop: answered once the marked row's save returned."""
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    state, slot, turn, started = _setup(tmp_path, monkeypatch)

    async def main() -> dict:
        rec = await _held(turn)
        held = _HeldSave(monkeypatch, fails)
        slot._dirty = False
        out = await held.answer_after(stop_slot_turn(state, slot))
        await rec._release_hold(slot.key)
        return out

    out = asyncio.run(main())
    assert _not_saved(out) is fails and (fails or out["info"] == "held retry dropped")
    assert SYNTHETIC_RECOVERY_KIND not in _kinds(slot) and started == []
    assert slot._dirty or not fails  # a failed save leaves it to the periodic flush


def test_a_channels_stop_found_at_the_release_is_saved_and_told_to_the_item(tmp_path, monkeypatch):
    """It moves only the session's count, so the release is the first to see it: unsaved,
    the next start would resume the worker the person stopped."""
    state, slot, turn, started = _setup(tmp_path, monkeypatch)
    tasks: list[asyncio.Task] = []
    monkeypatch.setattr(wr, "_track", lambda _s, task: tasks.append(task))
    on_disk: list[bool] = []

    async def save(_state, one) -> bool:
        on_disk.append(any((m.get("meta") or {}).get("recovery_stop_told") for m in one.messages))
        return True

    monkeypatch.setattr(wr, "save_now", save)
    told: list[str] = []

    async def record(_state, _worker, _conductor, _item, summary, **_kw) -> str:
        told.append(summary)
        return _item

    monkeypatch.setattr("kiro_crew.dashboard.memory_guard_report.record_gateway_report", record)

    async def main() -> None:
        rec = await _held(turn)
        state.sessions.stop_generation = MagicMock(return_value=1)
        await rec._release_hold(slot.key)
        await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(main())
    assert started == [] and SYNTHETIC_RECOVERY_KIND not in _kinds(slot)
    assert on_disk == [True]
    (summary,) = told
    assert summary.startswith(wr.RECOVERY_PERSON_STOPPED)


@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["open_item", "load_window_off_loop"])
async def test_a_stop_whose_tell_raises_before_its_save_is_not_answered_as_stopped(
    tmp_path, monkeypatch, read
):
    """The tell's read raises before the mark is saved: the Stop is answered not saved,
    never plain success. The retry ``_missed`` schedules writes the mark, and a restart
    after it sends nothing."""
    from test_dashboard_chat import TestRunChatTransientRetry as suite

    from kiro_crew.acp.client import AcpError, _raise_acp_error
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard import state as dstate
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.dashboard.chat_api import turn_stop
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    _bound_world(monkeypatch)
    monkeypatch.setattr(chat_runner, "_agent_fallback_chain", lambda: ())
    state = suite._make_state(tmp_path, monkeypatch)
    calls: list[int] = []

    async def _stream(_msg):
        calls.append(1)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="work")
        try:
            _raise_acp_error(_USER_RATE_FRAME)
        except AcpError as exc:
            raise exc from None

    suite._wire_sessions(state, suite._client(_stream))
    slot = state.get_or_create_slot("s1")
    slot._titled = True
    raising = {"on": False}
    real_item, real_window = wr.open_item, dstate.load_window_off_loop

    def item(*args, **kwargs):
        if raising["on"] and read == "open_item":
            raise OSError("ledger unreadable")
        return real_item(*args, **kwargs)

    async def window(*args, **kwargs):
        if raising["on"] and read == "load_window_off_loop":
            raise OSError("transcript unreadable")
        return await real_window(*args, **kwargs)

    monkeypatch.setattr(wr, "open_item", item)
    monkeypatch.setattr(dstate, "load_window_off_loop", window)
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        rec = wr.recovery(state)
        assert rec.due["s1"][1] == "error"
        raising["on"] = True
        out = await turn_stop.stop_slot_turn(state, slot, source="dashboard", escalate=False)
        await suite._drain_bg(state)
        assert _not_saved(out), out
        raising["on"] = False
        # ``_missed`` scheduled the tell again; it runs when due and writes the mark.
        when, reason, detail = rec.due.pop("s1")
        assert reason == "stopped"
        await rec._resume("s1", reason, detail)
        assert any("recovery_stop_told" in r["meta"] for r in wr._dead_rows(slot))
        sent = len(calls)
        await rec._resume("s1", "restart", "")  # the start-time resume after a restart
        await suite._drain_bg(state)
    assert len(calls) == sent
