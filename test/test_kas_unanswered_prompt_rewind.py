"""KAS drops a prompt that got no answer before the same prompt is sent again.

KAS stores the user row before the model request, so a turn that fails (a
throttle) leaves that row in the model's history. Re-sending the prompt then adds a
second copy. ``AcpSessionHandle.discard_unanswered_prompt`` rewinds the session to
before that row with the engine's ``_kiro/checkpoint/revertMultiple`` verb, keyed by
the row id KAS reports as a ``user_message_id_assigned`` session_info_update.

These pin the verb and its params, and every case where the handle must send
nothing: not KAS, no checkpoints capability, a later turn already started, a steer
landed after the prompt, the engine already answered the prompt, its consumer left
the turn, a second call. A rewind also gives back the job-end notices a failed turn
left owed that the dropped prompt carried, so the prompt sent again carries them.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    EVENT_THINKING_CHUNK,
    METHOD_PROMPT,
    METHOD_SESSION_UPDATE,
    JsonRpcMessage,
)
from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk import held_job_notices
from kiro_crew.providers.acp import AcpProvider

# The engine's wire name, spelled out: a rename on Crew's side must not move it.
_REVERT = "_kiro/checkpoint/revertMultiple"
_SID = "sK"
_THROTTLE = {
    "code": -32603,
    "message": "Prompt failed",
    "data": {
        "message": "Too many requests, please wait before trying again.",
        "errorType": "ClientThrottleError",
        "retryErrorType": "THROTTLING",
    },
}


def _info(kind: str, **fields: Any) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE,
        params={
            "sessionId": _SID,
            "update": {
                "sessionUpdate": "session_info_update",
                "_meta": {"kiro": {"kind": kind, **fields}},
            },
        },
    )


def _row_assigned(row_id: str) -> JsonRpcMessage:
    return _info("user_message_id_assigned", userMessageId=row_id)


def _update(update: dict[str, Any]) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE, params={"sessionId": _SID, "update": update}
    )


_TEXT = _update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hi"}})
_THOUGHT = _update(
    {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "hmm"}}
)
_TOOL = _update(
    {
        "sessionUpdate": "tool_call",
        "toolCallId": "t1",
        "title": "Read",
        "kind": "read",
        "status": "pending",
    }
)
# KAS's own sub-agent dispatch: the roster's frame, never an ordinary tool call.
_SUBAGENT = _update(
    {
        "sessionUpdate": "tool_call",
        "toolCallId": "invoke_subagent_st-1",
        "title": "Sub-agent: helper",
        "status": "in_progress",
        "_meta": {"kiro": {"agentSubtaskId": "st-1", "kind": "agent-subtask"}},
    }
)
# That sub-agent's own nested call: only its activity reaches the parent's turn.
_SUBAGENT_TOOL = _update(
    {
        "sessionUpdate": "tool_call",
        "toolCallId": "st-1-t1",
        "title": "Write",
        "kind": "edit",
        "status": "pending",
        "_meta": {"kiro": {"agentSubtaskId": "st-1"}},
    }
)


class _Runtime:
    """Answers each request with the next scripted (frames, result, error) step."""

    def __init__(
        self,
        queue: asyncio.Queue,
        steps: list[tuple[list[JsonRpcMessage], Any, Any]],
        *,
        acp_backend: str = ACP_BACKEND_KAS,
        checkpoints: bool = True,
    ) -> None:
        self.pid = None
        self.is_alive = MagicMock(return_value=True)
        self.send_notification = AsyncMock()
        self.supports_image_prompt = False
        self.acp_backend = acp_backend
        self.requests: list[tuple[str, dict]] = []
        self._queue = queue
        self._steps = list(steps)
        self._next_id = 20
        self._last_activity = time.monotonic()
        self._agent_capabilities: dict = {"_meta": {"kiro": {"checkpoints": checkpoints}}}

    def mark_turn_active(self, session_id: str, active: bool) -> None:
        pass

    def session_activity_at(self, session_id: str) -> float | None:
        return None

    async def send_request(
        self,
        method: str,
        params: dict,
        *,
        on_reserved: Callable[[int], None] | None = None,
        **_kwargs: object,
    ) -> int:
        self._next_id += 1
        req_id = self._next_id
        if on_reserved is not None:
            on_reserved(req_id)
        self.requests.append((method, params))
        frames, result, error = self._steps.pop(0)
        for frame in frames:
            self._queue.put_nowait(frame)
        self._queue.put_nowait(JsonRpcMessage(id=req_id, result=result, error=error))
        return req_id


def _make(
    steps, queue: asyncio.Queue | None = None, **runtime_kw
) -> tuple[AcpSessionHandle, _Runtime]:
    queue = asyncio.Queue() if queue is None else queue
    runtime = _Runtime(queue, steps, **runtime_kw)
    return AcpSessionHandle(_SID, queue, runtime), runtime


def _stream(handle: AcpSessionHandle, text: str):
    return handle.prompt(text, timeout=5.0)


async def _prompt(handle: AcpSessionHandle, text: str) -> None:
    async for _event in _stream(handle, text):
        pass


async def _throttled_prompt(handle: AcpSessionHandle, text: str = "hello") -> None:
    with pytest.raises(AcpError) as raised:
        await _prompt(handle, text)
    assert raised.value.throttle is True


_REVERTED = ([], {"success": True, "affectedFiles": [], "totalFiles": 0}, None)


@pytest.mark.asyncio
async def test_rewind_sends_the_revert_verb_for_the_failed_prompt_row() -> None:
    handle, runtime = _make([([_row_assigned("row-1")], None, _THROTTLE), _REVERTED])
    await _throttled_prompt(handle)

    assert await handle.discard_unanswered_prompt() is True
    assert runtime.requests[-1] == (_REVERT, {"sessionId": _SID, "messageId": "row-1"})


@pytest.mark.asyncio
async def test_rewind_is_one_shot() -> None:
    handle, runtime = _make([([_row_assigned("row-1")], None, _THROTTLE), _REVERTED])
    await _throttled_prompt(handle)
    assert await handle.discard_unanswered_prompt() is True
    sent = len(runtime.requests)

    assert await handle.discard_unanswered_prompt() is False
    assert len(runtime.requests) == sent


_NOTICE = {"type": "text", "text": "[JOB NOTIFICATION] A background job you started has ended."}


def _owe_a_job_notice() -> None:
    """A job ended during a turn that then failed: KAS cleared its notice unread."""
    held_job_notices.note_held(_SID, "notify-job-j1", _NOTICE["text"])
    held_job_notices.note_turn_end(_SID, held_job_notices.STOP_FAILED)
    held_job_notices.note_cleared(_SID, ["notify-job-j1"])


@pytest.mark.asyncio
@pytest.mark.parametrize("rewound", [True, False], ids=["rewound", "refused"])
async def test_the_prompt_sent_again_carries_the_job_notice_the_rewind_dropped(
    rewound: bool,
) -> None:
    refused = ([], {"success": False}, None)
    handle, runtime = _make(
        [
            ([_row_assigned("row-1")], None, _THROTTLE),
            _REVERTED if rewound else refused,
            ([], {"stopReason": "end_turn"}, None),
        ],
        KasJobsFrameQueue(),
    )
    _owe_a_job_notice()
    await _throttled_prompt(handle)
    # The frame observer saw the prompt's turn start: KAS keeps the prompt.
    held_job_notices.note_turn_start(_SID, prompt=True)
    if rewound:
        assert await handle.discard_unanswered_prompt() is True
    else:
        with pytest.raises(AcpError):
            await handle.discard_unanswered_prompt()
    await _prompt(handle, "hello")

    first, _revert, again = (params for _method, params in runtime.requests)
    assert first["prompt"][0] == _NOTICE
    assert (again["prompt"][0] == _NOTICE) is rewound


@pytest.mark.asyncio
async def test_a_jobs_off_prompts_rewind_leaves_a_notice_an_earlier_prompt_sent() -> None:
    """Only a jobs queue's prompt carries a notice, so only its rewind owes one again."""
    handle, _runtime = _make([([_row_assigned("row-1")], None, _THROTTLE), _REVERTED])
    _owe_a_job_notice()
    assert held_job_notices.carry_owed(_SID) == [_NOTICE["text"]]
    held_job_notices.note_turn_start(_SID, prompt=True)
    await _throttled_prompt(handle)

    assert await handle.discard_unanswered_prompt() is True
    assert held_job_notices.carry_owed(_SID) == []


