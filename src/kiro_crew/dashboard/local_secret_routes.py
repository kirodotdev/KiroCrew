"""The two routes the desktop app calls with the local secret: its sign-in and its stop.

``/api/token/local`` mints a session token only for a request that carries the local
secret, comes from a process the gateway verifies as the local owner, and arrives over
loopback TCP or over the gateway's ``AF_UNIX`` socket from a peer the kernel confirms
is this process's own principal (``_unix_peer_is_self``). ``/api/shutdown`` and the
logout routes admit the same two transports.

Served through :mod:`kiro_crew.dashboard.handlers.core`, which callers and tests
import and patch; this module never imports it, nor the handlers package, so it can answer
before that is loaded."""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.boot_id import BOOT_BOUND_LOCAL_MINTS_KEY, current_boot_id
from kiro_crew.dashboard.origin import is_loopback  # noqa: F401 -- read through _handlers
from kiro_crew.dashboard.token_auth import (
    MAX_SESSION_TTL_SECS,
    _ct_eq,
    _unix_request_socket,
    generate_token,
    parse_duration,
)
from kiro_crew.dashboard.token_auth_tokens import owner_mint_extra
from kiro_crew.executors import local_auth_executor
from kiro_crew.log_gate import info_past_default_gate
from kiro_crew.mcp_gateway.socketsec import PeerCredResult, check_peer_is_self
from kiro_crew.sel import sel  # noqa: F401 -- read through _handlers

logger = logging.getLogger("kiro_crew.dashboard.handlers.core")


def _handlers() -> Any:
    """Where ``sel`` and ``is_loopback`` are read from: the handlers package, where callers
    and tests replace them, once something has loaded it, else this module's own."""
    return sys.modules.get("kiro_crew.dashboard.handlers", sys.modules[__name__])


def _sel() -> Any:
    """The security event log every core route audits through."""
    return _handlers().sel()


# ── Local token bootstrap (Electron / local apps) ─────────────────────


def _unix_peer_is_self(request: web.Request) -> bool:
    """True iff *request* arrived on an ``AF_UNIX`` socket AND the kernel
    positively confirms the peer runs as this process's own principal.

    Transport-admission twin of ``is_loopback`` for the local-secret endpoints:
    an ``AF_UNIX`` request has an EMPTY ``request.remote``, so the
    loopback test alone 403s the transport that is strictly HARDER to reach
    than loopback TCP — the dashboard's socket sits ``0600`` inside a ``0700``
    owner-only directory, and the kernel reports who connected, which loopback
    TCP cannot. Because ``/api/token/local`` is ``token_auth``-bypassed, this
    admission is deny-by-default via ``check_peer_is_self``: ``MISMATCH``
    (another principal reached our socket — exactly when the directory gate
    has failed and refusing matters most) and ``UNVERIFIABLE`` (no mechanism,
    failed syscall) are BOTH refused, so a platform without peer credentials
    never silently widens the gate. This admits a TRANSPORT, never a caller —
    the ``X-Local-Secret`` check downstream is unchanged.

    Transport discrimination is delegated to ``token_auth._unix_request_socket``,
    the one shared definition of "arrived on the dashboard's unix socket" for
    the CSRF and token-auth layers.
    """
    sock = _unix_request_socket(request)
    return sock is not None and check_peer_is_self(sock) is PeerCredResult.MATCH


