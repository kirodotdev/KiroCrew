"""Chat creation rollback and owner-first turns preserve the chat's shared state.

The primary chat test file exceeds 1,600 lines; these regressions use its harness.
"""

from __future__ import annotations

import asyncio
import json
import threading

import pytest
from aiohttp.test_utils import make_mocked_request
from test_crew_api_chat_conversations import (  # noqa: F401 -- fixtures register by import
    CLAIM,
    WRITE,
    _base_grants,
    _hermetic_home,
    _open,
    _preview_on,
    _slot_of,
    _turn,
)
from test_crew_api_chat_conversations import client as _chat_client
from test_crew_api_chat_conversations import grants as _grants_fixture
from test_crew_api_grant_turn import BOT, GRANT, _contract_error

from kiro_crew.dashboard import chat_tag_grants
from kiro_crew.dashboard import crew_api_chat_conversations as work_chats
from kiro_crew.dashboard import crew_api_conversations as conversations
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.local_authorization import LocalCredential
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import await_until

client = _chat_client
grants = _grants_fixture


def _request(client):
    request = make_mocked_request("POST", "/v1/conversations", app=client.app)
    request["app"] = CLAIM
    request["user"] = "app:" + GRANT
    request[CREDENTIAL_KEY] = LocalCredential(
        client_id="notely-desktop",
        grant_id=GRANT,
        scopes=frozenset(WRITE.split()),
        namespace="default",
    )
    return request


@pytest.mark.asyncio
async def test_cancel_during_birth_keeps_the_committed_chat(client, monkeypatch) -> None:
    log = client.state.conversation_log
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = log.update_metadata_if
    written = []

    def held_birth(key, *args):
        result = original(key, *args)
        written.append(key)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "birth write was not released"
        return result

    monkeypatch.setattr(log, "update_metadata_if", held_birth)
    task = asyncio.create_task(
        conversations._created(_request(client), {}, work_chats.ChatAsk("Work", "Folder", ()))
    )
    try:
        await await_until(entered, what="birth write committed")
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="cancelled create finished its birth write")
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)

    (key,) = written
    reloaded = ConversationLog(log._dir)
    assert reloaded.has_log(key)
    assert not reloaded.get_metadata(key).get("closed")
    assert len(client.state._slots) == 1
    assert not client.state._slots_under_construction
    assert len(client.state._folders) == 1
    records = client.app[conversations.CONVERSATIONS_KEY].listed(conversations.Caller(GRANT))
    assert len(records) == 1
    from kiro_crew.dashboard.crew_api_instance_events import CONVERSATION_CREATED, OWNER_STREAM

    events = client.app[conversations.CONVERSATIONS_KEY].instance.events_after(OWNER_STREAM, 0, 10)
    assert [(e["type"], e["conversation"]) for e in events["events"]] == [
        (CONVERSATION_CREATED, records[0]["id"])
    ]


@pytest.mark.parametrize("write_succeeds", [True, False])
@pytest.mark.asyncio
async def test_cancel_during_record_write_uses_its_confirmed_result(
    client, monkeypatch, write_succeeds
) -> None:
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = conversations._create_within_limit
    recorded = []

    def held_record(*args):
        record = original(*args) if write_succeeds else None
        recorded.append(args[3])
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "record write was not released"
        return record

    monkeypatch.setattr(conversations, "_create_within_limit", held_record)
    task = asyncio.create_task(
        conversations._created(_request(client), {}, work_chats.ChatAsk("Work", "", ()))
    )
    try:
        await await_until(entered, what="record write reached its result")
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="cancelled create settled its record")
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)

    (conversation_id,) = recorded
    key = work_chats.slot_key(conversation_id)
    assert (client.state.get_slot(key) is not None) is write_succeeds
    assert not client.state._slots_under_construction
    reloaded = ConversationLog(client.state.conversation_log._dir)
    assert reloaded.has_log("dashboard:" + key) is write_succeeds
    assert not reloaded.get_metadata("dashboard:" + key).get("closed")
    store = client.app[conversations.CONVERSATIONS_KEY]
    assert (store.load(conversation_id, conversations.Caller(GRANT)) is not None) is write_succeeds
    from kiro_crew.dashboard.crew_api_instance_events import CONVERSATION_CREATED, OWNER_STREAM

    events = store.instance.events_after(OWNER_STREAM, 0, 10)["events"]
    assert [(e["type"], e["conversation"]) for e in events] == (
        [(CONVERSATION_CREATED, conversation_id)] if write_succeeds else []
    )


