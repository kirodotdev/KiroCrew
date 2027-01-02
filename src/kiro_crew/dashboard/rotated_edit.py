"""Which edits of a rotated chat are safe: the prompt and every row after it are live-only.

A size rotation moves a transcript's oldest rows into ``sessions/archive/``. A
rewind or an edit-resend of such a chat cuts the live file from the edited prompt
on and changes no rotated row, so the prompt must be placed by the one identity a
rotation keeps: ``meta.mid``. An index counts rows the archive also holds, and
stamps follow the clock that wrote them.

:func:`read` vouches for one prompt: one live row carries the id, no archived row
does, and the same holds for every row after it. :func:`holds` asks again under
the transcript lock, right before the cut is written, that the files are still the
ones read: the live file by its row ids, every other file by its size and
modification time. Anything unreadable, ambiguous or changed answers no.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.state import _TRANSIENT_ROLES, row_mid
from kiro_crew.history_archive_text import rotated_segment_paths
from kiro_crew.history_files import damaged_segment_header
from kiro_crew.jsonl_util import RECORD_CAP, strict_records

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: ``(name, size, mtime_ns)`` of every file a check read besides the live transcript.
_Stamp = tuple[tuple[str, int, int], ...]


@dataclass(frozen=True)
class LiveTail:
    """The rows an edit drops, vouched to be in the live file and in no archive."""

    mid: str
    #: Ids of the prompt and of every row after it, in the file or in the window.
    dropped: frozenset[str]
    #: The files that could hold a second copy of a dropped row, as they were read.
    others: _Stamp


def _records(path: Path) -> Iterator[Any]:
    """*path*'s records, parsed. Raises on one it cannot deliver whole."""
    with open(path, "rb") as handle:
        for line in strict_records(handle, path):
            if line.strip():
                yield json.loads(line)


def _is_message(record: Any) -> bool:
    return isinstance(record, dict) and "_type" not in record


def _live_tail_mids(path: Path, mid: str) -> frozenset[str] | None:
    """Ids of *path*'s rows from the one carrying *mid* on.

    ``None`` when no user row or more than one row carries *mid*, or when a later
    row has no id: such a row cannot be told from an archived one.
    """
    tail: set[str] = set()
    for record in _records(path):
        if not _is_message(record):
            continue
        row_id = row_mid(record)
        if row_id == mid:
            if tail or record.get("role") != "user":
                return None
        elif not tail:
            continue
        if row_id is None:
            return None
        tail.add(row_id)
    return frozenset(tail) or None


def _other_files(conv_log: ConversationLog, key: str) -> tuple[list[Path], list[Path]]:
    """The archive segments of *key*'s chat, and the live files of its other chain members."""
    own = conv_log._path(key)
    members = {conv_log._path(k) for k in conv_log.chained_keys(key)} | {own}
    segments = [s for m in sorted(members) for s in rotated_segment_paths(conv_log._dir, m.stem)]
    return segments, sorted(members - {own})


def _stamp(paths: Iterable[Path]) -> _Stamp:
    stats = [(path.name, path.stat()) for path in paths]
    return tuple((name, st.st_size, st.st_mtime_ns) for name, st in stats)


def _holds_any(path: Path, mids: frozenset[str], *, segment: bool) -> bool:
    """Whether a row of *path* carries one of *mids*. A discarded-rows *segment* holds none.

    Raises on a *segment* whose first line is no header: what it holds is not known.
    """
    records = _records(path)
    if segment:
        with open(path, "rb") as handle:
            first = handle.readline(RECORD_CAP)
        if not first:  # an emptied segment holds no rows
            return False
        header = json.loads(first)
        if damaged_segment_header(header):
            raise ValueError(f"archive segment {path.name} has a damaged header")
        if header["reason"] != "rotate":
            return False
        next(records, None)
    return any(_is_message(record) and row_mid(record) in mids for record in records)


def _window_tail_mids(window: Iterable[dict], mid: str) -> frozenset[str]:
    ids = [row_mid(row) for row in window]
    return frozenset(i for i in ids[ids.index(mid) :] if i) if mid in ids else frozenset()


def read(
    conv_log: ConversationLog | None, key: str, mid: str | None, window: Iterable[dict]
) -> LiveTail | None:
    """What an edit of the row *mid* drops, or ``None`` to refuse it. BLOCKING; never raises.

    *window* is the slot's rows, so a dropped row that is not saved yet is looked
    for in the archive too.
    """
    if conv_log is None or not mid:
        return None
    try:
        segments, siblings = _other_files(conv_log, key)
        others = _stamp((*segments, *siblings))
        in_file = _live_tail_mids(conv_log._path(key), mid)
        if in_file is None:
            return None
        dropped = in_file | _window_tail_mids(window, mid)
        if any(_holds_any(path, dropped, segment=True) for path in segments):
            return None
        if any(_holds_any(path, dropped, segment=False) for path in siblings):
            return None
        return LiveTail(mid=mid, dropped=dropped, others=others)
    except Exception:  # noqa: BLE001 - rows that cannot be read cannot be vouched for
        logger.warning("edit: rows of the rotated chat %s unreadable", key, exc_info=True)
        return None


def window_index(window: list[dict], tail: LiveTail | None) -> int | None:
    """The edited prompt's position in *window*, or ``None`` to refuse the edit.

    Every durable row the cut drops must be one :func:`read` vouched for.
    """
    if tail is None:
        return None
    at = [i for i, row in enumerate(window) if row_mid(row) == tail.mid]
    if len(at) != 1 or window[at[0]].get("role") != "user":
        return None
    dropped = (row for row in window[at[0] :] if row.get("role") not in _TRANSIENT_ROLES)
    return at[0] if all(row_mid(row) in tail.dropped for row in dropped) else None


def holds(conv_log: ConversationLog | None, key: str, tail: LiveTail) -> bool:
    """Whether *key*'s files still are the ones *tail* was read from. BLOCKING; never raises.

    Reads the live file and only stats the archive, so it is cheap enough for the
    save to ask under the transcript lock. A row saved since is accepted only when
    :func:`read` looked for it.
    """
    if conv_log is None:
        return False
    try:
        segments, siblings = _other_files(conv_log, key)
        if _stamp((*segments, *siblings)) != tail.others:
            return False
        in_file = _live_tail_mids(conv_log._path(key), tail.mid)
        return in_file is not None and in_file <= tail.dropped
    except Exception:  # noqa: BLE001 - rows that cannot be read cannot be vouched for
        logger.warning("edit: rows of the rotated chat %s unreadable", key, exc_info=True)
        return False
