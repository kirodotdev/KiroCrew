"""Expired work-chat history must not remove the grant's ability to close its slot."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest
from test_crew_api_chat_conversations import (  # noqa: F401 -- shared route harness
    GRANT,
    PATH,
    WRITE,
    _as_grant,
    _base_grants,
    _hermetic_home,
    _open,
    _preview_on,
    _slot_of,
    _turn,
)
from test_crew_api_chat_conversations import client as _client_fixture
from test_crew_api_chat_conversations import (  # noqa: F401 -- shared route harness
    grants,
)

from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller
from kiro_crew.dashboard.crew_api_response_records import RETENTION_SECS

client = _client_fixture


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["archive", "delete"])
@pytest.mark.parametrize("reader", ["load", "listed", "sweep", "turn_started"])
async def test_expired_chat_keeps_binding_but_not_history(client, monkeypatch, action, reader):
    store = client.app[CONVERSATIONS_KEY]
    now = [store.clock()]
    monkeypatch.setattr(store, "clock", lambda: now[0])
    response, opened = await _open(client, {"title": "Work"})
    assert response.status == 200
    cid = opened["id"]
    response, turn = await _turn(client, cid)
    assert response.status == 200
    before = store.load(cid, Caller(GRANT))
    assert before["turns"] == [turn["id"]]
    now[0] = before["updated_at"] + RETENTION_SECS

    if reader == "load":
        store.load(cid, Caller(GRANT))
    elif reader == "listed":
        store.listed(Caller(GRANT))
    elif reader == "sweep":
        store.sweep()
    elif reader == "turn_started":
        kept = []
        assert store.claim(cid)
        try:
            renewed = store.turn_started(
                cid, Caller(GRANT), keep_turns=lambda turns, _at: kept.extend(turns)
            )
        finally:
            store.release(cid)
        assert renewed is None
        assert kept == []

    assert store.load(cid, Caller(GRANT)) is None
    record = store.load_binding(cid, Caller(GRANT))
    assert record is not None
    assert record["turns"] == []
    assert record["metadata"] == {}
    assert record["model"] is None
    assert store.load(cid, Caller("another-grant")) is None
    reader_headers = _as_grant(scopes=WRITE + " conversations:read")
    items = await client.get(f"{PATH}/{cid}/items", headers=reader_headers)
    assert items.status == 404
    listing = await client.get(PATH, headers=reader_headers)
    assert (await listing.json())["data"] == []
    for suffix in ("", "/input_items"):
        old_turn = await client.get(f"/v1/responses/{turn['id']}{suffix}", headers=reader_headers)
        assert old_turn.status == 404

    async def close_slot(state, slot, name, **_kwargs):
        state._slots.pop(name)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", close_slot)
    result = (
        await client.post(f"{PATH}/{cid}/archive", headers=_as_grant(scopes=WRITE))
        if action == "archive"
        else await client.delete(f"{PATH}/{cid}", headers=_as_grant(scopes=WRITE))
    )
    assert result.status == 200, await result.json()
    assert _slot_of(client, cid) is None
    assert store.load(cid, Caller(GRANT)) is None
    assert not store._path(cid).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("transient", ["construction", "closing"])
async def test_expired_binding_survives_a_slot_temporarily_outside_the_map(
    client, monkeypatch, transient
):
    from contextlib import nullcontext

    from kiro_crew.dashboard.snapshot_commit import close_in_flight

    store = client.app[CONVERSATIONS_KEY]
    response, opened = await _open(client, {"title": "Work"})
    assert response.status == 200
    cid = opened["id"]
    record = store.load(cid, Caller(GRANT))
    monkeypatch.setattr(store, "clock", lambda: record["updated_at"] + RETENTION_SECS)
    slot = client.state._slots.pop(record["chat"]["slot"])
    if transient == "construction":
        client.state._slots_under_construction.add(slot.key)
    context = (
        close_in_flight(client.state, slot.key, slot) if transient == "closing" else nullcontext()
    )
    try:
        with context:
            assert store.sweep() == 0
            assert store.load(cid, Caller(GRANT)) is None
            assert store.load_binding(cid, Caller(GRANT)) is not None
    finally:
        client.state._slots_under_construction.discard(slot.key)
    assert store.load(cid, Caller(GRANT)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["load", "sweep"])
async def test_owner_closed_expired_chat_binding_is_removed(client, monkeypatch, reader):
    store = client.app[CONVERSATIONS_KEY]
    response, opened = await _open(client, {"title": "Work"})
    assert response.status == 200
    cid = opened["id"]
    record = store.load(cid, Caller(GRANT))
    monkeypatch.setattr(store, "clock", lambda: record["updated_at"] + RETENTION_SECS)
    assert store.load(cid, Caller(GRANT)) is None
    assert store.load_binding(cid, Caller(GRANT)) is not None
    client.state._slots.pop(record["chat"]["slot"])
    if reader == "load":
        assert store.load(cid, Caller(GRANT)) is None
    else:
        assert store.sweep() == 1
    assert not store._path(cid).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["archive", "delete"])
async def test_expired_chat_can_close_without_a_prior_read(client, monkeypatch, action):
    store = client.app[CONVERSATIONS_KEY]
    response, opened = await _open(client, {"title": "Work"})
    assert response.status == 200
    cid = opened["id"]
    record = store.load(cid, Caller(GRANT))
    monkeypatch.setattr(store, "clock", lambda: record["updated_at"] + RETENTION_SECS)

    async def close_slot(state, slot, name, **_kwargs):
        state._slots.pop(name)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", close_slot)
    result = (
        await client.post(f"{PATH}/{cid}/archive", headers=_as_grant(scopes=WRITE))
        if action == "archive"
        else await client.delete(f"{PATH}/{cid}", headers=_as_grant(scopes=WRITE))
    )
    assert result.status == 200, await result.json()
    assert _slot_of(client, cid) is None
    assert not store._path(cid).exists()


@pytest.mark.asyncio
async def test_expiry_inspects_slot_state_on_the_serving_loop(client, monkeypatch):
    import asyncio
    import threading

    from kiro_crew.dashboard import snapshot_commit

    store = client.app[CONVERSATIONS_KEY]
    response, opened = await _open(client, {"title": "Work"})
    assert response.status == 200
    cid = opened["id"]
    record = store.load(cid, Caller(GRANT))
    monkeypatch.setattr(store, "clock", lambda: record["updated_at"] + RETENTION_SECS)
    client.state.bind_serving_loop(asyncio.get_running_loop())
    loop_thread = threading.get_ident()
    visits = []

    class LoopOnlyDict(dict):
        def __contains__(self, key):
            assert threading.get_ident() == loop_thread
            visits.append(key)
            return super().__contains__(key)

    client.state._slots.pop(record["chat"]["slot"])
    monkeypatch.setattr(client.state, "_slots", LoopOnlyDict(client.state._slots))

    def closing(_state):
        assert threading.get_ident() == loop_thread
        return []

    monkeypatch.setattr(snapshot_commit, "slots_with_a_close_in_flight", closing)
    assert await asyncio.to_thread(store.load, cid, Caller(GRANT)) is None
    assert visits == [record["chat"]["slot"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["read", "metadata", "poll", "sse", "resume"])
async def test_expired_chat_is_absent_to_ordinary_readers(client, monkeypatch, operation):
    from kiro_crew.dashboard import crew_api_chat_conversations as work_chats
    from kiro_crew.dashboard import crew_api_events as events

    store = client.app[CONVERSATIONS_KEY]
    response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    cid = opened["id"]
    record = store.load(cid, Caller(GRANT))
    store.set_metadata(cid, Caller(GRANT), {"kept": "until expiry"})
    before = store._path(cid).read_bytes()
    monkeypatch.setattr(store, "clock", lambda: record["updated_at"] + RETENTION_SECS)
    write = Mock(wraps=store._write)
    remove_events = Mock(wraps=store._drop_events)
    listen = Mock(wraps=store.events.listen)
    unlisten = Mock(wraps=store.events.unlisten)
    monkeypatch.setattr(store, "_write", write)
    monkeypatch.setattr(store, "_drop_events", remove_events)
    monkeypatch.setattr(store.events, "listen", listen)
    monkeypatch.setattr(store.events, "unlisten", unlisten)
    headers = _as_grant(scopes=WRITE + " conversations:read")
    if operation == "resume":
        monkeypatch.setattr(
            "kiro_crew.dashboard.crew_api_conversations.ConversationStore", lambda: store
        )
        slot = record["chat"]["slot"]
        claim = await asyncio.wait_for(
            asyncio.to_thread(
                work_chats.bound_resume_app,
                slot,
                "dashboard:" + slot,
                {"app": "local-grant:" + GRANT},
            ),
            timeout=30,
        )
        assert claim == ""
    else:
        if operation == "metadata":
            request = client.post(
                f"{PATH}/{cid}", json={"metadata": {"new": "value"}}, headers=headers
            )
        elif operation in ("poll", "sse"):
            if operation == "sse":
                headers["Accept"] = events.SSE
            request = client.get(
                events.PATH, params={"conversation": cid, "since": "0"}, headers=headers
            )
        else:
            request = client.get(f"{PATH}/{cid}", headers=headers)
        response = await asyncio.wait_for(request, timeout=30)
        try:
            assert response.status == 404
            body = await asyncio.wait_for(response.json(), timeout=30)
            assert body["error"]["code"] == "not_found"
        finally:
            response.close()
    write.assert_not_called()
    remove_events.assert_not_called()
    assert store._path(cid).read_bytes() == before
    assert listen.call_count <= 1
    assert unlisten.call_count == listen.call_count


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["archive", "delete"])
async def test_busy_expired_chat_close_is_retryable(client, monkeypatch, action):
    store = client.app[CONVERSATIONS_KEY]
    response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    cid = opened["id"]
    record = store.load(cid, Caller(GRANT))
    monkeypatch.setattr(store, "clock", lambda: record["updated_at"] + RETENTION_SECS)
    assert store.claim(cid)
    try:
        request = (
            client.post(f"{PATH}/{cid}/archive", headers=_as_grant(scopes=WRITE))
            if action == "archive"
            else client.delete(f"{PATH}/{cid}", headers=_as_grant(scopes=WRITE))
        )
        response = await asyncio.wait_for(request, timeout=30)
        body = await asyncio.wait_for(response.json(), timeout=30)
        assert response.status == 409, body
        assert body["error"]["code"] == "response_in_progress"
    finally:
        store.release(cid)


@pytest.mark.asyncio
async def test_busy_plain_conversation_cannot_be_archived(client):
    store = client.app[CONVERSATIONS_KEY]
    record = store.create({}, Caller(GRANT))
    cid = record["id"]
    assert store.claim(cid)
    try:
        response = await asyncio.wait_for(
            client.post(f"{PATH}/{cid}/archive", headers=_as_grant(scopes=WRITE)), timeout=30
        )
        body = await asyncio.wait_for(response.json(), timeout=30)
        assert response.status == 404, body
        assert body["error"]["code"] == "not_found"
    finally:
        store.release(cid)
