"""A chat shares an engine only where it is shown its own agent's tools, whoever came first.

The engine is told once, at ``initialize``, which tools it describes up front, and applies
that to every chat on it. Each other tool waits behind a loader that costs a model round
trip, so a conductor on an ordinary chat's engine begins by looking for its dispatch tools.

The shipped agents come from the real installers and every chat goes through the real
placement and the real handshake; only the engine process is a stand-in. What a chat is
shown is counted from the tools its servers really serve, and compared with main's engine,
which serves that chat alone.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import random
import shutil
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest
from chat_runtime_sharing_helpers import SessionPlacementProvider
from test_chat_runtime_sharing_cleanup import _PlacedRuntime
from test_job_tools import _served_tools
from test_kas_engine_loader import _Gate

import kiro_crew.config.paths as paths_mod
from kiro_crew import agent as agent_mod
from kiro_crew import runtime_ownership, runtime_ownership_leases_fabric
from kiro_crew.acp import chat_runtime_sharing_fabric, kas_secret_storage, runtime_spawn_launch
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness._common import MANDATORY_MCPS_ENV
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.agent_files import OWNED_KIRO_AGENT_FILES
from kiro_crew.agent_sdk import tool_search
from kiro_crew.agent_sdk.tool_search import ToolSearchSettings, spec_grants_tool_search
from kiro_crew.apps import bridges, manager
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION
from kiro_crew.providers import chat_share_fabric as placing
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the installers write POSIX launch paths"
)

_ON = ToolSearchSettings(True, 5, 50_000)
_OFF = ToolSearchSettings(False, 5, 50_000)
_ENGINE = "0.66.179-node22.23.4"
_SHIPPED = sorted(name[: -len(".json")] for name in OWNED_KIRO_AGENT_FILES)
_CHAT, _WORKER, _CONDUCTOR = "kirocrew", "kirocrew-worker", "kirocrew-conductor"
_BOT_CHAT, _BOT_WORKER = "kirocrew-mate-conductor", "kirocrew-mate-worker"
#: A person's agent that names these is given neither of Crew's default servers.
_BARE = ["@kirocrew-core", "@kirocrew-cron"]
#: The gate's fixture says that no app declares any agent. An installed one answers itself.
_OWNING_APP = manager.owning_app_for_agent
_EXAMPLE_APP = Path(__file__).resolve().parents[1] / "docs" / "app-kit" / "examples" / "full-app"
_APP, _APP_AGENT = "oncall-watchtower", "ticket-analyst"


def _key(n: int) -> str:
    return f"dashboard:chat-{n}-1790000000"


@lru_cache
def _served(server: str) -> tuple[str, ...]:
    """The names of the tools *server* answers ``tools/list`` with."""
    return tuple(_served_tools(server))


class _Shipped(_Gate):
    @pytest.fixture(autouse=True)
    def _install(self, _clear, _floor_monkeypatch, runtime_fabric_on, tmp_path):
        """Every shipped agent's file as its installer writes it."""
        mp = self.mp = _floor_monkeypatch
        mp.chdir(tmp_path)  # no project agent of the folder the tests run in
        agents, mates = paths_mod.kiro_agents_dir(), paths_mod.mate_agents_dir()
        hooks, self.work_dir = tmp_path / "hooks", tmp_path / "work"
        for folder in (agents, hooks, self.work_dir):
            folder.mkdir(parents=True, exist_ok=True)
        launcher = tmp_path / "kirocrew"
        launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        launcher.chmod(0o755)
        mp.setattr(agent_mod, "_KIROCREW_BIN", str(launcher))
        mp.setattr(agent_mod, "_KIRO_MCP_JSON", tmp_path / "kiro-global-mcp.json")
        mp.setattr(agent_mod, "_DEFAULT_KIRO_HOOKS_DIR", hooks)
        mp.setattr("kiro_crew.apps.bridges._mcp_json_path", lambda: agents / "kirocrew.json")
        mp.setattr(
            "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
        )
        agent_mod.rebuild_agent_config()
        self.specs: dict[str, dict[str, Any]] = {
            path.stem: json.loads(path.read_text(encoding="utf-8"))
            for path in (*agents.glob("*.json"), *mates.glob("*.json"))
        }
        mp.setattr(chat_runtime_sharing_fabric, "_bundle_engine_version", lambda: _ENGINE)
        mp.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
        #: A Bot's worker runs its Bot's own file; here each Bot left the stock one as it is.
        mp.setattr(kas_harness, "mate_worker_projection", lambda spec, *_, **__: spec)
        mp.setattr(placing, "kas_chat_sharing_ready", lambda *a, **k: True)
        mp.setattr("kiro_crew.agent.require_fork_governance", lambda *a, **k: None)

        async def no(*_: Any) -> bool:
            return False

        mp.setattr(placing, "_refuses_native_subagents", no)
        #: The Kiro account the gateway is signed in to.
        self.account = "acct-A"
        self.new_gateway()

    def new_gateway(self) -> FabricRuntimeOwnership:
        """A gateway on which no chat has started."""
        table = FabricRuntimeOwnership()
        self.mp.setattr(runtime_ownership, "table", lambda: table)
        self.engines: list[_PlacedRuntime] = []
        self.leases: dict[str, str] = {}
        self._numbers = itertools.count(1)
        return table

    async def told(self, agent: str, key: str = _key(1), settings: Any = _ON) -> AcpRuntime:
        """An engine as the handshake leaves it, founded by *agent*'s chat on *key*."""
        rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS, founder_session_key=key)
        rt._agent, rt._tool_search, rt._work_dir = agent, settings, str(self.work_dir)
        rt._harness.bundle_engine_version = _ENGINE
        await rt._handshake_client_capabilities()
        return rt

    async def open(self, agent: str, key: str = "", settings: Any = _ON) -> _PlacedRuntime:
        """The engine the next chat runs on."""
        return await self.place(*await self.resolve(agent, key, settings))

    async def resolve(self, agent: str, key: str = "", settings: Any = _ON) -> tuple[Any, Any]:
        """The next chat's placement before it takes an engine, and how it starts one."""
        number = next(self._numbers)
        key = key or _key(number)
        provider = SessionPlacementProvider(key)
        provider._tool_search_settings = lambda: settings  # type: ignore[method-assign]
        provider.pre_spawn_identity = self.account
        provider.spawn_identity_reader = self._signed_in_to
        share = await placing.resolve_chat_share(
            provider,  # type: ignore[arg-type]
            work_dir=str(self.work_dir),
            agent=agent,
            sandbox_mode="off",
            extra_env={},
            mcp_gateway_overlay=None,
            mcp_gateway_socket=None,
            configured_model="",
            launch_agent="",
            remote_workspace=False,
        )
        assert share is not None, agent

        async def spawn() -> _PlacedRuntime:
            rt = await self.told(agent, key, settings)
            engine = _PlacedRuntime(UNALLOCATABLE_PID + number, ACP_BACKEND_KAS)
            engine._tool_search = settings  # type: ignore[attr-defined]
            engine._tool_search_wire = rt._tool_search_wire  # type: ignore[attr-defined]
            engine.defers_mcp_tools = rt.defers_mcp_tools  # type: ignore[attr-defined]
            engine.chat_joinable = True  # type: ignore[attr-defined]
            self.engines.append(engine)
            return engine

        return share, spawn

    async def _signed_in_to(self) -> str:
        return self.account

    async def place(self, share: Any, spawn: Any) -> _PlacedRuntime:
        engine = await share.place(spawn)
        placing.mark_started(share)
        self.leases[share.session_key] = share.lease
        return engine

    async def leave_unanswered(self, engine: _PlacedRuntime, key: str) -> None:
        """*key*'s chat leaves *engine*, which does not answer its ``session/close``."""
        engine._unconfirmed_teardowns = {"sid-1"}  # type: ignore[attr-defined]
        runtime_ownership.table().note_unconfirmed_close(engine.pid, key, "sid-1")
        await runtime_ownership.table().release(self.leases[key], keep_spare=True)

    def own_agent(self, name: str, **fields: Any) -> str:
        """A person's own agent beside the shipped ones, as a session of it runs it."""
        spec = {"name": name, "description": name, "prompt": "p"}
        spec |= {"mcpServers": {"srv": {"command": "x"}}, **fields}
        written = paths_mod.kiro_agents_dir() / f"{name}.json"
        written.write_text(json.dumps(spec), encoding="utf-8")
        return self._as_run(name)

    def _as_run(self, name: str) -> str:
        agents = paths_mod.kiro_agents_dir()
        self.specs[name] = kas_harness.resolve_projected_spec(agents, name, self.work_dir)[0]
        return name

    def app_agent(self, **fields: Any) -> str:
        """The agent of the App Kit guide's example, registered as an install registers it.
        It names ``@kirocrew-core`` alone, or what *fields* say."""
        root = manager.app_dir(_APP)
        shutil.copytree(_EXAMPLE_APP, root)
        written = root / "agents" / f"{_APP_AGENT}.json"
        spec = json.loads(written.read_text(encoding="utf-8")) | fields
        written.write_text(json.dumps(spec), encoding="utf-8")
        manager._write_installed(_APP, manager.InstalledApp(name=_APP, version="1.0.0"))
        manifest = json.loads((root / "app.json").read_text(encoding="utf-8"))
        registered = bridges._register_agents(_APP, AppManifest.from_dict(manifest), root)
        assert registered == [f"{_APP}/{_APP_AGENT}"]
        self.mp.setattr(manager, "owning_app_for_agent", _OWNING_APP)
        return self._as_run(_APP_AGENT)

    def mounted(self, agent: str) -> set[str]:
        """Every tool *agent*'s chat has, from what the servers it mounts serve."""
        grants = [t for t in self.specs[agent].get("tools") or [] if t.startswith("@kirocrew-")]
        if agent == _BOT_CHAT:  # mounted with the session, never named in the file
            grants.append("@kirocrew-dashboard")
        found = set()
        for server, _, tool in (grant[1:].partition("/") for grant in grants):
            found |= {f"{server}::{name}" for name in _served(server) if tool in ("", name)}
        return found

    def shown(self, agent: str, engine: Any) -> set[str]:
        """What *agent*'s chat on *engine* sees up front."""
        listed = engine._tool_search_wire["toolSearch"].get("neverDefer", ())
        return self.mounted(agent) & set(listed)

    def on_main(self, agent: str) -> set[str]:
        """What it sees with the switch off, where its engine serves it alone."""
        return self.shown(agent, asyncio.run(self._off(agent)))

    async def _off(self, agent: str) -> AcpRuntime:
        with pytest.MonkeyPatch.context() as off:
            off.setenv(RUNTIME_FABRIC_ENV, "0")
            return await self.told(agent)


