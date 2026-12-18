"""``crew.chat`` on ``POST /v1/conversations`` past the grant's empty-conversation
limit: the create is refused before the chat opens, so it leaves nothing behind.

The routes run on ``test_crew_api_chat_conversations``'s harness.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_crew_api_chat_conversations import (  # noqa: F401 -- fixtures register by import
    CLAIM,
    WRITE,
    _base_grants,
    _hermetic_home,
    _open,
    _preview_on,
)
from test_crew_api_chat_conversations import client as _chat_client
from test_crew_api_chat_conversations import grants as _grants_fixture
from test_crew_api_grant_turn import GRANT, _as_grant, _contract_error

from kiro_crew.dashboard import chat_handlers, create_rate_limit
from kiro_crew.dashboard import crew_api_chat_conversations as work_chats
from kiro_crew.dashboard import crew_api_conversations
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller
from kiro_crew.dashboard.slot_list_pass import shared_slot_pass
from kiro_crew.dashboard.state_parts import slots_push

client = _chat_client
grants = _grants_fixture


@pytest.mark.asyncio
async def test_a_chat_create_over_the_limit_opens_nothing_and_spends_no_budget(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(crew_api_conversations, "GRANT_EMPTY_CONVERSATIONS_MAX", 1)
    kept = await client.post("/v1/conversations", json={}, headers=_as_grant(scopes=WRITE))
    assert kept.status == 200, await kept.json()
    charged: list[tuple[str, str]] = []
    saved: list[Any] = []
    closed: list[str] = []

    def _allow(verb: str, key: str) -> bool:
        charged.append((verb, key))
        return True

    async def _birth_line(state, slot) -> bool:
        saved.append(slot.key)
        return True

    async def _close_slot(state, slot, name, **_kwargs) -> None:
        closed.append(name)
        state._slots.pop(name, None)

    monkeypatch.setattr(create_rate_limit, "allow_create", _allow)
    monkeypatch.setattr(chat_handlers, "_persist_birth_line", _birth_line)
    monkeypatch.setattr(chat_handlers, "close_slot", _close_slot)
    slots, folders = set(client.state._slots), list(client.state._folders)

    response, body = await _open(client, {"title": "Weekly", "folder": "Reports"})

    _contract_error(response, body, 403, "conversation_limit_reached")
    assert charged == []
    assert set(client.state._slots) == slots
    assert client.state._folders == folders
    # No birth line was written and no session was closed into History.
    assert (saved, closed) == ([], [])
    listed = client.app[CONVERSATIONS_KEY].listed(Caller(GRANT))
    assert [row["id"] for row in listed] == [(await kept.json())["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["birth", "record", "limit", "success"])
async def test_chat_publication_waits_for_its_record(client, monkeypatch, outcome) -> None:
    state = client.state
    store = client.app[CONVERSATIONS_KEY]
    before_slots, before_folders = set(state._slots), list(state._folders)
    frames: list[tuple[list[dict], list[dict]]] = []
    queue: asyncio.Queue = asyncio.Queue()
    put = queue.put_nowait

    def capture(note):
        if note.get("_type") == "slots":
            frames.append((note["_slots_list"], store.listed(Caller(GRANT))))
        put(note)

    monkeypatch.setattr(queue, "put_nowait", capture)
    state._sse_queues.append(queue)
    # Restore the real broadcaster that the turn harness replaces with a mock.
    monkeypatch.setattr(state, "push_slots_update", slots_push.push_slots_update.__get__(state))
    monkeypatch.setattr(state, "_slots_broadcast_interval", 0.0)
    monkeypatch.setattr(
        "kiro_crew.dashboard.state._slots_broadcast_interval_for", lambda _size: 0.0
    )
    real_write = crew_api_conversations._create_within_limit

    def write(*args):
        if outcome == "record":
            raise OSError("record write failed")
        if outcome == "limit":
            return None
        return real_write(*args)

    monkeypatch.setattr(crew_api_conversations, "_create_within_limit", write)
    if outcome == "birth":

        async def fail_birth(*args):
            return False

        monkeypatch.setattr(chat_handlers, "_persist_birth_line", fail_birth)
    try:
        response, body = await _open(client, {"title": "Atomic", "folder": "New folder"})
        assert frames, "the SSE listener must receive the final slots snapshot"
        rows = [
            (row, records)
            for frame, records in frames
            for row in frame
            if row["key"] not in before_slots
        ]
        if outcome == "success":
            assert response.status == 200, body
            assert len(rows) == 1
            row, records = rows[0]
            assert row["title"] == "Atomic"
            assert row["folder_id"]
            assert [record["id"] for record in records] == [body["id"]]
            assert records[0]["chat"]["slot"] == row["key"]
        else:
            status, code = (
                (403, "conversation_limit_reached")
                if outcome == "limit"
                else (503, "instance_unavailable")
            )
            _contract_error(response, body, status, code)
            assert rows == []
            assert set(state._slots) == before_slots
            assert state._folders == before_folders
            assert store.listed(Caller(GRANT)) == []
    finally:
        state._sse_queues.remove(queue)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["folder", "birth", "record"])
@pytest.mark.parametrize("succeeds", [True, False])
async def test_direct_snapshots_hide_a_chat_until_both_writes_commit(
    client, monkeypatch, stage, succeeds
) -> None:
    state = client.state
    store = client.app[CONVERSATIONS_KEY]
    unrelated = state.get_or_create_slot("chat-unrelated")
    queue: asyncio.Queue = asyncio.Queue()
    state._sse_queues.append(queue)
    monkeypatch.setattr(state, "push_slots_update", slots_push.push_slots_update.__get__(state))
    monkeypatch.setattr(state, "_slots_broadcast_interval", 0.0)
    monkeypatch.setattr(
        "kiro_crew.dashboard.state._slots_broadcast_interval_for", lambda _size: 0.0
    )
    before_slots = set(state._slots)
    before_live = state.live_slot_count()
    before_creator = state.creator_slot_count(CLAIM)
    before_folders = list(state._folders)
    entered, release = asyncio.Event(), asyncio.Event()
    real_folder = work_chats._folder_id
    real_birth = chat_handlers._persist_birth_line
    real_to_thread = asyncio.to_thread
    real_write = crew_api_conversations._create_within_limit
    real_end = state.end_slot_construction
    ending_rows = []

    async def hold():
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=30)

    async def folder(*args):
        if stage == "folder":
            await hold()
        return await real_folder(*args)

    async def birth(*args):
        if stage == "birth":
            await hold()
            if not succeeds:
                return False
        return await real_birth(*args)

    async def to_thread(func, /, *args, **kwargs):
        if func is real_write:
            if stage == "record":
                await hold()
            if not succeeds and stage != "birth":
                raise OSError("record write failed")
        return await real_to_thread(func, *args, **kwargs)

    def end(key):
        ending_rows.extend(state.serialize_slots())
        real_end(key)

    monkeypatch.setattr(work_chats, "_folder_id", folder)
    monkeypatch.setattr(chat_handlers, "_persist_birth_line", birth)
    monkeypatch.setattr(asyncio, "to_thread", to_thread)
    monkeypatch.setattr(state, "end_slot_construction", end)
    opening = asyncio.create_task(_open(client, {"title": "Atomic", "folder": "Reports"}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=30)
        (key,) = set(state._slots) - before_slots
        # Hidden from snapshots, but still registered for admission and rollback.
        assert state.live_slot_count() == before_live + 1
        assert state.creator_slot_count(CLAIM) == before_creator + 1
        slot = state._slots[key]
        assert slot._app == CLAIM
        assert len(store.listed(Caller(GRANT))) == (1 if stage == "birth" else 0)
        assert not state.conversation_log.has_log(chat_handlers.slot_history_key(slot))
        assert key not in {row["key"] for row in state.serialize_slots()}
        snapshot = await asyncio.wait_for(shared_slot_pass(state, dashboard_user=True), timeout=30)
        assert key not in {row["key"] for row in snapshot.rows}
        assert state.get_slot(key) is None
        while not queue.empty():
            queue.get_nowait()
        unrelated.title = "Changed while another chat opens"
        state.push_slots_update()
        frames = []
        while not queue.empty():
            note = queue.get_nowait()
            if note.get("_type") == "slots":
                frames.append(note["_slots_list"])
        assert frames, "another chat's update must not wait for this open"
        for frame in frames:
            rows_by_key = {row["key"]: row for row in frame}
            assert rows_by_key[unrelated.key]["title"] == unrelated.title
            assert key not in rows_by_key
        assert not release.is_set()
    finally:
        release.set()
        try:
            response, body = await asyncio.wait_for(opening, timeout=30)
        finally:
            state._sse_queues.remove(queue)

    assert key not in state._slots_under_construction
    metadata = state.conversation_log.get_metadata(chat_handlers.slot_history_key(slot))
    assert bool(metadata) is succeeds
    assert not metadata.get("closed")
    assert key not in {row["key"] for row in ending_rows}
    rows = {row["key"] for row in state.serialize_slots()}
    snapshot = await asyncio.wait_for(shared_slot_pass(state, dashboard_user=True), timeout=30)
    assert (key in rows) is succeeds
    assert (key in {row["key"] for row in snapshot.rows}) is succeeds
    if succeeds:
        assert response.status == 200, body
        assert store.load(body["id"], Caller(GRANT))["chat"]["slot"] == key
        assert work_chats.slot_for_turn(state, {"slot": key, "archived": False}, CLAIM) is slot
    else:
        _contract_error(response, body, 503, "instance_unavailable")
        assert set(state._slots) == before_slots
        assert state.live_slot_count() == before_live
        assert state.creator_slot_count(CLAIM) == before_creator
        assert state._folders == before_folders
        assert store.listed(Caller(GRANT)) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ceiling", ["creator", "global"])
async def test_a_slot_is_reserved_before_the_folder_step(client, monkeypatch, ceiling) -> None:
    if ceiling == "creator":
        monkeypatch.setattr("kiro_crew.dashboard.state.max_slots_per_creator", lambda: 1)
    else:
        monkeypatch.setattr(responses, "MAX_LIVE_SLOTS", client.state.live_slot_count() + 1)
    real_folder = work_chats._folder_id
    rival = []

    async def folder(state, name, claim):
        result = await real_folder(state, name, claim)
        if name == "First":
            rival.append(await _open(client, {"folder": "Rival"}))
        return result

    monkeypatch.setattr(work_chats, "_folder_id", folder)
    first = await _open(client, {"folder": "First"})
    results = [first, *rival]
    assert sorted(response.status for response, _ in results) == [200, 429]
    (refused,) = [(response, body) for response, body in results if response.status == 429]
    _contract_error(*refused, 429, "concurrency_limit")
    (kept,) = [body for response, body in results if response.status == 200]
    assert [f["name"] for f in client.state._folders if f.get("owner_app") == CLAIM] == [
        kept["crew"]["chat"]["folder"]
    ]
    assert first[0].status == 200
    assert rival[0][0].status == 429


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["record", "limit"])
async def test_a_failed_record_removes_the_new_slot_and_folder(
    client, monkeypatch, failure
) -> None:
    before_slots, before_folders = set(client.state._slots), list(client.state._folders)

    def refuse(*args):
        if failure == "record":
            raise OSError("record write failed")
        return None

    monkeypatch.setattr(crew_api_conversations, "_create_within_limit", refuse)
    response, body = await _open(client, {"folder": "Uncommitted"})
    status, code = (
        (503, "instance_unavailable")
        if failure == "record"
        else (403, "conversation_limit_reached")
    )
    _contract_error(response, body, status, code)
    assert set(client.state._slots) == before_slots
    assert client.state._folders == before_folders
    assert client.app[CONVERSATIONS_KEY].listed(Caller(GRANT)) == []
