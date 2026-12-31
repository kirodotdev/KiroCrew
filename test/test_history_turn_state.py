"""The small file that keeps what every turn changes, so the transcript is not copied.

A lost, damaged or old state file may cost one "interrupted" notice or a slightly older
place in a list. It must never hide a message, loosen a chat's privacy, reopen a closed
chat or make a finished turn look cut. These tests put each such file beside a real
transcript and read it the way every reader does, ``ConversationLog.get_metadata``.
"""

from __future__ import annotations

import ast
import json
import ntpath
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from chat_test_helpers import _make_state

import kiro_crew
from conftest import requires_symlinks
from kiro_crew import history_turn_state
from kiro_crew.dashboard.chat_persistence import _rehydrate_slot_from_history, _save_slot_to_history
from kiro_crew.history import ConversationLog
from kiro_crew.testing.links import make_dir_link

KEY = "dashboard:chat-1"
_BORN = "2026-12-01T09:00:00+00:00"
_EARLIER = "2026-12-01T09:00:01+00:00"
_LATER = "2026-12-01T09:05:00+00:00"
_RESTART_KIND = "gateway_restart_interruption"


def _row(mid: str, role: str, text: str, **meta: Any) -> dict[str, Any]:
    return {"role": role, "content": text, "ts": _EARLIER, "meta": {"mid": mid, **meta}}


_ROWS = [_row("m-1", "user", "hi"), _row("m-2", "assistant", "hello", turn_end=True)]


@pytest.fixture
def log(tmp_path: Path) -> ConversationLog:
    return ConversationLog(base_dir=tmp_path)


def _transcript(log: ConversationLog, rows: list[dict] = _ROWS, **line: Any) -> Path:
    head = {"_type": "metadata", "created_at": _BORN, "last_user_at": _EARLIER, **line}
    path = log._path(KEY)
    path.write_text("".join(json.dumps(r) + "\n" for r in [head, *rows]), encoding="utf-8")
    return path


def _state(path: Path, **fields: Any) -> Path:
    file = history_turn_state.state_file(path.parent, path.stem)
    file.parent.mkdir(exist_ok=True)
    file.write_text(json.dumps({"v": 1, "created_at": _BORN, **fields}), encoding="utf-8")
    return file


def test_a_reader_gets_the_newest_time_and_the_running_turn(log) -> None:
    path = _transcript(log)
    _state(
        path,
        last_user_at=_LATER,
        turn={"generation": 3, "mid": "m-3", "ts": _LATER, "after_mid": "m-2"},
    )

    meta = log.get_metadata(KEY)

    assert meta["last_user_at"] == _LATER
    assert meta["turn_in_flight_generation"] == 3
    running = {"mid": "m-3", "ts": _LATER, "after_mid": "m-2", "over_at": ""}
    assert meta["turn_in_flight_anchor"] == running
    # The transcript itself still says what it said.
    assert json.loads(path.read_text().splitlines()[0])["last_user_at"] == _EARLIER


@pytest.mark.parametrize(
    "damage",
    [
        b"",
        b"{",
        b"[]",
        b"null",
        b"\xff\xfe",
        b"[" * 100_000,
        b'{"v": 2, "created_at": "2026-12-01T09:00:00+00:00", "last_user_at": "2026-12-01T09:05:00"}',
        b'{"v": 1, "last_user_at": "2026-12-01T09:05:00+00:00"}',
        b'{"v": 1, "created_at": "2025-01-01T00:00:00+00:00", "turn": {"generation": 3}}',
    ],
    ids=["empty", "torn", "list", "null", "not-text", "deep", "version", "no-birth", "other-chat"],
)
def test_a_file_that_is_not_this_chats_adds_nothing(log, damage) -> None:
    path = _transcript(log)
    before = log.get_metadata(KEY)
    _state(path).write_bytes(damage)

    assert log.get_metadata(KEY) == before


