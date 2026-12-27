"""``/close`` and ``/reopen`` of a chat with an old ``dashboard_dashboard_<name>`` copy.

The session listing names only the newer of the two files. The chat's own file answers for
the chat; the copy may only stop a reopen that would hide what it alone holds.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from chat_test_helpers import _make_state
from test_crew_api_chat_close import (  # noqa: F401 -- fixture
    CLOSED,
    OPEN,
    _chat,
    _close,
    _damage,
    _do,
    _files,
    _id,
    _ids,
    _refusal,
    _reopen,
    _saved,
    _unchanged,
    _world,
)

from kiro_crew.dashboard import chat_handlers, crew_api_closed_chats


@pytest.fixture
def state(tmp_path):
    made = _make_state(tmp_path)
    made.sessions.remove = AsyncMock()
    return made


def _newer_copy(state, key: str, more: str = "", **line: Any) -> tuple[Path, Path]:
    """Add an old ``dashboard_dashboard_<name>`` copy of *key*'s saved chat, newer than the
    chat's own file, which gets one more message. The copy's line takes the fields *line*
    and, with *more*, the copy gets that message."""
    mine = state.conversation_log._path(key)
    copy = mine.with_name(f"dashboard_{mine.name}")
    meta, *rows = [json.loads(line) for line in mine.read_text(encoding="utf-8").splitlines()]
    last = {**rows[-1], "role": "user"}

    def _write(path: Path, head: dict[str, Any], text: str) -> None:
        added = {**last, "content": text, "meta": {"mid": f"m-{text.replace(' ', '-')}"}}
        path.write_text(
            "".join(json.dumps(row) + "\n" for row in (head, *rows, *([added] if text else []))),
            encoding="utf-8",
        )

    old_line = {name: value for name, value in meta.items() if name != "tab_id"}
    _write(copy, {**old_line, **line}, more)
    _write(mine, meta, "only in its own")
    at = copy.stat().st_mtime
    os.utime(mine, (at - 100, at - 100))
    return mine, copy


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "line",
    [
        {},
        {"created_at": "2020-01-01T00:00:00+00:00"},
        {"tab_id": "f" * 12},
        {"linked_session_key": "dashboard:chat-1-100"},
        {"rows_before_window": 4, "title_refresh_mark": 2},
    ],
    ids=["same-line", "made-earlier", "own-tab-id", "links-to-itself", "counts"],
)
async def test_a_chat_with_a_newer_old_copy_reopens_from_its_own_file(state, line) -> None:
    """The listing names the copy. The chat keeps its id, its own file is read, marked open
    and saved, and the copy stays as it is."""
    _chat(state, "chat-1-100")
    chat = _id("dashboard:chat-1-100")
    await _do(state, _close(chat))
    mine, copy = await asyncio.to_thread(_newer_copy, state, "dashboard:chat-1-100", **line)
    before = _files(state)

    listed, again = await _do(state, CLOSED, _close(chat))
    assert _ids(listed) == [chat]
    assert (again[0], again[1]["already_closed"]) == (200, True)
    assert _files(state) == before

    back, opened = await _do(state, _reopen(chat), OPEN)
    assert (back[0], back[1].get("already_open")) == (200, False), back
    assert _ids(opened) == [chat]
    slot = state._slots["chat-1-100"]
    assert [row["content"] for row in slot.messages][-1] == "only in its own"
    # What a start reads: the chat is open there before its next save.
    assert "closed" not in state.conversation_log.get_metadata("dashboard:chat-1-100")

    slot.append("user", "after the reopen", "msg msg-u")
    assert await chat_handlers.save_slot_off_loop(state, slot, best_effort=False)
    assert "after the reopen" in mine.read_text(encoding="utf-8")
    assert copy.read_bytes() == before[copy.name]


@pytest.mark.asyncio
async def test_a_copy_with_a_message_of_its_own_keeps_the_chat_closed(state) -> None:
    """Either file opened alone would hide what only the other holds."""
    chat = await asyncio.to_thread(_saved, state, "dashboard:chat-2-1", closed=True, closed_at=1.0)
    await asyncio.to_thread(_newer_copy, state, "dashboard:chat-2-1", "only in the copy")

    closed, back = await _unchanged(state, _close(chat), _reopen(chat))

    assert (closed[0], closed[1]["already_closed"]) == (200, True)
    assert _refusal(back) == (409, "chat_not_reopenable")


def _beside(state, stem: str, folder: str, name: str = "{}.json", text: str = "{}\n") -> None:
    path = state.conversation_log._dir / folder / name.format(stem)
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _rewrite(path: Path, change: Any) -> None:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    path.write_text("".join(json.dumps(row) + "\n" for row in change(rows)), encoding="utf-8")


def _alternate_reply(state, _mine: Path, copy: Path) -> None:
    """The copy alone keeps the other version of a reply."""
    other = {"variants": [{"content": "another answer"}, {"content": "words of the user"}]}
    _rewrite(copy, lambda rows: [*rows[:-1], {**rows[-1], **other, "variant_idx": 1}])


def _in_an_earlier_file(state, mine: Path, copy: Path) -> None:
    """The copy starts with what the chat's tab saved in an earlier file."""
    log, tab = state.conversation_log, {"tab_id": "a" * 12}
    log.append("dashboard:chat-1-9", "user", "said in the earlier file")
    log.update_metadata("dashboard:chat-1-9", tab)
    log.update_metadata("dashboard:chat-2-1", tab)
    earlier = log._path("dashboard:chat-1-9").read_text(encoding="utf-8").splitlines()[1:]
    _rewrite(copy, lambda rows: [rows[0], *map(json.loads, earlier), *rows[1:]])


