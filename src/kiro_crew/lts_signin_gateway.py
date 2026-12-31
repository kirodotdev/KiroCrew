"""LTS sign-in-only gateway: a signed-out or lapsed start gets a sign-in screen.

Design: ``docs/request-for-change/rfc-crew-lts-edition.md``, section
"LTS gate". When an LTS gateway start finds nobody signed in, or a sign-in that has
lapsed (expired and cannot be renewed), the gateway does not exit at once. It serves
a small app on 127.0.0.1 that holds only the sign-in screen and the sign-in API and
waits for a sign-in. Then it ends the sign-in page's session and exits 0, telling
the user to start Kiro Crew again; the next start loads the rules with that
sign-in. No gateway starts in the sign-in process, so nothing hands a port over.

The desktop app (:data:`DESKTOP_GATEWAY_ENV`) gets the same screen in its own
window: the app also listens on ``::1``, publishes a listener credential for each
address the way the dashboard does, and serves ``/api/token/local``, so the window
mints its token as it does for the dashboard. After a sign-in it exits
:data:`SIGNED_IN_RESTART_EXIT_CODE`, and the desktop app starts the gateway again.

The app composes no platform and starts no agent, cron, channel or session: it is
a separate aiohttp application, not the dashboard with a gate closed. Its routes
are an allow-list (:data:`ALLOWED_ROUTES`); every other path answers 404 before
any handler or middleware runs, and the allowed routes still pass the dashboard's
own Host, CSRF and token checks. An ``oss`` build never reaches this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sys
import threading
import time
import webbrowser
from types import SimpleNamespace
from typing import Any

from aiohttp import web

from kiro_crew import edition
from kiro_crew.platform_compat import IS_MACOS, browser_open_with_user_lookup

logger = logging.getLogger(__name__)

#: The only address the sign-in app binds.
BIND_HOST = "127.0.0.1"

_GET = frozenset({"GET", "HEAD"})
_POST = frozenset({"POST"})

#: Exact paths the sign-in app serves, path -> methods. Nothing else is reachable.
ALLOWED_ROUTES: dict[str, frozenset[str]] = {
    # The SPA shell and the static files it draws the sign-in screen with.
    "/": _GET,
    "/logo.png": _GET,
    "/favicon.ico": _GET,
    "/api/theme/boot": _GET,
    # Liveness only. No readiness: this gateway is not ready for app traffic.
    "/api/health": _GET,
    "/api/live": _GET,
    # Tells the SPA to show the sign-in screen (``lts_sign_in_only``).
    "/api/kiro-prerequisite": _GET,
    # The desktop window's token mint: loopback, the listener credential and a
    # host-process check (``local_secret_routes``). Answers 503 off the desktop app,
    # where no credential is published.
    "/api/token/local": _GET,
    # Crew's own organisation sign-in (Identity Center device code). Sign-out and
    # the browser-redirect flow, which serves only personal accounts, are not offered.
    "/api/kas-login": _GET,
    "/api/kas-login/device": _POST,
    "/api/kas-login/poll": _POST,
    "/api/kas-login/cancel": _POST,
}

#: Static bundle prefixes (GET/HEAD only).
ALLOWED_PREFIXES: tuple[str, ...] = ("/assets/", "/fonts/")

_KAS_ROUTES = {
    "/api/kas-login": "api_kas_login_status",
    "/api/kas-login/device": "api_kas_login_begin_device",
    "/api/kas-login/poll": "api_kas_login_poll",
    "/api/kas-login/cancel": "api_kas_login_cancel",
}

#: Seconds between checks for a stored sign-in.
_WATCH_INTERVAL_SECS = 2.0
#: Seconds left for the poll answer that stored the sign-in to reach the browser.
_DRAIN_SECS = 1.0
#: Longest wait for the page to read "signed in" before the app stops anyway.
_SEEN_WAIT_SECS = 15.0
#: Seconds before a printed link stops working at which a fresh one is printed.
_LINK_MARGIN_SECS = 30.0

_PREFIX_TAIL_RE = re.compile(r"^[A-Za-z0-9._/-]+\Z")


def allowed(method: str, path: str) -> bool:
    """Whether the sign-in app serves *method* *path*."""
    methods = ALLOWED_ROUTES.get(path)
    if methods is not None:
        return method in methods
    if method not in _GET or ".." in path:
        return False
    return path.startswith(ALLOWED_PREFIXES) and bool(_PREFIX_TAIL_RE.fullmatch(path))


def signed_in() -> bool:
    """Whether a sign-in the rules fetch can use exists now.

    Reads the one LTS sign-in (:func:`kiro_crew.lts_sign_in.select`),
    the same answer the boot login check and the rules fetch read. "Signed out" is
    its "no sign-in" refusal, and a stored sign-in that has lapsed (expired and
    cannot be renewed): signing in again fixes both. An unreadable vault, one with
    no profile or two accounts count as signed in (a kiro-cli sign-in with no
    profile is "no sign-in": signing in to Kiro Crew fixes it), so they error and
    exit as before instead of showing a sign-in screen that cannot fix them. A
    sign-in that can still renew is signed in; the rules fetch renews it.
    """
    from kiro_crew import lts_sign_in as sign_in

    try:
        chosen = sign_in.select()
    except sign_in.SignInError as exc:
        return exc.cause != sign_in.CAUSE_NO_SIGN_IN
    except Exception:
        logger.debug("sign-in check failed; treated as signed in", exc_info=True)
        return True
    return chosen.problem is None


#: Set by the desktop app on the gateway it spawns: the sign-in screen opens in its
#: window, and a sign-in ends with :data:`SIGNED_IN_RESTART_EXIT_CODE`.
DESKTOP_GATEWAY_ENV = "KIROCREW_DESKTOP_GATEWAY"

#: The desktop gateway's exit after a sign-in on its sign-in screen: the desktop
#: app starts it again (``website/electron/gateway-supervisor.js``, same value).
SIGNED_IN_RESTART_EXIT_CODE = 79


def _desktop() -> bool:
    return bool(os.environ.get(DESKTOP_GATEWAY_ENV))


def applies(exc: BaseException | None) -> bool:
    """Whether this LTS gateway start should get the sign-in screen, not an exit.

    *exc* is the boot failure, or ``None`` when the rules loaded (from the cache,
    say) and the start would next refuse at its sign-in check. A failure applies
    only when its recorded cause is about the sign-in; any other composition
    failure exits as before. Either way the screen opens only when nobody is
    signed in now, or the sign-in has lapsed (:func:`signed_in`).
    """
    from kiro_crew import lts_sign_in as sign_in
    from kiro_crew.platform.context import PlatformCompositionError

    if not edition.is_lts():
        return False
    if exc is not None and not isinstance(exc, PlatformCompositionError):
        return False
    # A process inside a Crew agent sandbox never serves a gateway of its own.
    if os.environ.get("KIROCREW_SANDBOX_ACTIVE"):
        return False
    if exc is not None:
        from kiro_crew.platform.enterprise_policy_fetch import last_failure_cause

        cause = last_failure_cause(str(exc))
        if cause not in (sign_in.CAUSE_NO_SIGN_IN, sign_in.CAUSE_SIGN_IN_UNUSABLE):
            return False
    return not signed_in()


@web.middleware
async def _allow_list_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Outermost layer: anything off the allow-list is 404, including WebSockets."""
    if request.headers.get("Upgrade", "").lower() == "websocket" or not allowed(
        request.method, request.path
    ):
        raise web.HTTPNotFound(text='{"error":"not found"}', content_type="application/json")
    return await handler(request)


