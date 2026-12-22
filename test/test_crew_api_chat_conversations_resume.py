"""A chat resumed from History whose metadata line names a grant is still not that
grant's to drive: a grant reaches a chat only through a conversation it created.

The routes run on ``test_crew_api_chat_conversations``'s harness.
"""

from __future__ import annotations

import asyncio
import json
import threading
from unittest.mock import Mock

import pytest
from test_crew_api_chat_conversations import (  # noqa: F401 -- fixtures register by import
    BOT,
    CLAIM,
    LABEL,
    PATH,
    WRITE,
    _base_grants,
    _hermetic_home,
    _open,
    _preview_on,
    _turn,
)
from test_crew_api_chat_conversations import client as _chat_client
from test_crew_api_chat_conversations import grants as _grants_fixture
from test_crew_api_grant_turn import _as_grant, _contract_error
from test_slot_metadata_codec import _read_back, _slot_folds

from kiro_crew.dashboard import crew_api_chat_conversations as work_chats
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard.chat_api.resume import _materialise_slot_from_history
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

client = _chat_client
grants = _grants_fixture

RESUMED = "conv_" + "0123456789abcdef" * 2
# A close stamped well before any resume. Without ``closed_at`` the reopen guard compares
# the file's mtime with the resume's start, and on Windows those two can tie.
CLOSED_AT = 1767225600.0


@pytest.mark.parametrize("surface", ["get", "list", "metadata"])
@pytest.mark.parametrize("binding", ["archived", "archived_claim", "empty", "foreign", "owned"])
@pytest.mark.asyncio
async def test_conversation_activity_requires_its_live_claim(client, monkeypatch, surface, binding):
    from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history

    response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    cid = opened["id"]
    key = work_chats.slot_key(cid)
    slot = client.state.get_slot(key)
    headers = _as_grant(scopes=WRITE + " conversations:read")
    path = f"{PATH}/{cid}"
    archived = binding.startswith("archived")

    if archived:

        async def close_slot(state, closing_slot, name, **_kwargs):
            await asyncio.wait_for(
                asyncio.to_thread(
                    state.conversation_log.update_metadata,
                    "dashboard:" + name,
                    {
                        "_type": "metadata",
                        "app": CLAIM,
                        "crew_chat_app": dict(LABEL),
                        "closed": True,
                        "closed_at": CLOSED_AT,
                    },
                ),
                timeout=30,
            )
            state._slots.pop(name)

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", close_slot)
        response = await asyncio.wait_for(
            client.post(path + "/archive", headers=headers), timeout=30
        )
        assert response.status == 200
        outcome = await asyncio.wait_for(
            resume_slot_from_history(client.state, name=key, history_key="dashboard:" + key),
            timeout=30,
        )
        assert outcome.refusal is None
        slot = outcome.slot
        assert slot._app == ""
        if binding == "archived_claim":
            slot._app = CLAIM
    elif binding != "owned":
        slot._app = "" if binding == "empty" else "local-grant:another-grant"

    slot._turn_admission_reserved = True
    try:
        request = (
            client.post(path, headers=headers, json={"metadata": {"checked": "yes"}})
            if surface == "metadata"
            else client.get(PATH if surface == "list" else path, headers=headers)
        )
        response = await asyncio.wait_for(request, timeout=30)
        assert response.status == 200
        body = await asyncio.wait_for(response.json(), timeout=30)
        conversation = body["data"][0] if surface == "list" else body
        assert conversation["id"] == cid
        crew = conversation["crew"]
        expected_state = "archived" if archived else "open" if binding == "owned" else "closed"
        assert (crew["status"], crew["chat"]["state"]) == (
            "running" if binding == "owned" else "idle",
            expected_state,
        )
    finally:
        slot._turn_admission_reserved = False


