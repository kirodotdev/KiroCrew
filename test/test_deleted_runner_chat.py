"""Permanently deleting a chat ends its runner lease, unless something else uses it.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, "Permanently deleting a chat".
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from remove_slot_for_history_key_helpers import _make_slot, _make_state

from kiro_crew import session_environment
from kiro_crew.coder.session_launch import SessionEnvironmentChoices
from kiro_crew.connected_servers import pool_client, store
from kiro_crew.connected_servers.client import ServerRefused
from kiro_crew.dashboard import handlers_instances_peer
from kiro_crew.dashboard.handlers import _remove_slot_for_history_key
from kiro_crew.dashboard.handlers_instances_peer import PeerSlots, PeerSlotsUnavailable
from kiro_crew.instances.registry import InstancesRegistry

CHAT, OTHER = "dashboard:chat-1", "dashboard:chat-2"
POOL, FOLDER = "connected_server_pool", "connected_server_folder"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A chat on lease ``l-1`` whose tools run on the runner, with no session there."""
    choices = SessionEnvironmentChoices(tmp_path / "choices.json")
    choices.set(CHAT, "srv--p", POOL, placement=_on("l-1", tools="runner"))
    monkeypatch.setattr(session_environment, "_choices", lambda: choices)
    monkeypatch.setattr(session_environment, "session_environments_enabled", lambda: True)
    monkeypatch.setattr("kiro_crew.coder.session_launch.session_environments_enabled", lambda: True)
    monkeypatch.setattr(store, "server", lambda _id: {"url": "https://corp", "name": "Corp"})
    monkeypatch.setattr(store, "connection", lambda _id: SimpleNamespace(token="t"))
    ended: list[str] = []

    async def end_lease(_url: str, _token: str, lease_id: str) -> None:
        ended.append(lease_id)

    monkeypatch.setattr(pool_client, "end_lease", end_lease)
    sessions: Any = [{"key": "runner-0123"}]

    async def read(_state: Any, _id: str) -> PeerSlots:
        if made.sessions is None:
            raise PeerSlotsUnavailable("proxy_peer_unreachable", "asleep", 503, "asleep")
        return PeerSlots(rows=made.sessions, over_cap=0)

    monkeypatch.setattr(handlers_instances_peer, "read_peer_slots", read)
    state = _make_state({})
    state._background_tasks = set()
    state.instances_registry = InstancesRegistry(tmp_path / "instances.json")
    gone: list[str] = []

    async def disconnect(row_id: str) -> None:
        gone.append(row_id)

    state.instances_manager = SimpleNamespace(disconnect=disconnect)
    state.instances_registry.add(name="Chat", connection_method="runner", runner_lease="srv/l-1")
    made = SimpleNamespace(choices=choices, state=state, ended=ended, sessions=sessions)
    return made


def _on(lease: str, **more: str) -> dict[str, str]:
    return {"server": "srv", "lease": lease, **more}


async def _delete(w: Any, key: str = "dashboard_chat-1") -> None:
    await _remove_slot_for_history_key(w.state, key)
    await asyncio.gather(*w.state._background_tasks)


@pytest.mark.asyncio
@pytest.mark.parametrize("open_chat", [True, False])
async def test_a_deleted_chat_ends_its_lease_and_leaves_no_row(world: Any, open_chat: bool) -> None:
    if open_chat:
        world.state._slots["chat-1"] = _make_slot("chat-1")
    await _delete(world)
    assert world.ended == ["l-1"]
    assert world.choices.pool_chats() == [] and not world.choices.may_be_bound(CHAT)
    assert world.state.instances_registry.list() == []


@pytest.mark.asyncio
async def test_a_chat_whose_tools_stay_here_needs_no_word_from_the_runner(world: Any) -> None:
    world.choices.set(CHAT, "srv--p", POOL, placement=_on("l-1"))
    world.sessions = None
    await _delete(world)
    assert world.ended == ["l-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why",
    ["same lease", "copy to be made", "copy picked next", "sub-agent", "session", "asleep"],
)
async def test_a_lease_something_else_may_use_is_left(world: Any, why: str) -> None:
    choices = world.choices
    if why == "same lease":
        choices.set(OTHER, "srv--p", POOL, placement=_on("l-1"))
    elif why == "copy to be made":
        choices.set(OTHER, "srv--p", POOL, placement={"server": "srv", "fork_from": "l-1"})
    elif why == "copy picked next":
        choices.set(OTHER, "coder-1")
        choices.set_next(OTHER, "srv--p", POOL, placement={"server": "srv", "fork_from": "l-1"})
    elif why == "sub-agent":
        assert choices.inherit("subagent:1", CHAT) == "srv--p"
    elif why == "session":
        world.sessions.append({"key": "chat-7"})
    else:
        world.sessions = None
    await _delete(world)
    assert world.ended == [] and CHAT in choices.pool_chats()


@pytest.mark.asyncio
async def test_a_finished_sub_agent_does_not_keep_the_lease(world: Any) -> None:
    world.choices.inherit("subagent:1", CHAT)
    world.choices.forget_inherited("subagent:1")
    await _delete(world)
    assert world.ended == ["l-1"]


@pytest.mark.asyncio
async def test_a_shared_folders_lease_and_another_chats_are_never_ended(world: Any) -> None:
    world.choices.set(CHAT, "srv--f", FOLDER, placement=_on("l-1"))
    world.choices.set(OTHER, "srv--p", POOL, placement=_on("l-2"))
    await _delete(world)
    assert world.ended == []


@pytest.mark.asyncio
async def test_a_chat_that_took_the_key_again_keeps_the_lease(world: Any) -> None:
    world.state.sessions.session_keys.return_value = {CHAT}
    await _delete(world)
    assert world.ended == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "left"), [(404, []), (503, [CHAT])])
async def test_a_server_that_refuses_never_fails_the_delete(
    world: Any, monkeypatch: pytest.MonkeyPatch, status: int, left: list[str]
) -> None:
    async def refuse(*_a: Any) -> None:
        raise ServerRefused("SERVER_ERROR", "no", status=status)

    monkeypatch.setattr(pool_client, "end_lease", refuse)
    await _delete(world)
    assert world.choices.pool_chats() == left
