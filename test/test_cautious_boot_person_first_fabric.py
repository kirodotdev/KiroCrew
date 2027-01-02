"""A person's first word goes before the MCP handshake the start runs by itself.

Each case runs the start's own function (``_start_after_tabs``) with only its handshake
round real: the servers, and what each of them answers, are the test's.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from runtime_fabric_fakes import Clock

import kiro_crew
from kiro_crew import cpu_lane, mcp_discovery, mcp_tool_names_store
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY
from kiro_crew.config.loader import config_path
from kiro_crew.dashboard import cautious_boot_fabric as fabric
from kiro_crew.dashboard import server
from kiro_crew.dashboard.handlers import mcp as mcp_mod
from kiro_crew.hooks import ScriptHookStore
from kiro_crew.mcp_discovery import PROBE_MAX_CONCURRENCY, McpServerInfo
from kiro_crew.mcp_tool_names_store import record_tool_names
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _State:
    """What the start and ``GET /api/mcp`` read of the dashboard's state."""

    def __init__(self) -> None:
        self._background_tasks: set = set()
        self.sessions = SimpleNamespace(final_drain_started=False)

    def push_refresh(self, *_kinds: str) -> None:
        pass


class _Start:
    """The start behind the saved chats, over the servers :meth:`run` names."""

    def __init__(self) -> None:
        self.state = _State()
        self.servers: list[McpServerInfo] = []
        #: The servers a handshake went to, in order.
        self.asked: list[str] = []
        #: What a server waits for before it answers.
        self.answer = asyncio.Event()
        self.answer.set()
        #: The task the healthy-boot marker waits for.
        self.round: asyncio.Task[None] | None = None
        #: The hold's own clock. It stands still, as its waits do (``_until_an_event``), so
        #: no hold ends by itself unseen.
        self.clock = Clock()

    def run(self, *known: str, new: tuple[str, ...] = ()) -> None:
        """Start over servers an earlier start has heard from, and *new* ones."""
        for name in known:
            record_tool_names(name, ["a_tool"])
        self.servers = [McpServerInfo(name=n, command=f"/srv/{n}") for n in (*known, *new)]
        server._start_after_tabs(self.state)

    async def probe(self, row: McpServerInfo) -> McpServerInfo:
        self.asked.append(row.name)
        await await_until(self.answer)
        row.status, row.tools = "ok", ["a_tool"]
        return row

    async def held(self, count: int, *, asked: int = 0) -> None:
        """Wait until *count* servers are held beside *asked* ones, or more are asked."""
        waiters = cpu_lane._background_gate()._waiters
        await async_wait_until(
            lambda: len(self.asked) > asked or (len(waiters), len(self.asked)) == (count, asked),
            describe=lambda: f"asked {self.asked}, held {len(waiters)}",
        )

    async def over(self) -> None:
        assert self.round is not None
        await finished(self.round, "the start's handshake round")

    def let_time_pass(self, monkeypatch: pytest.MonkeyPatch, *woken: float) -> list[float]:
        """A wait is over at once: each is woken after the next of *woken* seconds, and the
        one behind them runs out. The list takes how long each was to last; a further one
        fails the round."""
        waited: list[float] = []

        async def _passes(secs: float, *_also: object) -> None:
            assert len(waited) <= len(woken), "held again behind the end of the wait"
            self.clock.now += secs if len(waited) == len(woken) else woken[len(waited)]
            waited.append(secs)

        monkeypatch.setattr(cpu_lane, "window_change", _passes)
        return waited


async def _nothing(*_a: object, **_k: object) -> None:
    pass


