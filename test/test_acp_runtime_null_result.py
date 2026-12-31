"""A success response whose ``result`` is null, on the shared ``AcpRuntime``.

JSON-RPC 2.0 lets a method answer ``"result": null``. The reader takes it as the
response it is: it resolves the request it answers, or reaches the one session
that sent it, and no other session sees it. A frame with neither a ``result``
member nor an error is no response, so it leaves the request to its answer.
"""

import asyncio

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _stub_sel_for_permission_tests  # noqa: F401
from acp_runtime_helpers import _feed, _make_runtime, _next, _register, _start_reader, _stop_reader

from kiro_crew.acp.types import METHOD_SESSION_UPDATE
from kiro_crew.testing.wait import await_until


def _feed_marker(reader: asyncio.StreamReader, session_id: str) -> None:
    """A frame routed to *session_id*, fed after the frame under test.

    The reader handles frames in order, so once this marker reaches the session,
    the frame before it has been handled too.
    """
    _feed(reader, {"method": METHOD_SESSION_UPDATE, "params": {"sessionId": session_id}})


@pytest.mark.asyncio
async def test_a_null_result_resolves_its_awaited_request_and_reaches_no_session():
    rt, reader, _ = _make_runtime()
    queues = _register(rt, "sA", "sB")
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    rt._pending_requests[77] = future
    task = await _start_reader(rt)
    try:
        _feed(reader, {"jsonrpc": "2.0", "id": 77, "result": None})
        _feed_marker(reader, "sA")
        _feed_marker(reader, "sB")
        for session_id in ("sA", "sB"):
            first = await _next(queues[session_id])
            assert first.method == METHOD_SESSION_UPDATE, f"{session_id} was handed {first}"
        assert future.done(), "the null result left its request pending"
        assert future.result() == {}
        assert 77 not in rt._pending_requests
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_a_null_result_reaches_only_the_session_whose_request_it_answers():
    rt, reader, _ = _make_runtime()
    queues = _register(rt, "sA", "sB")
    rt._routed_requests[11] = "sA"
    task = await _start_reader(rt)
    try:
        _feed(reader, {"jsonrpc": "2.0", "id": 11, "result": None})
        _feed_marker(reader, "sB")
        reply = await _next(queues["sA"])
        assert reply.is_response_for(11)
        assert reply.fanout_no_owner is False
        first = await _next(queues["sB"])
        assert first.method == METHOD_SESSION_UPDATE, f"sB was handed {first}"
        assert 11 not in rt._routed_requests
    finally:
        await _stop_reader(task)


@pytest.mark.asyncio
async def test_a_frame_with_neither_a_result_nor_an_error_leaves_its_request_to_its_answer():
    rt, reader, _ = _make_runtime()
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    rt._pending_requests[77] = future
    task = await _start_reader(rt)
    try:
        _feed(reader, {"jsonrpc": "2.0", "id": 77})
        _feed(reader, {"jsonrpc": "2.0", "id": 77, "result": {"sessionId": "s1"}})
        answer = await await_until(future, what="the answer to request 77")
        assert answer == {"sessionId": "s1"}
    finally:
        await _stop_reader(task)