@pytest.mark.parametrize("admission", ["accepted", "engine", "question", "stop"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.asyncio
async def test_first_app_turn_delivers_restored_note_only_after_admission(
    client, monkeypatch, admission, stream
) -> None:
    _r, opened = await _open(client, {"title": "Work"})
    prior = client.state.get_slot(work_chats.slot_key(opened["id"]))
    prior.agent = BOT
    prior._deferred_notes = [
        {
            "id": "held-1",
            "content": "Private held note",
            "cls": "msg msg-note",
            "session": "dashboard:" + prior.key,
            "context": {
                "content": "Private held context",
                "source": "note",
                "injectedAt": 0,
            },
        }
    ]
    meta = json.loads(json.dumps(codec.encode(prior, folds=_slot_folds(prior))))
    client.state._slots.pop(prior.key)
    slot = _materialise_slot_from_history(
        client.state,
        name=prior.key,
        history_key=prior.key,
        meta=meta,
        all_messages=[],
        app=CLAIM,
    )
    client.state.end_slot_construction(slot.key)
    assert len(slot._deferred_notes) == 1
    assert slot._deferred_notes[0]["context"]["content"] == "Private held context"
    assert not slot._pending_context
    broadcast = Mock(wraps=slot._on_message)
    slot._on_message = broadcast
    entered = []

    async def run(state, running, message, **kwargs):
        entered.append(
            (list(running.messages), list(running._pending_context), list(running._pending))
        )
        await client.turn(state, running, message, **kwargs)

    async def engine_refusal(*_args):
        return responses.Refusal(503, "instance_unavailable", "engine unavailable")

    async def audit(*_args):
        if admission == "question":
            slot._question_pending["owner-question"] = {"blocking": False}
        elif admission == "stop":
            slot._stop_generation += 1

    monkeypatch.setattr(responses, "_run_chat", run)
    monkeypatch.setattr(responses, "_audit", audit)
    if admission == "engine":
        monkeypatch.setattr(responses, "_engine_refusal", engine_refusal)
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "hello", "conversation": opened["id"], "stream": stream},
        headers=_as_grant(scopes=WRITE),
    )
    wire = await response.text()
    assert "Private held" not in wire
    assert "held-1" not in wire
    if admission != "accepted":
        assert response.status == {"engine": 503, "question": 409, "stop": 200}[admission]
        assert not entered
        assert len(slot._deferred_notes) == 1
        assert not slot._pending_context
        assert not any(row["role"] in ("inject", "user") for row in slot.messages)
        return

    assert response.status == 200, wire
    ((rows, context, frames),) = entered
    assert [row["role"] for row in rows] == ["inject", "user"]
    assert rows[0]["content"] == "Private held note"
    assert rows[1]["content"] == "hello"
    assert [item["content"] for item in context] == ["Private held context"]
    assert not slot._deferred_notes
    assert not any(frame["role"] == "inject" for frame in frames)
    assert any(
        call.args[0] == slot.key and call.args[1].get("content") == "Private held note"
        for call in broadcast.call_args_list
    )
    if stream:
        events = [json.loads(line[6:]) for line in wire.splitlines() if line.startswith("data: ")]
        assert events[-1]["response"]["status"] == "completed"
    else:
        assert json.loads(wire)["status"] == "completed"


@pytest.mark.asyncio
async def test_a_resumed_chat_that_names_a_grant_cannot_be_driven_by_it(client) -> None:
    meta = {
        "_type": "metadata",
        "created_at": "2026-01-01T00:00:00",
        "app": CLAIM,
        "crew_chat_app": dict(LABEL),
    }
    resumed, _applied, _baseline = _read_back(
        client.state, meta, codec.RESUME, name=work_chats.slot_key(RESUMED)
    )
    # The metadata alone cannot assign app authority or display its label.
    assert resumed._app == ""
    assert resumed._crew_chat_app is None
    writer = _as_grant(scopes=WRITE)

    # No conversation of the grant names it: a turn, an archive and a delete are 404.
    response, body = await _turn(client, RESUMED)
    _contract_error(response, body, 404, "not_found")
    archive = await client.post(f"{PATH}/{RESUMED}/archive", headers=writer)
    _contract_error(archive, await archive.json(), 404, "not_found")
    delete = await client.delete(f"{PATH}/{RESUMED}", headers=writer)
    _contract_error(delete, await delete.json(), 404, "not_found")
    assert client.turn.entered == []
    assert client.state.get_slot(resumed.key) is resumed

    # A chat the grant opens is a new one: its turn never lands in the resumed chat.
    _r, opened = await _open(client, {"title": "Mine"})
    turn, answered = await _turn(client, opened["id"])
    assert turn.status == 200, answered
    (entered,) = client.turn.entered
    assert entered["slot"] is not resumed
    assert entered["slot"].key == work_chats.slot_key(opened["id"])