@pytest.mark.parametrize(
    "fields",
    [
        {"last_user_at": "2026-11-01T00:00:00+00:00"},
        {"last_user_at": "9999-12-31T23:59:59+00:00"},
        {"last_user_at": "0000-00-00"},
        {"last_user_at": 10**400},
        {"last_user_at": ["x"]},
        {"turn": {"generation": True}},
        {"turn": {"generation": -1}},
        {"turn": {"generation": "3"}},
        {"turn": []},
        {"people": {"p": 1.0}},
        {"memory_mode": "persistent", "closed": False, "title": "Other", "last_consolidated": 99},
    ],
)
def test_nothing_but_a_newer_time_or_a_running_turn_is_taken(log, fields) -> None:
    """The file is writable by an agent, so it can change no other fact about a chat."""
    path = _transcript(log, memory_mode="temporary", closed=True, title="Mine")
    before = log.get_metadata(KEY)
    _state(path, **fields)

    assert log.get_metadata(KEY) == before


def test_a_backup_put_back_under_a_newer_state_is_read_as_it_was(log) -> None:
    """The state names a time after the transcript was written and a row it does not hold."""
    path = _transcript(log)
    old = 1_790_000_000.0
    os.utime(path, (old, old))
    after = "2026-12-20T00:00:00+00:00"
    _state(path, last_user_at=after, turn={"generation": 9, "mid": "m-9", "after_mid": "m-8"})

    meta = log.get_metadata(KEY)

    assert meta["last_user_at"] == _EARLIER
    assert not history_turn_state.anchor_holds(meta["turn_in_flight_anchor"], _ROWS)


@pytest.mark.parametrize(
    ("anchor", "cut"),
    [
        ({"mid": "m-3", "after_mid": "m-2"}, True),
        # The opener was not saved, but the row before it says it is this transcript.
        ({"mid": "m-lost", "after_mid": "m-2"}, True),
        # A Regenerate opens on an older row, whose finished reply comes after it.
        ({"mid": "m-1", "after_mid": "m-2"}, True),
        # The turn ended and only the clear was lost.
        ({"mid": "m-1", "after_mid": ""}, False),
        ({"mid": "m-9", "after_mid": "m-8"}, False),
        # The rows that ended it are named ahead of their save: they landed, or did not.
        ({"mid": "m-3", "after_mid": "m-2", "over_at": "m-3"}, False),
        ({"mid": "m-3", "after_mid": "m-2", "over_at": "m-4"}, True),
    ],
    ids=[
        "running",
        "opener-lost",
        "regenerate",
        "ended",
        "other-transcript",
        "last-row-landed",
        "last-row-lost",
    ],
)
def test_a_restart_says_interrupted_only_for_a_turn_that_was_cut(tmp_path, anchor, cut) -> None:
    state = _make_state(tmp_path)
    log = state.conversation_log
    assert log is not None
    rows = [*_ROWS, _row("m-3", "user", "more")] if anchor["mid"] == "m-3" else _ROWS
    file = _state(_transcript(log, rows), turn={"generation": 4, "ts": _LATER, **anchor})

    slot = _rehydrate_slot_from_history(state, "chat-1")

    assert slot is not None
    kinds = [(m.get("meta") or {}).get("kind") for m in slot.messages]
    assert kinds.count(_RESTART_KIND) == int(cut)
    assert [m["content"] for m in slot.messages if m["role"] == "user"] == [
        r["content"] for r in rows if r["role"] == "user"
    ]
    # Said once: the next save takes the marker away.
    assert slot._dirty
    assert _save_slot_to_history(state, slot)
    assert not file.exists()


def test_a_cut_turn_on_a_message_cancelled_before_is_still_said_to_be_cut(tmp_path) -> None:
    """The first try was cancelled with no answer, so its end is marked on the message itself."""
    state = _make_state(tmp_path)
    log = state.conversation_log
    assert log is not None
    path = _transcript(log, [*_ROWS, _row("m-3", "user", "more", turn_end=True)])
    _state(path, turn={"generation": 4, "mid": "m-3", "ts": _LATER, "after_mid": "m-2"})

    slot = _rehydrate_slot_from_history(state, "chat-1")

    assert slot is not None
    assert slot.messages[-1]["meta"]["kind"] == _RESTART_KIND


