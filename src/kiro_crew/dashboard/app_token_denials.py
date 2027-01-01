"""Count repeated app token refusals instead of writing a row for each.

Two refusals are counted: the token exchange's and the scope check's. The scope check
(``token_auth_app_scope._enforce_app_scope``) refuses an app token on a path outside its
grant, and wrote two rows for each refusal. An app that polls a route its owner has not
approved yet is refused on every poll, so its streak follows the same rules below with
these differences. The key is (app, reason, ``forwarded``, method and path), and the
first refusal of a streak writes both rows it wrote before. The summary row is an
``app_scope_check`` row whose ``resources`` is the path and whose ``metadata.method`` is
the method. A minted token ends no scope streak: an app may mint a new token after each
403. And a new key that finds the table full, a path longer than
:data:`MAX_COUNTED_PATH`, a method longer than :data:`MAX_COUNTED_METHOD` or an app name
longer than ``APP_NAME_MAX_LENGTH`` is never counted: each of its refusals writes both
rows. On a cold SEL a scope refusal counts nothing, and its caller writes both rows
itself, as it did before this counting. So does an internal caller's refusal (an app
backend, or an app's managed session), whose request row names its transport, and every
scope refusal in a process where no application ran :func:`install`, whose exit would
not write the counts. The app name is the verified token's, so no caller-chosen name
reaches these keys.

``POST /api/apps/<name>/token`` refuses a missing or wrong ``X-App-Secret``. An app
whose secret went stale keeps retrying as often as it polls, and one audit row per
refusal let a single app rotate the security event log every few hours, pushing every
other event out of the retained segments. A streak of identical refusals (same app,
same reason, same ``forwarded`` verdict) is written as:

* its first refusal, a row as before;
* every later refusal counted instead of written. The request audit writes no row for
  it either;
* one summary row at the end of each :data:`WINDOW_SECS` window that counted any,
  carrying the count and the first and last counted times. A whole window with no
  refusal ends the streak, so the next refusal is a first row again.

Only a warm SEL counts (``kiro_crew.sel.sel_is_warm``). On a cold one ``sel()`` retries
its blocking file setup on the caller's thread, so a refusal then writes its own row on a
worker thread and counts nothing. That write runs the SEL setup off the loop before the
request audit writes its own row. SEL never goes cold once it is warm, so every count was
made on a warm SEL, and every summary write, from a refusal, a grant, the timer or the
exit, only queues its row. A summary that the SEL writer drops adds its count to
``dropped_events``, as the rows it stands for would have.

Every refusal at the secret check gets the same answer, a 403 with its ``code`` and
``Retry-After``. The
route needs no dashboard token, so the answer must not depend on what other callers
sent: a 429 for a repeat would tell a caller that someone else was refused, or that the
real app signed in since. The streaks decide only which refusals are written.

The name comes from the URL, so a caller can send a new one with every request. Each
name gets its own key while :data:`_streaks` holds fewer than :data:`_MAX_STREAKS` keys.
A name sent once keeps its key for at least one window, and only a grant of that app
ends the key sooner. So in any :data:`WINDOW_SECS` window at most :data:`_MAX_STREAKS`
names write a first row under their own key, plus one for each key that a grant ended.
When the table is full of live streaks, a new name is counted under
:attr:`_Bucket.TABLE_FULL`, and that summary does not carry the names. The fixed key is
admitted past the bound, so the table holds at most 6 more entries, which is 2 reasons
times 3 ``forwarded`` values. A fixed key is a :class:`_Bucket`, and a name from the URL
is always a ``str``, so a caller that sends a label as the name gets its own key. Only
the summary of a bucket carries ``metadata.bucket``.

A grant writes the app's pending summaries before its own row and ends its streaks.
Only a minted token is a grant: a valid secret that is refused later, such as for a
paused Crew API grant, ends nothing. Every planned end of
the process writes whatever is pending and stops counting (:func:`close`, wired by
:func:`install`): the dashboard's ``on_cleanup`` on a normal shutdown, and the
pre-exec seam on the in-place restart and on an exit whose shutdown ran out of time,
which both skip that hook and then drain the SEL queue. The owner's
``/kirocrew restart`` calls :func:`close` before its own drain. The routes still
serve until the process ends, so a refusal after that write is written like a first
one, and no count is left in memory for the exit to drop. Only a
crash or the second-signal force exit loses counts, at most one window of them.

The secret is checked on every request before this module is asked, so a corrected
secret is granted at once, streak or not, and a caller sending wrong secrets cannot
lock the real app out. Like the webhook failed-auth throttle this is in memory and
per process: it bounds audit volume and is not a security boundary. It is mutated
only on the event loop.
"""

