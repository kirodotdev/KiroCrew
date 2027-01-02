"""A restore that stops or fails leaves its unbuilt chats "still loading", never closed.

Until the restore has ended, "this chat has no slot" says nothing about it: a click is
``409 session_loading``, a bulk delete takes none of its chats, its worker did not end, and
the open-tab registry keeps every key. The same holds after a restore that was stopped
half-way or gave up, for as long as the process still answers.
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app
from restore_window_helpers import (
    FILED,
    A,
    B,
    C,
    HeldRestore,
    next_start,
    no_pause_between_tries,
    registry_keys,
    restore,
    saved_home,
    transcript_path,
    write_chat,
)

from kiro_crew.dashboard import boot_tabs, chat_trust_restart, owed_tabs
from kiro_crew.dashboard import server as srv
from kiro_crew.ledger_wake import worker_closed
from kiro_crew.testing.wait import async_wait_until, await_until

NEW = "chat-9-1700000009"


@pytest.fixture
def home(tmp_path, monkeypatch):
    return saved_home(tmp_path, monkeypatch)


@pytest.fixture(autouse=True)
def _no_pause_between_tries(_floor_monkeypatch):
    no_pause_between_tries(_floor_monkeypatch)


async def _clearable(state) -> set[str]:
    from kiro_crew.dashboard.handlers.sessions_parts.delete_routes import _clearable_history_keys

    keys, _spared, _unread = await asyncio.to_thread(
        _clearable_history_keys, state, state.conversation_log
    )
    return set(keys)


async def _assert_still_loading(state, *unbuilt: str, named: bool = True) -> None:
    for key in unbuilt:
        assert key not in state._slots
        assert await owed_tabs.wait_for_tab(state, key, 60) == owed_tabs.LOADING
        assert state.slot_exists(key)
        assert not worker_closed(state, key)
    assert await owed_tabs.wait_for_all(state, 60) is False
    if named:
        assert not await _clearable(state) & {f"dashboard_{key}" for key in unbuilt}
    # Whoever waits for "every chat is back" is not told so.
    assert not state.startup_tabs_rebuilt.is_set()
    assert state.slot_list_rebuilding is True
    async with TestClient(TestServer(_make_app(state))) as client:
        click = await client.get(f"/api/chat/slots/{unbuilt[0]}?limit=50")
        send = await client.post("/api/chat?ws=1", json={"slot": unbuilt[0], "message": "hi"})
        answers = [(r.status, (await r.json()).get("code")) for r in (click, send)]
    assert answers == [(409, "session_loading")] * 2
    assert unbuilt[0] not in state._slots


@pytest.mark.asyncio
async def test_a_stop_half_way_keeps_the_rest_loading(home, monkeypatch):
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        waits = asyncio.create_task(owed_tabs.wait_for_tab(state, C, 60))
        await asyncio.sleep(0)
        await held.stop()
        assert await await_until(waits, what="the waiter") == owed_tabs.LOADING
        assert set(state._slots) == {A}
        await _assert_still_loading(state, B, C)
        await asyncio.to_thread(state._persist_open_slots)
    assert sorted(registry_keys(home)) == [A, B, C]


@pytest.mark.asyncio
async def test_a_send_after_a_stop_changes_no_byte_of_an_unbuilt_chat(home, monkeypatch):
    from kiro_crew.dashboard.chat import save_all_slots_to_history

    write_chat(home, B, title="Quarterly plan", folder_id="f1", pinned=True, tags=["t1"])
    state = next_start(home)
    path = transcript_path(state, B)
    before = path.read_bytes()
    async with HeldRestore(state, monkeypatch, at=B) as held:
        await held.stop()
        async with TestClient(TestServer(_make_app(state))) as client:
            sent = await client.post("/api/chat?ws=1", json={"slot": B, "message": "too soon"})
            assert sent.status == 409
        await asyncio.to_thread(save_all_slots_to_history, state)
    assert path.read_bytes() == before


def _ordering_fails(monkeypatch, _state) -> None:
    def _raises(*_args, **_kwargs):
        raise OSError("the disk")

    monkeypatch.setattr(boot_tabs, "_arrange", _raises)


def _one_tab_fails(monkeypatch, _state) -> None:
    real = chat_trust_restart.restore_chat

    async def _raises(state, held, key):
        if key == B:
            raise OSError("the disk")
        await real(state, held, key)

    monkeypatch.setattr(chat_trust_restart, "restore_chat", _raises)


def _second_pass_fails(monkeypatch, state) -> None:
    real = state.conversation_log.list_sessions_status

    def _raises():
        if state.restoring_open_slots:
            raise OSError("the disk")
        return real()

    monkeypatch.setattr(state.conversation_log, "list_sessions_status", _raises)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fails", "unbuilt"),
    # The chat on screen is back before the tabs are ordered.
    [(_ordering_fails, (B, C)), (_one_tab_fails, (C,)), (_second_pass_fails, (FILED,))],
    ids=["ordering", "one tab", "second pass"],
)
async def test_a_failed_restore_is_tried_three_times_and_closes_nothing(
    home, monkeypatch, fails, unbuilt
):
    write_chat(home, FILED, folder_id="f1")
    state = next_start(home)
    fails(monkeypatch, state)
    tries = []
    real = srv.chat.restore_open_slots_async

    async def _counted(*args, **kwargs):
        tries.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(srv.chat, "restore_open_slots_async", _counted)
    boot_tabs.kick(state)
    with pytest.raises(OSError, match="the disk"):
        await restore(state)
    assert len(tries) == 3
    # A pass that never got to name its chats leaves them to ``wait_for_all``.
    await _assert_still_loading(state, *unbuilt, named=unbuilt != (FILED,))


@pytest.mark.asyncio
async def test_a_restore_that_fails_once_brings_every_chat_back(home, monkeypatch):
    state = next_start(home)
    real = state.conversation_log.list_sessions_status
    answers = iter([OSError("the disk")])

    def _once():
        for error in answers:
            raise error
        return real()

    monkeypatch.setattr(state.conversation_log, "list_sessions_status", _once)
    write_chat(home, FILED, folder_id="f1")
    await restore(state)
    assert set(state._slots) == {A, B, C, FILED}
    assert await owed_tabs.wait_for_all(state, 0) is True
    assert state.startup_tabs_rebuilt.is_set()
    assert not state.slot_exists("chat-never-was")
    assert await owed_tabs.wait_for_tab(state, "chat-never-was", 60) == owed_tabs.ABSENT


#: First lines ``json.loads`` raises for with something else than ``JSONDecodeError``.
_DAMAGED = {
    "nested too deep": b"[" * 200_000 + b"]" * 200_000,
    "digits": b"[" + b"9" * 5_000 + b"]",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("line", _DAMAGED.values(), ids=list(_DAMAGED))
@pytest.mark.parametrize("key", [B, FILED], ids=["open", "older"])
async def test_a_damaged_line_costs_its_own_chat_and_no_other(home, monkeypatch, key, line):
    write_chat(home, FILED)
    state = next_start(home)
    path = transcript_path(state, key)
    path.write_bytes(line + b"\n" + path.read_bytes().split(b"\n", 1)[1])
    await restore(state)
    assert set(state._slots) == {A, B, C} - {key}
    assert await owed_tabs.wait_for_all(state, 0) is True
    # An open one is told and kept, and never changed by a start that could not read it.
    assert state.unrestored_slot_notice["keys"] == [key] * (key == B)
    assert path.read_bytes().startswith(line)


@pytest.mark.asyncio
async def test_a_line_whose_read_raises_when_the_chats_are_chosen_costs_no_other(home, monkeypatch):
    write_chat(home, FILED, folder_id="f1")
    write_chat(home, NEW, folder_id="f1")
    state = next_start(home)
    log = state.conversation_log
    real = log.get_metadata_status

    def _status(key: str):
        if FILED in key:
            raise PermissionError("the scanner")
        return real(key)

    monkeypatch.setattr(log, "get_metadata_status", _status)
    await restore(state)
    assert set(state._slots) == {A, B, C, NEW}
    assert state.unrestored_slot_notice["keys"] == [FILED]


# ── The open-tab registry in the window ──


@pytest.mark.asyncio
@pytest.mark.parametrize("ends", ["killed", "stopped", "restarted in the app"])
async def test_a_chat_made_in_the_window_and_all_old_ones_are_there_next_time(
    home, monkeypatch, ends
):
    from kiro_crew.dashboard.chat import save_all_slots_to_history

    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        state.get_or_create_slot(NEW, origin="user").append("user", "work started early", "msg")
        if ends == "killed":
            # The 5 s flush is all a killed process leaves behind.
            await asyncio.to_thread(state._flush_dirty_slots)
        elif ends == "stopped":
            await held.stop()
            await asyncio.to_thread(save_all_slots_to_history, state)
        else:
            # The in-app restart saves and replaces the process while the restore runs.
            await asyncio.to_thread(save_all_slots_to_history, state)
        left = registry_keys(home)
        assert sorted(left) == [A, B, C, NEW]
    again = next_start(home)
    await restore(again)
    assert set(again._slots) == {A, B, C, NEW}


def test_the_registry_names_an_unread_tab_once(home):
    state = next_start(home)
    state.unrestored_slot_keys = {B, C}
    state._persist_open_slots()
    assert sorted(registry_keys(home)) == [A, B, C]


@pytest.mark.asyncio
async def test_a_context_reading_taken_in_the_window_keeps_the_others(home, monkeypatch):
    saved = {key: {"pct": 10, "model": "m"} for key in (A, B, C)}
    (home / "context_snapshots.json").write_text(json.dumps(saved), encoding="utf-8")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B):
        state.broadcast_context_usage(A, {"pct": 55})
        await asyncio.to_thread(state._persist_context_snapshots)
        on_disk = json.loads((home / "context_snapshots.json").read_text(encoding="utf-8"))
    assert {key: reading["pct"] for key, reading in on_disk.items()} == {A: 55, B: 10, C: 10}


# ── Chats no registry names: filed or pinned while in Older Sessions ──


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", [{"folder_id": "f1"}, {"pinned": True}], ids=["filed", "pinned"])
async def test_a_click_on_a_chat_no_registry_names_builds_it_next(home, monkeypatch, mark):
    write_chat(home, FILED, **mark)
    state = next_start(home)
    built: list[str] = []
    real = chat_trust_restart.restore_chat

    async def _note(st, held, key):
        built.append(key)
        await real(st, held, key)

    monkeypatch.setattr(chat_trust_restart, "restore_chat", _note)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        async with TestClient(TestServer(_make_app(state))) as client:
            click = asyncio.create_task(client.get(f"/api/chat/slots/{FILED}?limit=50"))
            await async_wait_until(lambda: owed_tabs.asked_for(state, FILED))
            assert FILED in owed_tabs.coming(state)
            await held.go()
            assert (await await_until(click, what="the click")).status == 200
    assert built == [A, B, FILED, C]


@pytest.mark.asyncio
async def test_a_send_to_a_filed_chat_no_registry_names_makes_no_blank_one(home, monkeypatch):
    monkeypatch.setattr(owed_tabs, "SEND_WAIT_SECONDS", 0)
    write_chat(home, FILED, folder_id="f1")
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B):
        async with TestClient(TestServer(_make_app(state))) as client:
            sent = await client.post("/api/chat?ws=1", json={"slot": FILED, "message": "hi"})
            assert (sent.status, (await sent.json())["code"]) == (409, "session_loading")
        assert FILED not in state._slots


@pytest.mark.asyncio
async def test_an_older_session_opens_without_waiting_for_the_restore(home, monkeypatch):
    """Neither filed nor pinned, or closed: no pass builds it, so nothing is waited for."""
    write_chat(home, "chat-20-1700000020")
    write_chat(home, "chat-21-1700000021", folder_id="f1", closed=True)
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B):
        for key in ("chat-20-1700000020", "chat-21-1700000021", "chat-never-was"):
            answer = asyncio.create_task(owed_tabs.wait_for_tab(state, key, 3600))
            assert await await_until(answer, what=key) == owed_tabs.ABSENT


@pytest.mark.asyncio
async def test_the_second_pass_names_its_chats_and_takes_an_asked_for_one_first(home, monkeypatch):
    others = [f"chat-{n}-17000000{n}" for n in (30, 31, 32)]
    for key in others:
        write_chat(home, key, folder_id="f1")
    state = next_start(home)
    for age, key in enumerate(others):
        stamp = 1_600_000_000 + 2 * age
        os.utime(transcript_path(state, key), (stamp, stamp))
    built: list[str] = []
    real = chat_trust_restart.restore_chat

    async def _note(st, held, key):
        built.append(key)
        await real(st, held, key)

    monkeypatch.setattr(chat_trust_restart, "restore_chat", _note)
    first = others[-1]  # the newest is read first
    async with HeldRestore(state, monkeypatch, at=first) as held:
        assert set(others) <= set(owed_tabs.coming(state))
        waits = asyncio.create_task(owed_tabs.wait_for_tab(state, others[0], 3600))
        await asyncio.sleep(0)
        await held.go()
        assert await await_until(waits, what="the waiter") == owed_tabs.BUILT
    assert built[3:] == [first, others[0], others[1]]


# ── The limit of 500 live chats ──


@pytest.mark.asyncio
async def test_the_live_count_is_the_same_before_and_after_the_last_chat(home, monkeypatch):
    state = next_start(home)
    async with HeldRestore(state, monkeypatch, at=B) as held:
        assert len(state._slots) == 1
        assert state.live_slot_count() == 3
        await held.go()
    assert state.live_slot_count() == len(state._slots) == 3


def test_a_slot_stands_in_for_no_chat_of_its_own(tmp_path):
    """A duck-typed owner counts its slots only."""
    from kiro_crew.dashboard.slot_registry import SlotRegistry

    owner = SimpleNamespace(_slots={"a": 1}, _slots_under_construction={"a", "b"})
    assert SlotRegistry.live_slot_count(owner) == 2
