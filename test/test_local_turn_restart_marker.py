"""The durable "turn in flight" marker that survives a gateway force exit.

A turn cut by process death leaves ``user -> assistant(partial) -> tool rows``
and no error row, which the transcript heuristic (``is_turn_interrupted``)
reads as a finished answer. ``_run_chat`` saves the turn's opening row and stores
its generation beside the transcript (``history_turn_state``; a read finds it as
``turn_in_flight_generation`` in the metadata) before provider dispatch, and
removes it at teardown; every restore path converts a leftover value into the
existing interruption row.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_persistence import (
    _LOCAL_TURN_PROMPT_MAX_ATTACHMENTS,
    _LOCAL_TURN_PROMPT_MAX_BYTES,
    _LOCAL_TURN_PROMPT_MAX_FIELD_CHARS,
    _local_turn_prompt,
    _rehydrate_slot_from_history,
    _save_slot_to_history,
    restore_recent_sessions,
)
from kiro_crew.dashboard.chat_runner import (
    _begin_local_turn_marker,
    _clear_local_turn_marker,
    _local_turn_generation_for,
    _local_turn_opening_row,
    _retire_local_turn_marker,
    turn_rows_on_disk,
)
from kiro_crew.history import SLOT_OWNED_META_KEYS
from kiro_crew.testing.wait import async_wait_until, await_until

_RESTART_KIND = "gateway_restart_interruption"


async def _save_off_loop(state, slot) -> bool:
    """An ``async`` test's seeding save, run on a worker thread like the gateway's.

    A forced save ends in ``atomic_write.replace_with_retry``, whose Windows
    sharing-violation retry is skipped on the event-loop thread by design. Called
    straight from an ``async def`` body, one scanner handle on the fresh temp file
    fails the test's own setup with WinError 5; off the loop the bounded retry
    applies, as it does for the admission's own offloaded writes.
    """
    return await asyncio.to_thread(_save_slot_to_history, state, slot, force=True)


def _hold_saves(monkeypatch):
    """Make the next transcript save wait on its worker thread: ``(entered, release)``."""
    import threading

    from kiro_crew.dashboard import chat_persistence

    entered, release = threading.Event(), threading.Event()
    real = chat_persistence._save_slot_to_history

    def slow_save(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(chat_persistence, "_save_slot_to_history", slow_save)
    return entered, release


@pytest.fixture
def every_rename_contended_once(monkeypatch):
    """Windows rename semantics with each atomic rename refused on its first attempt.

    Every tmp-file-plus-rename writer stages a fresh temp name, so refusing the
    first attempt per source path contends every write exactly once: the window an
    indexer or AV scanner opens on a just-written file. A write that rides the
    retry lands; one made on the event-loop thread re-raises.
    """
    from kiro_crew import atomic_write, platform_compat

    real_replace = os.replace
    refused: set[str] = set()

    class _AsOnWindows:
        IS_WINDOWS = True

        def __getattr__(self, name):
            return getattr(platform_compat, name)

    def _replace(src, dst):
        if str(src) not in refused:
            refused.add(str(src))
            raise PermissionError(errno.EACCES, "sharing violation", str(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(atomic_write, "platform_compat", _AsOnWindows())
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(atomic_write.os, "replace", _replace)
    return refused


def _restart_rows(messages: list[dict]) -> list[dict]:
    return [m for m in messages if (m.get("meta") or {}).get("kind") == _RESTART_KIND]


def _provider_mock() -> AsyncMock:
    # Same shape as dashboard_chat_helpers._provider_mock: the telemetry accessors
    # the runner reads after a turn are SYNCHRONOUS on the real provider, so they
    # are pinned as MagicMock or each call hands back a never-awaited coroutine.
    client = AsyncMock()
    client.context_usage_pct = MagicMock(return_value=10.0)
    client.context_window_tokens = MagicMock(return_value=0)
    client.context_used_tokens = MagicMock(return_value=0)
    client.mcp_session_report = MagicMock(return_value=None)
    client.available_models = MagicMock(return_value=[])
    client.client.pop_pending_oauth_requests = MagicMock(return_value=[])
    return client


def _client_streaming(events: list) -> AsyncMock:
    client = _provider_mock()

    async def _stream(msg):
        for ev in events:
            yield ev

    client.stream = _stream
    client.stream_command = _stream
    return client


def _state_for_run_chat(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.context_builder = None
    state.consolidator = MagicMock()
    state._hook_store = None
    state._yolo = False
    return state


# ── marker lifecycle ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_marker_is_durable_before_dispatch_and_omitted_after_clear(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "do something long", "msg msg-u")
    slot._turn_generation = 7

    generation = _local_turn_generation_for(slot)
    await _begin_local_turn_marker(state, slot, generation)

    assert generation == 7
    assert slot._turn_in_flight_generation == 7
    assert state.conversation_log is not None
    assert state.conversation_log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 7

    slot.append("assistant", "done", "msg msg-a")
    await _clear_local_turn_marker(state, slot, generation)

    assert slot._turn_in_flight_generation == 0
    assert "turn_in_flight_generation" not in state.conversation_log.get_metadata(
        "dashboard:chat-1"
    )


def test_marker_key_is_slot_owned():
    # Omission on the teardown save IS the durable clear. An unowned key would be
    # carried forward by carry_unowned_metadata and flag every later restart.
    assert "turn_in_flight_generation" in SLOT_OWNED_META_KEYS


def test_retire_is_generation_checked_so_a_successor_keeps_its_marker():
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot._turn_in_flight_generation = 9
    # A stale predecessor's clear must not erase the generation a successor wrote.
    assert _retire_local_turn_marker(slot, 8) is False
    assert slot._turn_in_flight_generation == 9
    assert _retire_local_turn_marker(slot, 0) is False
    assert _retire_local_turn_marker(slot, 9) is True
    assert slot._turn_in_flight_generation == 0
    assert _retire_local_turn_marker(slot, 9) is False


@pytest.mark.asyncio
async def test_admission_appends_the_opener_and_leaves_every_saved_byte(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    assert await _save_off_loop(state, slot)
    opener = slot.append("user", "second", "msg msg-u")
    assert state.conversation_log is not None
    path = state.conversation_log._path("dashboard:chat-1")
    before = path.read_bytes()

    await _begin_local_turn_marker(state, slot, 4, opener)

    after = path.read_bytes()
    assert after.startswith(before)
    added = after[len(before) :].decode().splitlines()
    assert [json.loads(row)["content"] for row in added] == ["second"]
    assert state.conversation_log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 4
    # What the prompt builder reads off disk leaves the opener out.
    assert turn_rows_on_disk(slot) == 1


@pytest.mark.asyncio
async def test_admission_creates_the_transcript_for_a_newborn_slot(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first ever", "msg msg-u")
    assert state.conversation_log is not None
    assert state.conversation_log.get_metadata("dashboard:chat-1") == {}

    await _begin_local_turn_marker(state, slot, 1)

    # No line to merge into, so the full save is the one writer that can make
    # the marker durable; it carries the user row along.
    assert state.conversation_log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 1
    assert [m["role"] for m in state.conversation_log.read_messages("dashboard:chat-1")] == ["user"]


def _replace_slot_under_same_key(state, old_slot):
    """Mimic a tab close + same-key reopen that resumes the same transcript."""
    from kiro_crew.dashboard.state import _ChatSlot

    replacement = _ChatSlot(old_slot.key)
    replacement._tab_id = old_slot._tab_id
    state._slots[old_slot.key] = replacement
    return replacement


@pytest.mark.asyncio
async def test_admission_merge_refuses_once_a_replacement_owns_the_key(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    assert await _save_off_loop(state, slot)
    replacement = _replace_slot_under_same_key(state, slot)
    replacement.append("user", "the replacement's turn", "msg msg-u")
    assert await _save_off_loop(state, replacement)
    assert state.conversation_log is not None
    before = state.conversation_log.read_messages("dashboard:chat-1")

    # The cancelled predecessor's admission lands after the replacement took the key.
    await _begin_local_turn_marker(state, slot, 3)

    meta = state.conversation_log.get_metadata("dashboard:chat-1")
    assert "turn_in_flight_generation" not in meta
    assert state.conversation_log.read_messages("dashboard:chat-1") == before
    # In memory the stale object still carries its value; nothing reads it again.
    assert slot._turn_in_flight_generation == 3


@pytest.mark.asyncio
async def test_admission_merge_refuses_once_the_slot_is_closing(tmp_path):
    # The close raises its fence before it waits on the guarded writes; a merge
    # dispatched after the fence has nothing left to order against it.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    assert await _save_off_loop(state, slot)
    assert state.conversation_log is not None
    before = dict(state.conversation_log.get_metadata("dashboard:chat-1"))
    slot.append("user", "second", "msg msg-u")
    slot.begin_close()

    await _begin_local_turn_marker(state, slot, 3)

    assert state.conversation_log.get_metadata("dashboard:chat-1") == before
    assert slot._dirty is True


@pytest.mark.asyncio
async def test_admission_save_is_a_guarded_history_write(tmp_path, monkeypatch):
    # The save's future is in the registry a close waits on while the worker
    # runs, and leaves it when the worker returns; the retraction therefore
    # orders itself after the write instead of racing it.
    from kiro_crew.dashboard.chat_handlers import _pending_guarded_history_writes

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    assert await _save_off_loop(state, slot)
    slot.append("user", "second", "msg msg-u")
    assert state.conversation_log is not None
    log = state.conversation_log
    seen: list[set] = []
    entered, release = _hold_saves(monkeypatch)
    task = asyncio.ensure_future(_begin_local_turn_marker(state, slot, 3))
    await asyncio.get_running_loop().run_in_executor(None, entered.wait, 5)
    seen.append(_pending_guarded_history_writes(slot))
    release.set()
    await task

    assert len(seen[0]) == 1
    assert _pending_guarded_history_writes(slot) == set()
    assert log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 3


@pytest.mark.asyncio
async def test_newborn_forced_save_refuses_once_a_replacement_owns_the_key(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "predecessor's first row", "msg msg-u")
    replacement = _replace_slot_under_same_key(state, slot)
    replacement.append("user", "the replacement's turn", "msg msg-u")
    assert await _save_off_loop(state, replacement)
    assert state.conversation_log is not None

    # The save must not rebuild the replacement's file from the stale object's rows.
    await _begin_local_turn_marker(state, slot, 2)

    rows = state.conversation_log.read_messages("dashboard:chat-1")
    assert [m["content"] for m in rows] == ["the replacement's turn"]
    assert "turn_in_flight_generation" not in state.conversation_log.get_metadata(
        "dashboard:chat-1"
    )


@pytest.mark.asyncio
async def test_teardown_clear_refuses_to_overwrite_a_replacement_slot(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    await _begin_local_turn_marker(state, slot, 5)
    replacement = _replace_slot_under_same_key(state, slot)
    replacement.append("user", "first", "msg msg-u")
    replacement.append("assistant", "partial from the replacement", "msg msg-a")
    replacement.append("tool", "tool output", "msg msg-tool")
    await _begin_local_turn_marker(state, replacement, 1)
    assert state.conversation_log is not None
    before = state.conversation_log.read_messages("dashboard:chat-1")
    assert state.conversation_log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 1

    # The old runner's finally fires after close_slot's 2 s grace has admitted a
    # same-key replacement whose own turn is in flight. An unfenced forced save
    # from the stale object would republish ITS slot-owned metadata (no marker)
    # over the replacement's line and erase the replacement's in-flight marker.
    await _clear_local_turn_marker(state, slot, 5)

    assert state.conversation_log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 1
    assert state.conversation_log.read_messages("dashboard:chat-1") == before
    assert slot._turn_in_flight_generation == 0


@pytest.mark.asyncio
async def test_a_cancelled_admission_write_lands_before_the_cancel_propagates(
    tmp_path, monkeypatch
):
    """A tab close while the admission save is on its thread must not let that
    write land AFTER the teardown clear: the admission waits for the job, and the
    message that opened the turn is in the transcript once."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    assert await _save_off_loop(state, slot)
    assert state.conversation_log is not None
    log = state.conversation_log
    slot.append("user", "second", "msg msg-u")
    entered, release = _hold_saves(monkeypatch)
    task = asyncio.ensure_future(_begin_local_turn_marker(state, slot, 6))
    await asyncio.to_thread(entered.wait, 10)
    task.cancel()
    # The cancellation is delivered only once the write has landed.
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the cancelled admission finishing its write")
    assert log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 6
    # And a clear issued afterwards is ordered after it, so nothing resurrects it.
    await _clear_local_turn_marker(state, slot, 6)
    assert "turn_in_flight_generation" not in log.get_metadata("dashboard:chat-1")
    assert [m["content"] for m in log.read_messages("dashboard:chat-1")] == ["first", "second"]