class TestEveryOrder(_Shipped):
    @pytest.mark.parametrize("first", _SHIPPED)
    def test_founder_and_joiner_are_each_shown_their_own_tools_and_no_more(self, first):
        mains = {agent: self.on_main(agent) for agent in _SHIPPED}

        async def pair(second: str) -> tuple[_PlacedRuntime, _PlacedRuntime]:
            self.new_gateway()
            return await self.open(first), await self.open(second)

        for second in _SHIPPED:
            founded, joined = asyncio.run(pair(second))
            assert self.shown(first, founded) == mains[first], (first, second)
            assert self.shown(second, joined) == mains[second], (first, second)
            loaders = [spec_grants_tool_search(self.specs[a]) for a in (first, second)]
            if all(loaders) and mains[first] == mains[second]:
                assert joined is founded, (first, second)

    def test_who_shares_an_engine_is_the_same_whoever_speaks_first(self):
        agents, rng = [*_SHIPPED, app := self.app_agent()], random.Random(20270101)
        orders = [agents, agents[::-1], *(rng.sample(agents, len(agents)) for _ in "1234")]

        async def together(order: list[str]) -> frozenset[frozenset[str]]:
            self.new_gateway()
            on = {agent: await self.open(agent) for agent in order}
            return frozenset(
                frozenset(a for a in order if on[a] is engine) for engine in self.engines
            )

        found = {asyncio.run(together(order)) for order in orders}
        assert len(found) == 1
        [groups] = found
        assert frozenset({_CHAT, app}) in groups and frozenset({_WORKER, _BOT_WORKER}) in groups


