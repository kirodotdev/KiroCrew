"""A decision card's answer is appended to its chat's transcript, not rewritten into it.

The answer waits for its row to be on disk, so its save must cost the row and not the
chat's whole life. It only adds a row, so it takes the append an ordinary save takes
while the file is the one the last save left, and the whole-file write otherwise.
These tests drive the real save against a real file.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import _answer, _open, env  # noqa: F401 - ``env`` is a fixture
from test_slot_save_append_tail import _BASE, PREFIX, _Meter, _primed, _row

from kiro_crew import atomic_write, history_turn_state
from kiro_crew.dashboard import decision_cards, decision_cards_gate
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history, save_slot_off_loop
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.slot_persistence import transcript_merge, write_guards
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.transcript_count import count_messages, stored_count

WINDOW = 50


def _save(state, slot, row, transcript=""):
    key = slot_history_key(slot)
    return decision_cards_gate._save_answer_snapshot(state, slot, row, key, None, transcript)


def _answer_row(slot, text="Go with B"):
    # Marked as a person's, as the send path marks it: the row moves ``last_user_at``.
    meta = {"sendId": "dc-1", HUMAN_TURN_META_KEY: True}
    return decision_cards_gate.answer_row(slot, text, "msg msg-u", meta)


def _mids(path):
    return [json.loads(ln)["meta"]["mid"] for ln in path.read_bytes().splitlines()[1:]]


def _window_mids(slot):
    return [m["meta"]["mid"] for m in slot.messages]


def _head(path):
    return json.loads(path.read_bytes().split(b"\n", 1)[0])


def test_an_answer_appends_its_row_and_syncs_it_before_it_is_published(tmp_path, monkeypatch):
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    before, inode = path.read_bytes(), path.stat().st_ino
    row = _answer_row(slot)
    events: list[str] = []
    real_fsync, real_publish = os.fsync, write_guards.publish_swap

    def fsync(fd):
        if os.fstat(fd).st_ino == inode:
            events.append(f"sync {os.fstat(fd).st_size}")
        return real_fsync(fd)

    def publish(s, swap):
        events.append("publish")
        return real_publish(s, swap)

    with monkeypatch.context() as mp:
        meter = _Meter(mp, path)
        mp.setattr(os, "fsync", fsync)
        mp.setattr(write_guards, "publish_swap", publish)
        assert _save(state, slot, row) is True
        full_writes, read, built = meter.full_writes, meter.read, meter.built
    after = path.read_bytes()
    assert after.startswith(before)
    assert _mids(path)[-1] == row["meta"]["mid"]
    assert after.count(b"\n") == before.count(b"\n") + 1
    # The row alone was built and written, into the same file, and synced whole first.
    assert (full_writes, read, built) == (0, 0, 1)
    assert path.stat().st_ino == inode
    assert events == [f"sync {len(after)}", "publish"]


def test_the_saves_after_an_answer_keep_appending(tmp_path, monkeypatch):
    """Every record the append left matches the file: count, basis, prefix, order."""
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    generation = _head(path).get("rotation_generation", 0)
    row = _answer_row(slot)
    assert _save(state, slot, row) is True
    decision_cards_gate.append_answer_row(slot, row)
    basis = slot._append_basis
    assert basis[1] == transcript_merge.file_identity(path)
    with path.open(encoding="utf-8") as lines:  # as text: a whole save ends a line \r\n on Windows
        assert basis[3] == next(lines)
    assert basis[4] == transcript_merge.row_digests(slot.messages)
    assert slot._disk_window_len == len(slot.messages)
    assert slot._frozen_prefix_cache[1] == path.stat().st_size
    assert stored_count(path) in (None, count_messages(path))

    # The time the person wrote is beside the transcript at once, so no save is owed a rewrite.
    assert history_turn_state.overlay(_head(path), path)["last_user_at"] == row["ts"]
    meter = _Meter(monkeypatch, path)
    assert _save_slot_to_history(state, slot) is True
    for k in range(3):
        slot.append("assistant", f"reply {k}")
        assert _save_slot_to_history(state, slot) is True
    assert meter.full_writes == 0
    assert _head(path).get("rotation_generation", 0) == generation
    assert history_turn_state.overlay(_head(path), path)["last_user_at"] == row["ts"]
    assert _mids(path)[PREFIX:] == _window_mids(slot)
    assert len(set(_mids(path))) == len(_mids(path))


def test_two_answers_in_a_row_both_append(tmp_path, monkeypatch):
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)
    for text in ("first", "second"):
        row = _answer_row(slot, text)
        assert _save(state, slot, row) is True
        decision_cards_gate.append_answer_row(slot, row)
    assert meter.full_writes == 0
    assert _mids(path)[PREFIX:] == _window_mids(slot)


def test_a_line_that_owes_more_than_the_stamp_is_written_with_the_row(tmp_path, monkeypatch):
    """A setting changed since the last save lands in the same write as the answer."""
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    slot.reasoning_effort = "high"
    row = _answer_row(slot)
    meter = _Meter(monkeypatch, path)
    assert _save(state, slot, row) is True
    assert meter.full_writes == 1
    assert _head(path)["reasoning_effort"] == "high"
    assert _head(path)["last_user_at"] == row["ts"]
    assert _mids(path)[-1] == row["meta"]["mid"]


def test_another_writers_row_is_kept_once_and_in_order(tmp_path, monkeypatch):
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    cron = {**_row(5_000, role="assistant"), "meta": {"mid": "cron-1"}}
    atomic_write.append_line(path, json.dumps(cron))
    row = _answer_row(slot)
    assert _save(state, slot, row) is True
    decision_cards_gate.append_answer_row(slot, row)
    assert _mids(path)[PREFIX:] == [*_window_mids(slot)[:-1], "cron-1", row["meta"]["mid"]]
    # And the next save, which rebuilds from the same records, keeps all of it.
    assert _save_slot_to_history(state, slot) is True
    assert _mids(path)[PREFIX:] == [*_window_mids(slot)[:-1], "cron-1", row["meta"]["mid"]]


def test_an_ordinary_save_that_copied_the_window_first_keeps_the_answer(tmp_path, monkeypatch):
    """The save took its copy, the answer committed, then the save got the lock."""
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    row = _answer_row(slot)
    real = write_guards.routing_snapshot
    pending = [row]

    def routing_snapshot(s):
        if pending:
            assert _save(state, slot, pending.pop()) is True
        return real(s)

    monkeypatch.setattr(write_guards, "routing_snapshot", routing_snapshot)
    slot.append("assistant", "unsaved")
    # The answer follows the row already in the window when it was written.
    assert _save_slot_to_history(state, slot) is True
    decision_cards_gate.append_answer_row(slot, row)
    slot.append("assistant", "later")
    assert _save_slot_to_history(state, slot) is True
    assert _mids(path)[PREFIX:] == _window_mids(slot)
    assert _mids(path).count(row["meta"]["mid"]) == 1


def test_a_row_that_arrives_during_the_write_stays_after_the_answer(tmp_path, monkeypatch):
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    row = _answer_row(slot)
    real = transcript_merge.append_tail

    def append_tail(*a):
        real(*a)
        slot.append("assistant", "arrived meanwhile")

    with monkeypatch.context() as mp:
        mp.setattr(transcript_merge, "append_tail", append_tail)
        assert _save(state, slot, row) is True
    decision_cards_gate.append_answer_row(slot, row)
    assert _window_mids(slot)[-2] == row["meta"]["mid"]
    assert _save_slot_to_history(state, slot) is True
    assert _mids(path)[PREFIX:] == _window_mids(slot)


def test_an_answer_after_a_front_trim_appends_without_losing_the_trimmed_rows(
    tmp_path, monkeypatch
):
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    before = _mids(path)
    monkeypatch.setattr("kiro_crew.dashboard.state._MAX_SLOT_MESSAGES", WINDOW)
    late = slot.append("assistant", "past the cap", ts=(_BASE + timedelta(days=1)).isoformat())
    assert slot._disk_older_count == PREFIX + 1
    row = _answer_row(slot)
    meter = _Meter(monkeypatch, path)
    assert _save(state, slot, row) is True
    assert meter.full_writes == 0
    assert _mids(path) == [*before, late["meta"]["mid"], row["meta"]["mid"]]


def test_a_chat_replaced_or_renamed_meanwhile_gets_no_answer(tmp_path, monkeypatch):
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    before = path.read_bytes()
    row = _answer_row(slot)
    # Another transcript took the name the card was opened under.
    assert _save(state, slot, row, transcript="2020-01-01T00:00:00") is False
    # Another slot took the chat's place.
    monkeypatch.setitem(state._slots, slot.key, object())
    assert _save(state, slot, row) is False
    assert path.read_bytes() == before


@pytest.mark.parametrize("fails", ["write", "sync"])
def test_a_write_that_fails_half_way_leaves_the_file_and_the_retry_writes_one_row(
    tmp_path, monkeypatch, fails
):
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    before, inode = path.read_bytes(), path.stat().st_ino
    row = _answer_row(slot)
    real_write, real_fsync = atomic_write._write_all, os.fsync

    def half(fd, data, target):
        if os.fstat(fd).st_ino == inode:
            os.write(fd, bytes(data)[: len(data) // 2])
            raise OSError(28, "No space left on device")
        return real_write(fd, data, target)

    def unsynced(fd):
        if os.fstat(fd).st_ino == inode:
            raise OSError(5, "Input/output error")
        return real_fsync(fd)

    with monkeypatch.context() as mp:
        if fails == "write":
            mp.setattr(atomic_write, "_write_all", half)
        else:
            mp.setattr(os, "fsync", unsynced)
        with pytest.raises(OSError):
            _save(state, slot, row)
    assert path.read_bytes() == before
    assert slot._window_swap_applying is None  # nothing was published
    assert _save(state, slot, row) is True
    decision_cards_gate.append_answer_row(slot, row)
    assert _save_slot_to_history(state, slot) is True
    assert _mids(path)[PREFIX:] == _window_mids(slot)


@pytest.mark.asyncio
async def test_a_pressed_answer_never_replaces_the_transcript_before_it_is_accepted(
    env, monkeypatch  # noqa: F811
):
    """Through the real ``POST /api/chat``, on a chat whose last save has landed."""
    state, slot, _, _, _, app = env
    rec = await _open(state, slot)
    await decision_cards.store_for(state).flush()
    slot.append("user", "hello")
    slot.append("assistant", "which one?")
    assert await save_slot_off_loop(state, slot, best_effort=False) is True
    path = state.conversation_log._path(slot_history_key(slot))
    inode = path.stat().st_ino
    at_publish: list[int] = []
    real_publish = write_guards.publish_swap

    def publish(s, swap):
        at_publish.append(path.stat().st_ino)
        return real_publish(s, swap)

    monkeypatch.setattr(write_guards, "publish_swap", publish)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    assert at_publish == [inode]
    assert _mids(path) == _window_mids(slot)