async def _until_an_event(_secs: float, *also: asyncio.Future) -> None:
    """``cpu_lane.window_change`` while no time passes."""
    await cpu_lane._background_gate().changed(None, *also)


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch, tmp_path) -> _Start:
    start = _Start()
    monkeypatch.setattr(fabric, "_now", start.clock)
    monkeypatch.setattr(cpu_lane, "window_change", _until_an_event)
    # Each by its own name: a scan of the tests reads which names of the server they replace.
    monkeypatch.setattr(server, "_spawn_watchdog_reasons", lambda _state: None)
    monkeypatch.setattr(server, "_kick_session_search_index", lambda _state: None)
    monkeypatch.setattr(server, "_kick_knowledge_orphan_reclaim", lambda _state: None)
    monkeypatch.setattr(server, "_kick_owner_only_sweep", lambda _state: None)
    monkeypatch.setattr(server, "_kick_driver_removal", lambda _state: None)
    monkeypatch.setattr(
        server, "_kas_bundle", SimpleNamespace(ensure_engine_at_startup=lambda: None)
    )
    monkeypatch.setattr(
        server,
        "_dispatch_healthy_boot_marker",
        lambda _state, *, after: setattr(start, "round", after),
    )
    for name in (
        "crew_mode_migration.run",
        "worker_recovery.resume_after_start",
        "mate_thread_wakes.offer_notices_then_restore_reports",
    ):
        monkeypatch.setattr(f"kiro_crew.dashboard.{name}", _nothing)
    for name in ("quiet_queue.start", "restart_resume.schedule_resume_after_restart"):
        monkeypatch.setattr(f"kiro_crew.dashboard.{name}", lambda _state: None)

    monkeypatch.setattr(mcp_discovery, "list_servers", lambda *_a, **_k: list(start.servers))
    monkeypatch.setattr(mcp_discovery, "probe_server", start.probe)
    monkeypatch.setattr(mcp_discovery, "_spawn_excluded", lambda _servers: set())
    monkeypatch.setattr(mcp_mod, "_GLOBAL_MCP_JSON", tmp_path / "absent.json")
    monkeypatch.setattr(mcp_mod, "_kirocrew_mcp_json", lambda: tmp_path / "absent-kc.json")
    monkeypatch.setattr(mcp_mod, "_mcp_probe_cache", [])
    monkeypatch.setattr(mcp_mod, "_mcp_probe_ts", 0.0)
    monkeypatch.setattr(mcp_mod, "_mcp_probe_in_progress", False)
    monkeypatch.setattr(mcp_mod, "_mcp_probe_task", None)
    monkeypatch.setattr(mcp_mod, "_mcp_reprobe_armed_for", {})
    return start


class _Turn:
    """A turn, as ``cpu_lane`` counts it: by the object."""


@contextlib.contextmanager
def _person_waits() -> Iterator[None]:
    """A person's message is in, and its first word is not out before the block ends."""
    turn = _Turn()
    cpu_lane.person_frame_open(turn)
    try:
        yield
    finally:
        cpu_lane.person_frame_close(turn)


class _PageRequest(dict):
    """A call from a dashboard page: the owner's own, unless it names another person."""

    def __init__(self, state: _State, user: str = "local-app") -> None:
        super().__init__(app="", user=user)
        self.app = {"state": state}


@pytest.mark.asyncio
async def test_no_server_is_asked_before_the_persons_first_word(start: _Start) -> None:
    with _person_waits():
        start.run("alpha", "beta")
        await start.held(2)
        assert start.asked == []
        # The healthy-boot marker waits for the round: a start that dies now is no healthy one.
        assert start.round is not None and not start.round.done()
    await start.over()
    assert sorted(start.asked) == ["alpha", "beta"]


@pytest.mark.asyncio
async def test_every_server_is_asked_at_once_when_nobody_waits(start: _Start, monkeypatch) -> None:
    async def _held(*_a: object) -> None:
        pytest.fail("a server was held with nobody waiting")

    monkeypatch.setattr(cpu_lane, "window_change", _held)
    start.run("alpha", "beta")
    await start.over()
    assert sorted(start.asked) == ["alpha", "beta"]
    assert [row["status"] for row in mcp_mod._mcp_probe_cache] == ["ok", "ok"]
    # Nothing of the round keeps running behind it.
    await async_wait_until(lambda: asyncio.all_tasks() == {asyncio.current_task()})


@pytest.mark.asyncio
async def test_a_held_round_reads_the_stored_names_once(start: _Start, monkeypatch) -> None:
    # The hooks are read beside the round, once a start, and read the store for themselves.
    monkeypatch.setattr(fabric, "chats_need_the_answers", lambda: False)
    reads: list[str] = []
    load = mcp_tool_names_store._load
    with _person_waits():
        start.run("alpha", "beta", "gamma")
        monkeypatch.setattr(mcp_tool_names_store, "_load", lambda: reads.append("read") or load())
        await start.held(3)
    await start.over()
    assert reads == ["read"]
    assert sorted(start.asked) == ["alpha", "beta", "gamma"]


@pytest.mark.asyncio
async def test_names_that_wait_for_one_process_keep_no_place(start: _Start) -> None:
    """Each waits until the one before it has answered; a server of its own goes past them."""
    names = [f"alias{i}" for i in range(PROBE_MAX_CONCURRENCY)]
    start.answer.clear()
    start.run(*names, "other")
    for row in start.servers[:-1]:
        row.command = "/srv/the-same"
    await async_wait_until(lambda: len(start.asked) == 2, describe=lambda: f"asked {start.asked}")
    assert "other" in start.asked
    start.answer.set()
    await start.over()
    assert sorted(start.asked) == [*names, "other"]


@pytest.mark.asyncio
async def test_behind_a_crash_loop_the_round_waits_out_its_pause(
    start: _Start, monkeypatch
) -> None:
    paused: list[tuple[str, list[str]]] = []

    async def _pause(what: str) -> None:
        paused.append((what, list(start.asked)))

    monkeypatch.setattr("kiro_crew.dashboard.cautious_boot.pause_before", _pause)
    start.run("alpha")
    await start.over()
    assert paused == [("MCP server probe", [])]
    assert start.asked == ["alpha"]