@pytest.mark.asyncio
async def test_a_refused_revert_raises() -> None:
    """The failed copy stays, which a caller must be able to tell from "no row"."""
    not_found = ([], {"success": False, "error": 'Message "row-1" not found'}, None)
    handle, _runtime = _make([([_row_assigned("row-1")], None, _THROTTLE), not_found])
    await _throttled_prompt(handle)

    with pytest.raises(AcpError, match="keeps the failed prompt"):
        await handle.discard_unanswered_prompt()


@pytest.mark.asyncio
async def test_no_rewind_while_a_background_jobs_turn_waits_to_be_read() -> None:
    """Rewound to before the prompt, the history would lose the job's turn too, which the
    engine refuses while it runs. The caller is told that the prompt stays."""
    handle, runtime = _make([([_row_assigned("row-1")], None, _THROTTLE)])
    await _throttled_prompt(handle)
    handle._agent_turn_start = _info("turn_start", turnStart=True)

    with pytest.raises(AcpError):
        await handle.discard_unanswered_prompt()
    assert [method for method, _ in runtime.requests] == [METHOD_PROMPT]


@pytest.mark.asyncio
async def test_no_rewind_once_a_later_turn_started() -> None:
    """The row belongs to the earlier turn; rewinding to it would drop the later one."""
    handle, runtime = _make(
        [
            ([_row_assigned("row-1")], None, _THROTTLE),
            ([], {"stopReason": "end_turn"}, None),
        ]
    )
    await _throttled_prompt(handle)
    await _prompt(handle, "a later turn whose row id never arrived")

    assert await handle.discard_unanswered_prompt() is False
    assert [method for method, _ in runtime.requests] == [METHOD_PROMPT, METHOD_PROMPT]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frames", "result", "error"),
    [
        ([], {"stopReason": "end_turn"}, None),
        ([_TEXT], None, _THROTTLE),
        ([_TOOL], None, _THROTTLE),
        ([_SUBAGENT], None, _THROTTLE),
        ([_SUBAGENT_TOOL], None, _THROTTLE),
    ],
    ids=[
        "answered",
        "text-then-error",
        "tool-call-then-error",
        "sub-agent-then-error",
        "sub-agent-activity-then-error",
    ],
)
async def test_no_rewind_once_the_engine_answered_the_prompt(frames, result, error) -> None:
    """A retry can fail before its own prompt goes out (a control-plane timeout).

    The handle then still holds the last turn's row and ordinal; rewinding to it would
    drop that turn's reply and restore the files its tools changed.
    """
    handle, runtime = _make([([_row_assigned("row-1"), *frames], result, error)])
    if error is None:
        await _prompt(handle, "hello")
    else:
        with pytest.raises(AcpError):
            await _prompt(handle, "hello")

    assert await handle.discard_unanswered_prompt() is False
    assert [method for method, _ in runtime.requests] == [METHOD_PROMPT]


