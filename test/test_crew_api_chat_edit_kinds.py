"""``PATCH /v1/crew/chats/{chat_id}`` on every kind of chat, with every field.

For each cell: the answer, the one file the change is written to, and what the chat holds
after a restart reads its files again. A refused change must leave every file as it was.
A chat "reopened" here goes through the dashboard's own History resume.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from real_dashboard_state import (  # noqa: F401 -- autouse fixture
    _settle_real_dashboard_states,
    real_dashboard_state,
)
from test_crew_api_chat_edit import OWNER, _chat, _id, _patch, world  # noqa: F401 -- fixture
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew.dashboard.chat_persistence import restore_open_slots
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.slot_ownership import task_review_session_key

JOB = "0a1b2c3d"
CHANGES = {"title": "Renamed", "llm": "model-a"}
#: Where a slot holds each field; the file's line uses the same names.
HELD = {"title": "title", "llm": "model"}

SAVED = (200, "")
NOT_FOUND = (404, "not_found")
READ_ONLY = (409, "chat_read_only")


@pytest.fixture
def home(world, tmp_path, monkeypatch) -> Any:  # noqa: F811
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.config.loader._materialized_kiro_agent",
        lambda name, project_dir=None: name if name in ("helper", "kirocrew") else "",
    )
    monkeypatch.setattr(
        "kiro_crew.members.read_dm_binding_for_slot",
        lambda key: {"member": "scout", "slot_key": key} if key == "member-scout" else None,
    )
    monkeypatch.setattr(world.state.sessions, "reset", AsyncMock(return_value=True))
    world.home = tmp_path
    return world


def _dashboard(home) -> TestClient:
    """The dashboard's own chat routes, called by the owner."""

    @web.middleware
    async def _owner(request: web.Request, handler: Any) -> web.StreamResponse:
        request["user"] = OWNER
        return await handler(request)

    app = _make_app(home.state)
    app.middlewares.insert(0, _owner)
    return TestClient(TestServer(app))


async def _job_chat(home, key: str, session: str) -> Any:
    slot = _chat(home, key, linked_session_key=session)
    log = home.state.conversation_log
    await asyncio.to_thread(log.update_metadata, session, {"linked_session_key": session})
    return slot


async def _reopen(home, key: str, line: dict[str, Any] | None = None) -> Any:
    """Write the transcript *key* and open it from History."""
    log = home.state.conversation_log
    if line is not None:
        log.append(key, "user", "hello")
        await asyncio.to_thread(log.update_metadata, key, line)
    stem = log._path(key).stem
    async with _dashboard(home) as client:
        answer = await client.post(f"/api/chat/slots/{stem}/resume", json={"key": stem})
        assert answer.status == 200, await answer.text()
        opened = (await answer.json())["key"]
    return home.state.get_slot(opened)


async def _ordinary(home) -> Any:
    return _chat(home, "plain")


async def _without_a_file(home) -> Any:
    slot = home.state.get_or_create_slot("fresh")
    slot.agent, slot.agent_kind = "kirocrew", "template"
    return slot


async def _bot(home) -> Any:
    home.state.get_or_create_slot("member-scout", agent="scout", mode="member")
    return _chat(home, "member-scout", agent="scout", agent_kind="member")


async def _app(home) -> Any:
    home.state.get_or_create_slot("board", app="board-app")
    return _chat(home, "board")


async def _channel(home) -> Any:
    link = "discord:1234:5678"
    return _chat(home, "discord_1234_5678", linked_session_key=link, channel_origin=True)


async def _job_tab(home) -> Any:
    return await _job_chat(home, f"cron-{JOB}", f"cron:{JOB}")


async def _run_tab(home) -> Any:
    return await _job_chat(home, f"cron-{JOB}-1a2b3c4d", f"cron:{JOB}:1a2b3c4d")


async def _reopened_job(home) -> Any:
    return await _reopen(home, f"cron:{JOB}", {"origin": "cron", "title": "Cron: nightly"})


async def _reopened_run(home) -> Any:
    return await _reopen(home, f"cron:{JOB}:writer", {"origin": "cron"})


async def _reopened_linked_run(home) -> Any:
    key = f"cron:{JOB}:1a2b3c4d"
    return await _reopen(home, key, {"origin": "cron", "linked_session_key": key})


async def _reopened_task(home) -> Any:
    return await _reopen(home, "taskrunner:run-1", {"title": "Task"})


async def _task_result(home) -> Any:
    link = task_review_session_key("run-1", "abc123")
    return await _job_chat(home, "task-review-abc123", link)


async def _dashboard_in_its_name(home) -> Any:
    return _chat(home, "dashboard_plain")


async def _reopened_hook(home) -> Any:
    return await _reopen(home, "hook:default:1-abc", {"title": "Hook"})


async def _reopened_chat(home) -> Any:
    slot = _chat(home, "old")
    log = home.state.conversation_log
    await asyncio.to_thread(log.update_metadata, slot_history_key(slot), {"title": "Plan"})
    del home.state._slots["old"]
    return await _reopen(home, "dashboard:old")


async def _closed(home) -> Any:
    slot = _chat(home, "old")
    async with _dashboard(home) as client:
        answer = await client.delete("/api/chat/slots/old")
        assert answer.status == 200, await answer.text()
    assert home.state.get_slot("old") is None
    return slot


