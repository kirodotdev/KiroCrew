"""KAS chats share an engine by the Tool Search settings it is sent, not by their agent.

KAS reads ``toolSearch`` once, at ``initialize``, so a process keeps one never-defer list
for its life. Two chats may share one when its list describes to each what its own engine
would have: the key holds those settings, not the agent's name.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider, make_placement
from test_chat_runtime_sharing import spawner
from test_chat_runtime_sharing_cleanup import _PlacedRuntime, fresh_table_fixture  # noqa: F401
from test_kas_engine_loader import _Gate

from kiro_crew import agent_discovery
from kiro_crew.acp import chat_runtime_sharing_fabric
from kiro_crew.acp import kas_deferral_share_fabric as share
from kiro_crew.acp import kas_engine_loader, kas_file_servers_fabric, kas_secret_storage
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
            "agent-a": self.spec(),
            "agent-same": {**self.spec(), "prompt": "another agent"},
            # Picks one tool of a server agent-a grants whole: together agent-a would see it up front.
            "agent-other": self.spec(tools=["read", "@srv/one"]),
            # Shipped names, for their rows of job tools (``tool_search.JOB_TOOLS``).
            "kirocrew": self.spec(tools=["tool_search", "@kirocrew-core", "@srv"]),
            "kirocrew-worker": self.spec(tools=["tool_search", "@kirocrew-core", "@kirocrew-work"]),
            "loader": self.spec(tools=["tool_search", "@srv"]),
        }
        _floor_monkeypatch.setattr(
            kas_harness,
            "resolve_projected_spec",
            lambda agents_dir, agent, work_dir, **_: (self.specs[agent], agents_dir),
        )
        _floor_monkeypatch.setattr(
            agent_discovery,
            "list_agents",
            lambda *a, **k: [SimpleNamespace(name=name) for name in self.specs],
        )
        _floor_monkeypatch.setattr(share, "_GROUPS", {})
        _floor_monkeypatch.setattr(
            chat_runtime_sharing_fabric, "_bundle_engine_version", lambda: "0.66.179-node22.23.4"
        )

    def surface(self, agent: str, n: int = 1, settings: Any = _ON) -> str:
        return share.deferral_surface(settings, agent, "/work", _CHAT.format(n))

    def engine(self, agent: str, pid: int = 7001) -> _PlacedRuntime:
        """An engine as the handshake leaves it for *agent*'s spec."""
        rt = _PlacedRuntime(pid=pid, backend=ACP_BACKEND_KAS)
        sent = self.surface(agent)
        rt.defers_mcp_tools = sent.startswith(share.SURFACE_PREFIX + share.DEFERS)
        rt._tool_search_wire = kas_client_meta_settings(
            _ON,
            loader_granted=sent.startswith(share.SURFACE_PREFIX + share.LOADER),
            never_defer=share._listed(sent),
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
        assert self.surface("agent-a") == self.surface("agent-same") != ""
        assert self.surface("agent-a") != self.surface("agent-other")
        key = self.placement("agent-a", 1).key
        assert key == self.placement("agent-same", 2).key != self.placement("agent-other", 3).key
        assert key.agent == "" and "agent-a" not in repr(key)

    @pytest.mark.parametrize("agent", ["agent-a", "agent-other", "kirocrew", "kirocrew-worker"])
    def test_it_is_what_the_handshake_sends(self, monkeypatch, agent):
        monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
        rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS, founder_session_key=_CHAT.format(1))
        rt._agent, rt._tool_search, rt._work_dir = agent, _ON, "/work"
        rt._harness.bundle_engine_version = "0.66.179-node22.23.4"
        asyncio.run(rt._handshake_client_capabilities())
        assert rt.defers_mcp_tools is agent.startswith("agent-")
        assert self.surface(agent) == share.surface_of(rt) != ""

    def test_the_same_spec_reads_the_same_after_a_restart(self):
        before = self.surface("agent-a")
        self.specs["agent-a"] = dict(self.specs["agent-a"])
        assert self.surface("agent-a", n=9) == before

    def test_the_thresholds_are_part_of_it(self):
        other = ToolSearchSettings(True, 6, 50_000)
        assert self.surface("agent-a") != self.surface("agent-a", settings=other)

    def test_with_no_settings_sent_or_no_readable_agent_it_is_none(self):
        assert self.surface("agent-a", settings=None) == "" == self.surface("loader", settings=None)
        assert self.surface("missing") == "" == share.surface_of(AcpRuntime())

    def test_of_an_agent_that_names_the_loader_it_holds_the_job_tools(self):
        loaders = {a: self.surface(a) for a in ("kirocrew", "kirocrew-worker", "loader")}
        assert {t.split(":")[1] for t in loaders.values()} == {share.LOADER}
        chat, worker = (share._listed(loaders[a]) for a in ("kirocrew", "kirocrew-worker"))
        assert "kirocrew-core::memory_recall" in chat - worker
        assert "kirocrew-work::work_report" in worker - chat
        # One with no job tool, which reaches none of theirs, joins either.
        assert loaders["loader"] in (loaders["kirocrew"], loaders["kirocrew-worker"])

    def test_tool_search_turned_off_holds_every_tool_of_every_agent(self, monkeypatch):
        """A list that leaves one out has the engine hide it behind its own loader."""
        tools = {"srv": ["one", "two"], "kirocrew-core": ["wait"], "kirocrew-work": ["work_brief"]}
        names = "kiro_crew.acp.runtime_spawn_launch._known_server_tool_names"
        monkeypatch.setattr(names, tools.get)
        off = {a: self.surface(a, settings=ToolSearchSettings(False)) for a in self.specs}
        [text] = set(off.values())
        assert text.startswith(share.SURFACE_PREFIX + share.DIRECT)
        every = {f"{server}::{name}" for server, names in tools.items() for name in names}
        assert share._listed(text) >= every | {"other::pick"}

    def test_a_chat_that_keeps_every_tool_up_front_never_meets_one_that_defers(self, monkeypatch):
        deferring = self.surface("agent-a")
        assert deferring.startswith(share.SURFACE_PREFIX + share.DEFERS)
        assert share.deferral_surface(_ON, "agent-a", "/work", "cron:job") != deferring
        monkeypatch.setattr(kas_engine_loader, "_has_sub_agents", lambda spec: True)
        assert self.surface("agent-a").startswith(share.SURFACE_PREFIX + share.DIRECT)


