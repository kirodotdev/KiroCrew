"""Conversation commitment precedes the birth transcript that publishes a chat in History."""

from __future__ import annotations

import asyncio
import threading

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_crew_api_chat_conversations import (  # noqa: F401 -- fixtures register by import
    _base_grants,
    _hermetic_home,
    _open,
    _preview_on,
)
from test_crew_api_chat_conversations import client as _chat_client
from test_crew_api_chat_conversations import grants as _grants_fixture

from kiro_crew.dashboard import crew_api_chat_conversations as work_chats
from kiro_crew.dashboard import crew_api_conversations as conversations
from kiro_crew.dashboard.handlers.sessions_parts.history_reads import api_sessions
from kiro_crew.history import transcript_stem

client = _chat_client
grants = _grants_fixture


@pytest_asyncio.fixture
async def history(client):
    app = web.Application()
    app["state"] = client.state
    app.router.add_get("/api/sessions", api_sessions)
    browser = TestClient(TestServer(app, host="127.0.0.1"))
    await asyncio.wait_for(browser.start_server(), timeout=30)
    try:
        yield browser
    finally:
        await asyncio.wait_for(browser.close(), timeout=30)


async def _rows(history, log, surface, key, scoped):
    if surface == "list":
        response = await asyncio.wait_for(history.get("/api/sessions"), timeout=30)
        assert response.status == 200
        body = await asyncio.wait_for(response.json(), timeout=30)
        return body["sessions"]
    return await asyncio.wait_for(
        asyncio.to_thread(
            log.search_sessions,
            surface,
            by_meaning=False,
            keys={transcript_stem(key)} if scoped else None,
        ),
        timeout=30,
    )


@pytest.mark.parametrize("surface", ["list", "Work", "title:Work", "title:Work Work"])
@pytest.mark.parametrize("outcome", ["commit", "failed_record"])
@pytest.mark.parametrize("scoped", [False, True], ids=["indexed", "direct"])
@pytest.mark.asyncio
async def test_history_waits_for_record_commit(
    client, history, monkeypatch, surface, outcome, scoped
):
    log = client.state.conversation_log
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = conversations._create_within_limit
    born = []

    def held_record(*args):
        history_key = "dashboard:" + work_chats.slot_key(args[3])
        born.append((history_key, log.has_log(history_key)))
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(60), "conversation write was not released"
        if outcome == "failed_record":
            raise OSError("conversation write failed")
        return original(*args)

    monkeypatch.setattr(conversations, "_create_within_limit", held_record)
    task = asyncio.create_task(_open(client, {"title": "Work"}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=30)
        ((key, existed_at_record_write),) = born
        assert not existed_at_record_write
        assert not log.has_log(key)
        assert await _rows(history, log, surface, key, scoped) == []
        release.set()
        response, _body = await asyncio.wait_for(task, timeout=30)
        assert response.status == (503 if outcome == "failed_record" else 200)
        rows = await _rows(history, log, surface, key, scoped)
        assert [transcript_stem(row["key"]) for row in rows] == (
            [] if outcome == "failed_record" else [transcript_stem(key)]
        )
        assert log.has_log(key) is (outcome == "commit")
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)


@pytest.mark.parametrize("surface", ["list", "Work", "title:Work", "title:Work Work"])
@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed"])
@pytest.mark.asyncio
async def test_history_does_not_need_the_conversation_record(
    client, history, monkeypatch, surface, closed
):
    def unreadable(*_args):
        raise OSError("record unavailable")

    response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    key = "dashboard:" + work_chats.slot_key(opened["id"])
    log = client.state.conversation_log
    await asyncio.wait_for(
        asyncio.to_thread(log.update_metadata, key, {"closed": closed}), timeout=30
    )
    monkeypatch.setattr(conversations.ConversationStore, "load", unreadable)
    rows = await _rows(history, log, surface, key, False)
    assert [transcript_stem(row["key"]) for row in rows] == [transcript_stem(key)]


