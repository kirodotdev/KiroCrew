"""Which cgroup slice a chat's engine starts in under Shared Crew's fair admission.

Fair admission runs each admitted turn inside its person's slice. An engine several
chats may join starts in the gateway's instance slice instead, whoever opens it first:
one person's ``MemoryMax`` must not end the turns of everyone else on the engine. An
engine nobody can join stays in its person's slice, as on main.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from chat_runtime_sharing_helpers import PlacementGateway, StandInEngine

import kiro_crew.runtime_ownership as ro
from kiro_crew.shared_crew import containment

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

OWNER_CHAT, MATE_CHAT = "dashboard:chat-1-1790000001", "dashboard:chat-2-1790000002"
OWNER, MATE = "p_owner", "p_teammate"

#: ``containment.scope_parent_slice``'s answer for the instance slice.
INSTANCE = None


class _Gateway(PlacementGateway):
    """Records the slice each engine's scope would join, read where the spawn reads it."""

    def __init__(self) -> None:
        super().__init__()
        self.slices: list[str | None] = []

    async def _spawn(self) -> StandInEngine:
        # The launch reads the slice on a worker thread (``launch_fabric.scope_argv``).
        self.slices.append(await asyncio.to_thread(containment.scope_parent_slice))
        return await super()._spawn()


@pytest.fixture(autouse=True)
def fair_admission():
    """Every person's slice is applied, as the admission service leaves it before a turn."""
    containment.install_slice_manager(SimpleNamespace(is_ready=lambda name: True))
    ro._reset_for_tests()
    yield
    ro._reset_for_tests()
    containment.install_slice_manager(None)


def test_a_shared_engine_starts_in_the_instance_slice_whoever_opens_it():
    async def scenario():
        gateway = _Gateway()
        with containment.principal_scope(OWNER):
            _, engine = await gateway.start(OWNER_CHAT)
            assert containment.scope_parent_slice() == containment.principal_slice_name(OWNER)
        with containment.principal_scope(MATE):
            share, joined = await gateway.start(MATE_CHAT)
        assert joined is engine and share.joined
        assert gateway.slices == [INSTANCE]

    asyncio.run(scenario())


def test_an_engine_nobody_can_join_starts_in_its_persons_slice():
    async def scenario():
        gateway = _Gateway()
        with containment.principal_scope(OWNER):
            share, _ = await gateway.start(OWNER_CHAT)
        with containment.principal_scope(MATE):
            await share._place_alone(gateway._spawn, "a keyed input kept moving")
        assert gateway.slices == [INSTANCE, containment.principal_slice_name(MATE)]

    asyncio.run(scenario())
