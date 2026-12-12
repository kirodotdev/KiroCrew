"""On one shared process an approval request reaches only the session it names.

A pending approval lives on the session handle that received the request, so a
request must never be put on a co-tenant's queue: the co-tenant's card, its
trust grants or its approval mode would then answer another session's call. A
request naming no registered session is answered with a reject on the spot and
reaches no session at all.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from acp_runtime_helpers import (
    _bounded,
    _feed,
    _make_runtime,
    _next,
    _register,
    _start_reader,
    _stop_reader,
)

from kiro_crew.acp.types import METHOD_REQUEST_PERMISSION

A, B = "sess-a", "sess-b"
_OPTIONS = [
    {"optionId": "allow_once", "kind": "allow_once", "name": "Allow"},
    {"optionId": "reject_once", "kind": "reject_once", "name": "Reject"},
]


def _request(rid: int, session_id: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "method": METHOD_REQUEST_PERMISSION,
        "params": {
            "sessionId": session_id,
            "toolCall": {"toolCallId": f"call-{rid}", "title": "rm -rf build"},
            "options": _OPTIONS,
        },
    }


@pytest.mark.asyncio
async def test_a_request_reaches_only_the_session_it_names():
    rt, reader, proc = _make_runtime()
    queues = _register(rt, A, B)
    reader_task = await _start_reader(rt)
    try:
        _feed(reader, _request(7, B))
        got = await _next(queues[B], what="B's own approval request")
        _feed(reader, _request(8, A))
        got_a = await _next(queues[A], what="A's own approval request")
    finally:
        await _stop_reader(reader_task)
    assert got.id == 7 and got.params["sessionId"] == B
    assert got_a.id == 8 and got_a.params["sessionId"] == A
    assert queues[A].empty() and queues[B].empty()


@pytest.mark.asyncio
async def test_a_request_for_no_registered_session_is_rejected_and_shown_to_nobody():
    rt, reader, proc = _make_runtime()
    queues = _register(rt, A, B)
    answered: list[dict] = []
    proc.stdin.write.side_effect = lambda raw: answered.append(json.loads(raw))
    reader_task = await _start_reader(rt)
    try:
        _feed(reader, _request(9, "sess-gone"))
        # A frame for B after it: once B has it, the reader has handled the first.
        _feed(reader, _request(10, B))
        await _next(queues[B], what="B's request after the stray one")
        await _bounded(asyncio.gather(*rt._answer_tasks), what="the stray request's reject")
    finally:
        await _stop_reader(reader_task)
    assert queues[A].empty() and queues[B].empty()
    [reply] = [frame for frame in answered if frame.get("id") == 9]
    assert reply["result"]["outcome"]["optionId"] == "reject_once"
