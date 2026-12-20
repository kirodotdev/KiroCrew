"""Permanently deleting a closed chat frees the channel conversation it was linked to.

A close keeps the session-map row, link included, so a channel message can bring the
chat back. A permanent delete ends the chat, and a link left behind refuses every other
session that conversation with ``conversation_occupied``, naming a chat nobody can open.
Real ``SessionManager`` and session map; only the transport and the provider are fakes.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_mirror_helpers import _fake_transport
from chat_test_helpers import _make_app, _make_state
from test_unused_start_is_not_resumed import _provider

from kiro_crew import session_map, session_map_store
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard.chat_mirror import api_chat_slot_mirror_link
from kiro_crew.dashboard.handlers.sessions import api_session_delete, api_sessions_clear
from kiro_crew.dashboard.handlers.sessions_parts import delete_claim, slot_teardown
from kiro_crew.history import transcript_stem
from kiro_crew.messaging.link import ChannelLink, legacy_dashboard_mirror_key
from kiro_crew.session import FirstTurnState, SessionManager, _Session

CHANNEL_KEY = "telegram:old-bot:direct:123:gen1"
DASHBOARD_KEY = "dashboard:old-chat"
LINK = ChannelLink("telegram", channel_id="123")


@pytest.fixture(name="env")
def env_fixture(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path / "sessions")
    state.sessions = SessionManager(KiroCrewConfig(), provider_factory=lambda **_: _provider())
    state.get_or_create_slot("new-bot")
    state.register_channel_transport(_fake_transport("telegram", session_resume=True))
    app = _make_app(state)
    app.router.add_post("/api/chat/slots/{name}/mirror-link", api_chat_slot_mirror_link)
    app.router.add_delete("/api/sessions/{key}", api_session_delete)
    app.router.add_delete("/api/sessions", api_sessions_clear)
    return SimpleNamespace(state=state, sessions=state.sessions, app=app)


def _open_linked_chat(env, key: str) -> str:
    """An open chat on *key* with a transcript, a live session and the Telegram link."""
    env.sessions._session_map.set(key, "sid-old")
    env.sessions.set_mirror_link(key, LINK, accepts_inbound=True)
    env.sessions._sessions[key] = _Session(
        provider=_provider(), first_turn=FirstTurnState.NOTHING_ARMED
    )
    log, stem = env.state.conversation_log, transcript_stem(key)
    log.append(key, "user", "hello")
    log.append(key, "assistant", "hi")
    if key == DASHBOARD_KEY:
        slot = env.state.get_or_create_slot(key.removeprefix("dashboard:"))
        slot.messages = log.read_messages(stem)
        return slot.key
    log.update_metadata(key, {"tab_id": "aaaabbbbcccc"})
    info = next(s for s in log.list_sessions() if s.get("key") == stem)
    slot = channel_slots.surface_channel_session(
        env.state, info, log.get_metadata(stem), log.read_messages(stem)
    )
    assert slot is not None and slot.linked_session_key == key
    return slot.key


def _move_link_to_the_older_spelling(env) -> str:
    """Store the channel chat's link as an install from before link nonces holds it."""
    data = env.sessions._session_map._data
    row, legacy = data[CHANNEL_KEY], legacy_dashboard_mirror_key(CHANNEL_KEY)
    data[legacy] = {"sid": "", "mirror": row.pop("mirror"), "mirror_accepts_inbound": True}
    for field in ("mirror_nonce", "mirror_accepts_inbound"):
        row.pop(field, None)
    return legacy


def _linked_on_disk(env) -> list[str]:
    rows = json.loads(env.sessions._session_map._path.read_text(encoding="utf-8"))
    return [key for key, row in rows.items() if row.get("mirror")]


async def _ok(response) -> dict:
    body = await response.json()
    assert response.status == 200, body
    return body


async def _claim(env, stem: str):
    claim = delete_claim._capture_history_delete_claim(env.state, stem)
    return await delete_claim._claim_channel_links(env.state, stem, claim)


async def _connect_new_bot(client) -> int:
    response = await client.post(
        "/api/chat/slots/new-bot/mirror-link",
        json={"channel_type": "telegram", "target_id": "user:123"},
    )
    return response.status


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [CHANNEL_KEY, DASHBOARD_KEY], ids=["channel", "dashboard"])
@pytest.mark.parametrize("route", ["one", "all"])
async def test_deleting_a_closed_chat_frees_its_conversation(env, key, route) -> None:
    slot = await asyncio.to_thread(_open_linked_chat, env, key)
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        target = "/api/sessions" + (f"/{transcript_stem(key)}" if route == "one" else "")
        assert (await _ok(await client.delete(target)))["ok"] is True

        assert env.sessions.get_mirror_link(key) is None
        assert await _connect_new_bot(client) == 200


