"""A worker's resume that is itself cut short: by the gateway's stop, by a drain that
raises past the insert, by a cancel, or by another path that resumes the same worker.

The real ``continue_slot_turn``, the real work ledger and a real slot; only the turn's
dispatch is a stand-in. However it is cut short, the worker is resumed once, a try is spent
only on a turn that was started, and no queued resume is left with nobody to start it.
"""

from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import work_ledger_helpers
from test_transient_resume import _state
from test_worker_recovery import _bound_item, _patch_ring, _resume_harness
from work_ledger_helpers import CONDUCTOR, WORKER

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import chat_handlers as ch
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_utils_injected_rows import SYNTHETIC_RECOVERY_KIND
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import finished

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home
_NAME = WORKER.split(":")[-1]


@pytest.fixture
def world(monkeypatch):
    """A bound worker whose turn died; ``drain`` answers each dispatch in turn."""
    item = _bound_item()
    real = ch.continue_slot_turn
    _resume_harness(monkeypatch, {})
    monkeypatch.setattr(ch, "continue_slot_turn", real)
    monkeypatch.setattr(ch, "sel", lambda: MagicMock())
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    clock = ManualClock()
    clock.install(monkeypatch, wr)
    worker = _ChatSlot(_NAME)
    worker.append("user", "do the step", "msg msg-u")
    worker.append("error", "Error: the agent process died", "msg msg-err")
    state = _state(worker, _ChatSlot(CONDUCTOR.split(":")[-1]))
    state.sessions = SimpleNamespace(final_drain_started=False)
    started: list[str] = []
    answers: list[Any] = []

    async def drain(_state, slot, *, before_dispatch=None, **_kw) -> bool:
        answer = answers.pop(0) if answers else True
        if isinstance(answer, Exception):
            raise answer
        if state.sessions.final_drain_started or not answer or not slot._queue:
            return False
        if before_dispatch is not None and not before_dispatch():
            return False
        started.append(slot._queue.pop(0)["content"])
        slot._turn_admission_reserved = True
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", drain)

    def tries() -> int:
        return wr.tries_spent(wl.read_work_item(CONDUCTOR, item).summary)

    return SimpleNamespace(
        rec=wr.recovery(state), slot=worker, state=state, started=started, answers=answers,
        rung=rung, tries=tries, clock=clock,
    )  # fmt: skip


async def _send(world: Any) -> None:
    """The loop's own pick of the due worker."""
    picked = world.rec.due[_NAME] = (math.inf, "runtime_died", "")
    await world.rec._send_due(_NAME, picked)


def _end_loop(rec: Any) -> None:
    if rec.task:
        rec.task.cancel()


def test_a_resume_with_nothing_in_its_way_starts_one_turn(world) -> None:
    asyncio.run(_send(world))
    assert len(world.started) == 1 and world.tries() == 1 and world.slot._queue == []


@pytest.mark.parametrize("stops", ["before the resume", "while the memory is prepared"])
def test_a_stopping_gateway_spends_no_try_and_the_next_start_resumes(
    world, monkeypatch, stops
) -> None:
    """The drain starts nothing in a stop, so a traced resume was a try with no turn: a few
    restarts used them all up and the worker was given up on."""
    from kiro_crew.dashboard import chat_resume_all as cra

    async def stop_now(_state) -> None:
        world.state.sessions.final_drain_started = True

    if stops == "before the resume":
        world.state.sessions.final_drain_started = True
    else:
        monkeypatch.setattr(cra, "_memory_preparation_settled", stop_now)
    asyncio.run(_send(world))
    assert world.started == [] and world.tries() == 0 and world.slot._queue == []
    assert ch._is_interrupted(world.slot), "what the next start reads"


def test_a_drain_that_raised_past_the_insert_is_tried_again(world) -> None:
    """The next try found its own queued resume, took it for a chat that moves, and left:
    nobody started it and nobody was told."""
    world.answers.append(RuntimeError("the drain failed"))

    async def main() -> None:
        await _send(world)
        assert [e["kind"] for e in world.slot._queue] == [SYNTHETIC_RECOVERY_KIND]
        assert world.started == []
        world.clock.advance(2 * wr.MAX_DELAY_SECS)
        for name, (_when, reason, detail) in list(world.rec.due.items()):
            picked = world.rec.due[name] = (math.inf, reason, detail)
            await world.rec._send_due(name, picked)
        for name in list(world.rec.holds):
            del world.rec.holds[name]
            await world.rec._release_hold(name)
        _end_loop(world.rec)

    asyncio.run(main())
    assert len(world.started) == 1 and world.slot._queue == []
    assert world.tries() == 1, "one turn, one try"
    assert _NAME not in world.rec.held_stops


def test_a_stop_while_a_raised_drain_is_held_drops_its_resume(world) -> None:
    world.answers.append(RuntimeError("the drain failed"))

    async def main() -> None:
        await _send(world)
        await finished(wr.stop_held(world.state, world.slot), "the Stop's answer")
        _end_loop(world.rec)

    asyncio.run(main())
    assert world.slot._queue == [] and world.started == []
    assert not world.rec.holds and not world.rec.due and not world.rec.held_stops


def test_a_person_and_the_recovery_resume_the_same_worker_once(world) -> None:
    async def main() -> list[Any]:
        press = ch.continue_slot_turn(
            world.state, world.slot, directive_user_origin=True, allow_restored_queue=True
        )
        return await asyncio.gather(_send(world), press, return_exceptions=True)

    got = asyncio.run(main())
    refused = [e for e in got if isinstance(e, Exception)]
    assert len(world.started) == 1 and world.slot._queue == []
    assert all(isinstance(e, ch.SlotContinueRefusal) for e in refused)


def test_two_sends_of_one_worker_start_one_turn(world) -> None:
    """A death read while an earlier resume of the same worker is being sent."""

    async def main() -> None:
        first = world.rec.due[_NAME] = (math.inf, "restart", "")
        sending = asyncio.ensure_future(world.rec._send_due(_NAME, first))
        await asyncio.sleep(0)
        await asyncio.gather(sending, _send(world))

    asyncio.run(main())
    assert len(world.started) == 1 and world.slot._queue == [] and not world.rec.due


def test_a_cancelled_resume_leaves_nothing_behind(world, monkeypatch) -> None:
    async def main() -> None:
        entered = asyncio.Event()

        async def waits(*_a: Any) -> bool:
            entered.set()
            return await asyncio.get_running_loop().create_future()

        monkeypatch.setattr(world.rec, "_trace", waits)
        sending = asyncio.ensure_future(_send(world))
        await finished(entered.wait(), "the trace")
        sending.cancel()
        await asyncio.gather(sending, return_exceptions=True)

    asyncio.run(main())
    rec = world.rec
    assert world.started == [] and world.slot._queue == []
    assert not (rec.due or rec.held_stops or rec.stops_before) and not world.slot._lock.locked()
