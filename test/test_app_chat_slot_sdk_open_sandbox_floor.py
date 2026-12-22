"""App Kit seam 104: a chat's floor is durable and lasts only for that chat."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import make_mocked_request
from body_stream_helpers import BodyStreamPayload
from chat_test_helpers import _make_state

from kiro_crew import chat_sandbox_floor, sandbox
from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

APP = "slot-probe"
KEY = f"{APP}-job-1"
SESSION = f"dashboard:{KEY}"


@pytest.mark.asyncio
async def test_a_chat_opened_strict_on_an_auto_gateway_runs_and_reports_strict(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    state.sessions._cfg = SimpleNamespace(agent=SimpleNamespace(sandbox="auto"))
    sdk = ChatSlotSDK(APP)

    slot, created = await sdk.open(state, KEY, sandbox="strict")

    assert created
    assert slot.sandbox_floor == "strict"
    assert chat_sandbox_floor.session_tier("auto", SESSION) == "strict"
    status = sdk.status(state, KEY)
    assert status is not None
    assert (status["sandbox_floor"], status["sandbox_level"]) == ("strict", "strict")
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, SESSION)
    assert meta["sandbox_floor"] == "strict"
    assert meta["app"] == APP


@pytest.mark.asyncio
async def test_floor_is_saved_before_it_is_published_and_never_lowered(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    sdk = ChatSlotSDK(APP)
    slot, _ = await sdk.open(state, KEY)
    write = state.conversation_log.update_metadata_if
    writes = []

    def persist(*args, **kwargs):
        writes.append(slot.sandbox_floor)
        assert slot.sandbox_floor == chat_sandbox_floor.floor_for(SESSION)
        return write(*args, **kwargs)

    monkeypatch.setattr(state.conversation_log, "update_metadata_if", persist)
    await sdk.open(state, KEY, sandbox="cc")
    await sdk.open(state, KEY, sandbox="strict")
    await sdk.open(state, KEY, sandbox="cc")

    assert writes == ["", "cc", "strict"]
    assert slot.sandbox_floor == chat_sandbox_floor.floor_for(SESSION) == "strict"
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, SESSION)
    assert meta["sandbox_floor"] == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["refused", "raised"])
async def test_a_failed_floor_write_leaves_the_previous_floor_unpublished(
    tmp_path, monkeypatch, failure
):
    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    sdk = ChatSlotSDK(APP)
    slot, _ = await sdk.open(state, KEY)

    def fail(*args, **kwargs):
        if failure == "raised":
            raise OSError("store unavailable")
        return False

    monkeypatch.setattr(state.conversation_log, "update_metadata_if", fail)
    with pytest.raises(OSError):
        await sdk.open(state, KEY, sandbox="strict")
    assert slot.sandbox_floor == ""
    assert chat_sandbox_floor.floor_for(SESSION) == ""


@pytest.mark.asyncio
async def test_cancellation_does_not_strand_a_committed_floor(tmp_path, monkeypatch):
    import threading

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    sdk = ChatSlotSDK(APP)
    slot, _ = await sdk.open(state, KEY)
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    write = state.conversation_log.update_metadata_if

    def persist(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(30), "the test did not release its writer"
        return write(*args, **kwargs)

    monkeypatch.setattr(state.conversation_log, "update_metadata_if", persist)
    task = asyncio.create_task(sdk.open(state, KEY, sandbox="strict"))
    try:
        await asyncio.wait_for(started.wait(), 30)
        task.cancel()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 30)
    assert slot.sandbox_floor == chat_sandbox_floor.floor_for(SESSION) == "strict"


@pytest.mark.asyncio
async def test_cold_open_without_sandbox_keeps_the_archived_floor(tmp_path):
    state = _make_state(tmp_path)
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        SESSION,
        {"_type": "metadata", "app": APP, "sandbox_floor": "strict", "closed": True},
    )
    slot, created = await ChatSlotSDK(APP).open(state, KEY)

    assert created
    assert slot.sandbox_floor == "strict"
    assert chat_sandbox_floor.session_tier("auto", SESSION) == "strict"


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", [False, True])
@pytest.mark.parametrize("delete_key", [SESSION, f"dashboard_{KEY}"])
async def test_permanent_delete_retires_only_the_deleted_chats_floor(
    tmp_path, monkeypatch, replacement, delete_key
):
    from kiro_crew.dashboard.handlers.sessions_parts.delete_claim import (
        _capture_history_delete_claim,
    )
    from kiro_crew.dashboard.handlers.sessions_parts.slot_teardown import (
        _remove_slot_for_history_key,
    )

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: "auto")
    state = _make_state(tmp_path)
    state.sessions.session_keys.return_value = set()
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        SESSION,
        {"_type": "metadata", "app": APP, "sandbox_floor": "strict", "closed": True},
    )
    chat_sandbox_floor.note_floor(SESSION, "strict")
    claim = _capture_history_delete_claim(state, delete_key)
    assert await asyncio.to_thread(state.conversation_log.delete_session, delete_key)
    if replacement:
        await ChatSlotSDK(APP).open(state, KEY, sandbox="strict")

    await _remove_slot_for_history_key(state, delete_key, delete_claim=claim)
    assert chat_sandbox_floor.floor_for(SESSION) == ("strict" if replacement else "")
    slot, _ = await ChatSlotSDK(APP).open(state, KEY)
    assert slot.sandbox_floor == ("strict" if replacement else "")


@pytest.mark.asyncio
@pytest.mark.parametrize("write_ok", [False, True])
async def test_floor_only_create_answers_only_after_persistence(tmp_path, monkeypatch, write_ok):
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import chat_handlers

    state = _make_state(tmp_path)
    cfg = KiroCrewConfig()
    cfg.agent.sandbox = "auto"
    monkeypatch.setattr(chat_handlers, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", lambda *args, **kwargs: None)
    if not write_ok:
        monkeypatch.setattr(state.conversation_log, "update_metadata_if", lambda *a, **kw: False)
    raw = json.dumps({"name": KEY, "sandbox": "strict"}).encode()
    request = make_mocked_request(
        "POST",
        "/api/chat/slots",
        headers={"Content-Type": "application/json", "Content-Length": str(len(raw))},
        payload=BodyStreamPayload(raw),
    )
    request.app["state"] = state
    response = await chat_handlers.api_chat_slot_create(request)

    if write_ok:
        assert response.status == 200, response.text
        meta = await asyncio.to_thread(state.conversation_log.get_metadata, SESSION)
        assert meta["sandbox_floor"] == "strict"
        assert chat_sandbox_floor.floor_for(SESSION) == "strict"
    else:
        assert response.status == 503, response.text
        payload = json.loads(response.text)
        assert payload["code"] == "sandbox_floor_unpersisted"
        assert payload["error"] == "Could not save the chat's sandbox floor. Try again."
        assert chat_sandbox_floor.floor_for(SESSION) == ""
        assert state.get_slot(KEY) is None
