"""A chat's close and its queue, as one line at the end of its transcript.

``closed``, ``closed_at``, ``closed_id`` and ``queued_prompts`` live on a transcript's first
line, so a change to one of them copies the whole conversation. A state line holds all four
as they are after a change, and is only appended::

    {"_type": "metadata", "after": "<sha256 of line 0>", "state": {...}}

The last whole one is right, in place of the four fields on line 0, while its ``after``
matches line 0. When it does not, a release that does not know the line changed line 0 later,
and line 0 is right. A line without its newline never counts (:func:`tears`).

Whoever replaces the file puts the state on line 0 and leaves every state line out
(:func:`folded`, :func:`rows_only`), so none is ever copied, archived or counted as a row.

This release reads and folds the line. It does not write one.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO, Any

#: The fields a state line holds, in the order they are written.
KEYS = ("closed", "closed_at", "closed_id", "queued_prompts")
#: How every state line begins. No message begins so: a message names its ``role`` first.
MARK = b'{"_type": "metadata", "after": "'
_MARK_TEXT = MARK.decode()


def is_line(line: str | bytes) -> bool:
    """Whether *line* of a transcript is a state line, whole or not."""
    return line.startswith(MARK) if isinstance(line, bytes) else line.startswith(_MARK_TEXT)


def digest(head: bytes) -> str:
    """What a state line's ``after`` holds for the first line *head*."""
    return hashlib.sha256(head.rstrip(b"\r\n")).hexdigest()


def parsed(line: bytes) -> dict[str, Any] | None:
    """The state line *line*, or None when it is torn or says nothing usable."""
    if not line.startswith(MARK) or not line.endswith(b"\n"):
        return None
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return record if isinstance(record.get("state"), dict) else None


