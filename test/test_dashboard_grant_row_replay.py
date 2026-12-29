"""A stored app prompt cannot run on a session that no grant owns."""

from __future__ import annotations

import copy
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import chat_handlers, chat_regenerate, chat_rewind, chat_runner
from kiro_crew.dashboard.crew_api_responses import _GRANT_ROW_MARKS
from kiro_crew.dashboard.slot_queue_repository import (
    RESTORED_QUEUE_KEY,
    durable_queue_entries,
    sanitize_restored_queue,
)

MESSAGE = "This message came from an app. Start a new message instead."
CODE = "app_message_replay_refused"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["regenerate", "edit-resend", "rewind"])
@pytest.mark.parametrize("grant_owned", [False, True], ids=["reopened", "grant-owned"])
async def test_stored_app_row_requires_a_grants_session(tmp_path, monkeypatch, path, grant_owned):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.sessions._session_map.get = MagicMock(return_value="")
    slot = state.get_or_create_slot("resp-g-replay")
    if grant_owned:
        slot._app = "local-grant:example"
    slot.append("user", "app request", meta=dict.fromkeys(_GRANT_ROW_MARKS, True))
    slot.append("assistant", "answer")
    slot.drain()
    before = copy.deepcopy(slot.messages)
    run = AsyncMock()
    monkeypatch.setattr(chat_regenerate, "_run_chat", run)
    monkeypatch.setattr(chat_rewind, "_run_chat", run)
    app = _make_app(state)
    app.router.add_post(
        "/api/chat/slots/{slot}/edit-resend", chat_regenerate.api_chat_slot_edit_resend
    )
    body = {"index": 0, "at_message_index": 0, "content": "edited app request"}
    async with TestClient(TestServer(app)) as client:
        response = await client.post(f"/api/chat/slots/{slot.key}/{path}", json=body)
        result = await response.json()
        assert response.status == (200 if grant_owned else 409), result
        if not grant_owned:
            assert result == {"error": MESSAGE, "code": CODE}
            assert slot.messages == before
            assert not slot._turn_admission_reserved
            assert slot.task is None
            run.assert_not_awaited()
        elif slot.task is not None:
            await slot.task
            run.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["regenerate", "edit-resend", "rewind"])
async def test_owners_row_still_reruns_on_a_reopened_session(tmp_path, monkeypatch, path):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.sessions._session_map.get = MagicMock(return_value="")
    slot = state.get_or_create_slot("resp-g-replay")
    slot.append("user", "owner request")
    slot.append("assistant", "answer")
    slot.drain()
    run = AsyncMock()
    monkeypatch.setattr(chat_regenerate, "_run_chat", run)
    monkeypatch.setattr(chat_rewind, "_run_chat", run)
    app = _make_app(state)
    app.router.add_post(
        "/api/chat/slots/{slot}/edit-resend", chat_regenerate.api_chat_slot_edit_resend
    )
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            f"/api/chat/slots/{slot.key}/{path}",
            json={"index": 0, "at_message_index": 0, "content": "new owner text"},
        )
        assert response.status == 200, await response.text()
        await slot.task
    run.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "grant_owned", "marks", "expected"),
    [
        ("resp-g-crash", False, {"textInjected": True, "cardOrigin": True}, 409),
        ("resp-g-crash", False, {"textInjected": True}, 409),
        ("resp-g-crash", False, {"cardOrigin": True}, 409),
        ("resp-g-crash", False, {}, 200),
        ("resp-g-crash", True, {"textInjected": True, "cardOrigin": True}, 200),
        ("ordinary", False, {"textInjected": True}, 200),
        ("ordinary", False, {"textInjected": True, "cardOrigin": True}, 200),
    ],
    ids=[
        "crash-rebuilt-app-row",
        "grant-prefix-text-injected",
        "grant-prefix-card-origin",
        "owners-unmarked-row",
        "grants-own-session",
        "ordinary-injected-row",
        "ordinary-card-row",
    ],
)
async def test_regenerate_checks_crash_row_marks(
    tmp_path, monkeypatch, name, grant_owned, marks, expected
):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(name)
    if grant_owned:
        slot._app = "local-grant:example"
    slot.append("user", "stored request", meta=dict(marks))
    slot.append("assistant", "answer")
    slot.drain()
    before = copy.deepcopy(slot.messages)
    run = AsyncMock()
    monkeypatch.setattr(chat_regenerate, "_run_chat", run)
    async with TestClient(TestServer(_make_app(state))) as client:
        response = await client.post(f"/api/chat/slots/{name}/regenerate")
        result = await response.json()
        assert response.status == expected, result
        if expected == 409:
            assert result == {"error": MESSAGE, "code": CODE}
            assert slot.messages == before
            assert slot.task is None
            run.assert_not_awaited()
        else:
            await slot.task
            run.assert_awaited_once()