class TestPlacement(_Specs):
    def _place(self, agents: list[str], *engines: Any) -> list[Any]:
        spawn = spawner(*engines)

        async def go():
            return [await self.placement(a, n).place(spawn) for n, a in enumerate(agents, 1)]

        return asyncio.run(go())

    def test_four_chats_of_one_agent_run_on_one_engine(self):
        engine = self.engine("agent-a")
        assert self._place(["agent-a"] * 4, engine) == [engine] * 4

    def test_another_agent_with_the_same_list_joins_it(self):
        engine = self.engine("agent-a")
        assert self._place(["agent-a", "agent-same"], engine) == [engine] * 2

    def test_another_list_founds_another_engine(self):
        first, second = self.engine("agent-a"), self.engine("agent-other", 7002)
        assert self._place(["agent-a", "agent-other"], first, second) == [first, second]

    def test_an_edited_agent_founds_another_engine(self):
        first = self.engine("agent-a")
        placed = self._place(["agent-a"], first)
        self.specs["agent-a"] = self.specs["agent-other"]
        second = self.engine("agent-a", 7002)
        assert placed + self._place(["agent-a"], second) == [first, second]

    def test_an_edit_during_the_placement_moves_it(self):
        first, second = self.engine("agent-a"), self.engine("agent-other", 7002)

        async def go():
            spawn = spawner(first, second)
            await self.placement("agent-a", 1).place(spawn)
            late = self.placement("agent-a", 2)
            self.specs["agent-a"] = self.specs["agent-other"]
            return await late.place(spawn), late

        placed, late = asyncio.run(go())
        assert placed is second and late.key.spec_generation == share.surface_of(second)

    @pytest.mark.parametrize("moved_to", ["agent-other", "keeps-all"])
    def test_a_deferring_key_closes_an_engine_that_sent_anything_else(self, moved_to):
        """The spec moved between the key and the handshake, to another list or to no
        deferral at all: the founder keeps the engine, and no agent-less key joins it."""
        first, second = self.engine("agent-a"), self.engine("agent-a", 7002)
        if moved_to == "agent-other":
            first._tool_search_wire = self.engine("agent-other")._tool_search_wire
        else:
            first.defers_mcp_tools = False
        assert self._place(["agent-a", "agent-same"], first, second) == [first, second]
        assert first.chat_joinable is False and second.chat_joinable is True

    def test_a_key_of_its_own_agent_closes_an_engine_that_defers(self, monkeypatch):
        """The other way round: keyed by its spec, the engine came up deferring."""
        first, second = self.engine("agent-a"), self.engine("agent-a", 7002)
        second.defers_mcp_tools = False
        monkeypatch.setattr(share, "_surface", lambda *a: None)
        assert self._place(["agent-a"] * 3, first, second) == [first, second, second]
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