from __future__ import annotations

import asyncio
import enum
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
#: ``Retry-After`` on every refusal, so an app that honours it tries once a minute.
RETRY_AFTER_SECS = 60
#: Keys in :data:`_streaks` before a new name finds no room. A caller can send a new
#: name with every request, and each name gets its own key while the table holds fewer
#: than this many. No bound ever removes or changes a live streak. At the bound a new
#: name first ends the streaks whose last refusal is a window old, and with none ended
#: it is counted under :attr:`_Bucket.TABLE_FULL`. A key's name is the app name, which is
#: at most ``APP_NAME_MAX_LENGTH`` characters for an installed app, or
#: :attr:`_Bucket.OVERLENGTH` for a longer one, and its reason is from the handler's fixed
#: set.
_MAX_STREAKS = 1024

#: The caller of the summary of :attr:`_Bucket.TABLE_FULL`, the key a new name's refusal
#: is counted under when :data:`_streaks` is full of live streaks. The summary is the
#: operator's record that the table was full. It does not carry the names it counted,
#: and it is written at its window's end.
TABLE_FULL_KEY = "(refusal table full)"
#: The caller of the summary of :attr:`_Bucket.OVERLENGTH`, the key that every name
#: longer than ``APP_NAME_MAX_LENGTH`` characters is counted under.
#: ``manifest_names.app_name_error`` refuses such a name, so no app has one, and a cut
#: of it could be a real app's name. Unlike :attr:`_Bucket.TABLE_FULL` it takes a key
#: under the bound like any new name.
OVERLENGTH_KEY = f"(name over {APP_NAME_MAX_LENGTH} characters)"
#: Longest scope-refused path that is counted. The app chooses the path, so this bounds
#: what a key holds. A longer path is never counted, and each of its refusals writes
#: both of its rows.
MAX_COUNTED_PATH = 1024
#: Longest method of a counted scope refusal, for the same reason: aiohttp's pure-Python
#: parser takes any token as a method. Every standard method is shorter.
MAX_COUNTED_METHOD = 32
#: The ``operation`` and ``source`` of the scope check's own row and of its summary.
_SCOPE_ROW = ("app_scope_check", "token_auth")


class _Bucket(enum.Enum):
    """The name part of a key that counts a group of names, never one name.

    A name from the URL is a ``str``, and a ``str`` never equals a member, so a caller
    that sends a label gets its own key and cannot write a bucket's summary. No grant
    ends a bucket's streak. Its summary has the label as its caller and the member's
    lower-case name as ``metadata.bucket``.
    """

    TABLE_FULL = TABLE_FULL_KEY
    OVERLENGTH = OVERLENGTH_KEY


#: Names the bound of :data:`_streaks` does not count. The table holds at most 6 keys
#: of them, which is 2 reasons times 3 ``forwarded`` values.
_FIXED_NAMES = frozenset({_Bucket.TABLE_FULL})

#: (app name or bucket, refusal reason, ``metadata.forwarded`` of the refused request,
#: the method and path a scope refusal refused or ``None`` for an exchange refusal).
_Key = tuple["str | _Bucket", str, "bool | None", "tuple[str, str] | None"]


@dataclass
class _Streak:
    window_start: float
    last_seen: float
    count: int = 0
    first_at: str = ""
    last_at: str = ""


