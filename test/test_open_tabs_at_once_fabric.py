"""The list of open tabs names a person's chat when its turn starts, not at the next flush.

``dashboard/open_tabs_fabric.py``, with the runtime fabric on. Here a gateway is a
``DashboardState`` on a data home, saved by the product's own code. It dies by being left alone:
the next one runs the start's own restore on what is on disk by then. No flush runs unless a
test calls it. ``test/integration/test_chat_back_after_kill_fabric.py`` kills a real one.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from concurrent.futures import Future, ThreadPoolExecutor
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

from kiro_crew import history_turn_state
from kiro_crew.dashboard import (
    boot_tabs,
    chat_runner,
    first_stage_chat,
    first_stage_list,
    owed_tabs,
)
from kiro_crew.dashboard.chat_runner import (
    _begin_local_turn_marker,
    _clear_local_turn_marker,
    _local_turn_generation_for,
    _retire_local_turn_marker,
)
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.server_runtime.maintenance import _kick_tab_index_warm
from kiro_crew.dashboard.slot_persistence import restore_inputs
from kiro_crew.dashboard.state import SlotOrigin, _persistence_for
from kiro_crew.testing.wait import await_until, finished

OPEN, NEW, WORKER = "chat-1-1700000001", "chat-2-1700000002", "chat-3-1700000003"


@pytest.fixture
def home(tmp_path, monkeypatch):
    on_home(tmp_path / "home", monkeypatch)
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr(owed_tabs, "RETRY_PAUSES_S", ())  # flake-ok: no pause, not a bound
    monkeypatch.setattr(chat_runner, "_TURN_OBSERVERS", [])
    no_search_after_the_restore(monkeypatch)
    return tmp_path / "home"


def _gateway(home: Path):
    """A gateway whose start is over and found no chat to bring back."""
    from kiro_crew.dashboard import open_tabs_fabric

    state = _make_state(home / "sessions")
    state.open_slots_restored = True
    open_tabs_fabric.bind(state)
    return state


async def _turn_starts(state, name: str, text: str = "hello", *, by: str = "", **how):
    """*text* is sent to chat *name*, a person's unless *how* or *by* says whose, and its turn
    starts as the runner starts it. Returns once the writes this asked for have ended."""
    slot = state.get_or_create_slot(name, **{"origin": SlotOrigin.USER, **how})
    slot._created_by = by
    row = slot.append("user", text, "msg msg-u")
    slot._turn_generation += 1
    await _begin_local_turn_marker(state, slot, _local_turn_generation_for(slot), row)
    await _writes_end(state)
    return slot


async def _writes_end(state) -> None:
    writes = [task for task in state._background_tasks if task.get_name() == "open-tabs-write"]
    await finished(asyncio.gather(*writes), "the writes of the list")


async def _flush(state) -> None:
    await asyncio.to_thread(state._persist_open_slots)


async def _next_start(home: Path):
    """The next gateway on *home*, once its restore is over."""
    state = _make_state(home / "sessions")
    state.begin_slot_list_rebuild()
    boot_tabs.kick(state)
    try:
        await restore(state)
    finally:
        await end_background_tasks(state)
    return state


def _cards(slot) -> list[dict]:
    kind = "gateway_restart_interruption"
    return [row for row in slot.messages if (row.get("meta") or {}).get("kind") == kind]


# ── A chat the person has just started ──


@pytest.mark.asyncio
async def test_a_new_chat_whose_turn_is_cut_is_back_with_its_card(home, fabric_off_and_on):
    died = _make_state(home / "sessions")
    died.open_slots_restored = True
    _kick_tab_index_warm(died)  # The start's own step. Off, it does nothing.
    await _turn_starts(died, OPEN)
    await _flush(died)
    await _turn_starts(died, NEW, "my first words")
    await end_background_tasks(died)

    state = await _next_start(home)

    if not fabric_off_and_on:
        assert registry_keys(home) == [OPEN] and set(state._slots) == {OPEN}
        return
    assert set(state._slots) == {OPEN, NEW}
    slot = state._slots[NEW]
    assert [row["content"] for row in slot.messages if row["role"] == "user"] == ["my first words"]
    assert slot.to_dict()["interrupted"] is True and len(_cards(slot)) == 1
    # Nothing runs by itself: the person decides, as for the chat the flush had listed.
    assert slot.task is None and not slot.running
    state.sessions.get_or_create.assert_not_called()


@pytest.mark.asyncio
async def test_a_new_chat_whose_first_answer_has_just_landed_is_back(home, runtime_fabric_on):
    died = _gateway(home)
    slot = await _turn_starts(died, NEW)
    slot.append("assistant", "done", "msg msg-a")
    await _clear_local_turn_marker(died, slot, slot._turn_in_flight_generation)

    back = (await _next_start(home))._slots[NEW]

    assert back.to_dict()["interrupted"] is False and _cards(back) == []


@pytest.mark.asyncio
async def test_the_first_session_list_of_the_next_start_has_it(home, runtime_fabric_on):
    """That list is answered before the gateway is up, and takes the same list's word."""
    await _turn_starts(_gateway(home), NEW)

    # No saved row tells of it. That is no "no session": the list comes from the transcripts.
    assert await asyncio.to_thread(first_stage_list.read) is None
    state = _make_state(home / "sessions")
    state.begin_slot_list_rebuild()
    boot_tabs.kick(state)
    try:
        found = await finished(first_stage_chat.list_from_transcripts(state), "the list")
    finally:
        await end_background_tasks(state)

    assert [row["key"] for row in json.loads(found.body)["rows"]] == [NEW]