async def api_token_local(request: web.Request) -> web.Response:
    """GET /api/token/local — issue a token for local apps.

    Requires a per-session secret written to ~/.kiro/crew/.local_secret at
    gateway startup. Only processes on the same machine can read the file.
    Secret passed via ``X-Local-Secret`` header (not query string, to avoid
    leaking in logs).

    Reachable over loopback TCP or the dashboard's ``AF_UNIX`` socket; unix
    peers are admitted only on a positive kernel same-principal check
    (``_unix_peer_is_self``), which is stronger locality evidence than a
    loopback address. The secret is required on both transports.

    Each refusal carries a machine-readable ``code`` beside its ``error`` —
    ``loopback_only``, ``invalid_secret``, ``member_owner_token_refused``, and
    ``session_kind_refused_for_app`` for an app backend asking for ``kind=session``
    — mirroring the distinction already in the SEL record, so a caller reports the
    gate that refused rather than listing the ones that might have. The codes
    restate what the ``error`` text already says and widen no gate.
    """
    if not _handlers().is_loopback(request.remote or "") and not _unix_peer_is_self(request):
        _sel().log_api_access(
            caller=request.remote or "unknown",
            operation="token.local",
            outcome="denied",
            source="local-bootstrap",
            resources="non-loopback",
        )
        return web.json_response({"error": "loopback only", "code": "loopback_only"}, status=403)

    expected = request.app.get("local_secret", "")
    if not expected:
        return web.json_response({"error": "not available"}, status=503)
    provided = request.headers.get("X-Local-Secret", "")
    if not provided or not _ct_eq(expected, provided):
        _sel().log_api_access(
            caller=request.remote or "unknown",
            operation="token.local",
            outcome="denied",
            source="local-bootstrap",
            resources="invalid-secret",
        )
        return web.json_response({"error": "invalid secret", "code": "invalid_secret"}, status=403)
    from kiro_crew.member_memory_auth import local_owner_bootstrap_provenance

    if sys.platform == "linux":
        # The check uses it on a worker thread, which must import nothing while the
        # gateway still starts.
        from kiro_crew import sock_diag  # noqa: F401

    provenance = await asyncio.get_running_loop().run_in_executor(
        local_auth_executor(), local_owner_bootstrap_provenance, request
    )
    if provenance is None:
        _sel().log_api_access(
            caller="local-process",
            operation="token.local",
            outcome="denied",
            source="local-bootstrap",
            resources="unverified-owner-process",
        )
        return web.json_response(
            {
                "error": "The gateway could not verify this process as the local owner. "
                "Make this request inside the gateway's own host or container, not "
                "from an agent's shell or a sandbox.",
                "code": "member_owner_token_refused",
            },
            status=403,
        )
    ttl = MAX_SESSION_TTL_SECS
    ttl_param = request.query.get("ttl", "")
    if ttl_param:
        parsed = parse_duration(ttl_param)
        if parsed is not None:
            # An explicit zero parses to 0, not None: reading it as "no ttl
            # given" would mint the maximum lifetime for the shortest
            # request. Clamp to the same one-minute floor the chat-channel
            # dashboard links use.
            ttl = max(parsed, 60)
    state = request.app.get("state")
    owner_id = str(getattr(state, "owner_id", "") or "")
    # Optional multi-instance embed claim: the parent (embedding) dashboard's
    # port, so the embedded remote can authorize exactly that loopback parent
    # origin in CSP frame-ancestors (see server._extra_frame_ancestors). Minted
    # only via this local-secret-gated endpoint; validated as a loopback port.
    extra: dict[str, str] = {}
    if request.app.get(BOOT_BOUND_LOCAL_MINTS_KEY):
        # The LTS sign-in app's tokens end when its process exits.
        extra["boot"] = current_boot_id()
    epp = request.query.get("embed_parent_port", "")
    if epp.isdigit() and 1 <= int(epp) <= 65535:
        extra["embed_parent_port"] = str(int(epp))
        # The pane's own forward port on this machine, which binds the app web
        # origin record to the port the hub minted for (apps/pane_ports.py).
        # Meaningful only with a parent port, so only minted beside one.
        efp = request.query.get("embed_forward_port", "")
        if efp.isdigit() and 1 <= int(efp) <= 65535:
            extra["embed_forward_port"] = str(int(efp))
    # The provenance gate knows WHICH app's backend owns the calling process, so
    # the audit row names it: a token minted by an app is attributed to that app,
    # and any later per-app scoping of this grant is a data change here rather
    # than a protocol change. The name goes into the record only, not into the
    # token: an ``app``-scoped token is refused by ``is_owner_dashboard_request``,
    # so a claim would withdraw the capability. The registry key is kebab-case
    # (``apps.manifest.app_name_error``), so it cannot carry a space or ``=`` and
    # cannot forge a second field in the row.
    app_name = provenance.app
    # ``kind=session``: the token IS the session, for a client that sends it in
    # ``Authorization: Bearer`` and keeps no cookie. It passes the same three gates as
    # the link, and it never works as a ``?token=`` link. An app backend is refused
    # this kind: its link is exchanged in the owner's browser, and a bearer session
    # is for the owner's own client, not for code an app runs.
    subject, claims = owner_id or "local-app", owner_mint_extra(extra)
    if request.query.get("kind", "") == "session":
        if app_name:
            _sel().log_api_access(
                caller="local-process",
                operation="token.local",
                outcome="denied",
                source="local-bootstrap",
                resources=f"session-kind-app-backend app={app_name}",
            )
            return web.json_response(
                {
                    "error": "An app backend cannot mint a session token. "
                    "Request the link without kind=session.",
                    "code": "session_kind_refused_for_app",
                },
                status=403,
            )
        token = generate_token(
            subject, ttl_seconds=ttl, extra=claims, session=True, register_nonce=False
        )
    else:
        token = generate_token(subject, ttl_seconds=ttl, extra=claims)
    _sel().log_api_access(
        caller=request.remote or "unknown",
        operation="token.local",
        outcome="success",
        source="local-bootstrap",
        # The admitting leg, from a fixed vocabulary with no space or ``=`` in it, so
        # a mint no host check verified (``basis=win32-unverified``) is visible.
        resources=(f"token-issued app={app_name}" if app_name else "token-issued")
        + f" basis={provenance.basis or 'unknown'}",
    )
    return web.json_response({"token": token, "expires_in": ttl})


