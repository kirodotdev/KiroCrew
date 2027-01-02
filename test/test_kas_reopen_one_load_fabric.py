"""A re-open a person waits on loads its session once, with the Runtime Fabric on.

Main loads it twice when its agent brings MCP servers: parked in a start agent first, so
that Kiro Crew's servers connect before the agent's (``test_kas_reopen_parking``). With the
fabric on Kiro Crew's are web servers, and the engine connects sixteen of those at a time in
a queue of their own. Pinned here: one load while the ones the start waits for get a slot at
once, main's two loads when they would wait, and what counts as ahead of them.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from runtime_fabric_fakes import LiveRuntime, runtime_spawner
from test_acp_load_replay_fabric import _kiro, _load, _no_pooled_stub_read  # noqa: F401
from test_engine_start_load import _hanging

import kiro_crew.runtime_ownership as ro
import kiro_crew.runtime_ownership_leases_fabric as rof
from kiro_crew import engine_start_load_fabric as load
from kiro_crew.acp import runtime as runtime_facade
from kiro_crew.acp._dispatch import attach_kas_custom_agents
from kiro_crew.acp.kas_settings_mcp import stamp_settings_mcp
from kiro_crew.acp.kas_start_agent import START_AGENT_ID
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.types import METHOD_SESSION_CLOSE, METHOD_SESSION_LOAD, METHOD_SET_MODE

_KEY = "dashboard:chat-1-1"
_SLOTS = 16


def _web(name: str) -> dict[str, Any]:
    return {"type": "http", "name": name, "url": f"https://{name}.example/mcp", "headers": []}


def _stdio(name: str) -> dict[str, Any]:
    return {"name": name, "command": f"{name}-mcp", "args": [], "env": []}


_CREW = [_web("kirocrew-core"), _web("kirocrew-cron"), _web("kirocrew-guide")]


def _block(count: int, **entry: Any) -> dict[str, Any]:
    made = entry or {"type": "http", "url": "https://own.example/mcp"}
    return {f"own-{n}": dict(made) for n in range(count)}


def _parks(
    block: dict[str, Any],
    array: list[dict[str, Any]] = _CREW,
    runtime: Any = None,
    **stamp: Any,
) -> bool:
    """Whether a re-open parks: its agent declares *block*, its session sends *array*.
    *stamp* is what the projection read beside them (``stamp_settings_mcp``)."""
    from kiro_crew.acp.start_steps_fabric import parking_needed

    agents = stamp_settings_mcp([{"id": "helper", "mcpServers": block}], "helper", None, **stamp)
    load: dict[str, Any] = {"sessionId": "sess-1", "mcpServers": list(array)}
    attach_kas_custom_agents(load, [*agents, {"id": START_AGENT_ID}])
    return parking_needed(runtime or LiveRuntime(0), load, agents, _KEY)


async def _start(key: str, servers: int, spawn: Any, *, web: bool = True) -> Any:
    """A start of *key* on the one engine of *spawn*, its *servers* still connecting."""
    names = frozenset(f"{key}-{n}" for n in range(servers)) if web else frozenset()
    with load.arriving(servers, names):
        return await ro.table().acquire("k", key, spawn, cap=16)


@pytest.mark.usefixtures("runtime_fabric_on")
class TestWhoStillParks:
    @pytest.mark.parametrize(
        ("own", "parks"), [(1, False), (_SLOTS - 3, False), (_SLOTS - 2, True), (28, True)]
    )
    def test_the_agents_web_servers_and_crews_three_must_get_a_slot_at_once(self, own, parks):
        assert _parks(_block(own)) is parks

    def test_a_server_the_engine_starts_itself_is_in_the_other_queue(self):
        assert _parks(_block(40, command="own-mcp")) is False

    def test_a_server_whose_kind_the_entry_does_not_say_counts(self):
        """A registry pointer: the engine reads the catalog and decides."""
        assert _parks(_block(_SLOTS, type="registry")) is True

    @pytest.mark.parametrize("stamp", [{"opted_in": True}, {"legacy_mcp_json": True}])
    def test_servers_the_engine_starts_from_files_are_not_known_here(self, stamp):
        assert _parks(_block(1), **stamp) is True

    def test_a_crew_server_in_the_four_wide_queue_waits_as_on_main(self):
        array = [_stdio("kirocrew-core"), *_CREW[1:]]
        assert _parks(_block(1), array) is True

    def test_a_crew_server_only_the_agent_declares_waits_as_on_main(self):
        block = {**_block(1), "kirocrew-core": {"type": "http", "url": "https://core.example"}}
        assert _parks(block, _CREW[1:]) is True

    def test_a_connections_bridge_is_waited_for_too(self):
        assert _parks(_block(1), [*_CREW, _stdio("bridge")]) is True
        assert _parks(_block(_SLOTS - 4), [*_CREW, _web("bridge")]) is False
        assert _parks(_block(_SLOTS - 3), [*_CREW, _web("bridge")]) is True

    def test_the_agents_servers_behind_crews_hold_up_nobody(self):
        """The agent's own servers sent on the session stand behind Kiro Crew's."""
        moved = [
            {**_stdio(f"moved-{n}"), "_meta": {"kiro": {"versionNegotiation": "auto"}}}
            for n in range(30)
        ]
        assert _parks(_block(1), [*_CREW, *moved]) is False


@pytest.mark.usefixtures("runtime_fabric_on")
class TestOtherSessionsOfTheEngine:
    @pytest.mark.parametrize(("others", "parks"), [(10, False), (11, True)])
    def test_what_they_still_connect_counts(self, others, parks):
        async def run() -> bool:
            spawn = runtime_spawner()
            first = await _start("dashboard:chat-8-1", others - 4, spawn)
            second = await _start("dashboard:chat-9-1", 4, spawn)
            mine = await _start(_KEY, 30, spawn)  # its own servers are in the request
            assert first.runtime is second.runtime is mine.runtime
            return _parks(_block(3), runtime=mine.runtime)

        assert asyncio.run(run()) is parks

    def test_what_waits_in_the_other_queue_does_not(self):
        async def run() -> bool:
            other = await _start("dashboard:chat-8-1", 30, runtime_spawner(), web=False)
            return _parks(_block(3), runtime=other.runtime)

        assert asyncio.run(run()) is False

    def test_one_that_never_answers_counts_however_old_its_chat_is(self, monkeypatch):
        """KAS keeps its place for five minutes: eleven are gone, and this re-open needs six."""
        clock = [1000.0]
        monkeypatch.setattr(rof, "_now", lambda: clock[0])

        async def run() -> bool:
            other = await _hanging("8", 11, runtime_spawner())
            clock[0] += 2 * load._LONGEST_SECS
            return _parks(_block(3), runtime=other.runtime)

        assert asyncio.run(run()) is True

    def test_a_start_that_ended_or_is_on_another_engine_does_not(self):
        async def run() -> tuple[bool, bool]:
            other = await _start("dashboard:chat-8-1", 30, runtime_spawner())
            beside = _parks(_block(3), runtime=LiveRuntime(77))
            await ro.table().release(other.lease)
            return beside, _parks(_block(3), runtime=other.runtime)

        assert asyncio.run(run()) == (False, False)


async def _reopen(monkeypatch, tmp_path, own: int, **more: Any) -> tuple[Any, Any]:
    monkeypatch.setattr(
        runtime_facade,
        "_pooled_session_servers_and_ref_spec",
        lambda *_a, **_k: ([dict(server) for server in _CREW], None, (), ()),
    )
    _rt, wire, _evict, outcome = await _load(monkeypatch, tmp_path, own=own, entries=40, **more)
    return wire, outcome


class TestTheReopen:
    @pytest.mark.asyncio
    async def test_it_is_one_load_in_the_sessions_own_agent(
        self, monkeypatch, tmp_path, runtime_fabric_on
    ):
        wire, outcome = await _reopen(monkeypatch, tmp_path, own=3)

        assert [method for method, _params in wire.sent] == [METHOD_SESSION_LOAD, METHOD_SET_MODE]
        (sent,) = wire.loads()
        own = _kiro(sent)["customAgents"][0]
        assert len(own["mcpServers"]) == 3
        assert {server["name"] for server in _CREW} <= {s["name"] for s in sent["mcpServers"]}
        assert isinstance(outcome, AcpSessionHandle)

    @pytest.mark.asyncio
    async def test_with_more_servers_than_slots_it_is_parked_first(
        self, monkeypatch, tmp_path, runtime_fabric_on
    ):
        wire, outcome = await _reopen(monkeypatch, tmp_path, own=28)

        assert [method for method, _params in wire.sent] == [
            METHOD_SESSION_LOAD,
            METHOD_SET_MODE,
            METHOD_SESSION_CLOSE,
            METHOD_SESSION_LOAD,
            METHOD_SET_MODE,
        ]
        assert wire.loads()[0]["mcpServers"] == []
        assert isinstance(outcome, AcpSessionHandle)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("who", "loads"), [(_KEY, 1), ("dashboard:chat-9-1", 2)])
    async def test_only_another_chats_start_on_its_engine_is_ahead_of_it(
        self, monkeypatch, tmp_path, runtime_fabric_on, who, loads
    ):
        async def start(runtime: Any) -> None:
            async def spawn() -> Any:
                return runtime

            await _start(who, 14, spawn)

        wire, outcome = await _reopen(monkeypatch, tmp_path, own=3, session_key=_KEY, before=start)

        assert len(wire.loads()) == loads
        assert isinstance(outcome, AcpSessionHandle)

    @pytest.mark.asyncio
    async def test_with_the_fabric_off_it_is_parked_first_as_on_main(
        self, monkeypatch, tmp_path, runtime_fabric_off
    ):
        wire, outcome = await _reopen(monkeypatch, tmp_path, own=3)

        assert len(wire.loads()) == 2
        assert wire.loads()[0]["mcpServers"] == []
        assert isinstance(outcome, AcpSessionHandle)