@pytest.mark.parametrize("binding", ["matching", "other_grant", "missing", "no_chat"])
@pytest.mark.asyncio
async def test_history_resume_checks_the_conversation_binding(client, monkeypatch, binding) -> None:
    from test_crew_api_grant_turn import GRANT, OTHER_GRANT

    from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history
    from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller

    store = client.app[CONVERSATIONS_KEY]
    ask = work_chats.ChatAsk(title="History", folder="", tags=())
    if binding != "missing":
        await asyncio.to_thread(
            store.create,
            {},
            Caller(OTHER_GRANT if binding == "other_grant" else GRANT),
            conversation_id=RESUMED,
            chat=None if binding == "no_chat" else work_chats.record_of(ask, RESUMED),
        )
    key = work_chats.slot_key(RESUMED)
    history_key = "dashboard:" + key
    await asyncio.to_thread(
        client.state.conversation_log.update_metadata,
        history_key,
        {
            "_type": "metadata",
            "created_at": "2026-01-01T00:00:00",
            "app": CLAIM,
            "crew_chat_app": dict(LABEL),
            "closed": True,
            "closed_at": CLOSED_AT,
        },
    )
    loop_thread = threading.current_thread()
    original = work_chats.bound_resume_app
    checked = []

    def off_loop(*args):
        assert threading.current_thread() is not loop_thread
        checked.append(args)
        return original(*args)

    monkeypatch.setattr(work_chats, "bound_resume_app", off_loop)
    outcome = await resume_slot_from_history(client.state, name=key, history_key=history_key)

    assert outcome.refusal is None
    assert checked
    slot = outcome.slot
    assert slot._app == (CLAIM if binding == "matching" else "")
    assert slot._crew_chat_app == (LABEL if binding == "matching" else None)


@pytest.mark.asyncio
async def test_history_resume_drops_binding_deleted_after_prefetch(client, monkeypatch) -> None:
    from test_crew_api_grant_turn import GRANT

    from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history
    from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller
    from kiro_crew.testing.wait import await_until

    store = client.app[CONVERSATIONS_KEY]
    ask = work_chats.ChatAsk(title="History", folder="", tags=())
    await asyncio.to_thread(
        store.create,
        {},
        Caller(GRANT),
        conversation_id=RESUMED,
        chat=work_chats.record_of(ask, RESUMED),
    )
    key = work_chats.slot_key(RESUMED)
    history_key = "dashboard:" + key
    await asyncio.to_thread(
        client.state.conversation_log.update_metadata,
        history_key,
        {
            "_type": "metadata",
            "created_at": "2026-01-01T00:00:00",
            "app": CLAIM,
            "crew_chat_app": dict(LABEL),
            "closed": True,
            "closed_at": CLOSED_AT,
        },
    )
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = work_chats.bound_resume_app
    checks = []

    def held_binding(*args):
        claim = original(*args)
        checks.append(claim)
        if len(checks) == 1:
            assert claim == CLAIM
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(30), "binding prefetch was not released"
        else:
            assert key in client.state._slots_under_construction
        return claim

    monkeypatch.setattr(work_chats, "bound_resume_app", held_binding)
    task = asyncio.create_task(
        resume_slot_from_history(client.state, name=key, history_key=history_key)
    )
    try:
        await await_until(entered, what="binding prefetch finished")
        assert key not in client.state._slots_under_construction
        response = await client.delete(f"{PATH}/{RESUMED}", headers=_as_grant(scopes=WRITE))
        assert response.status == 200, await response.json()
        assert store.load(RESUMED, Caller(GRANT)) is None
        release.set()
        outcome = await await_until(task, what="History resume completed")
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)

    assert outcome.refusal is None
    assert outcome.slot._app == ""
    assert outcome.slot._crew_chat_app is None
    assert checks == [CLAIM, ""]
    assert key not in client.state._slots_under_construction


@pytest.mark.parametrize("action", ["archive", "delete"])
@pytest.mark.parametrize("window", ["after_close", "during_write"])
@pytest.mark.asyncio
async def test_history_resume_during_app_close_loses_authority(client, monkeypatch, action, window):
    from kiro_crew.dashboard import crew_api_conversations as conversations
    from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history

    response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    cid = opened["id"]
    key = work_chats.slot_key(cid)
    history_key = "dashboard:" + key
    store = client.app[conversations.CONVERSATIONS_KEY]
    entered = asyncio.Event()
    release = threading.Event()
    resumed = asyncio.Event()
    loop = asyncio.get_running_loop()
    method = "set_archived" if action == "archive" else "delete"
    original_write = getattr(store, method)
    writes = []

    def held_write(*args):
        if window == "during_write":
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(30), "record write was not released"
        writes.append(action)
        return original_write(*args)

    async def close_slot(state, slot, name, **_kwargs):
        await asyncio.wait_for(
            asyncio.to_thread(
                state.conversation_log.update_metadata,
                history_key,
                {
                    "_type": "metadata",
                    "app": CLAIM,
                    "crew_chat_app": dict(LABEL),
                    "closed": True,
                    "closed_at": CLOSED_AT,
                },
            ),
            timeout=30,
        )
        state._slots.pop(name)
        if window == "after_close":
            entered.set()
            await asyncio.wait_for(resumed.wait(), timeout=30)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", close_slot)
    monkeypatch.setattr(store, method, held_write)
    request = (
        client.post(f"{PATH}/{cid}/archive", headers=_as_grant(scopes=WRITE))
        if action == "archive"
        else client.delete(f"{PATH}/{cid}", headers=_as_grant(scopes=WRITE))
    )
    task = asyncio.ensure_future(request)
    try:
        await asyncio.wait_for(entered.wait(), timeout=30)
        outcome = await asyncio.wait_for(
            resume_slot_from_history(client.state, name=key, history_key=history_key), timeout=30
        )
        assert outcome.refusal is None
        assert outcome.slot._app == ""
        assert outcome.slot._crew_chat_app is None
        resumed.set()
        release.set()
        result = await asyncio.wait_for(task, timeout=30)
        body = await asyncio.wait_for(result.json(), timeout=30)
        assert result.status == 200, body
        assert client.state.get_slot(key) is outcome.slot
        assert writes == [action]
        durable = await asyncio.wait_for(
            asyncio.to_thread(store.load_binding, cid, conversations.Caller(LABEL["id"])),
            timeout=30,
        )
        if action == "archive":
            assert durable["chat"]["archived"] is True
        else:
            assert durable is None
        assert not getattr(client.state, "_crew_chat_closing", set())
        assert not store.is_busy(cid)
    finally:
        resumed.set()
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=30)


