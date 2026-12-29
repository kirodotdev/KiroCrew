"""``/compact`` on KAS leaves a background job's turn to the reader that turn needs.

``_kiro/session/compact`` starts no turn, and KAS refuses it at once while a turn runs,
the one it started for a job that ended included. The request's reader took that turn's
first frames for its own and stopped at the refusal, so nobody read the rest: a
permission request in it was never shown and the job's next step never happened.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from test_kas_background_jobs import _collect, _feed, _notification, _session, _stop
from test_kas_background_jobs_check_in import _permission
from test_kas_job_wake_frames_between import _START, _end, _info

from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.acp.types import (
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    METHOD_KAS_SESSION_COMPACT,
)
from kiro_crew.testing.wait import async_wait_until, await_until

_JOB_TURN = (_notification(), _START, _permission(9, "call-1"))


def _compact_id(proc: Any) -> int | None:
    """The id of the compaction request the handle wrote, once it did."""
    for call in proc.stdin.write.call_args_list:
        sent = json.loads(call.args[0].decode())
        if sent.get("method") == METHOD_KAS_SESSION_COMPACT:
            return sent["id"]
    return None


def _answered(proc: Any, request_id: int) -> bool:
    """Whether the handle wrote an answer to the engine's request *request_id*."""
    sent = [json.loads(call.args[0].decode()) for call in proc.stdin.write.call_args_list]
    return any(row.get("id") == request_id and "method" not in row for row in sent)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before the request", "during it"])
@pytest.mark.parametrize("compacted", [False, True], ids=["refused", "compacted"])
async def test_a_jobs_ask_reaches_the_chat_after_a_compact(when: str, compacted: bool):
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    methods = {"extensionMethods": [METHOD_KAS_SESSION_COMPACT]}
    rt._agent_capabilities = {"_meta": {"kiro": methods}}
    calls: list[str] = []
    compacting: asyncio.Task | None = None
    try:
        handle.watch_agent_turns(lambda: calls.append("turn"))
        if when == "before the request":
            for frame in _JOB_TURN:
                _feed(reader, frame)
            await async_wait_until(handle.agent_turn_pending, describe=lambda: "the job's turn")
            # The chat had not started its reader yet when the person sent /compact.
            await async_wait_until(lambda: calls == ["turn"], describe=lambda: "the hand-off")
            calls.clear()
        compacting = asyncio.ensure_future(_collect(handle.prompt("/compact", timeout=10.0)))
        await async_wait_until(lambda: _compact_id(proc) is not None, describe=lambda: "the ask")
        if when == "during it":
            for frame in _JOB_TURN:
                _feed(reader, frame)
        if compacted:
            _feed(reader, _info("summarization_completed", summary="short"))
        _feed(reader, {"id": _compact_id(proc), "result": {"success": compacted}})
        shown = await await_until(compacting, what="the compaction's end")

        statuses = [e.text for e in shown if e.kind == EVENT_COMPACTION_STATUS]
        assert statuses == ["completed" if compacted else "failed"]
        assert not any(e.kind == EVENT_PERMISSION_REQUEST for e in shown)
        # The job's turn is handed to the chat, whole, and nobody answered its ask.
        await async_wait_until(lambda: calls == ["turn"], describe=lambda: "the hand-off")
        assert handle.agent_turn_pending() is True
        assert _answered(proc, 9) is False
        stream = handle.stream_unsolicited()
        async for event in stream:
            if event.kind == EVENT_PERMISSION_REQUEST:
                break
        else:
            pytest.fail("the job's turn ended with no ask shown")
        _feed(reader, _end())
        assert (await _collect(stream))[-1].kind == EVENT_COMPLETE
        assert handle.agent_turn_pending() is False
    finally:
        if compacting is not None:
            compacting.cancel()
        await _stop(task)


@pytest.mark.asyncio
async def test_a_job_turn_that_ended_during_the_compact_is_read_to_its_end():
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    rt._agent_capabilities = {"_meta": {"kiro": {"extensionMethods": [METHOD_KAS_SESSION_COMPACT]}}}
    calls: list[str] = []
    try:
        handle.watch_agent_turns(lambda: calls.append("turn"))
        compacting = asyncio.ensure_future(_collect(handle.prompt("/compact", timeout=10.0)))
        await async_wait_until(lambda: _compact_id(proc) is not None, describe=lambda: "the ask")
        for frame in (_notification(), _START, _end()):
            _feed(reader, frame)
        _feed(reader, {"id": _compact_id(proc), "result": {"success": False}})
        await await_until(compacting, what="the compaction's end")

        await async_wait_until(lambda: calls == ["turn"], describe=lambda: "the hand-off")
        events = await await_until(
            asyncio.ensure_future(_collect(handle.stream_unsolicited())), what="the job's turn"
        )
        assert [e.kind for e in events][-1] == EVENT_COMPLETE
        assert handle.agent_turn_pending() is False
        assert handle._queue.empty()
    finally:
        await _stop(task)