#: Counting streaks. Each name has its own key while the table has room, and a new
#: name past the bound is counted under :attr:`_Bucket.TABLE_FULL`. A streak decides
#: whether a refusal is written or counted.
_streaks: dict[_Key, _Streak] = {}
_flush_handle: asyncio.TimerHandle | None = None
_flush_loop: asyncio.AbstractEventLoop | None = None
#: Set by :func:`close`. From then on no refusal is counted.
_closed = False
#: Set by :func:`install`. A scope refusal is counted only in a process whose exit writes
#: the pending summaries, so an application that mounts the scope check without
#: :func:`install` writes each refusal in full instead of dropping its counts at exit.
_installed = False


async def refuse(
    request: web.Request,
    app_name: str,
    reason: str,
    code: str,
    hint: str | None = None,
) -> web.Response:
    """Answer one refused exchange with a 403, and write it as a row or count it.

    *reason* is the row's ``error``, the body's ``error`` and part of the streak key.
    *app_name* is keyed as itself, or as :attr:`_Bucket.OVERLENGTH` when it is longer than
    ``APP_NAME_MAX_LENGTH`` characters (:func:`_key_name`). A new name
    that finds :data:`_streaks` full of live streaks is counted under
    :attr:`_Bucket.TABLE_FULL`. *code* and *hint* go in the body with ``retryAfter``, and
    the header ``Retry-After`` has the same value. The answer is
    the same for every refusal, first or repeat, so it shows nothing that another caller
    sent. A counted refusal marks *request* so the request audit writes no row of its
    own for it (``origin.AUDIT_COUNTED_KEY``): the window's summary row records it.
    After :func:`close`, and while SEL is cold, every refusal is a row. On a cold SEL
    that row is written on a worker thread, because any caller can reach this route.
    That write runs the SEL setup off the loop before the request audit writes its row.
    """
    # Late-bound so a test's patch of ``kiro_crew.sel`` reaches them.
    from kiro_crew.sel import sel, sel_is_warm

    warm = sel_is_warm()
    counted = False
    if not _closed and warm:
        # circular import: sel_request_provenance -> sel -> dashboard
        from kiro_crew.sel_request_provenance import current_request_forwarded

        forwarded = current_request_forwarded()
        counted = _is_repeat((_key_name(app_name), reason, forwarded, None))
    if counted:
        mark_audit_counted(request)
    else:

        def _write() -> None:
            sel().log_api_access(
                caller=app_name,
                operation="app_token_exchange",
                outcome="denied",
                source="app_auth",
                error=reason,
            )

        # A cold SEL's ``sel()`` retries its blocking file setup on the calling thread,
        # as in ``security_middleware._audit_denied``, so only a warm one is written here.
        if warm:
            _write()
        else:
            await asyncio.to_thread(_write)
    return web.json_response(
        {"error": reason, "code": code, "hint": hint, "retryAfter": RETRY_AFTER_SECS},
        status=403,
        headers={"Retry-After": str(RETRY_AFTER_SECS)},
    )


def release(app_name: str) -> None:
    """Write *app_name*'s pending exchange summaries and end those streaks. Called on a grant.

    Its scope streaks go on: an app may mint a new token after each scope refusal.
    """
    name = _key_name(app_name)
    for key in [k for k in _streaks if k[0] == name and k[3] is None]:
        _end(key)


