"""The cards answered last, over every Bot's own chat: the tray's "Recently answered" list.

Nothing is kept for it. Each read takes an answer from the one place that has it
(``decision_card_face.answered_face``):

* no turn has read it yet: from the open chat's memory, in its queue or as a steer
  (:func:`waiting_answers`). Its row in the chat's file, if it has one, does not count;
* a turn has read it: its row in the chat's file (:func:`recent_in_chats`).

An answer that waits in a chat that is not open is not listed until that chat is. A chat that
was deleted or rewound has no row, and so no line here.

Read only, and only by the owner's dashboard (``handlers.decision_cards``).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
from collections.abc import Iterator, Set
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from kiro_crew.dashboard.chat_utils_display import _redact_meta_for_role
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_FACE_META_KEY
from kiro_crew.dashboard.decision_card_face import chosen_label
from kiro_crew.dashboard.decision_cards_delivery import _reached_the_turn, _row_epoch
from kiro_crew.dashboard.decision_cards_gate import DECLINED_ANSWER_ID, TYPED_ANSWER_ID
from kiro_crew.dashboard.decision_cards_kept import KEPT_KEY, open_of
from kiro_crew.history_derivation import memory_mode_from_header_line
from kiro_crew.members import DM_SLOT_KEY_PREFIX, member_identity_for_session

#: How many answers the list shows.
RECENT_MAX = 5
#: How much of one chat's end is read for them.
CHAT_READ_MAX = 4 * 1024 * 1024
#: How much one opening reads over all chats. 20 chats with no answer in their last 4 MiB took
#: 0.3 s to read in full, and 0.7 s with a cold disk cache; 50 took up to 2 s.
ALL_READ_MAX = 32 * 1024 * 1024
_BLOCK = 256 * 1024
#: The longest first line that is read for the chat's memory mode.
_HEADER_MAX = 64 * 1024
_FACE_MARK = f'"{DECISION_CARD_FACE_META_KEY}"'.encode()
#: How much of a chat's end is looked at for the time of its last row.
_LAST_ROW_MAX = 64 * 1024
_TS = re.compile(rb'"ts":\s*"([^"\\]{1,64})"')


def _line(meta: Any, slot_key: str, ts: str, waiting: bool) -> dict[str, Any] | None:
    """What the list says of one answer, or None when *meta* is not a card's answer.

    A Bot's own tools can write in its chat's file, which also keeps the queue: a *meta* with a
    bad shape costs its own line only, never the list.
    """
    try:
        return _said(meta, slot_key, ts, waiting)
    except (ValueError, TypeError, RecursionError):
        return None


def _said(meta: Any, slot_key: str, ts: str, waiting: bool) -> dict[str, Any] | None:
    """:func:`_line` for a *meta* of the shape the gateway writes."""
    face = meta.get(DECISION_CARD_FACE_META_KEY) if isinstance(meta, dict) else None
    if not isinstance(face, dict):
        return None
    # The card's page, its pictures and the words the owner typed are not read for it.
    said = {k: face.get(k) for k in ("title", "owner_name", "answers", "chosen")}
    mid = meta.get("mid")
    meta = {**_redact_meta_for_role("user", {DECISION_CARD_FACE_META_KEY: said, "mid": mid})}
    face = meta[DECISION_CARD_FACE_META_KEY]
    chosen = face["chosen"]
    how = {DECLINED_ANSWER_ID: "declined", TYPED_ANSWER_ID: "typed"}.get(chosen, "picked")
    answer = chosen_label(meta) if how == "picked" else ""
    if how == "picked" and not answer:
        return None
    return {
        "slot": slot_key,
        "owner_name": str(face["owner_name"] or ""),
        "title": str(face["title"] or ""),
        "how": how,
        "answer": answer,
        "ts": ts,
        # An id that redaction changes names no row: the time alone finds the answer.
        "mid": mid if isinstance(mid, str) and mid == meta["mid"] and not waiting else "",
        "waiting": waiting,
    }


class _Found(NamedTuple):
    """One line of the list, with what orders it and what tells it apart."""

    at: float
    answer: tuple[str, Any] | None
    line: dict[str, Any]


def _answer_of(entry: dict[str, Any]) -> tuple[str, Any] | None:
    """Which open of which card *entry* answers, when that is of the shape the gateway writes."""
    answer = open_of(entry)
    return answer if answer is not None and isinstance(answer[1], str | None) else None


@dataclass
class _Room:
    """How many bytes may still be read: in this opening of the list, and of the chat at hand."""

    left: int
    chat: int = CHAT_READ_MAX

    def most(self, size: int) -> int:
        return max(0, min(size, self.left, self.chat))

    def spend(self, size: int) -> None:
        self.left -= size
        self.chat -= size


def _lines_from_the_end(fh: BinaryIO, room: _Room) -> Iterator[bytes]:
    """The whole lines at the end of *fh* that *room* has room for, newest first."""
    at = fh.seek(0, os.SEEK_END)
    stop, rest = at - room.most(at), b""
    if stop:
        stop += 1  # room for the look at what stands before the last piece
    while at > stop:
        size = min(_BLOCK, at - stop)
        at -= size
        room.spend(size)
        fh.seek(at)
        rest = fh.read(size) + rest
        # The first piece may be cut; the block before it has its start.
        head, *whole = rest.split(b"\n")
        yield from reversed(whole)
        rest = head
    # Where the read stopped, *rest* is a whole line only if a line ended just before it.
    if at == 0:
        yield rest
    elif room.most(1):
        room.spend(1)
        fh.seek(at - 1)
        if fh.read(1) == b"\n":
            yield rest


def _may_hold_newer(path: Path, than: float, room: _Room) -> bool:
    """Whether a row at the end of *path* is newer than *than*.

    A row is never dated before the one above it, so after the clock was set back the rows are
    newer than the file says.
    """
    with path.open("rb") as fh:
        size = room.most(min(_LAST_ROW_MAX, fh.seek(0, os.SEEK_END)))
        room.spend(size)
        fh.seek(-size, os.SEEK_END)
        # A save can add rows meanwhile: no more is read than was spent.
        stamps = _TS.findall(fh.read(size))
        dated = [_row_epoch({"ts": ts.decode("ascii", "replace")}) for ts in stamps]
    return not dated or max(dated) > than


def _in_chat(path: Path, slot_key: str, room: _Room) -> list[_Found]:
    """The newest answers in the transcript at *path*, newest first."""
    # One open file for both reads: a save puts a new file at *path*, and its mode may differ.
    with path.open("rb") as fh:
        head = fh.readline(room.most(_HEADER_MAX))
        room.spend(len(head))
        # A chat that is not kept for memory is private: its questions show only in it.
        if memory_mode_from_header_line(head) != "persistent":
            return []
        return _newest_in(_lines_from_the_end(fh, room), slot_key)


def _newest_in(lines: Iterator[bytes], slot_key: str) -> list[_Found]:
    """The first :data:`RECENT_MAX` answers in *lines* that a turn has read."""
    found: list[_Found] = []
    for raw in lines:
        if _FACE_MARK not in raw:
            continue
        try:
            row = json.loads(raw)
            if not isinstance(row, dict) or row.get("role") != "user":
                continue
            at = _row_epoch(row)
        except (ValueError, OverflowError, RecursionError):
            continue
        line = _line(row.get("meta"), slot_key, str(row.get("ts") or ""), False)
        if line is None or at == float("inf"):
            continue
        if _reached_the_turn(row["meta"]):
            found.append(_Found(at, _answer_of(row), line))
            if len(found) == RECENT_MAX:
                break
    return found


def private_chats(state: Any) -> set[str]:
    """The open chats that are private, also where their files do not say so yet.

    A save can know it before the chat itself, which takes that mode over a moment later.
    """
    from kiro_crew.dashboard.chat_persistence import pending_slot_memory_mode

    return {
        key
        for key, slot in state._slots.items()
        if slot.memory_mode != "persistent"
        or pending_slot_memory_mode(slot) not in (None, "persistent")
    }


def waiting_answers(state: Any) -> list[_Found]:
    """The answers no turn has read yet, in the Bots' open chats, newest first per chat."""
    from kiro_crew.dashboard.decision_cards_busy import saved_ahead

    store = getattr(state, "_decision_card_store", None)
    given = {
        (rec["card_id"], rec.get("open_id")): rec[KEPT_KEY].get("at")
        for rec in (store.sending() if store is not None else ())
        if rec.get(KEPT_KEY)
    }
    found = []
    for key, slot in state._slots.items():
        if not key.startswith(DM_SLOT_KEY_PREFIX):
            continue
        for entry in reversed([*saved_ahead(slot), *slot._queue]):
            line = _line(entry.get("meta"), key, "", True)
            if line is not None:
                answer = _answer_of(entry)
                at = given.get(answer) if answer is not None else None
                # shortcut: one that its card's record does not have (its chat was closed and
                # opened, or the record had no room) has no time on disk, and stands first.
                found.append(_Found(at if at is not None else float("inf"), answer, line))
    return found


