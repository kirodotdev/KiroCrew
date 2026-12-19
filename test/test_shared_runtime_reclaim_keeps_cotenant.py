"""Taking one session off a shared process leaves a co-tenant's running turn alone.

Hibernation and the idle sweep evict a session (``session/close``), an RSS reset
or a sub-agent's end removes one (``session/close`` on KAS, keeping the record),
and none of them may reach another session on the same process: the request
names only the leaving session, the process is not signalled, and the co-tenant
whose turn is running still receives its frames.
"""

from __future__ import annotations

import pytest
from acp_runtime_helpers import _feed, _make_runtime, _next, _register, _start_reader, _stop_reader

from kiro_crew.acp.types import METHOD_SESSION_CLOSE

A, B = "sess-a", "sess-b"


@pytest.mark.asyncio
@pytest.mark.parametrize("verb", ["evict_session", "terminate_session"])
async def test_removing_one_session_leaves_the_running_co_tenant_alone(verb):
    rt, reader, proc = _make_runtime()
    queues = _register(rt, A, B)
    rt.mark_turn_active(B, True)
    sent: list[tuple[str, dict]] = []

    async def send(method, params, timeout=0.0, **_kw):
        sent.append((method, dict(params)))
        return {}

    rt._send_and_await = send
    reader_task = await _start_reader(rt)
    try:
        await getattr(rt, verb)(A)
        _feed(
            reader,
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": B, "update": {"sessionUpdate": "agent_message_chunk"}},
            },
        )
        frame = await _next(queues[B], what="the co-tenant's frame after the removal")
    finally:
        await _stop_reader(reader_task)

    assert [params.get("sessionId") for _m, params in sent] == [A]
    if verb == "evict_session":
        assert sent[0][0] == METHOD_SESSION_CLOSE
    assert frame.params["sessionId"] == B
    assert B in rt._session_queues and A not in rt._session_queues
    assert B in rt._turn_active_sessions
    assert not rt._dead
    proc.kill.assert_not_called()
    proc.terminate.assert_not_called()
    proc.send_signal.assert_not_called()
    assert queues[B].empty()
