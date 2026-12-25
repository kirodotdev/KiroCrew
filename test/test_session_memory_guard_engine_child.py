"""The memory guard's tier 3: a process the agent process itself started (rfc §4.2).

An ``rg`` the engine runs, or a tool command its shell exec'd into, roots no tier-1
or tier-2 tree (rfc §2.4). These pin that such a process is a candidate on both triggers, that the
engine, the gateway, an MCP server and anything outside Crew never are, and that
tier-1 and tier-2 trees are chosen as before. Fake process views throughout.
"""

from __future__ import annotations

import asyncio

import pytest
from test_session_memory_guard import GATEWAY, FakeHost, FakeManager, _shell_tree, _status
from test_session_memory_guard_fall import (  # noqa: F401 -- ``host`` and ``stops`` are fixtures
    _ample,
    _Host,
    host,
    stops,
)

from kiro_crew import session_memory_guard
from kiro_crew.session_memory_guard import (
    TIER_TOOL,
    Candidate,
    pick,
    pick_growing,
    scan,
)

#: The tier's name as the guard's log line carries it, spelled here so the tests
#: also run, and fail, against a guard that has no such tier.
TIER_ENGINE_CHILD = "engine-child"
#: The live shape: the runtime (Crew's sandbox launcher) runs the KAS node as its
#: only child, and that node is the engine.
ENGINE = b"/kas/node/bin/node\x00--experimental-wasm-modules\x00/kas/dist/server/acp-server.js"
RG = b"/kas/node_modules/@vscode/ripgrep/bin/rg\x00--json\x00needle"
MCP = b"/home/u/.toolbox/bin/builder-mcp\x00--skill-name-filter\x00*"


def _engine(fake: FakeHost, runtime: int = 100, engine: int = 101) -> int:
    fake.add(runtime, b"/venv/bin/python\x00-I\x00-S\x00kirocrew_sandbox_1.py\x00node")
    fake.unmarked.add(runtime)
    fake.add(engine, ENGINE, 900.0, runtime)
    fake.unmarked.add(engine)
    return engine


def _rg(fake: FakeHost, pid: int, mb: float, parent: int) -> int:
    fake.add(pid, RG, mb, parent)
    fake.unmarked.add(pid)  # the engine runs rg itself: no shell, no marker
    return pid


def _tiers(found: list[Candidate]) -> list[tuple[str, int]]:
    return sorted((c.tier, c.root_pid) for c in found)


