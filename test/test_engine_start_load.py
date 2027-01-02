"""Chats that connect many MCP servers start on more engines; few-server chats as before.

An engine rebuilds a session's tool list on its one thread at each server that connects,
so the lease table bounds the servers connecting on an engine beside the starts in flight
(``engine_start_load_fabric``). A start's servers count until the session's own MCP report
says none is connecting, or its lease goes. Web servers wait in a queue of their own there, and
one that never answers keeps its place for minutes, so a start goes only where such ones leave room.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from runtime_fabric_fakes import LiveRuntime, runtime_spawner

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import engine_start_load_fabric as load
from kiro_crew import runtime_death
from kiro_crew import runtime_recovery_fabric as recovery
from kiro_crew.acp.declared_server_count_fabric import count_declared_servers
from kiro_crew.acp.kas_mcp_session_scope import share_parent_scope
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.types import METHOD_KAS_MCP_STATUS, JsonRpcMessage
from kiro_crew.mcp_gateway.http_session import note_http_session
from kiro_crew.testing.wait import async_wait_until, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

MANY = load.SERVERS_AHEAD + 1


@pytest.fixture(autouse=True)
def table(_floor_monkeypatch):
    now = [1000.0]
    _floor_monkeypatch.setattr(rof, "_now", lambda: now[0])
    _floor_monkeypatch.setattr(rof, "burst_processes", lambda: 4)
    ro._reset_for_tests()
    yield now
    ro._reset_for_tests()


def _report(*connecting: str) -> McpSessionReport:
    report = McpSessionReport()
    report.declared = tuple(connecting)
    report.still_starting = lambda names: tuple(n for n in names if n in left)  # type: ignore[method-assign]
    left = set(connecting)
    report.settle = lambda *names: (left.difference_update(names), report._announce())  # type: ignore[attr-defined]
    return report


async def _start(key: str, servers: int, spawn, web: frozenset[str] = frozenset()):
    with load.arriving(servers, web):
        return await ro.table().acquire("k", f"dashboard:chat-{key}-1", spawn, cap=16)


def _web(count: int) -> frozenset[str]:
    return frozenset(f"web-{n}" for n in range(count))


def _kas_lists(placed, names, status: str = "connecting") -> McpSessionReport:
    """KAS's status frame for the session of *placed*: each of *names* is *status*."""
    runtime = placed.runtime
    if not hasattr(runtime, "_session_mcp_reports"):
        runtime._session_mcp_reports = {}
    report = runtime._session_mcp_reports.get(placed.lease)
    if report is None:
        report = runtime._session_mcp_reports[placed.lease] = McpSessionReport()
        report.begin_session([])
        report.began_at, report.declared = rof._now(), tuple(sorted(names))
    servers = [{"name": name, "status": status} for name in sorted(names)]
    report.fold_frame(JsonRpcMessage(method=METHOD_KAS_MCP_STATUS, params={"servers": servers}))
    return report


async def _hanging(key: str, count: int, spawn):
    """A chat whose *count* web servers accept the connection and never answer."""
    placed = await _start(key, count + 2, spawn, _web(count))
    ro.table().mark_started(placed.lease, _kas_lists(placed, _web(count)))
    return placed


def _engines(placed) -> int:
    return len({id(p.runtime) for p in placed})


