"""A request that lands as the quiet poll of a KAS turn times out is read by that turn.

On a ``requests_only`` queue (the runtime fabric on, KAS, jobs off) a turn a request
opened ends at an empty poll (``DispatchFabric.quiet_end``). The poll's timeout is
raised one loop step after the timer fires, so a request the reader queues in that
step must keep the turn open: nothing else hands it to a turn.
"""

from __future__ import annotations

import asyncio
import types

import pytest
from acp_runtime_helpers import _make_runtime
from test_kas_workflow_step_routing import PARENT, _step_permission

from kiro_crew.acp import session_handle_dispatch
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.session_handle_agent_turns import frame_queue_for, new_session_queue
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    JsonRpcMessage,
)

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _request(request_id: int) -> JsonRpcMessage:
    frame = _step_permission(request_id)
    frame["params"]["sessionId"] = PARENT
    return JsonRpcMessage.from_dict(frame)


@pytest.mark.asyncio
async def test_a_request_landing_as_the_quiet_poll_times_out_is_read_in_the_same_turn(monkeypatch):
    rt, _reader, _proc = _make_runtime()
    rt._acp_backend = ACP_BACKEND_KAS
    queue = new_session_queue(rt, False, frame_queue_for(False, False))
    rt._session_queues[PARENT] = queue
    handle = AcpSessionHandle(PARENT, queue, rt)
    calls: list[str] = []
    assert handle.watch_agent_turns(lambda: calls.append("turn")) is True

    real_wait_for = asyncio.wait_for
    polls = {"n": 0}

    async def wait_for(coro, timeout=None):
        polls["n"] += 1
        if polls["n"] == 2:  # the quiet poll: request 62 lands as it times out
            coro.close()
            queue.put_nowait(_request(62))
            raise asyncio.TimeoutError
        return await real_wait_for(coro, timeout)

    proxy = types.SimpleNamespace(
        **{name: getattr(asyncio, name) for name in dir(asyncio) if not name.startswith("__")}
    )
    proxy.wait_for = wait_for
    monkeypatch.setattr(session_handle_dispatch, "asyncio", proxy)

    queue.put_nowait(_request(61))
    await asyncio.sleep(0)
    assert calls == ["turn"]
    shown: list[tuple[str, object]] = []
    async for event in handle.stream_unsolicited(timeout=10):
        shown.append((event.kind, getattr(event, "request_id", None)))
    assert shown[0] == (EVENT_PERMISSION_REQUEST, 61)
    # The turn reads 62 too, and ends only once the queue is empty.
    assert (EVENT_PERMISSION_REQUEST, 62) in shown
    assert shown[-1][0] == EVENT_COMPLETE
    assert queue.qsize() == 0
