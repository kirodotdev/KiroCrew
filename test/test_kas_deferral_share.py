"""KAS chats that defer MCP tools behind the engine's own loader share by what they defer.

KAS reads ``toolSearch`` once, at ``initialize``, so a process keeps one never-defer list
for its life. 46 of 73 installed AIM agents defer this way and each chat of theirs founded
an engine of its own. Two chats whose settings are the same bytes may share one: the key
holds those settings, not the agent's name.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider, make_placement
from test_chat_runtime_sharing import spawner
from test_chat_runtime_sharing_cleanup import _PlacedRuntime, fresh_table_fixture  # noqa: F401
from test_kas_engine_loader import _Gate

from kiro_crew.acp import chat_runtime_sharing_fabric
from kiro_crew.acp import kas_deferral_share_fabric as share
from kiro_crew.acp import kas_engine_loader, kas_secret_storage
from kiro_crew.acp.chat_runtime_sharing import agent_pins_tool_surface
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import ToolSearchSettings, kas_client_meta_settings
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

_ON = ToolSearchSettings(True, 5, 50_000)
_CHAT = "dashboard:chat-{}-1790000000"


class _Specs(_Gate):
    @pytest.fixture(autouse=True)
    def _world(self, _floor_monkeypatch, runtime_fabric_on, fresh_table):
        self.specs: dict[str, dict[str, Any]] = {
            "gpu-a": self.spec(),
            "gpu-same": {**self.spec(), "prompt": "another agent"},
            "gpu-other": self.spec(tools=["read", "@srv", "@other/second"]),
            "loader": self.spec(tools=["tool_search", "@srv"]),
        }
        _floor_monkeypatch.setattr(
            kas_harness,
            "resolve_projected_spec",
            lambda agents_dir, agent, work_dir, **_: (self.specs[agent], agents_dir),
        )
        _floor_monkeypatch.setattr(
            chat_runtime_sharing_fabric, "_bundle_engine_version", lambda: "0.66.179-node22.23.4"
        )

    def surface(self, agent: str, n: int = 1, settings: Any = _ON) -> str:
        return share.deferral_surface(settings, agent, "/work", _CHAT.format(n))

    def engine(self, agent: str, pid: int = 7001) -> _PlacedRuntime:
        """An engine as the handshake leaves it for *agent*'s spec."""
        rt = _PlacedRuntime(pid=pid, backend=ACP_BACKEND_KAS)
        rt.defers_mcp_tools = True
        rt._tool_search_wire = kas_client_meta_settings(
            _ON,
            loader_granted=False,
            never_defer=kas_engine_loader.never_defer_ids(agent, self.specs[agent], ()),
        )
        rt.chat_joinable = True
        return rt

    def placement(self, agent: str, n: int) -> Any:
        surface = self.surface(agent, n)
        placed = make_placement(
            provider=_PlacementProvider(backend=ACP_BACKEND_KAS),
            agent=agent,
            session_key=_CHAT.format(n),
            spec_generation=surface or f"gen-{agent}",
            tool_surface_pinned=True,
        )

        async def confirm():
            now = self.surface(agent, n) or f"gen-{agent}"
            return now, "acct-A", "auto", False, True, False

        placed._read_confirmation = confirm
        return placed


class TestTheKey(_Specs):
    def test_it_holds_the_settings_and_no_agent(self):
        assert self.surface("gpu-a") == self.surface("gpu-same") != ""
        assert self.surface("gpu-a") != self.surface("gpu-other")
        key = self.placement("gpu-a", 1).key
        assert key == self.placement("gpu-same", 2).key != self.placement("gpu-other", 3).key
        assert key.agent == "" and "gpu" not in repr(key)

    @pytest.mark.parametrize("agent", ["gpu-a", "gpu-other"])
    def test_it_is_what_the_handshake_sends(self, monkeypatch, agent):
        monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
        rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS, founder_session_key=_CHAT.format(1))
        rt._agent, rt._tool_search, rt._work_dir = agent, _ON, "/work"
        rt._harness.bundle_engine_version = "0.66.179-node22.23.4"
        asyncio.run(rt._handshake_client_capabilities())
        assert rt.defers_mcp_tools is True
        assert self.surface(agent) == share.surface_of(rt)

    def test_the_same_spec_reads_the_same_after_a_restart(self):
        before = self.surface("gpu-a")
        self.specs["gpu-a"] = dict(self.specs["gpu-a"])
        assert self.surface("gpu-a", n=9) == before

    def test_the_thresholds_are_part_of_it(self):
        other = ToolSearchSettings(True, 6, 50_000)
        assert self.surface("gpu-a") != self.surface("gpu-a", settings=other)

    @pytest.mark.parametrize("settings", [None, ToolSearchSettings(False, 5, 50_000)])
    def test_tool_search_off_has_none(self, settings):
        assert self.surface("gpu-a", settings=settings) == ""

    def test_an_agent_that_does_not_defer_this_way_keeps_its_own_key(self, monkeypatch):
        assert self.surface("loader") == ""
        assert share.deferral_surface(_ON, "gpu-a", "/work", "cron:job") == ""
        assert share.deferral_surface(_ON, "missing", "/work", _CHAT.format(1)) == ""
        monkeypatch.setattr(kas_engine_loader, "_has_sub_agents", lambda spec: True)
        assert self.surface("gpu-a") == ""
        key = self.placement("gpu-a", 1).key
        assert key.agent == "gpu-a" and key.spec_generation == "gen-gpu-a"


