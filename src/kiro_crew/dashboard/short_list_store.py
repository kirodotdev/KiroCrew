"""The short session row: which fields it may carry, and the file the last ones are kept in.

:func:`pick` cuts a slot-list row down to :data:`FIELDS`, what a session list draws
before the live list arrives. A value of another type or past its length is left out,
and so is a default, so an absent field reads as its default.

``<sessions>/.index/open_rows.json`` keeps one short row per open tab for the next start
(:func:`read`, :func:`write`). Its text is display text, redacted in full whatever the
owner's switch says, and each row carries the identity its transcript had
(``ConversationLog.file_identity``), so a row is used only while that file is the one it
describes. The file can also carry the identity of the transcripts' directory
(:func:`directory_identity`), which answers for every row at once: a chat is closed,
deleted or taken off the record by replacing or removing its transcript, and either one
moves the directory's own times. A turn moves those of ``.turn-state/`` in it. The file is a copy that can always be made again: a
reader drops it whole on a wrong version, other redaction rules, more than
:data:`MAX_BYTES`, or bad JSON.

Whoever can write the file could put anything in it, so the fields stop at what a list
draws. No running state, queue, approval, Trust, YOLO, answer option or source link is
in :data:`FIELDS`: a written one could show a grant nobody gave, or steer what the
gateway reads with the owner's credentials.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Final, NamedTuple

from kiro_crew import platform_compat
from kiro_crew.history_files import CacheIdentity, _cache_identity
from kiro_crew.history_turn_state import TURN_STATE_DIR

logger = logging.getLogger(__name__)

#: The transcripts' directory, then the one of their turn state once there is one: four
#: numbers each, in the order of :data:`CacheIdentity`.
DirectoryIdentity = tuple[int, ...]

VERSION: Final = 1
FILE_NAME: Final = "open_rows.json"
#: The most bytes the file may hold: some 4,000 rows. A writer leaves out what does not
#: fit, and a reader opens nothing longer.
MAX_BYTES: Final = 2 * 1024 * 1024

_Check = Callable[[object], Any]


def _text(limit: int) -> _Check:
    return lambda value: value if isinstance(value, str) and len(value) <= limit else None


def _true(value: object) -> bool | None:
    return True if value is True else None


def _whole(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value < 1 << 53 else None


def _one_of(*allowed: str) -> _Check:
    return lambda value: value if isinstance(value, str) and value in allowed else None


_HEX: Final = frozenset("0123456789abcdef")


def _color_hex(value: object) -> str | None:
    if not isinstance(value, str) or len(value) != 7:
        return None
    color = value.lower()
    return color if color[0] == "#" and _HEX.issuperset(color[1:]) else None


def _tags(value: object) -> list[str] | None:
    if not isinstance(value, list) or len(value) > 64:
        return None
    return [tag for tag in value if isinstance(tag, str) and len(tag) <= 128]


def _parent(value: object) -> dict[str, Any] | None:
    """The tree edge the list nests by (``slots_frame._attach_slot_parents``)."""
    if not isinstance(value, dict) or not isinstance(value.get("slot"), str):
        return None
    edge: dict[str, Any] = {"slot": value["slot"][:256], "key": None}
    if isinstance(value.get("key"), str):
        edge["key"] = value["key"][:256]
    if value.get("ancestor") is True:
        edge["ancestor"] = True
    if value.get("via") == "nest":
        edge["via"] = "nest"
    if isinstance(value.get("title"), str) and len(value["title"]) <= 512:
        edge["title"] = value["title"]
    return edge


def _attribution(value: object) -> dict[str, Any] | None:
    """Who started the chat (``shared_crew.attribution.public_attribution``): names only."""
    if not isinstance(value, dict):
        return None
    out: dict[str, Any] = {}
    for field, held in list(value.items())[:16]:
        if isinstance(held, dict):
            flat = {k: v for k, v in list(held.items())[:16] if _short_scalar(k, v)}
            out[str(field)] = flat
        elif _short_scalar(field, held):
            out[field] = held
    return out


def _short_scalar(name: object, value: object) -> bool:
    if not isinstance(name, str) or len(name) > 64:
        return False
    if isinstance(value, str):
        return len(value) <= 512
    return value is None or isinstance(value, (bool, int, float))


#: Every field a short row may carry, with the check its value must pass. ``key`` is the
#: row's place in the file and not one of them.
FIELDS: Final[Mapping[str, _Check]] = {
    # What it is.
    "title": _text(512),
    "agent": _text(256),
    "agent_kind": _one_of("member", "template"),
    "mode": _text(128),
    "surface": _text(128),
    "origin": _text(64),
    "app": _text(128),
    "executor": _one_of("remote"),
    "instance_id": _text(128),
    # What the open chat's composer names. Display only: a send runs on the live slot's.
    "model": _text(256),
    "reasoning_effort": _text(32),
    "history_key": _text(512),
    "linked_session_key": _text(512),
    # Where the list puts it.
    "folder_id": _text(128),
    "pinned": _true,
    "tags": _tags,
    "color_index": _whole,
    "color_hex": _color_hex,
    "color_theme": _text(128),
    "project": _text(4096),
    "created_by": _text(256),
    "parent": _parent,
    # The stamps that keep a row out of the person's own list (``crew_mode.stamp_rows``,
    # ``slack_session_list``). Without them a crew worker would show and then go.
    "crew_mode_root": _true,
    "crew_root": _text(256),
    "mate_root": _text(256),
    "bot_sessions_listed": _true,
    "slack_list_hidden": _true,
    # When, and the last line said.
    "created": _text(64),
    "last_turn_ts": _text(64),
    "last_activity_ts": _text(64),
    "last_message": _text(512),
    "messages": _whole,
    # The message that makes the chat unread for whoever has not seen it, and what keeps
    # its badge off. When each person last read it comes from the store that knows.
    "unread_ts": _text(64),
    "unread_failed": _true,
    "last_agent_ts": _text(64),
    "muted": _true,
    "mutes_opened": _true,
    "attribution": _attribution,
}

#: The stamps above, as a set: the one part of a row that a transcript's own first line
#: cannot tell.
LIST_STAMPS: Final = frozenset(
    {
        "crew_mode_root",
        "crew_root",
        "mate_root",
        "bot_sessions_listed",
        "slack_list_hidden",
        "parent",
    }
)


class SavedRow(NamedTuple):
    """One open tab's last short row and the identity its transcript had then: ``None``,
    with an empty row, for a tab that had no transcript, which no start brings back."""

    stamp: CacheIdentity | None
    row: dict[str, Any]


class Saved(NamedTuple):
    """What the file says: the rows by slot key and, when it was settled while they were
    collected, the identity of the transcripts' directory."""

    rows: dict[str, SavedRow]
    directory: DirectoryIdentity | None = None