@pytest.mark.asyncio
async def test_a_server_no_start_has_heard_from_is_asked_at_once(start: _Start) -> None:
    """Also behind more held servers than may be asked at a time: they keep no place."""
    known = [f"known{i}" for i in range(PROBE_MAX_CONCURRENCY + 1)]
    with _person_waits():
        start.run(*known, new=("fresh",))
        await start.held(len(known), asked=1)
        assert start.asked == ["fresh"]
    await start.over()
    assert sorted(start.asked) == ["fresh", *known]


@pytest.mark.asyncio
async def test_a_message_during_the_round_stops_it_at_the_next_server(start: _Start) -> None:
    names = [f"server{i}" for i in range(PROBE_MAX_CONCURRENCY + 2)]
    start.answer.clear()
    start.run(*names)
    await async_wait_until(lambda: len(start.asked) == PROBE_MAX_CONCURRENCY)
    with _person_waits():
        start.answer.set()
        await start.held(2, asked=PROBE_MAX_CONCURRENCY)
        assert len(start.asked) == PROBE_MAX_CONCURRENCY
    await start.over()
    assert sorted(start.asked) == names


@pytest.mark.asyncio
async def test_the_wait_ends_by_itself_and_only_once(start: _Start, monkeypatch) -> None:
    """A word that never comes: every server is asked after one bound, counted over all
    servers and over every wake-up that was not the word."""
    waited = start.let_time_pass(monkeypatch, 4.0)
    names = [f"server{i}" for i in range(PROBE_MAX_CONCURRENCY + 2)]
    with _person_waits():
        start.run(*names)
        await start.over()
    assert waited == [10.0, 6.0]
    assert sorted(start.asked) == names


@pytest.mark.asyncio
async def test_a_window_change_is_waited_for_only_so_long() -> None:
    with _person_waits():
        await finished(cpu_lane.window_change(0), "a wait with no time left")
        assert not cpu_lane._background_gate()._waiters


def _a_hook_on_one_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    store = ScriptHookStore()
    monkeypatch.setattr(kiro_crew.hooks, "_global_script_hook_store", store)
    store.create(
        {"name": "guard", "event": "PreToolUse", "matcher": "@alpha/a_tool", "command": "true"}
    )