@pytest.mark.parametrize("owner_state", ["open", "constructing", "closing"])
@pytest.mark.asyncio
async def test_history_reopen_of_an_archived_chat_is_the_owners_plain_chat(
    client, monkeypatch, owner_state
) -> None:
    from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history

    response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    cid = opened["id"]
    key = work_chats.slot_key(cid)
    history_key = "dashboard:" + key
    closes = []

    async def close_slot(state, slot, name, **_kwargs):
        closes.append(name)
        await asyncio.wait_for(
            asyncio.to_thread(
                state.conversation_log.update_metadata,
                history_key,
                {
                    "_type": "metadata",
                    "app": CLAIM,
                    "crew_chat_app": dict(LABEL),
                    "closed": True,
                    "closed_at": CLOSED_AT,
                },
            ),
            timeout=30,
        )
        state._slots.pop(name)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", close_slot)
    writer = _as_grant(scopes=WRITE)
    archive = await asyncio.wait_for(client.post(f"{PATH}/{cid}/archive", headers=writer), 30)
    assert archive.status == 200, await asyncio.wait_for(archive.json(), timeout=30)
    assert closes == [key]

    outcome = await asyncio.wait_for(
        resume_slot_from_history(client.state, name=key, history_key=history_key), timeout=30
    )
    assert outcome.refusal is None
    slot = outcome.slot
    assert slot._app == ""
    assert slot._crew_chat_app is None

    if owner_state == "constructing":
        client.state.begin_slot_construction(key)
    elif owner_state == "closing":
        client.state._slots.pop(key)
        monkeypatch.setattr(
            "kiro_crew.dashboard.snapshot_commit.slots_with_a_close_in_flight",
            lambda state: [(key, slot)],
        )
    try:
        again = await asyncio.wait_for(client.post(f"{PATH}/{cid}/archive", headers=writer), 30)
        assert again.status == 200, await asyncio.wait_for(again.json(), 30)
        delete = await asyncio.wait_for(client.delete(f"{PATH}/{cid}", headers=writer), 30)
        assert delete.status == 200, await asyncio.wait_for(delete.json(), 30)
        assert closes == [key]
        assert slot._app == ""
        if owner_state != "closing":
            assert client.state._slots.get(key) is slot
    finally:
        if owner_state == "constructing":
            client.state.end_slot_construction(key)


async def _restart_restore(client, key, path, *, save=True, expected=True):
    """Drop the live slot and restore its persisted line as a restart does."""
    from kiro_crew.dashboard.chat_persistence import (
        _rehydrate_slot_from_history,
        _save_slot_to_history,
        rehydrate_slot_from_history_async,
        restore_recent_sessions_async,
    )

    state = client.state
    live = state._slots.get(key)
    if save:
        live._dirty = True
        assert await asyncio.wait_for(
            asyncio.to_thread(_save_slot_to_history, state, live, force=True), timeout=30
        )
    state._slots.pop(key, None)
    if path == "inline":
        _rehydrate_slot_from_history(state, key)
    elif path == "prefetched":
        await asyncio.wait_for(rehydrate_slot_from_history_async(state, key), timeout=30)
    elif path == "recent_sync":
        from kiro_crew.dashboard.chat_persistence import restore_recent_sessions

        restore_recent_sessions(state, window_minutes=0)
    elif path in ("open", "open_lazy"):
        from kiro_crew.dashboard.chat_persistence import _prefetch_open_slot_inputs

        meta, _readable, messages, models, member, agent, effort, tail = await asyncio.wait_for(
            asyncio.to_thread(
                _prefetch_open_slot_inputs,
                state.conversation_log,
                "dashboard:" + key,
                kiro_model_map={},
                lazy=path == "open_lazy",
            ),
            timeout=30,
        )
        _rehydrate_slot_from_history(
            state,
            key,
            kiro_model_map=models,
            _prefetched_meta=meta,
            _prefetched_messages=messages,
            _prefetched_member_identity=member,
            _prefetched_agent=agent,
            _prefetched_effort_marker=effort,
            _lazy_tail=tail,
        )
    else:
        await asyncio.wait_for(restore_recent_sessions_async(state, window_minutes=0), timeout=30)
    restored = state._slots.get(key)
    assert (restored is not None) is expected
    if expected:
        assert restored is not live
    return restored


