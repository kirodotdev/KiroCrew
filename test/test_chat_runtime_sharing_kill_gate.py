"""With the runtime fabric on, a shared chat's lease is on the table the kill gate asks.

The kill gate (``runtime_ownership.authorize_runtime_kill``) counts leases on
``runtime_ownership.table()``. A placement that took its lease on any other table
would leave its process killable while a chat runs on it. Each check asks
``runtime_ownership.table()`` at the call, never the module constant, so it holds
whichever object the table is.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_runtime_sharing_helpers import confirming, make_placement
from test_chat_runtime_sharing import spawner
from test_chat_runtime_sharing_cleanup import _PlacedRuntime

from kiro_crew import runtime_ownership
from kiro_crew.providers import chat_share_fabric

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_OK = ("gen-1", "acct-A", "auto", False, True)


def _placement(session_key: str):
    p = make_placement(session_key=session_key)
    p._read_confirmation = confirming(_OK)
    return p


def _may_kill(rt) -> bool:
    return runtime_ownership.authorize_runtime_kill(rt, reason="test", caller="test")


def test_a_founded_and_a_joined_chat_hold_their_leases_on_the_table_the_gate_asks():
    rt = _PlacedRuntime(pid=48_211)
    spawn = spawner(rt)

    async def scenario():
        first = _placement("dashboard:chat-1-1790000000")
        second = _placement("dashboard:chat-2-1790000000")
        assert isinstance(first, chat_share_fabric.ChatSharePlacement)
        try:
            assert await first.place(spawn) is rt
            assert runtime_ownership.table().leases_on_pid(rt.pid) == 1
            assert _may_kill(rt) is False

            assert await second.place(spawn) is rt  # joins: one process
            assert second.joined is True
            assert runtime_ownership.table().leases_on_pid(rt.pid) == 2

            await chat_share_fabric._settle_release(first.lease)
            assert runtime_ownership.table().leases_on_pid(rt.pid) == 1
            assert _may_kill(rt) is False  # the joiner still holds it
        finally:
            await chat_share_fabric._settle_release(second.lease)
        assert runtime_ownership.table().leases_on_pid(rt.pid) == 0
        assert _may_kill(rt) is True

    asyncio.run(scenario())