def scope_refusal_counted(
    request: web.Request, app_name: str, path: str, reason: str, forwarded: bool | None
) -> bool:
    """Record one scope refusal of *app_name*'s token on *path*; ``True`` when it is counted.

    A counted refusal writes no row: its window's summary row records it, and *request*
    is marked so a request audit around the check writes none either. The method is part
    of the key, so a refused ``DELETE`` never joins a refused ``GET``'s count. ``False``
    means the caller writes its rows: the first refusal of a streak, every refusal after
    :func:`close`, before :func:`install` or on a cold SEL, an internal caller's refusal,
    a new key that finds the table full, and every refusal of a path longer than
    :data:`MAX_COUNTED_PATH`, a method longer than :data:`MAX_COUNTED_METHOD` or an app
    name longer than ``APP_NAME_MAX_LENGTH``. The answer to the app does not depend on this.

    An internal caller (``request["internal_auth"]``: an app backend, or an app's managed
    session whose handler checks the scope itself) is filed as ``<caller>:<app>``, not as
    the app's own client. A summary keyed on the app would fold its refusals into the
    client's streak and drop its request rows, so each of them is written in full.
    """
    # Late-bound so a test's patch of ``kiro_crew.sel`` reaches it.
    from kiro_crew.sel import sel_is_warm

    if _closed or not _installed or request.get("internal_auth") is True:
        return False
    if len(path) > MAX_COUNTED_PATH or len(app_name) > APP_NAME_MAX_LENGTH:
        return False
    if len(request.method) > MAX_COUNTED_METHOD:
        return False
    if not sel_is_warm() or not _is_repeat((app_name, reason, forwarded, (request.method, path))):
        return False
    mark_audit_counted(request)
    return True


def _key_name(app_name: str) -> "str | _Bucket":
    """The name part of *app_name*'s streak key, the same for a refusal and a grant.

    A name longer than ``APP_NAME_MAX_LENGTH`` characters is :attr:`_Bucket.OVERLENGTH`,
    so no cut of it can share a real app's streak or its summary row.
    """
    return app_name if len(app_name) <= APP_NAME_MAX_LENGTH else _Bucket.OVERLENGTH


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
    Scope refusals are counted from here on (:data:`_installed`).
    """
    global _installed
    app.on_cleanup.append(write_pending_at_exit)
    register_pre_exec_stop(PRE_EXEC_STOP_NAME, write_pending_at_exit)
    _installed = True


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
    pending = [s.window_start + WINDOW_SECS - now for s in _streaks.values() if s.count]
    if pending:
        _arm_flush(min(pending))


def _is_repeat(key: _Key) -> bool:
    """Record one refusal in its streak; ``True`` when it joined one and is not written."""
    now = time.monotonic()
    if key not in _streaks and key[0] not in _FIXED_NAMES and _streaks_full(now):
        if key[3] is not None:
            # A scope refusal's first row names its path, so one past the bound is written.
            return False
        key = (_Bucket.TABLE_FULL, key[1], key[2], None)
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
    """Whether a new name finds no room, after the bound ends old streaks.

    At the bound the streaks whose last refusal is a window old end, each writing its
    pending summary. A live streak is never ended to make room. The fixed key is
    admitted past the bound, so it holds at most six more entries.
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
    """Queue the summary row of *streak*'s counted refusals.

    Only a warm SEL counts (:func:`refuse`), and SEL stays warm, so ``sel()`` here never
    runs the blocking setup of a cold one, from a refusal, a grant, the timer or the exit.
    """
    from kiro_crew.sel import sel

    name, reason, forwarded, scope = key
    metadata: dict = {
        "repeated": streak.count,
        "first_at": streak.first_at,
        "last_at": streak.last_at,
    }
    if isinstance(name, _Bucket):
        metadata["bucket"] = name.name.lower()
    path = None
    if scope is not None:
        metadata["method"], path = scope
    # A scope refusal's summary is the ``app_scope_check`` row its first refusal wrote.
    operation, source = ("app_token_exchange", "app_auth") if path is None else _SCOPE_ROW
    try:
        sel().log_api_access(
            caller=name.value if isinstance(name, _Bucket) else name,
            operation=operation,
            outcome="denied",
            source=source,
            resources=f"repeated {streak.count} times" if path is None else path,
            error=reason,
            forwarded=forwarded,
            metadata=metadata,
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
    """Forget every streak without writing it, count exchanges again, and count no scope
    refusal until :func:`install`. Test-only."""
    global _flush_handle, _flush_loop, _closed, _installed
    if _flush_handle is not None:
        _flush_handle.cancel()
    _flush_handle = None
    _flush_loop = None
    _closed = False
    _installed = False
    _streaks.clear()
