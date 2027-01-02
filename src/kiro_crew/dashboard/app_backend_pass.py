"""One list of the app backends' processes, shared by calls that wait together.

``token_auth_sessionless`` asks of every internal call that names a session whether an app
backend made it, and over Linux TCP reads only the descriptors of the backends' processes.
Calls that wait together share one list of them. The list only says whose descriptors a
call's own lookup reads; it never decides a call. An empty list means no backend.
"""

from __future__ import annotations

import threading
from typing import NamedTuple


class BackendPass(NamedTuple):
    """What one pass found."""

    number: int
    #: ``apps.backend.backend_process_candidates``.
    candidates: frozenset[int] | None


_lock = threading.Lock()
_begun = 0  # process-cache-ok: a count that only orders the passes, no per-test data
_last: BackendPass | None = None


def passes_begun() -> int:
    """How many passes have begun: read when a call comes in, for :func:`backend_pass`."""
    return _begun


def backend_pass(after: int | None = None) -> frozenset[int] | None:
    """The backends' processes, from a pass with a number above *after*; else a new pass.

    The answer is that of ``apps.backend.backend_process_candidates``, and without *after*
    a new pass reads it. So a call is given a list read after it came in, as if it had
    listed alone; an earlier pass could miss a process that a backend started since. A pass
    that raised is not kept.
    """
    from kiro_crew.apps.backend import backend_process_candidates

    global _begun, _last
    with _lock:
        if _last is None or after is None or _last.number <= after:
            _begun += 1  # Before anything is read.
            number = _begun
            _last = BackendPass(number, backend_process_candidates())
        return _last.candidates
