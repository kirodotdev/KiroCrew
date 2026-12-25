"""When the hook reconciler retries an app whose hooks failed to load.

An app whose hooks did not come up (an ``on_startup`` that raised, was refused or
timed out, a ``routes`` hook that failed to import, an enable that raised) is left
UNRECORDED in the shared loaded-signature registry of
:mod:`kiro_crew.apps.hooks_integration`, so :mod:`kiro_crew.apps.hook_reconcile`
loads it again on a later tick and the app recovers by itself once a transient
fault clears. A fault that never clears would otherwise be retried on every tick
for the life of the gateway, and every attempt runs the app's ``on_startup`` and
``on_shutdown``, writes their audit rows and logs a full traceback. This module
spaces those attempts out and keeps the log readable:

* **Backoff.** After the Nth failed load the next attempt waits
  ``FIRST_RETRY_DELAY_SECS * 2 ** (N - 1)`` seconds, at most
  ``MAX_RETRY_DELAY_SECS``. The first retry is the reconciler's next tick, so a
  transient fault still clears as fast as it did, and a load that keeps failing
  settles at one attempt per ``MAX_RETRY_DELAY_SECS``.
* **One traceback per distinct error.** :func:`repeats_last_error` tells the
  lifecycle dispatcher and the reconciler whether a load failed with the same
  exception type and message as this app's previous failure. A repeat is logged
  without its traceback, and the reconciler's one line per failed attempt names
  the attempt count and the delay to the next one.

The state is per gateway process, one entry per app whose load failed. An entry
ends when the app's hooks load (``record_loaded_hook_signature``), when its hook
signature changes (new code or a rotated secret is a fresh start), when the app is
enabled from the dashboard, and when it is disabled or uninstalled.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

#: The wait before the first retry. Equal to the hook reconciler's poll interval,
#: so the first retry is its next tick; nothing runs between ticks, so a smaller
#: value would change nothing.
FIRST_RETRY_DELAY_SECS = 15.0

#: The longest wait between two attempts, however many have failed: a load that
#: never succeeds is retried once per this many seconds.
MAX_RETRY_DELAY_SECS = 600.0

#: Doublings past which the delay is the cap anyway. Bounds the power so a count
#: that grows for weeks never overflows the float it is multiplied into.
_MAX_DOUBLINGS = 32


@dataclass
class _Backoff:
    """One app's failed loads since its last fresh start."""

    #: The hook signature the failures were seen under; ``None`` until the
    #: reconciler records one (a failure at boot or from the dashboard has none).
    signature: tuple[Any, ...] | None = None
    #: Failed loads the reconciler has recorded.
    failures: int = 0
    #: ``time.monotonic()`` reading before which no retry is due.
    retry_at: float = 0.0
    #: ``(exception type, message)`` of the latest failure, for the log dedupe.
    last_error: tuple[str, str] | None = None


_backoffs: dict[str, _Backoff] = {}


def retry_delay(failures: int) -> float:
    """Seconds to wait after the ``failures``-th failed load before the next one."""
    doublings = min(max(failures - 1, 0), _MAX_DOUBLINGS)
    return min(FIRST_RETRY_DELAY_SECS * 2**doublings, MAX_RETRY_DELAY_SECS)


def load_due(app_name: str, signature: tuple[Any, ...]) -> bool:
    """Whether the reconciler may try to load ``app_name``'s hooks now.

    True for an app with no failed load, and for one whose hooks changed since
    they failed: the entry is dropped, so the new code starts at the first delay
    and its first failure is logged in full.
    """
    entry = _backoffs.get(app_name)
    if entry is None:
        return True
    if entry.signature is not None and entry.signature != signature:
        del _backoffs[app_name]
        return True
    return time.monotonic() >= entry.retry_at


def record_failed_load(app_name: str, signature: tuple[Any, ...]) -> tuple[int, float]:
    """Count one failed load under ``signature``; return the count and the next delay.

    The delay runs from now, the end of the attempt, so the next attempt is never
    sooner than it says however long the failed one took.
    """
    entry = _backoffs.setdefault(app_name, _Backoff())
    entry.signature = signature
    entry.failures += 1
    delay = retry_delay(entry.failures)
    entry.retry_at = time.monotonic() + delay
    return entry.failures, delay


def failed_loads(app_name: str) -> int:
    """Failed loads the reconciler recorded for ``app_name`` since its last fresh start."""
    entry = _backoffs.get(app_name)
    return entry.failures if entry is not None else 0


def repeats_last_error(app_name: str, exc: BaseException) -> bool:
    """Whether ``exc`` repeats the failure ``app_name``'s last load ended with.

    Keyed on the exception's type and message, and remembers ``exc`` for the
    next call. A caller logs the full traceback only when this is False, so a
    load that fails the same way every time logs it once, and a new error, or
    the same one after a fresh start, is logged in full again.
    """
    exc_type = type(exc)
    try:
        message = str(exc)
    except Exception:  # noqa: BLE001 - a broken __str__ must not hide the failure
        message = ""
    key = (f"{exc_type.__module__}.{exc_type.__qualname__}", message)
    entry = _backoffs.setdefault(app_name, _Backoff())
    repeated = entry.last_error == key
    entry.last_error = key
    return repeated


def forget(app_name: str) -> None:
    """End ``app_name``'s backoff: its next load is attempted at once and logged in full."""
    _backoffs.pop(app_name, None)


def backed_off_apps() -> list[str]:
    """Every app with a failed load on record, so the reconciler can end its entry."""
    return list(_backoffs)


def forget_all() -> None:
    """End every app's backoff (gateway shutdown, tests)."""
    _backoffs.clear()