@pytest.mark.parametrize(
    "path", ["inline", "prefetched", "recent", "recent_sync", "open", "open_lazy"]
)
@pytest.mark.asyncio
async def test_failed_record_leaves_nothing_to_restore(client, monkeypatch, path):
    from kiro_crew.dashboard import crew_api_conversations as conversations
    from kiro_crew.history import ConversationLog

    log = client.state.conversation_log
    born = []

    def fail_record(_store, _metadata, _caller, conversation_id, _chat):
        key = work_chats.slot_key(conversation_id)
        assert not ConversationLog(log._dir).has_log("dashboard:" + key)
        born.append(key)
        raise OSError("record did not commit")

    monkeypatch.setattr(conversations, "_create_within_limit", fail_record)
    response, _body = await asyncio.wait_for(
        _open(client, {"title": "Work", "folder": "Work"}), timeout=30
    )
    assert response.status == 503
    (key,) = born
    client.state.conversation_log = ConversationLog(log._dir)
    await asyncio.wait_for(
        _restart_restore(client, key, path, save=False, expected=False), timeout=30
    )
    assert not client.state.conversation_log.has_log("dashboard:" + key)


@pytest.mark.parametrize(
    "path", ["inline", "prefetched", "recent", "recent_sync", "open", "open_lazy"]
)
@pytest.mark.parametrize("grant_ended", [False, True])
@pytest.mark.asyncio
async def test_committed_birth_restores_its_grant_binding(client, grants, path, grant_ended):
    from kiro_crew.history import ConversationLog

    response, opened = await asyncio.wait_for(
        _open(client, {"title": "Work", "folder": "Work"}), timeout=30
    )
    assert response.status == 200
    key = work_chats.slot_key(opened["id"])
    log = client.state.conversation_log
    client.state.conversation_log = ConversationLog(log._dir)
    if grant_ended:
        grants.grant.side_effect = lambda _grant_id: None
    restored = await asyncio.wait_for(_restart_restore(client, key, path, save=False), timeout=30)
    assert restored._app == ("" if grant_ended else CLAIM)
    assert restored._crew_chat_app == (None if grant_ended else LABEL)


@pytest.mark.parametrize(
    "path", ["inline", "prefetched", "recent", "recent_sync", "open", "open_lazy"]
)
@pytest.mark.asyncio
async def test_record_read_failure_keeps_the_reopen_key(client, monkeypatch, path):
    from kiro_crew.dashboard import chat_persistence
    from kiro_crew.dashboard.crew_api_conversations import ConversationStore
    from kiro_crew.history import ConversationLog

    def unreadable(*_args):
        raise OSError("record unavailable")

    response, opened = await asyncio.wait_for(
        _open(client, {"title": "Work", "folder": "Work"}), timeout=30
    )
    assert response.status == 200
    key = work_chats.slot_key(opened["id"])
    state = client.state
    state.conversation_log = ConversationLog(state.conversation_log._dir)
    meta = state.conversation_log.get_metadata("dashboard:" + key)
    monkeypatch.setattr(ConversationStore, "load", unreadable)
    await asyncio.wait_for(
        _restart_restore(client, key, path, save=False, expected=False), timeout=30
    )
    monkeypatch.setattr(chat_persistence, "_read_open_slots_snapshot", lambda: ([key], {}, True))
    monkeypatch.setattr(chat_persistence, "_may_restore_as_row", lambda *_: path == "open_lazy")
    if path in ("inline", "recent_sync"):
        chat_persistence.restore_open_slots(state)
    else:
        await asyncio.wait_for(chat_persistence.restore_open_slots_async(state), timeout=30)
    assert key not in state._slots
    assert key in state.unrestored_slot_keys
    assert state.conversation_log.get_metadata("dashboard:" + key) == meta