def start_command(start_args: tuple[str, ...] = (), *, platform: str | None = None) -> str:
    """The command that starts this install's gateway with *start_args*, ready to paste.

    It names this start's data home when one was chosen (``KIROCREW_HOME``), so the
    restart reads the vault that holds the new sign-in.
    """
    import shlex

    from kiro_crew import lts_sign_in as sign_in

    command = sign_in.render_command(
        [sign_in._launcher(), "gateway", *start_args], platform=platform
    )
    home = os.environ.get("KIROCREW_HOME", "")
    if not home:
        return command
    if (platform or sys.platform) == "win32":
        return f"$env:KIROCREW_HOME = {sign_in._ps_quote(home)}; {command}"
    return f"KIROCREW_HOME={shlex.quote(home)} {command}"


#: App key: the launch flags the restart command repeats.
_START_ARGS_KEY = "lts_start_args"


#: App key: an :class:`asyncio.Event` set once a sign-in is stored.
_SIGNED_IN_KEY = "lts_signed_in"
#: App key: an :class:`asyncio.Event` set once the page has read "signed in".
_SEEN_KEY = "lts_signed_in_seen"
#: App key: the stored sign-in had lapsed when the app started.
_LAPSED_KEY = "lts_sign_in_lapsed"


def lapsed() -> bool:
    """Whether a sign-in is stored but has lapsed (expired and cannot be renewed)."""
    from kiro_crew import lts_sign_in as sign_in

    try:
        return sign_in.select().problem is not None
    except Exception:  # noqa: BLE001 - no sign-in, or unreadable: not a lapsed one
        return False