class TestPlacement(_Specs):
    def _place(self, agents: list[str], *engines: Any) -> list[Any]:
        spawn = spawner(*engines)

        async def go():
            return [await self.placement(a, n).place(spawn) for n, a in enumerate(agents, 1)]

        return asyncio.run(go())

    def test_four_chats_of_one_agent_run_on_one_engine(self):
        engine = self.engine("gpu-a")
        assert self._place(["gpu-a"] * 4, engine) == [engine] * 4

    def test_another_agent_with_the_same_list_joins_it(self):
        engine = self.engine("gpu-a")
        assert self._place(["gpu-a", "gpu-same"], engine) == [engine] * 2

    def test_another_list_founds_another_engine(self):
        first, second = self.engine("gpu-a"), self.engine("gpu-other", 7002)
        assert self._place(["gpu-a", "gpu-other"], first, second) == [first, second]

    def test_an_edited_agent_founds_another_engine(self):
        first = self.engine("gpu-a")
        placed = self._place(["gpu-a"], first)
        self.specs["gpu-a"] = self.specs["gpu-other"]
        second = self.engine("gpu-a", 7002)
        assert placed + self._place(["gpu-a"], second) == [first, second]

    def test_an_edit_during_the_placement_moves_it(self):
        first, second = self.engine("gpu-a"), self.engine("gpu-other", 7002)

        async def go():
            spawn = spawner(first, second)
            await self.placement("gpu-a", 1).place(spawn)
            late = self.placement("gpu-a", 2)
            self.specs["gpu-a"] = self.specs["gpu-other"]
            return await late.place(spawn), late

        placed, late = asyncio.run(go())
        assert placed is second and late.key.spec_generation == share.surface_of(second)

    @pytest.mark.parametrize("moved_to", ["gpu-other", "keeps-all"])
    def test_a_deferring_key_closes_an_engine_that_sent_anything_else(self, moved_to):
        """The spec moved between the key and the handshake, to another list or to no
        deferral at all: the founder keeps the engine, and no agent-less key joins it."""
        first, second = self.engine("gpu-a"), self.engine("gpu-a", 7002)
        if moved_to == "gpu-other":
            first._tool_search_wire = self.engine("gpu-other")._tool_search_wire
        else:
            first.defers_mcp_tools = False
        assert self._place(["gpu-a", "gpu-same"], first, second) == [first, second]
        assert first.chat_joinable is False and second.chat_joinable is True

    def test_a_key_of_its_own_agent_closes_an_engine_that_defers(self, monkeypatch):
        """The other way round: keyed by its spec, the engine came up deferring."""
        first, second = self.engine("gpu-a"), self.engine("gpu-a", 7002)
        second.defers_mcp_tools = False
        monkeypatch.setattr(kas_engine_loader, "_has_sub_agents", lambda spec: True)
        assert self._place(["gpu-a"] * 3, first, second) == [first, second, second]
        assert first.chat_joinable is False


@pytest.mark.parametrize(
    ("fabric", "defers", "shares", "joinable"),
    [
        ("1", True, True, True),
        ("0", True, True, False),
        ("0", False, True, True),
        ("1", True, None, False),
        ("1", True, False, False),
    ],
)
def test_the_spawn_opens_a_deferring_engine_only_with_the_fabric_on(
    monkeypatch, fabric, defers, shares, joinable
):
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, fabric)
    rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS)

    async def admitted():
        rt.defers_mcp_tools = defers
        rt._harness.spawn_engine_shares_chats = shares

    rt._spawn_admitted_repairing_kas_extract = admitted
    asyncio.run(rt.spawn())
    assert rt.chat_joinable is joinable


