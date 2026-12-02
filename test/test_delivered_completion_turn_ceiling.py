"""A run whose result reached its parent's turn is never reported undelivered later.

The injection turn is the parent's own turn: it consumes the completion text and
then goes on working for as long as the model keeps it open. When that turn ends
at the turn ceiling, the failure belongs to the parent's turn, not to the
delivery of a result the turn already read. The queue drain's per-turn
consumption cell is the evidence, the same one its ``delivered`` tombstone reads,
and the tab route reads it when the turn ends.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from test_gateway_subagent_wiring import _Done, harness, make_info

from kiro_crew.dashboard.chat_runner import (
    _STARTED_QUEUE_IDS,
    _STARTED_TURN_CONSUMPTION,
    _start_next_queued_turn,
)
from kiro_crew.dashboard.chat_utils import SUBAGENT_COMPLETION_KIND
from kiro_crew.dashboard.turn_dispatch import TurnTimeoutError
from kiro_crew.slack import gateway as gw_mod
from kiro_crew.subagent import SubagentDelivery, SubagentManager

_LOST_RUN_SECS = 30.0


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Done]:
    yield from harness(monkeypatch)


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers: Any) -> None:
    """Every manager built here is closed at teardown; the body is in ``conftest``."""


def _turn(
    done: _Done,
    *,
    reports: tuple[bool, ...],
    error: BaseException | None,
) -> tuple[asyncio.Event, asyncio.Event]:
    """Make the parent's turn report *reports* to its hook, wait, then end with *error*.

    Returns the event set once the reports are in and the one that ends the turn.
    """
    reported = asyncio.Event()
    end = asyncio.Event()

    async def _parent_turn(_state: Any, slot: Any, text: str, **kw: Any) -> None:
        done.chats.append((slot, text, kw))
        hook: Callable[[bool], None] | None = kw.get("_on_consumed")
        for value in reports:
            assert hook is not None
            hook(value)
        reported.set()
        await asyncio.wait_for(end.wait(), _LOST_RUN_SECS)
        if error is not None:
            raise error

    done._run_chat = _parent_turn  # type: ignore[method-assign]
    return reported, end


async def _deliver_and_end(done: _Done, infos: list[Any], reported: Any, end: Any) -> None:
    for info in infos:
        await asyncio.wait_for(done.on_done(info), _LOST_RUN_SECS)
    await asyncio.wait_for(reported.wait(), _LOST_RUN_SECS)
    end.set()
    await done.drain()


@pytest.mark.asyncio
async def test_a_turn_ceiling_after_the_result_was_read_is_not_a_delivery_failure(
    done: _Done,
) -> None:
    done.tab("main")
    reported, end = _turn(done, reports=(True,), error=TurnTimeoutError(14400))

    await _deliver_and_end(done, [make_info()], reported, end)

    assert "the result" in done.chats[0][1]
    assert done.mgr.notify_injection_failed.call_args_list == []


@pytest.mark.asyncio
async def test_a_crash_after_the_result_was_read_is_not_a_delivery_failure(
    done: _Done,
) -> None:
    done.tab("main")
    reported, end = _turn(done, reports=(True,), error=RuntimeError("boom"))

    await _deliver_and_end(done, [make_info()], reported, end)

    assert done.mgr.notify_injection_failed.call_args_list == []


@pytest.mark.asyncio
async def test_a_turn_that_fails_before_consuming_reports_its_reason_redacted(
    done: _Done,
) -> None:
    done.tab("main")
    reported, end = _turn(done, reports=(), error=RuntimeError("bad SECRET at EXFIL"))
    info = make_info()

    await _deliver_and_end(done, [info], reported, end)

    assert "_on_consumed" in done.chats[0][2]
    done.mgr.notify_injection_failed.assert_called_once_with(info, reason="bad [R] at [U]")


@pytest.mark.asyncio
async def test_a_retracted_consumption_is_read_at_the_turns_end(done: _Done) -> None:
    """The first empty reply retracts consumption to replay the same announce.

    Read when the turn ends, the cell says unconsumed, so a failure after the
    retraction is reported as a failure before consumption is.
    """
    done.tab("main")
    reported, end = _turn(done, reports=(True, False), error=TurnTimeoutError(14400))
    info = make_info()

    await _deliver_and_end(done, [info], reported, end)

    done.mgr.notify_injection_failed.assert_called_once_with(
        info, reason="turn exceeded the 14400s ceiling"
    )


@pytest.mark.asyncio
async def test_a_retracted_turn_that_ends_normally_reports_nothing(done: _Done) -> None:
    done.tab("main")
    reported, end = _turn(done, reports=(True, False), error=None)

    await _deliver_and_end(done, [make_info()], reported, end)

    assert done.mgr.notify_injection_failed.call_args_list == []


@pytest.mark.asyncio
async def test_a_wave_digest_read_before_the_ceiling_reports_no_member(done: _Done) -> None:
    done.tab("main")
    reported, end = _turn(done, reports=(True,), error=TurnTimeoutError(14400))
    members = [make_info(f"w{i}", batch_id="w1", batch_total=2) for i in range(2)]

    await _deliver_and_end(done, members, reported, end)

    ((_slot, text, _kw),) = done.chats
    assert text.startswith(gw_mod.SUBAGENT_BATCH_COMPLETION_PREFIX)
    assert done.mgr.notify_injection_failed.call_args_list == []


@pytest.mark.asyncio
async def test_a_stop_after_the_result_was_read_reports_nothing(done: _Done) -> None:
    done.tab("main")
    reported, end = _turn(done, reports=(True,), error=asyncio.CancelledError())

    await _deliver_and_end(done, [make_info()], reported, end)

    assert done.mgr.notify_injection_failed.call_args_list == []


@pytest.mark.asyncio
async def test_a_completion_that_owes_no_delivery_has_no_cell_and_keeps_the_notice(
    done: _Done,
) -> None:
    """A failed child owes no ``delivered`` tombstone, so the drain wires no hook.

    shortcut: such a row has no consumption evidence, so a turn ceiling after the
    model read it is still reported; wiring a hook for it would change how a
    failed turn re-queues the completion (``_replay_owes_delivery``).
    """
    done.tab("main")
    reported, end = _turn(done, reports=(), error=TurnTimeoutError(14400))
    info = make_info(error="child failed")

    await _deliver_and_end(done, [info], reported, end)

    assert "_on_consumed" not in done.chats[0][2]
    done.mgr.notify_injection_failed.assert_called_once_with(
        info, reason="turn exceeded the 14400s ceiling"
    )


@pytest.mark.asyncio
async def test_a_drain_that_hands_no_cell_keeps_reporting_every_failure(
    done: _Done, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A drain with no consumption cell for the entry: the safe side is the notice."""
    slot = done.tab("main")
    reported, end = _turn(done, reports=(), error=TurnTimeoutError(14400))
    drain_with_cell = done._drain_queue

    async def _drain_without_cell(state: Any, tab: Any) -> bool:
        previous = _STARTED_TURN_CONSUMPTION.get()
        _STARTED_TURN_CONSUMPTION.set(None)
        try:
            return await drain_with_cell(state, tab)
        finally:
            _STARTED_TURN_CONSUMPTION.set(previous)

    monkeypatch.setattr(gw_mod, "_start_next_queued_turn", _drain_without_cell)
    info = make_info()

    await _deliver_and_end(done, [info], reported, end)

    assert slot.queued
    done.mgr.notify_injection_failed.assert_called_once_with(
        info, reason="turn exceeded the 14400s ceiling"
    )