@pytest.mark.asyncio
async def test_owner_can_type_a_new_message_after_an_apps_row(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("resp-g-replay")
    slot.append("user", "app request", meta=dict.fromkeys(_GRANT_ROW_MARKS, True))
    slot.append("assistant", "answer")
    slot.drain()
    run = AsyncMock()
    monkeypatch.setattr(chat_handlers, "_run_chat", run)
    async with TestClient(TestServer(_make_app(state))) as client:
        response = await client.post(
            "/api/chat", json={"slot": slot.key, "message": "new owner text"}
        )
        assert response.status == 200, await response.text()
        await slot.task
    run.assert_awaited_once()
    assert run.await_args.args[2] == "new owner text"


def _restored_prompt(state):
    slot = state.get_or_create_slot("resp-g-replay")
    slot.append("user", "app request", meta=dict.fromkeys(_GRANT_ROW_MARKS, True))
    slot.append("error", "interrupted")
    slot.queue_append("queued app request", meta=dict.fromkeys(_GRANT_ROW_MARKS, True))
    slot._queue = sanitize_restored_queue(durable_queue_entries(slot._queue))
    assert slot._queue[0][RESTORED_QUEUE_KEY]
    slot.drain()
    return slot


@pytest.mark.asyncio
async def test_automatic_drain_does_not_admit_a_restored_app_prompt(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    slot = _restored_prompt(state)
    before = copy.deepcopy(slot.messages)
    run = AsyncMock()
    monkeypatch.setattr(chat_runner, "_run_chat", run)
    started = await chat_runner._start_next_queued_turn(
        state, slot, required_queue_id=slot._queue[0]["id"]
    )
    assert started is False
    assert slot.messages[:-1] == before
    assert slot.messages[-1]["content"] == MESSAGE
    assert slot.messages[-1]["meta"]["code"] == CODE
    assert slot.queue_depth == 0
    assert slot.task is None
    run.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["continue", "interrupt"])
async def test_http_replay_refuses_a_restored_app_prompt(tmp_path, monkeypatch, path):
    state = _make_state(tmp_path)
    slot = _restored_prompt(state)
    state.sessions._session_map.get = MagicMock(return_value="native-session")
    run = AsyncMock()
    monkeypatch.setattr(chat_runner, "_run_chat", run)
    app = _make_app(state)
    app.router.add_post("/api/chat/slots/{slot}/continue", chat_handlers.api_chat_slot_continue)
    app.router.add_post("/api/chat/slots/{slot}/interrupt", chat_handlers.api_chat_slot_interrupt)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            f"/api/chat/slots/{slot.key}/{path}", json={"queue_id": slot._queue[0]["id"]}
        )
        result = await response.json()
        assert response.status == 409, result
        assert result == {"error": MESSAGE, "code": CODE}
    assert slot.task is None
    assert slot.queue_depth == 1
    run.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["continue", "limit-continue"])
@pytest.mark.parametrize("ending", ["assistant", "error"], ids=["finished", "interrupted"])
async def test_continuing_an_apps_stored_request_is_refused(tmp_path, monkeypatch, path, ending):
    from kiro_crew.dashboard.limit_continue import api_chat_slot_limit_continue

    state = _make_state(tmp_path)
    state.sessions._session_map.get = MagicMock(return_value="native-session")
    slot = state.get_or_create_slot("resp-g-replay")
    slot.append("user", "app request", meta=dict.fromkeys(_GRANT_ROW_MARKS, True))
    slot.append(ending, "answer" if ending == "assistant" else "interrupted")
    slot.drain()
    before = copy.deepcopy(slot.messages)
    run = AsyncMock()
    monkeypatch.setattr(chat_runner, "_run_chat", run)
    app = _make_app(state)
    app.router.add_post("/api/chat/slots/{slot}/continue", chat_handlers.api_chat_slot_continue)
    app.router.add_post("/api/chat/slots/{slot}/limit-continue", api_chat_slot_limit_continue)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(f"/api/chat/slots/{slot.key}/{path}")
        assert response.status == 409, await response.text()
        assert await response.json() == {"error": MESSAGE, "code": CODE}
    assert slot.messages == before
    assert slot.queue_depth == 0
    assert slot.task is None
    run.assert_not_awaited()


@pytest.mark.asyncio
async def test_refused_queued_app_text_does_not_hold_the_owners_new_message(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    slot = _restored_prompt(state)
    slot.queue_append("new owner text")
    run = AsyncMock()
    monkeypatch.setattr(chat_runner, "_run_chat", run)
    assert await chat_runner._start_next_queued_turn(state, slot)
    await slot.task
    run.assert_awaited_once()
    assert run.await_args.args[2] == "new owner text"


@pytest.mark.asyncio
async def test_a_grants_own_session_can_drain_its_marked_queue(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    slot = _restored_prompt(state)
    slot._app = "local-grant:example"
    from kiro_crew.dashboard.session_control import containment_meta

    slot._queue[0]["meta"].update(containment_meta(state, slot))
    run = AsyncMock()
    monkeypatch.setattr(chat_runner, "_run_chat", run)
    assert await chat_runner._start_next_queued_turn(
        state, slot, required_queue_id=slot._queue[0]["id"]
    )
    await slot.task
    run.assert_awaited_once()
    assert run.await_args.args[2] == "queued app request"
