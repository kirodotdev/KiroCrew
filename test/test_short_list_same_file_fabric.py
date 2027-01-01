"""With the Runtime Fabric on, keeping the open chats' rows asks no unchanged chat for its line.

A chat can be closed, taken off the record or deleted by another program, so ``short_list.save``
looks at every open chat's transcript once any file beside it moved. While a transcript is the
file whose line was read, that line says what it said. What is kept is what main's save keeps
when it asks every chat.
"""

from __future__ import annotations

import json
import os
import random
from pathlib import Path
from unittest import mock

import pytest
from test_short_list import (  # noqa: F401 - the autouse fixture rides along
    DUE_S,
    NAMES,
    _count_line_reads,
    _file,
    _live_home,
    _quiet_start,
    _saved,
)

from kiro_crew import history_projection_reads, history_turn_state
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.dashboard import short_list
from kiro_crew.dashboard.chat_utils import slot_transcript_key
from kiro_crew.dashboard.short_list_store import SavedRow
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import github_classic


def _count_opens(monkeypatch) -> tuple[list[str], list[str]]:
    """The stems of the turn-state files and of the transcripts opened for a line from here on."""
    turn_states: list[str] = []
    transcripts: list[str] = []
    read_turn_state = history_turn_state.bounded_read_regular_file

    def _read(path, *rest):
        turn_states.append(Path(path).stem)
        return read_turn_state(path, *rest)

    def _open(path, *rest):
        transcripts.append(Path(path).stem)
        return open(path, *rest)

    monkeypatch.setattr(history_turn_state, "bounded_read_regular_file", _read)
    monkeypatch.setattr(history_projection_reads, "open", _open, raising=False)
    return turn_states, transcripts


@pytest.mark.parametrize("switch, asks", [("on", ["chat-2-b"]), ("off", NAMES)])
def test_a_save_asks_for_the_lines_of(request, tmp_path, monkeypatch, switch, asks):
    request.getfixturevalue(f"runtime_fabric_{switch}")
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, *NAMES)
    # A chat made beside them moves the folder, so every open chat is looked at.
    state.conversation_log.update_metadata(slot_transcript_key("chat-9-other"), {"title": "x"})
    state._slots["chat-2-b"].append("user", "more", "msg")
    state._flush_dirty_slots()
    # A new title changes a row, and no file before the next flush.
    state._slots["chat-3-c"].title = "renamed"
    asked = _count_line_reads(state, monkeypatch)
    turn_states, transcripts = _count_opens(monkeypatch)
    clock.advance(DUE_S)
    short_list.save(state)
    assert asked == [slot_transcript_key(name) for name in asks]
    assert _saved(state)["chat-3-c"].row["title"] == "renamed"
    # An ask costs a look at the chat's turn state. The line of an unchanged transcript comes
    # from the log's metadata cache, so only the one that changed is opened, on and off.
    stem = {name: state.conversation_log._path(slot_transcript_key(name)).stem for name in NAMES}
    assert turn_states == [stem[name] for name in asks]
    assert transcripts == [stem["chat-2-b"]]


def _replaced(path: Path, head: bytes) -> None:
    """Another program gives *path* the first line *head*: a new file in the old one's place,
    with the old one's time, as ``ConversationLog.update_metadata`` leaves it. Every such line
    has one length, so neither the time nor the size says that it is another file."""
    was, rest = path.stat(), path.read_bytes().partition(b"\n")[2]
    new = path.with_suffix(".new")
    new.write_bytes(head.ljust(2000) + b"\n" + rest)
    os.utime(new, ns=(was.st_atime_ns, was.st_mtime_ns))
    replace_with_retry(new, path)


def _one_step(rng: random.Random, state, name: str, line: dict) -> None:
    """One thing that happens to the chat *name*, whose first line was *line* once."""
    slot, step = state._slots[name], rng.randrange(10)
    path = state.conversation_log._path(slot_transcript_key(name))
    if step < 3:
        slot.append("assistant", f"said at {rng.random()}", "msg")
        state._flush_dirty_slots()
        state._do_slots_broadcast()
    elif step < 5:
        slot.title = rng.choice((f"title {rng.randrange(9)}", f"key {github_classic()}"))
    elif step == 5:
        state.conversation_log.delete_session(slot_transcript_key(name))
    elif path.exists():
        says = rng.choice(({}, {}, {"closed": True}, {"memory_mode": "incognito"}, None))
        _replaced(path, b"{" if says is None else json.dumps({**line, **says}).encode())


def _in_the_file(state) -> dict[str, SavedRow]:
    """The saved rows as they lie in the file: the reader drops the text of a chat that has
    no transcript, and none may be there."""
    rows = json.loads(_file(state).read_text(encoding="utf-8"))["rows"]
    return {name: SavedRow(e["s"] and tuple(e["s"]), e["r"]) for name, e in rows.items()}


def _afresh(state) -> dict[str, SavedRow]:
    """The rows main's save keeps when it remembers no look at any transcript."""
    book = short_list._Book()
    book.rows = dict(short_list._book_of(state).rows)
    with mock.patch.dict(os.environ, {"KIROCREW_RUNTIME_FABRIC": "0"}):
        kept, _directory = short_list._collect(state, state.conversation_log, book, last=False)
    return {name: entry.saved for name, entry in kept.items()}


@pytest.mark.usefixtures("runtime_fabric_on")
def test_what_is_kept_is_what_asking_every_chat_keeps(tmp_path, monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    came_to: set[str] = set()
    for seed in range(12):
        rng = random.Random(seed)
        home = tmp_path / f"home-{seed}"
        home.mkdir()
        state = _live_home(home, monkeypatch, *NAMES)
        log = state.conversation_log
        lines = {name: log.get_metadata_status(slot_transcript_key(name))[0] for name in NAMES}
        for _ in range(25):
            name = rng.choice(NAMES)
            _one_step(rng, state, name, lines[name])
            clock.advance(DUE_S)
            short_list.save(state)
            kept = _in_the_file(state)
            assert kept == _afresh(state), seed
            entry = kept.get(name)
            came_to.add("none" if entry is None else "no file" if entry.stamp is None else "row")
    assert came_to == {"none", "no file", "row"}
