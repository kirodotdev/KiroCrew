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
from kiro_crew.dashboard.handlers import sessions as sessions_handlers
from kiro_crew.dashboard.handlers.sessions import api_session_delete, api_sessions_clear
from kiro_crew.dashboard.handlers.sessions_parts import delete_claim, slot_teardown
from kiro_crew.history import transcript_stem
from kiro_crew.messaging.link import ChannelLink, legacy_dashboard_mirror_key
from kiro_crew.session import FirstTurnState, SessionManager, _Session
from kiro_crew.telegram.session_resume import ResumeReleaseError, TelegramSessionResume
from kiro_crew.testing.wait import await_until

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


def _move_link_to_the_older_spelling(env, *, nonce: str = "") -> str:
    """Store the channel chat's link as an older install holds it."""
    data = env.sessions._session_map._data
    row, legacy = data[CHANNEL_KEY], legacy_dashboard_mirror_key(CHANNEL_KEY)
    data[legacy] = {"sid": "", "mirror": row.pop("mirror"), "mirror_accepts_inbound": True}
    if nonce:
        data[legacy]["mirror_nonce"] = nonce
    for field in ("mirror_nonce", "mirror_accepts_inbound"):
        row.pop(field, None)
    return legacy


def _make_session_resumable(tmp_path, monkeypatch) -> None:
    """Give ``sid-old`` native session files, as on a real install: a read prunes a row without."""
    native = tmp_path / "native"
    native.mkdir()
    (native / "sid-old.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(session_map, "_kiro_sessions_dir", lambda: native)
    monkeypatch.setattr(session_map, "_jsonl_holds_a_turn", lambda *_: True)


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
@pytest.mark.parametrize(
    "change", ["a later session", "a running turn", "a starting turn", "an open tab"]
)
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
    elif change == "a starting turn":
        # Reserved before the claim, and no session is registered until its provider is up.
        env.sessions._allocation_boundary()._allocation_reservations[CHANNEL_KEY] = {object()}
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
    # Without its files the claim prunes the channel row, and the link's owner is not
    # resolved through it.
    _make_session_resumable(tmp_path, monkeypatch)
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
    notices, audits = [], []
    monkeypatch.setattr(session_map, "_UNBIND_LISTENER", lambda *args: notices.append(args))
    monkeypatch.setattr(
        env.sessions._session_map, "_emit_unbind_audit", lambda *args: audits.append(args)
    )

    def disk_full(self, payload, seq):
        if full:
            raise OSError("no space left on device")
        write(self, payload, seq)

    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await env.sessions.aflush()
        monkeypatch.setattr(session_map.SessionMap, "_write_payload", disk_full)

        refreshes = []
        monkeypatch.setattr(env.state, "push_refresh", refreshes.append)

        for attempt in range(2):
            response = await client.delete(target)
            body = await response.json()
            if route == "all" and attempt == 1:
                # It selects no transcript, so there is no unsaved release to report.
                assert (response.status, body["ok"], body["cleared"]) == (200, True, 0)
            else:
                assert (response.status, body["code"]) == (503, "channel_link_release_unsaved")
                assert body["ok"] is False
                if route == "one":
                    assert body["deleted"] is (attempt == 0)
                else:
                    assert body["cleared"] == 1
            assert not await asyncio.to_thread(env.state.conversation_log.has_log, CHANNEL_KEY)
            assert env.sessions.find_mirror_sessions(LINK, inbound_only=True) == [CHANNEL_KEY]
            assert env.sessions.mirror_claim_blockers("dashboard:new", LINK) == [CHANNEL_KEY]
            assert refreshes == ["history"]
            assert notices == audits == []
        assert await asyncio.to_thread(_linked_on_disk, env) == [CHANNEL_KEY]

        full = False
        await _ok(await client.delete(target))
        await env.sessions.aflush()
        assert env.sessions.find_mirror_sessions(LINK, inbound_only=True) == []
        assert env.sessions.mirror_claim_blockers("dashboard:new", LINK) == []
        assert notices == [(CHANNEL_KEY, LINK, "session_destroyed")]
        assert audits == [(CHANNEL_KEY, "telegram:123", "session_destroyed")]
        assert await asyncio.to_thread(_linked_on_disk, env) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["one", "all"])
