"""Internal-secret calls: from the host, an app backend, or the sandbox.

An ``X-Internal-Secret`` call that names no session is attributed to the person:
``token_auth_callers.derive_caller_app`` answers ``""`` and no per-session limit
applies. That is right for the callers that run on the host -- the gateway's own
calls, the CLI in the person's terminal, the desktop app -- and it is not the
attribution two other kinds of caller should get:

* an app backend this gateway spawned or adopted. It can read the secret, and it is the
  app's code, not the person. In every mode it reaches its own ``/api/apps/<app>/`` paths, as
  that app (``request["app"]``), and nothing else: any other path, read or write, is
  refused with 403 ``app_token_required``. The app token
  (``POST /api/apps/<name>/token``) is the credential for those, and every handler
  already knows what it may do;
* any other process the kernel does not place on the host, such as one inside the
  agent sandbox. Most of Kiro Crew's own in-sandbox components name the session they
  act for; log mode exists to surface the ones that do not before the default moves
  to refusing.

A call that DOES name a session is looked up too while an app backend may be running,
because a backend can declare any session: one positively matched to a backend is held
to the rule above, whatever it declares. Every other such call, one whose process cannot
be read included, keeps its answer.

A session-less caller whose process cannot be identified at all is refused with 403
``session_required`` in every mode and on every platform: nothing shows that it is not
an app backend, so it cannot be given the person's reach.

Where the caller runs is read from the kernel, with the evidence the local
owner-token mint already uses (``member_memory_auth``): the processes on the caller's
end of the connection, over the unix socket or loopback TCP, matched against the app
backends this gateway spawned or adopted, then on Linux their namespaces, on macOS their sandbox
state. A connection several processes share, as after a fork, is an app's when one of
them is that app's, and on the host only when all of them are. Windows has no OS
sandbox: there an identified process that is no app backend is on the host.

``dashboard.sessionless_internal_calls`` decides what happens to a caller that is
identified, and is neither on the host nor an app backend:

* ``"log"`` (the default) admits the call. A caller and path pair not placed on the
  host writes at most one security-log row every :data:`LOG_WINDOW_SECS`, so the rows
  show which callers would be refused;
* ``"enforce"`` refuses it with 403 ``session_required``.

Every session-less call is checked, in both modes: an unchecked admission would take
an app backend for the person. A TCP lookup runs on :func:`internal_caller_executor`, so
a burst waits for a worker rather than blocking the event loop; a unix socket's runs on
:func:`peer_identity_executor` and never waits behind one.

A host caller the kernel identifies but cannot place is counted with the sandboxed
ones, as under a gateway whose service unit gives it a private mount namespace; that is
what the log mode is for. One it cannot identify is refused: a CLI that reaches a
containerized gateway through a mounted socket, a process of another user. The local
owner-token mint refuses the same callers.

Served through :mod:`kiro_crew.dashboard.token_auth`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections import Counter
from typing import Any

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.dashboard import app_backend_pass
from kiro_crew.dashboard.origin import is_proxied_request, request_is_unix_socket
from kiro_crew.dashboard.token_auth_app_scope import _app_owns_path
from kiro_crew.dashboard.token_auth_callers import KNOWN_INTERNAL_CALLERS, live_dashboard_mode
from kiro_crew.internal_caller_pool import internal_caller_executor, peer_identity_executor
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

#: Counts and last emission times for tracked caller/path pairs: not-on-host callers in
#: log mode, and app backends (``app:<name>``) in every mode.
#: Host verdicts are never cached: a pid may be reused by a sandboxed process.
_SESSIONLESS_COUNTS: Counter[tuple[str, str]] = Counter()
_sessionless_log_last: dict[tuple[str, str], float] = {}

#: The 403's text for a session-less call the check does not admit.
UNPLACED_CALLER_ERROR = (
    "Forbidden: this call names no session, and the gateway could not confirm that it "
    "comes from a process on this computer outside the agent sandbox. If you ran a "
    "command yourself, see hidepid in the Kiro Crew security guide."
)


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


def _still_running(pid: int, start_id: str | None) -> bool:
    """Whether *pid* still runs as the process that had *start_id*.

    The start id alone cannot tell: an exited process keeps it while its parent has not
    reaped it (POSIX) or holds its handle (Windows). It is read last, so the process
    found running is that one and not a later owner of the pid.
    """
    return (
        platform_compat.pid_liveness(pid) != platform_compat.PID_DEAD
        and platform_compat.pid_is_zombie(pid) is not True
        and bool(start_id)
        and platform_compat.get_process_start_id(pid) == start_id
    )


def _caller_placement(request: web.Request) -> bool | str | None:
    """Where the session-less check places the calling process.

    The app's name for a backend this gateway adopted or spawned, including a child still
    starting or being stopped; ``True`` for any other host process; ``False`` for a
    process it does not place on the host; ``None`` when the process cannot be
    identified or cannot be told from an app's, when any owner of the connection exits
    before it is matched, or when two apps share the connection. A connection this
    gateway itself holds is its own call, also while a backend it is spawning briefly
    shares it. The name is for attribution only: the host check
    other callers make is :func:`_caller_on_host`, which it does not widen.
    """
    from kiro_crew.apps.backend import backend_process_apps
    from kiro_crew.member_memory_auth import _request_peer_pids, _verified_host_process

    try:
        pids = _request_peer_pids(request)
        if not pids:
            return None
        if os.getpid() in pids:
            return True
        start_ids = {pid: platform_compat.get_process_start_id(pid) for pid in pids}
        # Read again: an owner that is still one had the start id read above. A missing
        # one exited or closed the connection, and that start id may be of a process that
        # took its pid; the owners that are left cannot answer for it.
        if not _request_peer_pids(request, pids) >= pids:
            return None
        apps: set[str] = set()
        on_host = True
        for pid, start_id in start_ids.items():
            owners = backend_process_apps(pid)
            if owners:
                apps.update(owners)
            else:
                on_host = _verified_host_process(pid) and on_host
            # Read last, for an app's name too, so the answer above is about this process
            # and not a later owner of its pid. One that exited has left its app's
            # session, Job and ancestry, so a missing match says nothing about it,
            # whoever else holds the connection.
            if not _still_running(pid, start_id):
                return None
    except Exception:
        logger.warning("sessionless caller's process could not be read", exc_info=True)
        return None
    if apps:
        return apps.pop() if len(apps) == 1 else None
    return on_host


def _named_session_app(request: web.Request, after: int | None = None) -> str | None:
    """The app whose backend is positively identified as making this call, else ``""``.

    For a call that names a session; None when two apps' backends share the connection,
    which is refused. Unlike :func:`_caller_placement`, whatever cannot be
    read answers ``""``: such a call is never limited for that.

    *after* is ``app_backend_pass.passes_begun()`` when the call came in: the backends'
    processes are listed by a pass that began after it (:func:`app_backend_pass.backend_pass`).
    """
    from kiro_crew.apps.backend import backend_process_apps
    from kiro_crew.member_memory_auth import _request_peer_pids

    apps: dict[int, tuple[set[str], str | None]] = {}
    try:
        # Over Linux TCP, read the descriptors of backend processes (and this one) only.
        among = None
        if not request_is_unix_socket(request):
            among = app_backend_pass.backend_pass(after)
            if among is not None and not among:
                return ""  # No backend is left to match, so no owner lookup (``lsof`` on macOS).
        pids = _request_peer_pids(request, None if among is None else among | {os.getpid()})
        if os.getpid() in pids:
            return ""
        for pid in pids:
            start_id = platform_compat.get_process_start_id(pid)
            try:
                owners = backend_process_apps(pid)
            except OSError:
                logger.warning("process %d could not be matched to a backend", pid, exc_info=True)
                continue
            if owners:
                apps[pid] = (owners, start_id)
        if not apps:
            return ""
        # Still on the connection and still that process, so no later owner of its pid.
        held = _request_peer_pids(request, frozenset(apps))
        matched = {
            app
            for pid, (owners, s) in apps.items()
            if pid in held and _still_running(pid, s)
            for app in owners
        }
    except Exception:
        logger.warning("internal caller's process could not be read", exc_info=True)
        return ""
    if len(matched) > 1:
        return None
    return matched.pop() if matched else ""


def app_backend_refusal(app: str) -> web.Response:
    """The 403 an app backend gets for an internal-secret call outside its app's own paths.

    It does not offer the secret for those: only the few that the gateway serves for a
    shipped app read it (``server_internal_paths``).
    """
    return web.json_response(
        {
            "error": (
                "An app backend calls Kiro Crew with its app token, not with the internal "
                f"secret. Get one from POST /api/apps/{app}/token and send it instead."
            ),
            "code": "app_token_required",
        },
        status=403,
    )


async def sessionless_internal_call_verdict(
    request: web.Request, path: str, *, capability_granted: bool, clock: Any = time.monotonic
) -> tuple[bool, str]:
    """``(refuse, app)`` for this internal-secret call; logs it in ``"log"`` mode.

    A call the agent socket admitted on a capability is not checked (that binds a session
    of its own). One that names a session is checked only while an app backend may be
    running, and only a positive match changes its answer. *app* names the app whose
    backend made the call, ``""`` for every other caller. *refuse* is
    ``True`` for an app backend outside its app's own paths, for a caller whose process
    cannot be identified, and in ``"enforce"`` mode for one that is neither on the host
    nor an app backend, or that is an app backend on a unix socket which
    :func:`_caller_on_host` does not admit.
    """
    from kiro_crew.apps.backend import backends_may_be_running

    if capability_granted:
        return False, ""
    named = not _names_no_session(request)
    if named and not backends_may_be_running():
        return False, ""
    why = "names a session" if named else "names no session"
    caller = request.headers.get("X-Internal-Caller", "")
    caller = caller if caller in KNOWN_INTERNAL_CALLERS else "other"
    loop = asyncio.get_running_loop()
    over_unix = request_is_unix_socket(request)
    pool = peer_identity_executor() if over_unix else internal_caller_executor()
    placement: bool | str | None
    if named:
        begun = app_backend_pass.passes_begun()
        placement = await loop.run_in_executor(pool, _named_session_app, request, begun)
    else:
        placement = await loop.run_in_executor(pool, _caller_placement, request)
    if named and placement == "":
        return False, ""
    if named and placement is None:
        _audit(request, caller, path, "denied", f"{why}; two apps' backends share the connection")
        return True, ""
    if isinstance(placement, str) and placement:
        if not _app_owns_path(placement, path):
            _audit(
                request,
                caller,
                path,
                "denied",
                f"{why}; app={placement}; not one of its own paths",
            )
            return True, placement
        # Without a pidfd a unix socket's pid can still be a later process's
        # (``member_memory_auth._unix_peer_unchanged``), so enforce mode also asks for the
        # host check there: a backend still starting or being stopped does not pass it.
        if (
            over_unix
            and sessionless_internal_call_mode() == "enforce"
            and not await loop.run_in_executor(pool, _caller_on_host, request)
        ):
            _audit(request, caller, path, "denied", f"{why}; app backend not verified")
            return True, ""
        bucket = (f"app:{placement}", path)
        if _row_due(_SESSIONLESS_COUNTS, _sessionless_log_last, bucket, clock):
            _audit(request, caller, path, "attributed_to_app", f"{why}; app={placement}")
        return False, placement
    if placement is True:
        return False, ""
    if placement is None:
        # Not shown to be anything but an app backend, so never the person. A caller the
        # host check places off the host (inside a sandbox, or on Windows inside the agent
        # job or an agent's tree) is identified, and goes to the mode below.
        _audit(request, caller, path, "denied", "names no session; caller process not identified")
        return True, ""
    enforce = sessionless_internal_call_mode() == "enforce"
    if not enforce and not _row_due(
        _SESSIONLESS_COUNTS, _sessionless_log_last, (caller, path), clock
    ):
        return False, ""
    _audit(
        request,
        caller,
        path,
        "denied" if enforce else "would_deny",
        "names no session; caller not verified as a host process",
    )
    return enforce, ""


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