@pytest.mark.parametrize(
    "change",
    [{"name": "Owner renamed"}, {"parent_id": "parent"}, {"color": "#ef4444"}, {"collapsed": True}],
)
@pytest.mark.asyncio
async def test_failed_record_keeps_folder_the_owner_changed(client, monkeypatch, change) -> None:
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    client.state._folders.append({"id": "parent", "name": "Parent", "parent_id": ""})

    def failed_record(*args):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(30), "record write was not released"
        raise OSError("record write failed")

    monkeypatch.setattr(conversations, "_create_within_limit", failed_record)
    task = asyncio.create_task(_open(client, {"title": "Work", "folder": "Folder"}))
    try:
        await await_until(entered, what="record write started")
        (created,) = [f for f in client.state._folders if f["id"] != "parent"]
        folder_id = created["id"]

        def owner_edit(folders):
            folder = next(f for f in folders if f["id"] == folder_id)
            folder.update(change)
            return True, None

        await client.state.mutate_folders(owner_edit)
        release.set()
        response, body = await await_until(task, what="failed open rolled back")
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)

    _contract_error(response, body, 503, "instance_unavailable")
    (kept,) = [f for f in client.state._folders if f["id"] == folder_id]
    assert all(kept[field] == value for field, value in change.items())
    assert not client.state._slots
    assert not client.state._slots_under_construction
    assert client.app[conversations.CONVERSATIONS_KEY].listed(conversations.Caller(GRANT)) == []


@pytest.mark.asyncio
async def test_distinct_lowercase_tag_names_are_not_casefolded_together(client) -> None:
    assert chat_tag_grants.seed_default_grants([])
    client.state._tags = [{"id": "street1", "name": "Straße"}, {"id": "street2", "name": "Strasse"}]

    response, body = await _open(client, {"tags": ["Straße", "Strasse", "STRASSE"]})

    assert response.status == 200, body
    assert _slot_of(client, body["id"]).tags == ["street1", "street2"]


@pytest.mark.asyncio
async def test_cancel_during_folder_write_removes_the_committed_folder(client, monkeypatch):
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = client.state._write_folders_confirmed
    written = []

    def held_folder(path, snapshot):
        original(path, snapshot)
        if snapshot:
            written.append(path)
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(30), "folder write was not released"

    monkeypatch.setattr(client.state, "_write_folders_confirmed", held_folder)
    task = asyncio.create_task(
        conversations._created(_request(client), {}, work_chats.ChatAsk("Work", "Folder", ()))
    )
    try:
        await await_until(entered, what="folder write committed")
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task, what="cancelled create drained its folder rollback")
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)

    (path,) = written
    assert json.loads(path.read_text(encoding="utf-8")) == []
    assert not client.state._slots
    assert not client.state._slots_under_construction
    assert not client.state._folders
    assert client.app[conversations.CONVERSATIONS_KEY].listed(conversations.Caller(GRANT)) == []


@pytest.mark.parametrize("count", [100, 101])
@pytest.mark.asyncio
async def test_tag_count_is_checked_before_creating_anything(client, count):
    assert chat_tag_grants.seed_default_grants([])
    names = [f"tag-{i}" for i in range(count)]
    client.state._tags = [{"id": name, "name": name} for name in names]
    response, body = await _open(client, {"folder": "Folder", "tags": names})
    store = client.app[conversations.CONVERSATIONS_KEY]
    if count == 100:
        assert response.status == 200, body
        assert _slot_of(client, body["id"]).tags == names
        assert store.load(body["id"], conversations.Caller(GRANT))["chat"]["tags"] == names
    else:
        assert response.status == 422, body
        assert body["error"]["code"] == "invalid_request"
        assert body["error"]["message"] == "crew.chat.tags holds at most 100 names; got 101"
        assert not client.state._slots
        assert not client.state._folders
        assert store.listed(conversations.Caller(GRANT)) == []


@pytest.mark.asyncio
async def test_tag_count_counts_duplicates_as_sent(client):
    assert chat_tag_grants.seed_default_grants([])
    client.state._tags = [{"id": "tag", "name": "Tag"}]
    response, body = await _open(client, {"tags": ["Tag"] * 101})
    assert response.status == 422, body
    assert body["error"]["message"] == "crew.chat.tags holds at most 100 names; got 101"
    assert not client.state._slots
    assert client.app[conversations.CONVERSATIONS_KEY].listed(conversations.Caller(GRANT)) == []


@pytest.mark.asyncio
async def test_record_keeps_each_exact_tag_spelling_once_after_strip(client):
    assert chat_tag_grants.seed_default_grants([])
    client.state._tags = [{"id": "street1", "name": "Straße"}, {"id": "street2", "name": "Strasse"}]
    response, body = await _open(client, {"tags": [" Straße ", "Straße", "Strasse", "STRASSE"]})
    assert response.status == 200, body
    expected = ["Straße", "Strasse", "STRASSE"]
    assert body["crew"]["chat"]["tags"] == expected
    record = client.app[conversations.CONVERSATIONS_KEY].load(
        body["id"], conversations.Caller(GRANT)
    )
    assert record["chat"]["tags"] == expected
    assert _slot_of(client, body["id"]).tags == ["street1", "street2"]


