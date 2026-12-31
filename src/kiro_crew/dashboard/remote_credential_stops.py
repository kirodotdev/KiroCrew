"""How many times this gateway paused or revoked one of the owner's ``owner_remote``
credentials.

A turn takes the count as it is asked for and compares it before it runs a call unasked
(``apps.app_member_unattended``). Every pause and revoke is written by this gateway (the
terminal asks it over HTTP) and no turn outlives it, so the count is kept in memory."""

from __future__ import annotations

import threading

_count = 0
_count_lock = threading.Lock()


def note() -> None:
    """One credential is being paused or revoked. Call it under the record's lock, or once
    a revoke failed, which may be for want of that lock."""
    global _count
    with _count_lock:
        _count += 1


def count() -> int:
    return _count
