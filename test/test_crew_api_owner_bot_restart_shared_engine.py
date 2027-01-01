# SPDX-License-Identifier: Apache-2.0
"""Restarting a Bot whose engine process other chats share (``chat_runtime_sharing``)."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from test_chat_runtime_sharing import KillableRuntime, a_key, shared_provider, spawner
from test_crew_api_owner_bot_restart import _restarted, _run, chat  # noqa: F401

import kiro_crew.runtime_ownership as ro
import kiro_crew.session_own_commands as own
from kiro_crew.dashboard import chat_handlers
from kiro_crew.dashboard import crew_api_owner_bot_restart as restart
from kiro_crew.dashboard.chat_handlers import effective_session_key
from kiro_crew.session_memory_guard import ProcessView

WORKER = "dashboard:chat-2-1"


@pytest.fixture
def ownership():
    ro._reset_for_tests()
    yield ro.RUNTIME_OWNERSHIP
    ro._reset_for_tests()


@pytest.mark.asyncio
@pytest.mark.parametrize("bot_is", ["idle", "in-a-turn", "without-an-engine"])
async def test_the_bot_gets_another_engine_and_the_worker_keeps_its_own(
    chat, monkeypatch, ownership, bot_is  # noqa: F811
) -> None:
    busy, live = bot_is == "in-a-turn", bot_is != "without-an-engine"
    bot = effective_session_key(chat.slot)
    old, new = KillableRuntime(pid=9201), KillableRuntime(pid=9202)
    spawn = spawner(old, new)
    held = await ownership.acquire(a_key(), bot, spawn, cap=8)
    await ownership.acquire(a_key(), WORKER, spawn, cap=8)
    provider, _handle = shared_provider(old, bot, held.lease)
    chat.state.sessions.get_provider = lambda key: provider if live and key == bot else None
    landed = []
    if not live:
        await provider.shutdown()

    async def reload(_state, _slot):
        if live:
            await provider.shutdown()
        landed.append((await ownership.acquire(a_key(), bot, spawn, cap=8)).runtime)
        return restart.web.json_response({"ok": True})

    monkeypatch.setattr(restart, "_reload", reload)
    if busy:
        _run(chat.slot)

    status, body = await _restarted(chat)

    assert (status, body["stopped"], body["replaced"]) == (200, busy, True)
    assert landed == [new], "the Bot went back to the engine it was to leave"
    assert old.kills == [] and old.is_alive(), "the worker's engine was ended under it"
    assert ownership.leases_on_pid(9201) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("shares", [True, False])
async def test_a_turn_on_a_shared_engine_gets_the_time_it_needs_to_end(
    chat, monkeypatch, shares  # noqa: F811
) -> None:
    waited = []

    async def stop(_state, _slot, **_kwargs):
        return {"ok": True}

    async def wait(tasks, *, timeout):
        waited.append(timeout)
        return set(), set(tasks)

    monkeypatch.setattr(chat_handlers, "stop_slot_turn_for_person", stop)
    monkeypatch.setattr(restart, "_leave_shared_engine", lambda *_a: object() if shares else None)
    monkeypatch.setattr(restart.asyncio, "wait", wait)
    _run(chat.slot)

    answer = await restart._stop_then_reload(chat.state, chat.slot, "bot", "rid", None)

    assert answer.status == 409, "the turn never ended"
    assert (waited == [restart.SHARED_TURN_END_SECS]) is shares
    assert len(waited) == 1


def test_a_shared_engines_turn_ends_itself_inside_the_wait() -> None:
    from kiro_crew.acp.session_handle_dispatch import QUEUE_POLL_SECS
    from kiro_crew.acp.session_handle_lifecycle import _CANCEL_GRACE_SECS

    assert _CANCEL_GRACE_SECS + QUEUE_POLL_SECS < restart.SHARED_TURN_END_SECS


def test_a_chat_with_an_engine_of_its_own_closes_nothing(ownership) -> None:
    async def alone():
        rt = KillableRuntime(pid=9203)
        held = await ownership.acquire(a_key(), WORKER, spawner(rt), cap=8)
        provider, _handle = shared_provider(rt, WORKER, held.lease)
        provider._shared_runtime = False
        assert ro.close_shared_chat_runtime(provider, WORKER) is None
        assert ro.close_shared_chat_runtime(None, WORKER) is None
        return (await ownership.acquire(a_key(), "dashboard:chat-3-1", spawner(), cap=8)).runtime

    assert asyncio.run(alone()).pid == 9203


@pytest.mark.asyncio
@pytest.mark.parametrize("shares", [True, False])
async def test_only_a_shared_engine_is_searched_for_the_bots_commands(
    chat, monkeypatch, ownership, shares  # noqa: F811
) -> None:
    """With sharing off the engine is ended whole, as before: nothing else is signalled."""
    bot = effective_session_key(chat.slot)
    engine = KillableRuntime(pid=9204)
    engine._start_time = "t0"
    cap = 8 if shares else 1
    held = await ownership.acquire(a_key(), bot, spawner(engine), cap=cap)
    if shares:
        await ownership.acquire(a_key(), WORKER, spawner(), cap=cap)
    provider, _handle = shared_provider(engine, bot, held.lease)
    provider._shared_runtime = shares
    chat.state.sessions.get_provider = lambda key: provider if key == bot else None
    asked, closed = [], []
    monkeypatch.setattr(own, "end_commands", lambda *args: asked.append(args) or 1)
    monkeypatch.setattr(restart, "_engine_session", lambda *_a: "sess_bot")
    close = ownership.close_runtimes_to_joins
    monkeypatch.setattr(
        ownership, "close_runtimes_to_joins", lambda match: closed.append(1) or close(match)
    )

    status, body = await _restarted(chat)

    assert (status, body["replaced"]) == (200, True)
    assert asked == ([(9204, "t0", "sess_bot")] if shares else [])
    assert bool(closed) is shares


def _host(leftovers=()) -> tuple[ProcessView, dict[int, str]]:
    """Engine 100 -> node 101 -> a Bot command 200 (201 below it), a worker's 300, an MCP 400."""
    parent = {101: 100, 200: 101, 201: 200, 300: 101, 301: 300, 400: 101, 500: 1, 501: 1, 510: 500}
    session = {200: "bot", 300: "worker", 301: "worker", 500: "bot", 501: "worker"}
    view = ProcessView(
        children=lambda pid: [c for c, p in parent.items() if p == pid],
        cmdline=lambda _pid: b"",
        rss_mb=lambda _pid: 0.0,
        start_id=lambda pid: f"s{pid}",
        leftovers=lambda _root: [(pid, f"s{pid}") for pid in leftovers],
        parent_of=parent.get,
        session_id=session.get,
    )
    return view, session