@pytest.mark.asyncio
async def test_failed_open_keeps_folder_reused_by_an_unpublished_open(client, monkeypatch):
    from kiro_crew.dashboard import chat_handlers, chat_utils_awaits

    first_birth = asyncio.Event()
    fail_first = asyncio.Event()
    second_assigned = asyncio.Event()
    release_second = asyncio.Event()
    persist = chat_handlers._persist_birth_line
    drain = chat_utils_awaits.run_to_completion
    assignments = 0

    async def held_assignment(aw):
        nonlocal assignments
        assigning = aw.cr_code.co_name == "assign_folder"
        result = await drain(aw)
        if assigning:
            assignments += 1
            if assignments == 2:
                second_assigned.set()
                await asyncio.wait_for(release_second.wait(), timeout=30)
        return result

    async def failed_birth(state, slot):
        if slot.title == "First":
            first_birth.set()
            await asyncio.wait_for(fail_first.wait(), timeout=30)
            return False
        return await persist(state, slot)

    monkeypatch.setattr(chat_utils_awaits, "run_to_completion", held_assignment)
    monkeypatch.setattr(chat_handlers, "_persist_birth_line", failed_birth)
    first = asyncio.create_task(_open(client, {"title": "First", "folder": "Shared"}))
    tasks = [first]
    try:
        await await_until(first_birth, what="first open reached birth persistence")
        second = asyncio.create_task(_open(client, {"title": "Second", "folder": "Shared"}))
        tasks.append(second)
        await await_until(second_assigned, what="second open reused the folder")
        fail_first.set()
        response, body = await await_until(first, what="first open rolled back")
        _contract_error(response, body, 503, "instance_unavailable")
        (folder,) = client.state._folders
        release_second.set()
        response, body = await await_until(second, what="second open committed")
        assert response.status == 200, body
        assert _slot_of(client, body["id"]).folder_id == folder["id"]
        assert client.state._folders == [folder]
    finally:
        fail_first.set()
        release_second.set()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=30)


@pytest.mark.asyncio
async def test_owner_first_turn_fixes_bot_before_an_app_turn(client):
    response, opened = await _open(client, {"title": "Work"})
    assert response.status == 200, opened
    slot = _slot_of(client, opened["id"])
    # The owner's send binds the Bot; the shared turn dispatch increments this
    # counter without writing an API response into the conversation record.
    slot.agent = BOT
    slot.append("user", "owner's first question", "msg msg-u")
    slot._turns_started += 1
    await client.turn(client.state, slot, "owner's first question")
    record = client.app[conversations.CONVERSATIONS_KEY].load(
        opened["id"], conversations.Caller(GRANT)
    )
    assert record["model"] is None
    assert record["turns"] == []
    before = list(slot.messages)
    entered = len(client.turn.entered)
    client.grants.bots_a_turn_may_run.side_effect = lambda grant_id, now_is: [BOT, "writer"]

    response, body = await _turn(client, opened["id"], "must not append", model="writer")

    _contract_error(response, body, 409, "chat_bot_fixed")
    assert slot.messages == before
    assert slot.agent == BOT
    assert len(client.turn.entered) == entered
    assert not slot._turn_admission_reserved
    response, body = await _turn(client, opened["id"], "same Bot", model=BOT)
    assert (response.status, body["status"]) == (200, "completed")
    assert slot.agent == BOT
    assert len(client.turn.entered) == entered + 1


@pytest.mark.asyncio
async def test_a_chat_with_no_turn_does_not_fix_its_initial_bot(client):
    response, opened = await _open(client, {})
    assert response.status == 200, opened
    slot = _slot_of(client, opened["id"])
    slot.agent = "writer"
    assert slot._turns_started == 0

    response, body = await _turn(client, opened["id"], model=BOT)

    assert (response.status, body["status"]) == (200, "completed")
    assert slot.agent == BOT


@pytest.mark.asyncio
async def test_failed_create_keeps_folder_of_a_committed_closed_chat(client, monkeypatch):
    from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history
    from kiro_crew.dashboard.chat_handlers import close_slot

    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    create = conversations._create_within_limit
    monkeypatch.setattr(conversations, "GRANT_EMPTY_CONVERSATIONS_MAX", 1)

    def held_create(store, metadata, caller, conversation_id, chat):
        if chat["title"] == "First":
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(30), "first record write was not released"
        return create(store, metadata, caller, conversation_id, chat)

    monkeypatch.setattr(conversations, "_create_within_limit", held_create)
    first = asyncio.create_task(_open(client, {"title": "First", "folder": "Shared"}))
    try:
        await asyncio.wait_for(entered.wait(), timeout=30)
        response, opened = await asyncio.wait_for(
            _open(client, {"title": "Second", "folder": "Shared"}), timeout=30
        )
        assert response.status == 200, opened
        slot = _slot_of(client, opened["id"])
        key, folder_id = slot.key, slot.folder_id
        await asyncio.wait_for(close_slot(client.state, slot, key), timeout=30)
        assert key not in client.state._slots
        release.set()
        response, body = await asyncio.wait_for(first, timeout=30)
        _contract_error(response, body, 403, "conversation_limit_reached")
        assert any(folder["id"] == folder_id for folder in client.state._folders)
        outcome = await asyncio.wait_for(
            resume_slot_from_history(client.state, name=key, history_key="dashboard:" + key),
            timeout=30,
        )
        assert outcome.refusal is None
        assert outcome.slot.folder_id == folder_id
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(first, return_exceptions=True), timeout=30)