# ── Stop (Electron, ``kirocrew stop``) ────────────────────────────────


async def api_shutdown(request: web.Request) -> web.Response:
    """POST /api/shutdown — gracefully stop the gateway process.

    Sets the process-wide ``shutdown_event``, which is the same trigger the
    SIGTERM/SIGINT handler uses: it unblocks the gateway run loop, runs the
    graceful ``_shutdown()`` sequence (flushes session/memory/cron state,
    cleans up the dashboard runner), kills orphaned kiro-cli subprocesses, and
    exits the process.

    Intended for the desktop app to call before installing an auto-update, so
    the Squirrel bundle swap never races a live gateway, and on Quit, when the
    body carries ``{"user_stop": true}``: that is a stop the user chose, so it
    writes the user-stop mark first and the next boot ends the kept YOLO and chat
    trust (``kept_grants``). ``{"restart": true}`` is the desktop app's stop before
    its own relaunch: the chats the stop cuts resume at the next start, as after
    ``POST /api/restart``; with ``"overnight": true`` beside it, the stop before the
    overnight update's relaunch, which also keeps the session yeses
    (``kept_session_yeses``). Requires loopback (or a
    kernel-attested same-user AF_UNIX peer, ``_unix_peer_is_self``, which is how
    ``kirocrew stop``'s owner-verified socket send arrives, with an empty
    ``request.remote``) plus the local secret (same auth as
    ``/api/token/local`` and ``/api/logout``) so a web page cannot trigger a
    shutdown.
    """
    from kiro_crew import shutdown_event  # the event the package holds at this call

    if not _handlers().is_loopback(request.remote or "") and not _unix_peer_is_self(request):
        _sel().log_api_access(
            caller=request.remote or "unknown",
            operation="shutdown",
            outcome="denied",
            source="local-app",
            resources="non-loopback",
        )
        return web.json_response({"error": "loopback only"}, status=403)

    expected = request.app.get("local_secret", "")
    provided = request.headers.get("X-Local-Secret", "")
    if not expected or not provided or not _ct_eq(expected, provided):
        _sel().log_api_access(
            caller=request.remote or "unknown",
            operation="shutdown",
            outcome="denied",
            source="local-app",
            resources="invalid-secret",
        )
        return web.json_response({"error": "invalid secret"}, status=403)

    # ``{"user_stop": true}`` says the user chose this stop (the desktop Quit), so the
    # grants this gateway holds end with it (``kept_grants``). Any other body -- the
    # desktop's stop before an update, the CLI's fallback, which marks the stop itself
    # -- keeps them, as every exit the user did not choose does.
    # ``{"restart": true}`` says the desktop app relaunches right after this stop:
    # the chats it cuts are recorded as a planned restart's, so the next start
    # resumes them on the same build too (``restart_resume``). ``"overnight": true``
    # beside it says the relaunch is the overnight update's, which keeps the session
    # yeses as the in-place overnight restart does (``kept_session_yeses``).
    user_stop = False
    restart = False
    overnight = False
    if request.can_read_body:
        try:
            body = await request.json()
        except Exception:
            body = None
        user_stop = isinstance(body, dict) and body.get("user_stop") is True
        restart = not user_stop and isinstance(body, dict) and body.get("restart") is True
        overnight = restart and isinstance(body, dict) and body.get("overnight") is True
    state = request.app.get("state")
    # Its start is over, and nobody else asked it to stop (``note_app_quit``).
    only_stop = (
        getattr(state, "ready", False) is True
        and getattr(state, "_chat_trust_restored", False) is True
        and getattr(state, "_shutdown_accepted", False) is not True
        and not shutdown_event.is_set()
    )
    if state is not None:
        # At once, not with the event below: a restart about to exec reads it.
        state._shutdown_accepted = True
        if restart:
            state._shutdown_is_restart = True
        if overnight:
            state._shutdown_is_overnight = True
    _sel().log_api_access(
        caller=request.remote or "unknown",
        operation="shutdown",
        outcome="success",
        source="local-app",
        resources="gateway, user_stop" if user_stop else "gateway",
    )
    if user_stop:
        from kiro_crew import kept_grants
        from kiro_crew.dashboard import chat_trust_restart

        mark = await asyncio.to_thread(kept_grants.mark_app_quit)
        if only_stop:
            await asyncio.to_thread(chat_trust_restart.note_app_quit, state, mark)
    info_past_default_gate(
        logger,
        "shutdown requested via /api/shutdown — triggering graceful stop: "
        "restart=%s overnight=%s user_stop=%s",
        restart,
        overnight,
        user_stop,
    )

    # Fire the shutdown only AFTER this 200 has flushed to the client, so the
    # desktop app receives a definitive ack before the gateway tears down.
    asyncio.get_running_loop().call_later(0.25, shutdown_event.set)
    return web.json_response({"ok": True, "shutting_down": True})