def test_the_bots_commands_are_found_and_no_one_elses() -> None:
    view, _session = _host(leftovers=(500, 501))
    found = own.find_commands(100, "bot", view)
    assert sorted(found) == [(200, "s200"), (201, "s201"), (500, "s500"), (510, "s510")]
    assert found.index((201, "s201")) < found.index((200, "s200")), "a child ends first"


@pytest.mark.parametrize("leftovers", [(500, 510), (510, 500)])
def test_a_detached_commands_child_without_an_id_is_the_bots_too(leftovers) -> None:
    """The scope lists parent and child alike; the child is read through its parent."""
    view, _session = _host(leftovers=leftovers)
    assert sorted(own.find_commands(100, "bot", view))[-2:] == [(500, "s500"), (510, "s510")]


def test_a_process_that_took_a_childs_number_is_not_the_bots() -> None:
    view, _session = _host()
    view = replace(view, parent_of=lambda _pid: 1)
    assert own.find_commands(100, "bot", view) == [(200, "s200")]


def test_a_worker_a_bot_command_started_is_not_the_bots() -> None:
    view, sessions = _host()
    sessions[201] = "worker"
    assert own.find_commands(100, "bot", view) == [(200, "s200")]


def test_an_engine_that_cannot_be_read_still_loses_the_bots_commands() -> None:
    """It was started with the gateway's environment, which is asked as well."""
    view, sessions = _host()
    assert sessions.get(100) is None
    assert own.find_commands(100, "bot", view) == [(201, "s201"), (200, "s200")]


def test_an_engine_that_inherited_the_bots_id_loses_nothing(monkeypatch) -> None:
    """The gateway was started from the Bot's own shell, so all below it carry the Bot's id."""
    view, sessions = _host(leftovers=(500,))
    monkeypatch.setattr(own.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(own.session_memory_guard, "host_view", lambda: view)
    monkeypatch.setattr(
        own.platform_compat, "terminate_pids_pinned", lambda *_a, **_k: pytest.fail("signalled")
    )
    sessions[101] = sessions[400] = "bot"
    with monkeypatch.context() as gateway:
        gateway.setenv("KIRO_SESSION_ID", "bot")
        assert own.end_commands(100, "s100", "bot") == 0
    sessions[100] = "bot"
    assert own.end_commands(100, "s100", "bot") == 0


@pytest.mark.parametrize(
    ("start", "session", "ends"),
    [("s100", "bot", True), ("other", "bot", False), (None, "bot", False), ("s100", "", False)],
)
def test_nothing_is_signalled_unless_engine_and_session_are_known(
    monkeypatch, start, session, ends
) -> None:
    monkeypatch.delenv("KIRO_SESSION_ID", raising=False)
    alive = [True]
    view, sessions = _host()
    monkeypatch.setattr(own.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(own.session_memory_guard, "host_view", lambda: view)

    def terminate(targets, *, protected_pids):
        assert protected_pids == (100,)
        alive[0] = False
        sessions.clear()
        return len(targets)

    monkeypatch.setattr(own.platform_compat, "terminate_pids_pinned", terminate)
    assert own.end_commands(100, start, session) == (2 if ends else 0)
    assert alive[0] is not ends
