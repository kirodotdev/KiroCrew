"""Which cgroup slice a chat's engine starts in under Shared Crew's fair admission.

Fair admission runs each admitted turn inside its person's slice. An engine several
chats may join starts in the gateway's instance slice instead, whoever opens it first:
one person's ``MemoryMax`` must not end the turns of everyone else on the engine. An
engine nobody can join stays in its person's slice, as on main.

``dashboard.shared_crew.hard_limits`` promises every turn its person's slice, so with it on
no chat shares an engine: each start gets main's engine, slice and limits.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from chat_runtime_sharing_helpers import (
    PlacementGateway,
    SessionPlacementProvider,
    StandInEngine,
)

import kiro_crew.runtime_ownership as ro
from kiro_crew import fabric_session_verdict, limits_off, turn_class, worker_mcp_selection
from kiro_crew.acp import chat_runtime_sharing as main_sharing
from kiro_crew.acp import chat_runtime_sharing_fabric, launch_fabric
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk import chat_runtime_sharing
from kiro_crew.config import live, sections
from kiro_crew.config.sections_shared_crew import SharedCrewConfig
from kiro_crew.mcp_gateway import host_budget
from kiro_crew.providers import chat_share_fabric
from kiro_crew.shared_crew import containment, preview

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


# -- hard limits --------------------------------------------------------------------


class _Config:
    """``dashboard.shared_crew`` as stored: read fresh by a start, adopted by the loop."""

    def __init__(self) -> None:
        self.hard_limits = False
        self.per_process = 10

    def section(self) -> SharedCrewConfig:
        return SharedCrewConfig(admission_enabled=True, hard_limits=self.hard_limits)

    def adopted(self):
        return SimpleNamespace(
            agent=SimpleNamespace(
                acp_backend=ACP_BACKEND_KAS, chat_runtime_sharing_max_sessions=self.per_process
            ),
            dashboard=SimpleNamespace(feature_previews={}, shared_crew=self.section()),
        )


@pytest.fixture
def config(monkeypatch):
    stored = _Config()
    monkeypatch.setenv(preview.PREVIEW_ENV, "1")
    monkeypatch.setattr(sections, "load_shared_crew_config", stored.section)
    monkeypatch.setattr(live, "adopted", stored.adopted)
    return stored


class _Host:
    async def _to_thread_guarding_sandbox(self, fn, *args):
        return await asyncio.to_thread(fn, *args)


def test_hard_limits_turn_never_starts_in_instance_slice(config):
    config.hard_limits = True
    launched = []

    def read_launch(argv):
        launched.append(
            (containment.scope_parent_slice(), limits_off.lifted(limits_off.HOST_MEMORY))
        )
        return argv

    async def scenario():
        gateway = _Gateway()
        for person, chat in ((OWNER, OWNER_CHAT), (MATE, MATE_CHAT)):
            provider, host = SessionPlacementProvider(chat), _Host()
            with containment.principal_scope(person):
                assert await gateway.resolve(provider) is None, "no shared engine"
                chat_share_fabric.carry_refusal(provider, host)
                await launch_fabric.scope_argv(host, ACP_BACKEND_KAS, read_launch, ["kas"])
        gateway.refused.assert_called_with("shared_crew_hard_limits", backend=ACP_BACKEND_KAS)

    asyncio.run(scenario())
    assert launched == [(containment.principal_slice_name(p), False) for p in (OWNER, MATE)]


def test_hard_limits_turned_on_during_a_placement_leave_the_shared_engine(config, monkeypatch):
    monkeypatch.setattr(chat_share_fabric, "_READING_HOLDS_SECS", 0)  # it was held for longer

    async def scenario():
        gateway = _Gateway()
        _, pool = await gateway.start(OWNER_CHAT)
        share = await gateway.resolve(SessionPlacementProvider(MATE_CHAT))
        assert share is not None
        config.hard_limits = True
        with containment.principal_scope(MATE):
            engine = await gateway.place(share)
        assert engine is not pool and not share.joined
        assert gateway.slices == [INSTANCE, containment.principal_slice_name(MATE)]

    asyncio.run(scenario())


@pytest.mark.parametrize("hard", [False, True])
def test_a_hard_limits_gateway_keeps_mains_limits_and_prices(config, monkeypatch, hard):
    """Every chat has an engine of its own there, which is what main's limits are for."""
    config.hard_limits = hard
    # The names agent_sdk.chat_runtime_sharing_fabric reads from their owner are patched on the
    # owner: undoing a patch on that module would leave the name set there.
    monkeypatch.setattr(chat_runtime_sharing_fabric, "last_kas_ready", lambda pin="": True)
    monkeypatch.setattr(live, "snapshot", config.adopted)
    monkeypatch.setattr(chat_runtime_sharing, "chat_runtime_sharing_enabled", lambda cfg: True)
    monkeypatch.setattr(
        main_sharing, "chat_runtime_sharing_harness_enabled", lambda cfg, backend: True
    )
    assert limits_off.shares_processes() is not hard
    for name in limits_off.OFF_BY_DEFAULT:
        assert limits_off.lifted(name) is not hard, name
    assert turn_class.own_scope(OWNER_CHAT, ACP_BACKEND_KAS) is hard
    monkeypatch.setattr(chat_runtime_sharing_fabric, "KAS_PER_SESSION_FIELDS", {"work_dir"})
    assert worker_mcp_selection.engine_shares_now() is not hard


@pytest.mark.parametrize(("per_process", "shares"), [(1, False), (2, True), (0, True)])
def test_a_cap_of_one_session_per_process_keeps_mains_limits(
    config, monkeypatch, per_process, shares
):
    """Each chat then has an engine of its own, as with sharing switched off."""
    config.per_process = per_process
    monkeypatch.setattr(chat_runtime_sharing_fabric, "last_kas_ready", lambda pin="": True)
    monkeypatch.setattr(chat_runtime_sharing, "chat_runtime_sharing_enabled", lambda cfg: True)
    monkeypatch.setattr(
        main_sharing, "chat_runtime_sharing_harness_enabled", lambda cfg, backend: True
    )
    assert limits_off.shares_processes() is shares
    assert limits_off.lifted(limits_off.HOST_MEMORY) is shares
    procs = host_budget.resolve_limits(
        max_procs=0, max_rss_mb=0, max_fds=0, memory_mb=4096, max_backends=4
    ).max_procs
    assert (procs == 0) is shares


def test_a_stored_hard_limits_means_nothing_with_shared_crew_off(monkeypatch):
    monkeypatch.delenv(preview.PREVIEW_ENV, raising=False)
    monkeypatch.setattr(preview, "_boot_stored", False)

    def no_read():
        raise AssertionError("config read with Shared Crew off")

    monkeypatch.setattr(live, "adopted", no_read)
    assert fabric_session_verdict.hard_limits_in_memory() is False


def test_an_unreadable_config_counts_as_hard_limits(config, monkeypatch):
    def broken():
        raise ValueError("config must be an object")

    monkeypatch.setattr(live, "adopted", broken)
    monkeypatch.setattr(sections, "load_shared_crew_config", broken)
    assert fabric_session_verdict.hard_limits_in_memory() is True
    facts = fabric_session_verdict.facts_at_placement(
        OWNER_CHAT, remote_workspace=False, backend=ACP_BACKEND_KAS, agent="a", work_dir="/w"
    )
    assert fabric_session_verdict.join_refusal(facts) == "shared_crew_hard_limits"
