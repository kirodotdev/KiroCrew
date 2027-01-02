"""A permission request that lands just after a person's Stop, with the runtime fabric on.

The Stop rejects the approvals pending at that moment and sends the engine its cancel. A
request the engine sent in the same moment arrives after both. KAS ends a cancelled turn
only once its open requests are answered, so a request shown as a card then holds the
cancel until the soft-stop budget (10 s) runs out, and the chat stays running with a card
nobody expects. The dispatch loop answers one it reads once the cancel is out
(``test_acp_late_permission_after_cancel.py``). On, the runner also refuses one whose
Stop lands while the request is on its way to the row. Off, main's behaviour stays.
"""

from __future__ import annotations

from typing import Any

import pytest
from turn_harness import APPROVED, Do, SlotSpec, TurnContext, TurnRecord, TurnScript, run_turn

from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)

_PROMPT = AcpEvent(
    kind=EVENT_PERMISSION_REQUEST, request_id="req-1", title="fs_write", tool_kind="edit"
)
_AFTER = AcpEvent(kind=EVENT_TEXT_CHUNK, text="after the answer")
_DONE = AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)


def _press_stop(ctx: TurnContext) -> None:
    """What the Stop route does before its cancel goes out."""
    from kiro_crew.dashboard import chat_handlers

    ctx.slot._stopping = True
    chat_handlers._unblock_pending_waits(ctx.state, ctx.slot)


async def _stopped_turn() -> TurnRecord:
    return await run_turn(
        TurnScript(events=[Do(_press_stop), _PROMPT, _AFTER, _DONE], answers={"req-1": APPROVED}),
        slot=SlotSpec(key="chat-1"),
    )


@pytest.mark.asyncio
async def test_on_a_request_after_the_stop_is_refused_at_once(runtime_fabric_on: None) -> None:
    record = await _stopped_turn()
    assert [(c.args, c.at) for c in record.calls("reject_tool")] == [(("req-1",), 0.0)]
    assert record.calls("approve_tool") == []
    [card] = record.approval_cards
    assert card["meta"]["resolved"] == "rejected"
    [decision] = record.approval_decisions
    assert (decision["decision"], decision["by"], decision["cause"]) == ("rejected", "host", "")
    assert record.rows("error") == []


@pytest.mark.asyncio
async def test_off_a_request_after_the_stop_is_asked_as_on_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    record = await _stopped_turn()
    [card] = record.approval_cards
    assert "resolved" not in card["meta"]
    assert record.calls("reject_tool") == []


@pytest.mark.asyncio
async def test_on_a_stop_that_lands_while_the_card_is_made_refuses_it(
    runtime_fabric_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from kiro_crew.dashboard import chat_runner

    held: dict[str, TurnContext] = {}

    async def stop_lands(_turn: Any, _slot: Any) -> bool:
        _press_stop(held["ctx"])
        return True

    monkeypatch.setattr(chat_runner, "slack_approval_withheld", stop_lands)

    def setup(ctx: TurnContext) -> None:
        held["ctx"] = ctx
        # A linked thread is what makes the runner await before the row.
        ctx.state.slack_client = AsyncMock()
        ctx.slot._slack_linked = True
        ctx.slot._slack_channel = "C1"
        ctx.slot._slack_thread_ts = "1700000000.000100"

    record = await run_turn(
        TurnScript(events=[_PROMPT, _AFTER, _DONE], setup=setup), slot=SlotSpec(key="chat-1")
    )
    assert [(c.args, c.at) for c in record.calls("reject_tool")] == [(("req-1",), 0.0)]


@pytest.mark.asyncio
async def test_on_a_request_with_no_stop_is_asked_and_answered(runtime_fabric_on: None) -> None:
    record = await run_turn(
        TurnScript(events=[_PROMPT, _AFTER, _DONE], answers={"req-1": APPROVED}),
        slot=SlotSpec(key="chat-1"),
    )
    [card] = record.approval_cards
    assert "resolved" not in card["meta"]
    assert record.calls("reject_tool") == []