class TestScan:
    def test_each_rg_the_engine_runs_is_its_own_candidate_and_the_engine_none(self) -> None:
        fake = FakeHost()
        engine = _engine(fake)
        _rg(fake, 110, 6000.0, engine)
        _rg(fake, 111, 300.0, engine)
        fake.add(120, MCP, 9000.0, engine)  # a user MCP server no MCP predicate names
        fake.unmarked.add(120)
        found = scan({100: "chat-a"}, frozenset({100, GATEWAY}), fake.view())
        assert _tiers(found) == [(TIER_ENGINE_CHILD, 110), (TIER_ENGINE_CHILD, 111)]
        assert all(c.procs == 1 for c in found)  # the leaf alone, never the engine
        chosen = pick(found, {}, 0.0)
        assert chosen is not None and chosen.root_pid == 110 and chosen.label == "rg"

    def test_many_small_rg_under_the_floor_stop_nothing(self) -> None:
        fake = FakeHost()
        engine = _engine(fake)
        for pid in range(110, 142):
            _rg(fake, pid, 400.0, engine)
        found = scan({100: "chat-a"}, frozenset({100}), fake.view())
        assert len(found) == 32
        assert pick(found, {}, 0.0) is None  # 12.8 GB in all, each under 512 MB

    def test_one_big_rg_among_many_small_is_picked(self) -> None:
        fake = FakeHost()
        engine = _engine(fake)
        for pid in range(110, 141):
            _rg(fake, pid, 400.0, engine)
        _rg(fake, 141, 7000.0, engine)
        chosen = pick(scan({100: "chat-a"}, frozenset({100}), fake.view()), {}, 0.0)
        assert chosen is not None and chosen.root_pid == 141

    def test_a_tool_command_the_shell_execd_is_one_tree_with_what_it_started(self) -> None:
        # ``zsh -c 'python direct.py'`` runs as python with the shell tool's marker; the
        # test engine it starts and that engine's rg children are its tree.
        fake = FakeHost()
        engine = _engine(fake)
        fake.add(110, b"/venv/bin/python\x00direct.py", 60.0, engine)
        fake.add(111, ENGINE, 400.0, 110)
        for pid in (112, 113):
            _rg(fake, pid, 4000.0, 111)
        found = scan({100: "chat-a"}, frozenset({100}), fake.view())
        assert _tiers(found) == [(TIER_ENGINE_CHILD, 110)]
        assert found[0].procs == 4 and found[0].targets[-1] == (110, "s110")

    def test_a_detached_tool_command_is_in_reach(self) -> None:
        fake = FakeHost()
        _engine(fake)
        fake.add(400, b"/venv/bin/python\x00direct.py", 60.0, 1)  # reparented to init
        _rg(fake, 401, 5000.0, 400)
        fake.left[100] = [400, 401]
        found = scan({100: "chat-a"}, frozenset({100}), fake.view())
        assert [(c.tier, c.root_pid, c.procs) for c in found] == [(TIER_ENGINE_CHILD, 400, 2)]

    def test_an_inherited_marker_makes_no_process_a_root(self) -> None:
        # A gateway started from an agent's shell passes KIRO_SESSION_ID to every
        # runtime, engine and MCP server below it: only rg is still a root.
        fake = FakeHost()
        engine = _engine(fake)
        fake.unmarked.clear()
        fake.add(120, MCP, 9000.0, engine)
        fake.add(400, MCP, 9000.0, 1)  # a detached one
        fake.left[100] = [400]
        _rg(fake, 130, 6000.0, engine)
        found = scan({100: "chat-a"}, frozenset({100}), fake.view())
        assert _tiers(found) == [(TIER_ENGINE_CHILD, 130)]

    def test_the_engine_gateway_and_outside_processes_are_never_candidates(self) -> None:
        fake = FakeHost()
        engine = _engine(fake)
        fake.procs[engine] = (ENGINE, 9000.0, [])
        fake.unmarked.difference_update({100, engine})  # the engine inherits the marker
        _rg(fake, 300, 9000.0, 1)  # the user's own terminal: no session above
        _rg(fake, GATEWAY, 9000.0, engine)  # the gateway's pid, protected
        found = scan({100: "chat-a"}, frozenset({100, GATEWAY}), fake.view())
        assert found == []

    def test_an_rg_below_an_mcp_server_or_a_grandchild_shell_is_out_of_reach(self) -> None:
        fake = FakeHost()
        engine = _engine(fake)
        fake.add(120, MCP, 50.0, engine)
        fake.unmarked.add(120)
        _rg(fake, 121, 9000.0, 120)  # an MCP server's own rg: the server is no fake
        found = scan({100: "chat-a"}, frozenset({100}), fake.view())
        assert found == []

    def test_an_rg_inside_a_shell_tree_stays_in_that_tier_2_tree(self) -> None:
        fake = FakeHost()
        engine = _engine(fake)
        _shell_tree(fake, engine, 110, 600.0)
        _rg(fake, 112, 6000.0, 110)
        found = scan({100: "chat-a"}, frozenset({100}), fake.view())
        assert [(c.tier, c.root_pid, c.procs) for c in found] == [(TIER_TOOL, 110, 3)]

    def test_a_tier_2_tree_is_still_picked_before_a_larger_engine_child(self) -> None:
        fake = FakeHost()
        engine = _engine(fake)
        _shell_tree(fake, engine, 110, 600.0)
        _rg(fake, 120, 9000.0, engine)
        chosen = pick(scan({100: "chat-a"}, frozenset({100}), fake.view()), {}, 0.0)
        assert chosen is not None and chosen.tier == TIER_TOOL

    def test_an_rg_pid_recycled_after_the_walk_is_never_a_target(self) -> None:
        fake = FakeHost()
        engine = _engine(fake)
        _rg(fake, 110, 6000.0, engine)
        fake.parents[110] = 4242  # 110 exited; its pid is now another process's
        assert scan({100: "chat-a"}, frozenset({100}), fake.view()) == []