@pytest.mark.asyncio
async def test_repeated_cancellation_still_waits_for_the_admission_write(tmp_path, monkeypatch):
    """A graceful shutdown escalating after its timeout cancels the runner more
    than once. The second cancel must not abandon the thread job either: a write
    left running would land after the teardown clear and restore a stale marker."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    assert await _save_off_loop(state, slot)
    assert state.conversation_log is not None
    log = state.conversation_log
    entered, release = _hold_saves(monkeypatch)
    task = asyncio.ensure_future(_begin_local_turn_marker(state, slot, 7))
    await asyncio.to_thread(entered.wait, 10)
    for _ in range(3):
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done(), "a cancel delivered mid-write must not end the admission"
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await await_until(task, what="the thrice-cancelled admission finishing its write")
    assert log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 7
    await _clear_local_turn_marker(state, slot, 7)
    assert "turn_in_flight_generation" not in log.get_metadata("dashboard:chat-1")


@pytest.mark.asyncio
async def test_a_failed_state_write_keeps_the_opener_and_never_refuses_the_turn(
    tmp_path, monkeypatch
):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    assert await _save_off_loop(state, slot)
    slot.append("user", "second", "msg msg-u")
    slot._dirty = False
    log = state.conversation_log
    assert log is not None
    with monkeypatch.context() as patched:
        patched.setattr(
            "kiro_crew.history_turn_state.atomic_write",
            MagicMock(side_effect=OSError("disk unavailable")),
        )
        await _begin_local_turn_marker(state, slot, 5)

    assert slot._turn_in_flight_generation == 5
    assert "turn_in_flight_generation" not in log.get_metadata("dashboard:chat-1")
    assert [m["content"] for m in log.read_messages("dashboard:chat-1")] == ["first", "second"]
    # The rows are saved, so nothing is owed: a folder that can never be written must
    # not make every periodic save write this chat again. The next save stores it.
    assert slot._dirty is False
    assert await _save_off_loop(state, slot)
    assert log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 5


@pytest.mark.asyncio
async def test_a_failed_marker_save_never_refuses_the_turn(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "do something", "msg msg-u")
    slot._turn_generation = 3
    slot._dirty = False
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_persistence._save_slot_to_history",
        MagicMock(side_effect=OSError("disk unavailable")),
    )

    generation = _local_turn_generation_for(slot)
    await _begin_local_turn_marker(state, slot, generation)

    # The marker is a recovery hint, not the user's words: it stays in memory
    # for the periodic flush and the turn goes ahead.
    assert generation == 3
    assert slot._turn_in_flight_generation == 3
    assert slot._dirty is True


@pytest.mark.asyncio
async def test_a_reader_holding_past_the_budget_defers_the_marker_to_the_next_save(
    tmp_path, monkeypatch, caplog
):
    """A Windows reader that outlasts the rename budget defers the marker, and says so.

    A reader of the state file cannot hold up the opener, which is appended to the
    transcript. The turn goes ahead, a warning names what was not stored, and once
    the reader has closed the next save writes the generation.
    """
    import logging

    from windows_sim import replace_sharing_violation

    from kiro_crew import atomic_write, platform_compat
    from kiro_crew.testing.clock import ManualClock

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("assistant", "earlier answer", "msg msg-a")
    assert await _save_off_loop(state, slot)
    slot.append("user", "the prompt that opens this turn", "msg msg-u")
    slot._turn_generation = 6
    slot._dirty = False
    log = state.conversation_log
    assert log is not None
    transcript = log._path("dashboard:chat-1")

    class _AsOnWindows:
        IS_WINDOWS = True

        def __getattr__(self, name):
            return getattr(platform_compat, name)

    monkeypatch.setattr(atomic_write, "platform_compat", _AsOnWindows())
    # The budget's sleeps advance a virtual clock, so the 3 s hold costs no wall time.
    ManualClock(monotonic_start=0.0).install(monkeypatch, atomic_write)

    generation = _local_turn_generation_for(slot)
    with caplog.at_level(logging.WARNING):
        with replace_sharing_violation(match=f"{transcript.stem}.json", times=10_000):
            await _begin_local_turn_marker(state, slot, generation)

    assert slot._turn_in_flight_generation == 6
    assert slot._dirty is False
    assert "turn_in_flight_generation" not in log.get_metadata("dashboard:chat-1")
    messages = [r.getMessage() for r in caplog.records]
    assert any("Could not store the turn state of" in m for m in messages), messages
    rows = [m["content"] for m in log.read_messages("dashboard:chat-1")]
    assert rows == ["earlier answer", "the prompt that opens this turn"]

    # The reader has closed: the next save lands what admission could not.
    assert await _save_off_loop(state, slot)

    meta = log.get_metadata("dashboard:chat-1")
    assert meta["turn_in_flight_generation"] == 6
    assert [m["content"] for m in log.read_messages("dashboard:chat-1")] == rows


def test_generation_is_bound_before_the_marker_save_is_awaited():
    from kiro_crew.dashboard.state import _ChatSlot

    # A cancellation inside the admission save must still leave the finally a
    # generation to retire, so the generation is a plain read, not the save's
    # return value.
    slot = _ChatSlot("chat-1")
    slot._turn_generation = 0
    assert _local_turn_generation_for(slot) == 1
    slot._turn_generation = 12
    assert _local_turn_generation_for(slot) == 12


@pytest.mark.asyncio
async def test_a_cancel_inside_the_admission_save_still_clears_the_marker(tmp_path, monkeypatch):
    """Tab close while the marker save is in flight: the save commits after the
    cancel, and teardown must still retire the marker it wrote."""
    import asyncio

    from kiro_crew.dashboard.chat import _run_chat

    state = _state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("cancel-in-admission")
    slot.append("user", "hello", "msg msg-u")
    real_begin = __import__(
        "kiro_crew.dashboard.chat_runner", fromlist=["x"]
    )._begin_local_turn_marker

    async def cancelling_begin(st, sl, generation, opener=None):
        await real_begin(st, sl, generation, opener)
        raise asyncio.CancelledError()

    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._begin_local_turn_marker", cancelling_begin
    )

    # _run_chat absorbs the cancellation (_on_cancelled in chat_turn/turn_failures.py, its
    # except arm, persists the partial reply) and reaches its finally, which owns the clear.
    await _run_chat(state, slot, "hello")

    assert slot._turn_in_flight_generation == 0
    assert state.conversation_log is not None
    assert "turn_in_flight_generation" not in state.conversation_log.get_metadata(
        "dashboard:cancel-in-admission"
    )


@pytest.mark.asyncio
async def test_clear_for_another_generation_writes_nothing(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._turn_in_flight_generation = 5
    save = AsyncMock(return_value=True)
    monkeypatch.setattr("kiro_crew.dashboard.chat_runner.save_slot_off_loop", save)

    await _clear_local_turn_marker(state, slot, 4)

    save.assert_not_awaited()
    assert slot._turn_in_flight_generation == 5


def test_empty_window_forced_save_clears_an_earlier_releases_marker(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "hello", "msg msg-u")
    assert _save_slot_to_history(state, slot, force=True)
    assert state.conversation_log is not None

    # An earlier release kept the marker on the line. The merge writer cannot delete
    # a key, so it writes zero.
    state.conversation_log.update_metadata("dashboard:chat-1", {"turn_in_flight_generation": 6})
    slot.messages.clear()
    assert _save_slot_to_history(state, slot, force=True)
    assert state.conversation_log.get_metadata("dashboard:chat-1")["turn_in_flight_generation"] == 0


# ── restore reconciliation ─────────────────────────────────────────────────


def test_partial_assistant_and_finished_tools_are_flagged_after_restart(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "I am inspecting it now", "msg msg-a")
    slot.append("tool", "read complete", "tool", meta={"done": True})
    slot._turn_in_flight_generation = 11
    assert _save_slot_to_history(state, slot, force=True)
    # RED on main: this tail reads as a finished answer.
    del state._slots["chat-1"]

    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert restored.to_dict()["interrupted"] is True
    assert restored.messages[-1]["role"] == "error"
    assert restored.messages[-1]["meta"]["kind"] == _RESTART_KIND
    assert restored._turn_in_flight_generation == 0
    assert restored._dirty is True
    # Appended past the window boundary, so the next save writes it rather than
    # counting it as already on disk.
    assert restored._disk_window_len == len(restored.messages) - 1


@pytest.mark.parametrize(
    ("rows", "output"),
    [
        ([("assistant", "I am inspecting it now")], True),
        ([("tool", "read complete")], True),
        ([], False),
        ([("notice", "retrying")], False),
        ([("assistant", "Compacted", {"kind": "compaction"})], False),
        ([("tool", "read complete"), ("inject", "a note")], True),
    ],
)
def test_the_restart_row_points_at_output_only_when_there_is_some(tmp_path, rows, output):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "hello", "msg msg-u")
    slot.append("assistant", "an earlier answer", "msg msg-a")
    slot.append("user", "inspect the page", "msg msg-u")
    for role, content, *meta in rows:
        slot.append(role, content, "msg msg-a", meta=meta[0] if meta else None)
    slot._turn_in_flight_generation = 11
    assert _save_slot_to_history(state, slot, force=True)
    del state._slots["chat-1"]

    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    (row,) = _restart_rows(restored.messages)
    assert ("Review the partial output above" in row["content"]) is output
    assert row["content"].lower().endswith("resume to continue.")
    assert row["meta"].get("notice_args") == (None if output else {"partial": 0})


def test_reconciliation_is_idempotent_once_the_row_is_saved(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "partial result", "msg msg-a")
    slot._turn_in_flight_generation = 12
    assert _save_slot_to_history(state, slot, force=True)

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")
    assert restored is not None
    assert _save_slot_to_history(state, restored, force=True)
    assert state.conversation_log is not None
    assert "turn_in_flight_generation" not in state.conversation_log.get_metadata(
        "dashboard:chat-1"
    )

    del state._slots["chat-1"]
    restored_again = _rehydrate_slot_from_history(state, "chat-1")
    assert restored_again is not None
    assert len(_restart_rows(restored_again.messages)) == 1
    assert restored_again._turn_in_flight_generation == 0


def test_a_second_restart_before_the_save_does_not_duplicate_the_row(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "partial result", "msg msg-a")
    slot._turn_in_flight_generation = 12
    assert _save_slot_to_history(state, slot, force=True)

    # Two restores from the same unchanged bytes: the decision re-runs and the
    # row is appended once per process, never accumulated on disk.
    for _ in range(2):
        del state._slots["chat-1"]
        restored = _rehydrate_slot_from_history(state, "chat-1")
        assert restored is not None
        assert len(_restart_rows(restored.messages)) == 1


def test_a_turn_cut_after_a_tool_call_tells_the_person(tmp_path):
    """A restart that cut a turn after its tool call, before any reply, left
    ``user -> tool``: the classifier read it as interrupted, so no row was
    added, and the person saw no reply and no error."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "run the long operation", "msg msg-u")
    slot.append("tool", "trigger-long-running-operation", "tool", meta={"done": False})
    slot._turn_in_flight_generation = 21
    assert _save_slot_to_history(state, slot, force=True)

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert restored.to_dict()["interrupted"] is True
    assert len(_restart_rows(restored.messages)) == 1
    assert restored.messages[-1]["meta"]["kind"] == _RESTART_KIND