def test_a_long_turn_whose_first_row_left_the_window_is_still_said_to_be_cut(tmp_path) -> None:
    state = _make_state(tmp_path)
    log = state.conversation_log
    assert log is not None
    tools = [_row(f"t-{i}", "tool", f"read page {i}", done=True) for i in range(520)]
    path = _transcript(log, [*_ROWS, _row("m-3", "user", "read it all"), *tools])
    _state(path, turn={"generation": 4, "mid": "m-3", "ts": _LATER, "after_mid": "m-2"})

    slot = _rehydrate_slot_from_history(state, "chat-1")

    assert slot is not None and slot._disk_older_count > 0
    assert slot.messages[-1]["meta"]["kind"] == _RESTART_KIND


def test_an_older_apps_marker_on_the_line_still_counts(log) -> None:
    """After an upgrade in the middle of a turn the first line holds the newer truth."""
    path = _transcript(log, turn_in_flight_generation=7)
    _state(path, turn={"generation": 2, "mid": "m-1", "after_mid": ""})

    meta = log.get_metadata(KEY)

    assert meta["turn_in_flight_generation"] == 7
    assert "turn_in_flight_anchor" not in meta


def test_a_metadata_write_never_copies_the_state_onto_the_first_line(log) -> None:
    path = _transcript(log)
    _state(path, last_user_at=_LATER, turn={"generation": 3, "mid": "m-1", "after_mid": "m-2"})

    log.update_metadata(KEY, {"title": "New"})

    line = json.loads(path.read_text().splitlines()[0])
    assert line["title"] == "New"
    assert "turn_in_flight_generation" not in line
    assert "turn_in_flight_anchor" not in line
    assert log.get_metadata(KEY)["turn_in_flight_generation"] == 3


def test_a_deleted_chat_takes_its_state_with_it(log) -> None:
    file = _state(_transcript(log), last_user_at=_LATER)

    assert log.delete_session(KEY)

    assert not file.exists()


def test_a_chat_created_again_during_the_delete_keeps_its_own_state(log, monkeypatch) -> None:
    file = _state(_transcript(log))
    real = log._metadata_projection.delete_session

    def _then_created_again(*args: Any, **kwargs: Any) -> Any:
        deleted = real(*args, **kwargs)
        _transcript(log)
        return deleted

    monkeypatch.setattr(log._metadata_projection, "delete_session", _then_created_again)

    assert log.delete_session(KEY)

    assert file.exists()


def test_a_link_where_the_directory_should_be_is_not_written_through(log, tmp_path) -> None:
    path = _transcript(log)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    other = elsewhere / f"{path.stem}.json"
    other.write_text("not this chat's")
    make_dir_link(path.parent / history_turn_state.TURN_STATE_DIR, elsewhere)
    line = path.read_text().splitlines()[0]

    history_turn_state.record(path, line, line, 3, None)
    history_turn_state.record(path, line, line, 0, None)

    assert list(elsewhere.iterdir()) == [other]
    assert other.read_text() == "not this chat's"


@pytest.mark.parametrize(
    "key", ["../../out", "/etc/out", "a/../../out", "..\\..\\out", "C:\\out", "a\0b", "..", "."]
)
def test_no_chat_name_reaches_outside_the_state_folder(tmp_path, key) -> None:
    sessions = tmp_path / "deep" / "er" / "sessions"
    log = ConversationLog(base_dir=sessions)
    log.init()
    path = log._path(key)
    head = json.dumps({"_type": "metadata", "created_at": _BORN, "last_user_at": _EARLIER})
    path.write_text(head + "\n", encoding="utf-8")

    history_turn_state.record(path, head, head, 3, None)

    state = history_turn_state.state_file(path.parent, path.stem)
    assert {file for file in tmp_path.rglob("*") if file.is_file()} == {path, state}
    assert (path.parent, state.parent) == (sessions, sessions / ".turn-state")
    assert log.get_metadata(key)["turn_in_flight_generation"] == 3


def test_a_name_no_file_can_have_reads_as_no_state(tmp_path) -> None:
    path = tmp_path / "a\0b.jsonl"
    line = {"_type": "metadata", "created_at": _BORN}

    history_turn_state.record(path, json.dumps(line), json.dumps(line), 3, None)
    history_turn_state.record(path, json.dumps(line), json.dumps(line), 0, None)

    assert history_turn_state.overlay(line, path) is line
    assert [file for file in tmp_path.rglob("*") if file.is_file()] == []


