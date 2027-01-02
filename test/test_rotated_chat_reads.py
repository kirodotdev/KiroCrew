"""Reads of an open dashboard chat after another writer's size rotation (#ISSUE).

``ConversationLog.append`` rotates a transcript past ``_SESSION_MAX_BYTES``: the
oldest rows move to ``sessions/archive/`` and the slot's next save re-bases its
live-file count (``test_chat_save_after_rotation``). Slot detail pages the
archive-inclusive corpus (``read_messages_chained_full``), so a rewind that
names a row or a position has to agree with it, and the bounded page reader
has to count the rotated rows.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
)
from test_chat_save_after_rotation import _inject_workflow_result

TURNS = 400


@pytest.fixture(autouse=True)
def _no_agent_run(_floor_monkeypatch):
    """A rewind starts no agent."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock(return_value=None)
    )


def _restore(state):
    """A gateway restart: the chat comes back with its newest 500 rows in memory."""
    from kiro_crew.dashboard.chat import restore_recent_sessions

    state._slots.clear()
    restore_recent_sessions(state, window_minutes=9999)
    return state._slots["s1"]


async def _rotated_open_chat(tmp_path, monkeypatch, *, released=False, turns=TURNS, save=True):
    """A long chat a workflow result rotated while it was open, then saved.

    With *released*, the idle chat first handed all but its newest 100 rows back
    to the file, so the rotation takes only rows older than the window. With fewer *turns*
    than the window holds, every row the rotation takes is a window row. With
    *save* False, the chat stays as the rotation left it: its row count still
    names the rows the rotation moved.
    """
    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, released, turns)
    log = state.conversation_log
    # A workflow the chat launched finishes: its window row, and the durable copy
    # whose append rotates the file.
    await _inject_workflow_result(state, key, monkeypatch)
    assert log.rotation_generation(key) == 1
    assert slot._dirty
    if not save:
        return state, slot, key
    from kiro_crew.dashboard.chat import _save_slot_to_history

    await asyncio.to_thread(_save_slot_to_history, state, slot)
    # The rotation moves only the 300 rows the last full save wrote ahead of its
    # window: the window stays, and with *released* 401 more of the prefix.
    assert (slot._disk_older_count, slot._disk_older_generation) == (401 if released else 0, 1)
    return state, slot, key


async def _open_chat_at_the_cap(tmp_path, monkeypatch, released=False, turns=TURNS):
    """A long saved chat whose next append rotates it."""
    import kiro_crew.history as history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

    state = _make_state(tmp_path)
    state.sessions._session_map.get = MagicMock(return_value="")
    slot = state.get_or_create_slot("s1")
    for i in range(turns):
        at = f"2026-05-21T16:{i // 60:02d}:{i % 60:02d}"
        slot.append("user", f"question {i}", "msg msg-u", ts=f"{at}Z")
        slot.append("assistant", f"answer {i}", "msg msg-a", ts=f"{at}.500Z")
    slot.drain()
    await asyncio.to_thread(_save_slot_to_history, state, slot)
    slot = _restore(state)
    if released:
        slot.append("assistant", "noted", "msg msg-a")
        await asyncio.to_thread(_save_slot_to_history, state, slot)
        slot._dirty = False
        assert slot.release_saved_head(100) == 401
    key = _history_key_for("s1")
    log = state.conversation_log
    path = log._path(key)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size + 50)
    assert log.rotation_generation(key) == 0
    return state, slot, key


def _corpus(state, key) -> list[str]:
    from kiro_crew.dashboard.chat_handlers import _collapse_wire_rows

    rows = _collapse_wire_rows(state.conversation_log.read_messages_chained_full(key))
    return [m.get("content") for m in rows]


async def _page(client, **query) -> dict:
    resp = await client.get("/api/chat/slots/s1", params={"limit": "50", **query})
    assert resp.status == 200, await resp.text()
    return await resp.json()