class TestOrdinaryUse(_Shipped):
    @pytest.mark.parametrize("agent", [_CHAT, _WORKER])
    def test_a_chat_and_a_worker_are_told_what_main_tells_them(self, agent):
        engine = asyncio.run(self.open(agent))
        main = asyncio.run(self._off(agent))._tool_search_wire
        assert main["toolSearch"]["enabled"] and main["toolSearch"]["neverDefer"]
        assert json.dumps(engine._tool_search_wire) == json.dumps(main)

    @pytest.mark.parametrize("conductor_at", [0, 3, 6])
    def test_a_conductor_adds_one_engine_whenever_it_comes(self, conductor_at):
        chats = [_CHAT] * 6
        chats.insert(conductor_at, _CONDUCTOR)

        async def go() -> list[_PlacedRuntime]:
            return [await self.open(agent) for agent in chats]

        on = asyncio.run(go())
        conductor = on.pop(conductor_at)
        assert len(set(on)) == 1 and conductor not in on and len(self.engines) == 2

    def test_a_chat_returns_to_the_engine_of_its_own_list(self):
        async def go() -> None:
            first = await self.open(_CHAT)
            assert await self.open(_CONDUCTOR) is not first
            assert await self.open(_CHAT) is first

        asyncio.run(go())

    def test_the_next_ordinary_chat_finds_its_engine_running_on_a_small_host(self):
        """A chat, a conductor, a Bot's chat and a worker have an engine each. In whatever
        order they end, those of a person's three chats are the ones that stay."""
        self.mp.setattr(runtime_ownership_leases_fabric, "spread_processes", lambda: 2)
        agents = {_key(1): _CHAT, _key(2): _CONDUCTOR, _key(3): _WORKER, _key(5): _BOT_CHAT}

        async def go(order: tuple[str, ...]) -> None:
            table = self.new_gateway()
            table.person_chats = {_key(1), _key(2), _key(4), _key(5)}.__contains__
            for key, agent in agents.items():
                await self.open(agent, key)
            assert len(self.engines) == len(agents)
            for key in order:
                await table.release(self.leases[key], keep_spare=True)
            assert await self.open(_CHAT, _key(4)) is self.engines[0], order

        for order in itertools.permutations(agents):
            asyncio.run(go(order))

    @pytest.mark.parametrize("answered", [False, True])
    def test_a_chat_made_a_conductor_goes_back_to_the_engine_that_still_holds_it(self, answered):
        """Its ``session/close`` went unanswered, and no other engine can serve that session:
        its list comes second, and none is started for it. Once the close is answered the chat
        starts where its tools are."""
        tools = self.on_main(_CONDUCTOR)

        async def go() -> None:
            engine = await self.open(_CHAT, _key(1))
            await self.open(_CHAT, _key(2))
            await self.leave_unanswered(engine, _key(1))
            if answered:
                engine._unconfirmed_teardowns.clear()  # type: ignore[attr-defined]
            back = await self.open(_CONDUCTOR, _key(1))
            assert self.engines == ([engine, back] if answered else [engine])
            assert (back is engine) is not answered
            assert (self.shown(_CONDUCTOR, back) == tools) is answered

        asyncio.run(go())

    @pytest.mark.parametrize(
        ("why", "beside"),
        [
            *itertools.product(("full", "environment", "account"), (True, False)),
            ("account, during the placement", False),
        ],
    )
    def test_one_that_engine_cannot_take_back_starts_where_its_tools_are(self, why, beside):
        """It is full, or runs in another environment or account than a start does now. Its
        list is then no reason to join the ordinary chat *beside*, which has one like it, nor
        to start an engine with it, which no second conductor could join."""
        tools = self.on_main(_CONDUCTOR)

        async def go() -> None:
            left = await self.open(_CHAT, _key(1))
            for n in (2, 3):
                assert await self.open(_CHAT, _key(n)) is left
            await self.leave_unanswered(left, _key(1))
            if why == "full":
                self.mp.setattr(placing, "chat_runtime_cap", lambda **_: 2)
            elif why == "environment":
                self.mp.setattr("kiro_crew.acp.agent_env.agent_env_overlay", lambda: {"A": "1"})
            elif why == "account":
                self.account = "acct-B"
            if beside:
                assert await self.open(_CHAT, _key(4)) is not left
            share, spawn = await self.resolve(_CONDUCTOR, _key(1))
            self.account = "acct-B" if why.startswith("account") else self.account
            back = await self.place(share, spawn)
            assert back is self.engines[-1] and len(self.engines) == 2 + beside
            assert self.shown(_CONDUCTOR, back) == tools
            assert await self.open(_CONDUCTOR, _key(5)) is back

        asyncio.run(go())

    @pytest.mark.parametrize("order", [(_CHAT, _CONDUCTOR), (_CONDUCTOR, _CHAT)])
    def test_with_tool_search_off_both_share_an_engine_and_no_tool_of_either_waits(self, order):
        """Every tool of a chat is up front then, so its engine is told those of both."""
        self.mp.setattr(runtime_spawn_launch, "_known_server_tool_names", _served)

        async def go() -> None:
            for agent in order:
                await self.open(agent, settings=_OFF)

        asyncio.run(go())
        [engine] = self.engines
        for agent in order:
            assert self.shown(agent, engine) == self.mounted(agent)

    def test_with_tool_search_off_a_bots_chat_sees_no_more_beside_a_conductor(self):
        """The dashboard server comes with its session, not its file, and its own engine is
        told that server's job tools alone. A conductor's is told them all."""
        self.mp.setattr(runtime_spawn_launch, "_known_server_tool_names", _served)

        async def go() -> None:
            alone = self.shown(_BOT_CHAT, await self.told(_BOT_CHAT, settings=_OFF))
            conductor = await self.open(_CONDUCTOR, settings=_OFF)
            assert self.shown(_BOT_CHAT, conductor) > alone
            assert self.shown(_BOT_CHAT, await self.open(_BOT_CHAT, settings=_OFF)) == alone

        asyncio.run(go())

    def test_bots_share_with_bots_and_their_workers_with_workers(self):
        async def go() -> None:
            chats = [await self.open(_BOT_CHAT) for _ in range(3)]
            workers = [await self.open(a) for a in (_WORKER, _BOT_WORKER, _WORKER, _BOT_WORKER)]
            assert len(set(chats)) == len(set(workers)) == 1

        asyncio.run(go())
        assert len(self.engines) == 2


