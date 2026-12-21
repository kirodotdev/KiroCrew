"""The Bots on ONE KAS process stay apart per session.

A KAS key does not split the pool's Bots (``trust_scope_for``), so what
keeps Bot A out of Bot B's memory, tools and approvals is per session:

* each session's stub array carries its own token, published for its own session
  key, so its memory stub and App tools resolve as that session (and so its Bot);
* a permission request carries B's ``sessionId`` and reaches only B's queue, so
  the approval card is B's alone.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from acp_runtime_helpers import _feed, _make_runtime, _next, _register, _start_reader, _stop_reader

from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp.chat_runtime_sharing_fabric import POOL_PRINCIPAL, trust_scope_for
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS

BOT_A = "dashboard:member:alpha:chat-1-1790000000"
BOT_B = "dashboard:member:beta:chat-2-1790000000"
#: The principal of a session placed on a process of its own (its spec generation).
ALONE = "gen-alone-1"


def test_the_pools_bots_share_a_kas_scope_and_never_a_process_placed_alone():
    assert trust_scope_for(ACP_BACKEND_KAS, POOL_PRINCIPAL, ("alpha", "a")) == trust_scope_for(
        ACP_BACKEND_KAS, POOL_PRINCIPAL, ("beta", "b")
    )
    assert trust_scope_for(ACP_BACKEND_KAS, POOL_PRINCIPAL, ("alpha", "a")) != trust_scope_for(
        ACP_BACKEND_KAS, ALONE, ("alpha", "a")
    )
    # A harness that confirms member projections per process keeps them apart.
    assert trust_scope_for(ACP_BACKEND_CLAUDE, POOL_PRINCIPAL, ("alpha", "a")) != trust_scope_for(
        ACP_BACKEND_CLAUDE, POOL_PRINCIPAL, ("beta", "b")
    )


@pytest.mark.asyncio
async def test_each_bot_session_on_one_process_gets_its_own_stub_token():
    rt, _reader, _ = _make_runtime()
    published: list[tuple[str, str]] = []
    stub = [{"name": "kirocrew-memory", "command": "stub", "args": [], "env": []}]
    with (
        patch.object(
            acp_runtime,
            "publish_session_token",
            side_effect=lambda token, key: published.append((token, key)),
        ),
        patch.object(acp_runtime, "send_claim", AsyncMock(return_value=True)),
    ):
        a_entries, a_token = await rt._own_stub_session(stub, BOT_A)
        b_entries, b_token = await rt._own_stub_session(stub, BOT_B)
    assert a_token and b_token and a_token != b_token
    assert published == [(a_token, BOT_A), (b_token, BOT_B)]
    # B's array never names A's token, and A's never names B's.
    assert a_token not in repr(b_entries) and b_token not in repr(a_entries)


@pytest.mark.asyncio
async def test_bot_b_s_approval_reaches_only_bot_b_s_session():
    rt, reader, _ = _make_runtime()
    q = _register(rt, "sA", "sB")
    task = await _start_reader(rt)
    try:
        _feed(
            reader,
            {
                "jsonrpc": "2.0",
                "id": 77,
                "method": "session/request_permission",
                "params": {"sessionId": "sB", "options": [], "toolCall": {"title": "t"}},
            },
        )
        msg = await _next(q["sB"], what="B's permission request")
        assert msg.id == 77
        assert q["sA"].empty()
    finally:
        await _stop_reader(task)
