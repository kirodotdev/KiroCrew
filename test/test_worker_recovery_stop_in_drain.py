"""A person's Stop while a worker's retry or resume waits in the queue drain's one await.

Between the moment the recovery lets a worker's retry go (a held retry's release, a
signed-out worker's release, a resume's insert) and the turn's dispatch, the queue drain
awaits the Shared Crew parked-card check. A Stop that lands in that await must find the
retry, drop it and be answered as a Stop, and the drain must then start nothing of it.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import work_ledger_helpers
from test_worker_recovery import _bound_item, _counting_harness, _patch_ring
from test_worker_recovery_hold_stop import _held, _kinds, _setup
from work_ledger_helpers import WORKER

from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND
from kiro_crew.testing.wait import finished

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home


class _Gate:
    """The drain's await, held open until the test lets it go."""

    def __init__(self) -> None:
        self.entered, self.release = asyncio.Event(), asyncio.Event()

    async def wait(self) -> None:
        self.entered.set()
        await self.release.wait()


def test_a_stop_while_a_released_hold_waits_in_the_real_drain_drops_its_retry(
    tmp_path, monkeypatch
):
    """The real drain, with a parked-card check that waits: the Stop in that wait is
    answered as a Stop, and the drain then starts nothing."""
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard import chat_runner as cr
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn
    from kiro_crew.dashboard.chat_turn import queue_drain
    from kiro_crew.shared_crew import admission_gate

    state, slot, turn, _started = _setup(tmp_path, monkeypatch)
    gate = _Gate()

    class _ParkedCheckThatWaits:
        enabled = True

        async def _cancelled_parked(self, _work_ids):
            await gate.wait()
            return None

    monkeypatch.setattr(admission_gate, "installed_service", lambda: _ParkedCheckThatWaits())
    monkeypatch.setattr(ch, "_start_next_queued_turn", queue_drain._start_next_queued_turn)
    spawned = MagicMock()

    def _no_spawn(_state, _slot, coro):  # pragma: no cover - reached only on the defect
        coro.close()
        spawned()
        return MagicMock()

    monkeypatch.setattr(cr, "spawn_guarded_turn", _no_spawn)

    async def main() -> object:
        rec = await _held(turn)
        rec.holds.pop(slot.key)  # the hold ended, as the recovery's loop sees it
        slot._queue[0]["meta"] = {"sharedCrewWork": "w-1"}  # the drain checks it, and waits
        release = asyncio.ensure_future(rec._release_hold(slot.key))
        await asyncio.wait_for(gate.entered.wait(), 30)
        reply = await stop_slot_turn(state, slot)  # the Stop button on the idle chat
        gate.release.set()
        await asyncio.wait_for(release, 30)
        return reply

    reply = asyncio.run(main())
    assert reply["info"] == "held retry dropped"  # answered as a Stop: found and dropped
    assert _kinds(slot) == [] and not spawned.called
    assert slot.key not in wr.recovery(state).held_stops


def _stand_in_drain(gate: _Gate, started: list[str]):
    """The drain's contract: it reads the queue after its await, then asks the caller."""

    async def drain(_state, slot, *, before_dispatch=None, **_kw) -> bool:
        await gate.wait()
        if not slot._queue or (before_dispatch is not None and not before_dispatch()):
            return False
        started.append(slot._queue.pop(0).get("content", ""))
        return True

    return drain


def test_a_stop_while_a_signed_out_release_waits_in_the_drain_keeps_the_queue_held(
    monkeypatch,
):
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    cards = [{"kind": "", "id": "a", "content": "one"}, {"kind": "", "id": "b", "content": "two"}]
    worker = SimpleNamespace(
        key=WORKER.split(":")[-1],
        running=False,
        messages=[],
        _queue=[dict(c) for c in cards],
        _last_turn_auth_required=True,
        _turns_started=0,
    )
    rec.state._slots[worker.key] = worker
    rec.state.push_slots_update = lambda: None
    rec.state._worker_recovery = rec
    gate, started = _Gate(), []
    monkeypatch.setattr(ch, "_start_next_queued_turn", _stand_in_drain(gate, started))
    monkeypatch.setattr(wr, "_track", lambda *_a: None)

    async def main() -> object:
        picked = rec.due[worker.key] = (float("inf"), "signed_out", "")
        resume = asyncio.ensure_future(rec._resume(worker.key, "signed_out", "", picked))
        await asyncio.wait_for(gate.entered.wait(), 30)
        answer = await asyncio.wait_for(wr.stop_held(rec.state, worker), 30)
        gate.release.set()
        await asyncio.wait_for(resume, 30)
        if rec.task:
            rec.task.cancel()
        return answer

    answer = asyncio.run(main())
    assert answer is not None and started == []
    assert worker._last_turn_auth_required is True
    assert worker._queue == cards  # untouched, in order
    assert worker.key not in rec.due