async def test_a_message_is_refused_until_the_delete_is_saved(env, route, monkeypatch):
    sm = env.sessions._session_map
    resume = TelegramSessionResume(env.sessions, env.state.conversation_log, {123})
    await resume.expectations.record(resume.expectation_id(123, None), CHANNEL_KEY, "Old chat")
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    write = sm._write_payload

    def stalled(payload, seq):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(timeout=60), "the test never released the session map writer"
        write(payload, seq)

    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await sm.aclose()
        monkeypatch.setattr(sm, "_write_payload", stalled)
        target = "/api/sessions" + (f"/{transcript_stem(CHANNEL_KEY)}" if route == "one" else "")

        async def delete():
            await _ok(await client.delete(target))

        task = asyncio.create_task(delete())
        try:
            await await_until(entered, what="the write that releases the channel link")
            assert sm.pending_history_deletes()
            assert not task.done()
            decision = await resume.route(123, 123, "private", None)
            assert decision.resumed_key is None
            assert "Send it again in a moment" in decision.refusal
            assert decision.settle == "nothing"
            assert env.sessions.mirror_claim_blockers(
                "dashboard:new", LINK, accepts_inbound=True
            ) == [CHANNEL_KEY]
        finally:
            release.set()
            await await_until(task, what="the delete response after saving the release")

        assert resume.resolve_inbound(123, None).key is None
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
@pytest.mark.parametrize("closed", [True, False], ids=["closed", "open"])
@pytest.mark.parametrize("first", ["channel", "dashboard"])
@pytest.mark.parametrize("nonce", ["", "minted"], ids=["no-nonce", "nonce"])
async def test_a_link_either_of_two_chats_could_own_goes_with_the_last_one(
    env, closed, first, nonce
) -> None:
    """The channel chat's own link, or that of a dashboard chat of that name.

    A nonce proves neither: a failed ``/unlink`` puts the channel chat's link back with one.
    """
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    legacy = _move_link_to_the_older_spelling(env, nonce=nonce)
    await asyncio.to_thread(env.state.conversation_log.append, legacy, "user", "from the old tab")
    order = [transcript_stem(CHANNEL_KEY), transcript_stem(legacy)]
    if first == "dashboard":
        order.reverse()
    async with TestClient(TestServer(env.app)) as client:
        if closed:
            await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await _ok(await client.delete(f"/api/sessions/{order[0]}"))
        assert env.sessions.get_mirror_link(legacy) == LINK

        await _ok(await client.delete(f"/api/sessions/{order[1]}"))
        assert await _connect_new_bot(client) == 200


@pytest.mark.asyncio
async def test_a_failed_unlink_does_not_change_whose_link_it_is(env, monkeypatch) -> None:
    """Its rollback puts the old link back, with a nonce it did not have before."""
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    legacy = _move_link_to_the_older_spelling(env)
    await asyncio.to_thread(env.state.conversation_log.append, legacy, "user", "from the old tab")
    resume = TelegramSessionResume(env.sessions, env.state.conversation_log, {123})

    async def disk_full():
        raise OSError("no space left on device")

    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        with monkeypatch.context() as failing:
            failing.setattr(env.sessions, "aflush", disk_full)
            with pytest.raises(ResumeReleaseError):
                await resume.leave_resumed_session(123, None)
        assert env.sessions.get_mirror_link(CHANNEL_KEY) == LINK

        await _ok(await client.delete(f"/api/sessions/{transcript_stem(legacy)}"))
        assert env.sessions.get_mirror_link(CHANNEL_KEY) == LINK