@pytest.mark.parametrize("failed_read", [1, 2], ids=["prefetch", "construction_recheck"])
@pytest.mark.asyncio
async def test_history_record_read_failure_is_retryable(client, monkeypatch, failed_read):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.resume import api_chat_slot_resume
    from kiro_crew.dashboard.crew_api_conversations import ConversationStore

    response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    key = work_chats.slot_key(opened["id"])
    history_key = "dashboard:" + key
    state = client.state
    await asyncio.wait_for(
        asyncio.to_thread(
            state.conversation_log.update_metadata,
            history_key,
            {"closed": True, "closed_at": CLOSED_AT},
        ),
        timeout=30,
    )
    state._slots.pop(key)
    state._restricted_keys.discard(history_key)
    load = ConversationStore.load
    reads = 0

    def transient(store, *args):
        nonlocal reads
        reads += 1
        if reads == failed_read:
            raise OSError("record unavailable")
        return load(store, *args)

    monkeypatch.setattr(ConversationStore, "load", transient)
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/resume", api_chat_slot_resume)
    history = TestClient(TestServer(app, host="127.0.0.1"))
    await asyncio.wait_for(history.start_server(), timeout=30)
    try:
        path = f"/api/chat/slots/{key}/resume"
        response = await asyncio.wait_for(history.post(path, json={"key": history_key}), timeout=30)
        assert response.status == 503
        body = await asyncio.wait_for(response.json(), timeout=30)
        assert body["code"] == "instance_unavailable"
        assert "try again" in body["error"]
        assert reads == failed_read
        assert key not in state._slots
        assert key not in state._slots_under_construction
        assert history_key not in state._restricted_keys
        assert state.conversation_log.get_metadata(history_key)["closed"] is True

        response = await asyncio.wait_for(history.post(path, json={"key": history_key}), timeout=30)
        assert response.status == 200
        restored = state._slots[key]
        assert restored._app == CLAIM
        assert restored._crew_chat_app == LABEL
        assert not state.conversation_log.get_metadata(history_key).get("closed")
    finally:
        await asyncio.wait_for(history.close(), timeout=30)


@pytest.mark.asyncio
async def test_failed_birth_is_absent_from_history(client, monkeypatch):
    # No transcript is written before the record commits, so History has nothing to list.
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard import crew_api_conversations as conversations
    from kiro_crew.dashboard.handlers.sessions_parts.history_reads import api_sessions

    state = client.state
    born = []

    def fail_record(_store, _metadata, _caller, conversation_id, _chat):
        key = work_chats.slot_key(conversation_id)
        assert not state.conversation_log.has_log("dashboard:" + key)
        born.append(key)
        raise OSError("record did not commit")

    monkeypatch.setattr(conversations, "_create_within_limit", fail_record)
    response, _body = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 503
    (key,) = born
    history_key = "dashboard:" + key
    assert not state.conversation_log.has_log(history_key)
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/sessions", api_sessions)
    history = TestClient(TestServer(app, host="127.0.0.1"))
    await asyncio.wait_for(history.start_server(), timeout=30)
    try:
        response = await asyncio.wait_for(history.get("/api/sessions"), timeout=30)
        assert response.status == 200
        body = await asyncio.wait_for(response.json(), timeout=30)
        assert body == {"sessions": [], "total": 0, "has_more": False}
        assert key not in state._slots
        assert key not in state._slots_under_construction
        assert history_key not in state._restricted_keys
        assert not state.conversation_log.has_log(history_key)
    finally:
        await asyncio.wait_for(history.close(), timeout=30)


