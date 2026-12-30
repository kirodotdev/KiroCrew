"""The small file beside a transcript that holds what changes on every turn.

A transcript is only ever appended to or replaced whole, and its first line is its
metadata record. So a field on that line that moves with every turn makes every turn
copy the whole conversation. Three such facts live in ``.turn-state/<stem>.json``
instead, replaced whole on each change:

* the local turn that is running (its generation and the rows it is anchored to),
* when a person last wrote (``last_user_at``),
* when each participant last wrote (``participants[].last_at``).

Losing this file, or reading an old one, costs one missing "interrupted" notice or a
slightly older place in a list, never more: it names no row's text, no privacy mode,
no close and no consolidation progress. The first line keeps the last two facts as of
its own last write, so there is always an older value to fall back to.

:func:`overlay` is the only reader. One save writes it: :func:`record` after the rows are
committed, and :func:`ends_with` before the rows that end a turn. Both run under the
transcript's lock.
"""

from __future__ import annotations

import json
import logging
import math
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from kiro_crew import owner_only_files, platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.bounded_read import bounded_read_regular_file
from kiro_crew.history_schema import (
    TURN_ANCHOR_KEY,
    TURN_GENERATION_KEY,
    transcript_sort_key,
)

logger = logging.getLogger("kiro_crew.history")

#: A dot-directory under the transcripts' own, so no ``*.jsonl`` glob sees it.
TURN_STATE_DIR = ".turn-state"
TURN_STATE_SUFFIX = ".json"
_VERSION = 1
#: Far above what 32 participants take; a longer file was not written here.
_MAX_BYTES = 64 * 1024
#: How far past the transcript's own mtime a stored time may lie. The rows are
#: written before this file, so a later time belongs to a newer transcript than the
#: one here (a restored backup). Proposal: covers coarse filesystem clocks.
_CLOCK_SLACK_SECS = 5.0


def state_file(sessions_dir: Path, stem: str) -> Path:
    """Where the transcript *stem* keeps its turn state."""
    return sessions_dir / TURN_STATE_DIR / f"{stem}{TURN_STATE_SUFFIX}"


def _inside(folder: str | Path, name: str) -> str:
    """The path of *name* in *folder*; ``ValueError`` when it would lead out of it.

    By spelling alone: a *folder* that is a link (moved to another disk) is used as given.
    """
    root = os.path.abspath(folder)
    if not root.endswith(os.sep):  # a drive's own root does
        root += os.sep
    path = os.path.normpath(root + name)
    if not path.startswith(root):
        raise ValueError("the name leads out of its folder")
    return path


def _load(path: Path) -> dict[str, Any] | None:
    try:
        folder = _inside(path.parent.parent, TURN_STATE_DIR)
        file = _inside(folder, path.name)
        # Kiro Crew makes no link here, so what is behind one is not this chat's.
        if platform_compat.is_link_or_junction(folder) or platform_compat.is_link_or_junction(file):
            return None
        raw = bounded_read_regular_file(file, _MAX_BYTES + 1)
        data = json.loads(raw) if len(raw) <= _MAX_BYTES else None
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and data.get("v") == _VERSION else None


def _seconds(value: object) -> float | None:
    """*value*, a stored stamp or epoch, as finite epoch seconds; ``None`` when unusable."""
    if isinstance(value, str) and value:
        try:
            bucket, seconds = transcript_sort_key(value)
        except (ValueError, OverflowError, OSError):  # a date no clock holds
            return None
        return seconds if bucket == 0 else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            seconds = float(value)
        except OverflowError:
            return None
        return seconds if math.isfinite(seconds) else None
    return None


def _newer(value: object, than: object, limit: float) -> bool:
    new, old = _seconds(value), _seconds(than)
    return new is not None and new <= limit and (old is None or new > old)


def _entries(line: Mapping[str, Any]) -> list[Any]:
    people = line.get("participants")
    entries = people.get("entries") if isinstance(people, Mapping) else None
    return entries if isinstance(entries, list) else []


def _person(entry: object) -> str:
    principal = entry.get("principal") if isinstance(entry, Mapping) else None
    pid = principal.get("id") if isinstance(principal, Mapping) else None
    return pid if isinstance(pid, str) else ""


def overlay(line: dict[str, Any], transcript: Path) -> dict[str, Any]:
    """*line*, a transcript's first line, with its newer turn state on top.

    Returns *line* itself when there is nothing newer; never changes it. A file that
    is absent, unreadable or names another ``created_at`` (a chat created again under
    the same name) adds nothing. A turn already on the line (written by an earlier
    release) wins.
    """
    state = _load(state_file(transcript.parent, transcript.stem))
    if state is None or state.get("created_at") != str(line.get("created_at") or ""):
        return line
    try:
        # A transcript that is itself a link is followed, as every other reader of it does.
        file = _inside(transcript.parent, transcript.name)
        limit = os.stat(file).st_mtime + _CLOCK_SLACK_SECS
    except (OSError, ValueError):
        return line
    out = dict(line)
    if _newer(state.get("last_user_at"), line.get("last_user_at"), limit):
        out["last_user_at"] = state["last_user_at"]
    times = state.get("people")
    if isinstance(times, dict) and (entries := _entries(line)):
        out["participants"] = {
            **line["participants"],
            "entries": [
                (
                    {**entry, "last_at": times[pid]}
                    if (pid := _person(entry)) in times
                    and _newer(times[pid], entry.get("last_at"), limit)
                    else entry
                )
                for entry in entries
            ],
        }
    turn = state.get("turn")
    if isinstance(turn, dict) and not line.get(TURN_GENERATION_KEY):
        generation = turn.get("generation")
        if type(generation) is int and generation > 0:
            out[TURN_GENERATION_KEY] = generation
            out[TURN_ANCHOR_KEY] = {
                key: value if isinstance(value := turn.get(key), str) else ""
                for key in ("mid", "ts", "after_mid", "over_at")
            }
    return out