@pytest.mark.asyncio
async def test_closing_alone_keeps_the_link(env) -> None:
    """A closed channel chat comes back with the next message, so it stays linked."""
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))

        assert env.sessions.get_mirror_link(CHANNEL_KEY) == LINK
        assert await _connect_new_bot(client) == 409


@pytest.mark.asyncio
async def test_deleting_another_chat_keeps_the_link(env) -> None:
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    env.state.conversation_log.append("dashboard:unrelated", "user", "hello")
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await _ok(await client.delete("/api/sessions/dashboard_unrelated"))

    assert env.sessions.get_mirror_link(CHANNEL_KEY) == LINK


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["a later session", "a running turn", "an open tab"])
async def test_a_conversation_in_use_again_keeps_its_link(env, change) -> None:
    """A message landing between the unlink and the cleanup starts the key again."""
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
    stem = transcript_stem(CHANNEL_KEY)
    claim = await _claim(env, stem)
    if change == "a later session":
        env.sessions._advance_session_generation(CHANNEL_KEY)
    elif change == "a running turn":
        await env.sessions._sessions[CHANNEL_KEY].semaphore.acquire()
    else:
        env.state.get_or_create_slot(stem, linked_session_key=CHANNEL_KEY)

    await slot_teardown._remove_slot_for_history_key(env.state, stem, delete_claim=claim)

    assert env.sessions.get_mirror_link(CHANNEL_KEY) == LINK


@pytest.mark.asyncio
async def test_a_link_on_the_older_dashboard_spelling_goes_with_its_channel_chat(env) -> None:
    """``dashboard:telegram_…`` holds the channel chat's link, not a chat of its own.

    It is released with the channel chat, and a leftover transcript carrying that
    spelling does not take the surviving channel chat's link with it.
    """
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    legacy = _move_link_to_the_older_spelling(env)
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))

    await slot_teardown._remove_slot_for_history_key(env.state, transcript_stem(legacy))
    assert env.sessions.get_mirror_link(CHANNEL_KEY) == LINK

    await slot_teardown._remove_slot_for_history_key(env.state, transcript_stem(CHANNEL_KEY))
    assert env.sessions.get_mirror_link(CHANNEL_KEY) is None


@pytest.mark.asyncio
async def test_deleting_an_open_chat_frees_a_link_on_the_older_spelling(
    env, tmp_path, monkeypatch
) -> None:
    """The delete's own teardown moves the generation; that is not a successor."""
    await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    _move_link_to_the_older_spelling(env)
    # A resumable native session, as on a real install: without its files the claim
    # prunes the channel row, and the link's owner is not resolved through it.
    native = tmp_path / "native"
    native.mkdir()
    (native / "sid-old.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(session_map, "_kiro_sessions_dir", lambda: native)
    monkeypatch.setattr(session_map, "_jsonl_holds_a_turn", lambda *_: True)
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/sessions/{transcript_stem(CHANNEL_KEY)}"))

        assert await _connect_new_bot(client) == 200


@pytest.mark.asyncio
async def test_a_successor_of_a_torn_down_session_keeps_its_link(env, monkeypatch) -> None:
    """A session started while the teardown still awaits moves the generation again."""
    await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    _move_link_to_the_older_spelling(env)
    destroy_if = env.sessions.destroy_if

    async def destroy_then_restart(*args, **kwargs):
        destroyed = await destroy_if(*args, **kwargs)
        env.sessions._advance_session_generation(CHANNEL_KEY)
        return destroyed

    monkeypatch.setattr(env.sessions, "destroy_if", destroy_then_restart)
    stem = transcript_stem(CHANNEL_KEY)
    await slot_teardown._remove_slot_for_history_key(
        env.state, stem, delete_claim=await _claim(env, stem)
    )

    assert env.sessions.get_mirror_link(CHANNEL_KEY) == LINK


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["connected again", "now two-way"])
async def test_a_link_made_after_the_claim_is_kept(env, change) -> None:
    """A resume picker can bind the conversation while the delete is pending."""
    env.sessions.set_mirror_link(CHANNEL_KEY, LINK, accepts_inbound=change != "now two-way")
    stem = transcript_stem(CHANNEL_KEY)
    claim = await _claim(env, stem)
    if change == "connected again":
        env.sessions.clear_mirror_link(CHANNEL_KEY)
    env.sessions.set_mirror_link(CHANNEL_KEY, LINK, accepts_inbound=True)

    await slot_teardown._remove_slot_for_history_key(env.state, stem, delete_claim=claim)

    assert env.sessions.get_mirror_link(CHANNEL_KEY) == LINK


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["one", "all"])
async def test_a_release_that_is_not_saved_is_reported_and_retried(env, route, monkeypatch) -> None:
    """Unsaved, the link comes back on a restart, so the delete must not report success."""
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    target = "/api/sessions" + (f"/{transcript_stem(CHANNEL_KEY)}" if route == "one" else "")
    write = session_map_store._write_payload
    full = True

    def disk_full(self, payload, seq):
        if full:
            raise OSError("no space left on device")
        write(self, payload, seq)

    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await env.sessions.aflush()
        monkeypatch.setattr(session_map.SessionMap, "_write_payload", disk_full)

        for _attempt in range(2):
            response = await client.delete(target)
            body = await response.json()
            assert (response.status, body["code"]) == (503, "channel_link_release_unsaved")
            assert body["ok"] is False
        assert await asyncio.to_thread(_linked_on_disk, env) == [CHANNEL_KEY]

        full = False
        await _ok(await client.delete(target))
        assert await asyncio.to_thread(_linked_on_disk, env) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["one", "all"])