@pytest.mark.parametrize("folder", ["D:\\", "D:\\s", "\\\\host\\share", "\\\\host\\share\\"])
def test_a_folder_that_is_a_whole_disk_or_share_holds_its_files(monkeypatch, folder) -> None:
    """A drive's root ends in a separator and a share's may not."""
    monkeypatch.setattr(history_turn_state, "os", SimpleNamespace(path=ntpath, sep="\\"))

    inside = history_turn_state._inside(folder, "a.jsonl")

    assert inside == folder.rstrip("\\") + "\\a.jsonl"


def test_a_name_that_leads_out_of_its_folder_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError):
        history_turn_state._inside(tmp_path, os.path.join("..", "a.jsonl"))


def test_a_state_folder_that_is_a_link_is_not_read_through(log, tmp_path) -> None:
    file = _state(_transcript(log), last_user_at=_LATER)
    elsewhere = tmp_path / "elsewhere"
    file.parent.rename(elsewhere)  # rename-ok: fresh tmp dir, no open handle
    make_dir_link(file.parent, elsewhere)

    assert log.get_metadata(KEY)["last_user_at"] == _EARLIER


@requires_symlinks
@pytest.mark.parametrize(("linked", "read"), [("state", _EARLIER), ("transcript", _LATER)])
def test_only_a_linked_state_file_is_ignored(log, tmp_path_factory, linked, read) -> None:
    """A transcript that is a link is followed, as every other reader of it does."""
    path = _transcript(log)
    state = _state(path, last_user_at=_LATER)
    file = state if linked == "state" else path
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    file.rename(elsewhere / file.name)  # rename-ok: fresh tmp dir, no open handle
    file.symlink_to(elsewhere / file.name)

    assert log.get_metadata(KEY)["last_user_at"] == read


@pytest.mark.parametrize("linked", ["crew", "crew/sessions"])
def test_a_data_home_or_sessions_folder_on_another_disk_keeps_its_state(
    tmp_path, tmp_path_factory, linked
) -> None:
    """Moving either and leaving a link is normal use: written and read as before."""
    other_disk = tmp_path_factory.mktemp("disk") / "moved"
    (other_disk if linked == "crew/sessions" else other_disk / "sessions").mkdir(parents=True)
    (tmp_path / linked).parent.mkdir(exist_ok=True)
    make_dir_link(tmp_path / linked, other_disk)
    log = ConversationLog(base_dir=tmp_path / "crew" / "sessions")
    path = _transcript(log)
    line = path.read_text(encoding="utf-8").splitlines()[0]
    newer = json.dumps({**json.loads(line), "last_user_at": _LATER})

    history_turn_state.record(path, line, newer, 3, {"mid": "m-1"})

    read = log.get_metadata(KEY)
    assert (read["last_user_at"], read["turn_in_flight_generation"]) == (_LATER, 3)
    history_turn_state.ends_with(path, _row("m-9", "assistant", "bye"))
    assert log.get_metadata(KEY)["turn_in_flight_anchor"]["over_at"] == "m-9"
    history_turn_state.record(path, line, line, 0, None)
    assert log.get_metadata(KEY)["last_user_at"] == _EARLIER


def test_one_function_reads_the_state_and_only_the_save_writes_it() -> None:
    """Anything else would have to repeat every check above. So no other module calls more
    than ``overlay``, the save's two writers and the pure helpers, or spells the folder's name."""
    root = Path(kiro_crew.__file__).parent
    own = root / "history_turn_state.py"
    recorders, readers, spelled, private = set(), set(), set(), set()
    for file in root.rglob("*.py"):
        text = file.read_text(encoding="utf-8")
        if file == own or "turn_state" not in text and ".turn-state" not in text:
            continue
        name = file.relative_to(root).as_posix()
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and node.value == history_turn_state.TURN_STATE_DIR:
                spelled.add(name)
            if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name):
                continue
            if node.value.id.lstrip("_") != "history_turn_state":
                continue
            if node.attr in ("record", "ends_with"):
                recorders.add(name)
            elif node.attr == "overlay":
                readers.add(name)
            elif node.attr.startswith("_"):
                private.add(name)
    assert recorders == {"dashboard/chat_persistence_parts/save_transaction.py"}
    # The second reads a line it already has in hand, without a ``ConversationLog``.
    assert readers == {"history.py", "messaging/sessions_view.py"}
    assert (spelled, private) == (set(), set())
