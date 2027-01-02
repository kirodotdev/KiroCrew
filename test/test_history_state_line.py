"""A chat's close and its queue on a later line of its transcript.

Every reader must give the same answer whether the state is on line 0 or on the last state
line, no reader may take that line for a message, and whoever replaces the file must put the
state back on line 0. A cut line must never count, and an old state must never come back.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from restore_window_helpers import end_background_tasks, next_start, restore, saved_home

from kiro_crew import history as history_module
from kiro_crew import (
    history_late_results,
    history_listing_index,
    history_patience,
    history_state_line,
    history_state_places,
)
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.channel_transcript_migration import _migrate_one
from kiro_crew.crewmate_prune_migration import _transcript_has_a_turn
from kiro_crew.dashboard import channel_slots
from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history, _save_slot_to_history
from kiro_crew.dashboard.handlers.sessions_parts.history_reads import _filed_in_folder
from kiro_crew.dashboard.recent_candidates import recent_candidates
from kiro_crew.history import ConversationLog
from kiro_crew.history_metadata_line import read_metadata_state
from kiro_crew.history_rewrite import rewrite_metadata_line, rewrite_transcript
from kiro_crew.home_path_rewrite import _read_header, _replace_header
from kiro_crew.messaging.sessions_view import _collect_recent_sessions
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import await_until, wait_until

KEY = "dashboard:chat-1"
_BORN = "2026-12-01T09:00:00+00:00"
_CLOSED = {"closed": True, "closed_at": 1_790_000_000.5, "closed_id": "c-1"}
_QUEUE = {"queued_prompts": [{"id": "q-1", "content": "next"}]}
_STATES: list[dict[str, Any]] = [{}, _CLOSED, _QUEUE, {**_CLOSED, **_QUEUE}]
_MARK = history_state_line.MARK


def _row(at: int) -> dict[str, Any]:
    role = "user" if at % 2 == 0 else "assistant"
    ts = f"2026-12-01T09:{at // 60:02d}:{at % 60:02d}+00:00"
    return {"role": role, "content": f"row {at}", "ts": ts, "meta": {"mid": f"m-{at}"}}


def _head(**fields: Any) -> dict[str, Any]:
    return {
        "_type": "metadata",
        "created_at": _BORN,
        "last_consolidated": 0,
        "memory_mode": "persistent",
        "title": "Trip",
        **fields,
    }


def _line(head: dict[str, Any], state: dict[str, Any]) -> bytes:
    after = history_state_line.digest(json.dumps(head).encode())
    return (json.dumps({"_type": "metadata", "after": after, "state": state}) + "\n").encode()


def _bytes(*rows: dict[str, Any] | bytes) -> bytes:
    return b"".join(r if isinstance(r, bytes) else (json.dumps(r) + "\n").encode() for r in rows)


def _log(folder: Path) -> ConversationLog:
    folder.mkdir(exist_ok=True)
    return ConversationLog(base_dir=folder)


def _state(log: ConversationLog, key: str = KEY) -> dict[str, Any]:
    line = log.get_metadata(key)
    return {name: line[name] for name in history_state_line.KEYS if name in line}


def _no_state_line(path: Path) -> bool:
    return _MARK not in path.read_bytes()


# ---- the format -------------------------------------------------------------------------


def test_rows_only_leaves_out_the_state_lines_however_the_bytes_are_cut() -> None:
    rng = random.Random(7)
    row, state = _bytes(_row(1)), _line(_head(), _CLOSED)
    for _ in range(3000):
        lines = [
            rng.choice([row, state, b"\n", b"{}\n", b'{"_type": "metadata"}\n']) for _ in "123456"
        ]
        want = b"".join(line for line in lines if line != state)
        cut = rng.randrange(len(state))
        data = b"".join(lines) + state[:cut]
        chunks, at = [], 0
        while at < len(data):
            size = rng.choice([1, 7, len(_MARK), 60, 400])
            chunks.append(data[at : at + size])
            at += size
        assert b"".join(history_state_line.rows_only(chunks)) == want


def test_folding_keeps_every_other_byte() -> None:
    head = _head()
    data = _bytes(head, _row(0), b'{"role": "user", "content": "\xff"}\r\n', b"\n", b"cut row")
    assert history_state_line.folded(data) == data
    first, rest = data.split(b"\n", 1)
    with_lines = first + b"\n" + _line(head, _CLOSED) + rest + b"\n" + _line(head, _QUEUE)
    assert history_state_line.folded(with_lines) == _bytes({**head, **_QUEUE}) + rest + b"\n"


# ---- which line is right ------------------------------------------------------------------


@pytest.mark.parametrize("first", _STATES)
@pytest.mark.parametrize("last", _STATES)
def test_the_last_whole_state_line_is_right(tmp_path, first, last) -> None:
    head = _head(**first)
    log = _log(tmp_path)
    path = log._path(KEY)
    path.write_bytes(
        _bytes(head, _row(0), _line(head, _CLOSED), _row(1), _line(head, last), _row(2))
    )
    assert _state(log) == last
    # Read again, and by a process that knows nothing yet.
    history_state_places._folders.clear()
    assert _state(_log(tmp_path)) == last
    assert read_metadata_state(tmp_path, [path.stem])[0].get("closed") == last.get("closed")


def test_a_line_zero_that_an_older_release_changed_later_is_right(tmp_path) -> None:
    head = _head()
    log = _log(tmp_path)
    log._path(KEY).write_bytes(
        _bytes(_head(title="Renamed"), _row(0), _line(head, _CLOSED), _row(1))
    )
    assert _state(log) == {}


@pytest.mark.parametrize("tail", [b"", b'{"role": "assistant", "content": "x"}\n'])
def test_a_cut_line_never_counts(tmp_path, tail) -> None:
    head = _head()
    whole = _line(head, _CLOSED)
    log = _log(tmp_path)
    path = log._path(KEY)
    for cut in [1, len(_MARK) - 1, len(_MARK), len(whole) // 2, len(whole) - 2, len(whole) - 1]:
        if tail and cut == len(whole) - 1:
            continue  # with a row on the same line it is no JSON, which the others cover
        path.write_bytes(_bytes(head, _row(0), _line(head, _QUEUE), _row(1), whole[:cut] + tail))
        assert _state(_log(tmp_path)) == _QUEUE, cut


@pytest.mark.parametrize("cut", [1, 20, len(_MARK) + 5, -1])
def test_an_append_after_a_cut_line_does_not_complete_it(tmp_path, cut) -> None:
    head = _head()
    log = _log(tmp_path)
    path = log._path(KEY)
    path.write_bytes(_bytes(head, _row(0), _line(head, _QUEUE), _line(head, _CLOSED)[:cut]))
    log.append(KEY, "user", "hello")
    assert _state(log) == _QUEUE
    assert _no_state_line(path)
    assert [row["content"] for row in log.read_messages(KEY)] == ["row 0", "hello"]


def test_an_append_with_no_room_to_take_a_cut_line_out_leaves_the_file(
    tmp_path, monkeypatch
) -> None:
    head = _head()
    log = _log(tmp_path)
    path = log._path(KEY)
    path.write_bytes(_bytes(head, _row(0), _line(head, _CLOSED)[:-1]))
    before = path.read_bytes()

    def full(*_args: Any, **_kw: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("kiro_crew.history_rewrite.atomic_write", full)
    with pytest.raises(OSError):
        log.append(KEY, "user", "hello")
    assert path.read_bytes() == before


def test_a_message_without_its_newline_is_kept(tmp_path) -> None:
    head = _head()
    log = _log(tmp_path)
    log._path(KEY).write_bytes(_bytes(head, _line(head, _CLOSED), _bytes(_row(0))[:-1]))
    log.append(KEY, "user", "hello")
    assert [row["content"] for row in log.read_messages(KEY)] == ["row 0", "hello"]
    assert _state(log) == _CLOSED


# ---- every reader ---------------------------------------------------------------------------


def _reads(log: ConversationLog) -> dict[str, Any]:
    path = log._path(KEY)
    os.utime(path, (1_790_000_000, 1_790_000_000))

    def sized(rows: list[dict]) -> list[dict]:  # "messages" is a guess from the size
        return [{k: v for k, v in r.items() if k not in ("size_bytes", "messages")} for r in rows]

    return {
        "line": log.get_metadata(KEY),
        "state": read_metadata_state(log._dir, [path.stem]),
        "rows": log.read_messages(KEY),
        "page": log.read_messages_chained_page(KEY, limit=3).messages,
        "count": log._count_messages(KEY),
        "preview": log.last_message_preview(KEY),
        "listed": sized(log.list_sessions()),
        "empty": log.has_messages(KEY),
        "slack": _collect_recent_sessions(sessions_dir=log._dir, include_ended=True),
        "slack short": _collect_recent_sessions(
            sessions_dir=log._dir, include_ended=True, with_messages=False
        ),
        "slack open": _collect_recent_sessions(sessions_dir=log._dir),
        "search": sized(log.search_sessions("row")),
        "app": history_late_results.file_copy(path.read_bytes()),
    }


@pytest.mark.parametrize("now", _STATES)
@pytest.mark.parametrize("was", _STATES)
def test_every_reader_says_the_same_of_both_shapes(tmp_path, was, now) -> None:
    rows = [_row(i) for i in range(8)]
    one, other = _log(tmp_path / "one"), _log(tmp_path / "other")
    folded = {**_head(), **now}
    one._path(KEY).write_bytes(_bytes(folded, *rows))
    head = _head(**was)
    lines = [*rows[:3], _line(head, _CLOSED), *rows[3:6], _line(head, now), *rows[6:]]
    other._path(KEY).write_bytes(_bytes(head, *lines))
    first, second = _reads(one), _reads(other)
    for name in first:
        assert second[name] == first[name], name


def test_an_empty_chat_with_a_state_line_was_never_talked_to(tmp_path) -> None:
    head = _head()
    path = tmp_path / "chat.jsonl"
    path.write_bytes(_bytes(head, _line(head, _CLOSED)))
    assert not _transcript_has_a_turn(path)
    path.write_bytes(_bytes(head, _line(head, _CLOSED), _row(0)))
    assert _transcript_has_a_turn(path)


# ---- every writer ---------------------------------------------------------------------------


def _with_lines(log: ConversationLog, state: dict[str, Any], key: str = KEY, n: int = 8) -> Path:
    """A chat whose line 0 says closed and whose last state line says *state*."""
    head = _head(**_CLOSED)
    rows = [_row(i) for i in range(n)]
    path = log._path(key)
    path.write_bytes(_bytes(head, *rows[:3], _line(head, {}), *rows[3:], _line(head, state)))
    return path


def _update(log: ConversationLog) -> None:
    log.update_metadata(KEY, {"title": "New"})


def _update_locked(log: ConversationLog) -> None:
    assert log.update_metadata_if(KEY, {"title": "New"}, lambda _line: True)


def _undecodable(log: ConversationLog) -> None:
    path = log._path(KEY)
    path.write_bytes(path.read_bytes() + b'{"role": "user", "content": "\xff"}\n')
    log.update_metadata(KEY, {"title": "New"})


def _compact(log: ConversationLog) -> None:
    log.rewrite_session(KEY, log.read_messages(KEY)[4:])


def _rotate(log: ConversationLog) -> None:
    log.append(KEY, "user", "one more")
    assert len(log.read_messages(KEY)) < 9


_WRITERS = [_update, _update_locked, _undecodable, _compact, _rotate]


@pytest.mark.parametrize("state", [{}, _QUEUE])
@pytest.mark.parametrize("write", _WRITERS)
def test_whoever_replaces_the_file_folds_the_state(tmp_path, monkeypatch, write, state) -> None:
    if write is _rotate:
        monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 900)
        monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", 4)
        state = {}  # an open tab's file waits for its own save
    log = _log(tmp_path)
    path = _with_lines(log, state)
    rows = log.read_messages(KEY)
    write(log)
    assert _no_state_line(path)
    assert _state(log) == state
    line = json.loads(path.read_bytes().split(b"\n", 1)[0])
    assert {k: line[k] for k in history_state_line.KEYS if k in line} == state
    if write in (_update, _update_locked):
        assert log.read_messages(KEY) == rows
        assert log.get_metadata(KEY)["title"] == "New"
    for segment in tmp_path.rglob("*__*"):
        assert segment.is_dir() or _no_state_line(segment)


def test_a_write_that_changes_nothing_leaves_the_file(tmp_path) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    before = path.read_bytes()
    assert log.update_metadata_if(KEY, {"title": "Trip"}, lambda _line: True)
    assert path.read_bytes() == before


def test_the_guard_of_a_locked_write_sees_the_state(tmp_path) -> None:
    log = _log(tmp_path)
    _with_lines(log, _QUEUE)
    assert not log.update_metadata_if(KEY, {"title": "New"}, lambda line: bool(line.get("closed")))


@pytest.mark.parametrize("other_id", [False, True])
def test_clearing_a_close_that_is_on_a_later_line(tmp_path, other_id) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, {**_CLOSED, "closed_id": "c-2", **_QUEUE})
    log.clear_closed(KEY, only_if_closed_id="c-1" if other_id else "c-2")
    assert ("closed" in _state(log)) is other_id
    assert _state(log)["queued_prompts"] == _QUEUE["queued_prompts"]
    assert _no_state_line(path) is not other_id


def test_an_import_that_moves_the_folder_keeps_the_chat_closed(tmp_path) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, _CLOSED)
    header = _read_header(path)
    assert header is not None
    _replace_header(path, {**header[0], "project": "/new"}, header[1])
    assert _state(log) == _CLOSED and _no_state_line(path)
    assert len(log.read_messages(KEY)) == 8


def test_a_merge_of_two_old_files_keeps_the_state(tmp_path) -> None:
    log = _log(tmp_path)
    channel, orphan = "slack_C1.1700000000", "dashboard_slack_C1.1700000000"
    path = _with_lines(log, _CLOSED, channel)
    head = _head()
    log._path(orphan).write_bytes(_bytes(head, _row(9), _line(head, _QUEUE)))
    assert _migrate_one(log, channel, orphan)
    assert _no_state_line(path)
    assert _state(log, channel) == _CLOSED
    assert len(log.read_messages(channel)) == 9


# ---- the chat's own save ----------------------------------------------------------------------


@pytest.mark.parametrize("n", [8, 540])
@pytest.mark.parametrize("state", [{}, _QUEUE])
def test_a_save_folds_and_keeps_every_row(tmp_path, n, state) -> None:
    """540 rows: the older ones are copied from the file, with a state line among them."""
    dash = _make_state(tmp_path)
    log = dash.conversation_log
    assert log is not None
    path = _with_lines(log, state, n=n)
    before = log.read_messages(KEY)
    slot = _rehydrate_slot_from_history(dash, "chat-1")
    assert slot is not None and (slot._disk_older_count > 0) is (n > 500)
    for text in ("one", "two"):
        slot.append("user", text, "msg msg-u")
        assert _save_slot_to_history(dash, slot)
        assert _no_state_line(path)
    rows = log.read_messages(KEY)
    assert [row["content"] for row in rows] == [*(r["content"] for r in before), "one", "two"]
    assert _state(log) == state


def test_a_state_line_another_process_wrote_costs_a_whole_write(tmp_path) -> None:
    dash = _make_state(tmp_path)
    log = dash.conversation_log
    assert log is not None
    path = _with_lines(log, {})
    slot = _rehydrate_slot_from_history(dash, "chat-1")
    assert slot is not None
    slot.append("user", "one", "msg msg-u")
    assert _save_slot_to_history(dash, slot)
    head = path.read_bytes().split(b"\n", 1)[0]
    theirs = {"_type": "metadata", "after": history_state_line.digest(head), "state": _CLOSED}
    path.write_bytes(path.read_bytes() + _bytes(theirs, _row(30)))
    assert _state(log) == _CLOSED
    slot.append("user", "two", "msg msg-u")
    assert _save_slot_to_history(dash, slot)
    # It is open here, so it is saved as open. The other writer's message stays.
    assert _state(log) == {} and _no_state_line(path)
    assert {"one", "two", "row 30"} <= {row["content"] for row in log.read_messages(KEY)}


@pytest.mark.parametrize("state", _STATES[1:])
def test_a_state_line_that_comes_while_the_rows_are_copied_is_kept(tmp_path, state) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, {})
    asked = 0

    def titled(at: Path, head: str | None, _rows: Any) -> bytes:
        nonlocal asked
        asked += 1
        if asked == 1:  # line 0 is read and the rows are not copied yet
            with at.open("ab") as handle:
                handle.write(_line(_head(**_CLOSED), state))
        return (json.dumps({**json.loads(head or "{}"), "title": "New"}) + "\n").encode()

    rewrite_metadata_line(log, KEY, titled)
    assert _state(log) == state and _no_state_line(path)
    assert asked == 2 and log.get_metadata(KEY)["title"] == "New"


# ---- where the line is ------------------------------------------------------------------------


@pytest.fixture
def searched(monkeypatch) -> list[int]:
    """Where each search of a transcript began."""
    starts: list[int] = []
    real = history_state_places._search

    def search(handle, stamp, seen):
        starts.append(0 if seen is None else seen.end)
        return real(handle, stamp, seen)

    monkeypatch.setattr(history_state_places, "_search", search)
    return starts


def _restart() -> None:
    history_state_places._folders.clear()


def test_a_start_searches_only_what_was_added(tmp_path, searched) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    assert _state(log) == _QUEUE
    history_state_places.save(tmp_path)
    size = path.stat().st_size
    searched.clear()
    _restart()
    assert _state(_log(tmp_path)) == _QUEUE
    assert searched == []
    head = json.loads(path.read_bytes().split(b"\n", 1)[0])
    path.write_bytes(path.read_bytes() + _bytes(_row(20), _line(head, _CLOSED)))
    _restart()
    assert _state(_log(tmp_path)) == _CLOSED
    assert searched == [size]


def _read_by_searches(monkeypatch) -> list[int]:
    """The bytes that each search of a transcript read."""
    sizes: list[int] = []
    real = history_state_places._search

    def search(handle, stamp, seen):
        sizes.append(stamp[2] - (0 if seen is None else seen.end))
        return real(handle, stamp, seen)

    monkeypatch.setattr(history_state_places, "_search", search)
    return sizes


@pytest.mark.parametrize("write", _WRITERS)
def test_a_file_that_was_just_replaced_is_not_read_again(tmp_path, monkeypatch, write) -> None:
    if write is _rotate:
        monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 900)
        monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", 4)
    log = _log(tmp_path)
    path = _with_lines(log, {})
    write(log)
    sizes = _read_by_searches(monkeypatch)
    assert _state(_log(tmp_path)) == {}
    assert sum(sizes) == 0
    # What another process adds later is still found, and only that is read.
    head = json.loads(path.read_bytes().split(b"\n", 1)[0])
    added = _line(head, _CLOSED)
    path.write_bytes(path.read_bytes() + added)
    assert _state(_log(tmp_path)) == _CLOSED
    assert sum(sizes) == len(added)


@pytest.mark.parametrize("n", [8, 540])
def test_a_chat_that_was_just_saved_is_not_read_again(tmp_path, monkeypatch, n) -> None:
    dash = _make_state(tmp_path)
    log = dash.conversation_log
    assert log is not None
    path = _with_lines(log, _QUEUE, n=n)
    slot = _rehydrate_slot_from_history(dash, "chat-1")
    assert slot is not None
    before = path.stat().st_ino
    slot.append("user", "one", "msg msg-u")
    sizes = _read_by_searches(monkeypatch)
    assert _save_slot_to_history(dash, slot)
    assert path.stat().st_ino != before or os.name == "nt"
    assert _state(log) == _QUEUE
    assert sum(sizes) == 0


@pytest.mark.parametrize("as_bytes", [True, False])
def test_a_replaced_file_that_has_a_state_line_after_all_is_searched(tmp_path, as_bytes) -> None:
    log = _log(tmp_path)
    data = _bytes(_head(), _row(0), _line(_head(), _CLOSED), _row(1))
    rewrite_transcript(log._path(KEY), data if as_bytes else data.decode())
    assert _state(log) == _CLOSED


def _cannot_note(monkeypatch, part: str) -> None:
    """*part* of noting a replaced file fails, and nothing else does."""
    real = history_state_places.replaced

    def broken(*_args: Any) -> None:
        raise RuntimeError("no place")

    def replaced(*args: Any) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(history_state_places, part, broken)
            real(*args)

    monkeypatch.setattr(history_state_places, "replaced", replaced)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("part", ["_replacement", "load", "_note"])
def test_a_file_that_cannot_be_noted_is_searched_and_no_old_state_comes_back(
    tmp_path, monkeypatch, caplog, searched, part, restart
) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, {**_CLOSED, **_QUEUE})
    assert _state(log) == {**_CLOSED, **_QUEUE}
    history_state_places.save(tmp_path)  # and its place is in the file, for the next start
    _cannot_note(monkeypatch, part)
    rewrite_transcript(path, _bytes(_head(), *map(_row, range(9))))
    assert "was not noted" in caplog.text
    assert path.name not in history_state_places._folders[str(tmp_path)].seen
    if restart:
        _restart()
    searched.clear()
    assert _state(_log(tmp_path)) == {}
    assert searched == [0]
    # The next save and the next start have the right place again.
    history_state_places.save(tmp_path)
    _restart()
    assert _state(_log(tmp_path)) == {} and searched == [0]


@pytest.mark.parametrize("rewrite", [False, True])
@pytest.mark.parametrize("n", [8, 540])
def test_a_chat_is_saved_when_its_file_cannot_be_noted(tmp_path, monkeypatch, n, rewrite) -> None:
    dash = _make_state(tmp_path)
    log = dash.conversation_log
    assert log is not None
    _with_lines(log, _QUEUE, n=n)
    slot = _rehydrate_slot_from_history(dash, "chat-1")
    assert slot is not None
    before = [row["content"] for row in log.read_messages(KEY)]
    slot.append("user", "one", "msg msg-u")
    slot._pending_rewrite = rewrite
    _cannot_note(monkeypatch, "load")
    assert _save_slot_to_history(dash, slot)
    _restart()
    log = _log(log._path(KEY).parent)
    assert [row["content"] for row in log.read_messages(KEY)] == [*before, "one"]
    assert _state(log) == _QUEUE


@pytest.mark.parametrize("n", [8, 540])
def test_a_save_that_fails_itself_still_says_so(tmp_path, monkeypatch, n) -> None:
    dash = _make_state(tmp_path)
    log = dash.conversation_log
    assert log is not None
    path = _with_lines(log, _QUEUE, n=n)
    slot = _rehydrate_slot_from_history(dash, "chat-1")
    assert slot is not None
    slot.append("user", "one", "msg msg-u")
    before = path.read_bytes()

    def refused(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(28, "No space left on device")

    _cannot_note(monkeypatch, "load")
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", refused)
        with pytest.raises(OSError, match="No space"):
            _save_slot_to_history(dash, slot)
    assert path.read_bytes() == before
    assert _state(log) == _QUEUE


def test_a_write_that_fails_leaves_the_old_state(tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)

    def refused(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("kiro_crew.atomic_write.publish_replacement", refused)
    with pytest.raises(OSError):
        rewrite_transcript(path, _bytes(_head(), _row(0)))
    assert _state(log) == _QUEUE


# ---- the first start after an update ----------------------------------------------------------


_PLAIN, _REOPENED, _SHUT = "dashboard:chat-2", "dashboard:chat-3", "dashboard:chat-4"


def _filed_chats(log: ConversationLog) -> None:
    """All in a folder: closed on line 0, reopened on a later line, closed on a later line."""
    log._path(_PLAIN).write_bytes(_bytes(_head(folder_id="f", **_CLOSED), _row(0)))
    head = _head(folder_id="f", **_CLOSED)
    log._path(_REOPENED).write_bytes(_bytes(head, _row(0), _line(head, {}), _row(1)))
    head = _head(folder_id="f")
    log._path(_SHUT).write_bytes(_bytes(head, _row(0), _line(head, _CLOSED), _row(1)))


def _listed(log: ConversationLog) -> dict[str, bool]:
    return {row["key"]: "closed_at" in row for row in log.list_sessions_indexed()}


_RIGHT = {"dashboard_chat-2": True, "dashboard_chat-3": False, "dashboard_chat-4": True}


def test_a_start_lists_first_and_searches_later(tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    history_state_places.search_later(tmp_path)
    sizes = _read_by_searches(monkeypatch)
    # The state is left out, so nobody takes the one on line 0 for it.
    assert _listed(log) == dict.fromkeys(_RIGHT, False)
    assert log.first_line_status(_PLAIN)[0].get("closed") is None
    assert sizes == []
    # Whoever asks for one chat gets its state at once.
    assert [_state(log, key) for key in (_PLAIN, _REOPENED, _SHUT)] == [_CLOSED, {}, _CLOSED]
    log.search_state_lines(lambda: False)
    assert _listed(log) == _RIGHT
    assert len(sizes) == 3
    # The next start reads no chat whole, and lists the same.
    _restart()
    sizes.clear()
    log = _log(tmp_path)
    history_state_places.search_later(tmp_path)
    assert _listed(log) == _RIGHT
    log.search_state_lines(lambda: False)
    assert sizes == []


def _saved_closed(folder: Path) -> dict[str, bool]:
    """What the next start would take from the file, by stem."""
    log = _log(folder)
    return {
        stem: "closed_at" in head.row
        for stem, head in log._listing_index.saved.rows().items()
        if head.stamp == log._cache_identity((folder / f"{stem}.jsonl").stat())
    }


_SHAPES = {
    "closed on line 0": (_bytes(_head(**_CLOSED), _row(0)), True),
    "closed later": (_bytes(_head(), _row(0), _line(_head(), _CLOSED)), True),
    "reopened later": (_bytes(_head(**_CLOSED), _line(_head(**_CLOSED), {}), _row(0)), False),
    "never closed": (_bytes(_head(), _row(0)), False),
}


def _unsearched(log: ConversationLog) -> set[str]:
    """The listed rows that leave their chat's state out."""
    return {stem for stem, e in log._listing_index._entries.items() if e.unsearched}


