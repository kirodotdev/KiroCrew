"""With the Runtime Fabric on, keeping the open chats' rows opens only a transcript that changed.

A chat can be closed, taken off the record or deleted by another program, so ``short_list.save``
looks at every open chat's transcript once any file beside it moved. While a transcript is the
file whose line was read, that line says what it said. What is kept is what main's save keeps
when it reads every line anew.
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

from kiro_crew.dashboard import short_list
from kiro_crew.dashboard.chat_utils import slot_transcript_key
from kiro_crew.dashboard.short_list_store import SavedRow
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.mark.parametrize("switch, read_again", [("on", ["chat-2-b"]), ("off", NAMES)])
def test_a_save_reads_the_lines_of(request, tmp_path, monkeypatch, switch, read_again):
    request.getfixturevalue(f"runtime_fabric_{switch}")
    clock = ManualClock()
    clock.install(monkeypatch, short_list)
    state = _live_home(tmp_path, monkeypatch, *NAMES)
    state._slots["chat-2-b"].append("user", "more", "msg")
    state._flush_dirty_slots()
    # A new title changes a row, and no file before the next flush.
    state._slots["chat-3-c"].title = "renamed"
    asked = _count_line_reads(state, monkeypatch)
    clock.advance(DUE_S)
    short_list.save(state)
    assert asked == [slot_transcript_key(name) for name in read_again]
    assert _saved(state)["chat-3-c"].row["title"] == "renamed"


def _replaced(path: Path, head: bytes) -> None:
    """Another program gives *path* the first line *head*: a new file in the old one's place.
    Every such line has one length, so the size of the file says nothing."""
    rest = path.read_bytes().partition(b"\n")[2]
    new = path.with_suffix(".new")
    new.write_bytes(head.ljust(2000) + b"\n" + rest)
    os.replace(new, path)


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
def test_what_is_kept_is_what_reading_every_line_keeps(tmp_path, monkeypatch):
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