def _in_the_archive(state, mine: Path, _copy: Path) -> None:
    """The chat's own file has moved its first message to its archive."""
    head = json.dumps({"_type": "archive", "reason": "rotate", "count": 1}) + "\n"
    first = mine.read_text(encoding="utf-8").splitlines(keepends=True)[1]
    _beside(state, mine.stem, "archive", "{}__20261201-000000.jsonl", head + first)
    _rewrite(mine, lambda rows: [rows[0], *rows[2:]])


def _in_a_second_copy(_state, _mine: Path, copy: Path) -> None:
    """The listed copy adds nothing; an older one, which no listing names, does."""
    copy.with_name(f"dashboard_{copy.name}").write_bytes(copy.read_bytes())
    _rewrite(copy, lambda rows: [*rows, {**rows[-1], "content": "only in the older copy"}])


def _linked_elsewhere(_state, _mine: Path, copy: Path) -> None:
    """The same, for a copy that is linked to a channel's chat."""
    copy.with_name(f"dashboard_{copy.name}").write_bytes(copy.read_bytes())
    _first_line(linked_session_key="slack:C1:1.2")(_state, _mine, copy)


def _another_model(_state, mine: Path, copy: Path) -> None:
    """The copy follows the default model, the chat's own file a picked one."""
    for path, model in ((mine, "picked"), (copy, "")):
        _rewrite(path, lambda rows, model=model: [{**rows[0], "model": model}, *rows[1:]])


def _first_line(**fields: Any) -> Any:
    def _put(_state, _mine: Path, copy: Path) -> None:
        _rewrite(copy, lambda rows: [{**rows[0], **fields}, *rows[1:]])

    return _put


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "differ",
    [
        lambda _state, _mine, copy: _rewrite(copy, lambda rows: [*rows, rows[-1]]),
        lambda _state, _mine, copy: copy.write_bytes(copy.read_bytes()[:-9]),
        _alternate_reply,
        _in_an_earlier_file,
        _in_the_archive,
        _in_a_second_copy,
        _linked_elsewhere,
        lambda _state, _mine, copy: _rewrite(copy, lambda rows: rows[1:]),
        lambda state, _mine, copy: _beside(
            state, copy.stem, "archive", "{}__20261201-000000.jsonl"
        ),
        lambda state, _mine, copy: _beside(state, copy.stem, ".threads"),
        lambda state, _mine, copy: _beside(state, copy.stem, ".turn-state"),
        _first_line(queued_prompts=[{"text": "still waiting"}]),
        _first_line(title="a name of its own"),
        _another_model,
        _first_line(color_index=0),
        _first_line(a_field_nobody_knows=1),
    ],
    ids=[
        "one-more-message",
        "cut-short",
        "alternate-reply",
        "in-an-earlier-file",
        "in-the-archive",
        "in-a-second-copy",
        "linked-elsewhere",
        "no-first-line",
        "archive-of-the-copy",
        "threads-of-the-copy",
        "turn-state-of-the-copy",
        "queued-message",
        "title",
        "another-model",
        "first-color",
        "unknown-field",
    ],
)
async def test_a_copy_that_may_hold_more_stops_the_reopen_and_the_answer_says_what_to_do(
    state, differ
) -> None:
    """Also when the chat holds the same message in another file. No file changes, and once
    the copy is moved away the chat opens."""
    key = "dashboard:chat-2-1"
    chat = await asyncio.to_thread(_saved, state, key, closed=True, closed_at=1.0)
    mine, copy = await asyncio.to_thread(_newer_copy, state, key)
    await asyncio.to_thread(differ, state, mine, copy)
    at = mine.stat().st_mtime
    for path in copy.parent.glob("dashboard_dashboard_*"):
        os.utime(path, (at + 50 + 50 * path.name.count("dashboard_"),) * 2)

    (back,) = await _unchanged(state, _reopen(chat))
    assert _refusal(back) == (409, "chat_not_reopenable")
    assert f"move {copy.name} out of the sessions folder" in back[1]["error"]["message"]

    copy.rename(copy.with_suffix(".kept"))
    (back,) = await _do(state, _reopen(chat))
    assert back[0] == 200, back
    assert state._slots["chat-2-1"].messages[-1]["content"] == "only in its own"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["same", "own-appended", "copy-goes", "own-goes"])