@pytest.mark.asyncio
async def test_a_turn_does_not_wait_for_the_list(home, runtime_fabric_on):
    died = _gateway(home)
    slot = died.get_or_create_slot(NEW, origin=SlotOrigin.USER)
    with _persistence_for(died)._open_slots_lock:  # Somebody else writes it.
        await finished(_begin_local_turn_marker(died, slot, 1), "the start of the turn")
        assert not (home / "open_slots.json").exists()
    await _writes_end(died)

    assert registry_keys(home) == [NEW]


@pytest.mark.asyncio
async def test_a_turn_in_a_chat_the_list_names_asks_for_no_write(
    home, monkeypatch, runtime_fabric_on
):
    from kiro_crew.dashboard import open_tabs_fabric

    died, asked = _gateway(home), []
    await _turn_starts(died, NEW)
    monkeypatch.setattr(open_tabs_fabric, "_write_soon", asked.append)

    await _turn_starts(died, NEW, "and then")
    assert asked == []
    await _turn_starts(died, OPEN)
    assert asked == [died]


@pytest.mark.asyncio
async def test_a_turn_in_a_chat_that_is_not_among_the_tabs_asks_for_no_write(
    home, monkeypatch, runtime_fabric_on
):
    from kiro_crew.dashboard import open_tabs_fabric

    _gateway(home)
    asked = []
    monkeypatch.setattr(open_tabs_fabric, "_write_soon", asked.append)

    await _turn_starts(_make_state(home / "sessions"), NEW)  # It is another gateway's.

    assert asked == []


@pytest.mark.asyncio
async def test_a_later_gateway_in_the_process_takes_the_place_of_the_first(home, runtime_fabric_on):
    _gateway(home)
    later = _gateway(home)

    assert len(chat_runner._TURN_OBSERVERS) == 1  # Nothing keeps the first one's tabs.
    await _turn_starts(later, NEW)
    assert registry_keys(home) == [NEW]


# ── A chat that must stay away ──


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [False, True], ids=["turn-runs", "answer-being-saved"])
async def test_a_chat_closed_just_before_the_crash_stays_closed(
    home, monkeypatch, runtime_fabric_on, answered
):
    """Its line says closed only once its turn has ended and the chat is saved."""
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
    slot = await _turn_starts(died, NEW)
    assert registry_keys(home) == [NEW]
    if answered:
        slot.append("assistant", "done", "msg msg-a")
        _retire_local_turn_marker(slot, slot._turn_in_flight_generation)
    closing = asyncio.create_task(chat_handlers.close_slot(died, slot, NEW))
    try:
        await await_until(saving, what="the save that says closed")
        await _writes_end(died)
        at_the_crash = home.with_name("at-the-crash")
        shutil.copytree(home, at_the_crash)
    finally:
        go_on.set()
        await finished(closing, "the close")

    on_home(at_the_crash, monkeypatch)
    log = _make_state(at_the_crash / "sessions").conversation_log
    assert not log.get_metadata(slot_history_key(slot)).get("closed")
    assert (await _next_start(at_the_crash))._slots == {}


class _AtOnce(ThreadPoolExecutor):
    """Runs what it is given inside ``submit``: the earliest a thread could."""

    def submit(self, fn, /, *args, **kwargs):
        done: Future = Future()
        done.set_result(fn(*args, **kwargs))
        return done


@pytest.mark.asyncio
async def test_the_write_of_a_close_reads_the_tabs_after_the_chat_has_left(home, runtime_fabric_on):
    from kiro_crew.dashboard import open_tabs_fabric

    died = _gateway(home)
    slot = await _turn_starts(died, NEW)
    asyncio.get_running_loop().set_default_executor(_AtOnce())

    open_tabs_fabric.slot_closing(died, slot)  # As ``_close_slot``: the tab goes right after.
    del died._slots[NEW]
    await _writes_end(died)

    assert registry_keys(home) == []


@pytest.mark.asyncio
async def test_a_deleted_chat_stays_deleted(home, runtime_fabric_on):
    died = _gateway(home)
    await _turn_starts(died, NEW)
    transcript_path(died, NEW).unlink()
    assert registry_keys(home) == [NEW]

    assert (await _next_start(home))._slots == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_chat_off_the_record_is_never_listed(home, runtime_fabric_on, mode):
    died = _gateway(home)
    await _turn_starts(died, NEW, "not for the record", memory_mode=mode)
    await _turn_starts(died, OPEN)

    assert registry_keys(home) == [OPEN]
    assert set((await _next_start(home))._slots) == {OPEN}