@pytest.mark.asyncio
async def test_two_overlapping_deletes_still_free_that_link(env, monkeypatch) -> None:
    """Each claim reads the link while the other chat's transcript is still there."""
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    legacy = _move_link_to_the_older_spelling(env)
    await asyncio.to_thread(env.state.conversation_log.append, legacy, "user", "from the old tab")
    claim_links, claimed, both = sessions_handlers._claim_channel_links, [], asyncio.Event()

    async def claim_with_the_other(state, key, claim):
        result = await claim_links(state, key, claim)
        claimed.append(key)
        if len(claimed) == 2:
            both.set()
        await await_until(both, what="the other delete's claim")
        return result

    monkeypatch.setattr(sessions_handlers, "_claim_channel_links", claim_with_the_other)
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        for response in await asyncio.gather(
            *(client.delete(f"/api/sessions/{transcript_stem(k)}") for k in (CHANNEL_KEY, legacy))
        ):
            await _ok(response)

        assert await _connect_new_bot(client) == 200


@pytest.mark.asyncio
async def test_the_other_settings_of_the_row_survive(env) -> None:
    """Only the link goes: an ``/unlink`` opt-out is the person's own setting."""
    env.sessions.set_mirror_link(CHANNEL_KEY, LINK, accepts_inbound=True)
    env.sessions.set_mirror_opt_out(CHANNEL_KEY, True)

    await slot_teardown._remove_slot_for_history_key(env.state, transcript_stem(CHANNEL_KEY))

    assert env.sessions.get_mirror_link(CHANNEL_KEY) is None
    assert env.sessions.mirror_opt_out(CHANNEL_KEY) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["one", "all"])
@pytest.mark.parametrize("recovers", [True, False], ids=["recovered", "unreadable"])
async def test_delete_needs_the_map_on_disk_before_unlink(env, monkeypatch, route, recovers):
    log = env.state.conversation_log
    await asyncio.to_thread(log.append, DASHBOARD_KEY, "user", "hello")
    await asyncio.to_thread(env.sessions.set_mirror_link, DASHBOARD_KEY, LINK, accepts_inbound=True)
    read = session_map_store.read_bytes_with_retry
    unreadable = True

    def flaky_read(path):
        if unreadable:
            raise OSError("map unavailable")
        return read(path)

    monkeypatch.setattr(session_map_store, "read_bytes_with_retry", flaky_read)
    env.sessions._session_map = await asyncio.to_thread(session_map.SessionMap)
    assert env.sessions._session_map.writes_refused()
    unreadable = not recovers
    target = "/api/sessions" + (f"/{transcript_stem(DASHBOARD_KEY)}" if route == "one" else "")
    async with TestClient(TestServer(env.app)) as client:
        response = await client.delete(target)
        if recovers:
            assert (await _ok(response))["ok"]
            assert await asyncio.to_thread(_linked_on_disk, env) == []
            assert await _connect_new_bot(client) == 200
        else:
            assert response.status == 503
            assert (await response.json())["code"] == "session_map_unreadable"
            assert await asyncio.to_thread(log.has_log, DASHBOARD_KEY)
            assert await asyncio.to_thread(_linked_on_disk, env) == [DASHBOARD_KEY]


@pytest.mark.asyncio
async def test_successor_can_start_while_release_waits_for_a_writer(env):
    await asyncio.to_thread(env.sessions.set_mirror_link, CHANNEL_KEY, LINK, accepts_inbound=True)
    stem = transcript_stem(CHANNEL_KEY)
    claim = await _claim(env, stem)
    loop = asyncio.get_running_loop()
    held, release = asyncio.Event(), threading.Event()

    def hold_batch():
        with env.sessions.batched_save():
            loop.call_soon_threadsafe(held.set)
            assert release.wait(timeout=5), "the delete blocked the event loop"

    writer = asyncio.create_task(asyncio.to_thread(hold_batch))
    try:
        await await_until(held, what="the batch writer taking the map lock")

        def start_successor():
            env.sessions._advance_session_generation(CHANNEL_KEY)
            release.set()

        cleanup = asyncio.create_task(
            slot_teardown._release_channel_links(env.state, stem, claim, destroyed=None)
        )
        loop.call_soon(start_successor)
        await await_until(cleanup, what="channel link cleanup after the competing write")
        assert env.sessions.get_mirror_link(CHANNEL_KEY) == LINK
    finally:
        release.set()
        await await_until(writer, what="the batch writer releasing the map lock")