def test_a_bots_chat_counts_its_session_level_dashboard_among_what_stays_direct():
    """As the handshake does: the spec file never names that server, the chat mounts it."""
    spec = {"tools": ["read", "@kirocrew-core", "@kirocrew-work"]}

    def own(agent: str) -> set[str]:
        return set(share._own_list(share.DIRECT, agent, spec, (), {}.get))

    job = "kirocrew-dashboard::work_dispatch"
    assert job in own("kirocrew-mate-conductor") and job not in own("kirocrew-mate-worker")


class _Admitted(_Specs):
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


class TestTheAdmission(_Admitted):
    def test_two_agents_with_one_list_get_one_key(self, monkeypatch, tmp_path):
        first = self._resolved(monkeypatch, tmp_path, "agent-a", 1)
        second = self._resolved(monkeypatch, tmp_path, "agent-same", 2)
        other = self._resolved(monkeypatch, tmp_path, "agent-other", 3)
        assert first is not None and first.key == second.key != other.key
        assert first.key.spec_generation == self.surface("agent-a")

    def test_the_confirmation_reads_the_same_value(self, monkeypatch, tmp_path):
        placed = self._resolved(monkeypatch, tmp_path, "agent-a", 1)
        assert placed._deferral_key() == placed.key.spec_generation
        first, second = self.engine("agent-a"), self.engine("agent-other", 7002)
        self.specs["agent-a"] = self.specs["agent-other"]
        assert asyncio.run(placed.place(spawner(first, second))) is second

    @pytest.mark.parametrize("opts_in", [{"includeMcpJson": True}, {"useLegacyMcpJson": True}])
    def test_an_engine_that_starts_servers_itself_is_shared_with_nobody(
        self, monkeypatch, tmp_path, opts_in
    ):
        """It would defer, with the same list, and still gets no key: the engine runs one
        process of an ``mcp.json`` server for every chat on it."""
        monkeypatch.setattr(kas_file_servers_fabric, "_entries", lambda *a: None)
        self.specs["agent-native"] = {**self.spec(), **opts_in}
        assert self.surface("agent-native") == self.surface("agent-a") != ""
        assert self._resolved(monkeypatch, tmp_path, "agent-native", 1) is None

    def test_an_opt_in_during_the_placement_takes_an_engine_nobody_joins(
        self, monkeypatch, tmp_path
    ):
        placed = self._resolved(monkeypatch, tmp_path, "agent-a", 1)
        other = self._resolved(monkeypatch, tmp_path, "agent-same", 2)
        self.specs["agent-a"] = {**self.spec(), "includeMcpJson": True}
        monkeypatch.setattr(kas_file_servers_fabric, "_entries", lambda *a: None)
        first, own, second = (self.engine("agent-a", 7001 + n) for n in range(3))

        async def go():
            spawn = spawner(first, own, second)
            return await placed.place(spawn), await other.place(spawn)

        assert asyncio.run(go()) == (own, second)

    @pytest.mark.parametrize(
        "roster",
        [
            {"toolsSettings": {"subagent": {"availableAgents": ["agent-same"]}}},
            {"tools": ["read", "@srv", "@other/pick", "subagent"]},
            {"tools": ["read", "@srv", "@other/pick", "subagent/agent-same"]},
        ],
    )
    def test_an_agent_that_starts_sub_agents_joins_no_engine_that_defers(
        self, monkeypatch, tmp_path, roster
    ):
        self.specs["agent-lead"] = {**self.spec(), **roster}
        assert self.surface("agent-lead").startswith(share.SURFACE_PREFIX + share.DIRECT)
        other = self._resolved(monkeypatch, tmp_path, "agent-a", 1)
        placed = self._resolved(monkeypatch, tmp_path, "agent-lead", 2)
        assert placed is None or placed.key != other.key