async def _prerequisite_status(request: web.Request) -> web.Response:
    """GET /api/kiro-prerequisite: no data, only "show the sign-in screen".

    Once a sign-in is stored it also says ``lts_signed_in_restart``, so the
    page tells the user to start Kiro Crew again, and marks that it was read.
    """
    signed = request.app[_SIGNED_IN_KEY].is_set()
    extra: dict[str, Any] = {}
    if signed:
        request.app[_SEEN_KEY].set()
        if _desktop():
            # The desktop app starts the gateway again itself: nothing to run.
            extra["lts_restarting"] = True
        else:
            # The command that starts Kiro Crew again, for the page to show with a
            # copy button: the sign-in app is gone by the time the user acts.
            extra["lts_start_command"] = start_command(request.app.get(_START_ARGS_KEY, ()))
    return web.json_response(
        {
            **extra,
            "ready": False,
            "authenticated": False,
            "installed": True,
            "initial_setup_complete": False,
            "setup_allowed": True,
            "lts_login_required": True,
            "lts_sign_in_only": True,
            # A lapsed sign-in is still stored, so the sign-in API reads as signed
            # in: the page opens its form over it instead of waiting.
            "lts_sign_in_lapsed": request.app.get(_LAPSED_KEY, False),
            "lts_signed_in_restart": signed,
        }
    )


def _kas_handler(name: str) -> Any:
    async def _dispatch(request: web.Request) -> web.StreamResponse:
        from kiro_crew import lts_sign_in as sign_in
        from kiro_crew.dashboard.handlers import kas_login

        if name == "api_kas_login_begin_device":
            try:
                body = await request.json()
            except Exception:
                body = None
            provider = body.get("provider") if isinstance(body, dict) else None
            if provider != sign_in.ORGANISATION_PROVIDER:
                # A personal account has no organisation profile, so the boot after
                # it would only exit. Refused before any sign-in starts.
                return web.json_response(
                    {
                        "error": "Sign in with your organisation's Company SSO.",
                        "code": "organisation_sign_in_required",
                    },
                    status=400,
                )
        return await getattr(kas_login, name)(request)

    return _dispatch


