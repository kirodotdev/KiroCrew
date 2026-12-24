"""A virtual session that closes while a request's write is failing reports no unread future.

``_VirtualSession.close`` fails every waiter, so a request whose write then raises leaves
its own future failed. The request reads that failure before dropping the entry, so
asyncio never reports "Future exception was never retrieved" for it.
"""

from __future__ import annotations

import asyncio
import gc
from typing import Any

import pytest

from kiro_crew.mcp_gateway import http_front


def test_a_session_closed_during_a_failing_write_leaves_no_unread_future() -> None:
    reported: list[dict[str, Any]] = []

    async def scenario() -> None:
        asyncio.get_running_loop().set_exception_handler(lambda _loop, ctx: reported.append(ctx))
        session = http_front._VirtualSession(http_front._Grant(None, 1, None, "", {}), "fetch")

        async def write(_msg: dict[str, Any], asker: Any = None) -> None:
            session.close()
            raise OSError("the stub connection is gone")

        session._write = write  # type: ignore[method-assign]
        with pytest.raises(OSError):
            await session.request({"jsonrpc": "2.0", "id": 7, "method": "tools/list"})
        assert session.waiters == {}
        gc.collect()

    asyncio.run(scenario())
    gc.collect()
    assert [ctx.get("message") for ctx in reported] == []