@pytest.mark.parametrize("servers", [0, 3, 7, load.SERVERS_AHEAD // (rof.START_BURST - 1)])
def test_a_burst_of_chats_with_few_servers_opens_no_more_engines(servers):
    async def run():
        spawn = runtime_spawner()
        return await asyncio.gather(*(_start(str(i), servers, spawn) for i in range(8)))

    assert _engines(asyncio.run(run())) == 8 // rof.START_BURST


def test_chats_with_many_servers_start_on_an_engine_each():
    async def run():
        spawn = runtime_spawner()
        return await asyncio.gather(*(_start(str(i), MANY, spawn) for i in range(4)))

    assert _engines(asyncio.run(run())) == 4


def test_two_chats_with_the_measured_servers_share_an_engine():
    """32 servers a chat: the second waits behind one start's work, a third would behind two."""

    async def run():
        spawn = runtime_spawner()
        return await asyncio.gather(*(_start(str(i), 32, spawn) for i in range(7)))

    assert _engines(asyncio.run(run())) == 4


def test_the_servers_count_until_the_report_says_none_connects():
    """The session is up while its own servers still connect: the engine is as busy as before."""

    async def run():
        spawn = runtime_spawner()
        placed = [await _start(str(i), MANY, spawn) for i in range(4)]
        assert _engines(placed) == 4
        reports = [_report(*(f"s{n}" for n in range(MANY))) for _ in placed]
        for got, report in zip(placed, reports):
            ro.table().mark_started(got.lease, report)
        waiting = asyncio.ensure_future(_start("late", MANY, spawn))
        await async_wait_until(lambda: ro.table()._place_waiters)
        reports[2].settle(*(f"s{n}" for n in range(MANY - 1)))
        await async_wait_until(lambda: ro.table()._place_waiters and not waiting.done())
        reports[2].settle(f"s{MANY - 1}")
        late = await finished(waiting, "the waiting start")
        return placed, late

    placed, late = asyncio.run(run())
    assert late.runtime is placed[2].runtime


def test_a_hung_server_counts_as_one():
    async def run():
        spawn = runtime_spawner()
        first = await _start("0", MANY, spawn)
        ro.table().mark_started(first.lease, _report("hung"))
        return first, await _start("1", MANY, spawn)

    first, second = asyncio.run(run())
    assert second.runtime is first.runtime


@pytest.mark.parametrize(
    ("after", "came_up", "joins"),
    [
        (1.5, 12, True),  # 28 left at 0.19 s each: the arriving ones get a slot within 5 s
        (2.0, 12, False),  # at 0.25 s each they wait 6 s
        (3.0, 0, False),  # none up yet, so each takes longer than that
        (100.0, 37, True),  # three hang and leave a slot free
    ],
)
@pytest.mark.parametrize("hung_web", ["none", "its-own", "of-a-start-not-up"])
def test_a_chat_does_not_wait_behind_another_chats_slow_servers(
    table, after, came_up, joins, hung_web
):
    """Web servers change nothing, whoever brought them: they wait in a queue of their own."""
    web = _web(6) if hung_web == "its-own" else frozenset()

    async def run():
        spawn = runtime_spawner()
        first = await _start("0", 32 + len(web), spawn, web)
        if hung_web == "of-a-start-not-up":
            beside = await _start("beside", 6, spawn, _web(6))
            assert beside.runtime is first.runtime
        report = _report(*(f"s{n}" for n in range(40)), *web)
        report.settle(*(f"s{n}" for n in range(4)))
        ro.table().mark_started(first.lease, report)
        table[0] += after
        report.settle(*(f"s{n}" for n in range(4, came_up)))
        return first, await _start("1", 5, spawn)

    first, second = asyncio.run(run())
    assert (second.runtime is first.runtime) is joins


def test_the_queue_is_timed_from_when_it_began(table):
    """A second session's servers join the queue that stands; after a hung server alone,
    which leaves slots free, a new queue is timed from its own start."""

    async def run(first_left: int):
        ro._reset_for_tests()
        spawn = runtime_spawner()
        one, two = await _start("0", 20, spawn), await _start("1", 10, spawn)
        assert one.runtime is two.runtime
        early = _report(*(f"a{n}" for n in range(20)))
        ro.table().mark_started(one.lease, early)
        table[0] += 20.0
        early.settle(*(f"a{n}" for n in range(first_left, 20)))
        late = _report(*(f"b{n}" for n in range(10)))
        ro.table().mark_started(two.lease, late)
        table[0] += 1.0
        late.settle("b0", "b1", "b2", "b3")
        return (await _start("2", 5, spawn)).runtime is one.runtime

    assert asyncio.run(run(1)) is True
    assert asyncio.run(run(12)) is False


@pytest.mark.parametrize(
    ("servers", "came_up", "opens"),
    [
        (20, 0, True),  # 3 s and more each, four at a time: some 13 s for the 17 ahead
        (20, 4, False),  # quicker: 12 s for the 13 ahead would be 9 s
        (0, 0, False),  # no server of its own waits there, only the chat for a start place
    ],
)
def test_a_chat_back_from_a_dead_engine_waits_for_slow_servers_only_so_long(
    table, monkeypatch, servers, came_up, opens
):
    """Its wave has its one engine, so it waits there, but not behind slow servers for good."""
    monkeypatch.setattr(recovery, "_now", lambda: table[0])
    monkeypatch.setattr(recovery, "WAIT_RECHECK_SECS", 0.0)
    spawn = runtime_spawner()
    dead = LiveRuntime(0)
    chats = ("0", "1")
    runtime_death.announce(dead, reason="exit", expected=False, leases=2, acp_sessions=2)
    for chat in chats:
        recovery.note_lost_turn(dead, f"dashboard:chat-{chat}-1", chat)

    async def run():
        first = await _start("0", 20, spawn)
        report = _report(*(f"s{n}" for n in range(20)))
        ro.table().mark_started(first.lease, report)
        # Its start places are taken as well.
        others = [await _start(f"new {n}", 0, spawn) for n in range(rof.START_BURST)]
        assert _engines([first, *others]) == 1
        table[0] += 3.0
        report.settle(*(f"s{n}" for n in range(came_up)))
        second = asyncio.ensure_future(_start("1", servers, spawn))
        await async_wait_until(lambda: second.done() or ro.table()._place_waiters)
        waited = not second.done()
        if waited:
            report.settle(*(f"s{n}" for n in range(20)))
            for other in others:
                ro.table().mark_started(other.lease)
        return waited, first, await finished(second, "the second chat placed")

    waited, first, second = asyncio.run(run())
    assert (waited, second.runtime is first.runtime) == (not opens, not opens)


@pytest.mark.parametrize(
    ("after", "opens"),
    [
        (1.0, False),  # healthy ones are not up either by then
        (6.0, True),
    ],
)
def test_a_wave_opens_another_engine_where_web_servers_that_hang_fill_its_own(
    table, monkeypatch, after, opens
):
    """None of them comes up soon, so its next chat waits for no place there."""
    monkeypatch.setattr(recovery, "_now", lambda: table[0])
    monkeypatch.setattr(recovery, "WAIT_RECHECK_SECS", 0.0)
    spawn = runtime_spawner()
    dead = LiveRuntime(0)
    chats = ("0", "1", "2", "3")
    runtime_death.announce(dead, reason="exit", expected=False, leases=4, acp_sessions=4)
    for chat in chats:
        recovery.note_lost_turn(dead, f"dashboard:chat-{chat}-1", chat)

    async def run():
        placed = [await _hanging(chat, 5, spawn) for chat in chats[:3]]
        assert _engines(placed) == 1
        table[0] += after
        last = asyncio.ensure_future(_start("3", 7, spawn, _web(5)))
        await async_wait_until(lambda: last.done() or ro.table()._place_waiters)
        waited = not last.done()
        if waited:
            for got in placed:
                _kas_lists(got, _web(5), "connected")
        return waited, placed[0], await finished(last, "the last chat of the wave placed")

    waited, first, last = asyncio.run(run())
    assert (waited, last.runtime is first.runtime) == (not opens, not opens)


@pytest.mark.parametrize("up", [False, True])
def test_a_start_that_fails_or_leaves_frees_its_room_and_wakes_a_waiting_one(up):
    async def run():
        spawn = runtime_spawner()
        placed = [await _start(str(i), MANY, spawn) for i in range(4)]
        keeper = await _start("small", 0, spawn)  # keeps its engine once the start leaves
        gone = next(p for p in placed if p.runtime is keeper.runtime)
        if up:
            ro.table().mark_started(gone.lease, _report("a", "b", *map(str, range(MANY))))
        waiting = asyncio.ensure_future(_start("late", MANY, spawn))
        await async_wait_until(lambda: ro.table()._place_waiters)
        ro.table().mark_started(keeper.lease)
        await ro.table().release(gone.lease)
        return keeper, await finished(waiting, "the waiting start")

    keeper, late = asyncio.run(run())
    assert late.runtime is keeper.runtime


def test_a_cancelled_wait_on_a_launch_gives_its_servers_back():
    async def run():
        opened = asyncio.Event()
        plain = runtime_spawner()

        async def slow():
            await opened.wait()
            return await plain()

        first = asyncio.ensure_future(_start("0", 10, slow, _web(4)))
        await async_wait_until(lambda: ro.table()._foundings)
        second = asyncio.ensure_future(_start("1", 10, slow, _web(5)))
        [launch] = ro.table()._foundings
        await async_wait_until(lambda: (launch.servers, launch.web) == (20, 9))
        second.cancel()
        await asyncio.gather(second, return_exceptions=True)
        left = launch.servers, launch.web
        opened.set()
        await first
        return left

    assert asyncio.run(run()) == (10, 4)


def test_servers_that_never_come_up_hold_no_place_past_the_bound(table):
    async def run():
        spawn = runtime_spawner()
        first = await _start("0", MANY, spawn)
        ro.table().mark_started(first.lease, _report(*map(str, range(MANY))))
        table[0] += load._LONGEST_SECS
        return first, await _start("1", MANY, spawn)

    first, second = asyncio.run(run())
    assert second.runtime is first.runtime


@pytest.mark.parametrize("age", [60.0, 2 * load._LONGEST_SECS])
@pytest.mark.parametrize(
    ("chats", "own", "joins"),
    [
        (1, 20, True),  # five of its own hang too; the others give their place back at once
        (2, 5, True),
        (3, 0, True),  # one place is left for Kiro Crew's own servers, which every start waits for
        (3, 1, False),
    ],
)
def test_web_servers_that_hang_keep_their_places_however_old_their_chat(
    table, chats, own, joins, age
):
    async def run():
        spawn = runtime_spawner()
        placed = [await _hanging(str(n), 5, spawn) for n in range(chats)]
        assert _engines(placed) == 1
        table[0] += age
        return placed[0], await _start("late", 2 + own, spawn, _web(own))

    first, late = asyncio.run(run())
    assert (late.runtime is first.runtime) is joins


def test_web_servers_tried_again_take_their_places_again(table):
    """A chat asks for its failed servers again at its next turns, long after it started."""

    async def run():
        spawn = runtime_spawner()
        placed = [await _hanging(str(n), 5, spawn) for n in range(3)]
        table[0] += 2 * load._LONGEST_SECS
        joined = []
        for statuses in (["failed"] * 3, ["connecting"] * 3, ["connecting", "failed", "failed"]):
            for got, status in zip(placed, statuses):
                _kas_lists(got, _web(5), status)
            joined.append(await _start(f"late {len(joined)}", 7, spawn, _web(5)))
            await ro.table().release(joined[-1].lease)
        return [got.runtime is placed[0].runtime for got in joined]

    assert asyncio.run(run()) == [True, False, True]


def test_a_sub_agent_takes_no_place_for_a_connection_of_its_chat():
    """KAS connects a chat to a server once in each folder it works in."""
    chat_key = "dashboard:chat-0-1"
    for child in ("subagent:1", "subagent:2"):
        share_parent_scope(child, chat_key)

    async def run():
        chat = await _hanging("0", 4, runtime_spawner())
        [entry] = ro.table()._entries

        def opens(session: str, key: str, folder: str, waits_for: int = 4) -> int:
            handle = SimpleNamespace(_session_key=key, _bound_cwd=folder)
            note_http_session(chat.runtime, session, "", handle)
            _kas_lists(replace(chat, lease=session), _web(waits_for))
            return entry.load.web_places(rof._now())

        return [
            opens(chat.lease, chat_key, "/project"),
            opens("child", "subagent:1", "/project", 2),
            opens("child in a folder of its own", "subagent:2", "/worktree"),
            opens("another chat", "dashboard:chat-1-1", "/project"),
        ]

    assert asyncio.run(run()) == [4, 4, 8, 12]


@pytest.mark.parametrize("counted", [True, False])
def test_a_session_loaded_again_counts_by_its_new_report_alone(counted):
    """*counted*: its load counted from the beginning, which one of a chat that had answered
    nothing yet does not."""

    async def run():
        chat = await _hanging("0", 4, runtime_spawner())
        [entry] = ro.table()._entries
        first = entry.load.starts[chat.lease].watch
        if counted:
            with load.arriving(6, _web(4)):
                ro.table().waits_for_a_web_place(chat.lease, None, begins=True)
        del chat.runtime._session_mcp_reports[chat.lease]
        ro.table().mark_started(chat.lease, _kas_lists(chat, _web(3)))
        await asyncio.wait({first}, timeout=5)
        return first.cancelled(), entry.load.starts[chat.lease].connecting()

    assert asyncio.run(run()) == (True, 3)


@pytest.mark.parametrize(("web", "engines"), [(3, 2), (5, 2), (6, 3), (8, 4)])
def test_chats_starting_together_share_out_the_places_of_their_web_servers(web, engines):
    """Also on an engine that is launching. Up to five cost no engine beside the burst's."""

    async def run():
        spawn = runtime_spawner()
        return await asyncio.gather(*(_start(str(n), web + 2, spawn, _web(web)) for n in range(8)))

    assert _engines(asyncio.run(run())) == engines


def test_web_servers_hold_their_places_until_they_are_up():
    async def run():
        spawn = runtime_spawner()
        first = await _hanging("0", 20, spawn)
        uncounted = await _start("1", 0, spawn)  # its servers could not be read
        await ro.table().release(uncounted.lease)
        _kas_lists(first, _web(20), "connected")
        return first, uncounted, await _start("2", 22, spawn, _web(20))

    first, uncounted, late = asyncio.run(run())
    assert uncounted.runtime is not first.runtime
    assert late.runtime is first.runtime


def test_an_engine_that_connects_nothing_takes_a_chat_of_any_size():
    async def run():
        spawn = runtime_spawner()
        first = await _start("0", 0, spawn)
        ro.table().mark_started(first.lease)
        return first, await finished(_start("1", 100 * MANY, spawn), "the large start")

    first, large = asyncio.run(run())
    assert large.runtime is first.runtime


def test_servers_the_agents_file_does_not_declare_count_too():
    """Kiro Crew declares an opted-in agent's ``mcp.json`` servers: the report names none."""

    async def run():
        spawn = runtime_spawner()
        placed = [await _start(str(i), MANY, spawn) for i in range(4)]
        names = tuple(f"file-{n}" for n in range(MANY))
        report = _report(*names)
        report.declared = ()
        ro.table().mark_started(placed[0].lease, report, names)
        waiting = asyncio.ensure_future(_start("late", MANY, spawn))
        await async_wait_until(lambda: ro.table()._place_waiters)
        assert ro.table().keys_with_room() == []
        report.settle(*names)
        late = await finished(waiting, "the waiting start")
        return placed, late

    placed, late = asyncio.run(run())
    assert late.runtime is placed[0].runtime


def test_the_count_is_the_specs_servers_and_the_reached_ones_of_mcp_json(tmp_path, monkeypatch):
    from kiro_crew import agent as agent_mod
    from kiro_crew.config import paths

    home = tmp_path / "kiro"
    (home / "agents").mkdir(parents=True)
    (home / "settings").mkdir()
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: home / "agents")
    monkeypatch.setattr(paths, "kiro_home", lambda: home)
    monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", home / "settings" / "mcp.json")
    monkeypatch.delenv("KIRO_HOME", raising=False)
    run = {"command": "x"}
    declared = {"mcpServers": {"a": run, "b": run, "muted": {**run, "disabled": True}}}
    own = {"b": run, "c": run, "d": {**run, "cwd": "/"}, "off": {**run, "disabled": True}}
    mcp_json = home / "settings" / "mcp.json"
    mcp_json.write_text(json.dumps({"mcpServers": own}), encoding="utf-8")

    def count(**fields) -> int:
        spec = {"name": "mine", "prompt": "p", **declared, "includeMcpJson": True, **fields}
        (home / "agents" / "mine.json").write_text(json.dumps(spec), encoding="utf-8")
        return count_declared_servers("mine", None)[0]

    crew = 2  # Kiro Crew's own two, which it adds to a custom agent
    assert count(tools=["@a", "@c"]) == crew + 3
    assert count(tools=["@a"]) == crew + 2
    # One reached server Kiro Crew cannot declare: the engine starts the whole file.
    assert count(tools=["*"]) == crew + 4
    assert count(tools=["*"], includeMcpJson=False) == crew + 2
    assert count_declared_servers("nobody", None) == (0, frozenset())
    web = {"url": "https://web.example/mcp"}
    declared["mcpServers"]["a"] = own["b"] = own["c"] = web
    own["off"] = {**web, "disabled": True}
    mcp_json.write_text(json.dumps({"mcpServers": own}), encoding="utf-8")
    assert count(tools=["*"]) == crew + 4
    # "b" is the agent's own, which is none.
    assert count_declared_servers("mine", None)[1] == {"a", "c"}


def test_an_engine_that_dies_ends_the_watches_of_its_starts():
    """No frame of a dead engine ever settles its chats' servers, so nothing else ends them."""

    class Mortal:
        pid, alive = 4242, True

        def is_alive(self) -> bool:
            return self.alive

    async def run():
        engine = Mortal()

        async def spawn():
            return engine

        placed = [await _start(str(i), 3, spawn) for i in range(2)]
        for got in placed:
            ro.table().mark_started(got.lease, _report("a", "b", "c"))
        entry = ro.table()._entries[0]
        watches = [start.watch for start in entry.load.starts.values()]
        assert len(watches) == 2
        engine.alive = False
        ro.table()._drop_dead()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        ended = [watch.done() for watch in watches]
        for watch in watches:
            watch.cancel()
        return ended

    assert asyncio.run(run()) == [True, True]