async def build_app(port: int, owner_id: str) -> web.Application:
    """The sign-in app for *port*: allow-listed routes behind the dashboard's checks."""
    # Through the dashboard facade: it composes the runtime namespace these
    # middleware and static helpers read at request time.
    from kiro_crew.dashboard import handlers
    from kiro_crew.dashboard import server as facade
    from kiro_crew.dashboard.boot_id import BOOT_BOUND_LOCAL_MINTS_KEY
    from kiro_crew.dashboard.token_auth import token_auth_middleware
    from kiro_crew.dashboard.token_auth_tokens import warm_auth_singletons
    from kiro_crew.dashboard.urls import build_allowed_origins
    from kiro_crew.sel import warm_sel_singleton

    app = web.Application()
    app[_SIGNED_IN_KEY] = asyncio.Event()
    app[_SEEN_KEY] = asyncio.Event()
    # Read by the kas-login owner check (``is_owner_dashboard_request``).
    app["state"] = SimpleNamespace(owner_id=owner_id)
    app["allowed_origins"] = build_allowed_origins(port, True)
    app["local_only"] = True
    app["port"] = port
    # Every token ``/api/token/local`` mints here ends with this process, like the link.
    app[BOOT_BOUND_LOCAL_MINTS_KEY] = True
    await warm_auth_singletons()
    await warm_sel_singleton()
    caller = "dashboard_user"
    app.middlewares[:] = [
        _allow_list_middleware,
        facade._make_deny_audit_middleware(caller),
        facade._make_host_validation_middleware(caller),
        facade._make_csrf_middleware(caller),
        token_auth_middleware(port=port, local_only=True, spa_shell_handler=handlers.index),
    ]
    app.router.add_get("/", handlers.index)
    app.router.add_get("/logo.png", handlers.logo)
    app.router.add_get("/favicon.ico", handlers.logo)
    app.router.add_get("/api/theme/boot", handlers.api_theme_boot)
    app.router.add_get("/api/health", handlers.api_health)
    app.router.add_get("/api/live", handlers.api_live)
    app.router.add_get("/api/kiro-prerequisite", _prerequisite_status)
    app.router.add_get("/api/token/local", handlers.api_token_local)
    for path, name in _KAS_ROUTES.items():
        add = app.router.add_get if ALLOWED_ROUTES[path] == _GET else app.router.add_post
        add(path, _kas_handler(name))
    from kiro_crew.dashboard.handlers.core import _DIST_DIR as dist_dir

    app.router.add_get("/assets/{tail:.+}", facade._dist_file_handler(dist_dir, "assets"))
    app.router.add_get("/fonts/{tail:.+}", facade._dist_file_handler(dist_dir, "fonts"))

    # The token check above counts an app token's repeated scope refusals; its cleanup
    # writes what it still counts, as the dashboard's does. First, so a later cleanup
    # that raises cannot skip it.
    from kiro_crew.dashboard import app_token_denials

    app_token_denials.install(app)

    async def _close_kas(app_: web.Application) -> None:
        service = app_.get("kas_login_service")
        if service is not None:
            await service.close()

    app.on_cleanup.append(_close_kas)
    return app


def _open_browser(url: str) -> None:
    """Open *url*, except on a headless remote (SSH or Session Manager) shell off macOS.

    There a console browser would take over the terminal; the gateway's own open
    skips it too (``service_boot.py``). Runs on the opener thread, after the app
    listens: the Session Manager check reads the process ancestry.
    """
    from kiro_crew.dashboard.urls import is_remote_session

    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if not has_display and not IS_MACOS and is_remote_session():
        return
    browser_open_with_user_lookup(webbrowser.open, url)