def same_line(old: str, new: str) -> bool:
    """Whether two first lines differ in nothing but the times this file holds."""
    if old == new:
        return True
    try:
        return _without_times(json.loads(old)) == _without_times(json.loads(new))
    except ValueError:
        return False


def _without_times(line: dict[str, Any]) -> dict[str, Any]:
    out = {key: value for key, value in line.items() if key != "last_user_at"}
    if entries := _entries(line):
        out["participants"] = {
            **line["participants"],
            "entries": [
                {k: v for k, v in e.items() if k != "last_at"} if isinstance(e, dict) else e
                for e in entries
            ],
        }
    return out


def _times(line: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "last_user_at": line.get("last_user_at") or "",
        "people": {
            pid: entry.get("last_at") for entry in _entries(line) if (pid := _person(entry))
        },
    }


def record(
    transcript: Path,
    on_disk: str,
    built: str,
    generation: int,
    anchor: Mapping[str, str] | None,
) -> None:
    """Store what *built*, the line a save made, knows past *on_disk*, the line it left.

    *generation* and *anchor* name the running turn, ``0`` for none. With nothing to
    add the file is removed. A failure is logged and never raised: the rows are already
    saved, and the next save of the chat stores the state again. It does not make that
    save due either, or a folder that can never be written would keep the chat unsaved.
    """
    path = state_file(transcript.parent, transcript.stem)
    line = json.loads(built)
    wanted: dict[str, Any] = {}
    if generation > 0:
        wanted["turn"] = {"generation": generation, **(anchor or {})}
    if on_disk != built and (times := _times(line)) != _times(json.loads(on_disk)):
        wanted.update(times)
    if not wanted:
        forget(transcript)
        return
    wanted = {"v": _VERSION, "created_at": str(line.get("created_at") or ""), **wanted}
    if _load(path) != wanted:
        _store(path, wanted)


def ends_with(transcript: Path, last_row: Mapping[str, Any]) -> None:
    """Say, before the save that ends a turn, that it is over once *last_row* is saved.

    The rows and this file are two writes. A process that dies between them leaves the
    turn marked as running beside the rows that end it; this lets a restart see that it
    ended (:func:`anchor_holds`). Rows that never landed leave the turn cut, as it was.
    A row marked ``turn_end`` says so by itself and needs no write here, unless the turn
    started in an empty chat and so names no row that mark could come after.
    """
    meta = last_row.get("meta")
    mid = meta.get("mid") if isinstance(meta, Mapping) else None
    if not isinstance(meta, Mapping) or not isinstance(mid, str) or not mid:
        return
    path = state_file(transcript.parent, transcript.stem)
    state = _load(path)
    turn = state.get("turn") if state is not None else None
    if state is None or not isinstance(turn, dict) or turn.get("over_at") == mid:
        return
    if not (meta.get("turn_end") and (turn.get("mid") or turn.get("after_mid"))):
        _store(path, {**state, "turn": {**turn, "over_at": mid}})


def _store(path: Path, wanted: dict[str, Any]) -> None:
    try:
        owner_only_files.mkdirs_owner_only(path.parent)
        if platform_compat.is_link_or_junction(path.parent):
            raise NotADirectoryError(f"{path.parent} is a link")
        # A running turn is synced, so a power loss leaves the mark a restart needs.
        # A time is not: losing the last one costs a slightly older place in a list.
        atomic_write(
            path,
            json.dumps(wanted),
            fsync="turn" in wanted,
            mode=owner_only_files.OWNER_ONLY_FILE_MODE,
        )
    except (OSError, ValueError):  # ValueError: a name no file can have
        logger.warning("Could not store the turn state of %s", path.stem, exc_info=True)


def forget(transcript: Path) -> None:
    """Remove the turn state of *transcript*: no turn runs in it, or it is gone."""
    path = state_file(transcript.parent, transcript.stem)
    try:
        # Never through a link: what is behind one is not this chat's.
        if not platform_compat.is_link_or_junction(path.parent):
            path.unlink(missing_ok=True)
    except (OSError, ValueError):
        logger.debug("could not remove the turn state of %s", transcript.stem, exc_info=True)


def anchor_holds(anchor: Mapping[str, object], rows: Iterable[Mapping[str, Any]]) -> bool:
    """Whether the turn *anchor* names was still running when *rows* were last written.

    ``after_mid`` is the newest row on record when the turn started and ``mid`` the
    row that opened it. When neither is among *rows* this is another transcript than
    the one the turn ran in (a restored backup). A row marked ``turn_end`` after them,
    or the row ``over_at`` names (:func:`ends_with`), says the turn ended, and only the
    clear of this file was lost.
    """
    metas = [meta if isinstance(meta := row.get("meta"), Mapping) else {} for row in rows]
    at = {mid: i for i, meta in enumerate(metas) if isinstance(mid := meta.get("mid"), str)}
    if (over_at := anchor.get("over_at")) and over_at in at:
        return False
    ends = (anchor.get("after_mid"), anchor.get("mid"))
    names = [mid for mid in ends if isinstance(mid, str) and mid]
    if not names:
        return True
    # From the later of the two: the opener can carry an end of its own, from an
    # earlier turn that was cancelled before any answer.
    start = max((at[mid] for mid in names if mid in at), default=None)
    return start is not None and not any(meta.get("turn_end") for meta in metas[start + 1 :])