@pytest.mark.asyncio
async def test_a_rewind_by_index_on_a_rotated_chat_is_refused(tmp_path, monkeypatch):
    """Slot detail counts the archived rows; the rewind cannot place them, so it cuts nothing."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch)
    before = [m.get("content") for m in slot.messages]
    lines = state.conversation_log._path(key).read_bytes()
    async with TestClient(TestServer(_make_app(state))) as client:
        for index in (20, len(_corpus(state, key)) - 2):
            resp = await client.post(
                "/api/chat/slots/s1/rewind", json={"at_message_index": index, "content": "edited"}
            )
            assert resp.status == 409, await resp.text()
            assert (await resp.json())["code"] == "rewind_rotated_chat"
    assert [m.get("content") for m in slot.messages] == before
    assert state.conversation_log._path(key).read_bytes() == lines


@pytest.mark.asyncio
async def test_pages_stay_bounded_after_the_rotated_save(tmp_path, monkeypatch):
    """No page of the newest rows reads the whole corpus after the rotated save."""
    from kiro_crew.history import ConversationLog

    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, released=True)
    full_reads: list[str] = []
    real = ConversationLog.read_messages_chained_full

    def _counting(self, k):
        full_reads.append(k)
        return real(self, k)

    async with TestClient(TestServer(_make_app(state))) as client:
        monkeypatch.setattr(ConversationLog, "read_messages_chained_full", _counting)
        page = await _page(client)
        assert full_reads == []
        monkeypatch.setattr(ConversationLog, "read_messages_chained_full", real)
        corpus = _corpus(state, key)
        assert [m.get("content") for m in page["messages"]] == corpus[-50:]
        assert page["total"] == len(corpus)


def _unreadable_archive(monkeypatch):
    """The archive directory cannot be listed."""
    import kiro_crew.history_projection_reads as reads

    def _refuse(*_args):
        raise PermissionError("archive")

    monkeypatch.setattr("kiro_crew.dashboard.archived_prefix.count", _refuse)
    monkeypatch.setattr(reads.TranscriptReadProjection, "read_rotated_messages", _refuse)


@pytest.mark.asyncio
async def test_an_unreadable_archive_refuses_a_rewind(tmp_path, monkeypatch):
    """The rewind does not answer from the live file alone."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch)
    before = [m.get("content") for m in slot.messages]
    index = len(_corpus(state, key)) - 2
    _unreadable_archive(monkeypatch)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/rewind",
            json={"at_message_index": index, "content": "edited"},
        )
        assert resp.status == 409, await resp.text()
        assert (await resp.json())["code"] == "rewind_rotated_chat"
    assert [m.get("content") for m in slot.messages] == before


async def _refused_by_index(state, slot, key):
    before = [m.get("content") for m in slot.messages]
    lines = state.conversation_log._path(key).read_bytes()
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/rewind", json={"at_message_index": 20, "content": "edited"}
        )
        assert resp.status == 409, await resp.text()
        assert (await resp.json())["code"] == "rewind_rotated_chat"
    assert [m.get("content") for m in slot.messages] == before
    assert state.conversation_log._path(key).read_bytes() == lines


@pytest.mark.asyncio
async def test_a_too_deeply_nested_rotation_record_refuses_the_rewind(tmp_path, monkeypatch):
    """A record the JSON decoder cannot parse without recursing too deep: 409, not 500."""
    from kiro_crew.history_archive_text import _record_file

    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch)
    record = _record_file(state.conversation_log._dir, key)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")
    await _refused_by_index(state, slot, key)


