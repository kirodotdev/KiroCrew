"""What Kiro Crew does when a usage limit runs out mid-turn.

A spent usage limit (``AcpError.usage_limit``) whose reset is known is a wait,
not a failure: the same request succeeds after the reset, and every request
before it fails the same way. This module is the one rule every surface follows
(spec: ``docs/system-specs/common/error-handling.md``, "Usage limit mid-turn"):

1. The turn that met the limit ends with its usage-limit row, as before. The
   chat's "continue after the reset" stays the person's opt-in
   (``dashboard/limit_continue.py``).
2. A Crew sub-agent (``spawn_run``) and a TaskRunner step wait on ONE dependency
   scope, :data:`SCOPE`, until the reset, then resume (``taskq/adapters/acp_provider``). They
   resume early when a new sign-in's usage is read (:func:`note_account`) or a reading shows
   that no window is spent any more, as after an upgrade (:func:`note_usage_windows`).
3. A scheduled agent job's run is not counted toward auto-pause; its next run
   waits for the reset; the bell rings once per window, not once per job
   (``kiro_crew.usage_limit_cron_hold``).
4. Background passes (consolidation, the chat title, tips, suggestions) send
   nothing until the reset (:func:`hold_in_force`), or until the same early end.
5. Failover wins: a run whose ``agent.acp_failover`` chain moves it to another
   backend hops there instead of waiting.

The usage pause (:mod:`kiro_crew.usage_pause_rule`) holds the passes of rule 4 and the
jobs of rule 3 before any limit is met, once a window reaches the share the user picked.
At gateway boot, the same work waits for the first usage read attempt, for at most
:data:`INITIAL_READ_MAX_SECS`; exempt cron jobs and manual runs do not read that hold.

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
import hashlib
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
#: The hold of a Kiro limit whose reset was read off the usage (:func:`reset_from_usage`):
#: apart from the one above, since only this one ends when a reading shows no spent window.
_usage_hold_until: float | None = None
#: The reset of such a hold dropped with its account: its work wakes at the next sign-in.
_wake_owed_until = 0.0
_noticed_reset: float | None = None
_windows: tuple[UsageWindowReading, ...] = ()
_windows_account_generation: int | None = None
_account_generation_reader: Callable[[], int] | None = None
_refresh_requested = False
_limit_met_at: float | None = None
_account: tuple[str | None, ...] | None = None
#: The account scheduled jobs' saved holds are judged against (:func:`usage_hold_ends`):
#: the tag of the last account a reading named, "" before the first, :data:`_LEFT` once
#: that account was left and no reading named the next.
_hold_account = ""
_LEFT: Final[str] = "left"
_TAG_SALT: Final[bytes] = b"kiro-crew usage hold account"
#: Near two milliseconds, for each name in a usage reading (the count of an API key's digest).
_TAG_ROUNDS: Final[int] = 10_000
#: When every window the newest reading with windows shows spent has reset, 0.0 with none
#: spent; ``None`` before such a reading of this account.
_spent_until: float | None = None
_refresher: Callable[[], Awaitable[object]] | None = None
_refreshing: set[asyncio.Future[object]] = set()

#: The longest a caller waits for :func:`resolve_reset`'s reading: the usage
#: client's own deadline for one read.
_RESOLVE_SECS: Final[float] = 30.0
#: The same wait for a chat, whose error card waits on it: shorter, as a person watches.
CHAT_RESOLVE_SECS: Final[float] = 10.0
#: Scheduled model work waits at boot for at most the usage client's own fetch deadline.
#: A failed or wedged initial read therefore cannot hold unattended work forever.
INITIAL_READ_MAX_SECS: Final[float] = 180.0
_initial_read_started_at: float | None = None
_initial_read_deadline: float | None = None
_initial_read_catchup_pending = False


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
    empty *windows* is a reading without windows. A reading whose windows are all short of
    their limit, as after an upgrade, ends the hold and wakes the work waiting for its reset.
    The account generation is captured with the reading, so a later observed sign-in change
    invalidates these windows.
    """
    global _windows, _windows_account_generation, _limit_met_at, _spent_until, _usage_hold_until
    reset_at = spent_reset_at(list(windows))
    room = bool(windows) and not any(w.spent for w in windows)
    reader = _account_generation_reader
    generation = reader() if reader is not None else None
    with _lock:
        _windows = tuple(windows)
        _windows_account_generation = generation
        if windows:
            _spent_until = reset_at or 0.0
        wake = room and (_usage_hold_until or 0.0) > time.time()  # past its reset it woke already
        if room:
            _usage_hold_until = None
        if wake:
            _limit_met_at = None
        met = _limit_met_at is not None and time.monotonic() - _limit_met_at <= _LIMIT_MET_SECS
        # The same bound :func:`limit_reset_at` holds a wait to, so a far reset
        # (a spent monthly window) stops work as before and holds nothing.
        near = reset_at is not None and reset_at - time.time() <= MAX_RESET_AHEAD_SECS
        if met and near:
            _limit_met_at = None
        else:
            reset_at = None
    if wake:
        _wake_waiting_work()
    if reset_at is not None:
        note_hold(reset_at, from_usage=True)


