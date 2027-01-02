"""A save after a write of the first line alone still appends.

A memory pass claims, renews and drops its lease on a transcript's first line. Each
of those writes copies the rows unchanged, but it replaces the file, so the chat's
next save took the file for another writer's and wrote all of it again. Now the save
recognises such a write and appends. Any other change to the file still takes the
full rewrite.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_slot_save_append_tail import _full_rewrite_keeps, _Meter, _primed, _row

from kiro_crew import history_line_writes, history_rewrite
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history, slot_history_key

WINDOW = 30
READ = 40  # rows a pass read, of the 50 in the file
CLAIM = {"consolidation_lease_token": "t1", "consolidation_lease_monotonic": 1.0}
DROP = {"consolidation_lease_token": None, "consolidation_lease_monotonic": None}


@pytest.fixture(autouse=True)
def _no_earlier_writes():
    history_line_writes._writes.clear()
    yield
    history_line_writes._writes.clear()


def _line_write(state: Any, slot: Any, fields: dict[str, Any]) -> None:
    log = state.conversation_log
    assert log.update_metadata_if(
        slot_history_key(slot), fields, lambda _m: True, require_write=True
    )


def _say(state: Any, slot: Any, i: int) -> None:
    slot.messages.append(_row(1000 + i))
    slot._dirty = True
    assert _save_slot_to_history(state, slot) is True


def _line(path: Path) -> dict[str, Any]:
    return json.loads(path.read_bytes().split(b"\n", 1)[0])


def _contents(path: Path) -> list[str]:
    return [json.loads(ln)["content"] for ln in path.read_text().splitlines()[1:]]


def test_saves_around_a_lease_append(tmp_path, monkeypatch) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)

    _line_write(state, slot, CLAIM)
    _say(state, slot, 0)
    assert _line(path)["consolidation_lease_token"] == "t1"
    _say(state, slot, 1)
    _line_write(state, slot, DROP)
    _say(state, slot, 2)

    assert meter.full_writes == 0
    assert not _line(path).get("consolidation_lease_token")
    assert _contents(path)[-3:] == [_row(1000 + i)["content"] for i in range(3)]
    _full_rewrite_keeps(state, slot, path, monkeypatch)


def _end_pass(state: Any, slot: Any, validate: Callable[[], None] = lambda: None) -> None:
    """A memory pass's last write: how far it read, and its lease dropped."""
    with history_rewrite.commit_check(validate, drop=tuple(DROP)):
        state.conversation_log.mark_consolidated(slot_history_key(slot), READ)


def test_the_save_after_a_pass_appends_and_keeps_how_far_it_read(tmp_path, monkeypatch) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)

    _line_write(state, slot, CLAIM)
    _end_pass(state, slot)
    _say(state, slot, 0)

    assert meter.full_writes == 0
    assert _line(path)["last_consolidated"] == READ
    assert "consolidation_lease_token" not in _line(path)
    assert _contents(path).count(_row(1000)["content"]) == 1

    slot.messages[3]["content"] = "edited"
    _say(state, slot, 1)
    assert meter.full_writes == 1
    assert _line(path)["last_consolidated"] == READ
    _full_rewrite_keeps(state, slot, path, monkeypatch)


@pytest.mark.parametrize("lands", ["before", "while staged", "after"])
def test_another_writers_row_around_the_end_of_a_pass_is_kept(
    tmp_path, monkeypatch, lands: str
) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)
    rows = _contents(path)

    def other_writer() -> None:
        with path.open("a") as f:
            f.write(json.dumps(_row(900)) + "\n")

    _line_write(state, slot, CLAIM)
    if lands == "before":
        other_writer()
    # The check runs once the new file is staged, before it takes the old one's place.
    _end_pass(state, slot, other_writer if lands == "while staged" else lambda: None)
    if lands == "after":
        other_writer()
    _say(state, slot, 0)

    assert meter.full_writes == 1
    assert sorted(_contents(path)) == sorted([*rows, _row(900)["content"], _row(1000)["content"]])
    assert _line(path)["last_consolidated"] == READ


def test_a_pass_that_wrote_the_rows_again_takes_the_full_rewrite(tmp_path, monkeypatch) -> None:
    """A file the chunked copy cannot take is rebuilt from text, so its rows may differ."""
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)
    monkeypatch.setattr(history_rewrite, "_streamable_head", lambda _path: None)

    _end_pass(state, slot)
    _say(state, slot, 0)

    assert meter.full_writes == 1
    assert _line(path)["last_consolidated"] == READ


def test_every_renewal_between_two_saves_is_followed(tmp_path, monkeypatch) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)

    for beat in range(5):
        _line_write(state, slot, {**CLAIM, "consolidation_lease_monotonic": float(beat)})
    _say(state, slot, 0)

    assert meter.full_writes == 0
    assert _line(path)["consolidation_lease_monotonic"] == 4.0