class TestPasses:
    @pytest.mark.parametrize("with_sibling", [False, True], ids=["sole-child", "sibling"])
    def test_critical_picks_a_marked_command_under_a_v2_harness(
        self, host: _Host, stops: list[Candidate], with_sibling: bool  # noqa: F811
    ) -> None:
        host.add(100, b"/venv/bin/python\x00-I\x00-S\x00kirocrew_sandbox_1.py")
        host.add(101, b"/usr/bin/kiro-cli\x00acp", 900.0, 100)
        host.unmarked.update({100, 101})
        host.add(110, b"/venv/bin/python\x00direct.py", 6000.0, 101)
        if with_sibling:
            host.add(120, MCP, 50.0, 101)
            host.unmarked.add(120)
        found = scan({100: "chat-a"}, frozenset({100, GATEWAY}), host.view())
        assert _tiers(found) == [(TIER_ENGINE_CHILD, 110)]
        manager = FakeManager({"chat-a": 100})
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _status(), None, "critical"))
        assert [(c.tier, c.root_pid, c.targets) for c in stops] == [
            (TIER_ENGINE_CHILD, 110, ((110, "s110"),))
        ]

    def test_fall_stops_the_rg_that_grew_most_and_tells_its_chat(
        self, host: _Host, stops: list[Candidate]  # noqa: F811
    ) -> None:
        engine = _engine(host)
        _rg(host, 110, 3000.0, engine)  # largest, steady
        _rg(host, 111, 700.0, engine)
        _rg(host, 112, 700.0, engine)
        host.grow[111] = 400.0
        host.grow[112] = 1500.0
        manager = FakeManager({"chat-a": 100})
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert [c.root_pid for c in stops] == [112]
        assert all(pid != engine for pid, _ in stops[0].targets)
        key, notice, summary = manager.told[0]
        assert key == "chat-a" and "`rg`" in notice and "falling fast" in notice
        assert summary is not None and "stopped rg" in summary

    def test_fall_skips_an_rg_that_exited_between_the_scans(
        self, host: _Host, stops: list[Candidate]  # noqa: F811
    ) -> None:
        engine = _engine(host)
        _rg(host, 110, 5000.0, engine)
        host.grow[110] = 3000.0
        # 110 exits during the wait: drop it before the second scan reads the host.
        real_view = host.view

        def view() -> session_memory_guard.ProcessView:
            if host.scans == 1:
                host.procs[engine][2].remove(110)
                del host.procs[110]
            return real_view()

        host.view = view  # type: ignore[method-assign]
        _rg(host, 111, 600.0, engine)
        host.grow[111] = 300.0
        manager = FakeManager({"chat-a": 100})
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _ample(), 5.0, "fall"))
        assert [c.root_pid for c in stops] == [111]

    def test_critical_stops_the_largest_rg_and_the_engine_stays(
        self, host: _Host, stops: list[Candidate]  # noqa: F811
    ) -> None:
        engine = _engine(host)
        _rg(host, 110, 2000.0, engine)
        _rg(host, 111, 8000.0, engine)
        manager = FakeManager({"chat-a": 100})
        asyncio.run(session_memory_guard.pressure_reclaim(manager, _status(), None, "critical"))
        assert [(c.tier, c.root_pid, c.targets) for c in stops] == [
            (TIER_ENGINE_CHILD, 111, ((111, "s111"),))
        ]
        key, notice, _summary = manager.told[0]
        assert key == "chat-a" and "critically low" in notice and "`rg`" in notice


def test_a_reused_rg_pid_counts_as_new_on_fall() -> None:
    # Same pid, another start identity: the tree is new, so all of it is growth.
    before = Candidate("k", 100, TIER_ENGINE_CHILD, 110, "s110", "rg", 600, 1, ((110, "s110"),))
    after = Candidate("k", 100, TIER_ENGINE_CHILD, 110, "t110", "rg", 600, 1, ((110, "t110"),))
    assert pick_growing([before], [after]) == (after, 600)