def _wake_waiting_work() -> None:
    """Make the work waiting on :data:`SCOPE` due now.

    The wake is staged: one run goes first, and one that meets a limit again waits for that
    limit's reset with the rest. shortcut: the scope is one for all harnesses, so a run
    waiting on another harness's limit can be the one that goes first; split the scope by
    harness if that refused request ever matters.
    """
    from kiro_crew.taskq.dependency import current_coordinator  # lazy: a disabled queue loads none

    coordinator = current_coordinator()
    if coordinator is not None:
        coordinator.recovered(SCOPE)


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
    """The signed-in account changed: drop its windows, its hold and any 402 not yet read.

    Maybe signed out, so the work that waited for its reset waits on (:func:`note_account`).
    """
    global _hold_account, _spent_until
    _drop_account_state()
    with _lock:
        _hold_account = _LEFT
        _spent_until = None


def _drop_account_state() -> None:
    global _windows, _windows_account_generation, _hold_until, _usage_hold_until, _limit_met_at
    global _account, _wake_owed_until
    with _lock:
        _wake_owed_until = max(_wake_owed_until, _usage_hold_until or 0.0)
        _account = None
        _windows = ()
        _windows_account_generation = None
        _hold_until = _usage_hold_until = None
        _limit_met_at = None


def _account_tag(account: tuple[str | None, ...]) -> str:
    """Short digests of what names *account*, to save beside a hold: the store names no account.

    One digest for a sign-in to Crew; for kiro-cli's sign-in, one each for the source, the
    user id and the e-mail, empty for what a reading lacks (:func:`_same_account`). A new
    sign-in to Crew, or an API key read by a new gateway process, has a new identity and so
    a new tag: its held job runs once more, meets the limit and is held again.
    """
    vault_fp, *names = account
    parts: list[str | None] = [vault_fp] if vault_fp else ["kiro-cli", *names]
    return ".".join(_digest(part) if part else "" for part in parts)


def _digest(name: str) -> str:
    # A key derivation, not a bare hash: the salt is fixed so a restart gets the same tag,
    # and the rounds are what makes guessing an account from the store expensive.
    raw = hashlib.pbkdf2_hmac("sha256", name.encode("utf-8", "replace"), _TAG_SALT, _TAG_ROUNDS)
    return raw.hex()[:16]


def _same_account(one: str, other: str) -> bool:
    """Whether two tags can be one account: nothing both of them name differs."""
    return all(not a or not b or a == b for a, b in zip(one.split("."), other.split(".")))


def hold_account() -> str:
    """The tag of the account the newest reading named, "" when it named none.

    Saved beside a new hold, so the last account named before it is no answer. The tag
    keeps what earlier readings of the same account named and the newest one lacks.
    """
    with _lock:
        return "" if _account is None else _hold_account


def usage_hold_ends(account: str, until: float) -> float:
    """When a hold until *until*, read off the usage of *account* (its tag), ends; 0.0 at once.

    At once when the readings are for another account. Else no later than the windows the
    newest reading with windows still shows spent, so at once when it shows none. Judged on
    every read of the schedule and never written, so no save or late merge can lose or undo
    the end of a hold. Before this process has a reading, or for a hold that names no
    account, nothing disproves the account.
    """
    with _lock:
        current, spent_until = _hold_account, _spent_until
    if not _same_account(account, current):
        return 0.0
    return until if spent_until is None else min(until, spent_until)


