"""Count repeated app token exchange refusals instead of writing a row for each.

``POST /api/apps/<name>/token`` refuses a missing or wrong ``X-App-Secret``. An app
whose secret went stale keeps retrying as often as it polls, and one audit row per
refusal let a single app rotate the security event log every few hours, pushing every
other event out of the retained segments. A streak of identical refusals (same app,
same reason, same ``forwarded`` verdict) is written as:

* its first refusal, a row as before, answered 403;
* every later refusal counted instead of written, and answered 429 ``auth_throttled``
  with ``Retry-After``, which is how the gateway's other self-authenticating routes
  answer repeated failed auth. The request audit writes no row for it either;
* one summary row at the end of each :data:`WINDOW_SECS` window that counted any,
  carrying the count and the first and last counted times. A whole window with no
  refusal ends the streak, so the next refusal is a first row again.

The name comes from the URL, so a caller can send a new one with every request. A name
with no owner grant (``apps.host_exec_grants``) is therefore counted under one key,
:data:`NOT_ENABLED_KEY`, and new names write no first row each. Which status a refusal
gets is still decided by its own full name, whether granted or not, so the answer does
not tell a caller which names the owner enabled, and no other name shares it.

A grant writes the app's pending summaries before its own row and ends its streaks. It
leaves the status table as it is, so a refusal's answer does not tell a caller that the
real app signed in. Only a minted token is a grant: a valid secret that is refused later,
such as for a paused Crew API grant, ends nothing. Every planned end of
the process writes whatever is pending and stops counting (:func:`close`, wired by
:func:`install`): the dashboard's ``on_cleanup`` on a normal shutdown, and the
pre-exec seam on the in-place restart and on an exit whose shutdown ran out of time,
which both skip that hook and then drain the SEL queue. The owner's
``/kirocrew restart`` calls :func:`close` before its own drain. The routes still
serve until the process ends, so a refusal after that write is written and answered
403 like a first one, and no count is left in memory for the exit to drop. Only a
crash or the second-signal force exit loses counts, at most one window of them.

The secret is checked on every request before this module is asked, so a corrected
secret is granted at once, streak or not, and a caller sending wrong secrets cannot
lock the real app out. Like the webhook failed-auth throttle this is in memory and
per process: it bounds audit volume and is not a security boundary. It is mutated
only on the event loop.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from aiohttp import web

from kiro_crew.apps.manifest_names import APP_NAME_MAX_LENGTH
from kiro_crew.dashboard.origin import mark_audit_counted
from kiro_crew.pre_exec_stops import register_pre_exec_stop

logger = logging.getLogger(__name__)

#: This module's name on the pre-exec seam (``kiro_crew.pre_exec_stops``).
PRE_EXEC_STOP_NAME = "App token refusal summaries"

#: One counting window. A streak writes at most one summary row per window.
WINDOW_SECS = 300.0
#: ``Retry-After`` on a repeated refusal, so an app that honours it tries once a minute.
RETRY_AFTER_SECS = 60
#: Entries in each table. No bound ever removes or changes a live entry. The app name
#: comes from the URL, so a caller can mint keys of :data:`_answered`. At its bound a
#: new key takes the place of keys whose window ended. With none ended it is not
#: recorded, so it gets a 403, and a warning counts such refusals once per window.
#: :data:`_streaks` holds granted names, which a caller cannot mint, and the fixed keys.
#: At its bound a new granted name ends the streaks whose last refusal is a window old,
#: and with none ended it is counted under :data:`TABLE_FULL_KEY`. A streak key keeps
#: at most ``APP_NAME_MAX_LENGTH`` characters of the name, which is as long as an
#: installed app's name can be. A status key keeps a name of that length, or the
#: fixed-length digest of a longer one. Every key holds a reason from the handler's
#: fixed set.
_MAX_STREAKS = 1024

#: The name every refusal of a name with no owner grant is counted under. An app name
#: is kebab-case (``manifest_names.KEBAB_RE``), so no granted app has this name.
NOT_ENABLED_KEY = "(app not enabled)"
#: The name a granted app's refusal is counted under when :data:`_streaks` is full of
#: live streaks. Not kebab-case either. Its summary is the operator's record that the
#: table was full, and it is written at its window's end, not on one app's grant.
TABLE_FULL_KEY = "(refusal table full)"
#: Keys the bound of :data:`_streaks` does not count: at most two reasons times three
#: ``forwarded`` values each.
_FIXED_NAMES = frozenset({NOT_ENABLED_KEY, TABLE_FULL_KEY})

#: (app name, refusal reason, ``metadata.forwarded`` of the refused request).
_Key = tuple[str, str, "bool | None"]
#: The same, with a name longer than any app's replaced by its SHA-256 digest. A digest
#: is ``bytes``, so it never equals a name.
_StatusKey = tuple["str | bytes", str, "bool | None"]


@dataclass
class _Streak:
    window_start: float
    last_seen: float
    count: int = 0
    first_at: str = ""
    last_at: str = ""


#: Counting streaks: a granted app's under its own name, every other name's under
#: :data:`NOT_ENABLED_KEY`. A streak decides whether a refusal is written or counted.
_streaks: dict[_Key, _Streak] = {}
#: Monotonic time of each name's last refusal, granted or not. Decides 403 or 429.
_answered: dict[_StatusKey, float] = {}
_flush_handle: asyncio.TimerHandle | None = None
_flush_loop: asyncio.AbstractEventLoop | None = None
#: Set by :func:`close`. From then on no refusal is counted.
_closed = False
#: Refusals :data:`_answered` could not record since its last warning, and the
#: monotonic time of that warning.
_status_overflow = 0
_status_overflow_warned: float | None = None


def refuse(
    request: web.Request,
    app_name: str,
    reason: str,
    code: str,
    hint: str | None = None,
    *,
    enabled: bool,
) -> web.Response:
    """Answer one refused exchange: a 403 or a 429, written as a row or counted.

    *reason* is the row's ``error``, the body's ``error`` and part of both keys.
    *enabled* is whether *app_name* holds the owner's grant; a name without one is
    counted under :data:`NOT_ENABLED_KEY`. *code* is the 403's ``code``; the 429 says
    ``auth_throttled`` and keeps *hint*. The 429 answers a name refused again inside a
    window. A counted refusal marks *request* so the request audit writes no row of its
    own for it (``origin.AUDIT_COUNTED_KEY``): the window's summary row records it.
    After :func:`close` every refusal is a row and a 403.
    """
    repeat = counted = False
    if not _closed:
        # circular import: sel_request_provenance -> sel -> dashboard
        from kiro_crew.sel_request_provenance import current_request_forwarded

        forwarded = current_request_forwarded()
        repeat = _answered_again((_status_name(app_name), reason, forwarded))
        name = app_name[:APP_NAME_MAX_LENGTH]
        counted = _is_repeat((name if enabled else NOT_ENABLED_KEY, reason, forwarded))
    if counted:
        mark_audit_counted(request)
    else:
        # Late-bound so a test's patch of ``kiro_crew.sel.sel`` reaches it.
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=app_name,
            operation="app_token_exchange",
            outcome="denied",
            source="app_auth",
            error=reason,
        )
    if repeat:
        return web.json_response(
            {
                "error": reason,
                "code": "auth_throttled",
                "hint": hint,
                "retryAfter": RETRY_AFTER_SECS,
            },
            status=429,
            headers={"Retry-After": str(RETRY_AFTER_SECS)},
        )
    return web.json_response({"error": reason, "code": code, "hint": hint}, status=403)


def release(app_name: str) -> None:
    """Write *app_name*'s pending summaries and end its streaks. Called on a grant.

    The status table is left as it is. The exchange route needs no dashboard token, so
    a refusal's 403 or 429 must not change when another caller proves the secret.
    """
    name = app_name[:APP_NAME_MAX_LENGTH]
    for key in [k for k in _streaks if k[0] == name]:
        _end(key)


def write_pending() -> None:
    """Write every pending summary and forget every streak."""
    global _flush_handle
    for key in list(_streaks):
        _end(key)
    if _flush_handle is not None:
        _flush_handle.cancel()
        _flush_handle = None


def close() -> None:
    """Write every pending summary and count no refusal after it. For a planned exit."""
    global _closed
    _closed = True
    write_pending()
    _answered.clear()


async def write_pending_at_exit(_app: web.Application | None = None) -> None:
    """``on_cleanup`` hook and pre-exec stop: :func:`close`.

    Safe to repeat. With nothing pending it writes nothing.
    """
    close()


def install(app: web.Application) -> None:
    """Write the pending summaries on every planned end of the process.

    ``on_cleanup`` runs on a normal shutdown. The in-place restart's exec and the exit
    after a shutdown that ran out of time skip it, and both run the pre-exec seam
    before they drain the SEL queue, so the stop stays registered for the process.
    """
    app.on_cleanup.append(write_pending_at_exit)
    register_pre_exec_stop(PRE_EXEC_STOP_NAME, write_pending_at_exit)


def flush_due() -> None:
    """Write a summary for every window that has ended. The timer calls this."""
    global _flush_handle
    _flush_handle = None
    now = time.monotonic()
    for key, streak in list(_streaks.items()):
        if now - streak.window_start < WINDOW_SECS:
            continue
        if streak.count:
            _close_window(key, streak, now)
        elif now - streak.last_seen >= WINDOW_SECS:
            del _streaks[key]
    for status_key, last in list(_answered.items()):
        if now - last >= WINDOW_SECS:
            del _answered[status_key]
    pending = [s.window_start + WINDOW_SECS - now for s in _streaks.values() if s.count]
    if pending:
        _arm_flush(min(pending))


def _status_name(app_name: str) -> str | bytes:
    """*app_name*, or the SHA-256 digest of a name longer than any app's.

    A cut-down name could equal a real app's name, and that app's first refusal would
    then be answered 429. The digest keeps the key short and still one name's own.
    """
    if len(app_name) <= APP_NAME_MAX_LENGTH:
        return app_name
    return hashlib.sha256(app_name.encode("utf-8", "surrogatepass")).digest()


def _answered_again(key: _StatusKey) -> bool:
    """Record one refusal of a name; ``True`` when it refused within a window.

    The table is kept in the order of each key's last refusal, oldest first. At its
    bound a new key first removes the keys whose window ended. If every key is still
    live, the new key is not recorded, so its refusal is a 403 and no live key loses
    its 429. :func:`_note_status_overflow` counts and reports those refusals.
    """
    now = time.monotonic()
    last = _answered.pop(key, None)
    if last is None and len(_answered) >= _MAX_STREAKS:
        for old, seen in list(_answered.items()):
            if now - seen < WINDOW_SECS:
                break
            del _answered[old]
        if len(_answered) >= _MAX_STREAKS:
            _note_status_overflow(now)
            return False
    _answered[key] = now
    return last is not None and now - last < WINDOW_SECS


def _note_status_overflow(now: float) -> None:
    """Count one refusal the full status table did not record; warn once per window."""
    global _status_overflow, _status_overflow_warned
    _status_overflow += 1
    if _status_overflow_warned is not None and now - _status_overflow_warned < WINDOW_SECS:
        return
    logger.warning(
        "App token refusal status table is full of live names: %d refusal(s) since the "
        "last warning were answered 403 without Retry-After",
        _status_overflow,
    )
    _status_overflow = 0
    _status_overflow_warned = now


def _is_repeat(key: _Key) -> bool:
    """Record one refusal in its streak; ``True`` when it joined one and is not written."""
    now = time.monotonic()
    if key not in _streaks and key[0] not in _FIXED_NAMES and _streaks_full(now):
        key = (TABLE_FULL_KEY, key[1], key[2])
    streak = _streaks.get(key)
    if streak is not None and now - streak.last_seen >= WINDOW_SECS:
        _end(key)
        streak = None
    if streak is None:
        _streaks[key] = _Streak(window_start=now, last_seen=now)
        return False
    if now - streak.window_start >= WINDOW_SECS:
        _close_window(key, streak, now)
    stamp = datetime.now(tz=timezone.utc).isoformat()
    if not streak.count:
        streak.first_at = stamp
    streak.count += 1
    streak.last_at = stamp
    streak.last_seen = now
    _arm_flush(streak.window_start + WINDOW_SECS - now)
    return True


def _streaks_full(now: float) -> bool:
    """Whether a new granted name finds no room, after the bound ends old streaks.

    At the bound the streaks whose last refusal is a window old end, each writing its
    pending summary. A live streak is never ended to make room. The fixed keys are
    admitted past the bound, so it holds at most twelve more entries.
    """
    if len(_streaks) < _MAX_STREAKS:
        return False
    for key, streak in list(_streaks.items()):
        if now - streak.last_seen >= WINDOW_SECS:
            _end(key)
    return len(_streaks) >= _MAX_STREAKS


def _end(key: _Key) -> None:
    streak = _streaks.pop(key, None)
    if streak is not None and streak.count:
        _write_summary(key, streak)


def _close_window(key: _Key, streak: _Streak, now: float) -> None:
    if streak.count:
        _write_summary(key, streak)
    streak.window_start = now
    streak.count = 0
    streak.first_at = streak.last_at = ""


def _write_summary(key: _Key, streak: _Streak) -> None:
    from kiro_crew.sel import sel

    app_name, reason, forwarded = key
    try:
        sel().log_api_access(
            caller=app_name,
            operation="app_token_exchange",
            outcome="denied",
            source="app_auth",
            resources=f"repeated {streak.count} times",
            error=reason,
            forwarded=forwarded,
            metadata={
                "repeated": streak.count,
                "first_at": streak.first_at,
                "last_at": streak.last_at,
            },
        )
    except Exception:
        # Best-effort like every api_access row; the other streaks still get theirs.
        logger.warning("could not write a repeated app token refusal summary", exc_info=True)


def _arm_flush(delay: float) -> None:
    global _flush_handle, _flush_loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No loop to time it: the streak's next refusal or grant closes the window.
        return
    delay = max(delay, 0.0)
    handle = _flush_handle
    if handle is not None:
        if _flush_loop is loop and not handle.cancelled() and handle.when() <= loop.time() + delay:
            return
        handle.cancel()
    _flush_handle = loop.call_later(delay, flush_due)
    _flush_loop = loop


def _reset() -> None:
    """Forget every streak without writing it, and count again. Test-only."""
    global _flush_handle, _flush_loop, _closed, _status_overflow, _status_overflow_warned
    if _flush_handle is not None:
        _flush_handle.cancel()
    _flush_handle = None
    _flush_loop = None
    _closed = False
    _status_overflow = 0
    _status_overflow_warned = None
    _streaks.clear()
    _answered.clear()
