"""What Kiro Crew does when a usage limit runs out mid-turn.

A spent usage limit (``AcpError.usage_limit``) whose reset is known is a wait,
not a failure: the same request succeeds after the reset, and every request
before it fails the same way. This module is the one rule every surface follows
(spec: ``docs/system-specs/common/error-handling.md``, "Usage limit mid-turn"):

1. The turn that met the limit ends with its usage-limit row, as before. The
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

The reset is the error's own "resets ..." clause when it has one. A Kiro 402
(``AcpError.kiro_usage_limit``) has none: it names neither its window nor its
reset, so the raise path asks for a usage refresh (:func:`request_usage_refresh`),
and the reset is the latest reset among the spent windows of the newest
GetUsageLimits reading (:func:`note_usage_windows`). A limit with no known reset
keeps the plain stop: :func:`limit_reset_at` answers ``None``. A usage bar at
100% never stops anything by itself: only a 402 does.

The hold, the notice and the windows are this process's memory. shortcut: a
gateway restart forgets them, so the first request after a restart meets the
limit once more and records it again; persist them if that one request ever
matters. A cron run, a sub-agent, a TaskRunner step, a workflow agent call and a
consolidation pass read usage once before they decide (:func:`resolve_reset`,
through the dashboard's own refresh), and callers that meet the limit together share
that read; a process with no dashboard reads none, so its request keeps the plain
stop. The chat's error card waits for the same read, at most
:data:`CHAT_RESOLVE_SECS`. The hold is not per backend either: a limit on one harness
pauses background passes on another until its reset; split it by backend once
the error names its harness.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Final

from kiro_crew.limit_reset import MAX_RESET_AHEAD_SECS
from kiro_crew.usage_limit_contract import UsageWindowReading, spent_reset_at

logger = logging.getLogger(__name__)

#: The dependency scope every Crew sub-agent and TaskRunner step waits on for a
#: spent limit: the allowance is the account's, not one model's.
SCOPE: Final[str] = "provider:usage_limit"

#: Two resets this close are the same window (one bell, not one per job).
_SAME_WINDOW_SECS: Final[float] = 60.0

#: How long after a Kiro 402 a reading's spent window still holds background
#: passes: two of the dashboard's usage refresh intervals.
_LIMIT_MET_SECS: Final[float] = 1200.0

_lock = threading.Lock()
_hold_until: float | None = None
_noticed_reset: float | None = None
_windows: tuple[UsageWindowReading, ...] = ()
_refresh_requested = False
_limit_met_at: float | None = None
_account: tuple[str | None, ...] | None = None
#: The last account a reading named, kept across readings that name none.
_named_account: tuple[str | None, ...] | None = None
_refresher: Callable[[], Awaitable[object]] | None = None
_refreshing: set[asyncio.Future[object]] = set()
_hold_releaser: Callable[[], None] | None = None

#: The longest a caller waits for :func:`resolve_reset`'s reading: the usage
#: client's own deadline for one read.
_RESOLVE_SECS: Final[float] = 30.0
#: The same wait for a chat, whose error card waits on it: shorter, as a person watches.
CHAT_RESOLVE_SECS: Final[float] = 10.0


def request_usage_refresh() -> None:
    """Ask for a fresh GetUsageLimits reading: a Kiro 402 was just met.

    The dashboard's next usage poll takes the request (:func:`take_refresh_request`)
    and refreshes, so the bars show the spent window and its reset, and the reading
    that lands holds background passes until that reset (:func:`note_usage_windows`).
    """
    global _refresh_requested, _limit_met_at
    with _lock:
        _refresh_requested = True
        _limit_met_at = time.monotonic()


def take_refresh_request() -> bool:
    """Whether a refresh was asked for since the last call; clears the request."""
    global _refresh_requested
    with _lock:
        asked, _refresh_requested = _refresh_requested, False
    return asked


def note_usage_windows(windows: Sequence[UsageWindowReading]) -> None:
    """Keep the newest reading's windows; after a Kiro 402, hold until its spent window resets.

    A spent window alone stops nothing (bonus or pack credits may still pay), so the
    hold starts only when a Kiro 402 was met in the last :data:`_LIMIT_MET_SECS`. An
    empty *windows* is a reading without windows. A reading with windows and none spent
    ends the holds saved on scheduled jobs (:func:`set_hold_releaser`).
    """
    global _windows, _limit_met_at
    reset_at = spent_reset_at(list(windows))
    with _lock:
        _windows = tuple(windows)
        met = _limit_met_at is not None and time.monotonic() - _limit_met_at <= _LIMIT_MET_SECS
        # The same bound :func:`limit_reset_at` holds a wait to, so a far reset
        # (a spent monthly window) stops work as before and holds nothing.
        near = reset_at is not None and reset_at - time.time() <= MAX_RESET_AHEAD_SECS
        if met and near:
            _limit_met_at = None
        else:
            reset_at = None
    if reset_at is not None:
        note_hold(reset_at)
    if windows and not any(w.spent for w in windows):
        _release_saved_holds()


def note_published_windows(published: object) -> None:
    """:func:`note_usage_windows` for a published reading's ``windows`` (``{name, percent, resets_at?}``)."""
    rows = published if isinstance(published, list) else []
    readings = [
        UsageWindowReading(
            str(w.get("name", "")),
            float(w["percent"]),
            float(w["resets_at"]) if isinstance(w.get("resets_at"), (int, float)) else None,
        )
        for w in rows
        if isinstance(w, dict) and isinstance(w.get("percent"), (int, float))
    ]
    note_usage_windows(readings)