async def _relay(home) -> Any:
    return _chat(home, "far", executor="remote")


async def _incognito(home) -> Any:
    return _chat(home, "secret", memory_mode="incognito")


async def _temporary(home) -> Any:
    return _chat(home, "short", memory_mode="temporary")


async def _closing(home) -> Any:
    return _chat(home, "leaving", _closing=1)


Kind = Callable[[Any], Awaitable[Any]]
#: kind -> (transcript key the change is saved under, title, llm)
TABLE: dict[Kind, tuple[str, tuple[int, str], tuple[int, str]]] = {
    _ordinary: ("dashboard:plain", SAVED, SAVED),
    _without_a_file: ("", READ_ONLY, READ_ONLY),
    _bot: ("dashboard:member-scout", SAVED, SAVED),
    _app: ("", NOT_FOUND, NOT_FOUND),
    _channel: ("", NOT_FOUND, NOT_FOUND),
    _dashboard_in_its_name: ("dashboard:plain", SAVED, SAVED),
    _job_tab: ("", READ_ONLY, READ_ONLY),
    _run_tab: ("", READ_ONLY, READ_ONLY),
    _reopened_job: ("", READ_ONLY, READ_ONLY),
    _reopened_linked_run: ("", READ_ONLY, READ_ONLY),
    _task_result: ("", READ_ONLY, READ_ONLY),
    _reopened_run: ("", READ_ONLY, READ_ONLY),
    _reopened_task: ("", READ_ONLY, READ_ONLY),
    _reopened_hook: ("", READ_ONLY, READ_ONLY),
    _reopened_chat: ("dashboard:old", SAVED, SAVED),
    _closed: ("", NOT_FOUND, NOT_FOUND),
    _relay: ("dashboard:far", SAVED, READ_ONLY),
    _incognito: ("", NOT_FOUND, NOT_FOUND),
    _temporary: ("", NOT_FOUND, NOT_FOUND),
    _closing: ("", NOT_FOUND, NOT_FOUND),
}
CELLS = [
    pytest.param(kind, field, key, answer, id=f"{kind.__name__.strip('_')}-{field}")
    for kind, (key, *answers) in TABLE.items()
    for field, answer in zip(CHANGES, answers)
]


def _files(home) -> dict[str, bytes]:
    folder = Path(home.state.conversation_log._dir)
    return {path.name: path.read_bytes() for path in sorted(folder.glob("*.jsonl"))}


def _after_restart(home, key: str) -> Any:
    (home.home / "open_slots.json").write_text(
        json.dumps({"keys": [key], "ts": time.time()}), encoding="utf-8"
    )
    state = real_dashboard_state(home.state.conversation_log._dir)
    state.owner_id = getattr(home.state, "owner_id", "")
    restore_open_slots(state)
    home.state_after_restart = state
    return state.get_slot(key)


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "field", "key", "answer"), CELLS)
async def test_every_kind_of_chat_with_every_field(home, kind, field, key, answer) -> None:
    slot = await kind(home)
    held = getattr(slot, HELD[field])
    before = _files(home)
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    code = "" if status == 200 else body["error"]["code"]
    after = _files(home)
    changed = {name for name in after if after[name] != before.get(name)}
    assert set(before) <= set(after)
    if answer != SAVED:
        assert ((status, code), changed) == (answer, set())
        assert getattr(slot, HELD[field]) == held
        return
    log = home.state.conversation_log
    assert (status, code) == SAVED, body
    assert changed == {log._path(key).name}
    assert log.get_metadata(key)[HELD[field]] == CHANGES[field]
    restored = _after_restart(home, slot.key)
    assert restored is not None
    assert getattr(restored, HELD[field]) == CHANGES[field]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_chat_deleted_while_it_is_open_is_not_changed(home, field) -> None:
    slot = await _reopened_chat(home)
    held = getattr(slot, HELD[field])
    home.state.conversation_log._path("dashboard:old").unlink()
    before = _files(home)
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert (status, body["error"]["code"]) == READ_ONLY
    assert (getattr(slot, HELD[field]), _files(home)) == (held, before)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_chat_whose_file_cannot_be_checked_is_unavailable(home, monkeypatch, field) -> None:
    slot = await _reopened_chat(home)
    held = getattr(slot, HELD[field])
    monkeypatch.setattr(home.state.conversation_log, "get_metadata_status", lambda key: ({}, False))
    status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert getattr(slot, HELD[field]) == held


@pytest.mark.asyncio
@pytest.mark.parametrize("field", CHANGES)
async def test_a_change_an_old_file_cannot_hold_yet_is_not_a_success(home, field) -> None:
    """A file from before metadata lines starts with a message, and the save skips it."""
    slot = await _ordinary(home)
    path = home.state.conversation_log._path("dashboard:plain")
    path.write_text(json.dumps({"role": "user", "content": "hello"}) + "\n", encoding="utf-8")
    slot._dirty = False
    # The second call is the retry: the live chat already holds the change.
    for _ in range(2):
        status, body = await _patch(home, {field: CHANGES[field]}, _id(slot))
        assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert (getattr(slot, HELD[field]), slot._dirty) == (CHANGES[field], True)