#: How long the directory must have been still before its times say so. A change inside
#: the same clock tick as the last one leaves them as they are; ticks are 1 to 16 ms.
SETTLED_NS: Final = 50_000_000
#: The same on a filesystem that keeps whole seconds, or every other one.
SETTLED_COARSE_NS: Final = 2_500_000_000


def pick(row: Mapping[str, Any]) -> dict[str, Any]:
    """The short form of *row*: the fields of :data:`FIELDS` it holds a real value for."""
    out: dict[str, Any] = {}
    for field, check in FIELDS.items():
        value = check(row.get(field))
        # 0 is the default of ``messages`` alone: a colour index of 0 is the first colour.
        if value in (None, "", [], {}) or (field == "messages" and value == 0):
            continue
        out[field] = value
    return out


def order_and_reads(
    *,
    pin_rank: int | None,
    manual_rank: int | None,
    read_epoch: str | None,
    last_read_ts: str | None,
) -> dict[str, Any]:
    """What the live stores add to a row: its place among the pinned and in the person's own
    order, and when the person last read it. None of it is saved with the row."""
    found = {
        "read_epoch": read_epoch,
        "last_read_ts": last_read_ts,
        "pin_rank": pin_rank,
        "manual_rank": manual_rank,
    }
    return {field: value for field, value in found.items() if value is not None}


def path_in(sessions_dir: Path) -> Path:
    """The file's place beside the transcripts it describes."""
    return sessions_dir / ".index" / FILE_NAME


def directory_identity(sessions_dir: Path) -> DirectoryIdentity | None:
    """*sessions_dir* as an identity that moves when a file in it is made, replaced or
    removed and when a chat has a turn, but not when a row is only appended. A turn leaves
    the transcripts' directory as it is and moves the one of its small files
    (``history_turn_state``), so that one's identity follows. ``None`` when that one is a
    link or no directory: no turn is stored there, so none would show. BLOCKING, two looks."""
    turns = sessions_dir / TURN_STATE_DIR
    try:
        transcripts = _cache_identity(os.stat(sessions_dir))
    except OSError:
        return None
    try:
        found = os.lstat(turns)
    except FileNotFoundError:
        return transcripts
    except OSError:
        return None
    if not stat.S_ISDIR(found.st_mode) or platform_compat.is_link_or_junction(turns):
        return None
    return transcripts + _cache_identity(found)