def forget_account() -> None:
    """The signed-in account changed: drop its windows, its hold and any 402 not yet read."""
    global _named_account
    _drop_account_state()
    with _lock:
        _named_account = None
    _release_saved_holds()


def _drop_account_state() -> None:
    global _windows, _hold_until, _limit_met_at, _account
    with _lock:
        _account = None
        _windows = ()
        _hold_until = None
        _limit_met_at = None


def set_hold_releaser(releaser: Callable[[], None] | None) -> None:
    """Register what ends the holds saved on scheduled jobs, or clear it.

    The jobs keep their hold in the cron store, out of this module's reach. *releaser*
    runs on the event loop and must not block. It ends only a hold whose reset came
    from a usage reading (:func:`reset_from_usage`): another harness's limit says
    nothing about this account.
    """
    global _hold_releaser
    _hold_releaser = releaser


def _release_saved_holds() -> None:
    releaser = _hold_releaser
    if releaser is None:
        return
    try:
        releaser()
    except Exception:  # noqa: BLE001 - the usage reading that asked must still land
        logger.warning("Could not end the scheduled jobs' usage-limit holds", exc_info=True)


def note_account(account: tuple[str | None, ...]) -> None:
    """Usage was read for *account*: when the state here is another account's, drop it.

    Kept here, not taken from the last reading served: a failure marker that names
    no account can come between the two accounts, and must not hide the change.
    An *account* of only empty parts is an unknown one: it proves no change, so the
    holds saved on scheduled jobs end only at a named account that is not the last named.
    """
    global _account, _named_account
    known = account if any(account) else None
    with _lock:
        changed = _account is not None and _account != known
        moved = known is not None and _named_account not in (None, known)
    if changed:
        _drop_account_state()
    with _lock:
        _account = known
        _named_account = known or _named_account
    if moved:
        _release_saved_holds()


def reset_from_usage(exc: BaseException) -> bool:
    """Whether *exc*'s reset is read off the account's usage: a Kiro limit that names none."""
    return (
        getattr(exc, "usage_limit_reset_at", None) is None
        and getattr(exc, "kiro_usage_limit", False) is True
    )


