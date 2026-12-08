"""A worker's structured-monitor wake turn reports to its Bot like any other turn end.

A monitor wake (``nudge_dashboard_fire._start_dashboard_wake_turn``) runs the
loop's turn through ``_run_chat`` with ``_prompt_depth=1`` and a
``monitor_completion`` hook, so dashboard recovery stays inside the watch's one
budgeted turn. The turn is still the outermost frame on its slot: nothing else
ends it. ``crew-mode.md`` says every top-level turn end calls
``mate_thread_wakes.note_turn_end``, so a worker the Bot created that wakes on its
own watch (a PR's checks finished, a work item changed) and answers reaches the
Bot as a ``[Worker report]``.

These drive the real ``_run_chat`` through ``turn_harness.run_turn`` on a worker
slot whose Bot thread exists, and count the reports the turn end records for that
Bot (``mate_thread_wakes._pending``). The Bot thread is held by a person's Stop,
so the report waits there instead of starting a hidden turn the harness would cut.
"""

from __future__ import annotations

import pytest
from turn_harness import SlotSpec, TurnContext, TurnScript, run_turn

from kiro_crew import members as members_mod
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
from kiro_crew.dashboard import mate_thread_wakes
from kiro_crew.dashboard.state import MONITOR_WAKE_PREFIX
from kiro_crew.monitoring.completion import MonitorCompletionHook
from kiro_crew.session_allocation_parts.errors import SessionClosingError

BOT = "atlas-thread"
WORKER = "chat-worker-1"
ANSWER = "PR #12's checks finished green, so I merged it."
WAKE = f"{MONITOR_WAKE_PREFIX} PR #12: checks completed"


async def _no_record(_completion) -> None:
    return None


def _monitor_wake_kwargs() -> dict:
    """What ``_start_dashboard_wake_turn`` passes ``_run_chat`` for a structured wake."""
    return {
        "_prompt_depth": 1,
        "monitor_completion": MonitorCompletionHook("loop-1", "fp-1", _no_record),
        "_directive_self_wake": True,
        "_directive_loop_id": "loop-1",
        "_text_injected": True,
        "_directive_user_origin": False,
    }


def _worker_of_a_bot(states: list) -> "callable":
    def setup(ctx: TurnContext) -> None:
        states.append(ctx.state)
        bot = ctx.state.get_or_create_slot(BOT)
        bot.mode = members_mod.DM_SLOT_MODE
        bot.agent = "atlas"
        # A person's Stop holds the Bot's thread: a report waits in ``_pending``.
        mate_thread_wakes.hold_after_stop(ctx.state, bot)
        ctx.slot._created_by = BOT
        ctx.slot._lineage_minted = True

    return setup


def _reports(state) -> list[str]:
    return [entry["reply"] for entry in mate_thread_wakes._pending(state).get(BOT, {}).values()]


_ANSWERED = [
    AcpEvent(kind=EVENT_TEXT_CHUNK, text=ANSWER),
    AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
]


@pytest.mark.asyncio
async def test_a_workers_monitor_wake_turn_reports_its_answer_to_its_bot():
    states: list = []
    record = await run_turn(
        TurnScript(
            message=WAKE,
            user_row=False,
            events=_ANSWERED,
            setup=_worker_of_a_bot(states),
            run_kwargs=_monitor_wake_kwargs(),
        ),
        slot=SlotSpec(key=WORKER),
    )
    # The wake turn ran and its answer was saved in the worker's chat.
    assert [row["content"] for row in record.rows("assistant")] == [ANSWER]
    assert _reports(states[0]) == [ANSWER], "the worker's monitor wake answer never reached its Bot"


@pytest.mark.asyncio
async def test_a_refused_monitor_wake_keeps_the_workers_pending_report():
    # The wake's claim is revoked at the dispatch gate: no provider turn runs,
    # so the turn end owes the Bot nothing and must not replace what is pending.
    states: list = []
    worker_setup = _worker_of_a_bot(states)
    earlier = "Opened PR #12; its checks are running."

    def setup(ctx: TurnContext) -> None:
        worker_setup(ctx)
        mate_thread_wakes._record_report(ctx.state, BOT, WORKER, "worker", earlier)

    async def _revoked(_monitor_id: str, _fingerprint: str) -> bool:
        return False

    kwargs = _monitor_wake_kwargs()
    kwargs["monitor_completion"] = MonitorCompletionHook(
        "loop-1", "fp-1", _no_record, authorization_callback=_revoked
    )
    record = await run_turn(
        TurnScript(
            message=WAKE,
            user_row=False,
            events=_ANSWERED,
            setup=setup,
            run_kwargs=kwargs,
        ),
        slot=SlotSpec(key=WORKER),
    )
    assert record.rows("assistant") == []
    assert _reports(states[0]) == [earlier], "a refused wake replaced the worker's pending report"


@pytest.mark.asyncio
async def test_a_turn_refused_while_the_gateway_closes_keeps_the_pending_report():
    # A top-level turn the dispatch gates refuse (a restart is closing the
    # sessions) records an outcome but never reached the provider.
    states: list = []
    worker_setup = _worker_of_a_bot(states)
    earlier = "Opened PR #12; its checks are running."

    def setup(ctx: TurnContext) -> None:
        worker_setup(ctx)
        mate_thread_wakes._record_report(ctx.state, BOT, WORKER, "worker", earlier)
        ctx.state.sessions.begin_turn.side_effect = SessionClosingError("closing")

    record = await run_turn(
        TurnScript(message="check PR #12", events=_ANSWERED, setup=setup),
        slot=SlotSpec(key=WORKER),
    )
    assert record.rows("assistant") == []
    assert _reports(states[0]) == [earlier], "a refused turn replaced the worker's pending report"


@pytest.mark.asyncio
async def test_a_workers_ordinary_turn_still_reports_once():
    states: list = []
    await run_turn(
        TurnScript(message="check PR #12", events=_ANSWERED, setup=_worker_of_a_bot(states)),
        slot=SlotSpec(key=WORKER),
    )
    assert _reports(states[0]) == [ANSWER]


@pytest.mark.asyncio
async def test_a_depth_one_turn_without_a_monitor_hook_still_notes_nothing():
    # Only a monitor wake opens the report block at depth 1: depth alone does not.
    states: list = []
    await run_turn(
        TurnScript(
            message="hello",
            events=_ANSWERED,
            setup=_worker_of_a_bot(states),
            run_kwargs={"_prompt_depth": 1},
        ),
        slot=SlotSpec(key=WORKER),
    )
    assert _reports(states[0]) == []