def test_existing_interruption_evidence_does_not_gain_a_duplicate_error(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "partial result", "msg msg-a")
    slot.append("error", "backend stopped", "msg msg-err")
    slot._turn_in_flight_generation = 13
    assert _save_slot_to_history(state, slot, force=True)

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert restored.to_dict()["interrupted"] is True
    assert [m["role"] for m in restored.messages].count("error") == 1
    assert restored._turn_in_flight_generation == 0
    assert restored._dirty is True


def test_deliberate_stop_clears_a_stale_marker_without_flagging_interruption(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "inspect the page", "msg msg-u")
    slot.append("system", "Stopped", json.dumps({"kind": "stop_event"}))
    slot._turn_in_flight_generation = 14
    assert _save_slot_to_history(state, slot, force=True)

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert restored.to_dict()["interrupted"] is False
    assert _restart_rows(restored.messages) == []
    assert restored._turn_in_flight_generation == 0
    assert restored._dirty is True


def test_a_stop_card_behind_tool_rows_still_counts_as_deliberate(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "working", "msg msg-a")
    slot.append("system", "Stopped", json.dumps({"kind": "stop_event"}))
    slot.append("tool", "late tool row", "tool", meta={"done": True})
    slot._turn_in_flight_generation = 14
    assert _save_slot_to_history(state, slot, force=True)

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert _restart_rows(restored.messages) == []
    assert restored.to_dict()["interrupted"] is False