class TestTheAdmission(_Specs):
    """``resolve_chat_share`` on real agent files, as a chat's start asks it."""

    def _resolved(self, monkeypatch, tmp_path, agent: str, n: int):
        from kiro_crew.providers import chat_share_fabric as placing

        # The table's fixture answers this one for agents with no file.
        monkeypatch.setattr(placing, "agent_pins_tool_surface", agent_pins_tool_surface)
        monkeypatch.setattr(placing, "kas_chat_sharing_ready", lambda *a, **k: True)
        provider = _PlacementProvider(backend=ACP_BACKEND_KAS)
        provider._tool_search_settings = lambda: _ON
        provider._owning_session_key = lambda: _CHAT.format(n)

        async def none(*_a, **_k):
            return False

        monkeypatch.setattr(placing, "_refuses_native_subagents", none)
        return asyncio.run(
            placing.resolve_chat_share(
                provider,
                work_dir=str(tmp_path),
                agent=agent,
                sandbox_mode="off",
                extra_env={},
                mcp_gateway_overlay=None,
                mcp_gateway_socket=None,
                configured_model="",
                launch_agent="",
                remote_workspace=False,
            )
        )

    def test_two_agents_with_one_list_get_one_key(self, monkeypatch, tmp_path):
        first = self._resolved(monkeypatch, tmp_path, "gpu-a", 1)
        second = self._resolved(monkeypatch, tmp_path, "gpu-same", 2)
        other = self._resolved(monkeypatch, tmp_path, "gpu-other", 3)
        assert first is not None and first.key == second.key != other.key
        assert first.key.spec_generation == self.surface("gpu-a")

    def test_the_confirmation_reads_the_same_value(self, monkeypatch, tmp_path):
        placed = self._resolved(monkeypatch, tmp_path, "gpu-a", 1)
        assert placed._deferral_key() == placed.key.spec_generation
        first, second = self.engine("gpu-a"), self.engine("gpu-other", 7002)
        self.specs["gpu-a"] = self.specs["gpu-other"]
        assert asyncio.run(placed.place(spawner(first, second))) is second

    @pytest.mark.parametrize("opts_in", [{"includeMcpJson": True}, {"useLegacyMcpJson": True}])
    def test_an_engine_that_starts_servers_itself_is_shared_with_nobody(
        self, monkeypatch, tmp_path, opts_in
    ):
        """It would defer, with the same list, and still gets no key: the engine runs one
        process of an ``mcp.json`` server for every chat on it."""
        self.specs["gpu-native"] = {**self.spec(), **opts_in}
        assert self.surface("gpu-native") == self.surface("gpu-a") != ""
        assert self._resolved(monkeypatch, tmp_path, "gpu-native", 1) is None

    def test_an_opt_in_during_the_placement_takes_an_engine_nobody_joins(
        self, monkeypatch, tmp_path
    ):
        placed = self._resolved(monkeypatch, tmp_path, "gpu-a", 1)
        other = self._resolved(monkeypatch, tmp_path, "gpu-same", 2)
        self.specs["gpu-a"] = {**self.spec(), "includeMcpJson": True}
        first, own, second = (self.engine("gpu-a", 7001 + n) for n in range(3))

        async def go():
            spawn = spawner(first, own, second)
            return await placed.place(spawn), await other.place(spawn)

        assert asyncio.run(go()) == (own, second)

    @pytest.mark.parametrize(
        "roster",
        [
            {"toolsSettings": {"subagent": {"availableAgents": ["gpu-same"]}}},
            {"tools": ["read", "@srv", "@other/pick", "subagent"]},
            {"tools": ["read", "@srv", "@other/pick", "subagent/gpu-same"]},
        ],
    )
    def test_an_agent_that_starts_sub_agents_keeps_its_own_key(self, monkeypatch, tmp_path, roster):
        self.specs["gpu-lead"] = {**self.spec(), **roster}
        assert self.surface("gpu-lead") == ""
        placed = self._resolved(monkeypatch, tmp_path, "gpu-lead", 1)
        assert placed is not None and placed.key.agent == "gpu-lead"
        assert not placed.key.spec_generation.startswith(share.SURFACE_PREFIX)