class TestOtherAgents(_Shipped):
    """What is no shipped agent's own file, and what only one session of an agent runs."""

    def _listed(self, engine: Any) -> set[str]:
        return set(engine._tool_search_wire["toolSearch"].get("neverDefer", ()))

    @pytest.mark.parametrize("own_first", [True, False])
    def test_a_persons_agent_with_no_job_tool_joins_the_ordinary_chats(self, own_first):
        """It reaches none of theirs, so it is shown none, whoever started the engine. An
        app's agent installed beside it, which shares with them too, changes nothing."""
        self.app_agent()
        main = asyncio.run(self._off(_CHAT))._tool_search_wire
        own = self.own_agent("own", tools=["tool_search", "@srv"], excludedTools=_BARE)

        async def go() -> None:
            for agent in [own, _CHAT, own] if own_first else [_CHAT, own, _CHAT]:
                await self.open(agent)

        asyncio.run(go())
        [engine] = self.engines
        assert engine._tool_search_wire == main and self.shown(own, engine) == set()

    def test_persons_agents_with_crews_servers_share_an_engine_of_their_own(self):
        """Each is shown its sub-agent tools; beside an ordinary chat it would see six more."""
        own = [
            self.own_agent("own-a", tools=["tool_search", "@srv"]),
            self.own_agent("own-b", tools=["tool_search", "read"], mcpServers={}),
        ]
        mains = {agent: self.on_main(agent) for agent in own}

        async def go() -> list[_PlacedRuntime]:
            return [await self.open(agent) for agent in [_CHAT, *own]]

        chat, *theirs = asyncio.run(go())
        assert theirs[0] is theirs[1] is not chat
        for agent in own:
            assert self.shown(agent, theirs[0]) == mains[agent] != set()
            assert self.shown(agent, chat) > mains[agent]

    def test_a_work_folders_agent_lands_where_an_installed_one_like_it_would(self):
        """No engine is there and it is on no list of agents: it founds the ordinary chats'."""
        folder = self.work_dir / ".kiro" / "agents"
        folder.mkdir(parents=True)
        spec = {"name": "local", "description": "d", "prompt": "p", "tools": ["tool_search"]}
        (folder / "local.json").write_text(json.dumps(spec), encoding="utf-8")

        async def go() -> None:
            assert await self.open("local") is await self.open(_CHAT)

        asyncio.run(go())

    def test_an_operators_own_list_is_every_loader_agents(self):
        """Even an empty one is theirs: Kiro Crew adds no tool beside it, for any agent."""
        self.mp.setenv(MANDATORY_MCPS_ENV, "")
        agents = (_CHAT, _CONDUCTOR, _WORKER, _BOT_CHAT, _BOT_WORKER, self.app_agent())

        async def go() -> None:
            for agent in agents:
                await self.open(agent)

        asyncio.run(go())
        [engine] = self.engines
        assert self._listed(engine) == set() and engine.chat_joinable is True

    def test_a_bots_own_file_decides_its_workers_engine(self):
        """A Bot that lets its workers conduct gives them the dispatch tools; the workers of
        two such Bots share, and the others stay with the ordinary workers."""
        grants = sorted(tool_search._conducting_kit_grants())
        conducting = {_key(1), _key(2)}

        def merged(spec: dict[str, Any], _dir: Path, key: str) -> dict[str, Any]:
            return {**spec, "allowedTools": grants} if key in conducting else spec

        self.mp.setattr(kas_harness, "mate_worker_projection", merged)

        async def go() -> None:
            first, second, plain = [await self.open(_BOT_WORKER, _key(n)) for n in (1, 2, 3)]
            assert first is second is not plain is await self.open(_WORKER, _key(4))
            assert "kirocrew-dashboard::work_dispatch" in self._listed(first) - self._listed(plain)

        asyncio.run(go())

    def test_a_bots_worker_whose_file_turns_unreadable_starts_alone(self):
        """No list and no key field says what it would see, so nobody joins it."""

        def unreadable(*_: Any) -> dict[str, Any]:
            raise OSError("the Bot's file")

        async def go() -> None:
            share, spawn = await self.resolve(_BOT_WORKER)
            self.mp.setattr(kas_harness, "mate_worker_projection", unreadable)
            alone = await self.place(share, spawn)
            self.mp.setattr(kas_harness, "mate_worker_projection", lambda spec, *_: spec)
            assert share.joinable is False and await self.open(_BOT_WORKER) is not alone

        asyncio.run(go())

    def test_an_agent_that_loses_its_tools_during_the_placement_moves_once(self):
        """From its list's engine to one keyed by its own file, which it does not leave."""
        own = self.own_agent("own", tools=["tool_search", "@srv"], excludedTools=_BARE)

        async def go() -> None:
            share, spawn = await self.resolve(own)
            bare = {"mcpServers": {}, "includeMcpJson": False, "excludedTools": _BARE}
            self.own_agent(own, tools=[], **bare)
            assert await self.place(share, spawn) is self.engines[1]
            assert share.key.agent == own and not share.spawn_surface()
            assert await self.open(own) is self.engines[1]

        asyncio.run(go())
        assert len(self.engines) == 2

    def test_an_agent_that_gains_native_sub_agents_during_the_placement_starts_alone(self):
        """On an engine whose sub-agent frames do not say whose they are, no chat is beside it."""

        async def refused(*_: Any) -> bool:
            return True

        async def go() -> None:
            share, spawn = await self.resolve(_CHAT)
            admitted = placing._refuses_native_subagents
            self.mp.setattr(placing, "_refuses_native_subagents", refused)
            alone = await self.place(share, spawn)
            self.mp.setattr(placing, "_refuses_native_subagents", admitted)
            assert share.joinable is False and await self.open(_CHAT) is not alone

        asyncio.run(go())