def test_too_many_line_writes_take_the_full_rewrite(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(history_line_writes, "_MAX_STEPS", 3)
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)

    for beat in range(5):
        _line_write(state, slot, {**CLAIM, "consolidation_lease_monotonic": float(beat)})
    _say(state, slot, 0)

    assert meter.full_writes == 1
    assert _contents(path)[-1] == _row(1000)["content"]


@pytest.mark.parametrize("line_writes", ["before", "after", "both"])
def test_another_writers_row_is_kept(tmp_path, monkeypatch, line_writes: str) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)

    if line_writes != "after":
        _line_write(state, slot, CLAIM)
    with path.open("a") as f:
        f.write(json.dumps(_row(900)) + "\n")
    if line_writes != "before":
        _line_write(state, slot, DROP if line_writes == "both" else CLAIM)
    _say(state, slot, 0)

    assert meter.full_writes == 1
    assert _contents(path).count(_row(900)["content"]) == 1
    assert _contents(path)[-1] == _row(1000)["content"]


def test_an_edited_row_takes_the_full_rewrite(tmp_path, monkeypatch) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)

    _line_write(state, slot, CLAIM)
    slot.messages[3]["content"] = "edited"
    _say(state, slot, 0)

    assert meter.full_writes == 1
    assert "edited" in _contents(path)


def test_a_line_the_slot_would_change_takes_the_full_rewrite(tmp_path, monkeypatch) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)

    _line_write(state, slot, CLAIM)
    slot.title = "A new title"
    _say(state, slot, 0)

    assert meter.full_writes == 1
    assert _line(path)["title"] == "A new title"
    assert _line(path)["consolidation_lease_token"] == "t1"


def test_a_same_sized_replacement_takes_the_full_rewrite(tmp_path, monkeypatch) -> None:
    """The time and the size can both match; the file is still another one."""
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)

    _line_write(state, slot, CLAIM)
    st = path.stat()
    other = path.with_name("other")
    other.write_bytes(path.read_bytes())
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns))
    other.replace(path)  # rename-ok: fresh tmp dir, no open handle
    _say(state, slot, 0)

    assert meter.full_writes == 1


def test_a_full_rewrite_after_an_append_across_a_line_write(tmp_path, monkeypatch) -> None:
    """The line's length moved, so where the older rows sit in the file moved too."""
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)

    _line_write(state, slot, CLAIM)
    _say(state, slot, 0)
    assert slot._frozen_prefix_cache is None
    before = _contents(path)
    slot.messages[3]["content"] = "edited"
    _say(state, slot, 1)

    after = _contents(path)
    assert len(after) == len(before) + 1
    assert after.count("edited") == 1
    assert after[:20] == before[:20]


@pytest.mark.parametrize("new_row", [False, True])
def test_a_save_after_an_unsynced_line_write_syncs_the_file(
    tmp_path, monkeypatch, new_row: bool
) -> None:
    """A lease write is put in place unsynced; the save then reports its rows as stored."""
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)
    synced: list[int] = []
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        synced.append(os.fstat(fd).st_ino)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    _line_write(state, slot, CLAIM)
    assert path.stat().st_ino not in synced

    slot.messages.append(_row(1000) if new_row else {"role": "done", "content": ""})
    slot._dirty = True
    assert _save_slot_to_history(state, slot) is True

    assert meter.full_writes == 0
    assert path.stat().st_ino in synced


def test_a_failed_sync_fails_the_save(tmp_path, monkeypatch) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    _line_write(state, slot, CLAIM)
    held = path.stat().st_ino

    def fsync(fd: int) -> None:
        if os.fstat(fd).st_ino == held:
            raise OSError("no sync")

    monkeypatch.setattr(os, "fsync", fsync)
    slot.messages.append({"role": "done", "content": ""})
    slot._dirty = True
    with pytest.raises(OSError, match="no sync"):
        _save_slot_to_history(state, slot)


def test_a_long_first_line_is_not_kept_in_memory(tmp_path, monkeypatch) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    meter = _Meter(monkeypatch, path)
    _line_write(state, slot, {**CLAIM, "note_of_another_writer": "x" * 100_000})

    assert len(repr(history_line_writes._writes)) < 2_000
    _say(state, slot, 0)
    assert meter.full_writes == 0
    assert len(_line(path)["note_of_another_writer"]) == 100_000


def test_a_deleted_chats_line_is_not_kept_in_memory(tmp_path, monkeypatch) -> None:
    state, slot, path = _primed(tmp_path, monkeypatch, WINDOW)
    _line_write(state, slot, CLAIM)
    assert str(path) in history_line_writes._writes

    assert state.conversation_log.delete_session(slot_history_key(slot))

    assert str(path) not in history_line_writes._writes


def test_only_so_many_files_are_remembered(monkeypatch) -> None:
    monkeypatch.setattr(history_line_writes, "_MAX_FILES", 2)
    for name in "abc":
        history_line_writes.note(Path(name), (1, 1, 1, 1), (2, 1, 1, 1))
    assert list(history_line_writes._writes) == ["b", "c"]