@pytest.mark.parametrize("malformed", [True, "11", -3, 0, 2.5, None])
def test_malformed_marker_values_are_ignored(tmp_path, malformed):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "hello", "msg msg-u")
    slot.append("assistant", "complete", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    assert state.conversation_log is not None
    state.conversation_log.update_metadata(
        "dashboard:chat-1", {"turn_in_flight_generation": malformed}
    )

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert restored.to_dict()["interrupted"] is False
    assert _restart_rows(restored.messages) == []
    # No marker means nothing to clear: the window is not dirtied for nothing.
    assert restored._dirty is False


def test_recent_session_restore_also_reconciles_the_marker(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "partial result", "msg msg-a")
    slot._turn_in_flight_generation = 15
    assert _save_slot_to_history(state, slot, force=True)
    del state._slots["chat-1"]

    assert restore_recent_sessions(state, window_minutes=30) == 1

    restored = state.get_slot("chat-1")
    assert restored is not None
    assert restored.to_dict()["interrupted"] is True
    assert restored.messages[-1]["meta"]["kind"] == _RESTART_KIND
    assert restored._turn_in_flight_generation == 0


def test_local_marker_and_relay_marker_together_append_one_row(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "partial result", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    assert state.conversation_log is not None
    # Inconsistent metadata claiming both kinds of execution: one row, not two.
    state.conversation_log.update_metadata(
        "dashboard:chat-1",
        {
            "turn_in_flight_generation": 4,
            "executor": "remote",
            "instance_id": "peer-1",
            "remote_slot": "chat-9",
            "relay_in_flight": True,
        },
    )

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert [m["role"] for m in restored.messages].count("error") == 1
    assert restored.messages[-1]["meta"]["kind"] == _RESTART_KIND


# ── _run_chat wiring ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_landed_turn_leaves_no_marker_on_disk(tmp_path, monkeypatch):
    from kiro_crew.acp.types import STOP_REASON_END_TURN
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    state = _state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("landed")
    # The send handler appends the user row before dispatch; mirror it so the
    # slot has a window (an empty newborn has no metadata line to carry a key).
    slot.append("user", "hello", "msg msg-u")
    client = _client_streaming(
        [
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="the answer"),
            LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))

    await _run_chat(state, slot, "hello")

    assert slot._turn_in_flight_generation == 0
    assert state.conversation_log is not None
    assert "turn_in_flight_generation" not in state.conversation_log.get_metadata(
        "dashboard:landed"
    )
    # And a restart afterwards reads a finished answer, not an interruption.
    del state._slots["landed"]
    restored = _rehydrate_slot_from_history(state, "landed")
    assert restored is not None
    assert restored.to_dict()["interrupted"] is False


@pytest.mark.asyncio
async def test_a_cancelled_turn_clears_its_marker_while_the_process_lives(tmp_path, monkeypatch):
    from kiro_crew.acp.types import STOP_REASON_CANCELLED
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    state = _state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("cancelled")
    # The send handler appends the user row before dispatch; mirror it so the
    # slot has a window (an empty newborn has no metadata line to carry a key).
    slot.append("user", "hello", "msg msg-u")
    client = _client_streaming(
        [
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial"),
            LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED),
        ]
    )
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))

    await _run_chat(state, slot, "hello")

    # The process did not die, so whatever ended the turn is already in the
    # transcript; the marker must not flag a later clean restart.
    assert slot._turn_in_flight_generation == 0
    assert state.conversation_log is not None
    assert "turn_in_flight_generation" not in state.conversation_log.get_metadata(
        "dashboard:cancelled"
    )


@pytest.mark.asyncio
async def test_shutdown_preserves_the_marker_of_an_unlanded_turn(tmp_path, monkeypatch):
    from kiro_crew import shutdown_event
    from kiro_crew.acp.types import STOP_REASON_CANCELLED
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    state = _state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("shutdown-cancelled")
    # The send handler appends the user row before dispatch; mirror it so the
    # slot has a window (an empty newborn has no metadata line to carry a key).
    slot.append("user", "hello", "msg msg-u")
    client = _client_streaming(
        [
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial"),
            LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED),
        ]
    )
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    shutdown_event.set()
    try:
        await _run_chat(state, slot, "hello")
    finally:
        shutdown_event.clear()

    assert slot._turn_in_flight_generation > 0
    assert state.conversation_log is not None
    meta = state.conversation_log.get_metadata("dashboard:shutdown-cancelled")
    assert meta["turn_in_flight_generation"] == slot._turn_in_flight_generation
    # The next process converts it into the interruption row.
    del state._slots["shutdown-cancelled"]
    restored = _rehydrate_slot_from_history(state, "shutdown-cancelled")
    assert restored is not None
    assert restored.to_dict()["interrupted"] is True


@pytest.mark.asyncio
async def test_a_turn_that_lands_during_shutdown_still_clears(tmp_path, monkeypatch):
    from kiro_crew import shutdown_event
    from kiro_crew.acp.types import STOP_REASON_END_TURN
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    state = _state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("shutdown-landed")
    # The send handler appends the user row before dispatch; mirror it so the
    # slot has a window (an empty newborn has no metadata line to carry a key).
    slot.append("user", "hello", "msg msg-u")
    client = _client_streaming(
        [
            LLMEvent(kind=EVENT_TEXT_CHUNK, text="the answer"),
            LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    shutdown_event.set()
    try:
        await _run_chat(state, slot, "hello")
    finally:
        shutdown_event.clear()

    assert slot._turn_in_flight_generation == 0
    assert state.conversation_log is not None
    assert "turn_in_flight_generation" not in state.conversation_log.get_metadata(
        "dashboard:shutdown-landed"
    )


@pytest.mark.asyncio
async def test_the_marker_is_on_disk_before_the_provider_streams(tmp_path, monkeypatch):
    from kiro_crew.acp.types import STOP_REASON_END_TURN
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    state = _state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("ordered")
    # The send handler appends the user row before dispatch; mirror it so the
    # slot has a window (an empty newborn has no metadata line to carry a key).
    slot.append("user", "hello", "msg msg-u")
    seen: list[object] = []
    client = _provider_mock()

    async def _stream(msg):
        assert state.conversation_log is not None
        seen.append(
            state.conversation_log.get_metadata("dashboard:ordered").get(
                "turn_in_flight_generation"
            )
        )
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    client.stream = _stream
    client.stream_command = _stream
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))

    await _run_chat(state, slot, "hello")

    # A force exit at any point of the stream would have left this value behind.
    assert seen and type(seen[0]) is int and seen[0] > 0


# ── the opening row is saved with the marker ────────────────────────────────
#
# A restore that judges the tail without the opening row reads the PREVIOUS turn's
# ending (a Stop card, a finished answer) instead of the lost prompt. The admission
# therefore saves the row itself. An earlier release put a copy of it on the
# metadata line instead, and every restore path still puts such a copy back.