class TestAnAppsAgent(_Shipped):
    """Its author names no loader, and with the switch off all its tools are up front. Kiro
    Crew adds the loader so that it can share, so it is shown what an ordinary chat is."""

    _SRV = {"mcpServers": {"srv": {"command": "x"}}}

    @pytest.mark.parametrize("app_first", [True, False])
    @pytest.mark.parametrize(
        ("fields", "count"),
        [
            ({}, 10),
            ({"tools": ["@kirocrew-core/memory_recall", "@srv"], **_SRV}, 1),
            ({"tools": ["read", "@srv"], **_SRV}, 0),
        ],
    )
    def test_it_sees_the_ordinary_chats_tools_it_reaches_on_their_engine(
        self, fields, count, app_first
    ):
        agent, main = self.app_agent(**fields), asyncio.run(self._off(_CHAT))._tool_search_wire
        theirs = self.on_main(_CHAT) & self.mounted(agent)
        assert len(theirs) == count

        async def go() -> None:
            for name in [agent, _CHAT, agent] if app_first else [_CHAT, agent, _CHAT]:
                await self.open(name)

        asyncio.run(go())
        [engine] = self.engines
        assert engine._tool_search_wire == main and self.shown(agent, engine) == theirs

    def test_it_sees_the_same_tools_whatever_runs_beside_it(self):
        """Beside a worker or a conductor, and on an engine nobody may join."""
        agent, theirs = self.app_agent(), self.on_main(_CHAT)

        async def go() -> None:
            for other in (_WORKER, _CONDUCTOR):
                self.new_gateway()
                engine = await self.open(other)
                own = await self.open(agent)
                assert own is not engine and self.shown(agent, own) == theirs
            assert self.shown(agent, await self.told(agent)) == theirs

        asyncio.run(go())

    def test_one_that_reaches_none_of_them_joins_whatever_runs(self):
        """It uses its own server alone: no list up front says anything of it, so beside a
        worker or a conductor alone it needs no engine of its own."""
        agent = self.app_agent(tools=["read", "@srv"], **self._SRV)

        async def go() -> None:
            for other in (_WORKER, _BOT_WORKER, _CONDUCTOR):
                self.new_gateway()
                engine = await self.open(other)
                assert await self.open(agent) is engine, other

        asyncio.run(go())

    def test_one_whose_sub_agent_alone_reaches_them_shares_with_the_chats(self):
        """That sub-agent runs on its engine and is shown them there."""
        self.own_agent("child", tools=["@kirocrew-core"])
        lists = {"toolsSettings": {"subagent": {"availableAgents": ["child"]}}}
        agent = self.app_agent(tools=["read", "subagent"], **lists)

        async def go() -> None:
            assert await self.open(agent) is await self.open(_CHAT)

        asyncio.run(go())

    def test_a_persons_own_agent_of_its_name_is_shown_what_its_author_wrote(self):
        """It runs while the app is switched off. That author named the loader, which keeps
        every tool behind it, and the app still says that it has an agent of that name."""
        agent = self.app_agent()
        assert bridges._deregister_agents(_APP) == 1
        self.own_agent(agent, tools=["tool_search", "@kirocrew-core"])
        assert manager.owning_app_for_agent(agent) is not None and self.on_main(agent) == set()
        assert self.shown(agent, asyncio.run(self.open(agent))) == set()

    def test_a_required_run_of_it_keeps_its_file_and_an_engine_of_its_own(self):
        """The run keeps the tools of the agent's file, which names no loader, so what its
        engine leaves out it could not reach. Its key holds that file, not a list."""
        agent, run = self.app_agent(), _key(77)
        self.mp.setattr(
            "kiro_crew.required_harness.session_pick", lambda key: object() if key == run else None
        )

        async def go() -> None:
            chat = await self.open(_CHAT)
            assert await self.open(agent) is chat
            share, spawn = await self.resolve(agent, run)
            alone = await self.place(share, spawn)
            assert alone is not chat and alone._tool_search_wire["toolSearch"]["enabled"] is False
            assert share.key.agent == agent

        asyncio.run(go())