@pytest.mark.parametrize("delete_fails", [False, True])
@pytest.mark.parametrize("partial_birth", [False, True])
@pytest.mark.asyncio
async def test_failed_birth_deletes_its_committed_record(
    client, monkeypatch, delete_fails, partial_birth
):
    from test_crew_api_grant_turn import GRANT, _as_grant

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM

    state = client.state
    store = client.app[conversations.CONVERSATIONS_KEY]
    caller = conversations.Caller(GRANT)
    delete = store.delete
    persist = chat_handlers._persist_birth_line
    born = []
    deleted = []
    loop_thread = threading.current_thread()

    async def failed_birth(state, slot):
        cid = "conv_" + slot.key.removeprefix("resp-g-c-")
        record = await asyncio.wait_for(asyncio.to_thread(store.load, cid, caller), timeout=30)
        assert record["chat"]["slot"] == slot.key
        assert slot.key in state._slots_under_construction
        assert state.get_slot(slot.key) is None
        assert not state.conversation_log.has_log("dashboard:" + slot.key)
        born.append(cid)
        if partial_birth:
            assert await persist(state, slot)
        return False

    def checked_delete(*args):
        assert threading.current_thread() is not loop_thread
        deleted.append(args[0])
        if delete_fails:
            raise OSError("record deletion unavailable")
        return delete(*args)

    monkeypatch.setattr(chat_handlers, "_persist_birth_line", failed_birth)
    monkeypatch.setattr(store, "delete", checked_delete)
    response, body = await asyncio.wait_for(
        _open(client, {"title": "Work", "folder": "Work"}), timeout=30
    )
    assert response.status == 503, body
    assert body["error"]["code"] == "instance_unavailable"
    (cid,) = born
    key = work_chats.slot_key(cid)
    assert deleted == [cid]
    assert not state._slots
    assert not state._slots_under_construction
    assert not state._folders
    assert not state.conversation_log.has_log("dashboard:" + key)
    assert state.conversation_log.list_sessions() == []
    record = await asyncio.wait_for(asyncio.to_thread(store.load, cid, caller), timeout=30)
    assert (record is not None) is delete_fails

    page = store.instance.events_after(OWNER_STREAM, 0, 100)
    assert [event["type"] for event in page["events"]] == (
        ["conversation.created"]
        if delete_fails
        else ["conversation.created", "conversation.deleted"]
    )
    if delete_fails:
        assert work_chats.served(record, state._slots)["state"] == "closed"
        reader = _as_grant(scopes="conversations:read")
        response = await asyncio.wait_for(
            client.get(f"/v1/conversations/{cid}", headers=reader), 30
        )
        body = await asyncio.wait_for(response.json(), timeout=30)
        assert response.status == 200, body
        assert body["crew"]["chat"]["state"] == "closed"
        assert not record["chat"].get("opening")
        monkeypatch.setattr(store, "delete", delete)
        response = await asyncio.wait_for(
            client.delete(
                f"/v1/conversations/{cid}",
                headers=_as_grant(scopes="responses:write chats:write"),
            ),
            timeout=30,
        )
        assert response.status == 200
        assert await asyncio.wait_for(asyncio.to_thread(store.load, cid, caller), 30) is None


@pytest.mark.parametrize(
    "path", ["inline", "prefetched", "recent", "recent_sync", "open", "open_lazy"]
)
@pytest.mark.asyncio
async def test_record_without_a_birth_transcript_is_closed_after_restart(client, path):
    from test_crew_api_chat_conversations_resume import RESUMED, _restart_restore
    from test_crew_api_grant_turn import GRANT

    store = client.app[conversations.CONVERSATIONS_KEY]
    record = await asyncio.wait_for(
        asyncio.to_thread(
            store.create,
            {},
            conversations.Caller(GRANT),
            conversation_id=RESUMED,
            chat=work_chats.record_of(work_chats.ChatAsk("Work", "", ()), RESUMED),
        ),
        timeout=30,
    )
    key = work_chats.slot_key(RESUMED)
    await asyncio.wait_for(
        _restart_restore(client, key, path, save=False, expected=False), timeout=30
    )
    assert not client.state.conversation_log.has_log("dashboard:" + key)
    assert client.state.conversation_log.list_sessions() == []
    assert work_chats.served(record, client.state._slots)["state"] == "closed"