def settled(
    before: DirectoryIdentity | None, after: DirectoryIdentity | None
) -> DirectoryIdentity | None:
    """*after* when the directory stood still from *before* on and its last change is old
    enough for the next one to show, else ``None``."""
    if after is None or before != after:
        return None
    return after if settles_in_ns(after) <= 0 else None


def settles_in_ns(directory: DirectoryIdentity) -> int:
    """How long until the last change of *directory* is old enough for the next one to show."""
    old_enough_at = max(
        changed_at + (SETTLED_NS if changed_at % 1_000_000_000 else SETTLED_COARSE_NS)
        for changed_at in directory[::4]
    )
    return old_enough_at - time.time_ns()


def read(path: Path, rules: str) -> Saved:
    """What the file says, or nothing when it cannot be used. BLOCKING."""
    # Unknown rules are not known to be the ones any row was redacted under.
    saved = _file(path) if rules != "unknown" else {}
    if saved.get("rules") != rules:
        return Saved({})
    rows: dict[str, SavedRow] = {}
    for key, entry in _entries(saved):
        stamp = _stamp_of(entry.get("s"))
        rows[key] = SavedRow(stamp, {} if stamp is None else pick(entry["r"]))
    return Saved(rows, _directory_of(saved.get("dir")))


def pinned_or_filed(path: Path) -> frozenset[str]:
    """The tabs the file has as pinned or in a folder, also under other redaction rules: it
    says where a chat is listed and gives no text. BLOCKING."""
    return frozenset(
        key for key, entry in _entries(_file(path)) if entry["r"].keys() & {"pinned", "folder_id"}
    )


def _file(path: Path) -> dict[str, Any]:
    from kiro_crew.atomic_write import read_bytes_with_retry

    try:
        # One byte past the bound tells a file at it from a longer one.
        data = read_bytes_with_retry(path, max_bytes=MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            logger.info("Not using %s: it is over %d bytes", path, MAX_BYTES)
            return {}
        saved = json.loads(data)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        logger.info("Not using %s: it could not be read", path, exc_info=True)
        return {}
    return saved if isinstance(saved, dict) and saved.get("v") == VERSION else {}


def _entries(saved: Mapping[str, Any]) -> Iterable[tuple[str, dict[str, Any]]]:
    rows = saved.get("rows")
    for key, entry in rows.items() if isinstance(rows, dict) else ():
        if isinstance(entry, dict) and isinstance(entry.get("r"), dict):
            yield key, entry


def _stamp_of(value: object) -> CacheIdentity | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    if any(isinstance(part, bool) or not isinstance(part, int) for part in value):
        return None
    mtime_ns, ctime_ns, size, ino = value
    return mtime_ns, ctime_ns, size, ino


def _directory_of(value: object) -> DirectoryIdentity | None:
    if not isinstance(value, list) or len(value) != 8:
        return _stamp_of(value)
    transcripts, turns = _stamp_of(value[:4]), _stamp_of(value[4:])
    return None if transcripts is None or turns is None else transcripts + turns


def make_room(path: Path) -> None:
    """Make the file's own directory, so that a write adds nothing to the transcripts'."""
    from kiro_crew.owner_only_files import mkdirs_owner_only

    mkdirs_owner_only(path.parent)


def write(path: Path, rules: str, saved: Saved) -> None:
    """Replace the file with *saved*, owner-only. BLOCKING. Raises what the write raises."""
    from kiro_crew.atomic_write import atomic_write

    directory = "" if saved.directory is None else f'"dir":{json.dumps(saved.directory)},'
    head = f'{{"v":{VERSION},"rules":{json.dumps(rules)},{directory}"rows":{{'
    body = ",".join(_fitting(saved.rows.items(), MAX_BYTES - len(head) - 2))
    make_room(path)
    # No fsync: a row lost in a power cut is read from its transcript instead.
    atomic_write(path, f"{head}{body}}}}}", mode=0o600)


def _fitting(rows: Iterable[tuple[str, SavedRow]], room: int) -> list[str]:
    """Each row's JSON text, the most recent chats first once not all of them fit."""
    texts = [(saved.row.get("last_turn_ts") or "", _entry_text(key, saved)) for key, saved in rows]
    if sum(len(text) + 1 for _, text in texts) > room:
        texts.sort(key=lambda entry: entry[0], reverse=True)
    out: list[str] = []
    for _, text in texts:
        room -= len(text) + 1
        if room < 0:
            break
        out.append(text)
    return out


def _entry_text(key: str, saved: SavedRow) -> str:
    # ASCII output, so its length in characters is its length in bytes.
    entry = json.dumps({"s": saved.stamp, "r": saved.row}, separators=(",", ":"))
    return f"{json.dumps(key)}:{entry}"
