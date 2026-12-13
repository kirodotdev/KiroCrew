"""Cross-process JSON ledger transactions for BYO control-plane state.

No external locking dependency; advisory locks require every writer to comply.
Never claim remote-tool exactly-once semantics based on this store.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from collections import OrderedDict, deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping

from .platform import current_platform


# Ordinary diagnostic ledgers are deliberately ring buffers. Unlike recovery
# records and human approvals, their rows may be evicted when they age out.
DIAGNOSTIC_MAX_BYTES = 8 * 1024 * 1024
DIAGNOSTIC_MAX_ROW_BYTES = 32 * 1024


def _diagnostic_line(row: Mapping[str, Any], max_row_bytes: int) -> bytes:
    """Never persist one unbounded trace/payload; record the loss explicitly.

    The marker deliberately has no outcome or inferred execution verdict. A
    successful API call must not be invented from a truncated diagnostic row.
    """
    try:
        line = (json.dumps(row, ensure_ascii=False, separators=(",", ":"),
                           allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError):
        line = b""
    if line and len(line) <= max_row_bytes:
        return line
    marker: dict[str, Any] = {"record_truncated": True,
                              "reason": "diagnostic_row_too_large_or_invalid"}
    for key in ("event", "run_id", "turn_id"):
        value = row.get(key)
        if isinstance(value, str) and len(value) <= 120 and all(ord(c) >= 32 for c in value):
            marker[key] = value
    # Preserve the timestamp for time-window filtering without copying any
    # opaque payload, prompt, response, tool argument or credential.
    stamp = row.get("timestamp")
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        import math
        if math.isfinite(stamp) and stamp >= 0:
            marker["timestamp"] = stamp
    marker_line = (json.dumps(marker, separators=(",", ":")) + "\n").encode("utf-8")
    for field in ("turn_id", "run_id", "event"):
        if len(marker_line) <= max_row_bytes:
            break
        marker.pop(field, None)
        marker_line = (json.dumps(marker, separators=(",", ":")) + "\n").encode("utf-8")
    return marker_line


def _diagnostic_tail(handle, limit: int, *, max_bytes: int = DIAGNOSTIC_MAX_BYTES) -> list[bytes]:
    """Read complete LF-delimited rows backwards in bounded chunks.

    The open file's end is sampled once. This avoids reading the entire
    diagnostic window for a small recent() request and bounds legacy/corrupt
    oversized ledgers. No index, extra file, or cross-process cache is needed.
    """
    handle.seek(0, os.SEEK_END)
    end = start = handle.tell()
    floor = max(0, end - max_bytes)
    chunks: list[bytes] = []
    newlines = 0
    while start > floor and newlines <= limit:
        size = min(64 * 1024, start - floor)
        start -= size
        handle.seek(start)
        chunk = handle.read(size)
        chunks.append(chunk)
        newlines += chunk.count(b"\n")
    data = b"".join(reversed(chunks))
    if start:
        handle.seek(start - 1)
        if handle.read(1) != b"\n":
            _, sep, data = data.partition(b"\n")
            if not sep:
                return []
    if not data:
        return []
    parts = data.rsplit(b"\n", limit + 1)
    complete = data.endswith(b"\n")
    if complete:
        parts.pop()
    parts = parts[-limit:]
    return [part + b"\n" if complete or i < len(parts) - 1 else part
            for i, part in enumerate(parts)]


# Only file identity and row counts are cached, never diagnostic payloads.
# The caller's stable transaction lock serializes cooperating processes; any
# external write/replacement invalidates the cached stat signature.
_DIAGNOSTIC_INDEX_LOCK = threading.Lock()
_DIAGNOSTIC_INDEX: OrderedDict = OrderedDict()


def _diagnostic_signature(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _diagnostic_cached_count(key, st):
    with _DIAGNOSTIC_INDEX_LOCK:
        entry = _DIAGNOSTIC_INDEX.get(key)
        if entry is not None and entry[0] == _diagnostic_signature(st):
            _DIAGNOSTIC_INDEX.move_to_end(key)
            return entry[1]
        _DIAGNOSTIC_INDEX.pop(key, None)
    return None


def _diagnostic_remember(key, st, count):
    with _DIAGNOSTIC_INDEX_LOCK:
        _DIAGNOSTIC_INDEX[key] = (_diagnostic_signature(st), count)
        _DIAGNOSTIC_INDEX.move_to_end(key)
        while len(_DIAGNOSTIC_INDEX) > 64:
            _DIAGNOSTIC_INDEX.popitem(last=False)


def _append_bounded_jsonl(path: Path, row: Mapping[str, Any], max_records: int,
                          *, max_bytes: int = DIAGNOSTIC_MAX_BYTES,
                          max_row_bytes: int = DIAGNOSTIC_MAX_ROW_BYTES,
                          batch_trim: bool = False) -> None:
    """Append ordinary diagnostics under record and byte caps.

    Caller holds both the in-process and cross-process file lock. This is *not*
    for durable recovery records, Gaia approval/audit history or model config.
    High-frequency traces may trim in batches to avoid rewriting the full
    retained log on every append after saturation. The hard caps still apply.
    """
    if max_records < 1 or max_row_bytes < 128 or max_bytes < max_row_bytes:
        raise ValueError("invalid diagnostic retention capacity")
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise PermissionError("refusing redirected diagnostic ledger")
    line = _diagnostic_line(row, max_row_bytes)
    key = (path.absolute(), max_records, max_bytes, max_row_bytes, batch_trim)
    # A process may have stopped during its previous append. Separate the
    # incomplete row rather than merging it with the next valid JSON record.
    with path.open("a+b") as handle:
        st = os.fstat(handle.fileno())
        count = _diagnostic_cached_count(key, st)
        if (count is not None and count < max_records
                and st.st_size + len(line) <= max_bytes):
            # The cached count only proves the row count, not that the last
            # byte closed a row (e.g. an interrupted append from before the
            # cache was populated). Reuse the fast path only on a clean tail;
            # otherwise fall through so the separator below runs.
            complete = True
            if st.st_size:
                handle.seek(-1, os.SEEK_END)
                complete = handle.read(1) == b"\n"
            if complete:
                handle.write(line)
                handle.flush()
                _diagnostic_remember(key, os.fstat(handle.fileno()), count + 1)
                return
        handle.seek(0, os.SEEK_END)
        if handle.tell():
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                handle.write(b"\n")
        handle.write(line)
    with path.open("rb") as handle:
        tail = deque(_diagnostic_tail(handle, max_records + 1,
                                     max_bytes=max_bytes + max_row_bytes + 1))
    size = path.stat().st_size
    total = sum(map(len, tail))
    # Leave 10% headroom only for the limit that was actually crossed. Keep
    # the latest record even when it alone exceeds the low-water target.
    # Turn telemetry keeps exact rolling retention (used by existing routing).
    count_limit, byte_limit = max_records, max_bytes
    if batch_trim:
        if len(tail) > max_records:
            count_limit = max(1, max_records - max_records // 10)
        if total > max_bytes or (size > max_bytes and len(tail) < max_records + 1):
            byte_limit = max(len(line), max_bytes - max_bytes // 10)
    while len(tail) > count_limit or total > byte_limit:
        total -= len(tail.popleft())
    if not tail:
        raise ValueError("diagnostic retention cannot fit the marker row")
    # Do not rewrite the log unless the record or byte ceiling is reached.
    # A preexisting over-cap file must also be normalized on the next append.
    if size <= max_bytes and len(tail) <= max_records and total == size:
        _diagnostic_remember(key, path.stat(), len(tail))
        return
    temp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        with temp.open("wb") as handle:
            handle.writelines(tail)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(temp, path)
        _diagnostic_remember(key, path.stat(), len(tail))
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass

def _clear_jsonl(path: Path) -> int:
    """Clear a BYO-owned ledger under the caller's transaction lock."""
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise PermissionError("refusing to clear a redirected ledger")
    try:
        with path.open("rb") as handle:
            count = sum(1 for _ in handle)
    except FileNotFoundError:
        return 0
    try:
        path.unlink()
    except FileNotFoundError:
        return 0
    return count