@pytest.mark.asyncio
async def test_a_turn_an_earlier_gateway_left_behind_opens_nothing(home, runtime_fabric_on):
    """Only the list says what was open. The file a turn leaves does not, whatever its age."""
    await _turn_starts(_gateway(home), NEW)
    path = transcript_path(_gateway(home), NEW)
    assert history_turn_state.state_file(path.parent, path.stem).exists()
    (home / "open_slots.json").write_text('{"keys": []}', encoding="utf-8")
    await _turn_starts(_gateway(home), OPEN)

    assert set((await _next_start(home))._slots) == {OPEN}


@pytest.mark.asyncio
async def test_a_chat_made_for_one_request_is_never_listed(home, runtime_fabric_on):
    """It leaves the tabs with its answer, and nothing on disk says that it was no chat."""
    died = _gateway(home)
    await _turn_starts(died, "oai-chatcmpl-0a1b2c3d4e5f", origin="")
    assert not (home / "open_slots.json").exists()
    await _turn_starts(died, NEW)

    assert set((await _next_start(home))._slots) == {NEW}


# ── The tabs that are not the person's ──


@pytest.mark.asyncio
async def test_a_worker_joins_and_leaves_the_list_with_the_flush(home, runtime_fabric_on):
    """A start runs a listed worker that has open work by itself."""
    from kiro_crew.dashboard import open_tabs_fabric

    died = _gateway(home)
    await _turn_starts(died, WORKER, by=OPEN)
    assert not (home / "open_slots.json").exists()
    await _turn_starts(died, OPEN)
    assert registry_keys(home) == [OPEN]

    await _flush(died)
    assert set(registry_keys(home)) == {OPEN, WORKER}
    await _turn_starts(died, NEW)
    assert set(registry_keys(home)) == {OPEN, WORKER, NEW}

    open_tabs_fabric.slot_closing(died, died._slots.pop(WORKER))
    await _writes_end(died)
    assert set(registry_keys(home)) == {OPEN, WORKER, NEW}


@pytest.mark.asyncio
async def test_the_first_write_of_a_gateway_keeps_the_tabs_it_brought_back(home, runtime_fabric_on):
    from kiro_crew.dashboard import open_tabs_fabric

    died = _gateway(home)
    await _turn_starts(died, WORKER, by=OPEN)
    await _flush(died)
    state = await _next_start(home)
    open_tabs_fabric.bind(state)

    await _turn_starts(state, NEW)

    assert set(registry_keys(home)) == {WORKER, NEW}


# ── While a start still brings the tabs back ──


@pytest.mark.asyncio
async def test_a_write_during_the_restore_keeps_the_chats_still_to_come(
    home, monkeypatch, runtime_fabric_on
):
    from kiro_crew.dashboard import open_tabs_fabric

    await _turn_starts(_gateway(home), OPEN)
    second = _make_state(home / "sessions")
    second.begin_slot_list_rebuild()
    open_tabs_fabric.bind(second)
    async with HeldRestore(second, monkeypatch, at=OPEN) as held:
        await _turn_starts(second, NEW)
        await held.stop()

    assert set(registry_keys(home)) == {OPEN, NEW}
    assert set((await _next_start(home))._slots) == {OPEN, NEW}


@pytest.mark.asyncio
async def test_a_restore_that_ends_during_the_write_loses_no_chat(home, runtime_fabric_on):
    """Whether it still runs is asked before the tabs are read."""
    from kiro_crew.dashboard import open_tabs_fabric

    await _turn_starts(_gateway(home), OPEN)
    state = _make_state(home / "sessions")
    state.begin_slot_list_rebuild()

    class _Slots(dict):
        def items(self):
            read = list(super().items())
            state.restoring_open_slots, state.open_slots_restored = False, True
            return read

    state._slots = _Slots()
    await asyncio.to_thread(open_tabs_fabric._write, state)

    assert state.open_slots_restored and registry_keys(home) == [OPEN]


@pytest.mark.asyncio
async def test_a_list_that_cannot_be_read_just_now_is_left_as_it_is(
    home, monkeypatch, runtime_fabric_on
):
    died = _gateway(home)
    await _turn_starts(died, WORKER, by=OPEN)
    await _flush(died)

    locked = []

    def _busy(path):
        locked.append(_persistence_for(died)._open_slots_lock.locked())
        raise restore_inputs.OpenSlotsUnreadable(f"{path.name} is held")

    with monkeypatch.context() as held:
        held.setattr(restore_inputs, "open_slot_snapshot_in", _busy)
        await _turn_starts(died, NEW)
    assert registry_keys(home) == [WORKER]
    assert set(locked) == {True}  # Read and written in one go: no flush comes in between.

    await _flush(died)
    assert set(registry_keys(home)) == {WORKER, NEW}