def with_state(line: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """The first line *line* with the four fields as *state* has them."""
    kept = {key: value for key, value in line.items() if key not in KEYS}
    return {**kept, **{key: state[key] for key in KEYS if key in state}}


def _applied(head: bytes, record: dict[str, Any] | None) -> dict[str, Any] | None:
    """What *record* says of a transcript whose first line is *head*, or None."""
    if record is None or record.get("after") != digest(head):
        return None
    state: dict[str, Any] = record["state"]
    return state


def overlay(line: dict[str, Any], handle: IO[Any], path: Path) -> dict[str, Any]:
    """*line*, the first line just read from *handle*, with the chat's current state.

    From the same open file, so a writer that replaces *path* meanwhile cannot pair an old
    line with a new state. Moves *handle* and leaves it at the start. Raises ``OSError``
    when the file cannot be read. A file whose end was searched before is not searched
    again (``history_state_places``).
    """
    from kiro_crew.history_state_places import last_line

    raw = getattr(handle, "buffer", handle)  # a text handle's bytes are under it
    try:
        record = last_line(raw, path)
        if record is None:
            return line
        raw.seek(0)
        state = _applied(raw.readline(), record)
        return line if state is None else with_state(line, state)
    finally:
        handle.seek(0)


class Unsearched(dict[str, Any]):
    """A first line without the four fields: its file was not searched for a state line yet."""


def overlay_later(line: dict[str, Any], handle: IO[Any], path: Path) -> dict[str, Any]:
    """:func:`overlay` for a pass over every chat, which must not search every file.

    While a start puts the searches off, and when a search fails, the line of a file that was
    not searched comes back as :class:`Unsearched`. It says nothing of the state, so nobody
    takes an old one for it.
    """
    from kiro_crew.history_state_places import put_off

    try:
        if not put_off(getattr(handle, "buffer", handle), path):
            return overlay(line, handle, path)
    except OSError:  # line 0 was read, so the chat is listed all the same
        pass
    handle.seek(0)
    return Unsearched(with_state(line, {}))


def may_find(line: dict[str, Any], path: str) -> bool:
    """Whether *line* came without the chat's state and reading *path* again can bring it."""
    if not isinstance(line, Unsearched):
        return False
    from kiro_crew.history_state_places import may_find

    return may_find(Path(path))


def head_with_state(head: bytes, handle: IO[bytes], path: Path) -> bytes:
    """The first line *head* of the open *handle* as a writer must start from it."""
    from kiro_crew.history_state_places import last_line

    state = _applied(head, last_line(handle, path))
    return head if state is None else _rebuilt(head, state)


def state_of(handle: IO[bytes]) -> dict[str, Any] | None:
    """What the last state line of the open *handle* says, or None. Moves *handle*.

    For a file that is only here for a while, as an import's: nothing is noted of it.
    """
    from kiro_crew.history_state_places import search_once

    record = search_once(handle)
    handle.seek(0)
    return _applied(handle.readline(), record)


def _rebuilt(head: bytes, state: dict[str, Any]) -> bytes:
    try:
        line = json.loads(head)
    except (ValueError, RecursionError):  # a damaged line 0: its writer rebuilds it
        return head
    if not isinstance(line, dict):
        return head
    return (json.dumps(with_state(line, state)) + "\n").encode("utf-8")


def folded(data: bytes) -> bytes:
    """The whole transcript *data* with its state on line 0 and no state line."""
    mark = b"\n" + MARK
    if mark not in data and not tears(data[data.rfind(b"\n") + 1 :]):
        return data
    head, newline, rest = data.partition(b"\n")
    if not newline:  # one line alone is line 0, whatever it holds
        return data
    head += newline
    at = len(data)
    while (at := data.rfind(mark, 0, at)) >= 0:  # the last whole one is right
        record = parsed(data[at + 1 : data.find(b"\n", at + 1) + 1])
        if record is not None:
            state = _applied(head, record)
            head = head if state is None else _rebuilt(head, state)
            break
    return head + b"".join(rows_only([rest]))


def tears(tail: bytes) -> bool:
    """Whether *tail*, what follows a file's last newline, is the start of a state line.

    An append after it would complete it, and a change nobody confirmed would take effect.
    """
    return bool(tail) and (tail.startswith(MARK) or MARK.startswith(tail))


def ends_torn(path: Path) -> bool:
    """Whether *path* ends in a state line without its newline. Reads its last bytes."""
    try:
        with open(path, "rb") as handle:
            size = handle.seek(0, 2)
            if not size:
                return False
            handle.seek(size - 1)
            if handle.read(1) == b"\n":
                return False
            step = 1 << 16
            tail = b""
            at = size
            while at > 0 and b"\n" not in tail:
                at = max(0, at - step)
                handle.seek(at)
                tail = handle.read(size - at)
                step *= 4
            newline = tail.rfind(b"\n")
            return newline >= 0 and tears(tail[newline + 1 :])
    except FileNotFoundError:
        return False


def rows_only(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """*chunks*, the bytes after line 0, without the state lines among them.

    Holds one chunk and the start of one line. Every other byte stays as it is.
    """
    held = b""  # the start of a line that may still turn out to be a state line
    dropping = False  # inside a state line whose newline has not come yet
    fresh = True  # what comes next begins a line
    for chunk in chunks:
        data, held, at = held + chunk, b"", 0
        kept: list[bytes] = []
        while at < len(data):
            if dropping:
                at = data.find(b"\n", at) + 1 or len(data)
                dropping = data[at - 1 : at] != b"\n"
                fresh = not dropping
                continue
            if fresh and data.startswith(MARK, at):
                dropping = True
                continue
            if fresh and MARK.startswith(data[at : at + len(MARK)]):
                held = data[at:]
                break
            following = data.find(b"\n" + MARK, at) + 1
            if not following:
                # A line cut by the end of the chunk is judged with the next one.
                following = data.rfind(b"\n", at) + 1
                if not following or not MARK.startswith(data[following : following + len(MARK)]):
                    kept.append(data[at:])
                    fresh = False
                    break
            kept.append(data[at:following])
            at, fresh = following, True
        if kept:
            yield b"".join(kept)
    # What is still held is a state line cut at its start: it is left out.