@pytest.mark.parametrize("outcome", ["commit", "failed_record"])
@pytest.mark.parametrize(
    "surface",
    ["get", "list", "metadata", "items", "events", "archive", "delete", "taken", "created"],
)
@pytest.mark.asyncio
async def test_conversation_waits_for_record_finalization(client, monkeypatch, outcome, surface):
    from test_crew_api_grant_turn import GRANT, _as_grant

    from kiro_crew.dashboard.crew_api_instance_events import CONVERSATION_CREATED, OWNER_STREAM

    store = client.app[conversations.CONVERSATIONS_KEY]
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    finish = store.finish_opening
    born = []

    def held_finish(cid, caller):
        assert store._path(cid).is_file()
        born.append(cid)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(60)
        if outcome == "failed_record":
            raise OSError("final write unavailable")
        return finish(cid, caller)

    async def created_events():
        page = await asyncio.wait_for(
            asyncio.to_thread(store.instance.events_after, OWNER_STREAM, 0, 100), timeout=30
        )
        return [e for e in page["events"] if e["type"] == CONVERSATION_CREATED]

    monkeypatch.setattr(store, "finish_opening", held_finish)
    task = asyncio.create_task(_open(client, {"title": "Work"}))
    headers = _as_grant(scopes="responses:write chats:write conversations:read")
    try:
        await asyncio.wait_for(entered.wait(), timeout=30)
        (cid,) = born
        path = f"/v1/conversations/{cid}"
        assert not client.state.conversation_log.has_log("dashboard:" + work_chats.slot_key(cid))
        if surface == "created":
            assert await created_events() == []
        else:
            method, target, extra = "get", path, {}
            if surface == "list":
                target = "/v1/conversations"
            elif surface == "metadata":
                method, extra = "post", {"json": {"metadata": {"pending": "changed"}}}
            elif surface == "items":
                target += "/items"
            elif surface == "events":
                target = f"/v1/crew/events?conversation={cid}&since=0"
            elif surface == "archive":
                method, target = "post", path + "/archive"
            elif surface in ("delete", "taken"):
                method = "delete"
                if surface == "taken":
                    assert store.claim(cid)
            try:
                response = await asyncio.wait_for(
                    client.request(method, target, headers=headers, **extra), timeout=30
                )
                body = await asyncio.wait_for(response.json(), timeout=30)
            finally:
                if surface == "taken":
                    store.release(cid)
            if surface == "list":
                assert response.status == 200, body
                assert body["data"] == []
            else:
                assert response.status == 404, body
                assert body["error"]["code"] == "not_found"
        assert await created_events() == []
        release.set()
        response, body = await asyncio.wait_for(task, timeout=30)
        committed = outcome == "commit"
        assert response.status == (200 if committed else 503), body
        for target in (path, "/v1/conversations"):
            response = await asyncio.wait_for(client.get(target, headers=headers), timeout=30)
            body = await asyncio.wait_for(response.json(), timeout=30)
            if target == path:
                assert response.status == (200 if committed else 404), body
                if committed:
                    assert body["crew"]["chat"]["state"] == "open"
                    assert body["metadata"] == {}
            else:
                assert response.status == 200, body
                assert [row["id"] for row in body["data"]] == ([cid] if committed else [])
        events = await created_events()
        assert [e["conversation"] for e in events] == ([cid] if committed else [])
        assert (store.load(cid, conversations.Caller(GRANT)) is not None) is committed
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)


@pytest.mark.asyncio
async def test_list_snapshot_survives_failed_finalization_without_publishing(client, monkeypatch):
    from test_crew_api_grant_turn import _as_grant

    from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM

    store = client.app[conversations.CONVERSATIONS_KEY]
    entered, release = asyncio.Event(), threading.Event()
    captured = asyncio.Event()
    return_list = threading.Event()
    loop = asyncio.get_running_loop()
    listed = store.listed

    def failed_finish(cid, caller):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(60)
        raise OSError("final write unavailable")

    def held_list(caller):
        rows = listed(caller)
        assert len(rows) == 1
        loop.call_soon_threadsafe(captured.set)
        assert return_list.wait(60)
        return rows

    monkeypatch.setattr(store, "finish_opening", failed_finish)
    create = asyncio.create_task(_open(client, {"title": "Work"}))
    listing = None
    try:
        await asyncio.wait_for(entered.wait(), timeout=30)
        monkeypatch.setattr(store, "listed", held_list)
        listing = asyncio.create_task(
            client.get("/v1/conversations", headers=_as_grant(scopes="conversations:read"))
        )
        await asyncio.wait_for(captured.wait(), timeout=30)
        release.set()
        response, _ = await asyncio.wait_for(create, timeout=30)
        assert response.status == 503
        return_list.set()
        response = await asyncio.wait_for(listing, timeout=30)
        body = await asyncio.wait_for(response.json(), timeout=30)
        assert body["data"] == []
        events = await asyncio.wait_for(
            asyncio.to_thread(store.instance.events_after, OWNER_STREAM, 0, 100), timeout=30
        )
        assert events["events"] == []
    finally:
        release.set()
        return_list.set()
        tasks = [create] + ([] if listing is None else [listing])
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=30)


