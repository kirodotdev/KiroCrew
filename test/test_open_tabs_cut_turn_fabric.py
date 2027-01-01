"""A chat whose turn ran when the gateway died is among the open chats of the next start.

The list of open chats is written every five seconds, so a new chat is in no list for a
while. Its turn state is on disk before its first turn starts, and with the runtime fabric on
a start reads both (``dashboard/open_tabs_fabric.py``). Here a gateway is a ``DashboardState``
on a data home, saved by the product's own code. It dies by being left alone: the next one
runs the start's own restore on what is on disk by then. ``test/integration`` kills a real one.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import shutil
import threading
from pathlib import Path

import pytest
from chat_test_helpers import _make_state
from restore_window_helpers import (
    HeldRestore,
    end_background_tasks,
    no_search_after_the_restore,
    on_home,
    registry_keys,
    restore,
    transcript_path,
)

from kiro_crew import history_patience, history_turn_state, work_ledger
from kiro_crew.dashboard import boot_tabs, chat_persistence, owed_tabs
from kiro_crew.dashboard.chat_runner import (
    _begin_local_turn_marker,
    _clear_local_turn_marker,
    _local_turn_generation_for,
)
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.slot_persistence.restore_inputs import OPEN_SLOTS_PREV_FILE
from kiro_crew.history import ConversationLog, HistoryLockTimeout
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout, finished

OPEN, NEW = "chat-1-1700000001", "chat-2-1700000002"
#: When the list was written, for a test about how old a turn may be. Far in the past, so a
#: list written during the test is newer by any measure.
LISTED_AT = 1_700_000_000.0
#: What a start makes anew for every chat it brings back: two ids, and the time of its card.
MADE_BY_EACH_START = {
    "incarnation",
    "tags_revision",
    "last_activity_ts",
    "last_ts",
    "last_turn_ts",
    "unread_ts",
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    on_home(tmp_path / "home", monkeypatch)
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr(owed_tabs, "RETRY_PAUSES_S", ())  # flake-ok: no pause, not a bound
    no_search_after_the_restore(monkeypatch)
    return tmp_path / "home"


def _gateway(home: Path):
    """A gateway whose start is over and found no chat to bring back."""
    state = _make_state(home / "sessions")
    state.open_slots_restored = True
    return state


async def _send(state, name: str, text: str = "hello", *, mode: str = "persistent"):
    """The person writes *text* in chat *name* and its turn starts, as the runner starts it."""
    slot = state.get_or_create_slot(name)
    slot.memory_mode = mode
    row = slot.append("user", text, "msg msg-u")
    slot._turn_generation += 1
    await _begin_local_turn_marker(state, slot, _local_turn_generation_for(slot), row)
    assert _turn_file(state, name).exists()
    return slot


async def _list_is_written(state) -> None:
    await asyncio.to_thread(state._persist_open_slots)


def _turn_file(state, name: str) -> Path:
    path = transcript_path(state, name)
    return history_turn_state.state_file(path.parent, path.stem)


async def _next_start(home: Path, **cfg):
    """The next gateway on *home*, once its restore is over."""
    state = _make_state(home / "sessions")
    state.begin_slot_list_rebuild()
    boot_tabs.kick(state)
    try:
        await restore(state, **cfg)
    finally:
        await end_background_tasks(state)
    return state


def _cards(slot) -> list[dict]:
    kind = "gateway_restart_interruption"
    return [row for row in slot.messages if (row.get("meta") or {}).get("kind") == kind]


def _texts(slot) -> list[str]:
    return [row["content"] for row in slot.messages if row.get("role") == "user"]


# ── It is back ──


@pytest.mark.asyncio
async def test_a_new_chat_cut_before_it_is_in_the_list_is_back_with_its_card(
    home, fabric_off_and_on
):
    died = _gateway(home)
    await _send(died, OPEN)
    await _list_is_written(died)
    await _send(died, NEW, "my first words")
    assert registry_keys(home) == [OPEN]

    state = await _next_start(home)

    if not fabric_off_and_on:
        assert set(state._slots) == {OPEN}
        return
    assert set(state._slots) == {OPEN, NEW}
    slot = state._slots[NEW]
    assert _texts(slot) == ["my first words"]
    assert slot.to_dict()["interrupted"] is True and len(_cards(slot)) == 1
    # Nothing runs by itself: the person decides, as for the chat that was in the list.
    assert slot.task is None and not slot.running
    assert state._slots[OPEN].to_dict()["interrupted"] is True
    state.sessions.get_or_create.assert_not_called()


@pytest.mark.asyncio
async def test_it_comes_back_as_it_would_from_the_list(home, monkeypatch, runtime_fabric_on):
    """The same files with the chat in the list and without: the same chat, row by row."""
    died = _gateway(home)
    slot = await _send(died, NEW, "my first words")
    slot.queue_append("and then this")
    await asyncio.to_thread(died.flush_slot_now, slot)
    unlisted = home.with_name("unlisted")
    shutil.copytree(home, unlisted)
    await _list_is_written(died)
    assert registry_keys(home) == [NEW] and not (unlisted / "open_slots.json").exists()

    async def _brought_back(at: Path) -> tuple[dict, list[dict], list[dict]]:
        on_home(at, monkeypatch)
        back = (await _next_start(at))._slots[NEW]
        row = {key: said for key, said in back.to_dict().items() if key not in MADE_BY_EACH_START}
        cards = [dict(card, ts="", meta=dict(card["meta"], mid="")) for card in _cards(back)]
        return row, cards, [*back._queue]

    from_list, from_turn = await _brought_back(home), await _brought_back(unlisted)

    row, cards, queue = from_list
    assert row["interrupted"] is True and len(cards) == 1 and len(queue) == 1
    assert from_turn == from_list


@pytest.mark.asyncio
async def test_a_gateway_that_died_before_its_first_list_loses_no_chat(home, runtime_fabric_on):
    await _send(_gateway(home), NEW)
    assert not (home / "open_slots.json").exists()

    assert set((await _next_start(home))._slots) == {NEW}


@pytest.mark.asyncio
async def test_a_request_that_names_it_waits_for_it(home, runtime_fabric_on):
    """It is owed as soon as the list is read, long before the restore has built it."""
    await _send(_gateway(home), NEW)
    state = _make_state(home / "sessions")
    state.begin_slot_list_rebuild()

    boot_tabs.kick(state, all_of_it=False)
    await await_until(state.owed_slot_keys_known, what="the owed tabs")

    assert NEW in state.restoring_open_slot_keys
    await end_background_tasks(state)


@pytest.mark.asyncio
async def test_a_start_that_dies_before_the_chat_is_back_loses_nothing(
    home, monkeypatch, runtime_fabric_on
):
    """Its first list is written while the restore still runs, and is newer than the turn."""
    died = _gateway(home)
    await _send(died, OPEN)
    await _list_is_written(died)
    await _send(died, NEW)
    os.utime(home / "open_slots.json", (LISTED_AT, LISTED_AT))
    os.utime(_turn_file(died, NEW), (LISTED_AT + 1, LISTED_AT + 1))

    second = _make_state(home / "sessions")
    second.begin_slot_list_rebuild()
    async with HeldRestore(second, monkeypatch, at=NEW) as held:
        await _list_is_written(second)
        await held.stop()
    assert NEW not in second._slots
    assert set(registry_keys(home)) == {OPEN, NEW}

    assert NEW in (await _next_start(home))._slots


# ── It stays away ──


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_chat_off_the_record_never_comes_back(home, runtime_fabric_on, mode):
    died = _gateway(home)
    await _send(died, NEW, "not for the record", mode=mode)
    await _send(died, OPEN)

    assert set((await _next_start(home))._slots) == {OPEN}


@pytest.mark.asyncio
async def test_a_closed_chat_stays_closed_though_its_turn_had_not_ended(home, runtime_fabric_on):
    from kiro_crew.dashboard import open_tabs_fabric

    died = _gateway(home)
    slot = await _send(died, NEW)
    await asyncio.to_thread(
        chat_persistence._save_slot_to_history, died, slot, closed=True, closed_at=1.0, force=True
    )
    assert _turn_file(died, NEW).exists()

    keys, _transcripts, _known = await asyncio.to_thread(open_tabs_fabric.read, home)
    assert keys == []
    assert (await _next_start(home))._slots == {}


@pytest.mark.asyncio
async def test_a_deleted_chat_stays_deleted_though_its_turn_file_is_left(home, runtime_fabric_on):
    died = _gateway(home)
    await _send(died, NEW)
    transcript_path(died, NEW).unlink()

    assert (await _next_start(home))._slots == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("older_by", "back"),
    [(21 * 86_400, False), (6.0, False), (4.0, True), (-60.0, True)],
    ids=["three weeks", "just too old", "written beside the list", "after the list"],
)
async def test_only_a_turn_as_new_as_the_list_counts(home, runtime_fabric_on, older_by, back):
    """Every run writes the list in its first seconds, so a turn a run before the last one
    left behind is older than the list."""
    died = _gateway(home)
    await _send(died, OPEN)
    await _list_is_written(died)
    await _send(died, NEW)
    os.utime(home / "open_slots.json", (LISTED_AT, LISTED_AT))
    os.utime(_turn_file(died, NEW), (LISTED_AT - older_by, LISTED_AT - older_by))

    assert set((await _next_start(home))._slots) == ({OPEN, NEW} if back else {OPEN})


@pytest.mark.asyncio
async def test_the_list_before_the_last_one_tells_the_time_when_the_last_is_gone(
    home, runtime_fabric_on
):
    died = _gateway(home)
    await _send(died, OPEN)
    await _list_is_written(died)
    await _send(died, NEW)
    os.utime(home / "open_slots.json", (LISTED_AT, LISTED_AT))
    os.utime(_turn_file(died, NEW), (LISTED_AT - 86_400, LISTED_AT - 86_400))
    (home / "open_slots.json").rename(home / OPEN_SLOTS_PREV_FILE)

    assert set((await _next_start(home))._slots) == {OPEN}


@pytest.mark.asyncio
async def test_a_list_that_does_not_say_when_it_was_written_adds_no_chat(
    home, monkeypatch, runtime_fabric_on
):
    died = _gateway(home)
    await _send(died, OPEN)
    await _list_is_written(died)
    await _send(died, NEW)
    real, registry = os.stat, str(home / "open_slots.json")

    def _stat(path, *args, **kwargs):
        if str(path) == registry:
            raise PermissionError("its times are not ours to read")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _stat)

    assert set((await _next_start(home))._slots) == {OPEN}


@pytest.mark.asyncio
async def test_a_chat_with_no_turn_under_way_is_not_taken_for_open(home, runtime_fabric_on):
    """Its file is there all the same: it holds when a person last wrote."""
    died = _gateway(home)
    slot = await _send(died, NEW)
    slot.append("assistant", "done", "msg msg-a")
    generation = slot._turn_in_flight_generation
    slot.append("user", "thanks", "msg msg-u")
    await _clear_local_turn_marker(died, slot, generation)
    file = _turn_file(died, NEW)
    history_turn_state._store(file, {"v": 1, "created_at": slot.created_at, "last_user_at": ""})

    assert (await _next_start(home))._slots == {}


@pytest.mark.asyncio
async def test_a_worker_with_open_work_is_left_to_its_board(home, runtime_fabric_on):
    """A start runs such a chat by itself when it is back, and deals with the item when not."""
    died = _gateway(home)
    await _send(died, NEW)
    await _send(died, OPEN)
    work_ledger.ensure_conductor("chat-9-root")
    work_ledger.create_bound_item(
        "chat-9-root",
        "it_00000001",
        title="one step",
        acceptance={},
        decision="",
        worker_session_key=NEW,
    )

    assert set((await _next_start(home))._slots) == {OPEN}


@pytest.mark.asyncio
async def test_only_chats_of_the_dashboard_are_looked_for(home, runtime_fabric_on):
    """A channel's conversation and a job's run have starts of their own."""
    died = _gateway(home)
    await _send(died, NEW)
    log = died.conversation_log

    def _a_turn_runs(key: str) -> bool:
        log.append(key, "user", "hello")
        line = json.dumps(log.get_metadata(key))
        history_turn_state.record(log._path(key), line, line, 1, None)
        return log.get_metadata(key)["turn_in_flight_generation"] == 1

    for key in ("slack:1700000003.000100", "cron:abcdef12"):
        assert await asyncio.to_thread(_a_turn_runs, key)

    assert set((await _next_start(home))._slots) == {NEW}


# ── A chat that leaves while its turn runs ──


@pytest.mark.asyncio
async def test_a_chat_closed_just_before_the_crash_stays_closed(
    home, monkeypatch, runtime_fabric_on
):
    """Its line says closed only once the turn has ended and the chat is saved."""
    from kiro_crew.dashboard import chat_handlers

    saving, go_on = asyncio.Event(), asyncio.Event()
    real = chat_handlers.save_slot_off_loop

    async def _held(*args, **kwargs):
        if kwargs.get("closed"):
            saving.set()
            await go_on.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(chat_handlers, "save_slot_off_loop", _held)
    died = _gateway(home)
    slot = await _send(died, NEW)
    closing = asyncio.create_task(chat_handlers.close_slot(died, slot, NEW))
    try:
        await await_until(saving, what="the save that says closed")
        gone = _turn_file(died, NEW)
        await async_wait_until(lambda: not gone.exists(), describe=lambda: f"{gone.name} to go")
        at_the_crash = home.with_name("at-the-crash")
        shutil.copytree(home, at_the_crash)
    finally:
        go_on.set()
        await finished(closing, "the close")

    on_home(at_the_crash, monkeypatch)
    state = _make_state(at_the_crash / "sessions")
    assert not state.conversation_log.get_metadata(slot_history_key(slot)).get("closed")
    assert (await _next_start(at_the_crash))._slots == {}


@pytest.mark.asyncio
async def test_a_turn_that_outlives_its_chat_takes_its_file_along(home, fabric_off_and_on):
    """A chat made for one request is taken out of the tabs while its turn still ends."""
    died = _gateway(home)
    slot = await _send(died, NEW)
    del died._slots[NEW]

    await _clear_local_turn_marker(died, slot, slot._turn_in_flight_generation)

    assert _turn_file(died, NEW).exists() is not fabric_off_and_on
    assert (await _next_start(home))._slots == {}


@pytest.mark.asyncio
async def test_a_turn_that_ends_late_leaves_the_one_that_runs_now(home, runtime_fabric_on):
    """The person opened the chat again: the file says what its new tab does."""
    died = _gateway(home)
    old = await _send(died, NEW)
    ended = old._turn_in_flight_generation
    del died._slots[NEW]
    new = died.get_or_create_slot(NEW)
    new._turn_generation = ended + 6
    await _begin_local_turn_marker(died, new, ended + 6)

    await _clear_local_turn_marker(died, old, ended)

    line = died.conversation_log.get_metadata(slot_history_key(new))
    assert line["turn_in_flight_generation"] == ended + 6


@pytest.mark.asyncio
async def test_a_save_under_way_does_not_put_the_file_of_a_gone_chat_back(
    home, monkeypatch, runtime_fabric_on
):
    from kiro_crew.dashboard import open_tabs_fabric

    died = _gateway(home)
    slot = await _send(died, NEW)
    file, said = _turn_file(died, NEW), _turn_file(died, NEW).read_bytes()
    del died._slots[NEW]
    saving, waited_for = threading.Event(), threading.Event()
    real = ConversationLog._locked

    def _save() -> None:
        with real(died.conversation_log, slot_history_key(slot)):
            saving.set()
            assert waited_for.wait(default_timeout()), "nobody waited for the save"
            file.write_bytes(said)

    def _locked(log, key):
        waited_for.set()
        return real(log, key)

    save = asyncio.create_task(asyncio.to_thread(_save))
    await async_wait_until(saving.is_set)
    monkeypatch.setattr(ConversationLog, "_locked", _locked)
    await open_tabs_fabric.forget_turn(died, slot)
    await finished(save, "the save")

    assert not file.exists()


@pytest.mark.asyncio
async def test_a_transcript_that_stays_locked_does_not_break_the_end_of_a_turn(
    home, monkeypatch, caplog, runtime_fabric_on
):
    died = _gateway(home)
    slot = await _send(died, NEW)
    del died._slots[NEW]

    def _locked(_log, key):
        raise HistoryLockTimeout(f"{key} is held")

    monkeypatch.setattr(ConversationLog, "_locked", _locked)

    await _clear_local_turn_marker(died, slot, slot._turn_in_flight_generation)

    assert "Could not remove the turn state" in caplog.text


# ── The look-up itself ──


@pytest.mark.asyncio
async def test_a_chat_in_the_list_is_not_read_for_it(home, monkeypatch, runtime_fabric_on):
    """A gateway that dies with a thousand turns has them in the list: no thousand reads."""
    from kiro_crew.dashboard import open_tabs_fabric

    died = _gateway(home)
    await _send(died, OPEN)
    await _list_is_written(died)
    await _send(died, NEW)
    read: list[str] = []
    real = ConversationLog._read_metadata_status

    def _spy(log, key):
        read.append(key)
        return real(log, key)

    monkeypatch.setattr(ConversationLog, "_read_metadata_status", _spy)

    keys, _transcripts, known = await asyncio.to_thread(open_tabs_fabric.read, home)

    assert (keys, known) == ([OPEN, NEW], True)
    assert read == [f"dashboard:{NEW}"]


@pytest.mark.asyncio
async def test_a_turn_file_that_goes_during_the_look_up_costs_no_other_chat(
    home, monkeypatch, runtime_fabric_on
):
    died = _gateway(home)
    await _send(died, OPEN)
    await _send(died, NEW)
    going = _turn_file(died, OPEN)
    real = os.scandir

    def _scandir(path="."):
        if Path(path) != going.parent:
            return real(path)
        with real(path) as entries:
            listed = _Listed(entries)
        going.unlink(missing_ok=True)
        return listed

    monkeypatch.setattr(os, "scandir", _scandir)

    assert set((await _next_start(home))._slots) == {NEW}


class _Listed(list):
    """What ``os.scandir`` answers, its entries read already."""

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "met",
    [PermissionError("the folder is not ours to read"), ValueError("nothing we know of")],
    ids=["refused", "unforeseen"],
)
async def test_a_folder_of_turn_files_that_cannot_be_read_costs_only_the_look_up(
    home, monkeypatch, caplog, runtime_fabric_on, met
):
    died = _gateway(home)
    await _send(died, OPEN)
    await _list_is_written(died)
    await _send(died, NEW)

    def _fails() -> None:
        raise met

    _folder_answers(monkeypatch, _turn_file(died, NEW).parent, _fails)

    assert set((await _next_start(home))._slots) == {OPEN}
    assert "Could not look for chats" in caplog.text


@pytest.mark.asyncio
async def test_a_folder_of_turn_files_that_gives_no_answer_holds_nobody(
    home, monkeypatch, runtime_fabric_on
):
    died = _gateway(home)
    await _send(died, OPEN)
    await _list_is_written(died)
    await _send(died, NEW)
    answer = threading.Event()
    held = functools.partial(answer.wait, default_timeout())
    _folder_answers(monkeypatch, _turn_file(died, NEW).parent, held)
    monkeypatch.setattr(history_patience, "SILENT_AFTER_S", 0)
    try:
        assert set((await _next_start(home))._slots) == {OPEN}
    finally:
        answer.set()


def _folder_answers(monkeypatch, folder: Path, first) -> None:
    """*first* runs before the entries of *folder* are listed."""
    real = os.scandir

    def _scandir(path="."):
        if Path(path) == folder:
            first()
        return real(path)

    monkeypatch.setattr(os, "scandir", _scandir)


# ── The setting that reopens recent chats ──


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_the_restore_sessions_setting_reopens_no_chat_off_the_record(
    home, fabric_off_and_on, mode
):
    died = _gateway(home)
    await _ended_chat(died, OPEN)
    await _ended_chat(died, NEW, mode=mode)

    state = await _next_start(home, restore_sessions=True)

    assert set(state._slots) == ({OPEN} if fabric_off_and_on else {OPEN, NEW})


@pytest.mark.asyncio
@pytest.mark.parametrize("kept_by", [{"pinned": True}, {"folder_id": "f1"}], ids=["pin", "folder"])
async def test_a_pin_or_a_folder_still_brings_a_chat_back(home, runtime_fabric_on, kept_by):
    """A pinned chat and one in a folder come back whatever the setting says."""
    died = _gateway(home)
    slot = await _ended_chat(died, NEW, mode="incognito")
    log = died.conversation_log
    await asyncio.to_thread(log.update_metadata, slot_history_key(slot), kept_by)

    assert set((await _next_start(home))._slots) == {NEW}


async def _ended_chat(state, name: str, *, mode: str = "persistent"):
    slot = await _send(state, name, mode=mode)
    slot.append("assistant", "done", "msg msg-a")
    await _clear_local_turn_marker(state, slot, slot._turn_in_flight_generation)
    return slot