async def serve_until_signed_in(
    port: int, owner_id: str, *, no_open: bool, start_args: tuple[str, ...] = ()
) -> int:
    """Serve the sign-in app on 127.0.0.1:*port* until a sign-in is stored.

    *port* 0 picks a free port. Once a sign-in is stored the page is told to start
    Kiro Crew again; the app waits briefly for it to read that, then stops, and its
    socket closes with it. Returns the port served.
    """
    from kiro_crew import lts_sign_in as sign_in
    from kiro_crew.dashboard import token_auth_tokens as tokens
    from kiro_crew.dashboard.boot_id import current_boot_id
    from kiro_crew.dashboard.urls import build_dashboard_url
    from kiro_crew.frontend import ensure_dev_dist_symlink
    from kiro_crew.instances import run_marker

    # A source tree serves its built frontend only once it is staged; the normal
    # gateway does this in ``_gateway``, which does not run here.
    await asyncio.to_thread(ensure_dev_dist_symlink)
    from kiro_crew.dashboard import server as facade

    # The dashboard's own reservation: exclusive on Windows and listening at once,
    # so no other local process can share the port and take the token below.
    sock = await asyncio.to_thread(facade._bind_once, BIND_HOST, port)
    port = sock.getsockname()[1]
    desktop = _desktop()
    try:
        app = await build_app(port, owner_id)
        signed, seen = app[_SIGNED_IN_KEY], app[_SEEN_KEY]
        app[_START_ARGS_KEY] = start_args
        app[_LAPSED_KEY] = await asyncio.to_thread(lapsed)
        if desktop:
            # The credential the desktop window mints its token with; held in
            # memory and published per listener below, as the dashboard does.
            app["local_secret"] = os.urandom(16).hex()
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
    except BaseException:
        sock.close()
        raise
    listeners: Any = None
    try:
        primary = web.SockSite(runner, sock)
        await primary.start()
        if desktop:
            listeners = await _publish_desktop_listeners(runner, primary, port, app["local_secret"])

        def link() -> str:
            # Bound to this process (the ``boot`` claim, carried into the session
            # cookie): once the sign-in process exits, its session is worthless,
            # and no other session in this data home is touched.
            token = tokens.generate_token(
                owner_id or "local-startup",
                ttl_seconds=tokens.MAX_SESSION_TTL_SECS,
                extra={"boot": current_boot_id()},
            )
            # The bound address itself, never ``localhost``: that name can resolve
            # to ``::1``, where another process could listen and take the token.
            return build_dashboard_url(f"http://{BIND_HOST}:{port}", token)

        # A link is accepted only within ``LINK_WINDOW_SECS``. Someone who opens it
        # later (``--no-open``, a headless start) gets the next one printed here.
        renew_every = max(tokens.LINK_WINDOW_SECS - _LINK_MARGIN_SECS, 0.0)
        renew_at = time.monotonic() + renew_every
        # The desktop window mints its own token only when a credential covers
        # both loopback families ``localhost`` reaches.
        window_mints = desktop and {BIND_HOST, "::1"} <= run_marker.published_listeners(port)
        if window_mints:
            # No link goes to the desktop app's log.
            print("Sign in to Kiro in the Kiro Crew window to start Kiro Crew.", flush=True)
        else:
            url = link()
            print(f"Sign in to Kiro to start Kiro Crew: {url}", flush=True)
            # A desktop window that cannot mint asks for a token; the browser
            # opens the screen instead, and the app restarts after the sign-in.
            if not no_open or desktop:
                threading.Thread(target=_open_browser, args=(url,), daemon=True).start()
        while not await asyncio.to_thread(signed_in):
            await asyncio.sleep(_WATCH_INTERVAL_SECS)
            if listeners is not None and facade.shutdown_event.is_set():
                # A listener guard asked for the listener-lost exit: a listener
                # is gone for good, or a sidecar could not be withdrawn.
                guard = getattr(listeners, "_listener_guard", None)
                raise SystemExit(getattr(guard, "exit_code", 0) or facade.LISTENER_LOST_EXIT_CODE)
            if not window_mints and time.monotonic() >= renew_at:
                url, renew_at = link(), time.monotonic() + renew_every
                print(f"The last sign-in link is about to expire. New link: {url}", flush=True)
        # Only a sign-in the next start can use is published as success: a lapsed,
        # profile-less or unreadable one raises ``SignInError`` here instead, and
        # the page is never told "signed in".
        await asyncio.to_thread(sign_in.resolve)
        signed.set()
        # Give the page one status read to show "start again"; the terminal line
        # says the same if it never reads it.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(seen.wait(), _SEEN_WAIT_SECS)
        await asyncio.sleep(_DRAIN_SECS)
    finally:
        if listeners is not None:
            # Secondary first: the reverse of arming, so each guard restores the
            # loop handler it displaced.
            for attr in ("_secondary_listener_guard", "_listener_guard"):
                guard = getattr(listeners, attr, None)
                if guard is not None:
                    guard.stop()
            # The credential goes before the listeners: a reader must only find
            # one for an address this process still holds.
            for which in tuple(getattr(listeners, "_listener_sidecars", {})):
                await asyncio.to_thread(facade._withdraw_listener_sidecar, listeners, which)
        # The site owns *sock*: stopping it closes the socket. Closing again is a no-op.
        await runner.cleanup()
        sock.close()
    return port