@pytest.mark.asyncio
async def test_admission_saves_the_opening_row_and_keeps_its_copy_in_memory(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("assistant", "earlier answer", "msg msg-a")
    assert await _save_off_loop(state, slot)
    user_row = slot.append("user", "the prompt that opens this turn", "msg msg-u")
    slot._turn_generation = 3

    await _begin_local_turn_marker(state, slot, _local_turn_generation_for(slot))

    log = state.conversation_log
    assert log is not None
    meta = log.get_metadata("dashboard:chat-1")
    assert meta["turn_in_flight_anchor"]["mid"] == user_row["meta"]["mid"]
    assert "turn_in_flight_prompt" not in meta
    assert log.read_messages("dashboard:chat-1")[-1]["meta"]["mid"] == user_row["meta"]["mid"]
    assert slot._turn_in_flight_prompt == {
        "role": "user",
        "content": "the prompt that opens this turn",
        "ts": user_row["ts"],
        "meta": {"mid": user_row["meta"]["mid"]},
    }

    slot.append("assistant", "done", "msg msg-a")
    await _clear_local_turn_marker(state, slot, 3)

    assert slot._turn_in_flight_prompt is None
    assert "turn_in_flight_anchor" not in log.get_metadata("dashboard:chat-1")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "opener",
    ["x" * 66_000, "\u4e2d" * 11_000, "x" * 1_000],
    ids=["ascii-66k", "cjk-11k", "ascii-1k"],
)
async def test_a_long_opener_never_makes_the_line_too_long_for_the_header_readers(tmp_path, opener):
    from kiro_crew.pinned_memory import HEADER_MAX_BYTES

    # Past the bounded readers' 64 KiB the whole chat reads as unreadable to
    # export, pins and /note.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("assistant", "earlier answer", "msg msg-a")
    assert await _save_off_loop(state, slot)
    slot.append("user", opener, "msg msg-u")
    slot._turn_generation = 3
    assert state.conversation_log is not None
    path = state.conversation_log._path("dashboard:chat-1")

    await _begin_local_turn_marker(state, slot, _local_turn_generation_for(slot))

    assert slot._turn_in_flight_prompt["content"] == opener
    for _ in range(2):  # the admission save, then another save mid-turn
        meta = state.conversation_log.get_metadata("dashboard:chat-1")
        assert meta["turn_in_flight_generation"] == 3
        assert state.conversation_log.read_messages("dashboard:chat-1")[-1]["content"] == opener
        with path.open("rb") as fh:
            assert len(fh.readline()) <= HEADER_MAX_BYTES
        assert await _save_off_loop(state, slot)


def test_prompt_copy_key_is_slot_owned():
    assert "turn_in_flight_prompt" in SLOT_OWNED_META_KEYS


def test_retire_clears_the_prompt_copy_with_the_generation():
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot._turn_in_flight_generation = 9
    slot._turn_in_flight_prompt = {"role": "user", "content": "x"}
    assert _retire_local_turn_marker(slot, 8) is False
    assert slot._turn_in_flight_prompt is not None
    assert _retire_local_turn_marker(slot, 9) is True
    assert slot._turn_in_flight_prompt is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("meta", "prior", "timed"),
    [
        pytest.param({}, False, True, id="direct"),
        pytest.param({"human": True}, True, True, id="human"),
        pytest.param({"turnProvenanceRestored": True}, True, True, id="restored-composer"),
        pytest.param(
            {"turnProvenanceRestored": True, "relay": {"senderKey": "other"}},
            True,
            True,
            id="restored-other-relay",
        ),
        pytest.param(
            {"turnProvenanceRestored": True, "relay": {"senderKey": "bot"}},
            False,
            False,
            id="restored-matching-relay",
        ),
        pytest.param({"delayed_delivery": True}, False, False, id="delayed"),
        pytest.param(
            {"send_origin_slot": {"slot": "bot", "tab": "bot-tab"}},
            False,
            False,
            id="queue-address",
        ),
        pytest.param({"exclude_from_recap": True}, True, True, id="already-excluded"),
        pytest.param({"exclude_from_recap": 1}, False, True, id="not-boolean-true"),
    ],
)
async def test_recovered_opener_keeps_the_live_recaps_task_and_time(tmp_path, meta, prior, timed):
    from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async
    from kiro_crew.dashboard.handlers.crew_worker_recap import _last_task
    from kiro_crew.dashboard.session_control import _SEND_PROVENANCE

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("worker")
    header = _SEND_PROVENANCE.format(caller="bot", via="session_send")
    prior_ts, opener_ts = "2026-11-05T09:00:00Z", "2026-11-05T10:05:00Z"
    slot.append("user", header + "Prior assignment", ts=prior_ts)
    assert await _save_off_loop(state, slot)
    opener = slot.append("user", header + "Count the cards.", ts=opener_ts, meta=meta)
    expected = (
        ("Prior assignment", prior_ts)
        if prior
        else ("Count the cards.", opener_ts if timed else "")
    )
    assert _last_task(slot.messages, {"bot", "other"}) == expected
    await _begin_local_turn_marker(state, slot, 7, opener)
    log = state.conversation_log
    assert log is not None
    key = "dashboard:worker"
    rows = await asyncio.to_thread(log.read_messages, key)
    assert [row["content"] for row in rows] == [
        header + "Prior assignment",
        header + "Count the cards.",
    ]
    reopened = await rehydrate_slot_from_history_async(_make_state(tmp_path), "worker")
    assert reopened is not None
    assert _last_task(reopened.messages, {"bot", "other"}) == expected
    # The copy keeps only the display verdicts, never the inputs that established them.
    kept = slot._turn_in_flight_prompt["meta"]
    assert kept["mid"] == opener["meta"]["mid"]
    assert set(kept) <= {"mid", "exclude_from_recap", "delayed_delivery"}
    assert (kept.get("exclude_from_recap") is True) == prior
    assert all(v is True for k, v in kept.items() if k != "mid")


@pytest.mark.parametrize("key", ["delayed_delivery", "exclude_from_recap"])
def test_non_boolean_recap_mark_is_dropped_on_both_save_and_restore(key):
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("worker")
    opener = slot.append("user", "Count the cards.", meta={key: 1})
    saved = _local_turn_opening_row(slot, opener)
    assert saved is not None and key not in saved["meta"]
    restored = _local_turn_prompt({"turn_in_flight_prompt": opener})
    assert restored is not None and key not in restored["meta"]