@pytest.mark.asyncio
async def test_a_stored_tab_id_that_is_not_hashable_refuses_the_rewind(tmp_path, monkeypatch):
    """A list stored as the chat's ``tab_id`` breaks the chain lookup: 409, not 500."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch)
    await asyncio.to_thread(
        state.conversation_log.update_metadata, key, {"tab_id": ["not", "hashable"]}
    )
    await _refused_by_index(state, slot, key)


async def _ts_rewind(state, slot, content: str):
    held = next(m for m in slot.messages if m.get("content") == content)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/rewind", json={"ts": held["ts"], "content": "edited"}
        )
        return resp.status, await resp.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("save", [False, True])
@pytest.mark.parametrize("prompt", ["question 10", "question 149"])
async def test_a_ts_rewind_on_a_rotated_chat_is_refused(tmp_path, monkeypatch, save, prompt):
    """An archived prompt and the newest one alike: refused, the window and the file kept."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150, save=save)
    before = [m.get("content") for m in slot.messages]
    corpus = _corpus(state, key)
    status, body = await _ts_rewind(state, slot, prompt)
    assert status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    assert "fork" in body["error"]
    assert [m.get("content") for m in slot.messages] == before
    assert _corpus(state, key) == corpus


@pytest.mark.asyncio
@pytest.mark.parametrize("save", [False, True])
async def test_an_edit_resend_on_a_rotated_chat_is_refused(tmp_path, monkeypatch, save):
    """The sibling edit route refuses the same way: nothing cut, nothing resent."""
    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150, save=save)
    before = [m.get("content") for m in slot.messages]
    corpus = _corpus(state, key)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    async with TestClient(TestServer(_edit_resend_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/edit-resend", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    assert [m.get("content") for m in slot.messages] == before
    assert _corpus(state, key) == corpus


@pytest.mark.asyncio
async def test_a_send_that_starts_during_the_rotation_read_keeps_its_turn(tmp_path, monkeypatch):
    """The edit sees the reply that started while it read the rotation state, and refuses."""
    from kiro_crew.dashboard import chat_rewind

    state, slot, _key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    before = [m.get("content") for m in slot.messages]
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    reply = asyncio.get_running_loop().create_future()

    def send_starts(_log, _key):
        slot.task = reply  # a plain send publishes its task without the slot lock
        return False

    monkeypatch.setattr(chat_rewind, "_rotated", send_starts)
    try:
        async with TestClient(TestServer(_edit_resend_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/s1/edit-resend", json={"ts": held["ts"], "content": "edited"}
            )
            body = await resp.json()
        assert resp.status == 409, body
        assert body["code"] == "slot_running"
        assert slot.task is reply
        assert [m.get("content") for m in slot.messages] == before
    finally:
        reply.cancel()


def _edit_resend_app(state):
    from aiohttp import web

    from kiro_crew.dashboard.chat_regenerate import api_chat_slot_edit_resend

    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/edit-resend", api_chat_slot_edit_resend)
    return app


@pytest.mark.asyncio
async def test_a_rotation_after_the_probe_refuses_the_edit(tmp_path, monkeypatch):
    """A workflow result rotates the chat while the edit awaits: 409, the edit not saved."""
    from kiro_crew.dashboard import chat_handlers

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")

    landed = []

    async def rotation_lands(*_args):
        await _inject_workflow_result(state, key, monkeypatch)
        landed.append(state.conversation_log.rotation_generation(key))
        return None

    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", rotation_lands)
    async with TestClient(TestServer(_edit_resend_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/edit-resend", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert landed == [1]
    assert resp.status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    contents = [m.get("content") for m in slot.messages]
    assert "question 149" in contents and "edited" not in contents
    assert "edited" not in _corpus(state, key)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_a_rotation_after_the_probe_keeps_the_native_conversation(
    tmp_path, monkeypatch, route
):
    """The refused edit tears nothing down: the next turn resumes the same conversation."""
    from kiro_crew.dashboard import chat_rewind

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    teardowns: list[str] = []

    async def _recorded(*args, **_kwargs):
        teardowns.append(str(args[:1]))
        return True

    state.sessions.discard_conversation = _recorded
    state.sessions.swap_conversation = _recorded
    state.sessions.aflush = AsyncMock()
    real_probe = chat_rewind._rotation_probe

    def probe_then_rotation(log, k):
        answer = real_probe(log, k)
        log.append(k, "assistant", "a workflow result " * 20)  # past the cap: rotates
        assert log.rotation_generation(k) == 1
        return answer

    monkeypatch.setattr(chat_rewind, "_rotation_probe", probe_then_rotation)
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/api/chat/slots/s1/{route}", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    assert teardowns == []
    state.sessions.aflush.assert_not_awaited()
    assert "edited" not in _corpus(state, key)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_a_rotation_during_the_teardown_restores_the_resume_id(tmp_path, monkeypatch, route):
    """The save refuses the edit, so the next turn resumes the conversation the teardown cleared."""
    from kiro_crew.dashboard import chat_rewind
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.session_map import SessionMap

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    session_map = state.sessions._session_map = SessionMap()
    session_key = effective_session_key(slot)
    session_map.set(session_key, "native-before-edit")
    # Its kiro-cli session file is on disk; only a commit deletes it.
    monkeypatch.setattr(session_map, "get", session_map.mapped_sid)
    deleted: list[str] = []

    async def _deleted(sid):
        deleted.append(sid)

    monkeypatch.setattr(chat_rewind, "_delete_orphan_kiro_session", _deleted)
    torn_down: list[str] = []

    async def teardown_then_rotation(k, **_kwargs):
        torn_down.append(k)
        session_map.clear_sid(k)  # what the real teardown does to the pointer
        state.conversation_log.append(key, "assistant", "a workflow result " * 20)
        assert state.conversation_log.rotation_generation(key) == 1
        return True

    state.sessions.discard_conversation = teardown_then_rotation
    state.sessions.aflush = AsyncMock()
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/api/chat/slots/s1/{route}", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    assert torn_down == [session_key]
    assert session_map.has_sid(session_key)
    assert session_map.mapped_sid(session_key) == "native-before-edit"
    assert state.sessions.aflush.await_count == 2  # the cleared sid, then the restored one
    assert deleted == []
    assert "edited" not in _corpus(state, key)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_a_save_that_raises_after_the_teardown_restores_the_resume_id(
    tmp_path, monkeypatch, route
):
    """A 503 from a save that could not read the file still points the next turn back."""
    from kiro_crew.dashboard import chat_rewind
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.slot_persistence import write_guards
    from kiro_crew.session_map import SessionMap

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    session_map = state.sessions._session_map = SessionMap()
    session_key = effective_session_key(slot)
    session_map.set(session_key, "native-before-edit")
    monkeypatch.setattr(session_map, "get", session_map.mapped_sid)
    deleted: list[str] = []

    async def _deleted(sid):
        deleted.append(sid)

    monkeypatch.setattr(chat_rewind, "_delete_orphan_kiro_session", _deleted)

    def _locked(*_args, **_kwargs):
        raise PermissionError("the file is locked by another process")

    async def teardown(k, **_kwargs):
        session_map.clear_sid(k)  # what the real teardown does to the pointer
        monkeypatch.setattr(write_guards, "read_line_for_save", _locked)
        return True

    state.sessions.discard_conversation = teardown
    state.sessions.aflush = AsyncMock()
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/api/chat/slots/s1/{route}", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 503, body
    assert session_map.has_sid(session_key)
    assert session_map.mapped_sid(session_key) == "native-before-edit"
    assert state.sessions.aflush.await_count == 2  # the cleared sid, then the restored one
    assert deleted == []
    assert "edited" not in _corpus(state, key)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_a_headerless_transcript_rotated_during_the_edit_refuses_it(
    tmp_path, monkeypatch, route
):
    """A file with no metadata line records no rotation generation: the save refuses anyway."""
    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    log = state.conversation_log
    path = log._path(key)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    assert '"_type"' in lines[0]
    path.write_text("".join(lines[1:]), encoding="utf-8")  # a legacy channel transcript
    log._invalidate_cache(key)
    assert log.get_metadata(key) == {}

    async def teardown_then_rotation(*_args, **_kwargs):
        log.append(key, "assistant", "a channel reply " * 20)  # past the cap: rotates
        return True

    state.sessions.discard_conversation = teardown_then_rotation
    state.sessions.aflush = AsyncMock()
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/api/chat/slots/s1/{route}", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    assert "edited" not in _corpus(state, key)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_a_header_written_after_a_headerless_rotation_still_refuses_the_edit(
    tmp_path, monkeypatch, route
):
    """A generation-0 metadata line that lands after the rotation does not let the edit through."""
    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    log = state.conversation_log
    path = log._path(key)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    header = json.loads(lines[0])
    assert header.get("_type")
    header.pop("rotation_generation", None)
    path.write_text("".join(lines[1:]), encoding="utf-8")  # a legacy channel transcript
    log._invalidate_cache(key)
    assert log.get_metadata(key) == {}

    async def teardown_then_rotation_then_flush(*_args, **_kwargs):
        log.append(key, "assistant", "a channel reply " * 20)  # past the cap: rotates
        # A save of the chat's owed rows then writes a metadata line still at generation 0.
        path.write_text(json.dumps(header) + "\n" + path.read_text(encoding="utf-8"), "utf-8")
        log._invalidate_cache(key)
        assert log.get_metadata(key) and log.rotation_generation(key) == 0
        return True

    state.sessions.discard_conversation = teardown_then_rotation_then_flush
    state.sessions.aflush = AsyncMock()
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/api/chat/slots/s1/{route}", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    assert "edited" not in _corpus(state, key)


@pytest.mark.asyncio
async def test_a_rewind_that_keeps_sub_agents_refuses_a_headerless_transcript(
    tmp_path, monkeypatch
):
    """A file with no metadata line cannot show a rotation during the swap, so none starts."""
    import kiro_crew.history as history

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    log = state.conversation_log
    path = log._path(key)
    monkeypatch.setattr(history, "_SESSION_MAX_BYTES", path.stat().st_size * 100)  # far from it
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    assert '"_type"' in lines[0]
    path.write_text("".join(lines[1:]), encoding="utf-8")  # a legacy channel transcript
    log._invalidate_cache(key)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_completion.subagents_attached_async",
        AsyncMock(return_value=True),
    )
    state.sessions.swap_conversation = AsyncMock(return_value="swapped")
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/rewind", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    state.sessions.swap_conversation.assert_not_awaited()
    state.sessions.discard_conversation.assert_not_awaited()
    assert "edited" not in _corpus(state, key)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_a_hand_off_that_fails_after_the_commit_keeps_the_edit(tmp_path, monkeypatch, route):
    """The edit is on disk, so the cleared resume id is not put back."""
    from kiro_crew.dashboard import display_verdicts
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.session_map import SessionMap

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    session_map = state.sessions._session_map = SessionMap()
    session_key = effective_session_key(slot)
    session_map.set(session_key, "native-before-edit")
    monkeypatch.setattr(session_map, "get", session_map.mapped_sid)

    def _no_thread():
        raise RuntimeError("can't start new thread")

    async def teardown(k, **_kwargs):
        session_map.clear_sid(k)  # what the real teardown does to the pointer
        monkeypatch.setattr(display_verdicts, "submit_committed", _no_thread)
        return True

    state.sessions.discard_conversation = teardown
    state.sessions.aflush = AsyncMock()
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/api/chat/slots/s1/{route}", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 200, body
    assert "edited" in _corpus(state, key)
    assert not session_map.has_sid(session_key)
    assert state.sessions.aflush.await_count == 1  # the cleared sid only


@pytest.mark.asyncio
async def test_a_rewind_that_keeps_sub_agents_refuses_a_chat_near_rotation(tmp_path, monkeypatch):
    """The swap cannot be undone, so a chat a rotation could reach mid-swap is refused first."""
    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils_completion.subagents_attached_async",
        AsyncMock(return_value=True),
    )
    state.sessions.swap_conversation = AsyncMock(return_value="swapped")
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/rewind", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    state.sessions.swap_conversation.assert_not_awaited()
    state.sessions.discard_conversation.assert_not_awaited()
    assert "edited" not in _corpus(state, key)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_a_tab_rebound_after_the_rotation_read_refuses_the_edit(tmp_path, monkeypatch, route):
    """The rotation answer was about the old transcript: 409, and neither is written."""
    from kiro_crew.dashboard import chat_rewind

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    real_probe = chat_rewind._rotation_probe

    def probe_then_rebind(log, k):
        answer = real_probe(log, k)
        slot.linked_session_key = "cron:nightly"  # a cron injection re-links the tab
        return answer

    monkeypatch.setattr(chat_rewind, "_rotation_probe", probe_then_rebind)
    app = _edit_resend_app(state) if route == "edit-resend" else _make_app(state)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            f"/api/chat/slots/s1/{route}", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 409, body
    assert body["code"] == "rewind_slot_rebound"
    assert "edited" not in _corpus(state, key)
    assert "edited" not in _corpus(state, "cron:nightly")


@pytest.mark.asyncio
async def test_a_rotation_a_periodic_save_rebased_before_the_write_refuses_the_edit(
    tmp_path, monkeypatch
):
    """The rotation and a periodic save both land just before the edit's write: still 409."""
    from kiro_crew.dashboard import chat_regenerate
    from kiro_crew.dashboard.chat import _save_slot_to_history

    state, slot, key = await _open_chat_at_the_cap(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")
    real_save = chat_regenerate.save_slot_off_loop

    async def rotated_and_rebased_first(*args, **kwargs):
        await _inject_workflow_result(state, key, monkeypatch)
        await asyncio.to_thread(_save_slot_to_history, state, slot)
        assert slot._disk_older_generation == 1
        return await real_save(*args, **kwargs)

    monkeypatch.setattr(chat_regenerate, "save_slot_off_loop", rotated_and_rebased_first)
    async with TestClient(TestServer(_edit_resend_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/s1/edit-resend", json={"ts": held["ts"], "content": "edited"}
        )
        body = await resp.json()
    assert resp.status == 409, body
    assert body["code"] == "rewind_rotated_chat"
    assert "edited" not in _corpus(state, key)


@pytest.mark.asyncio
async def test_a_tab_closed_during_the_rotation_read_is_not_found(tmp_path, monkeypatch):
    """The close wins over the rotation answer on both routes: 404, not a fork hint."""
    from kiro_crew.dashboard import chat_rewind

    state, slot, _key = await _rotated_open_chat(tmp_path, monkeypatch, turns=150)
    held = next(m for m in slot.messages if m.get("content") == "question 149")

    def closed_meanwhile(_log, _key):
        state._slots.pop("s1", None)
        return True

    monkeypatch.setattr(chat_rewind, "_rotated", closed_meanwhile)
    for route, app in (("edit-resend", _edit_resend_app(state)), ("rewind", _make_app(state))):
        state._slots["s1"] = slot
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                f"/api/chat/slots/s1/{route}", json={"ts": held["ts"], "content": "edited"}
            )
            body = await resp.json()
        assert resp.status == 404, (route, body)
        assert body["code"] == "slot_not_found"


@pytest.mark.asyncio
async def test_a_channel_window_rebuild_drops_the_rotated_part(tmp_path, monkeypatch):
    """Rebuilt from the live file, the slot keeps no rotated rows from before."""
    from kiro_crew.dashboard.channel_slots import _rebuild_window

    state, slot, key = await _rotated_open_chat(tmp_path, monkeypatch, released=True)
    slot._disk_older_rotated_rows = 7
    slot._dirty = False
    rows = await asyncio.to_thread(state.conversation_log.read_messages, key)
    _rebuild_window(slot, rows)
    assert slot._disk_older_rotated_rows == 0


def test_a_cron_tab_hydrate_drops_the_rotated_part(tmp_path):
    """A reused slot hydrated with its hidden prefix counts no rotated rows from before."""
    from kiro_crew.dashboard.cron_inject import hydrate_slot_from_history

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1")
    slot._disk_older_rotated_rows = 7
    hydrate_slot_from_history(slot, [{"role": "user", "content": "hi"}], hidden=(3, 3))
    assert (slot._disk_older_count, slot._disk_older_rotated_rows) == (3, 0)