def _require_owned_paths(home: Path, *paths: Path) -> None:
    """Fail closed on redirected BYO state paths before a destructive operation."""
    root = home.absolute()
    resolved = root.resolve()
    for path in paths:
        relative = path.absolute().relative_to(root)
        if path.resolve() != resolved / relative:
            raise ValueError(f"cannot clear redirected BYO state: {relative.as_posix()}")


def _clear_unprotected_jsonl(path: Path, *, run_ids: set[str], session_ids: set[str]) -> int:
    """Atomically remove JSONL rows not linked to protected Runs.

    Callers must hold both their thread lock and the stable file transaction
    lock. Malformed rows are kept; this is retention-aware deletion, not repair.
    """
    if not path.exists():
        return 0
    if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
        raise PermissionError("refusing to clear a redirected ledger")
    kept: list[bytes] = []
    removed = 0
    for line in path.read_bytes().splitlines(keepends=True):
        try:
            row = json.loads(line.decode("utf-8"))
        except (TypeError, ValueError, UnicodeError):
            kept.append(line)
            continue
        if not isinstance(row, dict):
            kept.append(line)
            continue
        run_id = str(row.get("run_id") or "")
        session_id = str(row.get("session_id") or "")
        if (run_id and run_id in run_ids) or (session_id and session_id in session_ids):
            kept.append(line)
        else:
            removed += 1
    if not removed:
        return 0
    temp = path.with_name(f"{path.name}.clear-{os.getpid()}-{threading.get_ident()}")
    try:
        with temp.open("wb") as handle:
            handle.writelines(kept)
            handle.flush()
            os.fsync(handle.fileno())
        # One attempt only: the original direct os.replace never retried.
        _replace_with_retry(temp, path, attempts=1)
    finally:
        temp.unlink(missing_ok=True)
    return removed


