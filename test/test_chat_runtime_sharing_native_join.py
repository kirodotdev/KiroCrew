"""A KAS chat whose agent starts native sub-agents joins a shared process on an engine that routes them.

The admission (``_refuses_native_subagents``) lets such a chat share on KAS from
0.66.117, and the placement re-reads the spec after its acquisition. That re-read
must apply the same rule: read raw, it sent every such chat to a process of its own
under a key nothing matches, so two chats of one person never shared (seen on a
test host).
"""

from __future__ import annotations

import asyncio

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider, confirming, make_placement

import kiro_crew.runtime_ownership as ro
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.providers import chat_share, chat_share_fabric
from kiro_crew.testing.ids import UNALLOCATABLE_PID

#: The head's sharing rules are the runtime fabric's; main's preview answer is
#: pinned by main's own copy of these tests (Guard 3).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Runtime:
    def __init__(self, offset: int) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def _fresh_table():
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()


def _place_two(monkeypatch, *, engine_ready: bool) -> list[object]:
    monkeypatch.setattr(chat_share, "agent_spawns_native_subagents", lambda w, a, b="": True)
    monkeypatch.setattr(chat_share_fabric, "agent_spawns_native_subagents", lambda w, a, b="": True)
    monkeypatch.setattr(chat_share, "kas_chat_sharing_ready", lambda pin="", floor=(): engine_ready)
    monkeypatch.setattr(
        chat_share_fabric, "kas_chat_sharing_ready", lambda pin="", floor=(): engine_ready
    )
    monkeypatch.setattr(chat_share, "agent_pins_tool_surface", lambda w, a, t: False)
    monkeypatch.setattr(chat_share_fabric, "agent_pins_tool_surface", lambda w, a, t: False)
    runtimes = iter([_Runtime(n) for n in range(1, 9)])

    async def spawn():
        return next(runtimes)

    async def scenario() -> list[object]:
        placed = []
        for n in (1, 2):
            p = make_placement(
                provider=_PlacementProvider(backend=ACP_BACKEND_KAS),
                agent="native-sub",
                session_key=f"dashboard:chat-{n}-1790000000",
            )
            p._read_confirmation = confirming(("gen-1", "acct-A", "auto", False, True))
            placed.append(await p.place(spawn))
        return placed

    return asyncio.run(scenario())


def test_two_chats_of_a_native_subagent_agent_share_on_an_engine_that_routes_them(monkeypatch):
    first, second = _place_two(monkeypatch, engine_ready=True)
    assert second is first


def test_an_older_engine_still_keeps_one_process_per_such_chat(monkeypatch):
    first, second = _place_two(monkeypatch, engine_ready=False)
    assert second is not first