@pytest.mark.parametrize("binding", ["owner", "committed", "unreadable"])
@pytest.mark.asyncio
async def test_history_keeps_committed_and_owner_chats(client, monkeypatch, binding):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.resume import api_chat_slot_resume
    from kiro_crew.dashboard.crew_api_conversations import ConversationStore
    from kiro_crew.dashboard.handlers.sessions_parts.history_reads import api_sessions
    from kiro_crew.history import transcript_stem

    def unreadable(*_args):
        raise OSError("record unavailable")

    state = client.state
    if binding == "owner":
        key = "chat-history-owner"
        await asyncio.wait_for(
            asyncio.to_thread(
                state.conversation_log.update_metadata, "dashboard:" + key, {"title": "Owner"}
            ),
            timeout=30,
        )
    else:
        response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
        assert response.status == 200
        key = work_chats.slot_key(opened["id"])
        state._slots.pop(key)
    history_key = "dashboard:" + key
    state._restricted_keys.discard(history_key)
    await asyncio.wait_for(
        asyncio.to_thread(
            state.conversation_log.update_metadata,
            history_key,
            {"closed": True, "closed_at": CLOSED_AT},
        ),
        timeout=30,
    )
    if binding == "unreadable":
        monkeypatch.setattr(ConversationStore, "load", unreadable)
    app = web.Application()
    app["state"] = state
    app.router.add_get("/api/sessions", api_sessions)
    app.router.add_post("/api/chat/slots/{slot}/resume", api_chat_slot_resume)
    history = TestClient(TestServer(app, host="127.0.0.1"))
    await asyncio.wait_for(history.start_server(), timeout=30)
    try:
        response = await asyncio.wait_for(history.get("/api/sessions"), timeout=30)
        assert response.status == 200
        body = await asyncio.wait_for(response.json(), timeout=30)
        assert [transcript_stem(row["key"]) for row in body["sessions"]] == [
            transcript_stem(history_key)
        ]
        assert body["total"] == 1
        response = await asyncio.wait_for(
            history.post(f"/api/chat/slots/{key}/resume", json={"key": history_key}), timeout=30
        )
        assert response.status == (503 if binding == "unreadable" else 200)
        if binding == "unreadable":
            body = await asyncio.wait_for(response.json(), timeout=30)
            assert body["code"] == "instance_unavailable"
            assert key not in state._slots
        else:
            assert state._slots[key]._app == ("" if binding == "owner" else CLAIM)
        assert key not in state._slots_under_construction
    finally:
        await asyncio.wait_for(history.close(), timeout=30)


@pytest.mark.asyncio
async def test_restore_binding_uses_one_conversation_read(client, monkeypatch):
    from kiro_crew.dashboard.crew_api_conversations import ConversationStore

    response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    key = work_chats.slot_key(opened["id"])
    history_key = "dashboard:" + key
    meta = client.state.conversation_log.get_metadata(history_key)
    load = ConversationStore.load
    reads = Mock(side_effect=lambda store, *args: load(store, *args))
    monkeypatch.setattr(ConversationStore, "load", lambda store, *args: reads(store, *args))
    restored = await asyncio.wait_for(
        asyncio.to_thread(work_chats.restored_line, meta, key, history_key), timeout=30
    )
    assert restored == meta
    assert restored["app"] == CLAIM
    assert restored["crew_chat_app"] == LABEL
    assert reads.call_count == 1


@pytest.mark.parametrize("path", ["inline", "prefetched", "recent"])
@pytest.mark.parametrize("archived", [False, True], ids=["open", "archived_then_reopened"])
@pytest.mark.asyncio
async def test_a_restart_restores_app_authority_only_while_the_record_binds_it(
    client, monkeypatch, archived, path
) -> None:
    from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history

    response, opened = await asyncio.wait_for(_open(client, {"title": "Work"}), timeout=30)
    assert response.status == 200
    cid = opened["id"]
    key = work_chats.slot_key(cid)
    if archived:
        history_key = "dashboard:" + key

        async def close_slot(state, slot, name, **_kwargs):
            await asyncio.wait_for(
                asyncio.to_thread(
                    state.conversation_log.update_metadata,
                    history_key,
                    {"_type": "metadata", "closed": True, "closed_at": CLOSED_AT},
                ),
                timeout=30,
            )
            state._slots.pop(name)

        monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.close_slot", close_slot)
        archive = await asyncio.wait_for(
            client.post(f"{PATH}/{cid}/archive", headers=_as_grant(scopes=WRITE)), 30
        )
        assert archive.status == 200, await archive.json()
        outcome = await asyncio.wait_for(
            resume_slot_from_history(client.state, name=key, history_key=history_key), timeout=30
        )
        assert outcome.refusal is None
        assert outcome.slot._app == ""
    else:
        assert client.state._slots[key]._app == CLAIM

    restored = await _restart_restore(client, key, path)
    if archived:
        assert restored._app == ""
        assert restored._crew_chat_app is None
    else:
        assert restored._app == CLAIM
        assert restored._crew_chat_app == LABEL