async def test_a_reopen_answers_for_the_files_as_they_are_after_the_compare(
    state, monkeypatch, change
) -> None:
    key = "dashboard:chat-2-1"
    chat = await asyncio.to_thread(_saved, state, key, closed=True, closed_at=1.0)
    mine, copy = await asyncio.to_thread(_newer_copy, state, key)
    compare = crew_api_closed_chats._may_hold_more
    own_line, *own_rows = mine.read_bytes().splitlines(keepends=True)
    old_line = copy.read_bytes().splitlines(keepends=True)[0]
    # The same messages, and no line end after the last.
    copy.write_bytes(b"".join([old_line, *own_rows]).rstrip(b"\n"))
    mine.write_bytes(b"".join([own_line, *own_rows]).rstrip(b"\n"))
    if change == "own-appended":
        copy.write_bytes(b"".join([old_line, *own_rows]))
        mine.write_bytes(b"".join([own_line, *own_rows[:-1]]))
    at = copy.stat().st_mtime
    os.utime(mine, (at - 100, at - 100))

    def _meanwhile(*args: Any) -> bool:
        if change == "own-appended":
            with open(mine, "ab") as handle:
                handle.write(own_rows[-1])
        elif change != "same":
            (copy if change == "copy-goes" else mine).unlink()
        return compare(*args)

    monkeypatch.setattr(crew_api_closed_chats, "_may_hold_more", _meanwhile)
    (back,) = await _do(state, _reopen(chat))

    assert back[0] == (404 if change == "own-goes" else 200), back
    if back[0] == 200:
        assert state._slots["chat-2-1"].messages[-1]["content"] == "only in its own"