class TestAConductorAnotherSessionOpened(_Shipped):
    """It works on an item of that session's board: it reads the item with ``work_brief``,
    up front for every conductor that may have one, and hands its result in with
    ``work_report``."""

    _REPORT = "kirocrew-work::work_report"
    _TAKE_AN_ITEM = [_CONDUCTOR, "kirocrew-ledger-conductor", "kirocrew-team-lead"]

    def _opened(self, *numbers: int) -> None:
        """The chats of these numbers are ones a session opened."""
        keys = {_key(n) for n in numbers}
        runtime_ownership.table().dispatched_chats = keys.__contains__  # type: ignore[attr-defined]

    @pytest.mark.parametrize("root_first", [True, False])
    def test_it_sees_the_report_tool_and_the_one_a_person_opened_does_not(self, root_first):
        mains = {agent: self.on_main(agent) for agent in self._TAKE_AN_ITEM}
        self._opened(2, 3, 4)

        async def go() -> None:
            chats = [(_CONDUCTOR, 1), *zip(self._TAKE_AN_ITEM, (2, 3, 4))]
            on = {
                n: await self.open(agent, _key(n))
                for agent, n in (chats if root_first else chats[::-1])
            }
            assert on[2] is on[3] is on[4] is not on[1]
            assert self.shown(_CONDUCTOR, on[1]) == mains[_CONDUCTOR]
            for agent in self._TAKE_AN_ITEM:
                assert self.shown(agent, on[2]) == mains[agent] | {self._REPORT} != mains[agent]

        asyncio.run(go())

    def test_no_other_agent_sees_more_for_having_been_opened_by_a_session(self):
        others = [agent for agent in _SHIPPED if agent not in self._TAKE_AN_ITEM]
        mains = {agent: self.on_main(agent) for agent in others}
        self._opened(*range(1, len(others) + 1))

        async def go() -> None:
            for agent in others:
                assert self.shown(agent, await self.open(agent)) == mains[agent], agent

        asyncio.run(go())

    def test_an_engine_no_chat_joins_is_told_it_too_and_main_never(self):
        self._opened(1)
        main = self.on_main(_CONDUCTOR)
        alone = asyncio.run(self.told(_CONDUCTOR, _key(1)))
        assert self.shown(_CONDUCTOR, alone) == main | {self._REPORT} != main

    def test_an_agent_that_may_only_read_the_item_is_told_of_no_other_tool(self):
        own = self.own_agent("own", tools=["@kirocrew-work/work_brief"], excludedTools=_BARE)
        self._opened(2)

        async def go() -> None:
            by_a_person, by_a_session = await self.open(own, _key(1)), await self.open(own, _key(2))
            assert self.shown(own, by_a_person) == {"kirocrew-work::work_brief"}
            assert by_a_session is by_a_person

        asyncio.run(go())

    def test_an_operators_own_list_stays_the_whole_list(self):
        self.mp.setenv(MANDATORY_MCPS_ENV, "")
        self._opened(1)
        assert self.shown(_CONDUCTOR, asyncio.run(self.open(_CONDUCTOR))) == set()