@pytest.mark.parametrize("change", ["none", "closed", "reopened"])
@pytest.mark.parametrize("search_at", ["before the read", "after the read", "after the pass"])
@pytest.mark.parametrize("reader", ["build", "names pass", "reconcile", "reread"])
@pytest.mark.parametrize("shape", _SHAPES)
def test_a_row_is_saved_only_with_its_state_in_every_order(
    tmp_path, monkeypatch, shape, reader, search_at, change
) -> None:
    """A pass reads a chat; the whole search, and a close or a reopen, come at each point.

    Except for the re-read, the chat is one that the list does not hold yet.
    """
    data, closed = _SHAPES[shape]
    log = _log(tmp_path)
    index, path = log._listing_index, log._path(KEY)
    # The index reads the folder's stamp as its clock, so each listing reads the names again.
    monkeypatch.setattr(history_listing_index, "_wall_ns", lambda: os.stat(index._base).st_mtime_ns)
    log._path("dashboard:chat-9").write_bytes(_bytes(_head(), _row(0)))
    if reader == "reread":
        path.write_bytes(_bytes(_head(), _row(0), _row(1)))
    if reader != "build":
        _listed(log)
    if reader == "reread":  # the list is whole, and only the search does not know the file
        _restart()
    history_state_places.search_later(tmp_path)
    path.write_bytes(data)
    stem, truth, done = path.stem, [closed], []

    def search() -> None:
        history_state_places.search_rest(tmp_path, index._read_searched, lambda: False)

    def save() -> None:
        log.save_listing_index()
        assert _saved_closed(tmp_path).get(stem, truth[0]) == truth[0]

    real = index._make_entry

    def make_entry(where: str, name: str, found: Any) -> Any:
        entry = real(where, name, found)
        if name == stem and not done:
            done.append(entry.unsearched)
            if change != "none":
                truth[0] = change == "closed"
                rewrite_transcript(path, _bytes(_head(**(_CLOSED if truth[0] else {})), _row(0)))
                log._invalidate_cache(stem)
            if search_at == "after the read":
                search()
            if reader == "reconcile":
                save()  # it takes what the journal says, and does not know the chat
        return entry

    monkeypatch.setattr(index, "_make_entry", make_entry)
    if search_at == "before the read":
        search()
    if reader == "reconcile":
        assert index.reconcile()
    elif reader == "reread":
        with index._lock:
            index._reread(stem)
    else:
        _listed(log)
    assert done == [search_at != "before the read"]
    save()
    if search_at == "after the pass":
        search()
        save()
    # A row without its state says nothing of a close, and the next reconcile completes it.
    # A change by this process is taken by the next listing, whatever the pass read.
    if stem in _unsearched(log):
        assert not index._entries[stem].row.get("closed_at")
    assert index.reconcile()
    assert _listed(log)[stem] == truth[0]
    assert not _unsearched(log)
    save()
    assert _saved_closed(tmp_path)[stem] == truth[0]
    # A restart takes the saved row and reads no file whole.
    _restart()
    sizes = _read_by_searches(monkeypatch)
    log = _log(tmp_path)
    history_state_places.search_later(tmp_path)
    assert _listed(log)[stem] == truth[0]
    log.search_state_lines(lambda: False)
    assert sizes == []


