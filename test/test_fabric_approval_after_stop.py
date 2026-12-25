"""A permission request that lands just after a person's Stop, with the runtime fabric on.

The Stop rejects the approvals pending at that moment and sends the engine its cancel. A
request the engine sent in the same moment arrives after both. KAS ends a cancelled turn
only once its open requests are answered, so a request shown as a card then holds the
cancel until the soft-stop budget (10 s) runs out, and the chat stays running with a card
nobody expects. On, both places that can meet such a request refuse it at once: the
dispatch loop, once the cancel is out, and the runner, when the Stop lands while the
request is on its way to the row. Off, main's behaviour stays.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from acp_runtime_helpers import _make_runtime
from test_kas_workflow_step_routing import PARENT, _step_permission
from turn_harness import APPROVED, Do, SlotSpec, TurnContext, TurnRecord, TurnScript, run_turn

from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
    JsonRpcMessage,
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


# ── the dispatch loop ──


async def _events_after_cancel(*, probe: bool = False) -> tuple[list[str], list[Any]]:
    """The kinds one prompt turn yields, and the requests rejected, when request 71 is
    queued after the turn's cancel, before the engine's answer to the prompt."""
    rt, _reader, _proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    queue: asyncio.Queue[JsonRpcMessage | None] = asyncio.Queue()
    rt._session_queues[PARENT] = queue
    handle = AcpSessionHandle(PARENT, queue, rt)
    handle._cancelled = True
    handle._stale_probe = probe
    handle._turn_done.clear()
    rejected: list[Any] = []

    async def reject(request_id: Any, reason: str = "") -> None:
        rejected.append(request_id)

    handle.reject_tool = reject  # type: ignore[method-assign]
    frame = _step_permission(71)
    frame["params"]["sessionId"] = PARENT
    queue.put_nowait(JsonRpcMessage.from_dict(frame))
    queue.put_nowait(
        JsonRpcMessage.from_dict({"jsonrpc": "2.0", "id": 5, "result": {"stopReason": "cancelled"}})
    )
    kinds = [event.kind async for event in handle._dispatch_events(5, 30.0)]
    return kinds, rejected


@pytest.mark.asyncio
async def test_on_the_loop_refuses_a_request_read_after_the_cancel(
    runtime_fabric_on: None,
) -> None:
    kinds, rejected = await _events_after_cancel()
    assert rejected == [71]
    assert EVENT_PERMISSION_REQUEST not in kinds
    assert kinds[-1] == EVENT_COMPLETE


@pytest.mark.asyncio
async def test_on_a_stale_turn_probe_is_no_stop(runtime_fabric_on: None) -> None:
    kinds, rejected = await _events_after_cancel(probe=True)
    assert rejected == []
    assert EVENT_PERMISSION_REQUEST in kinds


@pytest.mark.asyncio
async def test_off_the_loop_shows_a_request_read_after_the_cancel_as_on_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    kinds, rejected = await _events_after_cancel()
    assert rejected == []
    assert EVENT_PERMISSION_REQUEST in kinds