# ── the drain hands the route the cell its settlement reads ──────────────────

_ANNOUNCE = f"{gw_mod.SUBAGENT_COMPLETION_PREFIX}\nAgent `a1` completed ✅\nResult saved at: /x"


def _spawned_on_consumed(coro: Any) -> Any:
    """The ``_on_consumed`` hook the drain passed to the ``_run_chat`` it spawned."""
    return coro.cr_frame.f_locals["kwargs"].get("_on_consumed")


async def _drain_one(tmp_path: Any, *, owes: bool) -> tuple[dict[str, list[bool]], list[Any], str]:
    from chat_test_helpers import _make_state

    state = _make_state(tmp_path / "state")
    state.subagents = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock())
    slot = state.get_or_create_slot("cells")
    hooks: list[Any] = []

    def _spawn(_state: Any, _slot: Any, coro: Any) -> Any:
        hooks.append(_spawned_on_consumed(coro))
        coro.close()
        return asyncio.get_running_loop().create_future()

    queue_id = slot.queue_append(_ANNOUNCE, kind=SUBAGENT_COMPLETION_KIND)
    if owes:
        slot.note_pending_subagent_delivery(_ANNOUNCE, [SubagentDelivery("a1", 1.0, 0.0)])
    cells: dict[str, list[bool]] = {}
    started: list[str] = []
    previous_ids = _STARTED_QUEUE_IDS.get()
    previous_cells = _STARTED_TURN_CONSUMPTION.get()
    _STARTED_QUEUE_IDS.set(started)
    _STARTED_TURN_CONSUMPTION.set(cells)
    try:
        with patch("kiro_crew.dashboard.chat_runner.spawn_guarded_turn", _spawn):
            assert await _start_next_queued_turn(state, slot) is True
    finally:
        _STARTED_TURN_CONSUMPTION.set(previous_cells)
        _STARTED_QUEUE_IDS.set(previous_ids)
    assert started == [queue_id]
    return cells, hooks, queue_id


@pytest.mark.asyncio
async def test_the_drain_hands_the_started_entry_its_turns_consumption_cell(tmp_path: Any) -> None:
    cells, (hook,), queue_id = await _drain_one(tmp_path, owes=True)

    assert cells == {queue_id: [False]}
    hook(True)
    assert cells[queue_id] == [True]
    hook(False)
    assert cells[queue_id] == [False]


@pytest.mark.asyncio
async def test_the_drain_hands_no_cell_for_a_turn_it_wired_no_hook_for(tmp_path: Any) -> None:
    cells, (hook,), _queue_id = await _drain_one(tmp_path, owes=False)

    assert hook is None
    assert cells == {}
