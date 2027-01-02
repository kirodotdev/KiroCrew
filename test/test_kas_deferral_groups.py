"""One engine's never-defer list for several agents, and no tool more in any prompt.

KAS applies the list its engine was started with to every session on it. The agents of one
group are sent their joined list; what each of them, and each sub-agent it starts there,
sees up front stays what its own engine would show. Checked against the grant every spec
states, never against a server's name.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider, make_placement
from test_chat_runtime_sharing import spawner
from test_chat_runtime_sharing_cleanup import fresh_table_fixture  # noqa: F401
from test_engine_start_load import _hanging
from test_kas_deferral_share import _CHAT, _ON, _Admitted, _Specs
from test_kas_engine_loader import _Gate

from kiro_crew import agent_discovery, fabric_session_verdict, runtime_ownership
from kiro_crew.acp import chat_runtime_sharing_fabric
from kiro_crew.acp import kas_deferral_share_fabric as share
from kiro_crew.acp import kas_engine_loader, kas_secret_storage, runtime_spawn_launch
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.kas_engine_native import warm_tool_lists
from kiro_crew.agent_sdk.tool_search import DESKTOP_CHAT_TOOLS, ToolSearchSettings
from kiro_crew.config import paths as paths_mod
from kiro_crew.engine_start_load_fabric import WEB_SLOTS
from kiro_crew.fabric_session_verdict import SessionFacts, Tri
from kiro_crew.providers import chat_share_fabric

_LISTS = {"toolsSettings": {"subagent": {"availableAgents": ["child"]}}}


def _up_front(patterns: tuple[str, ...], listed) -> set[str]:
    return set(share.reached(patterns, listed))


@pytest.mark.parametrize(
    ("pattern", "granted"),
    [
        ("*", True),
        ("@srv", True),
        ("@srv/one", True),
        ("@srv/o*", True),
        ("@s?v", True),
        ("@mcp", True),
        ("@*", True),
        ("one", True),
        ("mcp_srv_one", True),
        ("mcp_*", True),
        ("@srv/two", False),
        ("@srv/t*", False),
        ("@srv2", False),
        ("@sr", False),
        ("@builtin", False),
        ("read", False),
    ],
)
def test_the_grant_is_read_as_the_engine_reads_it(pattern, granted):
    assert share.reached(("read", pattern), ["srv::one"]) == ["srv::one"] * granted


class TestGroups:
    def test_a_member_never_sees_more_than_its_own_engine_would_show(self):
        """Every group of 200 made-up rosters, checked tool by tool."""
        rng = random.Random(20261224)
        servers = {f"s{n}": [f"t{i}" for i in range(6)] for n in range(5)}
        for _ in range(200):
            surfaces = {}
            for n in range(rng.randint(2, 14)):
                picks = [
                    f"@{s}/{t}" for s, ts in servers.items() for t in ts if rng.random() < 0.15
                ]
                whole = [f"@{s}" for s in servers if rng.random() < 0.3]
                own = frozenset(p[1:].replace("/", "::") for p in picks)
                kind = rng.choice((share.LOADER, share.DEFERS, share.DIRECT))
                surfaces[f"a{n}"] = share.Surface(kind, own, tuple(picks + whole))
            lists = share.groups(surfaces)
            assert lists.keys() == surfaces.keys()
            for name, mine in surfaces.items():
                assert _up_front(mine.reach, lists[name]) == mine.own and mine.fits(lists[name])
            assert lists == share.groups(dict(reversed(surfaces.items())))

    def test_agents_that_do_not_disturb_each_other_make_one_group(self):
        def picks(*names):
            return share.Surface(
                share.DEFERS,
                frozenset(f"srv::{n}" for n in names),
                tuple(f"@srv/{n}" for n in names),
            )

        surfaces = {"a": picks("one"), "b": picks("two", "three"), "c": picks()}
        assert set(share.groups(surfaces).values()) == {
            frozenset({"srv::one", "srv::two", "srv::three"})
        }
        surfaces["whole"] = share.Surface(share.DEFERS, frozenset(), ("@srv",))
        lists = share.groups(surfaces)
        assert lists["whole"] == frozenset() and len(set(lists.values())) == 2


class TestTheInstalledAgents(_Admitted):
    @pytest.fixture(autouse=True)
    def _roster(self, _world):
        self.specs.clear()
        self.specs.update(
            {
                "one": self.spec(tools=["read", "@srv/one"]),
                "two": self.spec(tools=["read", "@srv/two", "@other/x"]),
                "whole": self.spec(tools=["read", "@srv"]),
            }
        )

    def listed(self, agent: str, n: int = 1) -> set[str]:
        return set(share._listed(self.surface(agent, n)))

    def test_two_lists_become_one_and_the_disturbed_agent_keeps_its_own(self):
        assert self.surface("one") == self.surface("two")
        assert self.listed("one") == {"srv::one", "srv::two", "other::x"}
        assert self.listed("whole") == set()

    def test_an_edited_agent_moves_the_joined_list_and_running_engines_serve_on(self):
        before = self.surface("one")
        self.specs["two"] = self.spec(tools=["read", "@srv/new"])
        after = self.surface("two")
        assert after != before and self.listed("two") == {"srv::one", "srv::new"}
        # The engine of the earlier list still fits the agent nobody edited.
        old = share.deferral_surface(_ON, "one", "/work", _CHAT.format(2), (before,))
        assert old == before
        assert share.deferral_surface(_ON, "two", "/work", _CHAT.format(3), (before,)) == after
        # With both running, the installed agents' list comes first.
        assert share.deferral_surface(_ON, "one", "/work", _CHAT.format(4), (before, after)) == (
            after
        )

    def test_the_engine_that_may_still_hold_a_chat_may_differ_in_its_list_alone(self):
        """One of another kind or other thresholds defers by another rule, and any other field
        is what the process runs under."""
        mine, joined = self.surface("whole"), self.surface("one")

        def key(text: str, **fields: Any) -> Any:
            provider = _PlacementProvider(backend=ACP_BACKEND_KAS)
            fields |= {"spec_generation": text, "tool_surface_pinned": True}
            return make_placement(provider=provider, **fields).key

        def same(text: str, **fields: Any) -> bool:
            return share.same_but_the_list(key(mine), key(text, **fields))

        assert joined != mine and same(mine) and same(joined)
        later = ToolSearchSettings(enabled=True, min_pct=7)
        assert not same(share.deferral_surface(later, "one", "/work", _CHAT.format(2), ()))
        assert not same(joined.replace(share.DEFERS, share.DIRECT, 1))
        assert not same(joined, sandbox_mode="off")
        # A key that holds its agent's spec holds no list.
        assert share.same_but_the_list(key("spec-1"), key("spec-1"))
        assert not share.same_but_the_list(key("spec-1"), key("spec-2"))

    def test_settings_edited_again_and_again_keep_a_bounded_number_of_reads(self):
        for pct in range(1, 3 * share._MAX_GROUPS):
            settings = ToolSearchSettings(enabled=True, min_pct=pct)
            assert share.deferral_surface(settings, "one", "/work", _CHAT.format(pct), ())
        assert len(share._GROUPS) == share._MAX_GROUPS
        assert (settings, True) in share._GROUPS

    def test_a_live_list_that_would_show_more_is_not_taken(self):
        live = self.surface("one")
        assert share.deferral_surface(_ON, "whole", "/work", _CHAT.format(2), (live,)) != live

    def test_a_file_of_the_chats_own_folder_joins_a_group_it_fits(self, monkeypatch):
        installed = dict(self.specs)
        monkeypatch.setattr(
            "kiro_crew.agent_discovery.list_agents",
            lambda *a, **k: [SimpleNamespace(name=n) for n in installed],
        )
        self.specs["local"] = self.spec(tools=["@srv/one"])
        assert self.surface("local") == self.surface("one")
        self.specs["local"] = self.spec(tools=["@srv/unlisted"])
        assert self.listed("local") == {"srv::unlisted"}
        # A list of another kind is no engine's it could join: the first of its own kind is.
        installed["kirocrew"] = self.specs["kirocrew"] = self.spec(
            tools=["tool_search", "@kirocrew-core"]
        )
        self.specs["local"] = self.spec(tools=["@far"])
        assert self.surface("local") == self.surface("whole")

    @pytest.mark.parametrize(
        ("child", "together"),
        [(["read"], True), (["@srv"], False), (["@srv/one"], True), ("*", False)],
    )
    def test_a_sub_agent_started_there_sees_no_more_either(self, child, together):
        self.specs.clear()
        self.specs["child"] = self.spec(tools=child)
        self.specs["lead"] = self.spec(tools=["subagent", "@srv/one"], **_LISTS)
        self.specs["mate"] = self.spec(tools=["subagent", "@srv/two"], **_LISTS)
        self.specs["mate"]["toolsSettings"] = {"subagent": {"availableAgents": []}}
        assert self.surface("lead").startswith(share.SURFACE_PREFIX + share.DIRECT)
        assert (self.surface("lead") == self.surface("mate")) is together

    @pytest.mark.parametrize(
        "lead",
        [
            {"toolsSettings": {"subagent": {"availableAgents": ["nobody"]}}},
            {"tools": ["subagent", "@srv/one"]},
        ],
    )
    def test_a_sub_agent_whose_file_is_not_known_counts_as_reaching_everything(self, lead):
        self.specs["lead"] = self.spec(**{"tools": ["subagent", "@srv/one"], **lead})
        self.specs["mate"] = self.spec(tools=["subagent", "@srv/two"], **_LISTS)
        assert self.listed("lead") == {"srv::one"}

    def test_a_whole_server_grant_is_expanded_from_the_tools_crew_holds(self, monkeypatch):
        monkeypatch.setattr(
            runtime_spawn_launch, "_known_server_tool_names", {"srv": ["one", "two"]}.get
        )
        chat = "cron:job"  # no dashboard chat defers, so each lists all it reaches
        texts = {a: share.deferral_surface(_ON, a, "/work", chat) for a in self.specs}
        assert len(set(texts.values())) == 1
        assert share._listed(texts["whole"]) == {"srv::one", "srv::two", "other::x"}

    def _reads(self, monkeypatch) -> list[str]:
        """The threads the installed agents' files were read on, one entry per read."""
        read, real = [], share._installed

        def counted(*args):
            read.append(threading.current_thread().name)
            return real(*args)

        monkeypatch.setattr(share, "_installed", counted)
        return read

    def test_chats_starting_together_read_the_agent_files_once(self, monkeypatch):
        reads = self._reads(monkeypatch)
        self.specs["local"] = self.spec(tools=["@srv/one"])
        self.specs["local-2"] = self.spec(tools=["@srv/two"])
        installed = [SimpleNamespace(name=n) for n in ("one", "two", "whole")]
        monkeypatch.setattr("kiro_crew.agent_discovery.list_agents", lambda *a, **k: installed)
        together = threading.Barrier(9)

        def start(agent: str) -> str:
            together.wait(timeout=30)
            return self.surface(agent)

        with ThreadPoolExecutor(9) as pool:
            started = [pool.submit(start, a) for a in ["one", "two", "whole"] * 3]
            assert len({s.result(timeout=30) for s in started}) == 2
        assert len(reads) == 1
        # A file of a chat's own folder is on no such list: asked once, then known.
        for agent in ("local", "local-2") * 3:
            self.surface(agent)
        assert len(reads) == 3
        self.surface("one")
        assert len(reads) == 3

    def test_the_agent_files_are_read_off_the_event_loop(self, monkeypatch, tmp_path):
        reads = self._reads(monkeypatch)
        placed = self._resolved(monkeypatch, tmp_path, "one", 1)
        assert len(reads) == 1 and threading.main_thread().name not in reads
        first = self.engine("one")
        self.specs["one"] = self.spec(tools=["@srv/moved"])  # moves the placement
        second = self.engine("one", 7002)
        share._GROUPS.clear()
        reads.clear()
        assert asyncio.run(placed.place(spawner(first, second))) is second
        assert len(reads) == 1 and threading.main_thread().name not in reads

    def _burst(self, monkeypatch, tmp_path, agents, engines, first=1, web=frozenset()):
        """*agents*' chats placed one behind the other, their 20 servers each connecting."""
        monkeypatch.setattr(chat_share_fabric, "count_declared_servers", lambda *a: (20, web))
        spawn = spawner(*engines)
        shares = [
            self._resolved(monkeypatch, tmp_path, agent, n) for n, agent in enumerate(agents, first)
        ]
        return shares, [share.place(spawn) for share in shares]

    def _connected(self, shares, up: bool = True) -> None:
        for placed in shares:
            report = McpSessionReport()
            report.declared = tuple(f"s{n}" for n in range(20))
            report.still_starting = lambda names: () if up else names
            chat_share_fabric.mark_started(placed, SimpleNamespace(_mcp_report=report))

    def test_a_burst_of_one_group_spreads_and_a_later_chat_returns_to_the_first(
        self, monkeypatch, tmp_path
    ):
        engines = [self.engine("one", 7001 + n) for n in range(3)]
        agents = ["one", "two"] * 3
        shares, starts = self._burst(monkeypatch, tmp_path, agents, engines)
        assert len({s.key for s in shares}) == 1  # one list: any of these engines would do

        async def go():
            placed = [await start for start in starts]
            # Up, their servers still connecting: every engine is passed over.
            self._connected(shares, up=False)
            assert chat_share_fabric._live_surfaces() == ()
            self._connected(shares)
            assert chat_share_fabric._live_surfaces() == (shares[0].key.spec_generation,)
            return placed, await runtime_ownership.table().acquire(
                shares[0].key, _CHAT.format(9), spawner(), cap=16
            )

        placed, late = asyncio.run(go())
        first, second, third = engines
        assert placed == [first, first, second, second, third, third]
        assert late.runtime is first and late.joined

    def test_chats_together_go_where_their_web_servers_get_places(self, monkeypatch, tmp_path):
        engines = [self.engine("one", 7001 + n) for n in range(2)]
        web = frozenset(f"web-{n}" for n in range(WEB_SLOTS))
        _, starts = self._burst(monkeypatch, tmp_path, ["one"] * 2, engines, web=web)

        async def go():
            return [await start for start in starts]

        assert asyncio.run(go()) == engines

    def test_a_list_whose_engines_are_still_connecting_gives_way_to_another_that_fits(
        self, monkeypatch, tmp_path
    ):
        """An engine of an earlier list is idle, the current list's is loaded."""
        many = (40, frozenset())
        monkeypatch.setattr(chat_share_fabric, "count_declared_servers", lambda *a: many)
        old = self.engine("one", 7001)
        [early], [start] = self._burst(monkeypatch, tmp_path, ["one"], [old])
        self.specs["two"] = self.spec(tools=["read", "@srv/new"])
        new = self.engine("two", 7002)
        loaded = self._resolved(monkeypatch, tmp_path, "two", 2)
        loaded._servers = many

        async def go():
            await start
            self._connected([early])
            assert await loaded.place(spawner(new)) is new
            return chat_share_fabric._live_surfaces()

        live = asyncio.run(go())
        assert live == (early.key.spec_generation,) != (loaded.key.spec_generation,)
        ask = share.deferral_surface(_ON, "one", "/work", _CHAT.format(3), live)
        assert ask == early.key.spec_generation
        # The edited agent does not fit the idle one: its own list, on a new engine.
        ask = share.deferral_surface(_ON, "two", "/work", _CHAT.format(4), live)
        assert ask == loaded.key.spec_generation

    def _handshaken(self, monkeypatch, agent: str, placed: str) -> AcpRuntime:
        monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
        rt = AcpRuntime(acp_backend=ACP_BACKEND_KAS, founder_session_key=_CHAT.format(1))
        rt._agent, rt._tool_search, rt._work_dir = agent, _ON, "/work"
        rt._harness.bundle_engine_version = "0.66.179-node22.23.4"
        with share.founding(placed):
            asyncio.run(rt._handshake_client_capabilities())
        return rt

    def test_the_engine_is_sent_the_list_it_was_placed_under(self, monkeypatch):
        placed = self.surface("one")
        assert share.surface_of(self._handshaken(monkeypatch, "one", placed)) == placed

    def test_a_desktop_chat_s_engine_keeps_its_tools_loaded_whatever_list_it_is_keyed_by(
        self, monkeypatch
    ):
        """A joined list without its tools does not fit it, so its own goes out."""
        self.specs["one"] = self.spec(tools=["read", "@srv/one", "@kirocrew-computer"])
        placed = self.surface("one")
        own = share._listed(share.surface_of(self._handshaken(monkeypatch, "one", "")))
        monkeypatch.setattr(runtime_spawn_launch, "is_desktop_chat_key", lambda _key: True)
        sent = share._listed(share.surface_of(self._handshaken(monkeypatch, "one", placed)))
        mounted = {i for i in DESKTOP_CHAT_TOOLS if i.startswith("kirocrew-computer::")}
        assert mounted and not own & mounted
        assert sent == own | mounted

    def test_the_founding_engine_reads_the_list_its_chat_is_keyed_by(self):
        """Through the table, whose founding may run on a task of its own."""
        read: list[str] = []
        engine = self.engine("one")

        async def spawn():
            async def handshake():
                read.append(share._FOUNDING.get())

            await asyncio.create_task(handshake())
            return engine

        placed = self.placement("one", 1)
        assert asyncio.run(placed.place(spawn)) is engine
        assert read == [placed.key.spec_generation] and share._FOUNDING.get() == ""

    @pytest.mark.parametrize("moved_to", [["@srv"], ["tool_search"]])
    def test_a_spec_that_moved_is_sent_its_own_list_and_the_engine_closes(
        self, monkeypatch, moved_to
    ):
        placed = self.surface("one")
        self.specs["one"] = self.spec(tools=moved_to)
        rt = self._handshaken(monkeypatch, "one", placed)
        assert share._listed(share.surface_of(rt)) == set()
        assert share.surface_of(rt) != placed

    def test_a_sub_agents_file_that_moved_closes_it_too(self, monkeypatch):
        """That sub-agent runs on this engine, and would see the other agent's tool."""
        self.specs["child"] = self.spec(tools=["read"])
        self.specs["lead"] = self.spec(tools=["subagent", "@srv/one"], **_LISTS)
        self.specs["mate"] = self.spec(tools=["subagent", "@srv/two"], **_LISTS)
        placed = self.surface("lead")
        assert share._listed(placed) == {"srv::one", "srv::two"}
        self.specs["child"] = self.spec(tools=["@srv/two"])
        rt = self._handshaken(monkeypatch, "lead", placed)
        assert share._listed(share.surface_of(rt)) == {"srv::one"}

    def test_chats_of_two_agents_run_on_one_engine_and_the_third_on_its_own(self):
        first, second = self.engine("one"), self.engine("whole", 7002)
        spawn = spawner(first, second)

        async def go():
            return [
                await self.placement(agent, n).place(spawn)
                for n, agent in enumerate(["one", "two", "one", "whole", "whole"], 1)
            ]

        assert asyncio.run(go()) == [first, first, first, second, second]
        assert set(chat_share_fabric._live_surfaces()) == {
            self.surface("one"),
            self.surface("whole"),
        }

    def test_the_confirmation_keeps_a_list_that_still_fits(self):
        """Another agent was installed during the placement: this chat is not moved."""
        placed = self.placement("one", 1)
        del placed._read_confirmation
        placed._provider._tool_search_settings = lambda: _ON
        self.specs["late"] = self.spec(tools=["@srv/late"])
        assert placed._deferral_key() == placed.key.spec_generation != self.surface("late")