def note_account(
    account: tuple[str | None, str | None], email: object = None, *, answered: bool = True
) -> None:
    """Usage was read for *account*: when the state here is another account's, drop it.

    An answer proves the sign-in works, so it wakes the work a dropped account left waiting,
    once, the same account back included. Not *answered* is a failed read: it wakes nothing.

    Kept here, not taken from the last reading served: a failure marker that names
    no account can come between the two accounts, and must not hide the change.
    *account* is the Crew sign-in's fingerprint and kiro-cli's user id; *email* names a
    kiro-cli sign-in that has no user id, such as a Builder ID. With none of them the
    account is unknown: it proves no change to the holds scheduled jobs saved
    (:func:`usage_hold_ends`).
    """
    global _account, _hold_account, _spent_until, _wake_owed_until
    named = (*account, email if isinstance(email, str) and not account[0] else None)
    known = named if any(named) else None
    tag = "" if known is None else _account_tag(known)
    with _lock:
        # A reading of the same account can lack the e-mail, so only another one is a change.
        changed = _account is not None and (
            named[:2] != _account[:2] or bool(named[2] and _account[2] and named[2] != _account[2])
        )
    if changed:
        _drop_account_state()
    with _lock:
        _account = known
        if not _same_account(tag, _hold_account):
            _hold_account = tag
            _spent_until = None
        elif tag:  # the same account: keep what an earlier reading named and this one lacks
            earlier = _hold_account.split(".")
            earlier += [""] * (tag.count(".") + 1 - len(earlier))
            _hold_account = ".".join(a or b for a, b in zip(tag.split("."), earlier))
        wake = answered and _wake_owed_until > time.time()
        if answered:
            _wake_owed_until = 0.0
    if wake:
        _wake_waiting_work()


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


def set_account_generation_reader(reader: Callable[[], int] | None) -> None:
    """Register the gateway's observed sign-in generation, or clear it.

    A configured reader makes windows account-scoped. A generation change leaves the
    prior reading available to its display cache but excludes it from pause decisions.
    """
    global _account_generation_reader
    _account_generation_reader = reader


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


def note_hold(reset_at: float, *, from_usage: bool = False) -> None:
    """Hold background passes until *reset_at*; a later reset extends the hold.

    *from_usage* is :func:`reset_from_usage` of the limit that was met: a reading can then
    end this hold early, and one newer than *reset_at* already may have.
    """
    global _hold_until, _usage_hold_until
    with _lock:
        if from_usage:
            if at := min(float(reset_at), _spent_until or 0.0):
                _usage_hold_until = max(_usage_hold_until or 0.0, at)
        else:
            _hold_until = max(_hold_until or 0.0, float(reset_at))


def begin_initial_read(now: float | None = None) -> None:
    """Hold threshold-governed work until the gateway's first read attempt finishes.

    The hold is armed only when the live config enables the rule. It expires after
    :data:`INITIAL_READ_MAX_SECS` even if the reader task never finishes.
    """
    from kiro_crew.usage_pause_rule import armed_percent

    global _initial_read_started_at, _initial_read_deadline, _initial_read_catchup_pending
    current = time.time() if now is None else now
    armed = armed_percent() is not None
    with _lock:
        _initial_read_started_at = current if armed else None
        _initial_read_deadline = current + INITIAL_READ_MAX_SECS if armed else None
        _initial_read_catchup_pending = armed


def finish_initial_read() -> None:
    """Release the boot hold and retain catch-up only when no reading pause replaced it."""
    from kiro_crew.usage_pause_rule import paused_until

    global _initial_read_started_at, _initial_read_deadline, _initial_read_catchup_pending
    reading_paused = paused_until() is not None
    with _lock:
        _initial_read_deadline = None
        if reading_paused:
            _initial_read_started_at = None
            _initial_read_catchup_pending = False


