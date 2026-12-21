"""What Kiro Crew does when a usage limit runs out mid-turn, behind one preview.

A spent usage limit (``AcpError.usage_limit``) that names when it opens again
(``AcpError.usage_limit_reset_at``) is a wait, not a failure: the same request
succeeds after the reset, and every request before it fails the same way. With
the ``usage_limit_pause`` Feature Preview on, this module is the one rule every
surface follows (spec: ``docs/system-specs/common/error-handling.md``,
"Usage limit mid-turn"):

1. The turn that met the limit ends with its usage-limit row, as today. The
   chat's "continue after the reset" stays the person's opt-in
   (``dashboard/limit_continue.py``).
2. A Crew sub-agent (``spawn_run``) and a TaskRunner step wait on ONE dependency
   scope, :data:`SCOPE`, until the reset, then resume (``taskq/adapters/acp_provider``).
3. A scheduled agent job's run is not counted toward auto-pause; its next run
   waits for the reset; the bell rings once per window, not once per job
   (``kiro_crew.usage_limit_cron_hold``).
4. Background passes (consolidation, the chat title, tips, suggestions) send
   nothing until the reset (:func:`hold_in_force`).
5. Failover wins: a run whose ``agent.acp_failover`` chain moves it to another
   backend hops there instead of waiting.

A limit with no reset time, any limit while the preview is off, and every other
error keep today's behaviour: :func:`limit_reset_at` answers ``None``.

The hold and the notice are this process's memory. shortcut: a gateway restart
forgets them, so the first request after a restart meets the limit once more and
records it again; persist them if that one request ever matters. The hold is not
per backend either: a limit on one harness pauses background passes on another
until its reset; split it by backend once the error names its harness.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Final

from kiro_crew.limit_reset import MAX_RESET_AHEAD_SECS

#: The Feature Preview, under ``dashboard.feature_previews``, that turns the rule on.
USAGE_LIMIT_PAUSE_PREVIEW: Final[str] = "usage_limit_pause"

#: The dependency scope every Crew sub-agent and TaskRunner step waits on for a
#: spent limit: the allowance is the account's, not one model's.
SCOPE: Final[str] = "provider:usage_limit"

#: Two resets this close are the same window (one bell, not one per job).
_SAME_WINDOW_SECS: Final[float] = 60.0

_lock = threading.Lock()
_hold_until: float | None = None
_noticed_reset: float | None = None


def usage_limit_pause_on(cfg: Any = None) -> bool:
    """Whether the ``usage_limit_pause`` preview is on. Off when unreadable; never raises."""
    from kiro_crew.edition_locks import preview_on

    return preview_on(USAGE_LIMIT_PAUSE_PREVIEW, cfg)


def limit_reset_at(exc: BaseException, now: float | None = None) -> float | None:
    """Epoch seconds the spent limit on *exc* opens again, when the rule applies; else ``None``.

    ``None`` unless *exc* is tagged ``usage_limit``, names a reset ahead of *now*
    and within :data:`MAX_RESET_AHEAD_SECS`, and the preview is on (read last, so
    no other error reads config). Never raises.
    """
    if getattr(exc, "usage_limit", False) is not True:
        return None
    at = getattr(exc, "usage_limit_reset_at", None)
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        return None
    current = time.time() if now is None else now
    if not 0 < at - current <= MAX_RESET_AHEAD_SECS:
        return None
    return float(at) if usage_limit_pause_on() else None


def note_hold(reset_at: float) -> None:
    """Hold background passes until *reset_at*; a later reset extends the hold."""
    global _hold_until
    with _lock:
        if _hold_until is None or reset_at > _hold_until:
            _hold_until = float(reset_at)


def hold_until(now: float | None = None) -> float | None:
    """The reset background passes wait for, or ``None`` when none is in force."""
    with _lock:
        at = _hold_until
    current = time.time() if now is None else now
    if at is None or at <= current or not usage_limit_pause_on():
        return None
    return at


def hold_in_force(now: float | None = None) -> bool:
    """Whether background passes send nothing now (:func:`hold_until` is set)."""
    return hold_until(now) is not None


def record_hold(exc: BaseException) -> None:
    """Hold background passes until the reset *exc* names, when the rule applies to it."""
    reset_at = limit_reset_at(exc)
    if reset_at is not None:
        note_hold(reset_at)


def refuse_while_held(error: type[Exception]) -> None:
    """Raise *error* while background passes hold for a spent limit's reset."""
    if hold_in_force():
        raise error("usage limit spent until its reset")


def first_notice(reset_at: float) -> bool:
    """True once per window: the first caller for a reset rings the bell, later ones do not."""
    global _noticed_reset
    with _lock:
        if _noticed_reset is not None and abs(reset_at - _noticed_reset) <= _SAME_WINDOW_SECS:
            return False
        _noticed_reset = float(reset_at)
        return True


def reset_state() -> None:
    """Forget the hold and the notice. Test helper."""
    global _hold_until, _noticed_reset
    with _lock:
        _hold_until = None
        _noticed_reset = None


__all__ = [
    "SCOPE",
    "USAGE_LIMIT_PAUSE_PREVIEW",
    "first_notice",
    "hold_in_force",
    "hold_until",
    "limit_reset_at",
    "note_hold",
    "record_hold",
    "refuse_while_held",
    "reset_state",
    "usage_limit_pause_on",
]