@pytest.mark.asyncio
async def test_no_rewind_of_a_turn_its_consumer_left() -> None:
    """A turn cut before its answer reached the consumer may still be answered unseen."""
    handle, runtime = _make(
        [([_row_assigned("row-1"), _THOUGHT], {"stopReason": "end_turn"}, None)]
    )
    stream = _stream(handle, "hello")
    async for event in stream:
        assert event.kind == EVENT_THINKING_CHUNK
        break
    await stream.aclose()

    assert await handle.discard_unanswered_prompt() is False
    assert [method for method, _ in runtime.requests] == [METHOD_PROMPT]


@pytest.mark.asyncio
async def test_no_rewind_after_a_steer_landed_in_the_turn() -> None:
    """A steer sits in history after the prompt row, so a rewind would drop it too."""
    steered = [_row_assigned("row-1"), _info("steering_injected", content="also do X")]
    handle, runtime = _make([(steered, None, _THROTTLE)])
    await _throttled_prompt(handle)

    assert await handle.discard_unanswered_prompt() is False
    assert [method for method, _ in runtime.requests] == [METHOD_PROMPT]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "runtime_kw", [{"checkpoints": False}, {"acp_backend": ACP_BACKEND_KIRO}], ids=str
)
async def test_no_rewind_without_checkpoints_or_off_kas(runtime_kw: dict) -> None:
    """Off KAS no row is recorded at all, so the capability flag alone never sends.
    On KAS the recorded row stays, which raises."""
    handle, runtime = _make([([_row_assigned("row-1")], None, _THROTTLE)], **runtime_kw)
    with pytest.raises(AcpError):
        await _prompt(handle, "hello")

    if "checkpoints" in runtime_kw:
        with pytest.raises(AcpError, match="keeps the failed prompt"):
            await handle.discard_unanswered_prompt()
    else:
        assert await handle.discard_unanswered_prompt() is False
    assert [method for method, _ in runtime.requests] == [METHOD_PROMPT]


@pytest.mark.asyncio
async def test_no_rewind_when_kas_reported_no_row() -> None:
    handle, runtime = _make([([], None, _THROTTLE)])
    await _throttled_prompt(handle)

    assert await handle.discard_unanswered_prompt() is False
    assert [method for method, _ in runtime.requests] == [METHOD_PROMPT]


@pytest.mark.asyncio
async def test_providers_forward_the_rewind_and_default_to_false() -> None:
    """The session provider forwards to its handle; a client without one answers False."""
    session_provider = AcpSessionProvider.__new__(AcpSessionProvider)
    session_provider._handle = MagicMock()
    session_provider._handle.discard_unanswered_prompt = AsyncMock(return_value=True)
    assert await session_provider.discard_unanswered_prompt() is True

    provider = AcpProvider.__new__(AcpProvider)
    provider._client = session_provider
    assert await provider.discard_unanswered_prompt() is True
    provider._client = object()
    assert await provider.discard_unanswered_prompt() is False