@pytest.mark.asyncio
async def test_created_event_precedes_slot_publication_and_delete(client, monkeypatch):
    from test_crew_api_grant_turn import _as_grant

    from kiro_crew.dashboard.crew_api_instance_events import (
        CONVERSATION_CREATED,
        CONVERSATION_DELETED,
        OWNER_STREAM,
    )

    store = client.app[conversations.CONVERSATIONS_KEY]
    end = client.state.end_slot_construction
    seen = []
    announced = []
    announce = store.instance.announce

    def checked_announce(kind, cid):
        announced.append(kind)
        return announce(kind, cid)

    monkeypatch.setattr(store.instance, "announce", checked_announce)

    def checked_end(key):
        page = store.instance.events_after(OWNER_STREAM, 0, 100)
        seen.extend(event["type"] for event in page["events"])
        end(key)

    monkeypatch.setattr(client.state, "end_slot_construction", checked_end)
    response, body = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200, body
    assert seen == [CONVERSATION_CREATED]
    cid = body["id"]
    assert "opening" not in body["crew"]["chat"]
    headers = _as_grant(scopes="conversations:read")
    for target in (f"/v1/conversations/{cid}", "/v1/conversations"):
        read = await asyncio.wait_for(client.get(target, headers=headers), timeout=30)
        assert read.status == 200
        data = await asyncio.wait_for(read.json(), timeout=30)
        assert (data["id"] if "id" in data else data["data"][0]["id"]) == cid
    response = await asyncio.wait_for(
        client.delete(
            f"/v1/conversations/{cid}",
            headers=_as_grant(scopes="responses:write chats:write"),
        ),
        timeout=30,
    )
    assert response.status == 200
    assert announced == [CONVERSATION_CREATED, CONVERSATION_DELETED]


@pytest.mark.asyncio
async def test_final_record_write_failure_leaves_no_birth(client, monkeypatch):
    from test_crew_api_grant_turn import GRANT

    store = client.app[conversations.CONVERSATIONS_KEY]
    write = store._write
    born = []
    announced = []
    announce = store.instance.announce

    def tracked_announce(kind, cid):
        announced.append(kind)
        return announce(kind, cid)

    monkeypatch.setattr(store.instance, "announce", tracked_announce)

    def fail_final(record):
        if not record["chat"].get("opening"):
            born.append(record["id"])
            raise OSError("final write unavailable")
        write(record)

    monkeypatch.setattr(store, "_write", fail_final)
    response, body = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 503, body
    (cid,) = born
    assert store.load(cid, conversations.Caller(GRANT)) is None
    assert not client.state._slots
    assert not client.state._slots_under_construction
    log = client.state.conversation_log
    key = "dashboard:" + work_chats.slot_key(cid)
    assert not log.has_log(key)
    assert log.list_sessions() == []
    assert log.search_sessions("Work", by_meaning=False) == []
    assert announced == []


@pytest.mark.parametrize("opening", [True, False, "true", 1, None])
def test_opening_is_a_private_boolean(opening):
    cid = "conv_" + "a" * 32
    chat = work_chats.record_of(work_chats.ChatAsk("Work", "", ()), cid)
    chat["opening"] = opening
    assert work_chats.checked(chat, cid) is isinstance(opening, bool)
    if isinstance(opening, bool):
        record = {"chat": chat}
        assert (conversations.public_record(None, record) is None) is opening
        assert "opening" not in work_chats.served(record, None)


@pytest.mark.parametrize(
    "path", ["inline", "prefetched", "recent", "recent_sync", "open", "open_lazy"]
)
@pytest.mark.asyncio
async def test_pending_record_with_birth_does_not_restore(client, path):
    from test_crew_api_chat_conversations_resume import _restart_restore
    from test_crew_api_grant_turn import GRANT

    store = client.app[conversations.CONVERSATIONS_KEY]
    response, body = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    cid = body["id"]
    record = store.load(cid, conversations.Caller(GRANT))
    record["chat"]["opening"] = True
    store._write(record)
    key = work_chats.slot_key(cid)
    history_key = "dashboard:" + key
    meta = client.state.conversation_log.get_metadata(history_key)
    assert work_chats.restored_line(meta, key, history_key) is None
    await asyncio.wait_for(
        _restart_restore(client, key, path, save=False, expected=False), timeout=30
    )
    assert conversations.public_record(None, store.load(cid, conversations.Caller(GRANT))) is None
    assert store.sweep() == 0
    assert store._path(cid).is_file()