def _known_reset(exc: BaseException) -> object:
    if not reset_from_usage(exc):
        return getattr(exc, "usage_limit_reset_at", None)
    with _lock:
        windows = list(_windows)
    return spent_reset_at(windows)


def limit_reset_at(exc: BaseException, now: float | None = None) -> float | None:
    """Epoch seconds the spent limit on *exc* opens again, when it is known; else ``None``.

    ``None`` unless *exc* is tagged ``usage_limit`` and its reset (its own clause,
    else for a Kiro limit the newest reading's spent windows) is ahead of *now* and
    within :data:`MAX_RESET_AHEAD_SECS`. Never raises.
    """
    if getattr(exc, "usage_limit", False) is not True:
        return None
    at = _known_reset(exc)
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        return None
    current = time.time() if now is None else now
    if not 0 < at - current <= MAX_RESET_AHEAD_SECS:
        return None
    return float(at)


def set_usage_refresher(refresher: Callable[[], Awaitable[object]] | None) -> None:
    """Register how this process reads usage now (the dashboard's usage refresh), or clear it."""
    global _refresher
    _refresher = refresher


async def resolve_reset(exc: BaseException, timeout: float = _RESOLVE_SECS) -> None:
    """Read usage once, now, for a Kiro 402 whose reset is not known yet.

    The 402 names no reset, so before a caller decides between waiting and failing
    (a cron run, a sub-agent, a TaskRunner step, a workflow agent call, a
    consolidation pass) the reading that names the spent window is fetched here,
    bounded by *timeout*; the reading notes its windows (:func:`note_usage_windows`)
    and :func:`limit_reset_at` then answers. Parallel runs meet one limit together,
    so a caller joins the read another one started. No refresher (no dashboard in this
    process), any other error, or a reset already known returns at once. A slow refresh
    goes on after *timeout* and the caller keeps today's stop. Never raises.
    """
    if getattr(exc, "kiro_usage_limit", False) is not True or limit_reset_at(exc) is not None:
        return
    refresher = _refresher
    if refresher is None:
        return
    try:
        task = next((t for t in _refreshing if not t.done()), None)
        if task is None:
            task = asyncio.ensure_future(refresher())
            _refreshing.add(task)
            task.add_done_callback(_refreshing.discard)
        await asyncio.wait_for(asyncio.shield(task), timeout)
    except Exception:  # noqa: BLE001 - a failed read keeps today's stop
        logger.debug("Usage read after a usage limit failed", exc_info=True)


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
    if at is None or at <= current:
        return None
    return at


def hold_in_force(now: float | None = None) -> bool:
    """Whether background passes send nothing now (:func:`hold_until` is set)."""
    return hold_until(now) is not None


async def record_hold(exc: BaseException) -> None:
    """Hold background passes until *exc*'s reset, read first when a Kiro 402 names none."""
    await resolve_reset(exc)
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
    """Forget the holds, the notice, the windows, any refresh request and both hooks. Test helper."""
    global _hold_until, _noticed_reset, _windows, _refresh_requested, _limit_met_at, _refresher
    global _account, _named_account, _hold_releaser
    _refresher = None
    _hold_releaser = None
    _refreshing.clear()
    with _lock:
        _account = None
        _named_account = None
        _hold_until = None
        _noticed_reset = None
        _windows = ()
        _refresh_requested = False
        _limit_met_at = None


__all__ = [
    "CHAT_RESOLVE_SECS",
    "SCOPE",
    "first_notice",
    "forget_account",
    "hold_in_force",
    "hold_until",
    "limit_reset_at",
    "note_account",
    "note_hold",
    "note_published_windows",
    "note_usage_windows",
    "record_hold",
    "refuse_while_held",
    "request_usage_refresh",
    "reset_from_usage",
    "reset_state",
    "resolve_reset",
    "set_hold_releaser",
    "set_usage_refresher",
    "take_refresh_request",
]