def _signed_out_worker(rec, cards: list[dict]) -> SimpleNamespace:
    worker = SimpleNamespace(
        key=WORKER.split(":")[-1],
        running=False,
        messages=[],
        _queue=[dict(c) for c in cards],
        _last_turn_auth_required=True,
    )
    rec.state._slots["w"] = worker
    rec.state.push_slots_update = lambda: None
    return worker


def _recorded_writes(monkeypatch) -> list[str]:
    """Every report the recovery writes on the item, in order."""
    import kiro_crew.dashboard.memory_guard_report as mgr

    writes: list[str] = []
    real = mgr.record_gateway_report

    async def record(state, worker_key, conductor_key, item, summary, **kw):
        writes.append(summary)
        return await real(state, worker_key, conductor_key, item, summary, **kw)

    monkeypatch.setattr(mgr, "record_gateway_report", record)
    return writes


def test_a_signed_out_release_the_drain_declines_claims_and_lets_the_queue_wait(
    monkeypatch,
) -> None:
    """The drain returns before it asks the caller: the release claims the pick and lets
    the queue go as the callback would, and schedules nothing; the next drain starts it."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    worker = _signed_out_worker(rec, [{"kind": "", "id": "a", "content": "one"}])

    answers = [False, True]  # the first drain declines, the next one starts the cards
    started: list[str] = []

    async def drain(_state, slot, *, before_dispatch=None, **_kw) -> bool:
        if not answers.pop(0) or (before_dispatch is not None and not before_dispatch()):
            return False
        started.append(slot._queue.pop(0)["content"])
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", drain)

    async def main() -> tuple:
        picked = rec.due["w"] = (float("inf"), "signed_out", "")
        await rec._resume("w", "signed_out", "", picked)
        after_decline = (worker._last_turn_auth_required, "w" in rec.due, list(started))
        await ch._start_next_queued_turn(rec.state, worker)  # the queue's own next drain
        if rec.task:
            rec.task.cancel()
        return after_decline

    flag, due, started_then = asyncio.run(main())
    assert flag is False and due is False and started_then == []
    assert started == ["one"] and worker._queue == []
    assert "w" not in rec.due


def test_a_signed_out_release_every_drain_declines_spends_one_try(monkeypatch) -> None:
    """A drain that never asks the caller (a Pause all, say) costs one trace and no
    give-up: nothing is due again, and the person's cards stay queued in order."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    writes = _recorded_writes(monkeypatch)
    cards = [{"kind": "", "id": "a", "content": "one"}, {"kind": "", "id": "b", "content": "two"}]
    worker = _signed_out_worker(rec, cards)
    drains: list[int] = []

    async def drain(_state, slot, *, before_dispatch=None, **_kw) -> bool:
        drains.append(len(slot._queue))
        return False  # declines before it would ask the caller

    monkeypatch.setattr(ch, "_start_next_queued_turn", drain)

    async def main() -> None:
        picked = rec.due["w"] = (float("inf"), "signed_out", "")
        await rec._resume("w", "signed_out", "", picked)
        for _ in range(3):  # the loop gets every chance to pick it again
            await asyncio.sleep(0)
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert rec.due == {} and drains == [2]
    assert len(writes) == 1 and writes[0].startswith(wr.TRACE_PREFIX)
    assert worker._last_turn_auth_required is False
    assert worker._queue == cards  # untouched, in order