def test_opening_row_copy_picks_the_newest_unanswered_opener():
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-1")
    slot.append("user", "first", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    # An answered opener is not the turn being admitted.
    assert _local_turn_opening_row(slot) is None

    slot.append(
        "user",
        "second",
        "msg msg-u",
        meta={"files": ["f1"], "dirs": [], "sendId": "s-1", "_directive_user_origin": True},
    )
    slot.append("tool", "late tool row", "tool", meta={"done": True})
    copy = _local_turn_opening_row(slot)
    assert copy is not None
    assert copy["content"] == "second"
    # Identity and attachments only: no directive flag.
    assert set(copy["meta"]) == {"mid", "files", "dirs", "sendId"}

    slot.append("inject", "[Cron notification] tick", "msg msg-u", meta={"injectKind": "cron"})
    copy = _local_turn_opening_row(slot)
    assert copy is not None
    assert copy["role"] == "inject" and copy["meta"]["injectKind"] == "cron"

    # An app message's delivery dispatches a whole new turn too; its opener is
    # copied like the cron one so a restart mid app turn restores the request.
    slot.append(
        "inject", "app request", "msg msg-inject", meta={"injectKind": "mcp_app", "appLabel": "x"}
    )
    copy = _local_turn_opening_row(slot)
    assert copy is not None
    assert copy["role"] == "inject" and copy["meta"]["injectKind"] == "mcp_app"

    # An untagged inject dispatches nothing and is looked through.
    slot.append("inject", "hook halted", "msg msg-u")
    copy = _local_turn_opening_row(slot)
    assert copy is not None and copy["content"] == "app request"

    # A monitor loop's cycle row opens a turn like a user row.
    slot.append(
        "nudge", "[auto-nudge cycle 4] check the PR", "msg msg-nudge", meta={"nudge": {"cycle": 4}}
    )
    copy = _local_turn_opening_row(slot)
    assert copy is not None and copy["role"] == "nudge"
    assert set(copy["meta"]) == {"mid"}


def test_a_lost_nudge_opener_behind_a_stop_card_is_restored(tmp_path):
    # An armed loop survives a Stop; its next cycle's row rides the periodic
    # flush. A force exit inside that window leaves the Stop card as the
    # newest row on disk, and without the copy the restore would read that
    # Stop as intent and offer nothing.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "watch the PR", "msg msg-u")
    slot.append("assistant", "watching", "msg msg-a")
    slot.append("system", "Stopped", json.dumps({"kind": "stop_event"}))
    assert _save_slot_to_history(state, slot, force=True)
    nudge = slot.append(
        "nudge", "[auto-nudge cycle 2] check the PR", "msg msg-nudge", meta={"nudge": {"cycle": 2}}
    )
    copy = _local_turn_opening_row(slot)
    assert copy is not None and copy["role"] == "nudge"
    assert state.conversation_log is not None
    state.conversation_log.update_metadata(
        "dashboard:chat-1", {"turn_in_flight_generation": 7, "turn_in_flight_prompt": copy}
    )

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    tail = restored.messages[-1]
    assert tail["role"] == "nudge" and tail["content"] == nudge["content"]
    assert tail["meta"]["mid"] == nudge["meta"]["mid"]
    assert restored.to_dict()["interrupted"] is True


def _prompt_copy(row: dict) -> dict:
    return {
        "role": row["role"],
        "content": row["content"],
        "ts": row["ts"],
        "meta": {"mid": row["meta"]["mid"]},
    }


def test_a_lost_opening_row_is_restored_before_the_tail_is_judged(tmp_path):
    # The chat-434 shape with the previous turn ended by Stop and the new prompt
    # still in the flush window when the process died: on disk the tail is the
    # Stop card, the marker names a row the window does not hold.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    slot.append("assistant", "working", "msg msg-a")
    slot.append("system", "Stopped", json.dumps({"kind": "stop_event"}))
    assert _save_slot_to_history(state, slot, force=True)
    lost = slot.append("user", "second prompt, never flushed", "msg msg-u")
    assert state.conversation_log is not None
    state.conversation_log.update_metadata(
        "dashboard:chat-1",
        {"turn_in_flight_generation": 15, "turn_in_flight_prompt": _prompt_copy(lost)},
    )

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    # RED before the copy: the Stop tail read as deliberate, no row, no flag.
    tail = restored.messages[-2]
    assert tail["role"] == "user"
    assert tail["content"] == "second prompt, never flushed"
    assert tail["ts"] == lost["ts"]
    assert tail["meta"]["mid"] == lost["meta"]["mid"]
    assert restored.to_dict()["interrupted"] is True
    # The unanswered prompt proves the interruption, and the row says so.
    assert len(_restart_rows(restored.messages)) == 1
    assert restored._turn_in_flight_generation == 0
    assert restored._turn_in_flight_prompt is None
    assert restored._dirty is True
    assert restored._disk_window_len == len(restored.messages) - 2

    # The restored row is written by the next save and survives another restart.
    assert _save_slot_to_history(state, restored, force=True)
    del state._slots["chat-1"]
    again = _rehydrate_slot_from_history(state, "chat-1")
    assert again is not None
    assert [m["content"] for m in again.messages if m["role"] == "user"] == [
        "first",
        "second prompt, never flushed",
    ]
    assert "turn_in_flight_prompt" not in state.conversation_log.get_metadata("dashboard:chat-1")


def test_the_marker_opener_is_the_dispatchers_row_not_a_row_written_after_it():
    """A plain dashboard session: a message queued behind the running turn writes
    its row on arrival, and a steer lands mid-turn. Neither opened the turn being
    admitted; the dispatcher's own row did, so the marker copies that one."""
    from kiro_crew.dashboard.state import _ChatSlot

    slot = _ChatSlot("chat-plain")
    dispatched = slot.append("user", "fix the build", "msg msg-u")
    slot.append("user", "also check the docs", "msg msg-u", meta={"steer": True})
    slot.append("user", "then deploy", "msg msg-u")  # queued behind, written on arrival
    copy = _local_turn_opening_row(slot, dispatched)
    assert copy is not None and copy["content"] == "fix the build"
    assert copy["ts"] == dispatched["ts"]
    # A dispatcher row outside the window: the walk, as for a direct send.
    copy = _local_turn_opening_row(slot, {"role": "user", "content": "gone"})
    assert copy is not None and copy["content"] == "then deploy"


def test_a_restore_keeps_the_dispatchers_evidence_after_clearing_the_marker(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    assert _save_slot_to_history(state, slot, force=True)
    lost = slot.append("user", "second prompt, never flushed", "msg msg-u")
    assert state.conversation_log is not None
    state.conversation_log.update_metadata(
        "dashboard:chat-1",
        {"turn_in_flight_generation": 4, "turn_in_flight_prompt": _prompt_copy(lost)},
    )
    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")
    assert restored is not None
    assert restored._turn_in_flight_generation == 0
    assert restored._restored_turn_marker == {
        "generation": 4,
        "ts": lost["ts"],
        "mid": lost["meta"]["mid"],
    }
    # A session whose turn finished keeps none.
    plain = state.get_or_create_slot("chat-2")
    assert plain._restored_turn_marker is None


def test_an_opening_row_already_on_disk_is_not_restored_twice(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    opener = slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "I am inspecting it now", "msg msg-a")
    slot.append("tool", "read complete", "tool", meta={"done": True})
    slot._turn_in_flight_generation = 11
    slot._turn_in_flight_prompt = _prompt_copy(opener)
    assert _save_slot_to_history(state, slot, force=True)

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert [m["content"] for m in restored.messages if m["role"] == "user"] == ["inspect the page"]
    assert restored.messages[-1]["meta"]["kind"] == _RESTART_KIND
    assert restored.to_dict()["interrupted"] is True


def test_an_opening_row_in_the_frozen_prefix_is_not_restored_twice(tmp_path):
    # A long turn pushes its own opener past the 500-row window into the
    # frozen prefix. The opener is on disk, just not in the loaded window; the
    # restore must find it there rather than append the copy behind 500 rows
    # of the turn's own output.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    opener = slot.append("user", "inspect every page", "msg msg-u")
    slot.append("assistant", "starting", "msg msg-a")
    for i in range(520):
        slot.append("tool", f"read page {i}", "tool", meta={"done": True})
    slot._turn_in_flight_generation = 12
    slot._turn_in_flight_prompt = _prompt_copy(opener)
    assert _save_slot_to_history(state, slot, force=True)

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert restored._disk_older_count > 0
    assert [m for m in restored.messages if m["role"] == "user"] == []
    assert restored.messages[-1]["meta"]["kind"] == _RESTART_KIND
    assert restored.to_dict()["interrupted"] is True
    # The next save writes the window; a second restart from those bytes still
    # holds exactly one opener across the whole file.
    assert _save_slot_to_history(state, restored, force=True)
    del state._slots["chat-1"]
    again = _rehydrate_slot_from_history(state, "chat-1")
    assert again is not None
    assert state.conversation_log is not None
    on_disk = list(state.conversation_log.read_messages("dashboard:chat-1"))
    assert [m["content"] for m in on_disk if m.get("role") == "user"] == ["inspect every page"]
    assert sum(1 for m in on_disk if (m.get("meta") or {}).get("kind") == _RESTART_KIND) == 1


def test_a_copy_without_an_id_matches_on_ts_and_role(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    opener = slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "partial", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    assert state.conversation_log is not None
    copy = _prompt_copy(opener)
    copy["meta"] = {}
    state.conversation_log.update_metadata(
        "dashboard:chat-1", {"turn_in_flight_generation": 16, "turn_in_flight_prompt": copy}
    )

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert [m["content"] for m in restored.messages if m["role"] == "user"] == ["inspect the page"]
    assert len(_restart_rows(restored.messages)) == 1


@pytest.mark.parametrize(
    "malformed",
    [
        "a string",
        ["user", "content"],
        {"role": "assistant", "content": "an answer is not an opener"},
        {"role": "system", "content": "Stopped"},
        {"role": "user", "content": ""},
        {"role": "user"},
        {"content": "no role"},
    ],
)
def test_malformed_prompt_copies_are_ignored(tmp_path, malformed):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "inspect the page", "msg msg-u")
    slot.append("assistant", "partial", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    assert state.conversation_log is not None
    state.conversation_log.update_metadata(
        "dashboard:chat-1",
        {"turn_in_flight_generation": 17, "turn_in_flight_prompt": malformed},
    )

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    # The generation still counts; only the copy is dropped.
    assert [m["role"] for m in restored.messages] == ["user", "assistant", "error"]
    assert restored.to_dict()["interrupted"] is True


def test_a_restored_copy_carries_only_identity_and_attachments(tmp_path):
    # The metadata line is a writable file: a flag planted on the copy must not
    # come back as a row property another reader acts on.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    assert state.conversation_log is not None
    state.conversation_log.update_metadata(
        "dashboard:chat-1",
        {
            "turn_in_flight_generation": 18,
            "turn_in_flight_prompt": {
                "role": "user",
                "content": "lost prompt",
                "cls": 12,
                "ts": None,
                "meta": {
                    "mid": "m-lost",
                    "files": ["a.txt", 7],
                    "dirs": ["src"],
                    "_directive_user_origin": True,
                    "sendId": "s-9",
                    "injectKind": "cron",
                },
            },
        },
    )

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    tail = restored.messages[-2]
    assert tail["role"] == "user" and tail["content"] == "lost prompt"
    # A planted ``cls`` is not read; the loader's default is assigned.
    assert tail["cls"] == "msg msg-u"
    # A mixed-type list is dropped whole; the clean one survives.
    assert tail["meta"] == {"mid": "m-lost", "dirs": ["src"], "injectKind": "cron", "sendId": "s-9"}
    assert restored.to_dict()["interrupted"] is True


def test_an_oversize_opener_is_not_copied_and_never_truncated():
    from kiro_crew.dashboard.state import _ChatSlot

    # The copy is bounded as a whole. Over the bound nothing is carried: a
    # truncated copy would come back as the user's own words, shortened.
    slot = _ChatSlot("chat-1")
    slot.append("user", "x" * (_LOCAL_TURN_PROMPT_MAX_BYTES + 1), "msg msg-u")
    assert _local_turn_opening_row(slot) is None

    slot = _ChatSlot("chat-1")
    slot.append(
        "user",
        "many files",
        "msg msg-u",
        meta={
            "files": [f"f{i}" for i in range(_LOCAL_TURN_PROMPT_MAX_ATTACHMENTS + 1)],
            "dirs": [],
        },
    )
    assert _local_turn_opening_row(slot) is None

    slot = _ChatSlot("chat-1")
    slot.append(
        "user",
        "long path",
        "msg msg-u",
        meta={"files": ["p" * (_LOCAL_TURN_PROMPT_MAX_FIELD_CHARS + 1)], "dirs": []},
    )
    assert _local_turn_opening_row(slot) is None

    # At the bound the copy is carried whole.
    slot = _ChatSlot("chat-1")
    slot.append(
        "user",
        "fits",
        "msg msg-u",
        meta={"files": [f"f{i}" for i in range(_LOCAL_TURN_PROMPT_MAX_ATTACHMENTS)], "dirs": []},
    )
    copy = _local_turn_opening_row(slot)
    assert copy is not None and copy["content"] == "fits"
    assert len(copy["meta"]["files"]) == _LOCAL_TURN_PROMPT_MAX_ATTACHMENTS


def test_an_oversize_stored_copy_is_dropped_at_restore():
    # The metadata line is a writable file, so the same bounds apply on read.
    base = {"role": "user", "content": "lost prompt", "cls": "", "ts": "", "meta": {"mid": "m-1"}}
    assert _local_turn_prompt({"turn_in_flight_prompt": base}) is not None
    big = dict(base, content="x" * (_LOCAL_TURN_PROMPT_MAX_BYTES + 1))
    assert _local_turn_prompt({"turn_in_flight_prompt": big}) is None
    crowded = dict(
        base,
        meta={
            "mid": "m-1",
            "dirs": [f"d{i}" for i in range(_LOCAL_TURN_PROMPT_MAX_ATTACHMENTS + 1)],
        },
    )
    assert _local_turn_prompt({"turn_in_flight_prompt": crowded}) is None
    long_id = dict(base, meta={"mid": "m" * (_LOCAL_TURN_PROMPT_MAX_FIELD_CHARS + 1)})
    assert _local_turn_prompt({"turn_in_flight_prompt": long_id}) is None
    long_ts = dict(base, ts="t" * (_LOCAL_TURN_PROMPT_MAX_FIELD_CHARS + 1))
    assert _local_turn_prompt({"turn_in_flight_prompt": long_ts}) is None


def test_a_cron_openers_json_cls_does_not_round_trip(tmp_path):
    # A cron inject carries a JSON ``cls`` in memory that the transcript never
    # persists. Had the copy carried it, the re-appended row would reach the
    # emit path with that JSON, be parsed into ``meta`` over ``mid`` and
    # ``injectKind``, and the frontend would stop reading the turn as
    # interrupted. The copy carries no ``cls`` and the restore assigns the
    # loader's default, so the emitted row keeps its identity.
    from kiro_crew.dashboard.chat_utils import parse_cls_meta

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    opener = slot.append(
        "inject",
        "[Cron notification] tick",
        json.dumps({"cronLabel": "nightly"}),
        meta={"injectKind": "cron"},
    )
    copy = _local_turn_opening_row(slot)
    assert copy is not None and "cls" not in copy
    slot._turn_in_flight_generation = 9
    slot._turn_in_flight_prompt = copy
    assert state.conversation_log is not None
    state.conversation_log.update_metadata(
        "dashboard:chat-1", {"turn_in_flight_generation": 9, "turn_in_flight_prompt": copy}
    )
    # The window save has not run: the opener is not on disk.
    state.conversation_log.update_metadata("dashboard:chat-1", {})
    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    row = next(m for m in restored.messages if m.get("role") == "inject")
    assert row["meta"]["mid"] == opener["meta"]["mid"]
    assert row["meta"]["injectKind"] == "cron"
    assert parse_cls_meta(row["cls"]) is None
    assert restored.to_dict()["interrupted"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("contended", [False, True], ids=["uncontended", "rename-contended"])
async def test_admission_without_a_copy_clears_a_stale_copy_on_disk(tmp_path, request, contended):
    # A turn of an earlier release whose clear failed left its copy on the line; the
    # admission must clear it, or a restart would restore the previous prompt as
    # this turn's opener. The contended case refuses every rename's first attempt, as
    # a scanner on a fresh temp file does on Windows: the seeding writes run off
    # the loop, so they ride the retry instead of failing the setup.
    refused = request.getfixturevalue("every_rename_contended_once") if contended else None
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "first", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    assert await _save_off_loop(state, slot)
    assert state.conversation_log is not None
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        "dashboard:chat-1",
        {
            "turn_in_flight_generation": 2,
            "turn_in_flight_prompt": {
                "role": "user",
                "content": "stale prompt",
                "cls": "",
                "ts": "",
                "meta": {"mid": "m-stale"},
            },
        },
    )
    slot.append("user", "x" * (_LOCAL_TURN_PROMPT_MAX_BYTES + 1), "msg msg-u")
    slot._turn_generation = 3

    await _begin_local_turn_marker(state, slot, _local_turn_generation_for(slot))

    meta = state.conversation_log.get_metadata("dashboard:chat-1")
    assert meta["turn_in_flight_generation"] == 3
    assert "turn_in_flight_prompt" not in meta
    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")
    assert restored is not None
    assert all(m["content"] != "stale prompt" for m in restored.messages)
    assert restored.messages[-1]["meta"]["kind"] == _RESTART_KIND
    if refused is not None:
        assert len(refused) >= 2, "the seeding save and merge must each have been refused once"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_restricted_session_gets_and_clears_the_marker(tmp_path, mode):
    # The transcript save writes every retention mode's rows, so a restricted
    # session is restart-durable like any other: the admission writes the
    # marker, the teardown clear lands, and neither state outlives the turn.
    # The recorded memory_mode is what keeps the learning readers out, not the
    # absence of the line.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.memory_mode = mode
    slot.append("user", "earlier, while restricted", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    assert await _save_off_loop(state, slot)
    assert state.conversation_log is not None
    slot.append("user", "a private prompt", "msg msg-u")
    slot._turn_generation = 4

    await _begin_local_turn_marker(state, slot, _local_turn_generation_for(slot))
    during = state.conversation_log.get_metadata("dashboard:chat-1")
    assert during["turn_in_flight_generation"] == _local_turn_generation_for(slot)
    assert during["memory_mode"] == mode
    # The state beside the transcript names rows; it never holds their text.
    sessions = state.conversation_log._path("dashboard:chat-1").parent
    [stored] = (sessions / ".turn-state").iterdir()
    assert "private" not in stored.read_text(encoding="utf-8")

    await _clear_local_turn_marker(state, slot, 4)
    after = state.conversation_log.get_metadata("dashboard:chat-1")
    assert "turn_in_flight_generation" not in after
    assert not stored.exists()
    assert after["memory_mode"] == mode
    assert slot._turn_in_flight_generation == 0
    assert slot._turn_in_flight_prompt is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_a_restricted_session_killed_mid_turn_restores_resume(tmp_path, mode):
    # A restricted turn admitted, the prompt row still in the unflushed window,
    # then a force exit. The marker copy puts the row back and the restart
    # offers Resume, mode preserved.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.memory_mode = mode
    slot.append("user", "earlier, while restricted", "msg msg-u")
    slot.append("assistant", "answered", "msg msg-a")
    assert await _save_off_loop(state, slot)
    slot.append("user", "a private prompt", "msg msg-u")
    slot._turn_generation = 5

    await _begin_local_turn_marker(state, slot, _local_turn_generation_for(slot))

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    assert restored.memory_mode == mode
    # The restored opener, then the restart row that tells the person why.
    assert [m["role"] for m in restored.messages] == ["user", "assistant", "user", "error"]
    assert restored.messages[-2]["content"] == "a private prompt"
    assert restored.messages[-1]["meta"]["kind"] == _RESTART_KIND
    assert restored.to_dict()["interrupted"] is True


def test_a_lost_subagent_completion_opener_is_restored(tmp_path):
    # A drained sub-agent completion opens its own turn and rides the periodic
    # flush. Without its copy a force exit in that window loses the row, and a
    # Resume on the natively reloaded session would restore the request before
    # it as the one to carry on with.
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.append("user", "spawn the reviewer", "msg msg-u")
    slot.append("assistant", "spawned", "msg msg-a")
    assert _save_slot_to_history(state, slot, force=True)
    completion = slot.append("subagent", "[Subagent completion event] review done", "msg msg-s")
    copy = _local_turn_opening_row(slot)
    assert copy is not None and copy["role"] == "subagent"
    assert state.conversation_log is not None
    state.conversation_log.update_metadata(
        "dashboard:chat-1", {"turn_in_flight_generation": 7, "turn_in_flight_prompt": copy}
    )

    del state._slots["chat-1"]
    restored = _rehydrate_slot_from_history(state, "chat-1")

    assert restored is not None
    tail = [m for m in restored.messages if m.get("role") == "subagent"]
    assert tail and tail[-1]["content"] == completion["content"]


# ── the text a SIGTERM shutdown cuts off ───────────────────────────────────


def _client_cut_by_shutdown(text: str, session_closed: asyncio.Event) -> AsyncMock:
    """Streams *text*, then dies the way an in-flight prompt does when close_all() ends it."""
    from kiro_crew.acp.transport_errors import AcpProcessDied
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    client = _provider_mock()

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)
        await asyncio.wait_for(session_closed.wait(), timeout=30)
        raise AcpProcessDied("Process exited during prompt (exit code -15)")

    client.stream = _stream
    client.stream_command = _stream
    return client


async def _sigterm_mid_reply(tmp_path, monkeypatch, key: str, text: str):
    """Run the shutdown order on a turn mid-reply: graceful save, then the session dies.

    Returns the restored slot and the ``get_or_create`` calls the shutdown saw. A
    successor turn the queue drain starts during the shutdown (the death arm queues
    an automatic recovery) is the second call: it is held until the cut turn's
    task has ended, then refused the way the session gate refuses a registration
    behind the shutdown snapshot. The restore runs only after every started turn has
    settled, so it reads what the next process would.
    """
    from kiro_crew import shutdown_event
    from kiro_crew.dashboard.chat import _run_chat, save_all_slots_to_history
    from kiro_crew.session_allocation import SessionClosingError

    state = _state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot(key)
    slot.append("user", "explain the plan", "msg msg-u")
    session_closed = asyncio.Event()
    cut_turn_ended = asyncio.Event()
    calls: list[str] = []

    async def _get_or_create(*_args, **_kwargs):
        calls.append("cut turn" if not calls else "successor")
        if len(calls) == 1:
            return (_client_cut_by_shutdown(text, session_closed), True, False)
        # A successor reaches the session gate only after writing its own marker.
        # Held past the cut turn's end, as a registration parked behind the
        # shutdown snapshot is, then refused as that gate refuses it.
        await asyncio.wait_for(cut_turn_ended.wait(), timeout=30)
        raise SessionClosingError("session manager is closing")

    state.sessions.get_or_create = _get_or_create
    turn = asyncio.create_task(_run_chat(state, slot, "explain the plan"))
    slot.task = turn

    def _streamed_text() -> bool:
        if any(m.get("role") == "chunk" for m in slot.messages):
            return True
        assert not turn.done(), "the turn ended before it streamed any text"
        return False

    await async_wait_until(_streamed_text, describe=lambda: f"{len(slot.messages)} slot messages")
    shutdown_event.set()
    try:
        save_all_slots_to_history(state)  # the shutdown's first step for chat slots
        session_closed.set()  # sessions.close_all() ends the ACP process
        await asyncio.wait_for(turn, timeout=30)
        cut_turn_ended.set()
        # Every turn the drain started settles before the restore: a successor's
        # teardown is the last write the next process could see.
        await async_wait_until(
            lambda: slot.task is None or slot.task.done(),
            describe=lambda: "a turn the drain started is still running",
        )
        pending = [t for t in state._background_tasks if not t.done()]
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=30)
    finally:
        cut_turn_ended.set()
        shutdown_event.clear()
    del state._slots[key]  # the next process restores from disk
    return state, _rehydrate_slot_from_history(state, key), calls


@pytest.mark.asyncio
async def test_a_shutdown_keeps_the_text_the_user_watched_stream(tmp_path, monkeypatch):
    text = "Part one of the plan is to move the queue first"
    _state, restored, _calls = await _sigterm_mid_reply(tmp_path, monkeypatch, "cut", text)

    assert restored is not None
    contents = [str(m.get("content", "")) for m in restored.messages]
    assert any(
        text in c for c in contents
    ), f"the text the user watched stream is gone after the restart: {contents}"
    # The next start marks the cut and offers Resume, with the row after the text.
    assert restored.to_dict()["interrupted"] is True
    rows = _restart_rows(restored.messages)
    assert len(rows) == 1
    assert restored.messages.index(rows[0]) > next(i for i, c in enumerate(contents) if text in c)


@pytest.mark.asyncio
async def test_a_shutdown_starts_no_recovery_turn_over_the_cut_reply(tmp_path, monkeypatch):
    """The death arm queues an automatic recovery; the drain must not start it while
    the process is going away. A recovery that starts writes its own in-flight
    marker before the session gate refuses it, and that marker is what the next
    start reads: the restart then shows the recovery's inject row and no
    interruption row, in place of the cut reply's."""
    text = "Part one of the plan is to move the queue first"
    _state, restored, calls = await _sigterm_mid_reply(tmp_path, monkeypatch, "cut", text)

    assert restored is not None
    contents = [str(m.get("content", "")) for m in restored.messages]
    assert not any(
        "automatic recovery" in c for c in contents
    ), f"the restart shows the recovery turn's row instead of the cut reply's: {contents}"
    assert len(_restart_rows(restored.messages)) == 1
    assert calls == ["cut turn"], f"a turn started during the shutdown: {calls}"


@pytest.mark.asyncio
async def test_a_turn_that_finishes_keeps_its_reply_and_clears_the_marker(tmp_path, monkeypatch):
    from kiro_crew.acp.types import STOP_REASON_END_TURN
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    state = _state_for_run_chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("done")
    slot.append("user", "explain the plan", "msg msg-u")
    state.sessions.get_or_create = AsyncMock(
        return_value=(
            _client_streaming(
                [
                    LLMEvent(kind=EVENT_TEXT_CHUNK, text="The whole answer."),
                    LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
                ]
            ),
            True,
            False,
        )
    )
    await _run_chat(state, slot, "explain the plan")
    del state._slots["done"]
    restored = _rehydrate_slot_from_history(state, "done")

    assert restored is not None
    assert any("The whole answer." in str(m.get("content", "")) for m in restored.messages)
    assert restored.to_dict()["interrupted"] is False
    assert _restart_rows(restored.messages) == []