class TestAChildOnItsChatsEngine(_Specs):
    """A ``spawn_run`` sub-agent or a workflow step runs under the engine's list too."""

    def _asked(self, child: dict[str, Any], *, parent: str = "lead", loader: bool = False) -> bool:
        self.specs.clear()
        self.specs["lead"] = self.spec(tools=["subagent", "@srv/one"])
        self.specs["child"] = child
        rt = SimpleNamespace(
            _tool_search=_ON,
            defers_mcp_tools=False,
            _tool_search_wire=share.kas_client_meta_settings(
                _ON, loader_granted=loader, never_defer=["srv::one", "far::two"]
            ),
        )
        return share.child_outgrows(
            rt, (parent, "/work", _CHAT.format(1)), ("child", "/work", "subagent:1")
        )

    @pytest.mark.parametrize(
        ("tools", "outgrows"),
        [
            (["read", "@srv"], False),  # its chat's own engine shows it that one too
            (["@far/two"], False),  # its own engine would
            (["@far"], True),
            (["tool_search", "@far"], True),
            ("*", True),
        ],
    )
    def test_it_rides_only_when_the_joined_list_shows_it_no_more(self, tools, outgrows):
        assert self._asked(self.spec(tools=tools)) is outgrows

    @pytest.mark.parametrize("names_loader", [True, False])
    def test_a_loader_it_names_keeps_a_servers_tools_behind_it(self, monkeypatch, names_loader):
        """Without one its own engine has every tool Crew knows of the server up front."""
        known = {"srv": ("one",), "far": ("one", "two")}
        monkeypatch.setattr(runtime_spawn_launch, "_known_server_tool_names", known.get)
        child = self.spec(
            tools=["@far", *["tool_search"] * names_loader], mcpServers={"far": {"command": "x"}}
        )
        assert self._asked(child) is names_loader

    def test_an_unreadable_one_takes_its_own(self):
        assert self._asked(self.spec(tools=["@far"]), parent="gone") is True

    def test_on_a_loaders_engine_every_one_rides(self):
        """Its list is a few job tools: an engine of the child's own would cost more."""
        assert self._asked(self.spec(tools="*"), loader=True) is False

    @pytest.mark.parametrize("outgrows", [True, False])
    def test_the_verdict_asks_it(self, monkeypatch, outgrows):
        monkeypatch.setattr(share, "child_outgrows", lambda *a: outgrows)
        monkeypatch.setattr(fabric_session_verdict, "read_engine_native", lambda *a: Tri.NO)
        runtime = SimpleNamespace(acp_backend=ACP_BACKEND_KAS, _agent="lead", _work_dir="/work")
        provider = _PlacementProvider(backend=ACP_BACKEND_KAS)
        provider._client = SimpleNamespace(_runtime=runtime, _shared_runtime=True)
        provider._session_facts = SessionFacts(engine_native=Tri.NO)
        sessions = SimpleNamespace(get_provider=lambda key: provider)

        async def go():
            facts = await fabric_session_verdict.child_facts(
                sessions, "parent", "subagent:1", agent="child", work_dir="/work"
            )
            return fabric_session_verdict.ride_refusal(sessions, "parent", facts)

        assert bool(asyncio.run(go())) is outgrows

    @pytest.mark.parametrize(("silent", "rides"), [(WEB_SLOTS - 1, True), (WEB_SLOTS, False)])
    def test_the_verdict_asks_for_a_free_place_for_web_servers(self, silent, rides):
        """Every start waits for Kiro Crew's own web servers, which need one."""
        provider = _PlacementProvider(backend=ACP_BACKEND_KAS)
        sessions = SimpleNamespace(get_provider=lambda key: provider)

        async def go():
            chat = await _hanging("parent", silent, spawner(self.engine("agent-a")))
            provider._client = SimpleNamespace(
                _runtime=chat.runtime, _shared_runtime=True, _runtime_lease=chat.lease
            )
            return fabric_session_verdict.ride_refusal(sessions, "parent", None)

        assert (asyncio.run(go()) == "") is rides