def test_a_search_that_ends_inside_the_warm_up_completes_its_rows(tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    history_state_places.search_later(tmp_path)
    index, ended = log._listing_index, threading.Event()
    real_rest, real_pass = history_state_places.search_rest, index._stat_pass

    def search_rest(*args: Any) -> None:
        real_rest(*args)
        ended.set()

    search = threading.Thread(target=log.search_state_lines, args=(lambda: False,))

    def stat_pass(*args: Any) -> Any:
        got = real_pass(*args)
        search.start()  # every row is read without its state, and none is in the list yet
        assert ended.wait(30)
        return got

    monkeypatch.setattr(history_state_places, "search_rest", search_rest)
    monkeypatch.setattr(index, "_stat_pass", stat_pass)
    assert log.warm_listing_index()
    search.join(30)
    assert _listed(log) == _saved_closed(tmp_path) == _RIGHT


def test_a_row_read_for_its_state_does_not_replace_a_newer_one(tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    history_state_places.search_later(tmp_path)
    _listed(log)
    index, path = log._listing_index, log._path(_PLAIN)
    real, reads = index._make_entry, []

    def make_entry(where: str, name: str, found: Any) -> Any:
        entry = real(where, name, found)
        if name == path.stem and not reads:
            reads.append(name)  # reopened, and listed, before the older read is taken
            rewrite_transcript(path, _bytes(_head(), _row(0)))
            log._invalidate_cache(name)
            assert _listed(log)[name] is False
        return entry

    monkeypatch.setattr(index, "_make_entry", make_entry)
    log.search_state_lines(lambda: False)
    assert reads and _listed(log) == {**_RIGHT, path.stem: False}


def test_a_new_chat_whose_search_fails_is_listed_by_its_first_line(tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    _filed_chats(log)

    def search(*_args: Any) -> Any:
        raise OSError(5, "disk")

    monkeypatch.setattr(history_state_places, "_search", search)
    rows, complete = log._listing_index.list_sessions_status()
    assert [row["title"] for row in rows] == ["Trip"] * 3 and complete
    assert _unsearched(log) == set(_RIGHT)


@pytest.mark.parametrize("point", ["before the search", "between two chats", "before its save"])
def test_a_restart_at_any_point_of_the_search_ends_right(tmp_path, monkeypatch, point) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    chats = {path.name: path.read_bytes() for path in tmp_path.glob("*.jsonl")}
    history_state_places.search_later(tmp_path)
    assert _listed(log) == dict.fromkeys(_RIGHT, False)
    asked: list[bool] = []

    def should_stop() -> bool:
        asked.append(point == "between two chats" and len(asked) >= 1)
        return asked[-1]

    left = {"before the search": 3, "between two chats": 2, "before its save": 0}[point]
    with monkeypatch.context() as patch:
        if point == "before its save":
            patch.setattr(log._listing_index, "save", lambda: False)
        if point != "before the search":
            log.search_state_lines(should_stop)
        assert len(_unsearched(log)) == left
        # The list that waits says so, reads no chat whole, and is not saved.
        sizes = _read_by_searches(patch)
        log._listing_index.reconcile()
        assert len(_unsearched(log)) == left and sizes == []
    log.save_listing_index()
    assert _saved_closed(tmp_path).items() <= _RIGHT.items()
    assert len(_saved_closed(tmp_path)) == 3 - left
    _restart()
    log = _log(tmp_path)
    history_state_places.search_later(tmp_path)
    _listed(log)
    log.search_state_lines(lambda: False)
    assert _listed(log) == _saved_closed(tmp_path) == _RIGHT
    assert {path.name: path.read_bytes() for path in tmp_path.glob("*.jsonl")} == chats


class _Clock:
    """The time of ``history_state_places``, which only a test moves."""

    now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, _seconds: float) -> None:
        pass


def test_a_search_that_fails_is_tried_again_after_longer_and_longer(tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    log._path(_PLAIN).write_bytes(_bytes(_head(folder_id="f", **_CLOSED), _row(0)))
    history_state_places.search_later(tmp_path)
    _listed(log)
    index, clock = log._listing_index, _Clock()
    monkeypatch.setattr(history_state_places, "time", clock)
    name, tries, broken = log._path(_PLAIN).name, [], [True]
    threads: list[str] = []
    real = history_state_places._search

    def search(handle: Any, stamp: Any, seen: Any) -> Any:
        if Path(handle.name).name == name:
            tries.append(clock.now)
            threads.append(threading.current_thread().name)
            if broken[0]:
                raise OSError(5, "disk")
        return real(handle, stamp, seen)

    monkeypatch.setattr(history_state_places, "_search", search)
    jobs: list[Any] = []
    monkeypatch.setattr(index, "_submit", jobs.append)
    log.search_state_lines(lambda: False)
    right_but_one = {**_RIGHT, "dashboard_chat-2": False}

    def a_listing_then_the_background() -> None:
        index._last_reconcile = float("-inf")
        before = len(tries)
        for _ in range(3):  # a listing never searches it again, also when the chat was touched
            log._invalidate_cache(_PLAIN)
            assert _listed(log) in (right_but_one, _RIGHT)
        assert len(tries) == before
        jobs.pop()()

    assert _listed(log) == right_but_one
    assert [row["title"] for row in log.list_sessions_indexed()] == ["Trip"] * 3
    began = clock.now
    for at, count in [(0, 1), (59, 1), (60, 2), (179, 2), (180, 3), (419, 3), (420, 4)]:
        clock.now = began + at
        a_listing_then_the_background()
        assert (at, len(tries)) == (at, count)
        assert _unsearched(log) == {"dashboard_chat-2"}
    index._changes += 1
    log.save_listing_index()
    assert _saved_closed(tmp_path) == {k: v for k, v in _RIGHT.items() if k != "dashboard_chat-2"}
    broken[0] = False
    clock.now += 3600
    a_listing_then_the_background()
    assert _listed(log) == _RIGHT and len(tries) == 5
    log.save_listing_index()
    assert _saved_closed(tmp_path) == _RIGHT
    assert all(name.startswith(history_patience.THREAD_NAME) for name in threads)


def test_a_search_that_does_not_end_is_not_begun_twice(tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    starts: list[str] = []
    real = history_state_places._search

    def search(handle: Any, stamp: Any, seen: Any) -> Any:
        starts.append(Path(handle.name).name)
        if len(starts) == 1:  # one reader is in the middle of it while the list is read
            _listed(log)
        return real(handle, stamp, seen)

    monkeypatch.setattr(history_state_places, "_search", search)
    assert _state(log, _SHUT) == _CLOSED
    assert len(starts) == len(set(starts)) == 3
    assert _unsearched(log) == {"dashboard_chat-4"}
    assert log._listing_index.reconcile()
    assert _listed(log) == _RIGHT


def test_a_folder_that_does_not_answer_ends_the_search_until_the_next_start(
    tmp_path, monkeypatch
) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    log._path("dashboard:chat-5").write_bytes(_bytes(_head(), _row(0)))
    history_state_places.search_later(tmp_path)
    _listed(log)
    real = history_patience.read_each
    asked: list[Any] = []

    def read_each(read: Any, items: Any, **kwargs: Any) -> Any:
        if not isinstance(items[0], Path):
            return real(read, items, **kwargs)
        asked.append(items)
        return []

    with monkeypatch.context() as patch:
        patch.setattr(history_patience, "read_each", read_each)
        log.search_state_lines(lambda: False)
    assert len(asked) == history_patience.SILENT_MAX == 3
    sizes = _read_by_searches(monkeypatch)
    assert log._listing_index.reconcile()
    assert len(_unsearched(log)) == 4 and sizes == []
    assert _saved_closed(tmp_path) == {}


def test_a_list_with_every_state_reads_nothing_more(tmp_path, monkeypatch) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    history_state_places.search_later(tmp_path)
    _listed(log)
    log.search_state_lines(lambda: False)
    opened: list[str] = []
    monkeypatch.setattr(log._listing_index, "_make_entry", lambda path, *_args: opened.append(path))
    sizes = _read_by_searches(monkeypatch)
    assert _listed(log) == _RIGHT
    assert log._listing_index.reconcile()
    log.save_listing_index()
    log.search_state_lines(lambda: False)
    assert (opened, sizes) == ([], [])


def test_a_row_without_its_state_is_kept_out_of_the_scans_memo(tmp_path) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    history_state_places.search_later(tmp_path)
    assert not any("closed_at" in row for row in log.list_sessions())
    history_state_places.search_rest(tmp_path, lambda _stem: None, lambda: False)
    assert {row["key"]: "closed_at" in row for row in log.list_sessions()} == _RIGHT


@pytest.mark.parametrize("asked", [False, True])
def test_a_start_killed_before_the_search_leaves_no_wrong_row(tmp_path, asked) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    history_state_places.search_later(tmp_path)
    _listed(log)
    if asked:  # searched for one reader, while the list still waits
        assert _state(log, _SHUT) == _CLOSED
    log.save_listing_index()
    _restart()
    log = _log(tmp_path)
    history_state_places.search_later(tmp_path)
    _listed(log)
    log.search_state_lines(lambda: False)
    assert _listed(log) == _RIGHT


def test_a_lost_file_costs_a_later_search_and_no_wrong_row(tmp_path) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    assert _listed(log) == _RIGHT
    log.save_listing_index()
    history_state_places.places_path(tmp_path).unlink()
    _restart()
    log = _log(tmp_path)
    history_state_places.search_later(tmp_path)
    assert _listed(log) == _RIGHT
    log.search_state_lines(lambda: False)
    assert _listed(log) == _RIGHT
    assert len(history_state_places.load(tmp_path).written) == 3


def test_a_start_brings_back_the_filed_chats_that_are_open(tmp_path) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    history_state_places.search_later(tmp_path)
    rows = log.list_sessions_indexed()
    wanted = recent_candidates(log, rows, folders_only=True, cutoff=None)
    assert [row["key"] for row in wanted] == ["dashboard_chat-3"]


@pytest.mark.asyncio
async def test_a_whole_start_ends_with_the_search(tmp_path, monkeypatch) -> None:
    home = await asyncio.to_thread(saved_home, tmp_path, monkeypatch)
    _filed_chats(_log(home / "sessions"))
    _restart()
    dash = await asyncio.to_thread(next_start, home)
    await restore(dash)
    assert {"chat-2", "chat-3", "chat-4"} & set(dash._slots) == {"chat-3"}
    # None is left when it ended first. The list below is right only after it.
    for search in [t for t in dash._background_tasks if t.get_name() == "state-line-search"]:
        await await_until(search, what="the search")
    assert dash.conversation_log is not None
    listed = await asyncio.to_thread(_listed, dash.conversation_log)
    assert {key: listed[key] for key in _RIGHT} == _RIGHT
    await end_background_tasks(dash)


@pytest.mark.parametrize("error", [PermissionError(13, "no"), OSError(5, "disk")])
def test_a_file_that_fails_the_search_costs_only_itself(tmp_path, monkeypatch, error) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    (tmp_path / "dashboard_bad.jsonl").write_bytes(b"\xff\x00" * 50 + b"\n" + _MARK + b"\xff\n")
    history_state_places.search_later(tmp_path)
    _listed(log)
    real = history_state_places._search

    def search(handle: Any, stamp: Any, seen: Any) -> Any:
        if Path(handle.name) == log._path(_PLAIN):
            raise error
        return real(handle, stamp, seen)

    with monkeypatch.context() as patch:
        patch.setattr(history_state_places, "_search", search)
        log.search_state_lines(lambda: False)
    listed = _listed(log)
    assert {key: listed[key] for key in _RIGHT} == {**_RIGHT, "dashboard_chat-2": False}
    # Nothing wrong was saved, so the next start finds the close.
    _restart()
    log = _log(tmp_path)
    history_state_places.search_later(tmp_path)
    log.search_state_lines(lambda: False)
    listed = _listed(log)
    assert {key: listed[key] for key in _RIGHT} == _RIGHT


def test_a_start_opens_no_channel_chat_that_was_closed(tmp_path) -> None:
    dash = _make_state(tmp_path)
    dash.sessions.channel_key_for_stem = lambda _stem: ""
    log = dash.conversation_log
    assert log is not None
    head, late = _head(), {**_CLOSED, "closed_at": time.time() + 60}
    log._path("slack:1.1").write_bytes(_bytes(head, _row(0), _line(head, late)))
    log._path("slack:2.2").write_bytes(_bytes(head, _row(0), _row(1)))
    history_state_places.search_later(tmp_path)
    assert "closed_at" not in {k for row in log.list_sessions_indexed() for k in row}
    assert asyncio.run(channel_slots.reconcile_channel_slots(dash, 30)) == 1
    assert set(dash._slots) == {"slack_2.2"}


def test_a_folders_list_keeps_a_chat_whose_close_is_not_found_yet(tmp_path) -> None:
    log = _log(tmp_path)
    _filed_chats(log)
    history_state_places.search_later(tmp_path)
    rows = _filed_in_folder(log.list_sessions_indexed(), "f")
    assert {row["key"] for row in rows} == set(_RIGHT)


def test_the_next_list_after_the_search_has_the_closes_in_order(tmp_path) -> None:
    log = _log(tmp_path)
    # In 2020, two seconds apart: FAT stores two-second stamps and no date before 1980.
    first = 1_600_000_000
    for key, closed_at, changed in [(_PLAIN, 300.0, first), (_SHUT, 200.0, first + 2)]:
        head = _head(folder_id="f")
        state = _line(head, {**_CLOSED, "closed_at": closed_at})
        log._path(key).write_bytes(_bytes(head, _row(0), state))
        os.utime(log._path(key), (changed, changed))
    history_state_places.search_later(tmp_path)

    def folder() -> list[str]:
        return [row["key"] for row in _filed_in_folder(log.list_sessions_indexed(), "f")]

    assert folder() == ["dashboard_chat-4", "dashboard_chat-2"]  # by the last change
    log.search_state_lines(lambda: False)
    assert folder() == ["dashboard_chat-2", "dashboard_chat-4"]  # by the close


@pytest.mark.parametrize("change", ["line", "cut", "swap"])
def test_a_file_that_is_not_the_one_searched_is_searched_from_the_start(
    tmp_path, searched, change
) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    assert _state(log) == _QUEUE
    history_state_places.save(tmp_path)
    head = _head()
    if change == "line":  # the same file number, other bytes before the searched point
        data = path.read_bytes()
        path.write_bytes(data[:-3] + b" }\n" + b"\n")
    elif change == "cut":
        path.write_bytes(_bytes(head, _row(0), _line(head, _CLOSED)))
    else:
        other = tmp_path / "other"
        other.write_bytes(_bytes(head, *[_row(i) for i in range(20)], _line(head, _CLOSED)))
        replace_with_retry(other, path)
    searched.clear()
    _restart()
    got = _state(_log(tmp_path))
    assert searched == [0]
    assert got == (_QUEUE if change == "line" and got else got) and (
        change == "line" or got == _CLOSED
    )


@pytest.mark.parametrize(
    "damage",
    [
        lambda data: b"",
        lambda data: b"\x00garbage",
        lambda data: data.replace(b'{"v": 1}', b'{"v": 2}'),
        lambda data: data[:-1],
        lambda data: data.replace(b"[", b"("),
        lambda data: data + b'["dashboard_chat-1.jsonl",[1,2,3],4]\n',
    ],
)
def test_a_damaged_file_costs_a_search_and_is_repaired(tmp_path, damage) -> None:
    log = _log(tmp_path)
    _with_lines(log, _QUEUE)
    assert _state(log) == _QUEUE
    history_state_places.save(tmp_path)
    kept = history_state_places.places_path(tmp_path)
    good = kept.read_bytes()
    kept.write_bytes(damage(good))
    _restart()
    again = _log(tmp_path)
    assert _state(again) == _QUEUE
    history_state_places.save(tmp_path)
    _restart()
    assert history_state_places.load(tmp_path).written.keys() == {"dashboard_chat-1.jsonl"}


def test_a_place_that_holds_no_state_line_is_not_believed(tmp_path) -> None:
    log = _log(tmp_path)
    _with_lines(log, _QUEUE)
    assert _state(log) == _QUEUE
    folder = history_state_places.load(tmp_path)
    name = "dashboard_chat-1.jsonl"
    folder.seen[name] = folder.seen[name]._replace(at=folder.seen[name].at - 7)
    assert _state(_log(tmp_path)) == _QUEUE


def test_the_file_holds_no_state_and_no_private_chat(tmp_path) -> None:
    log = _log(tmp_path)
    _with_lines(log, _QUEUE)
    for i, mode in enumerate(["incognito", "temporary"]):
        log._path(f"dashboard:secret-{i}").write_bytes(_bytes(_head(memory_mode=mode), _row(0)))
        log.get_metadata(f"dashboard:secret-{i}")
    _state(log)
    history_state_places.save(tmp_path)
    kept = history_state_places.places_path(tmp_path)
    text = kept.read_text()
    assert "dashboard_chat-1" in text
    assert "secret" not in text and "next" not in text and "Trip" not in text
    if os.name != "nt":
        assert kept.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("cut", [1, len(_MARK) + 5])
def test_a_cut_state_line_is_no_message(tmp_path, cut) -> None:
    log = _log(tmp_path)
    head = _head()
    del head["title"]
    log._path(KEY).write_bytes(_bytes(head) + _line(head, _CLOSED)[:cut])
    assert not log.has_messages(KEY)
    assert not log.listing_has_messages(KEY)
    log._path(KEY).write_bytes(_bytes(head) + b'{"role": "user", "content": "cu')
    assert log.has_messages(KEY)


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
@pytest.mark.parametrize(
    "how",
    [
        pytest.param(
            "deleted",
            marks=pytest.mark.skipif(os.name == "nt", reason="Windows deletes no open file"),
        ),
        "private",
    ],
)
def test_a_chat_that_goes_while_it_is_searched_is_not_added(
    tmp_path, monkeypatch, how, newline
) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    _with_lines(log, _QUEUE, "dashboard:stays")
    _state(log, "dashboard:stays")
    history_state_places.save(tmp_path)
    kept = history_state_places.places_path(tmp_path)
    if how == "deleted":
        note = history_state_places._note

        def deleted_first(folder: Any, noted: Path, seen: Any) -> None:
            monkeypatch.setattr(history_state_places, "_note", note)
            assert log.delete_session(KEY)
            note(folder, noted, seen)

        monkeypatch.setattr(history_state_places, "_note", deleted_first)
        with open(path, "rb") as handle:
            history_state_places.last_line(handle, path)
        history_state_places.save(tmp_path)
    else:
        _state(log)

        def private_first(places: Path, text: str) -> None:
            with open(places, "ab") as out:  # as ``append_line`` ends a line on each system
                out.write(text.encode().replace(b"\n", newline) + newline)
            path.write_bytes(_bytes(_head(memory_mode="incognito"), _row(0)))
            reader = threading.Thread(target=log.get_metadata, args=(KEY,))
            reader.start()
            readers.append(reader)
            # It ends in here, or waits for this save to end. Both are right, so a slow host is too.
            reader.join(0.5)  # flake-ok: the wait may run out, the end is asserted after the save

        readers: list[threading.Thread] = []
        monkeypatch.setattr(history_state_places, "append_line", private_first)
        history_state_places.save(tmp_path)
        readers[0].join(10)
        assert not readers[0].is_alive()
    assert "chat-1" not in kept.read_text() and "stays" in kept.read_text()


@pytest.mark.parametrize("how", ["deleted", "private", "deleted elsewhere"])
def test_a_chat_that_goes_leaves_the_file(tmp_path, how) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    _with_lines(log, _QUEUE, "dashboard:stays")
    _state(log), _state(log, "dashboard:stays")
    history_state_places.save(tmp_path)
    kept = history_state_places.places_path(tmp_path)
    inode = kept.stat().st_ino
    if how == "deleted":
        assert log.delete_session(KEY)
    elif how == "private":
        assert log.update_metadata_if(KEY, {"memory_mode": "incognito"}, lambda _line: True)
        assert log.get_metadata(KEY)["memory_mode"] == "incognito"
    else:
        path.unlink()
        _restart()
        history_state_places.drop_gone(tmp_path)
    assert "chat-1" not in kept.read_text() and "stays" in kept.read_text()
    assert kept.stat().st_ino == inode, "one chat less must not write the file whole"
    _restart()
    assert history_state_places.load(tmp_path).written.keys() == {"dashboard_stays.jsonl"}


def test_a_change_adds_one_line_and_the_file_does_not_grow_for_ever(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(history_state_places, "_SPARE_LINES", 10)
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    kept = history_state_places.places_path(tmp_path)
    sizes = []
    for i in range(30):
        path.write_bytes(path.read_bytes() + _bytes(_row(100 + i)))
        assert _state(log) == _QUEUE
        history_state_places.save(tmp_path)
        history_state_places.save(tmp_path)  # nothing new: nothing is written
        sizes.append(kept.stat().st_size)
    assert max(sizes) < 14 * min(sizes)
    _restart()
    assert history_state_places.load(tmp_path).written["dashboard_chat-1.jsonl"].end == (
        path.stat().st_size
    )


# ---- this release only reads ------------------------------------------------------------------


def test_this_release_writes_no_state_line(tmp_path) -> None:
    dash = _make_state(tmp_path)
    log = dash.conversation_log
    assert log is not None
    path = _with_lines(log, {})
    slot = _rehydrate_slot_from_history(dash, "chat-1")
    assert slot is not None
    slot.append("user", "one", "msg msg-u")
    assert _save_slot_to_history(dash, slot)
    assert _save_slot_to_history(dash, slot, closed=True)
    assert _state(log)["closed"] is True and _no_state_line(path)
    log.clear_closed(KEY)
    assert _state(log) == {} and _no_state_line(path)


# ---- a file that does not answer, or is another one by now ------------------------------------


@pytest.fixture
def held(monkeypatch) -> Any:
    """``held()`` gives no answer until the test ends. A file is silent once its read is in
    there, on a clock that only this moves, so a slow host makes no other file silent."""
    go, waiting, now = threading.Event(), threading.Event(), [0.0]

    def hold() -> None:
        waiting.set()
        go.wait()

    def wait(ended: threading.Event, _seconds: float) -> None:
        wait_until(lambda: ended.is_set() or waiting.is_set())
        if waiting.is_set() and not ended.is_set():
            waiting.clear()
            now[0] += history_patience.SILENT_AFTER_S

    monkeypatch.setattr(history_patience, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(history_patience, "_wait", wait)
    yield hold
    go.set()


def test_a_places_file_that_does_not_answer_holds_no_start_and_is_left_alone(
    tmp_path, monkeypatch, held
) -> None:
    log = _log(tmp_path)
    _with_lines(log, _QUEUE)
    _state(log)
    history_state_places.save(tmp_path)
    kept = history_state_places.places_path(tmp_path)
    was = kept.read_bytes()
    _restart()
    history_state_places.search_later(tmp_path)
    opened: list[Path] = []

    def stuck(path: Path, **_kwargs: Any) -> Any:
        opened.append(path)
        held()
        raise OSError(5, "gone")

    monkeypatch.setattr(history_state_places, "open_regular_nofollow", stuck)
    assert history_state_places.load(tmp_path).unread
    _with_lines(log, _CLOSED, "dashboard:chat-2")
    assert _state(log) == _QUEUE and _state(log, "dashboard:chat-2") == _CLOSED
    history_state_places.save(tmp_path)
    history_state_places.forget(tmp_path, ["dashboard_chat-1.jsonl"])
    assert opened == [kept] and kept.read_bytes() == was


def _silent_stat(monkeypatch, names: set[str], held: Any) -> list[str]:
    """``os.lstat`` of each of *names* does not return. Gives the names it was asked for."""
    asked: list[str] = []
    real = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if threading.current_thread().name.startswith(history_patience.THREAD_NAME):
            asked.append(Path(path).name)
            if Path(path).name in names:
                held()
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    return asked


@pytest.mark.parametrize("answering", [0, 1])
def test_a_folder_whose_files_have_no_stat_ends_the_search(
    tmp_path, monkeypatch, held, answering
) -> None:
    """Also when a file that answers is between any two that do not."""
    monkeypatch.setattr(history_patience, "SILENT_IN_A_PASS_MAX", 5)
    names = [f"dashboard_chat-{n}.jsonl" for n in range(20)]
    for name in names:
        (tmp_path / name).write_bytes(_bytes(_head(), _row(0)))
        with open(tmp_path / name, "rb") as handle:
            history_state_places.last_line(handle, tmp_path / name)
    history_state_places.search_later(tmp_path)
    order = [e.name for e in os.scandir(tmp_path) if e.name in names]
    silent = {name for at, name in enumerate(order) if not answering or at % 2}
    asked = _silent_stat(monkeypatch, silent, held)
    monkeypatch.setattr(history_state_places, "time", _Clock())
    done: list[str] = []
    history_state_places.search_rest(tmp_path, done.append, lambda: False)
    assert len(silent & set(asked)) == (5 if answering else history_patience.SILENT_MAX)
    assert len(done) == (5 if answering else 0)
    assert history_state_places.load(tmp_path).later


@pytest.mark.skipif(os.name == "nt", reason="Windows replaces no open file")
@pytest.mark.parametrize("before", ["_search", "load"])
@pytest.mark.parametrize("link", [False, True])
def test_a_search_of_a_file_that_was_replaced_meanwhile_is_not_noted(
    tmp_path, monkeypatch, link, before
) -> None:
    """*before* is what the reader of the open file calls next when the file is replaced."""
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    if link:  # as a backup keeps the old file
        os.link(path, tmp_path / "backup")
    real = getattr(history_state_places, before)

    def replaced_first(*args: Any) -> Any:
        monkeypatch.setattr(history_state_places, before, real)
        fresh = tmp_path / "fresh"
        fresh.write_bytes(_bytes(_head(memory_mode="incognito"), _row(0)))
        replace_with_retry(fresh, path)
        return real(*args)

    monkeypatch.setattr(history_state_places, before, replaced_first)
    with open(path, "rb") as handle:
        assert history_state_places.last_line(handle, path) is not None
    if not link or before == "_search":  # else its links were counted after that: save sees it
        assert path.name not in history_state_places.load(tmp_path).seen
    history_state_places.save(tmp_path)
    kept = history_state_places.places_path(tmp_path)
    assert not kept.exists() or path.name.encode() not in kept.read_bytes()
    assert _state(log) == {}


@pytest.mark.skipif(os.name == "nt", reason="a link needs a right there")
@pytest.mark.parametrize("whole", [False, True])
def test_a_save_keeps_a_linked_chat_and_one_that_is_being_replaced(
    tmp_path, searched, whole
) -> None:
    log = _log(tmp_path / "sessions")
    path = _with_lines(log, _QUEUE)
    away = tmp_path / "away.jsonl"
    replace_with_retry(path, away)
    path.symlink_to(away)
    other = _with_lines(log, _QUEUE, "dashboard:stays")
    _state(log, "dashboard:stays")
    if not whole:
        history_state_places.save(log._dir)
    _state(log)
    fresh = tmp_path / "fresh"
    fresh.write_bytes(_bytes(_head(), _row(0)))
    with open(fresh, "rb") as handle:
        history_state_places.replaced(other, handle.fileno())
    history_state_places.save(log._dir)  # before the rename
    assert path.name.encode() in history_state_places.places_path(log._dir).read_bytes()
    replace_with_retry(fresh, other)
    before = len(searched)
    assert _state(log, "dashboard:stays") == {}
    _restart()
    assert _state(_log(log._dir)) == _QUEUE
    assert 0 not in searched[before:]  # a rename may change the stamp: only the end is looked at


@pytest.mark.parametrize("whole", [False, True])
def test_a_save_leaves_out_a_chat_that_is_another_file_by_now(tmp_path, whole) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    _with_lines(log, _QUEUE, "dashboard:stays")
    _state(log, "dashboard:stays")
    if not whole:
        history_state_places.save(tmp_path)
    _state(log)
    fresh = tmp_path / "fresh"
    fresh.write_bytes(_bytes(_head(memory_mode="incognito"), _row(0)))
    replace_with_retry(fresh, path)
    history_state_places.save(tmp_path)
    kept = history_state_places.places_path(tmp_path).read_bytes()
    assert path.name.encode() not in kept and b"stays" in kept
    assert _state(log) == {}


def test_an_index_folder_that_leads_out_is_not_touched(tmp_path) -> None:
    home, outside = tmp_path / "sessions", tmp_path / "outside"
    home.mkdir(), outside.mkdir()
    kept = outside / history_state_places.PLACES_FILENAME
    kept.write_bytes(b"mine")
    make_dir_link(home / ".index", outside)
    log = _log(home)
    path = _with_lines(log, _QUEUE)
    assert _state(log) == _QUEUE
    history_state_places.save(home)
    history_state_places.forget(home, [path.name])
    assert _state(log) == _QUEUE
    assert kept.read_bytes() == b"mine" and [p.name for p in outside.iterdir()] == [kept.name]


@pytest.mark.parametrize("linked", ["home", "sessions"])
def test_a_sessions_folder_behind_a_link_keeps_its_places(tmp_path, searched, linked) -> None:
    real, link = tmp_path / "real", tmp_path / "link"
    (real / "sessions").mkdir(parents=True)
    make_dir_link(link, real if linked == "home" else real / "sessions")
    folder = link / "sessions" if linked == "home" else link
    log = _log(folder)
    path = _with_lines(log, _QUEUE)
    assert _state(log) == _QUEUE and len(searched) == 1
    history_state_places.save(folder)
    kept = real / "sessions" / ".index" / history_state_places.PLACES_FILENAME
    assert path.name.encode() in kept.read_bytes()
    history_state_places._folders.clear()  # the next start
    assert _state(_log(folder)) == _QUEUE and len(searched) == 1
    history_state_places.forget(folder, [path.name])
    assert path.name.encode() not in kept.read_bytes()


def test_a_read_on_the_loop_searches_no_file(tmp_path, monkeypatch, searched) -> None:
    """Not a small one either, and not the bytes that were added to one."""

    def on_the_loop() -> tuple[dict, bool]:
        log._invalidate_cache(KEY)
        with history_state_places.without_a_search():
            return log.get_metadata_status(KEY)

    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    with monkeypatch.context() as patch:  # the position file is not read there either
        patch.setattr(history_state_places, "_on_disk", lambda _folder: pytest.fail("read"))
        assert on_the_loop() == ({}, False)
    assert searched == []
    assert _state(log) == _QUEUE and len(searched) == 1
    assert on_the_loop()[0]["queued_prompts"] == _QUEUE["queued_prompts"]

    with open(path, "ab") as out:
        out.write(_bytes(_row(20)))
    assert on_the_loop() == ({}, False) and len(searched) == 1
    assert _state(log) == _QUEUE and len(searched) == 2

    log.update_metadata(KEY, {"title": "New"})  # this writer notes the file it puts there
    assert on_the_loop()[0]["title"] == "New" and len(searched) == 2

    fresh = tmp_path / "fresh"
    fresh.write_bytes(path.read_bytes())
    replace_with_retry(fresh, path)
    assert on_the_loop() == ({}, False) and len(searched) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before the last read off the loop", "after it"])
async def test_a_resume_of_a_chat_replaced_meanwhile_searches_nothing_on_the_loop(
    tmp_path, monkeypatch, when
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    log = state.conversation_log
    path = _with_lines(log, _QUEUE)
    loop, on_loop = threading.get_ident(), []
    name = "get_metadata_status" if when == "after it" else "read_messages_chained"
    search, read = history_state_places._search, getattr(log, name)

    def noted_search(*args: Any) -> Any:
        on_loop.append(threading.get_ident() == loop)
        return search(*args)

    def replaced_after(key: str) -> Any:
        got = read(key)
        if threading.get_ident() != loop:
            fresh = path.with_suffix(".new")
            fresh.write_bytes(path.read_bytes() + _bytes(_row(20)))  # as another process does
            replace_with_retry(fresh, path)
        return got

    monkeypatch.setattr(history_state_places, "_search", noted_search)
    monkeypatch.setattr(log, name, replaced_after)
    async with TestClient(TestServer(_make_app(state))) as client:
        answer = await client.post("/api/chat/slots/chat-1/resume", json={"key": KEY})
        body = await answer.json()
    assert on_loop and not any(on_loop)
    if when == "after it":
        assert (answer.status, body["code"]) == (409, "resume_conflict")
        assert "chat-1" not in state._slots
    else:
        assert answer.status == 200 and "chat-1" in state._slots


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["same", "recreated", "deleted", "deleted, never dated"])
async def test_a_resume_whose_first_check_reads_nothing_compares_at_the_next(
    tmp_path, monkeypatch, then
) -> None:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    log = state.conversation_log
    path = _with_lines(log, {})
    if then == "deleted, never dated":
        undated = _head()
        del undated["created_at"]
        path.write_bytes(_bytes(undated, _row(0)))
    loop, read, checks = threading.get_ident(), log.get_metadata_status, []

    def status(key: str) -> Any:
        if threading.get_ident() != loop:
            return read(key)
        checks.append(key)
        if len(checks) > 1:
            return read(key)
        if then == "recreated":
            path.write_bytes(_bytes(_head(created_at="2026-12-02T09:00:00+00:00"), _row(30)))
        elif then.startswith("deleted"):
            path.unlink()
        return {}, False

    monkeypatch.setattr(log, "get_metadata_status", status)
    async with TestClient(TestServer(_make_app(state))) as client:
        answer = await client.post("/api/chat/slots/chat-1/resume", json={"key": KEY})
        body = await answer.json()
    assert len(checks) >= 2
    if then == "same":
        assert answer.status == 200 and "chat-1" in state._slots
    else:
        assert (answer.status, body["code"]) == (409, "resume_conflict")
        assert "chat-1" not in state._slots


def test_an_import_reads_line_0_and_notes_no_file_of_its_own(tmp_path, searched) -> None:
    log = _log(tmp_path)
    path = _with_lines(log, _QUEUE)
    header = _read_header(path)
    assert header is not None and "queued_prompts" not in header[0] and searched == []
    _replace_header(path, {**header[0], "project": "/new"}, header[1])
    assert history_state_places._folders == {}
    assert _state(log) == _QUEUE


def test_carried_results_are_for_rows_before_them_only() -> None:
    def row(mid: Any, *carried: tuple[str, str]) -> dict[str, Any]:
        rows = {name: {"tool_output": text} for name, text in carried}
        return history_late_results.carrying({"role": "assistant", "meta": {"mid": mid}}, rows)

    on = history_late_results.carried_on
    assert set(on([row("a"), row("b", ("a", "x"), ("z", "x"))])) == {"z"}
    # A later row of the same id is another call: it takes nothing that came before it.
    assert set(on([row("b", ("a", "x")), row("a")])) == {"a"}
    assert set(on([row(["odd"]), row({"odd": 1}, ("a", "x"))])) == {"a"}