async def _publish_desktop_listeners(
    runner: web.AppRunner, primary: web.SockSite, port: int, secret: str
) -> Any:
    """Also listen on ``::1`` and publish *secret* for each address held, as the dashboard does.

    The desktop window dials ``localhost``, which names both loopback families, and
    mints its token only when this process published a credential for each
    (``website/electron/local-token.js``). Without ``::1`` (no IPv6 here, or the
    address is taken) the window finds no credential and asks for a token, the same
    fail-closed answer the dashboard gives.

    Everything here is the dashboard's own listener code, on a state of its own:
    the second listener (``_start_secondary_loopback_site``), one sidecar per
    address (``_note_listener_sidecar``, ``_republish_listener_sidecar``), and on
    Windows its guards (``_arm_listener_guard``, ``_arm_secondary_listener_guard``),
    which withdraw a lost listener's sidecar, write it again after a rebind, and
    ask for the listener-lost exit when a sidecar cannot be withdrawn, with
    ``_listener_closed_before_arming`` and ``_reconcile_listener_publication``
    for a listener that closes while a sidecar is being written. The caller reads
    the exit request off ``shutdown_event``. Raises ``OSError`` when the primary
    listener closed before its guard was armed. Returns the state.
    """
    from kiro_crew.dashboard import server as facade

    # The attributes these helpers read off a ``DashboardState``, and nothing else.
    state: Any = SimpleNamespace(_background_tasks=set())
    # Each guard is armed right after its listener starts, nothing is published
    # for a listener already closed, and every claim is reconciled against its
    # live socket once recorded.
    facade._arm_listener_guard(state, runner, primary)
    secondary = await facade._start_secondary_loopback_site(runner, port, BIND_HOST)
    if secondary is not None:
        # Armed before any publication await, while its socket is live: a guard
        # reads the endpoint it rebinds from that socket.
        facade._arm_secondary_listener_guard(state, runner, secondary, port)
    if facade._listener_closed_before_arming(state):
        for attr in ("_secondary_listener_guard", "_listener_guard"):
            if getattr(state, attr, None) is not None:
                getattr(state, attr).stop()
        raise OSError("the sign-in screen's listener closed during startup")
    second_guard = getattr(state, "_secondary_listener_guard", None)
    if second_guard is not None and not second_guard.listener_open():
        # Closed already: publish nothing for it, so the window falls back to the link.
        second_guard.stop()
        state._secondary_listener_guard = secondary = None
    facade._note_listener_sidecar(state, "primary", port, BIND_HOST, secret)
    await asyncio.to_thread(facade._republish_listener_sidecar, state, "primary")
    facade._reconcile_listener_publication(state, "primary", port, BIND_HOST)
    if secondary is not None:
        facade._note_listener_sidecar(state, "secondary", port, secondary.address, secret)
        await asyncio.to_thread(facade._republish_listener_sidecar, state, "secondary")
        facade._reconcile_listener_publication(state, "secondary", port, secondary.address)
    return state


def sign_in_then_exit(
    exc: BaseException | None,
    *,
    port: int,
    owner_id: str,
    no_open: bool,
    start_args: tuple[str, ...] = (),
) -> None:
    """Show the sign-in screen if it applies (:func:`applies`); after a sign-in, exit 0.

    Returns, having done nothing, when this is not a signed-out or lapsed LTS start.
    Otherwise it never returns. After a usable sign-in it exits 0 (the desktop
    app's gateway: :data:`SIGNED_IN_RESTART_EXIT_CODE`), so the next
    start loads the rules with that sign-in; no gateway starts in this process,
    and the sign-in page's session (bound to this process) ends with it.
    """
    if not applies(exc):
        return
    from kiro_crew import lts_sign_in as sign_in
    from kiro_crew.lts_boot import fix_for, refuse_boot

    try:
        with asyncio.Runner() as loop_runner:
            loop_runner.run(
                serve_until_signed_in(port, owner_id, no_open=no_open, start_args=start_args)
            )
    except sign_in.SignInError as unusable:
        # The sign-in that landed is one the next start could not use either.
        refuse_boot(str(unusable), fix_for(unusable.cause))
    except KeyboardInterrupt:
        # Ctrl-C at the sign-in screen is a plain stop, not a crash.
        print("\nStopped before sign-in.", file=sys.stderr, flush=True)
        raise SystemExit(130) from None
    except (OSError, OverflowError) as err:
        detail = getattr(err, "strerror", None) or err
        refuse_boot(
            f"the sign-in screen could not open on {BIND_HOST}:{port} ({detail})",
            "Free the port or pass `--port`, then start Kiro Crew again.",
        )
    if _desktop():
        # The desktop app reads this exit as "start me again" and reconnects its window.
        print("Signed in. The Kiro Crew app starts Kiro Crew again.", flush=True)
        raise SystemExit(SIGNED_IN_RESTART_EXIT_CODE)
    print(f"Signed in. Start Kiro Crew again: {start_command(start_args)}", flush=True)
    raise SystemExit(0)
