"""Internal-secret calls that name no session, from a process inside the agent sandbox.

An ``X-Internal-Secret`` call that names no session is attributed to the person:
``token_auth_callers.derive_caller_app`` answers ``""`` and no per-session limit
applies. That is right for the callers that run on the host -- the gateway's own
calls, the CLI in the person's terminal, the desktop app -- and it is not the
attribution a process inside the agent sandbox should get. Most of Kiro Crew's own
in-sandbox components name the session they act for; the ones that do not yet (the
KAS Connection bridge's non-capability branch, some ``kirocrew`` CLI commands run
from an agent shell) are what log mode exists to surface before the default moves
to refusing. A session-less call from a sandboxed process is the shape this module
looks for.

Whether the caller runs on the host is read from the kernel, with the evidence the
local owner-token mint already uses (``member_memory_auth.local_owner_bootstrap_provenance``):
the peer pid of the connection, over the unix socket or loopback TCP, and on Linux
its namespaces, on macOS its sandbox state. Windows has no OS sandbox and is not
checked.

``dashboard.sessionless_internal_calls`` decides what happens to a caller the check
does not place on the host:

* ``"log"`` (the default) admits the call. Every caller is checked while fewer than
  :data:`_MAX_LOG_LOOKUPS_IN_FLIGHT` checks are running; a call that arrives with
  that many in flight is admitted unchecked, because its verdict could not change
  the response; it is counted in :data:`_SESSIONLESS_UNCHECKED` and writes an
  ``unchecked`` row at most once per caller and path per window. A caller and path pair not placed on the host writes at most one
  security-log row every :data:`LOG_WINDOW_SECS`, so the rows show which callers
  would be refused;
* ``"enforce"`` looks at every such call and refuses one not placed on the host with
  403 ``session_required``.

A host caller the kernel check cannot place is counted with the sandboxed ones: a
gateway whose service unit gives it a private mount namespace, a CLI that reaches a
containerized gateway through a mounted socket, a peer whose process table entry
cannot be read. The local owner-token mint has the same limit. That is what the log
mode is for.

Served through :mod:`kiro_crew.dashboard.token_auth`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections import Counter
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.origin import is_proxied_request
from kiro_crew.dashboard.token_auth_callers import KNOWN_INTERNAL_CALLERS, live_dashboard_mode
from kiro_crew.internal_caller_pool import MAX_INTERNAL_CALLER_WORKERS, internal_caller_executor
from kiro_crew.sel import sel as _sel_fn

logger = logging.getLogger("kiro_crew.dashboard.token_auth")

#: The values ``dashboard.sessionless_internal_calls`` takes, the default first.
SESSIONLESS_INTERNAL_CALL_MODES = ("log", "enforce")

#: Seconds one ``(caller, path)`` pair writes at most one log-mode row in.
LOG_WINDOW_SECS = 600.0
#: Pairs remembered for that window; the oldest is forgotten past this.
_MAX_TRACKED = 512

#: The surface key the dashboard's own UI sends; it names no session.
_NO_SESSION_KEYS = frozenset({"", "dashboard:ui"})

#: Log-mode counts and last emission times for tracked not-on-host caller/path pairs.
#: Host verdicts are never cached: a pid may be reused by a sandboxed process.
_SESSIONLESS_COUNTS: Counter[tuple[str, str]] = Counter()
_sessionless_log_last: dict[tuple[str, str], float] = {}

#: Log-mode host checks running at once. Past this a log-mode call is admitted
#: unchecked: on a host with thousands of processes one loopback TCP peer lookup
#: walks every process's descriptors and can take seconds, and a request waiting
#: for a verdict that cannot change its response is the only cost of waiting.
_MAX_LOG_LOOKUPS_IN_FLIGHT = MAX_INTERNAL_CALLER_WORKERS
_log_lookups_in_flight = 0
#: Log-mode calls admitted without a host check, and their last ``unchecked`` row, per
#: caller/path pair, bounded like the counts above.
_SESSIONLESS_UNCHECKED: Counter[tuple[str, str]] = Counter()
_sessionless_unchecked_last: dict[tuple[str, str], float] = {}


def sessionless_internal_call_mode() -> str:
    """The configured mode, from the live config; ``"log"`` when unset or unreadable."""
    return live_dashboard_mode("sessionless_internal_calls", SESSIONLESS_INTERNAL_CALL_MODES)


def _platform_has_sandbox() -> bool:
    """Whether this OS has an agent sandbox to tell apart from the host; Windows has none."""
    return sys.platform != "win32"


def _names_no_session(request: web.Request) -> bool:
    return request.headers.get("X-Session-Key", "").strip() in _NO_SESSION_KEYS


def _caller_on_host(request: web.Request) -> bool:
    """Whether the kernel places the calling process on the host, outside the sandbox."""
    from kiro_crew.member_memory_auth import local_owner_bootstrap_provenance

    return local_owner_bootstrap_provenance(request) is not None


async def sessionless_internal_call_refused(
    request: web.Request, path: str, *, capability_granted: bool, clock: Any = time.monotonic
) -> bool:
    """Whether to refuse this internal-secret call; logs it in ``"log"`` mode.

    Only a call that names no session is checked, and not one the agent socket
    admitted on a capability (that binds a session of its own). ``False`` for every
    other call, for a caller on the host, and on Windows.

    The process-table lookup runs on :func:`internal_caller_executor`, not on the
    owner-token mint's pool, so a burst of internal calls cannot starve the mint.
    Every caller is checked, including a host caller whose pid may have been
    reused, except a log-mode call that arrives while
    :data:`_MAX_LOG_LOOKUPS_IN_FLIGHT` checks are running. Log-mode counts and
    timestamps change only after a not-on-host verdict, in one synchronous block on
    the dashboard event loop.
    """
    global _log_lookups_in_flight
    if capability_granted or not _names_no_session(request) or not _platform_has_sandbox():
        return False
    enforce = sessionless_internal_call_mode() == "enforce"
    caller = request.headers.get("X-Internal-Caller", "")
    caller = caller if caller in KNOWN_INTERNAL_CALLERS else "other"
    loop = asyncio.get_running_loop()
    if enforce:
        on_host = await loop.run_in_executor(internal_caller_executor(), _caller_on_host, request)
    else:
        if _log_lookups_in_flight >= _MAX_LOG_LOOKUPS_IN_FLIGHT:
            if _row_due(_SESSIONLESS_UNCHECKED, _sessionless_unchecked_last, (caller, path), clock):
                _audit(
                    request, caller, path, "unchecked", "names no session; host check skipped, busy"
                )
            return False
        _log_lookups_in_flight += 1
        try:
            on_host = await loop.run_in_executor(
                internal_caller_executor(), _caller_on_host, request
            )
        finally:
            _log_lookups_in_flight -= 1
    if on_host:
        return False
    if not enforce and not _row_due(
        _SESSIONLESS_COUNTS, _sessionless_log_last, (caller, path), clock
    ):
        return False
    _audit(
        request,
        caller,
        path,
        "denied" if enforce else "would_deny",
        "names no session; caller not verified as a host process",
    )
    return enforce


def _row_due(
    counts: Counter[tuple[str, str]],
    last_row: dict[tuple[str, str], float],
    bucket: tuple[str, str],
    clock: Any,
) -> bool:
    """Count *bucket*; ``True`` when its last row is older than :data:`LOG_WINDOW_SECS`.

    No await here: requests on the event loop cannot interleave this update.
    """
    if bucket not in counts and len(counts) >= _MAX_TRACKED:
        oldest = next(iter(counts))
        counts.pop(oldest)
        last_row.pop(oldest, None)
    counts[bucket] += 1
    now = clock()
    last = last_row.get(bucket)
    if last is not None and now - last < LOG_WINDOW_SECS:
        return False
    last_row[bucket] = now
    return True


def _audit(request: web.Request, caller: str, path: str, outcome: str, error: str) -> None:
    try:
        _sel_fn().log_api_access(
            caller=caller,
            forwarded=is_proxied_request(request),
            operation="internal_auth.sessionless_caller",
            outcome=outcome,
            source="token_auth",
            resources=path,
            error=error,
        )
    except Exception:  # noqa: BLE001 - auditing never decides the request
        logger.debug("sessionless internal call audit failed", exc_info=True)
