"""Deliberate full erasure of BYO-owned terminal Run history.

Kept separate from automatic retention, which may only prune safe completed
Runs. This operation deliberately loses recovery evidence and must be gated at
both API/UI and Run-store levels.
"""
from __future__ import annotations

import json
import math
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Mapping, Any

from ..paths import session_snapshot_name
from ..state_io import _file_transaction_lock

_TERMINAL = frozenset({'completed', 'failed', 'cancelled'})


class TurnHistoryBusy(ValueError):
    """Preflight refusal: no history has been modified by this request."""

    code = "HISTORY_TURN_BUSY"


def idle_turn_locks(root: Path) -> frozenset[str]:
    """Called under the admission fence, so no new turn can acquire a lock."""
    idle = set()
    for path in root.glob("*.turn.lock"):
        try:
            with _file_transaction_lock(path.with_suffix(""), timeout=0):
                idle.add(path.name)
        except TimeoutError as exc:
            raise TurnHistoryBusy("active or unfinished Turn prevents full history clear; no history deleted by this request. Stop active conversations or Bots and retry after cancellation completes.") from exc
    return frozenset(idle)


@contextmanager
def idle_history_fence(ledger: Any, root: Path, *, grace: float = 0.75):
    """Retry only the preflight, never a partly committed purge.

    Release admission before waiting: an active Turn may need this same
    fence to finish Run bookkeeping. After a successful scan, retain it
    through the destructive operation. Never remove stable sidecars.
    """
    deadline = time.monotonic() + grace
    while True:
        with ledger.history_fence():
            try:
                idle = idle_turn_locks(root)
            except TurnHistoryBusy:
                if time.monotonic() >= deadline:
                    raise
            else:
                yield idle
                return
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))


def _purgeable(record: Any, active_lease: Callable[[Mapping[str, Any]], bool], idle: frozenset[str]) -> bool:
    if not isinstance(record, dict) or active_lease(record):
        return False
    if record.get("status") in _TERMINAL:
        return True
    # An expired timestamp alone cannot prove a process stopped. Require a
    # known, idle Turn fence and a real lease before discarding abandoned Runs.
    lease = record.get("lease")
    sid = record.get("session_id")
    if record.get("status") != "running" or not isinstance(lease, dict) or not isinstance(sid, str) or not sid:
        return False
    expires = lease.get("expires_at")
    lock_name = Path(session_snapshot_name(sid)).with_suffix(".turn.lock").name
    return (bool(lease.get("owner_token")) and isinstance(expires, (int, float))
            and math.isfinite(expires) and expires > 0 and lock_name in idle)


def _verify(root: Path, active_lease: Callable[[Mapping[str, Any]], bool], idle: frozenset[str]) -> list[Path]:
    if root.is_symlink() or (hasattr(root, 'is_junction') and root.is_junction()):
        raise ValueError('cannot clear redirected Run directory')
    paths = sorted(root.glob('*.json'))
    for path in paths:
        if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
            raise ValueError('cannot clear redirected Run history')
        with _file_transaction_lock(path):
            try:
                record = json.loads(path.read_text(encoding='utf-8'))
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as exc:
                raise ValueError('cannot verify damaged Run history before clearing') from exc
            if not isinstance(record, dict):
                raise ValueError('invalid Run history; repair required before clearing')
            if not _purgeable(record, active_lease, idle):
                raise ValueError('active or unfinished Run prevents full history clear')
    return paths


def assert_purgeable(root: Path, active_lease: Callable[[Mapping[str, Any]], bool]) -> None:
    _verify(root, active_lease, frozenset())


def purge(root: Path, active_lease: Callable[[Mapping[str, Any]], bool], idle: frozenset[str] = frozenset()) -> int:
    """Inspect the entire directory under the caller's Run admission fence."""
    paths = _verify(root, active_lease, idle)
    removed = 0
    for path in paths:
        with _file_transaction_lock(path):
            # Recheck in case a concurrent writer changed this record.
            if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
                raise ValueError('cannot clear redirected Run history')
            try:
                record = json.loads(path.read_text(encoding='utf-8'))
                if not _purgeable(record, active_lease, idle):
                    raise ValueError('Run changed during history clear')
                path.unlink()
            except FileNotFoundError:
                continue
            removed += 1
    return removed


def prune_completed(
    root: Path, max_runs: int, safe_to_clear: Callable[[Mapping[str, Any]], bool],
) -> None:
    """Automatic retention only prunes provably safe Runs; never recovery data."""
    try:
        paths = sorted(root.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    overflow = max(0, len(paths) - max_runs)
    for path in reversed(paths):
        if overflow <= 0:
            break
        try:
            with _file_transaction_lock(path):
                record = json.loads(path.read_text(encoding='utf-8'))
                if not isinstance(record, dict) or not safe_to_clear(record):
                    continue
                path.unlink()
                overflow -= 1
        except (OSError, ValueError):
            continue