def initial_read_tick_since(now: float | None = None) -> float | None:
    """Cron's catch-up horizon while the boot hold stands, and once after it lifts.

    The timer receives one second before the read's starting minute while the hold is
    active. Once the attempt ends or its deadline passes, exactly one tick takes that
    horizon and retires it. A cron expression that matched earlier in the starting
    minute then runs once.
    """
    global _initial_read_started_at, _initial_read_catchup_pending
    current = time.time() if now is None else now
    with _lock:
        started = _initial_read_started_at
        if not _initial_read_catchup_pending or started is None:
            return None
        # Include a cron expression that matched earlier in the minute the gateway
        # started. `_skipped_cron_minute` uses a strict `minute > floor` test.
        horizon = float(int(started) // 60 * 60 - 1)
        if _initial_read_deadline is not None and _initial_read_deadline > current:
            return horizon
        _initial_read_started_at = None
        _initial_read_catchup_pending = False
        return horizon


def threshold_hold_until(now: float | None = None) -> float | None:
    """The reading-based pause or bounded boot-read hold, whichever ends later."""
    from kiro_crew.usage_pause_rule import armed_percent, paused_until

    current = time.time() if now is None else now
    reading = paused_until(current)
    with _lock:
        initial = _initial_read_deadline
    boot = (
        initial
        if initial is not None and initial > current and armed_percent() is not None
        else None
    )
    ahead = [at for at in (reading, boot) if at is not None]
    return max(ahead) if ahead else None


def spent_hold_until(now: float | None = None) -> float | None:
    """The reset for a spent-limit background hold, excluding the threshold pause."""
    with _lock:
        at = max(_hold_until or 0.0, _usage_hold_until or 0.0)
    current = time.time() if now is None else now
    return at if at > current else None


def hold_until(now: float | None = None) -> float | None:
    """The reset background passes wait for, or ``None`` when none is in force.

    The later of a spent limit's hold and the threshold hold, including its bounded
    boot read (:func:`threshold_hold_until`).
    """
    current = time.time() if now is None else now
    ahead = [t for t in (spent_hold_until(current), threshold_hold_until(current)) if t is not None]
    return max(ahead) if ahead else None


def reading_windows() -> tuple[UsageWindowReading, ...]:
    """The current account's newest windows, or empty when its generation changed."""
    reader = _account_generation_reader
    generation = reader() if reader is not None else None
    with _lock:
        if reader is not None and generation != _windows_account_generation:
            return ()
        return _windows


def spent_hold_in_force(now: float | None = None) -> bool:
    """Whether a spent usage limit, excluding the threshold pause, holds work now."""
    return spent_hold_until(now) is not None


def hold_in_force(now: float | None = None) -> bool:
    """Whether background passes send nothing now (:func:`hold_until` is set)."""
    return hold_until(now) is not None


async def record_hold(exc: BaseException) -> None:
    """Hold background passes until *exc*'s reset, read first when a Kiro 402 names none."""
    await resolve_reset(exc)
    reset_at = limit_reset_at(exc)
    if reset_at is not None:
        note_hold(reset_at, from_usage=reset_from_usage(exc))


def refuse_while_held(error: type[Exception]) -> None:
    """Raise *error* while a spent usage limit holds background passes."""
    if spent_hold_in_force():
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
    """Forget the hold, the notice, the windows, any refresh request and the refresher. Test helper."""
    global _hold_until, _noticed_reset, _windows, _windows_account_generation
    global _account_generation_reader, _refresh_requested, _limit_met_at, _refresher
    global _account, _hold_account, _spent_until, _initial_read_deadline
    global _initial_read_started_at, _initial_read_catchup_pending
    global _usage_hold_until, _wake_owed_until
    _refresher = None
    _account_generation_reader = None
    _initial_read_started_at = None
    _initial_read_deadline = None
    _initial_read_catchup_pending = False
    _refreshing.clear()
    with _lock:
        _usage_hold_until = None
        _wake_owed_until = 0.0
        _account = None
        _hold_account = ""
        _spent_until = None
        _hold_until = None
        _noticed_reset = None
        _windows = ()
        _windows_account_generation = None
        _refresh_requested = False
        _limit_met_at = None


__all__ = [
    "CHAT_RESOLVE_SECS",
    "INITIAL_READ_MAX_SECS",
    "SCOPE",
    "begin_initial_read",
    "finish_initial_read",
    "first_notice",
    "forget_account",
    "hold_account",
    "hold_in_force",
    "hold_until",
    "initial_read_tick_since",
    "limit_reset_at",
    "note_account",
    "note_hold",
    "note_published_windows",
    "note_usage_windows",
    "reading_windows",
    "record_hold",
    "refuse_while_held",
    "request_usage_refresh",
    "reset_from_usage",
    "reset_state",
    "resolve_reset",
    "set_account_generation_reader",
    "set_usage_refresher",
    "spent_hold_in_force",
    "spent_hold_until",
    "take_refresh_request",
    "threshold_hold_until",
    "usage_hold_ends",
]