@pytest.mark.parametrize("path", ["history", "inline", "prefetched", "recent"])
@pytest.mark.parametrize("grant_state", ["revoked", "paused", "unreadable", "malformed"])
@pytest.mark.asyncio
async def test_restored_work_chat_distinguishes_ended_and_unreadable_grants(
    tmp_path, monkeypatch, path, grant_state
):
    """Only a permanently ended grant releases a restored chat for the owner's turn."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from chat_agent_selection_helpers import _turn_state
    from chat_test_helpers import drain_background_tasks
    from test_app_session_bot_identity import _add_bots
    from test_crew_api_app_credential import _bearer, _send
    from test_local_authorization import SUBJECT, Clock, _tokens

    from kiro_crew.dashboard import chat_runner, crew_api_app_turn, crew_api_grant_engine
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.chat_api.resume import resume_slot_from_history
    from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
    from kiro_crew.dashboard.chat_turn.app_agent_binding import LOCAL_GRANT_TURN_REFUSAL
    from kiro_crew.dashboard.crew_api_conversations import Caller, ConversationStore

    await asyncio.wait_for(asyncio.to_thread(_add_bots, monkeypatch), timeout=30)
    clock = Clock()
    store = la.LocalAuthorization(tmp_path / "grants.json", b"k" * 32, clock)
    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    tokens = await asyncio.wait_for(asyncio.to_thread(_tokens, store, clock), timeout=30)
    grant_id = tokens["grant_id"]
    claim = "local-grant:" + grant_id
    label = {"id": grant_id, "name": "Notely"}
    state = _turn_state(tmp_path, monkeypatch)
    key = work_chats.slot_key(RESUMED)
    history_key = "dashboard:" + key
    slot = state.get_or_create_slot(key, agent=BOT, app=claim)
    slot._crew_chat_app = label
    slot.append("user", "App-authored task", meta=dict.fromkeys(responses._GRANT_ROW_MARKS, True))
    await asyncio.wait_for(
        asyncio.to_thread(
            ConversationStore().create,
            {},
            Caller(grant_id),
            conversation_id=RESUMED,
            chat=work_chats.record_of(work_chats.ChatAsk("Work", "", ()), RESUMED),
        ),
        timeout=30,
    )
    if grant_state == "revoked":
        assert await asyncio.wait_for(
            asyncio.to_thread(store.revoke_grant, grant_id, caller=SUBJECT), timeout=30
        )
        response, _request, reached = await asyncio.wait_for(
            _send(path="/v1/responses", method="POST", headers=_bearer(tokens["access_token"])),
            timeout=30,
        )
        assert response.status == 401 and not reached
    elif grant_state == "paused":
        await asyncio.wait_for(
            asyncio.to_thread(store.update, grant_id, pause=True, bots=None, caller=SUBJECT),
            timeout=30,
        )
    else:
        error = (
            OSError("unreadable grant store")
            if grant_state == "unreadable"
            else ValueError("malformed grant store")
        )
        monkeypatch.setattr(store, "_load", Mock(side_effect=error))

    if path == "history":
        slot._dirty = True
        assert await asyncio.wait_for(
            asyncio.to_thread(_save_slot_to_history, state, slot, force=True), timeout=30
        )
        await asyncio.wait_for(
            asyncio.to_thread(
                state.conversation_log.update_metadata,
                history_key,
                {"closed": True, "closed_at": CLOSED_AT},
            ),
            timeout=30,
        )
        state._slots.pop(key)
        outcome = await asyncio.wait_for(
            resume_slot_from_history(state, name=key, history_key=history_key), timeout=30
        )
        assert outcome.refusal is None
        restored = outcome.slot
    else:
        restored = await asyncio.wait_for(
            _restart_restore(SimpleNamespace(state=state), key, path), timeout=30
        )
    ended = grant_state == "revoked"
    assert restored._app == ("" if ended else claim)
    assert restored._crew_chat_app == (None if ended else label)
    app_row = next(row for row in restored.messages if row["content"] == "App-authored task")
    assert all(app_row["meta"][mark] is True for mark in responses._GRANT_ROW_MARKS)
    if ended:
        refusal = crew_api_app_turn.app_row_replay_refusal(restored, app_row)
        assert refusal is not None and refusal.status == 409
        for mark in ("textInjected", "cardOrigin"):
            assert crew_api_app_turn.app_row_replay_refused(restored, {"meta": {mark: True}})
        assert not crew_api_app_turn.app_row_replay_refused(restored, {"content": "Owner reply"})

    monkeypatch.setattr(crew_api_grant_engine, "refuse_turn", AsyncMock(return_value=False))
    try:
        await asyncio.wait_for(chat_runner._run_chat(state, restored, "Owner reply"), timeout=30)
    finally:
        await asyncio.wait_for(drain_background_tasks(state), timeout=30)
    if ended:
        state.sessions.get_or_create.assert_awaited()
        assert any(row["content"] == "The task is complete." for row in restored.messages)
        assert not any(row["content"] == LOCAL_GRANT_TURN_REFUSAL for row in restored.messages)
    else:
        state.sessions.get_or_create.assert_not_awaited()
        assert any(row["content"] == LOCAL_GRANT_TURN_REFUSAL for row in restored.messages)
