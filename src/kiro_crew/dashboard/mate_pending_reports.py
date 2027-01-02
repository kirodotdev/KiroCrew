"""The worker reports waiting for a Bot's thread, kept on disk across a restart.

``mate_thread_wakes`` holds one pending report per worker for each Bot thread
until the thread is idle and not held (``_mate_wakes``). The single writer in
``mate_pending_writer`` keeps that mapping in one JSON file of the
``worker-reports`` member record (under ``member-records/`` in the data home,
which no sandbox can read or write). A batch whose hidden turn is starting stays in
the file, apart from the waiting ones (``waking``), until just before its prompt goes
to the model (``mate_limited_reports.before_send``). So a process that dies before
that leaves it for the next start, and one that dies after it cannot deliver it twice.
The same file keeps the worker sessions an adopt fenced (``mate_thread_wakes.hand_over_thread``).

Only the writer module calls the disk functions here, always off the event loop.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry

logger = logging.getLogger(__name__)

#: The record kind under ``member-records/``; one of ``member_records.RECORD_KINDS``.
KIND = "worker-reports"
#: Each held reply is capped at ``mate_thread_wakes.MAX_REPORT_CHARS``; this bounds
#: normal growth of the reports. A report that would take their durable snapshot
#: over the hard limit stays in memory and is not written.
_MAX_BYTES = 8 * 1024 * 1024
#: The hand-over fence has its own fixed bound, so it cannot consume report space.
MAX_FENCED_KEYS = 4096
MAX_FENCE_KEY_CHARS = 512
#: JSON escapes one input character as at most a ``\uXXXX\uXXXX`` surrogate pair.
#: Include separators and the ``fenced`` field itself so every record written under
#: the two caps reads back.
_MAX_FENCE_BYTES = MAX_FENCED_KEYS * (MAX_FENCE_KEY_CHARS * 12 + 4) + 32
_TEXT_FIELDS = ("key", "title", "reply")
#: The list of the batches whose turn is starting.
WAKING = "waking"

Pending = dict[str, dict[str, dict[str, Any]]]
#: Each batch whose turn is starting, oldest first: its thread key and its reports by worker.
Waking = list[tuple[str, dict[str, dict[str, Any]]]]


def record_path() -> Path:
    """The gateway's record file. Touches disk: the records directory may move once."""
    from kiro_crew import member_records

    return member_records.records_dir(KIND) / "pending.json"


def _entry(raw: Any) -> dict[str, Any] | None:
    """One stored report as ``_record_report`` holds it, or ``None`` when it is not one."""
    if not isinstance(raw, dict) or not all(isinstance(raw.get(f), str) for f in _TEXT_FIELDS):
        return None
    turns, cut, unusable = raw.get("turns"), raw.get("cut"), raw.get("unusable")
    if not isinstance(turns, int) or isinstance(turns, bool) or turns < 1:
        return None
    if not isinstance(cut, bool) or not isinstance(unusable, dict):
        return None
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in unusable.items()):
        return None
    entry: dict[str, Any] = {
        "key": raw["key"],
        "title": raw["title"],
        "reply": raw["reply"],
        "cut": cut,
        "turns": turns,
        "unusable": dict(unusable),
    }
    link = raw.get("link")
    if isinstance(link, str) and link:
        entry["link"] = link
    return entry


def load(path: Path) -> Pending:
    """The stored reports, ``{thread key: {worker: report}}``. A missing file is empty.

    A file that cannot be read raises ``OSError`` and one that is not valid JSON
    of this shape raises ``ValueError``; a report inside it that is not one is
    left out, so one damaged row does not drop the others.
    """
    return load_record(path)[0]


def load_record(path: Path) -> tuple[Pending, set[str]]:
    """:func:`load`'s reports, and the fenced worker sessions kept beside them.

    A batch whose turn was starting is among the reports. A later report of the same worker
    wins and counts the turns of both.

    The fenced sessions are the deleted Bots' workers whose reports are never held
    (``mate_thread_wakes.hand_over_thread``); a key that is not a string is left out.
    """
    try:
        raw = read_bytes_with_retry(path, max_bytes=2 * _MAX_BYTES + _MAX_FENCE_BYTES)
    except FileNotFoundError:
        return {}, set()
    data = json.loads(raw.decode("utf-8"))
    threads = data.get("threads") if isinstance(data, dict) else None
    if not isinstance(threads, dict):
        raise ValueError("worker report record is malformed")
    pending: Pending = {}
    for thread_key, workers in threads.items():
        if not isinstance(thread_key, str) or not isinstance(workers, dict):
            continue
        kept = {w: e for w, e in ((w, _entry(r)) for w, r in workers.items()) if e is not None}
        if kept:
            pending[thread_key] = kept
    waking = data.get(WAKING)
    for batch in reversed(waking) if isinstance(waking, list) else ():
        thread_key, workers = (
            (batch.get("thread"), batch.get("workers")) if isinstance(batch, dict) else ("", None)
        )
        if not isinstance(thread_key, str) or not isinstance(workers, dict):
            continue
        for worker, raw_entry in workers.items():
            entry = _entry(raw_entry)
            if entry is None:
                continue
            later = pending.setdefault(thread_key, {}).setdefault(worker, entry)
            if later is not entry:
                later["turns"] += entry["turns"]
    fenced = data.get("fenced")
    keys = {key for key in fenced if isinstance(key, str)} if isinstance(fenced, list) else set()
    return pending, keys


def _bounded_fence(fenced: Iterable[str]) -> list[str]:
    """The keys that fit the fence's independent durable bound."""
    return sorted({key for key in fenced if len(key) <= MAX_FENCE_KEY_CHARS})[:MAX_FENCED_KEYS]


def _serialized(pending: Pending, fenced: Iterable[str] = (), waking: Waking | None = None) -> str:
    ordered = {
        key: {worker: pending[key][worker] for worker in sorted(pending[key])}
        for key in sorted(pending)
    }
    record: dict[str, Any] = {"threads": ordered}
    if waking:
        record[WAKING] = [{"thread": key, "workers": workers} for key, workers in waking]
    keys = _bounded_fence(fenced)
    if keys:
        record["fenced"] = keys
    return json.dumps(record) + "\n"


def fits(pending: Pending) -> bool:
    """Whether the durable reports in *pending* fit their record budget; the
    independently bounded fence does not consume report space."""
    return _fits(_serialized(pending))


def _fits(serialized: str) -> bool:
    return len(serialized.encode("utf-8")) <= _MAX_BYTES


def save(
    path: Path, pending: Pending, fenced: Iterable[str] = (), waking: Waking | None = None
) -> bool:
    """Replace the file with *pending*, *waking* and the independently bounded fence.

    Returns ``False`` without touching the file when the reports would exceed
    ``_MAX_BYTES``. The caller then keeps the file's current durable reports. *waking*
    is not measured again: its reports were admitted beside *pending*'s
    (``mate_pending_writer.mark_durable``), and a full record must still take the write
    that starts their turn.
    """
    if not fits(pending):
        return False
    serialized = _serialized(pending, fenced, waking)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Defence in depth only: the sandbox mask is the fence.
        platform_compat.restrict_dir_to_owner(path.parent)
    except OSError:
        pass
    atomic_write(path, serialized, fsync=True, newline="\n")
    fsync_dir(path.parent)
    # Sync both directory entries on every save so a failed parent sync is retried.
    fsync_dir(path.parent.parent)
    return True