@pytest.mark.asyncio
async def test_public_readers_wait_until_created_event_is_written(client, monkeypatch):
    from test_crew_api_grant_turn import GRANT, _as_grant

    from kiro_crew.dashboard.crew_api_instance_events import CONVERSATION_CREATED, OWNER_STREAM

    store = client.app[conversations.CONVERSATIONS_KEY]
    announcing, reading = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    announce, load = store.instance.announce, store.load
    born = []

    def held_announce(kind, cid):
        if kind == CONVERSATION_CREATED:
            born.append(cid)
            assert work_chats.slot_key(cid) in client.state._slots_under_construction
            loop.call_soon_threadsafe(announcing.set)
            assert release.wait(60)
        return announce(kind, cid)

    def observed_load(cid, caller):
        loop.call_soon_threadsafe(reading.set)
        return load(cid, caller)

    monkeypatch.setattr(store.instance, "announce", held_announce)
    create = asyncio.create_task(_open(client, {"title": "Work"}))
    readers = []
    try:
        await asyncio.wait_for(announcing.wait(), timeout=30)
        (cid,) = born
        monkeypatch.setattr(store, "load", observed_load)
        for target in (f"/v1/conversations/{cid}", "/v1/conversations"):
            reading.clear()
            readers.append(
                asyncio.create_task(
                    client.get(target, headers=_as_grant(scopes="conversations:read"))
                )
            )
            await asyncio.wait_for(reading.wait(), timeout=30)
            assert not readers[-1].done()
        release.set()
        response, body = await asyncio.wait_for(create, timeout=30)
        assert response.status == 200, body
        for reader in readers:
            response = await asyncio.wait_for(reader, timeout=30)
            assert response.status == 200
            body = await asyncio.wait_for(response.json(), timeout=30)
            assert (body["id"] if "id" in body else body["data"][0]["id"]) == cid
        page = store.instance.events_after(OWNER_STREAM, 0, 100)
        assert [event["type"] for event in page["events"]] == [CONVERSATION_CREATED]
        assert store.discard_opening(cid, conversations.Caller(GRANT)) is False
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(create, *readers, return_exceptions=True), timeout=30)


@pytest.mark.asyncio
async def test_birth_is_written_only_after_record_and_event_commit(client, history, monkeypatch):
    from test_crew_api_grant_turn import GRANT

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM

    store = client.app[conversations.CONVERSATIONS_KEY]
    entered, release = asyncio.Event(), asyncio.Event()
    persist = chat_handlers._persist_birth_line
    born = []

    async def held_birth(state, slot):
        born.append("conv_" + slot.key.removeprefix("resp-g-c-"))
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=60)
        return await persist(state, slot)

    monkeypatch.setattr(chat_handlers, "_persist_birth_line", held_birth)
    create = asyncio.create_task(_open(client, {"title": "Work"}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=30)
        (cid,) = born
        key = "dashboard:" + work_chats.slot_key(cid)
        record = await asyncio.wait_for(
            asyncio.to_thread(store.load, cid, conversations.Caller(GRANT)), timeout=30
        )
        assert not record["chat"].get("opening")
        page = store.instance.events_after(OWNER_STREAM, 0, 100)
        assert [event["type"] for event in page["events"]] == ["conversation.created"]
        assert not client.state.conversation_log.has_log(key)
        assert await _rows(history, client.state.conversation_log, "list", key, False) == []
        assert work_chats.slot_key(cid) in client.state._slots_under_construction
        release.set()
        response, body = await asyncio.wait_for(create, timeout=30)
        assert response.status == 200, body
        assert client.state.conversation_log.has_log(key)
        assert not client.state._slots_under_construction
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(create, return_exceptions=True), timeout=30)


@pytest.mark.parametrize("removal", ["unavailable", "messages"])
@pytest.mark.asyncio
async def test_failed_birth_closes_transcript_that_cannot_be_removed(client, monkeypatch, removal):
    from kiro_crew.dashboard import chat_handlers

    log = client.state.conversation_log
    persist = chat_handlers._persist_birth_line
    keys = []

    async def failed_birth(state, slot):
        assert await persist(state, slot)
        key = "dashboard:" + slot.key
        keys.append(key)
        if removal == "messages":
            await asyncio.wait_for(
                asyncio.to_thread(log.append, key, "user", "Keep this message"), timeout=30
            )
        return False

    def unavailable(*_args):
        raise OSError("transcript deletion unavailable")

    monkeypatch.setattr(chat_handlers, "_persist_birth_line", failed_birth)
    if removal == "unavailable":
        monkeypatch.setattr(log, "delete_if_metadata_only", unavailable)
    response, body = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 503, body
    (key,) = keys
    assert log.has_log(key)
    assert log.get_metadata(key)["closed"] is True
    assert log.has_messages(key) is (removal == "messages")
    assert not client.state._slots
    assert not client.state._slots_under_construction