async def test_the_release_is_on_disk_when_the_delete_answers(env, route) -> None:
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await env.sessions.aflush()
        target = "/api/sessions" + (f"/{transcript_stem(CHANNEL_KEY)}" if route == "one" else "")
        await _ok(await client.delete(target))

        assert await asyncio.to_thread(_linked_on_disk, env) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["one", "all"])
async def test_the_links_are_read_off_the_event_loop(env, route, monkeypatch) -> None:
    """The read waits for the map lock, which a writer can hold across a disk write."""
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    readers = []
    mirror_rows = env.sessions.mirror_rows

    def recorded():
        readers.append(threading.current_thread())
        return mirror_rows()

    monkeypatch.setattr(env.sessions, "mirror_rows", recorded)
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        target = "/api/sessions" + (f"/{transcript_stem(CHANNEL_KEY)}" if route == "one" else "")
        await _ok(await client.delete(target))

    assert readers and threading.current_thread() not in readers


@pytest.mark.asyncio
async def test_a_dashboard_chat_named_like_a_channel_chat_keeps_its_link(env) -> None:
    """Its name reads as the channel chat's older spelling; its link's nonce says otherwise."""
    own_key = legacy_dashboard_mirror_key(CHANNEL_KEY)
    log = env.state.conversation_log
    await asyncio.to_thread(log.append, CHANNEL_KEY, "user", "hello")
    await asyncio.to_thread(log.append, own_key, "user", "a chat of its own")
    env.sessions.set_mirror_link(own_key, LINK, accepts_inbound=True)

    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/sessions/{transcript_stem(CHANNEL_KEY)}"))
        assert env.sessions.get_mirror_link(own_key) == LINK

        await _ok(await client.delete(f"/api/sessions/{transcript_stem(own_key)}"))
        assert env.sessions.get_mirror_link(own_key) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("closed", [True, False], ids=["closed", "open"])
async def test_a_leftover_copy_of_the_old_tab_does_not_hold_the_link(env, closed) -> None:
    """An upgraded install can keep the old tab's transcript beside the channel chat's."""
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    legacy = _move_link_to_the_older_spelling(env)
    await asyncio.to_thread(env.state.conversation_log.append, legacy, "user", "from the old tab")
    async with TestClient(TestServer(env.app)) as client:
        if closed:
            await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await _ok(await client.delete(f"/api/sessions/{transcript_stem(CHANNEL_KEY)}"))

        assert await _connect_new_bot(client) == 200


@pytest.mark.asyncio
async def test_deleting_that_dashboard_chat_first_frees_its_own_link(env) -> None:
    own_key = legacy_dashboard_mirror_key(CHANNEL_KEY)
    log = env.state.conversation_log
    await asyncio.to_thread(log.append, CHANNEL_KEY, "user", "hello")
    await asyncio.to_thread(log.append, own_key, "user", "a chat of its own")
    env.sessions.set_mirror_link(own_key, LINK, accepts_inbound=True)

    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/sessions/{transcript_stem(own_key)}"))

        assert await _connect_new_bot(client) == 200


@pytest.mark.asyncio
async def test_the_other_settings_of_the_row_survive(env) -> None:
    """Only the link goes: an ``/unlink`` opt-out is the person's own setting."""
    env.sessions.set_mirror_link(CHANNEL_KEY, LINK, accepts_inbound=True)
    env.sessions.set_mirror_opt_out(CHANNEL_KEY, True)

    await slot_teardown._remove_slot_for_history_key(env.state, transcript_stem(CHANNEL_KEY))

    assert env.sessions.get_mirror_link(CHANNEL_KEY) is None
    assert env.sessions.mirror_opt_out(CHANNEL_KEY) is True
