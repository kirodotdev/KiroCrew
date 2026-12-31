"""A chat closed or deleted while a start still brings chats back does not come back.

The page answers from the first moments of a start, so both happen while the restore goes
over the same chats: the screen pass has built a chat that the next pass meets again, and a
delete has looked for the slot it must remove before the restore builds one.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, close_before_resume
from restore_window_helpers import (
    FILED,
    A,
    B,
    C,
    HeldPasses,
    HeldRestore,
    next_start,
    registry_keys,
    restore,
    saved_home,
    transcript_path,
    write_chat,
)

from kiro_crew.dashboard import boot_tabs, chat_handlers, chat_persistence, owed_tabs
from kiro_crew.dashboard.chat_utils import _history_key_for
from kiro_crew.dashboard.handlers import api_sessions_clear, api_sessions_clearable_count
from kiro_crew.dashboard.handlers.sessions_parts import history_reads
from kiro_crew.testing.wait import await_until


@pytest.fixture
def home(tmp_path, monkeypatch):
    return saved_home(tmp_path, monkeypatch)


def _line(state, key: str) -> dict:
    with open(transcript_path(state, key), encoding="utf-8") as handle:
        return json.loads(handle.readline())


# ── Closed ──


class _HeldArchive:
    """The save that writes "closed" into a chat's line does not run until :meth:`go`."""

    def __init__(self, monkeypatch) -> None:
        self.reached = asyncio.Event()
        self._go = asyncio.Event()
        real = chat_handlers.save_slot_off_loop

        async def _save(*args, **kwargs):
            if kwargs.get("closed"):
                self.reached.set()
                await self._go.wait()
            return await real(*args, **kwargs)

        monkeypatch.setattr(chat_handlers, "save_slot_off_loop", _save)

    def go(self) -> None:
        self._go.set()


@pytest.mark.asyncio
async def test_a_chat_on_screen_that_is_closed_stays_closed(home, monkeypatch):
    archive = _HeldArchive(monkeypatch)
    passes = HeldPasses()
    state = next_start(home)
    boot_tabs.kick(state)
    task = asyncio.create_task(restore(state, passes=passes))
    await await_until(passes.began, what="the passes")
    assert set(state._slots) == {A}
    async with TestClient(TestServer(_make_app(state))) as client:
        closing = asyncio.create_task(client.delete(f"/api/chat/slots/{A}"))
        # Its slot is gone and its line still says open.
        await await_until(archive.reached, what="the archive save")
        assert A not in state._slots and not _line(state, A).get("closed")
        passes.end()
        await await_until(task, what="the restore")
        assert set(state._slots) == {B, C}
        archive.go()
        assert (await await_until(closing, what="the close")).status == 200
    assert set(state._slots) == {B, C}
    assert _line(state, A)["closed"] is True


@pytest.mark.asyncio
async def test_a_close_is_known_to_a_try_that_starts_after_it(home, monkeypatch):
    """The first try built the chat and failed later: the next one starts after the close."""
    from kiro_crew.dashboard import channel_slots, chat_persistence

    monkeypatch.setattr(owed_tabs, "RETRY_PAUSES_S", (0,))  # flake-ok: no pause, not a bound
    state = next_start(home)
    boot_tabs.kick(state)
    real = chat_persistence.restore_recent_sessions_async
    tries = 0

    async def _fails_once(*args, **kwargs):
        nonlocal tries
        tries += 1
        if tries == 1:
            state._slots.pop(B)
            channel_slots.note_slot_closed(state, B)
            raise OSError("the first try ends here")
        return await real(*args, **kwargs)

    monkeypatch.setattr(chat_persistence, "restore_recent_sessions_async", _fails_once)
    monkeypatch.setattr("kiro_crew.dashboard.chat.restore_recent_sessions_async", _fails_once)
    await restore(state, restore_sessions=True)
    assert tries == 2
    assert set(state._slots) == {A, C}


@pytest.mark.asyncio
async def test_a_chat_closed_in_the_window_opens_again_before_the_rest_is_back(home, monkeypatch):
    """The restore has built it, and builds it no more: there is nothing to wait for."""
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        async with TestClient(TestServer(_make_app(state))) as client:
            assert (await client.delete(f"/api/chat/slots/{A}")).status == 200
            history_key = _history_key_for(A)
            await asyncio.to_thread(close_before_resume, state.conversation_log, history_key)
            opened = await client.post(f"/api/chat/slots/{A}/resume", json={"key": history_key})
            assert opened.status == 200, await opened.text()
        assert set(state._slots) == {A}
        await held.go()
    assert set(state._slots) == {A, B, C}
    assert [row["content"] for row in state._slots[A].messages] == [f"hello {A}", "hi"]
    assert not _line(state, A).get("closed")


@pytest.mark.asyncio
async def test_a_chat_closed_before_a_stop_is_none_of_the_unbuilt_ones(home, monkeypatch):
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=C) as held:
        async with TestClient(TestServer(_make_app(state))) as client:
            assert (await client.delete(f"/api/chat/slots/{B}")).status == 200
        await held.stop()
    assert state.unrestored_slot_keys == {C}