@pytest.mark.asyncio
async def test_an_older_snapshot_cannot_announce_a_later_delete(env, monkeypatch):
    sm = env.sessions._session_map
    notices = []
    monkeypatch.setattr(session_map, "_UNBIND_LISTENER", lambda *args: notices.append(args))
    await asyncio.to_thread(env.sessions.set_mirror_link, DASHBOARD_KEY, LINK, accepts_inbound=True)
    old = sm._serialize()
    sm.delete(DASHBOARD_KEY, reason="session_destroyed")
    assert sm.pending_history_deletes()
    assert notices == []
    # Hold the newer snapshot until the earlier write has landed.
    task = sm._flush_task
    assert task is not None
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.to_thread(sm._write_payload, *old)
    assert sm.pending_history_deletes()
    assert sm.find_mirror_sessions(LINK, inbound_only=True) == [DASHBOARD_KEY]
    assert notices == []
    await sm.aclose()
    assert not sm.pending_history_deletes()
    assert sm.find_mirror_sessions(LINK, inbound_only=True) == []
    assert notices == [(DASHBOARD_KEY, LINK, "session_destroyed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["one", "all"])
async def test_unrelated_save_failure_does_not_fail_an_unlinked_delete(env, monkeypatch, route):
    await asyncio.to_thread(env.state.conversation_log.append, DASHBOARD_KEY, "user", "hello")

    async def failed_save():
        raise OSError("no space left on device")

    monkeypatch.setattr(env.sessions, "aflush", failed_save)
    target = "/api/sessions" + (f"/{transcript_stem(DASHBOARD_KEY)}" if route == "one" else "")
    async with TestClient(TestServer(env.app)) as client:
        assert (await _ok(await client.delete(target)))["ok"]


@pytest.mark.asyncio
async def test_a_pending_release_never_clears_a_replacement_binding(env):
    sm = env.sessions._session_map
    await asyncio.to_thread(sm.set_mirror_link, DASHBOARD_KEY, LINK, accepts_inbound=True)
    sm.delete(DASHBOARD_KEY, reason="session_destroyed")
    assert sm.find_mirror_sessions(LINK, inbound_only=True) == [DASHBOARD_KEY]
    assert sm.clear_mirror_links_at(LINK) == []

    replacement = ChannelLink("telegram", channel_id="456")
    sm.set_mirror_link(DASHBOARD_KEY, replacement, accepts_inbound=True)
    assert sm.find_mirror_sessions(LINK, inbound_only=True) == []
    assert sm.clear_mirror_links_at(LINK) == []
    await sm.aclose()
    assert sm.find_mirror_sessions(replacement, inbound_only=True) == [DASHBOARD_KEY]


@pytest.mark.asyncio
async def test_a_released_owner_connected_elsewhere_is_not_read_as_live(env, monkeypatch) -> None:
    """Another thread connects the key to a second conversation while the first is looked up."""
    sm = env.sessions._session_map
    resume = TelegramSessionResume(env.sessions, env.state.conversation_log, {123})
    await asyncio.to_thread(sm.set_mirror_link, DASHBOARD_KEY, LINK, accepts_inbound=True)
    sm.delete(DASHBOARD_KEY, reason="session_destroyed")
    find = type(sm).find_mirror_sessions

    def then_connect_elsewhere(self, link, **kwargs):
        found = find(self, link, **kwargs)
        sm.set_mirror_link(DASHBOARD_KEY, ChannelLink("telegram", "456"), accepts_inbound=True)
        return found

    monkeypatch.setattr(type(sm), "find_mirror_sessions", then_connect_elsewhere)
    owner = resume.resolve_inbound(123, None)

    assert (owner.key, owner.releasing) == (DASHBOARD_KEY, True)
    await sm.aclose()


def _refuse_writes(monkeypatch) -> None:
    def disk_full(self, payload, seq):
        raise OSError("no space left on device")

    monkeypatch.setattr(session_map.SessionMap, "_write_payload", disk_full)


@pytest.mark.asyncio
async def test_a_chat_that_is_still_there_is_never_reported_as_deleted(env, monkeypatch) -> None:
    """Written again under the key while the first delete's release is still owed."""
    slot = await asyncio.to_thread(_open_linked_chat, env, DASHBOARD_KEY)
    log, target = env.state.conversation_log, f"/api/sessions/{transcript_stem(DASHBOARD_KEY)}"
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await env.sessions.aflush()
        _refuse_writes(monkeypatch)
        body = await (await client.delete(target)).json()
        assert (body["code"], body["deleted"]) == ("channel_link_release_unsaved", True)

        await asyncio.to_thread(log.append, DASHBOARD_KEY, "user", "hello again")
        monkeypatch.setattr(log, "delete_session", lambda _key: False)
        response = await client.delete(target)

        body = await response.json()
        assert (response.status, body["code"]) == (409, "session_files_not_removed")
        assert await asyncio.to_thread(log.has_log, DASHBOARD_KEY)
        assert env.sessions.pending_history_deletes()


@pytest.mark.asyncio
async def test_a_muted_chat_takes_no_turn_while_its_release_is_unsaved(env, monkeypatch) -> None:
    """The mute goes with the binding, so a turn routed to the deleted chat would reply."""
    resume = TelegramSessionResume(env.sessions, env.state.conversation_log, {123})
    slot = await asyncio.to_thread(_open_linked_chat, env, DASHBOARD_KEY)
    env.sessions.set_mirror_paused(DASHBOARD_KEY, True)
    await resume.expectations.record(resume.expectation_id(123, None), DASHBOARD_KEY, "Old chat")
    assert (await resume.route(123, 123, "private", None)).resumed_key == DASHBOARD_KEY

    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await env.sessions.aflush()
        _refuse_writes(monkeypatch)
        response = await client.delete(f"/api/sessions/{transcript_stem(DASHBOARD_KEY)}")
        assert response.status == 503

        for _message in range(2):
            decision = await resume.route(123, 123, "private", None)
            assert decision.resumed_key is None
            assert decision.refusal and decision.settle == "nothing"
            await resume.settle(123, None, decision)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["one", "all"])
async def test_an_unsaved_release_does_not_fail_another_chats_delete(
    env, route, monkeypatch
) -> None:
    slot = await asyncio.to_thread(_open_linked_chat, env, CHANNEL_KEY)
    log = env.state.conversation_log
    await asyncio.to_thread(log.append, DASHBOARD_KEY, "user", "hello")
    linked = f"/api/sessions/{transcript_stem(CHANNEL_KEY)}"
    other = "/api/sessions" + (f"/{transcript_stem(DASHBOARD_KEY)}" if route == "one" else "")
    async with TestClient(TestServer(env.app)) as client:
        await _ok(await client.delete(f"/api/chat/slots/{slot}"))
        await env.sessions.aflush()
        _refuse_writes(monkeypatch)
        assert (await client.delete(linked)).status == 503

        assert (await _ok(await client.delete(other)))["ok"] is True
        assert not await asyncio.to_thread(log.has_log, DASHBOARD_KEY)
        # The first chat's own release is still owed, and a retry of its delete says so.
        assert (await client.delete(linked)).status == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("link", ["none", "slack", "one-way"])
async def test_only_a_linked_open_chat_reports_an_unsaved_release(
    env, link, tmp_path, monkeypatch
) -> None:
    """The warning says a channel link may come back, so a chat without one never gets it."""
    _make_session_resumable(tmp_path, monkeypatch)
    await asyncio.to_thread(_open_linked_chat, env, DASHBOARD_KEY)
    env.sessions.clear_mirror_link(DASHBOARD_KEY)
    if link == "slack":
        env.sessions.set_slack_link(DASHBOARD_KEY, "1700000000.000100", "C1")
    elif link == "one-way":
        env.sessions.set_mirror_link(DASHBOARD_KEY, LINK)
    await env.sessions.aflush()
    _refuse_writes(monkeypatch)
    async with TestClient(TestServer(env.app)) as client:
        response = await client.delete(f"/api/sessions/{transcript_stem(DASHBOARD_KEY)}")
        body = await response.json()

    assert not await asyncio.to_thread(env.state.conversation_log.has_log, DASHBOARD_KEY)
    if link == "none":
        assert (response.status, body) == (200, {"ok": True})
    else:
        assert (response.status, body["code"]) == (503, "channel_link_release_unsaved")