@contextmanager
def _file_transaction_lock(target: Path, *, timeout: float = 15.0):
    """Cross-process advisory lock on a *stable* sidecar, not the replaced JSON.

    The platform adapter owns msvcrt/flock details and keeps the lock file
    deliberately unlinked, so two processes cannot lock different inodes and
    both believe they own a run. The lock file name, the 15 s default timeout,
    the Windows 10 ms contention poll and TimeoutError-on-deadline semantics
    are unchanged. A timeout fails closed.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    if lock_path.is_symlink() or (hasattr(lock_path, "is_junction") and lock_path.is_junction()):
        raise PermissionError("refusing a redirected durable state lock")
    # No sentinel byte is written into an empty lock file. Both msvcrt (region
    # beyond EOF) and flock lock a zero-length file, and existing lock files
    # written by older versions keep working.
    with current_platform().file_lock(
        lock_path,
        timeout=timeout,
        message=f"timed out acquiring durable state lock: {lock_path.name}",
    ):
        yield


def _replace_with_retry(source: Path, target: Path, *, attempts: int = 5) -> None:
    """Bounded retry for Windows access/sharing/lock errors (5, 32, 33).

    Delegates to the platform adapter with the original attempt count,
    transient-code set and exponential backoff. Access denied can be transient
    (AV/indexers) or permanent; permanent failures propagate and there is no
    non-atomic fallback. The caller remains responsible for its
    transaction/locking contract.
    """
    current_platform().atomic_replace(source, target, attempts=attempts)


def _atomic_json_write(path: Path, payload: Mapping[str, Any]) -> None:
    """Replace whole JSON only after the new bytes have reached the OS.

    POSIX directory fsync also syncs the rename metadata where supported.
    Windows supports file fsync but not portable directory fsync via stdlib.
    A remote network drive may provide weaker semantics; no exactly-once claim.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex}")
    try:
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(dict(payload), handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(tmp, path)
        # Directory fsync is unsupported on some filesystems (and is a no-op
        # on Windows). Do not misrepresent that as an unperformed rename
        # (which already ran).
        try:
            current_platform().fsync_directory(path.parent)
        except OSError:
            pass
    finally:
        tmp.unlink(missing_ok=True)


