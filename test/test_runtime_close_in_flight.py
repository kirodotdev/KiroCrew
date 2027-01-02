"""A ``session/close`` on the wire is a session leaving, not one left resident.

64 sub-agents leaving one KAS process at once queued their closes behind each
other; while a close waited, the session was listed unconfirmed, and every
sub-agent starting meanwhile took a process of its own. The close is marked in
flight while it waits, the sharing gate reads only teardowns that ENDED
unanswered (``settled_unconfirmed_teardowns``), and the close waits out the queue.
"""

import pytest
from acp_runtime_helpers import _make_runtime

from kiro_crew.acp.runtime_session_registry import (
    _CLOSE_TIMEOUT,
    _TERMINATE_TIMEOUT,
    settled_unconfirmed_teardowns,
)


@pytest.mark.asyncio
async def test_a_close_waiting_for_its_answer_is_not_a_settled_unconfirmed_one(runtime_fabric_on):
    rt, _reader, _proc = _make_runtime()
    seen: dict = {}

    async def send(method, params, timeout=0.0, **_kw):
        seen["timeout"] = timeout
        seen["while_waiting"] = settled_unconfirmed_teardowns(rt)
        seen["listed"] = set(rt._unconfirmed_teardowns)
        return {}

    rt._send_and_await = send
    assert await rt.evict_session("sess-1") is True
    assert seen["listed"] == {"sess-1"}, "listed before it is sent, as before"
    assert seen["while_waiting"] == frozenset()
    assert seen["timeout"] == _CLOSE_TIMEOUT > _TERMINATE_TIMEOUT
    assert settled_unconfirmed_teardowns(rt) == frozenset()


@pytest.mark.asyncio
async def test_a_close_that_timed_out_stays_unconfirmed():
    import asyncio

    rt, _reader, _proc = _make_runtime()

    async def send(method, params, timeout=0.0, **_kw):
        raise asyncio.TimeoutError()

    rt._send_and_await = send
    assert await rt.evict_session("sess-1") is False
    assert settled_unconfirmed_teardowns(rt) == frozenset({"sess-1"})