def recent_answers(
    waiting: list[_Found], folder: Path | None, private: Set[str] = frozenset()
) -> list[dict[str, Any]]:
    """The list: the newest of *waiting* and of the answers in *folder*'s chats. Blocking IO.

    A chat in *private* takes no place in it.
    """
    # A deleted Bot's chat can still be open, with an answer in its queue.
    bots = {
        slot_key
        for slot_key in {f.line["slot"] for f in waiting} - private
        if member_identity_for_session(f"dashboard:{slot_key}") is not None
    }
    found = [f for f in waiting if f.line["slot"] in bots]
    if folder is not None:
        found = recent_in_chats(folder, found, private)
    return [f.line for f in _newest(found)]


def _newest(found: list[_Found]) -> list[_Found]:
    return sorted(found, key=lambda f: f.at, reverse=True)[:RECENT_MAX]


def recent_in_chats(folder: Path, found: list[_Found], private: Set[str]) -> list[_Found]:
    """*found*, with the newest answers in the Bots' transcripts in *folder*. Blocking IO.

    The chat written last is read first, and none that can hold no answer newer than the
    :data:`RECENT_MAX` there are. After :data:`ALL_READ_MAX` bytes no chat is read, so the
    list can be shorter than it could be. None in *private* is read.
    """
    prefix, suffix = f"dashboard_{DM_SLOT_KEY_PREFIX}", ".jsonl"
    chats: list[tuple[float, str]] = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.startswith(prefix) and entry.name.endswith(suffix):
                    # A chat deleted just now, or one that cannot be read, costs its own lines only.
                    with contextlib.suppress(OSError):
                        chats.append((entry.stat().st_mtime, entry.name))
    except FileNotFoundError:
        return found
    room = _Room(ALL_READ_MAX)
    for written, name in sorted(chats, reverse=True):
        if room.left <= 0:
            break
        slot_key = name[len("dashboard_") : -len(suffix)]
        if slot_key in private:
            continue
        room.chat = CHAT_READ_MAX
        newest = _newest(found)
        oldest = newest[-1].at if len(newest) == RECENT_MAX else float("-inf")
        with contextlib.suppress(OSError):
            if written <= oldest and not _may_hold_newer(folder / name, oldest, room):
                continue
            # A deleted Bot's chat, or an older generation's, is no Bot's own chat now.
            if member_identity_for_session(f"dashboard:{slot_key}") is None:
                continue
            landed = _in_chat(folder / name, slot_key, room)
            # One that waited when this began, and that a turn has read since: it is listed once.
            read = {f.answer for f in landed if f.answer is not None}
            found = [f for f in found if f.answer not in read] + landed
    return found
