"""One session's usage rows, read on from where the last read of each shard ended.

:func:`kiro_crew.usage_rows.slot_rows` walks every row of every shard in its window. For a
caller that asks about the same session again and again, :func:`tail_slot_rows` gives the
same rows and keeps, per session and shard, how far it read and the rows it matched: a shard
whose stat is unchanged is not opened, and one that grew is read from its last whole row on.
The memo is never the source of a number. Dropping it only makes the next read a full one.

A shard is read whole again when it may not be the file that was read: another device or
inode, a size below the kept position, the same size written since, or a last kept row that
is not where it was read. A last line with no newline yet counts when it parses, as in the
full walk, and is read again next time. A shard whose read failed is not kept, so a part of
it never stands for the whole.

shortcut: a shard edited in place at the same length keeps the old row when it is appended to
before the next read, or when the edit and the write before it share one file-clock tick;
digest the whole prefix if anything ever rewrites shards. Every writer appends.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.jsonl_util import bounded_raw_records_with_offsets
from kiro_crew.usage_rows import TimedRow, slot_rows, token_row

#: Sessions kept; the least recently read is dropped first.
MAX_SESSIONS = 64
#: Most the kept sessions may weigh together: the bytes of each kept row in its shard, every
#: key and path, and :data:`_OBJECT_BYTES` per row and per shard. A session that weighs more
#: than this alone is not kept and is read in full each time.
MAX_KEPT_BYTES = 32 * 1024 * 1024
#: What the objects holding one row, or one shard's position, take beside its text.
_OBJECT_BYTES = 1024


@dataclass(frozen=True, slots=True)
class _Shard:
    """One shard as a session's last read left it. Never changed, so readers can share it."""

    #: ``(device, inode, size, mtime_ns, ctime_ns)`` from before the read.
    stat: tuple[int, int, int, int, int]
    #: Just past the last whole line read, where that line starts, and its digest.
    end: int
    last_start: int
    last_digest: bytes
    rows: tuple[TimedRow, ...]
    weight: int
    #: The row on a last line with no newline yet, and its weight. It counts while the file
    #: stays as it is, and is read again once the file grows.
    open_rows: tuple[TimedRow, ...] = ()
    open_weight: int = 0


_KEPT: OrderedDict[tuple[str, ...], dict[str, _Shard]] = OrderedDict()
_KEPT_LOCK = threading.Lock()


def _stat_key(st: os.stat_result) -> tuple[int, int, int, int, int]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _read_shard(
    path: Path,
    held: _Shard | None,
    keep: Callable[[dict[str, Any]], bool],
    fields: tuple[str, ...],
) -> tuple[Sequence[TimedRow], _Shard | None]:
    """*path*'s rows *keep* accepts, and what to keep of the shard, if anything. FILE I/O.

    A read error ends the rows, which is how the full walk counts such a shard.
    """
    rows: list[TimedRow] = []
    try:
        # Never the open file's stat: on Windows its ``st_ctime`` is the change time and the
        # path's the creation time, so an unchanged shard would be read whole every time.
        stat = _stat_key(path.stat())
        if held is not None and stat == held.stat:
            return (*held.rows, *held.open_rows), held
        with path.open("rb") as fh:
            end = last_start = 0
            last_digest = hashlib.sha256().digest()
            weight = _OBJECT_BYTES + len(str(path))
            if (
                held is not None
                and stat[:2] == held.stat[:2]
                and stat[2] > held.stat[2]
                and stat[2] >= held.end
            ):
                fh.seek(held.last_start)
                last_line = fh.read(held.end - held.last_start)
                if hashlib.sha256(last_line).digest() == held.last_digest:
                    end, last_start, last_digest = held.end, held.last_start, held.last_digest
                    rows.extend(held.rows)
                    weight = held.weight
            fh.seek(end)
            # The newest line read and the one before it, each ``(start, end, raw)``.
            whole: tuple[int, int, bytes | None] | None = None
            newest: tuple[int, int, bytes | None] | None = None
            newest_rows: tuple[TimedRow, ...] = ()
            newest_weight = 0
            for record in bounded_raw_records_with_offsets(fh, path, label="usage"):
                whole, newest = newest, record
                raw = record[2]
                row = None if raw is None else token_row(raw.decode("utf-8", "replace"), keep)
                newest_rows, newest_weight = (), 0
                if raw is not None and row is not None:
                    ts, obj = row
                    newest_rows = ((ts, {name: obj[name] for name in fields if name in obj}),)
                    newest_weight = _OBJECT_BYTES + len(raw)
                    rows.extend(newest_rows)
                    weight += newest_weight
    except (OSError, UnicodeDecodeError):
        return rows, None
    if newest is None or (newest[2] is not None and newest[2].endswith(b"\n")):
        whole, newest_rows, newest_weight = newest, (), 0
    # Otherwise the last line may still be being written, and the next read starts before it.
    kept = tuple(rows[: len(rows) - len(newest_rows)])
    weight -= newest_weight
    if whole is not None:
        start, end, raw = whole
        if raw is None:
            return rows, None  # an over-cap line has no digest to find it by
        last_start, last_digest = start, hashlib.sha256(raw).digest()
    return rows, _Shard(
        stat, end, last_start, last_digest, kept, weight, newest_rows, newest_weight
    )


def _keep(key: tuple[str, ...], shards: dict[str, _Shard]) -> None:
    """Hold *shards* for *key* as the most recent session, within both bounds."""

    def weight(name: tuple[str, ...]) -> int:
        return sum(map(len, name)) + sum(
            shard.weight + shard.open_weight for shard in _KEPT[name].values()
        )

    with _KEPT_LOCK:
        _KEPT[key] = shards
        _KEPT.move_to_end(key)
        if weight(key) > MAX_KEPT_BYTES:
            del _KEPT[key]
            return
        total = sum(map(weight, _KEPT))
        while total > MAX_KEPT_BYTES or len(_KEPT) > MAX_SESSIONS:
            oldest = next(iter(_KEPT))
            total -= weight(oldest)
            del _KEPT[oldest]


def tail_slot_rows(
    key: tuple[str, ...],
    keep: Callable[[dict[str, Any]], bool],
    fields: tuple[str, ...],
    days: float,
    *,
    list_shards: Callable[[float, float | None], list[Path]] | None = None,
    now: float | None = None,
) -> list[TimedRow]:
    """:func:`slot_rows` for *keep*, reading only what each shard gained since the last call.

    *key* names everything *keep* depends on: the same key must accept the same rows for as
    long as the process runs, so a test that can change its answer belongs in the caller,
    over the rows returned. Each row holds only its *fields*; callers must not change them.

    Two calls at once each read from the same starting point and both answer in full; the
    last to finish is the one kept.
    """
    with _KEPT_LOCK:
        held = _KEPT.get(key, {})
    shards: dict[str, _Shard] = {}

    def read(path: Path, accept: Callable[[dict[str, Any]], bool]) -> Sequence[TimedRow]:
        name = str(path)
        rows, shard = _read_shard(path, held.get(name), accept, fields)
        if shard is not None:
            shards[name] = shard
        return rows

    rows = slot_rows(keep, days, list_shards=list_shards, now=now, read_shard=read)
    _keep(key, shards)
    return rows