def _another_harness(_monkeypatch: pytest.MonkeyPatch) -> None:
    roles = {"agent": {"member_acp_backend": ACP_BACKEND_ANTIGRAVITY}}
    config_path().write_text(json.dumps(roles), encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize("why", [_a_hook_on_one_tool, _another_harness])
async def test_a_start_whose_chats_need_the_answers_holds_nothing(
    start: _Start, monkeypatch, why
) -> None:
    why(monkeypatch)
    with _person_waits():
        start.run("alpha", "beta")
        await start.over()
    assert sorted(start.asked) == ["alpha", "beta"]


@pytest.mark.asyncio
async def test_a_hook_folder_that_does_not_answer_keeps_no_start_waiting_for_it(
    start: _Start, monkeypatch, caplog
) -> None:
    """One on a network drive that hangs: the start goes on as one whose chats need the answers."""
    answers = threading.Event()
    monkeypatch.setattr(
        fabric, "chats_need_the_answers", lambda: not answers.wait(default_timeout())
    )
    monkeypatch.setattr(fabric, "CHECK_MAX_SECS", 0.01)  # flake-ok: the limit the test runs into
    try:
        assert not await fabric.chats_can_do_without()
        with _person_waits():
            start.run("alpha", "beta")
            await start.over()
    finally:
        answers.set()
    assert sorted(start.asked) == ["alpha", "beta"]
    assert "does not answer" in caplog.text


@pytest.mark.asyncio
async def test_a_stop_ends_the_wait_and_asks_no_held_server(start: _Start) -> None:
    with _person_waits():
        start.run("alpha", "beta")
        await start.held(2)
        kiro_crew.shutdown_event.set()
        try:
            await start.over()
        finally:
            kiro_crew.shutdown_event.clear()
    assert start.asked == []


@pytest.mark.asyncio
async def test_a_restart_asks_no_held_server(start: _Start) -> None:
    """An in-app restart sets no stop signal: it closes the turns, which ends the wait."""
    with _person_waits():
        start.run("alpha", "beta")
        await start.held(2)
        start.state.sessions.final_drain_started = True
    await start.over()
    assert start.asked == []


@pytest.mark.asyncio
async def test_an_opened_mcp_page_ends_the_wait(start: _Start) -> None:
    with _person_waits():
        start.run("alpha")
        await start.held(1)
        answer = await mcp_mod.api_mcp_servers(_PageRequest(start.state))
        assert answer.status == 200
        await start.over()
    assert start.asked == ["alpha"]


@pytest.mark.asyncio
@pytest.mark.parametrize("user, status", [("local-app", 200), ("a-guest", 403)])
async def test_only_a_call_the_mcp_page_admits_wants_the_answers(
    start: _Start, monkeypatch, user: str, status: int
) -> None:
    wanted: list[object] = []
    monkeypatch.setattr(fabric, "readings_wanted", wanted.append)
    answer = await mcp_mod.api_mcp_servers(_PageRequest(start.state, user))
    assert answer.status == status
    assert len(wanted) == (status == 200)


@pytest.mark.asyncio
async def test_a_caller_that_joins_the_round_ends_the_wait(start: _Start) -> None:
    with _person_waits():
        start.run("alpha")
        await start.held(1)
        await finished(mcp_mod._bg_mcp_probe(start.state), "a caller that needs the answers")
    assert start.asked == ["alpha"]


@pytest.mark.asyncio
async def test_a_check_somebody_asked_for_is_not_held(start: _Start) -> None:
    with _person_waits():
        start.run("alpha")
        await start.held(1)
        await finished(mcp_discovery.probe_all(), "a check beside the held round")
        assert start.asked == ["alpha"]
    await start.over()
    assert start.asked == ["alpha", "alpha"]


@pytest.mark.asyncio
async def test_a_channel_message_holds_the_round_until_its_prompt_is_built(start: _Start) -> None:
    with cpu_lane.person_turn():
        start.run("alpha")
        await start.held(1)
        assert start.asked == []
        cpu_lane.end_person_window()
        await start.over()
    assert start.asked == ["alpha"]


@pytest.mark.asyncio
async def test_a_conductors_turn_holds_nothing(start: _Start) -> None:
    turn = _Turn()
    cpu_lane.person_turn_begin(turn)
    try:
        start.run("alpha")
        await start.over()
    finally:
        cpu_lane.person_turn_end(turn)
    assert start.asked == ["alpha"]


def _create(state: _State, *, by_owner: bool):
    """A chat create, by the owner's page or a worker; refused once its body is read."""
    from unittest.mock import Mock

    from aiohttp import streams
    from aiohttp.test_utils import make_mocked_request

    payload = streams.StreamReader(
        Mock(_reading_paused=False), 2**16, loop=asyncio.get_running_loop()
    )
    payload.feed_data(b'{"instance_id": "elsewhere"}')
    payload.feed_eof()
    headers = {"Content-Type": "application/json"}
    if not by_owner:
        headers["X-Internal-Caller"] = "kirocrew-dashboard"
    request = make_mocked_request("POST", "/api/chat/slots", headers=headers, payload=payload)
    request.app["state"] = state
    request.update({"app": "", "user": "local-app"} if by_owner else {"internal_auth": True})
    return request


@pytest.mark.asyncio
async def test_a_chat_a_person_just_made_counts_as_a_message_on_its_way(
    start: _Start, monkeypatch
) -> None:
    """Its first message comes behind the create. Without one, the round goes on."""
    from kiro_crew.dashboard.chat import api_chat_slot_create

    waited = start.let_time_pass(monkeypatch)
    await api_chat_slot_create(_create(start.state, by_owner=True))
    start.run("alpha")
    await start.over()
    assert waited == [3.0]
    assert start.asked == ["alpha"]


@pytest.mark.asyncio
async def test_chats_made_one_after_another_hold_no_longer_than_a_person_does(
    start: _Start, monkeypatch
) -> None:
    from kiro_crew.dashboard.chat import api_chat_slot_create

    async def _another_chat(secs: float, *_also: object) -> None:
        start.clock.now += min(secs, 2.0)
        await api_chat_slot_create(_create(start.state, by_owner=True))

    monkeypatch.setattr(cpu_lane, "window_change", _another_chat)
    began = start.clock.now
    await api_chat_slot_create(_create(start.state, by_owner=True))
    start.run("alpha")
    await start.over()
    assert start.clock.now - began == 10.0


@pytest.mark.asyncio
async def test_a_chat_no_person_made_holds_nothing(start: _Start, monkeypatch) -> None:
    from kiro_crew.dashboard.chat import api_chat_slot_create

    async def _held(*_a: object) -> None:
        pytest.fail("a worker's new chat held the round")

    monkeypatch.setattr(cpu_lane, "window_change", _held)
    await api_chat_slot_create(_create(start.state, by_owner=False))
    start.run("alpha")
    await start.over()
    assert start.asked == ["alpha"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_off")
async def test_with_the_fabric_off_the_round_waits_for_nobody(start: _Start) -> None:
    with _person_waits():
        start.run("alpha", "beta")
        await start.over()
    assert sorted(start.asked) == ["alpha", "beta"]