# ── Deleted ──


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [B, FILED], ids=["open", "filed"])
@pytest.mark.parametrize("refused", [False, True], ids=["deleted", "refused"])
async def test_a_chat_that_is_being_deleted_is_not_built(home, monkeypatch, key, refused):
    write_chat(home, FILED, folder_id="f1")
    state = next_start(home)
    log = state.conversation_log
    with log.delete_in_flight_window(_history_key_for(key)):
        await restore(state)
        assert key not in state._slots
        # Not told: nobody has lost it.
        assert state.unrestored_slot_notice["keys"] == []
        if not refused:
            assert await asyncio.to_thread(log.delete_session, _history_key_for(key))
    # A delete that did not happen leaves the chat to whoever names it.
    outcome = await await_until(
        asyncio.create_task(owed_tabs.wait_for_tab(state, key, 60)), what="the chat"
    )
    assert outcome == (owed_tabs.BUILT if refused else owed_tabs.ABSENT)
    assert (key in state._slots) is refused
    await asyncio.to_thread(state._persist_open_slots)
    assert (key in registry_keys(home)) is refused


@pytest.mark.asyncio
async def test_a_delete_refused_in_time_costs_the_tab_nothing(home, monkeypatch):
    state = next_start(home)
    log = state.conversation_log
    window = log.delete_in_flight_window(_history_key_for(B))
    window.__enter__()
    async with HeldRestore(state, monkeypatch, at=C) as held:
        assert set(state._slots) == {A}
        window.__exit__(None, None, None)
        await held.go()
    assert {A, B, C} <= set(state._slots)
    # The full sync of the open tabs came before the second look at it.
    assert state._published_slot_keys == {f"dashboard:{key}" for key in (A, B, C)}


@pytest.mark.asyncio
async def test_a_chat_that_is_being_deleted_is_not_reopened_by_its_name(home):
    from kiro_crew.dashboard import chat_persistence
    from kiro_crew.history import HistoryLockTimeout

    state = next_start(home)
    log = state.conversation_log
    with log.delete_in_flight_window(_history_key_for(B)):
        await restore(state)
        with pytest.raises(HistoryLockTimeout):
            await chat_persistence.rehydrate_slot_from_history_async(state, B)
        assert await owed_tabs.wait_for_tab(state, B, 60) == owed_tabs.LOADING
    assert B not in state._slots
    assert await chat_persistence.rehydrate_slot_from_history_async(state, B) is not None


# ── "Delete all" ──


@pytest.mark.asyncio
async def test_delete_all_leaves_an_open_chat_that_could_not_be_read(home, monkeypatch):
    """Its file was locked for the moments the start read it. It is open: in the registry,
    and the next start brings it back."""
    write_chat(home, "chat-9-1700000009", closed=True, closed_at=1.0)
    state = next_start(home)
    log = state.conversation_log
    real = log.get_metadata_status
    with monkeypatch.context() as locked:
        locked.setattr(
            log,
            "get_metadata_status",
            lambda key: ({}, False) if key == _history_key_for(B) else real(key),
        )
        await restore(state)
    assert B not in state._slots and owed_tabs.over(state)
    app = _make_app(state)
    app.router.add_get("/api/sessions/clearable/count", api_sessions_clearable_count)
    app.router.add_delete("/api/sessions", api_sessions_clear)
    async with TestClient(TestServer(app)) as client:
        counted = await (await client.get("/api/sessions/clearable/count?user_only=1")).json()
        assert counted == {"sessions": 1}
        cleared = await (await client.delete("/api/sessions?user_only=1")).json()
        assert (cleared["ok"], cleared["cleared"]) == (True, 1)
    assert transcript_path(state, B).exists()
    # The list still shows it: that row is where a person opens it.
    assert not history_reads._open_row_test(state)(_history_key_for(B).replace(":", "_"))
    again = next_start(home)
    await restore(again)
    assert set(again._slots) == {A, B, C}


@pytest.mark.asyncio
async def test_an_unread_chat_that_turns_out_closed_is_held_open_no_longer(home, monkeypatch):
    state = next_start(home)
    log = state.conversation_log
    real = log.get_metadata_status
    with monkeypatch.context() as locked:
        locked.setattr(
            log,
            "get_metadata_status",
            lambda key: ({}, False) if key == _history_key_for(B) else real(key),
        )
        await restore(state)
    assert owed_tabs.unread_transcripts(state)
    await asyncio.to_thread(
        log.update_metadata, _history_key_for(B), {"closed": True, "closed_at": 1.0}
    )
    assert await owed_tabs.wait_for_tab(state, B, 60) == owed_tabs.ABSENT
    assert owed_tabs.unread_transcripts(state) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["click", "message"])
async def test_an_unread_chat_that_was_opened_and_closed_goes_with_delete_all(
    home, monkeypatch, how
):
    state = next_start(home)
    log = state.conversation_log
    real = log.get_metadata_status
    with monkeypatch.context() as locked:
        locked.setattr(
            log,
            "get_metadata_status",
            lambda key: ({}, False) if key == _history_key_for(B) else real(key),
        )
        await restore(state)
    assert owed_tabs.unread(state, B)
    app = _make_app(state)
    app.router.add_delete("/api/sessions", api_sessions_clear)
    async with TestClient(TestServer(app)) as client:
        if how == "click":
            assert (await client.get(f"/api/chat/slots/{B}?limit=50")).status == 200
        else:
            assert await chat_persistence.rehydrate_slot_from_history_async(state, B)
        assert B in state._slots
        assert (await client.delete(f"/api/chat/slots/{B}")).status == 200
        cleared = await (await client.delete("/api/sessions?user_only=1")).json()
    assert (cleared["ok"], cleared["cleared"]) == (True, 1)
    assert not transcript_path(state, B).exists()