def test_a_stop_while_an_inserted_resume_waits_in_the_drain_drops_it(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    worker = rec.state._slots.pop("w")
    rec.state._slots[worker.key] = worker
    worker._last_turn_auth_required = False
    rec.state._worker_recovery = rec
    gate, started = _Gate(), []
    drain = _stand_in_drain(gate, started)

    async def fake_continue(state, slot, *, prepare_dispatch=None, before_dispatch=None, **_kw):
        if prepare_dispatch is not None:
            await prepare_dispatch()
        before_dispatch()
        slot._queue.insert(0, {"kind": SYNTHETIC_RECOVERY_KIND, "content": "resume"})
        await drain(state, slot)

    monkeypatch.setattr(ch, "continue_slot_turn", fake_continue)
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    monkeypatch.setattr(wr, "_stopped_since_hold", _drop_recovery)

    async def main() -> object:
        picked = rec.due[worker.key] = (float("inf"), "runtime_died", "")
        resume = asyncio.ensure_future(rec._resume(worker.key, "runtime_died", "", picked))
        await asyncio.wait_for(gate.entered.wait(), 30)
        answer = await asyncio.wait_for(wr.stop_held(rec.state, worker), 30)
        gate.release.set()
        await asyncio.wait_for(resume, 30)
        if rec.task:
            rec.task.cancel()
        return answer

    answer = asyncio.run(main())
    assert answer is not None and started == [] and worker._queue == []
    assert worker.key not in rec.held_stops


@pytest.mark.parametrize(
    "stop, planted",
    [(True, True), (False, True), (False, False)],
    ids=["stop", "no-stop", "no-stop-no-handler"],
)
def test_an_inserted_resume_leaves_a_handler_already_held_alone(monkeypatch, stop, planted) -> None:
    """A handler already held is kept; with none, the resume's stand-in leaves with it."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    worker = rec.state._slots.pop("w")
    rec.state._slots[worker.key] = worker
    rec.state._worker_recovery = rec
    gate, started = _Gate(), []
    drain = _stand_in_drain(gate, started)
    asked: list[bool] = []

    def held(came: bool) -> bool:
        asked.append(came)
        return True

    if planted:
        rec.held_stops[worker.key] = held

    async def fake_continue(state, slot, *, prepare_dispatch=None, before_dispatch=None, **_kw):
        if prepare_dispatch is not None:
            await prepare_dispatch()
        before_dispatch()
        slot._queue.insert(0, {"kind": SYNTHETIC_RECOVERY_KIND, "content": "resume"})
        await drain(state, slot)

    monkeypatch.setattr(ch, "continue_slot_turn", fake_continue)
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    monkeypatch.setattr(wr, "_stopped_since_hold", _drop_recovery)

    async def main() -> object:
        picked = rec.due[worker.key] = (float("inf"), "runtime_died", "")
        resume = asyncio.ensure_future(rec._resume(worker.key, "runtime_died", "", picked))
        await asyncio.wait_for(gate.entered.wait(), 30)
        answer = await asyncio.wait_for(wr.stop_held(rec.state, worker), 30) if stop else None
        gate.release.set()
        await asyncio.wait_for(resume, 30)
        if rec.task:
            rec.task.cancel()
        return answer

    answer = asyncio.run(main())
    if stop:
        assert answer is not None and asked == [True] and started == []
        assert worker.key not in rec.held_stops
    elif planted:
        assert started == ["resume"] and rec.held_stops[worker.key] is held and asked == []
    else:
        assert started == ["resume"] and worker.key not in rec.held_stops


def _drop_recovery(on_stop, slot) -> bool:
    """``_stopped_since_hold`` on a slot stand-in whose queue is a plain list."""
    held = [i for i, e in enumerate(slot._queue) if e.get("kind") == SYNTHETIC_RECOVERY_KIND]
    if not held or not on_stop():
        return False
    del slot._queue[held[0]]
    return True


def test_a_stop_while_a_failed_release_reads_the_item_takes_the_hold(tmp_path, monkeypatch):
    """A release that raised reads the item off-loop before it holds again; a Stop in
    that read drops the retry, and no new hold keeps the queue from draining."""
    state, slot, turn, _started = _setup(tmp_path, monkeypatch)
    gate = _Gate()
    real_to_thread = asyncio.to_thread

    async def to_thread(fn, *a, **k):
        if fn is wr.open_item and not gate.entered.is_set():  # the first item read waits
            await gate.wait()
        return await real_to_thread(fn, *a, **k)

    async def main() -> object:
        rec = await _held(turn)
        rec.holds.pop(slot.key, None)
        monkeypatch.setattr(wr.asyncio, "to_thread", to_thread)
        missed = asyncio.ensure_future(rec._missed(slot.key, "hold", ""))
        await asyncio.wait_for(gate.entered.wait(), 30)
        answer = await wr.stop_held(state, slot)
        gate.release.set()
        await asyncio.wait_for(missed, 30)
        return answer, rec

    answer, rec = asyncio.run(main())
    assert answer is not None and _kinds(slot) == []
    assert slot.key not in rec.holds and slot.key not in rec.held_stops
    assert not wr.holding(state, slot)


@pytest.mark.parametrize("answer", [False, True], ids=["declined", "claimed"])
def test_the_real_drain_asks_its_caller_last_and_starts_nothing_on_a_no(
    tmp_path, monkeypatch, answer
):
    from kiro_crew.dashboard import chat_runner as cr
    from kiro_crew.dashboard.chat_turn import queue_drain

    state, slot, _turn, _started = _setup(tmp_path, monkeypatch)
    slot.queue_append("a person's card")
    spawned = MagicMock()

    def _spawn(_state, _slot, coro):
        coro.close()
        spawned()
        return MagicMock()

    monkeypatch.setattr(cr, "spawn_guarded_turn", _spawn)
    asked: list[int] = []

    def before_dispatch() -> bool:
        asked.append(len(slot._queue))
        return answer

    started = asyncio.run(
        queue_drain._start_next_queued_turn(state, slot, before_dispatch=before_dispatch)
    )
    assert asked == [1] and started is answer and spawned.called is answer
    assert _kinds(slot) == ([] if answer else [""])


@pytest.mark.parametrize("first", [True, False], ids=["drain_asks", "drain_declines"])
def test_a_signed_out_release_after_a_stop_that_found_no_wait_starts_nothing(
    monkeypatch, first
) -> None:
    """A Stop before the worker was parked found no wait, and the death it ended was not
    yet in the transcript, so only its mark is left. The poll's release reads that mark
    at the drain's callback, or, when the drain declined first, before it lets the queue
    go: nothing starts, the queue stays held, and the Stop rings once."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    worker = _signed_out_worker(rec, [{"kind": "", "id": "a", "content": "one"}])
    rec.state._slots[worker.key] = rec.state._slots.pop("w")  # named by its key, as live
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    dead = [False]
    monkeypatch.setattr(ch, "_is_interrupted", lambda _slot: dead[0])
    started, answers = [], [first]

    async def drain(_state, slot, *, before_dispatch=None, **_kw) -> bool:
        if not answers.pop(0) or (before_dispatch is not None and not before_dispatch()):
            return False
        started.append(slot._queue.pop(0)["content"])
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", drain)

    async def settled(what: str) -> None:
        skip = {asyncio.current_task(), rec.task}
        await finished(asyncio.gather(*[t for t in asyncio.all_tasks() if t not in skip]), what)

    async def main() -> None:
        told = rec.stop_waits(worker, False)
        assert told is not None and await told is None  # no wait yet: the mark only
        await settled("the Stop's tell")
        dead[0] = True  # the death is in the transcript by the time the poll releases it
        picked = rec.due[worker.key] = (float("inf"), "signed_out", "")
        await rec._resume(worker.key, "signed_out", "", picked)
        await settled("the release's tell")
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert started == [] and worker._last_turn_auth_required is True
    assert rung == ["chat_stopped_error"]


def test_a_send_during_a_signed_out_release_keeps_the_worker_to_one_turn(monkeypatch) -> None:
    """A person's send started the held retry while the release recorded its trace or
    waited in its drain: the release starts nothing beside that turn."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    worker = _signed_out_worker(rec, [{"kind": "", "id": "b", "content": "their message"}])
    started: list[str] = []

    async def drain(_state, slot, *, before_dispatch=None, **_kw) -> bool:
        slot.running = True  # the send's own drain, during this one's await
        if before_dispatch is not None and not before_dispatch():
            return False
        started.append(slot._queue.pop(0)["content"])
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", drain)

    async def main() -> None:
        picked = rec.due["w"] = (float("inf"), "signed_out", "")
        await rec._send_due("w", picked)
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert started == [] and len(worker._queue) == 1 and "w" not in rec.due
