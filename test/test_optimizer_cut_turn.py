"""The prompt optimizer hands back only a rewrite the backend finished.

``POST /api/optimizer/optimize`` collects one turn's text and answers with it as the
rewrite of the draft. A completion event only says the stream ended: a turn the backend
never finished, or cut at its token or request limit, ends with one too, and so does a
turn the backend sent no result for, whose completion event the session layer makes
itself. The text collected by then can stop in the middle of the prompt. Such a turn
answers 502 ``optimizer_failed``, on which the composer keeps the draft; a turn the
model ended is the rewrite.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.types import AcpEvent
from kiro_crew.dashboard.handlers.optimizer import handle_optimize
from kiro_crew.kiro_prerequisite import KiroPrerequisiteService
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK

_DRAFT = (
    "look at the orders report job, it is slow since last week, find out why and fix it, "
    "also the totals in the csv are wrong for refunds, and add a test, do not touch the "
    "billing module and keep the public function names"
)
_REWRITE = (
    "Investigate why the orders report job has been slow since last week and fix the cause. "
    "Also correct the refund totals in the CSV export and add a test that covers them. "
    "Constraints: do not change the billing module, and keep every public function name."
)
#: What the model had written when the backend ended the turn: it stops inside a sentence.
_CUT = _REWRITE[:120]


class _Ready(KiroPrerequisiteService):
    async def session_ready(self) -> bool:
        return True


async def _optimize(said: str, **complete: Any) -> tuple[int, dict[str, Any], MagicMock]:
    """Answer one optimize request whose turn says *said* and ends with *complete*."""
    client = AsyncMock()

    async def stream(prompt: str):
        del prompt
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=said)
        yield AcpEvent(kind=EVENT_COMPLETE, **complete)

    client.stream = stream
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    sessions.discard_conversation = AsyncMock(return_value=True)
    state = MagicMock()
    state.sessions = sessions
    request = MagicMock()
    request.json = AsyncMock(return_value={"prompt": _DRAFT, "context": ""})
    request.app = {"state": state, "kiro_prerequisite_service": object.__new__(_Ready)}

    response = await handle_optimize(request)
    return response.status, json.loads(response.body), sessions


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "complete",
    [
        pytest.param({"stop_reason": "max_tokens"}, id="max_tokens"),
        pytest.param({"stop_reason": "max_turn_requests"}, id="max_turn_requests"),
        pytest.param({"stop_reason": "timeout"}, id="timeout"),
        pytest.param({"stop_reason": "stale_recover"}, id="stale_recover"),
        pytest.param(
            {"stop_reason": "end_turn", "synthetic_completion": True},
            id="a stale turn the session layer completed",
        ),
        pytest.param({"tool_interrupted": True}, id="the engine interrupted the turn's tools"),
    ],
)
async def test_a_turn_the_backend_cut_is_a_failure_not_a_rewrite(complete: dict[str, Any]) -> None:
    status, body, sessions = await _optimize(_CUT, **complete)

    assert status == 502
    assert body == {"error": "the optimizer failed", "code": "optimizer_failed"}
    sessions.release.assert_called_once_with("_optimizer")
    sessions.discard_conversation.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "complete",
    [
        pytest.param({"stop_reason": "end_turn"}, id="the model ended the turn"),
        pytest.param({}, id="the event names no stop reason"),
    ],
)
async def test_a_turn_the_model_ended_is_the_rewrite(complete: dict[str, Any]) -> None:
    status, body, sessions = await _optimize(_REWRITE, **complete)

    assert status == 200
    assert body["changed"] is True
    assert body["optimized"] == _REWRITE
    sessions.release.assert_called_once_with("_optimizer")
