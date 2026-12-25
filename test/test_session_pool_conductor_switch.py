"""A New chat switched to the conductor before its first message, with the warm pool on.

The Sessions New menu's conductor row (and a ``?new=1&conductor=1`` link) creates a
plain chat and then switches it to the conductor template. On the session layer
that is a claim of a pooled default-agent process by the chat's prewarm, a reset
by the agent switch, then a start on the conductor. The pool prewarms the default
agent only, so the conductor starts cold, and the claim refills the pool to its
size: the pool is left neither short nor holding a conductor process.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import MagicMock

import pytest
from session_pool_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolate_config_dir,
    _make_manager,
    _make_provider,
)

from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.wait import await_until


def _pooled() -> MagicMock:
    p = _make_provider()
    p.__class__ = AcpProvider
    p.client = MagicMock()
    p.client.resumed = False
    p.client._session_id = "pooled-sid"
    return p


@pytest.mark.asyncio
async def test_a_chat_switched_to_the_conductor_starts_it_cold_and_the_pool_refills():
    mgr, factory = _make_manager(pool_size=1, pool_agent="kirocrew")
    built: list[MagicMock] = []
    factory.side_effect = lambda *a, **kw: built.append(_make_provider()) or built[-1]
    pooled = _pooled()
    mgr._warm_pool.put_nowait((pooled, time.monotonic()))
    key = "dashboard:chat-new-1"
    try:
        # The create's prewarm runs on the default agent and claims the pooled process.
        provider, is_new, _ = await mgr.get_or_create(key, agent="kirocrew")
        mgr.release(key)
        assert provider is pooled and is_new

        # The claim refills the pool to its size, with a default-agent process: the
        # only process the factory has built so far.
        await await_until(asyncio.gather(*list(mgr._background_tasks)), what="pool refill")
        assert mgr._warm_pool.qsize() == 1
        assert factory.call_count == 1
        assert factory.call_args.kwargs.get("agent") == "kirocrew"

        # The switch to the conductor resets the session it claimed.
        assert await mgr.reset(key)
        pooled.shutdown.assert_awaited()

        # The conductor never takes the refilled default-agent process: it starts cold.
        refilled = built[0]
        conductor, is_new, _ = await mgr.get_or_create(key, agent="kirocrew-conductor")
        mgr.release(key)
        assert is_new
        assert factory.call_count == 2
        assert factory.call_args.kwargs.get("agent") == "kirocrew-conductor"
        assert conductor is built[1] and conductor is not refilled
        # The pool still holds the one default-agent process, and nothing else.
        assert mgr._warm_pool.qsize() == 1
        assert mgr._warm_pool.get_nowait()[0] is refilled
    finally:
        await mgr.close_all()
