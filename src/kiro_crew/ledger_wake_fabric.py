"""The work-ledger wake gate's runtime-fabric part, loaded only with the switch on.

:mod:`kiro_crew.ledger_wake` keeps main's bounds and main's reads; its seams import
this module only with ``edition_locks.runtime_fabric_on()`` true. Here: the rate file's
larger bounds, the shared parse memo, and the rule that a gateway death report never
counts as a repeat.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from kiro_crew import ledger_wake
from kiro_crew.dashboard.worker_recovery import (
    RECOVERY_GAVE_UP_PREFIX,
    RECOVERY_PERSON_STOPPED,
    RECOVERY_REFUSED_PREFIX,
    RECOVERY_STOPPED_PREFIX,
)

#: The open-item cap the rate file is sized from with the fabric on (main's is 32).
MAX_ITEMS_PER_CONDUCTOR = 256

#: Items one conductor tracks in the rate file. A bound of the FILE, not of the
#: board: the open-item cap is lifted by default, and the rate file is rewritten
#: whole on every wake, so its size is what one wake costs. Past it the item woken
#: least recently loses its seen set, and at worst one report it already delivered
#: wakes its conductor once more. Sixty-four times :data:`MAX_ITEMS_PER_CONDUCTOR`
#: covers a board of 16,384 workers.
MAX_TRACKED_ITEMS = 64 * MAX_ITEMS_PER_CONDUCTOR

#: The rate file's size bound, at 1 KiB an item (one watcher's entry measures about
#: 110 bytes, four watchers' full seen sets under 1 KiB). Main's fixed 256,000 was
#: reached by a real board near 1,700 items, and an ignored file reads as "nothing
#: seen", so every delivered report woke its conductor again on every tick.
MAX_RATE_BYTES = MAX_TRACKED_ITEMS * 1024

#: The last parse of each rate file, by path: ``(inode, mtime_ns, size, map)``. The
#: probe asks :func:`ledger_wake.already_woke` once per event of every open item on
#: every tick, and re-parsing the whole file each time made a quiet tick of a
#: 4,000-item board take seconds. A writer replaces the file (a new inode), so a
#: stale entry is never served; readers share the map and must not mutate it.
_RATE_MEMO: dict[str, tuple[int, int, int, dict[str, Any]]] = {}
_RATE_MEMO_LOCK = threading.Lock()
_RATE_MEMO_MAX = 256


def read_rate_shared(conductor_key: str, *, strict: bool = False) -> dict[str, Any]:
    """The rate map as :func:`ledger_wake._read_rate` reads it, from the memo while the
    file is unchanged. The answer is shared: callers must not change it.

    The stamp is taken before the parse, so a replace landing between the two leaves a
    stamp no later file carries: the next read parses again.
    """
    try:
        path = ledger_wake._rate_path(conductor_key)
        st = path.stat()
    except OSError:
        return ledger_wake._read_rate(conductor_key, strict=strict)  # no file: main's answer
    stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
    with _RATE_MEMO_LOCK:
        kept = _RATE_MEMO.get(str(path))
    if kept is not None and kept[:3] == stamp:
        return kept[3]
    value = ledger_wake._read_rate(conductor_key, strict=strict)
    if value:
        with _RATE_MEMO_LOCK:
            if len(_RATE_MEMO) >= _RATE_MEMO_MAX:
                _RATE_MEMO.pop(next(iter(_RATE_MEMO)))
            _RATE_MEMO[str(path)] = (*stamp, value)
    return value


def read_rate_for_write(conductor_key: str, *, strict: bool = False) -> dict[str, Any]:
    """The shared map with each entry copied, so a writer may change it in place.
    *strict* as ``ledger_wake._read_rate``'s: a file there but unreadable raises."""
    return {
        key: dict(entry) if isinstance(entry, dict) else entry
        for key, entry in read_rate_shared(conductor_key, strict=strict).items()
    }


def remember_written(path: Path, current: dict[str, Any]) -> None:
    """Keep the map a write just put at *path* as the next read's answer. Every writer
    holds the rate lock, so no replace lands between the rename and this stat."""
    try:
        st = path.stat()
    except OSError:
        return
    with _RATE_MEMO_LOCK:
        if str(path) in _RATE_MEMO or len(_RATE_MEMO) < _RATE_MEMO_MAX:
            _RATE_MEMO[str(path)] = (st.st_ino, st.st_mtime_ns, st.st_size, current)


def is_death_report(summary: object) -> bool:
    """Whether *summary* is the gateway's report of one worker death: the give-up ("Cause:
    <why>. Automatic resume gave up ...", or an earlier build's, prefix first) or the
    switch-off report, the person-stopped report or the not-sent-again report. Each is
    filed once per death, so it never repeats the wait before it."""
    text = summary if isinstance(summary, str) else ""
    heads = (text, text.partition(". ")[2] if text.startswith("Cause: ") else "")
    told = (RECOVERY_STOPPED_PREFIX, RECOVERY_PERSON_STOPPED, RECOVERY_REFUSED_PREFIX)
    return text.startswith(told) or any(s.startswith(RECOVERY_GAVE_UP_PREFIX) for s in heads)


def breaks_repeat(*texts: Any) -> bool:
    """Whether one of *texts* (a report's, then the one before it) is the gateway's
    report of a worker death (:func:`is_death_report`): it is filed once per
    death, and what the worker says after it is news, so neither repeats."""
    return any(map(is_death_report, texts))


def repeats_status(
    previous_kind: str | None, previous_status: str | None, status: str | None, *texts: Any
) -> bool:
    """:func:`ledger_wake.repeats_status`, where a death report never repeats."""
    if breaks_repeat(*texts):
        return False
    return ledger_wake.repeats_status(previous_kind, previous_status, status)