@pytest.mark.asyncio
@pytest.mark.parametrize("unread", ["threads", "copy"])
async def test_a_file_that_cannot_be_looked_at_is_not_taken_for_a_missing_one(
    state, monkeypatch, unread
) -> None:
    """``Path.exists`` says "no" to a failed look on newer Pythons; here on every one."""
    key = "dashboard:chat-2-1"
    chat = await asyncio.to_thread(_saved, state, key, closed=True, closed_at=1.0)
    _mine, copy = await asyncio.to_thread(_newer_copy, state, key, "only in the copy")
    if unread == "threads":
        _rewrite(copy, lambda rows: rows[:-1])
        _beside(state, copy.stem, ".threads")
    hidden = f"{copy.stem}.json" if unread == "threads" else copy.name
    look, compare = os.stat, crew_api_closed_chats.copy_that_may_hold_more

    def _look(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if os.path.basename(os.fspath(path)) == hidden:
            raise PermissionError(13, "Permission denied")
        return look(path, *args, **kwargs)

    def _compare(*args: Any) -> str:
        with monkeypatch.context() as patch:
            patch.setattr(os, "stat", _look)
            patch.setattr(Path, "exists", lambda path: os.path.exists(path))
            return compare(*args)

    monkeypatch.setattr(crew_api_closed_chats, "copy_that_may_hold_more", _compare)
    (back,) = await _unchanged(state, _reopen(chat))
    assert _refusal(back) == (503, "instance_unavailable")


@pytest.mark.asyncio
async def test_an_older_copy_of_any_depth_is_looked_at(state) -> None:
    key = "dashboard:chat-2-1"
    chat = await asyncio.to_thread(_saved, state, key, closed=True, closed_at=1.0)
    _mine, copy = await asyncio.to_thread(_newer_copy, state, key)
    deep = copy.with_name(f"{'dashboard_' * 5}{copy.name}")
    deep.write_bytes(copy.read_bytes() * 2)
    os.utime(deep, (1, 1))

    (back,) = await _unchanged(state, _reopen(chat))
    assert _refusal(back) == (409, "chat_not_reopenable")
    assert f"move {deep.name} out of" in back[1]["error"]["message"]


@pytest.mark.asyncio
async def test_a_chat_with_a_long_name_and_an_old_copy_reopens(state) -> None:
    """A deeper copy's name would be longer than a file name can be."""
    key = "dashboard:chat-2-1-" + "n" * 210
    chat = await asyncio.to_thread(_saved, state, key, closed=True, closed_at=1.0)
    await asyncio.to_thread(_newer_copy, state, key)

    (back,) = await _do(state, _reopen(chat))
    assert back[0] == 200, back


@pytest.mark.asyncio
async def test_a_single_turns_chat_is_found_though_its_old_copy_is_not_marked_closed(
    state,
) -> None:
    key = "dashboard:resp-" + "a" * 32
    chat = await asyncio.to_thread(_saved, state, key, closed=True, closed_at=1.0)
    await asyncio.to_thread(_newer_copy, state, key, closed=False)

    closed, back = await _do(state, _close(chat), _reopen(chat))
    assert (closed[0], back[0]) == (200, 200), (closed, back)


@pytest.mark.asyncio
async def test_while_the_start_opens_the_saved_chats_a_copy_does_not_speak_for_its_chat(
    state,
) -> None:
    """The start opens a chat by its own file, whatever the copy's line says."""
    chat = await asyncio.to_thread(_saved, state, "dashboard:chat-2-1")
    mine, _copy = await asyncio.to_thread(
        _newer_copy, state, "dashboard:chat-2-1", closed=True, closed_at=1.0
    )
    state.restoring_open_slots = True

    (closed,) = await _unchanged(state, _close(chat))
    assert _refusal(closed) == (503, "instance_unavailable")

    # A copy whose chat is gone opens nothing, so every saved chat is accounted for.
    mine.unlink()
    (closed,) = await _unchanged(state, _close(chat))
    assert _refusal(closed) == (404, "not_found")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("spoil", "status", "code"),
    [
        ("copy-private", 404, "not_found"),
        ("own-private", 404, "not_found"),
        ("own-gone", 404, "not_found"),
        ("own-damaged", 503, "instance_unavailable"),
    ],
)
async def test_a_newer_old_copy_opens_only_a_chat_that_would_be_listed_and_saved(
    state, spoil, status, code
) -> None:
    """A chat opened from a copy alone would not be saved: the save takes the missing file
    for a deleted chat."""
    chat = await asyncio.to_thread(_saved, state, "dashboard:chat-2-1")
    mine, copy = await asyncio.to_thread(_newer_copy, state, "dashboard:chat-2-1")
    if spoil == "own-gone":
        mine.unlink()
    elif spoil == "own-damaged":
        _damage(state, "dashboard:chat-2-1")
    else:
        path = copy if spoil == "copy-private" else mine
        line, rest = path.read_text(encoding="utf-8").split("\n", 1)
        line = json.dumps({**json.loads(line), "memory_mode": "incognito"})
        path.write_text(f"{line}\n{rest}", encoding="utf-8")
    at = copy.stat().st_mtime
    os.utime(copy, (at + 100, at + 100))

    closed, back = await _unchanged(state, _close(chat), _reopen(chat))

    assert _refusal(closed) == _refusal(back) == (status, code)


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["copy", "own"])
@pytest.mark.parametrize(
    "change", [{"memory_mode": "incognito"}, {"app": "another-app"}], ids=["private", "an-apps"]
)
async def test_either_line_that_turns_private_before_the_reopen_publishes_is_a_404(
    state, monkeypatch, which, change
) -> None:
    chat = await asyncio.to_thread(_saved, state, "dashboard:chat-2-1", closed=True, closed_at=1.0)
    mine, copy = await asyncio.to_thread(_newer_copy, state, "dashboard:chat-2-1")
    log = state.conversation_log
    read = log.read_messages_chained

    def _changed_meanwhile(key):
        rows = read(key)
        log.update_metadata((copy if which == "copy" else mine).stem, change)
        return rows

    monkeypatch.setattr(log, "read_messages_chained", _changed_meanwhile)
    (back,) = await _do(state, _reopen(chat))

    assert _refusal(back) == (404, "not_found")
    assert state._slots == {}
    assert log.get_metadata(mine.stem).get("closed") is True
