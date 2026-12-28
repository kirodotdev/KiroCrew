"""The worker reports waiting for a Bot's thread, kept on disk across a restart.

``mate_thread_wakes`` holds one pending report per worker for each Bot thread
until the thread is idle and not held (``_mate_wakes``). The single writer in
``mate_pending_writer`` keeps that mapping in one JSON file of the
``worker-reports`` member record (under ``member-records/`` in the data home,
which no sandbox can read or write). A delivery removes its batch from the file
before the hidden turn starts, so a restart cannot deliver it twice.

Only the writer module calls the disk functions here, always off the event loop.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write, fsync_dir, read_bytes_with_retry

logger = logging.getLogger(__name__)

#: The record kind under ``member-records/``; one of ``member_records.RECORD_KINDS``.
KIND = "worker-reports"
#: Each held reply is capped at ``mate_thread_wakes.MAX_REPORT_CHARS``; this bounds
#: normal growth of the whole file. A report that would take the durable
#: snapshot over the hard limit stays in memory and is not written.
_MAX_BYTES = 8 * 1024 * 1024
_TEXT_FIELDS = ("key", "title", "reply")

Pending = dict[str, dict[str, dict[str, Any]]]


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
    try:
        raw = read_bytes_with_retry(path, max_bytes=_MAX_BYTES)
    except FileNotFoundError:
        return {}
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
    return pending


def _serialized(pending: Pending) -> str:
    ordered = {
        key: {worker: pending[key][worker] for worker in sorted(pending[key])}
        for key in sorted(pending)
    }
    return json.dumps({"threads": ordered}) + "\n"


def fits(pending: Pending) -> bool:
    """Whether *pending* fits in the bounded record."""
    return len(_serialized(pending).encode("utf-8")) <= _MAX_BYTES


def save(path: Path, pending: Pending) -> bool:
    """Replace the file with *pending* when it fits and durably sync it.

    Returns ``False`` without touching the file when the replacement would exceed
    ``_MAX_BYTES``. The caller then keeps the file's current durable reports.
    """
    serialized = _serialized(pending)
    if not fits(pending):
        return False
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