def test_no_engine_no_live_list(runtime_fabric_on, fresh_table):
    assert runtime_ownership.table().live_keys() == [] == list(chat_share_fabric._live_surfaces())


class TestThePassOverTheInstalledAgents(_Gate):
    """Real agent files. Counted, never timed: at a gateway's start each repeated read is
    paid while the first chats wait."""

    @pytest.fixture(autouse=True)
    def _files(self, _clear, _floor_monkeypatch, runtime_fabric_on, tmp_path):
        self.folder = tmp_path / "agents"
        self.folder.mkdir()
        mp = _floor_monkeypatch
        mp.setattr(paths_mod, "kiro_agents_dir", lambda: self.folder)
        mp.setattr(chat_runtime_sharing_fabric, "_bundle_engine_version", lambda: "0.66.179")
        for n in range(12):
            self.write(f"agent-{n}", tools=["read", f"@srv/t{n}"])
        self.write("lead", tools=["subagent", "@srv/lead"], **_agents("agent-1", "agent-2"))

    def write(self, name: str, **fields: Any) -> None:
        spec = {"name": name, "description": name, "prompt": "p", "includeMcpJson": False}
        spec |= {"mcpServers": {"srv": {"command": "x"}}, **fields}
        # Named apart from what it declares, so only a scan of the folder finds it.
        path = self.folder / f"pkg-{name}.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        old = time.time() - 60
        os.utime(path, (old, old))

    def counted(self, monkeypatch, owner: Any, name: str) -> list[Any]:
        calls, real = [], getattr(owner, name)

        def count(*args: Any, **kwargs: Any) -> Any:
            calls.append(args)
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, count)
        return calls

    def test_it_reads_each_file_and_each_shared_answer_once(self, monkeypatch):
        files = self.counted(monkeypatch, agent_discovery, "_read_agent_spec")
        settings = self.counted(monkeypatch, kas_engine_loader, "_server_named_as_a_loader_tag")
        dashboard = self.counted(monkeypatch, kas_engine_loader, "_is_dashboard_chat")
        engine = self.counted(monkeypatch, chat_runtime_sharing_fabric, "_bundle_engine_version")
        found = share._installed(_ON, _CHAT.format(1))
        assert len(found) == 13
        # Once for the list of agents and once for the look-up of every name.
        assert len(files) == 2 * len(list(self.folder.iterdir()))
        assert len(settings) == len(engine) == 1
        assert len(dashboard) == 2  # the kind of chat, then the gate's own row

    def test_its_answers_are_the_ones_each_chat_gets_for_itself(self, monkeypatch):
        """The pass asks the gate row by row; a chat asks the gate."""
        self.write("tag", mcpServers={"mcp-disclosure": {"command": "x"}}, tools=["@srv"])
        self.write("whole", tools=["read", "@srv"])
        self.write("shut", tools=["read", "@srv/a"], excludedTools=["tool_load"])
        self.write("loader", tools=["tool_search", "@srv"])
        self.write("none", tools=[])
        monkeypatch.setattr(
            runtime_spawn_launch, "_known_server_tool_names", {"srv": ["a", "b"]}.get
        )
        for chat in (_CHAT.format(1), "cron:job"):
            found = share._installed(_ON, chat)
            names = [p.stem.removeprefix("pkg-") for p in self.folder.iterdir()]
            alone = {name: share._surface(_ON, name, None, chat) for name in names}
            assert found == {name: s for name, s in alone.items() if s is not None}
            assert {"tag", "whole", "shut", "lead"} <= found.keys() and "none" in alone
            loaders = {name for name, surface in found.items() if surface.kind == share.LOADER}
            assert loaders == {"loader"}
        assert {surface.kind for surface in found.values()} == {share.DIRECT, share.LOADER}

    def test_an_edit_makes_only_that_agents_answer_again(self, monkeypatch):
        share._installed(_ON, _CHAT.format(1))
        made = self.counted(monkeypatch, share, "_made")
        assert len(share._installed(_ON, _CHAT.format(2))) == 13 and made == []
        self.write("agent-3", tools=["read", "@srv/edited"])
        found = share._installed(_ON, _CHAT.format(3))
        assert [call[0] for call in made] == ["agent-3"]
        assert "srv::edited" in found["agent-3"].own
        # What an agent's sub-agent reaches is among what its answer was made from.
        self.write("agent-1", tools=["read", "@srv"])
        found = share._installed(_ON, _CHAT.format(4))
        assert sorted(call[0] for call in made[1:]) == ["agent-1", "lead"]
        assert "@srv" in found["lead"].reach
        (self.folder / "pkg-agent-5.json").unlink()
        assert "agent-5" not in share._installed(_ON, _CHAT.format(5))
        assert (True, "agent-5") not in share._LAST

    def test_tool_names_learned_since_are_in_the_next_answer(self, monkeypatch):
        """An agent none of whose tools wait lists each one Crew knows of a whole server."""
        known: dict[str, tuple[str, ...]] = {}
        monkeypatch.setattr(runtime_spawn_launch, "_known_server_tool_names", known.get)
        self.write("whole", tools=["@srv"])
        before = share._installed(_ON, "cron:job")["whole"].own
        known["srv"] = ("a", "b")
        after = share._installed(_ON, "cron:job")["whole"].own
        assert after - before == {"srv::a", "srv::b"}

    @pytest.mark.parametrize("enabled", [True, False])
    def test_a_chat_after_the_gateways_start_reads_no_other_agent(self, monkeypatch, enabled):
        cfg = SimpleNamespace(
            tool_search=enabled,
            tool_search_min_pct=5,
            tool_search_min_tokens=50_000,
            acp_backend=ACP_BACKEND_KAS,
        )
        asyncio.run(warm_tool_lists(cfg))
        passes = self.counted(monkeypatch, share, "_installed")
        settings = ToolSearchSettings(enabled, 5, 50_000)
        text = share.deferral_surface(settings, "agent-4", "/work", _CHAT.format(1))
        # Turned off, no agent defers, and ``lead`` keeps its sub-agents' two tools apart.
        assert {f"srv::t{n}" for n in range(3, 12)} <= share._listed(text) and passes == []

    def test_a_gateway_with_no_use_for_them_reads_nothing(self, monkeypatch):
        passes = self.counted(monkeypatch, share, "_installed")
        cfg = {"tool_search": True, "tool_search_min_pct": 5, "tool_search_min_tokens": 1}
        asyncio.run(warm_tool_lists(SimpleNamespace(acp_backend="claude", **cfg)))
        assert passes == [] and share._GROUPS == {}

    def test_a_failure_at_the_start_leaves_it_to_the_first_chat(self, monkeypatch):
        with monkeypatch.context() as broken:
            broken.setattr(share, "_installed", lambda *a: 1 / 0)
            cfg = SimpleNamespace(tool_search=True, tool_search_min_pct=5)
            cfg.tool_search_min_tokens, cfg.acp_backend = 50_000, ACP_BACKEND_KAS
            asyncio.run(warm_tool_lists(cfg))
        assert share._GROUPS == {}
        assert share._listed(share.deferral_surface(_ON, "agent-4", "/work", _CHAT.format(1)))


def _agents(*names: str) -> dict[str, Any]:
    return {"toolsSettings": {"subagent": {"availableAgents": list(names)}}}
