"""What a staged start answers before most of the gateway is loaded: the page and its sessions.

A person who starts the gateway waits for a page with their sessions on it, then for the
chat they left open. The first two need a tenth of what the gateway loads, so a staged
start opens its listener first (:meth:`FirstStage.begin`), answers those few requests from a
small application of its own, and loads the rest behind them. What a saved chat needs is
loaded first, and from then on this stage reads the open chat and any other one the person
clicks (:meth:`FirstStage.open_chats`, ``first_stage_chat.py``). ``start_dashboard`` then
builds the whole application on the same runner, listener, credential and dashboard state,
and takes over (:meth:`FirstStage.take_over`).

**Before the listener accepts:** the signing key is checked, and the signing secret, the
revocations and the security log are read. The config, the governance ceiling and the
gateway lock are the steps before this one (``kiro_crew.gateway_entry``).

**Who is answered** (:meth:`FirstStage._mine`): this machine's own browser asking for the page,
its files, the theme, the owner's saved UI choices, the session list and a page of a chat, and
the desktop app's liveness, sign-in and stop. Each passes the request barriers the whole
application has, built from the same owners and in the same order. Every other request waits
for the whole application: a write, a websocket, a forwarded one, another host, a program with
a credential header, an app's token. So does one of the above whenever the answer is not known
here (:class:`~kiro_crew.dashboard.staged_runner.NotYet`); nothing is refused here that the
whole application would allow.

**What waits longer.** ``/api/*`` until the credential of this run is published. The page, when
an app adds frame origins to its header, until those were read again. A chat, and a list that
takes a look at the transcripts, until this process can read them. Every signed-in answer
and the sign-in itself until the takeover, when an app backend of an earlier run may still
live (:mod:`~kiro_crew.dashboard.leftover_app_backends`): the start ends it before that.

**A start that hangs** is told to whoever waits after :data:`START_LIMIT_SECS`, and the log
gets every stack. The start goes on, and so does the page with its list and its chats: its
websocket waits on.

This module composes the listener and barrier owners of ``server_runtime`` on its own names,
as ``kiro_crew.dashboard.server`` does on its own (``_facade_compose.borrow``), so it loads
neither that module nor the handlers.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno  # noqa: F401 -- read by the borrowed owners, as each name below marked so
import logging
import os
import socket
import stat  # noqa: F401
import sys
import time
import traceback
from collections.abc import Awaitable, Iterator
from pathlib import PureWindowsPath  # noqa: F401
from typing import TYPE_CHECKING, Any, Final, TypeVar

from aiohttp import HttpVersion11, web

from kiro_crew import (  # noqa: F401
    crash_guard,
    gateway_shutdown_budget,
    platform_compat,
    port_resolution,
    shutdown_event,
)
from kiro_crew._facade_compose import borrow
from kiro_crew.apps.frame_sources import frame_src_extra as _app_frame_src_extra  # noqa: F401
from kiro_crew.apps.frame_sources import last_scan_published
from kiro_crew.config.loader import KiroCrewConfig  # noqa: F401
from kiro_crew.config.loader_credentials import CRED_OWNER_ID
from kiro_crew.config.paths import data_home
from kiro_crew.dashboard import (
    agent_ipc,
    first_stage_list,
    leftover_app_backends,
    page_files,
    page_open,
    start_announcement,
)
from kiro_crew.dashboard.crew_api_auth import bearer_without_session_cookie  # noqa: F401
from kiro_crew.dashboard.dist_file_response import DistFileResponse  # noqa: F401
from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller  # noqa: F401
from kiro_crew.dashboard.listener_guard import (  # noqa: F401
    LISTENER_LOST_EXIT_CODE,
    ListenerGuard,
    listener_guard_exit_code,
    release_site,
)
from kiro_crew.dashboard.liveness import api_health, api_live, api_ready
from kiro_crew.dashboard.local_secret_routes import api_shutdown, api_token_local
from kiro_crew.dashboard.origin import (  # noqa: F401
    AUDIT_CLAIMED_KEY,
    PROBE_PATHS,
    TRUSTED_FRONT_AUDIT_LABEL,
    _canonical_host,
    _split_authority,
    bind_address_for,
    build_allowed_origins,
    check_host,
    check_origin,
    frame_ancestors_value,
    is_direct_local_request,
    is_proxied_request,
    is_trusted_front_request,
    mark_audit_claimed,
    resolve_dashboard_host,
    should_canonicalize_host,
)
from kiro_crew.dashboard.owner_identity import is_host_owner_dashboard_request
from kiro_crew.dashboard.port_reclaim import (  # noqa: F401
    BOOTING_PEER,
    FOREIGN_HOLDER,
    HEALTHY_PEER,
    NO_HOLDER,
    RECLAIM_FAILED,
    RECLAIMED,
    reclaim_stale_gateway_port,
)
from kiro_crew.dashboard.refresh_tokens import bears_session_cookie_for_host  # noqa: F401
from kiro_crew.dashboard.server_listener_values import (  # noqa: F401
    _CLIENT_MAX_SIZE,
    _CSRF_SAFE_METHODS,
    _MAX_HEADER_FIELD_SIZE,
    _PRE_AUDIT_DENY_STATUSES,
    _TIME_WAIT_BUDGET_SECS,
    _VIA_PROXY_SUFFIX,
    _WSAEACCES,
    AMBIGUOUS_LOOPBACK_HOSTS,
    SECONDARY_LOOPBACK_FOR,
)
from kiro_crew.dashboard.server_response_headers import (  # noqa: F401
    _BASE_CSP,
    _IMMUTABLE_CACHE_CONTROL,
    _IMMUTABLE_PATH_PREFIXES,
    _INSTANCES_FRAME_SRC_EXTRA,
    _LOOPBACK_FRAME_SRC,
    _NO_STORE_CACHE_CONTROL,
    _PERMISSIONS_POLICY,
    _PNA_REQUEST_HEADER,
    _PNA_RESPONSE_HEADER,
    _VENDOR_CORS_HEADER_VALUE,
    _VENDOR_PATH_PREFIX,
    _VENDOR_PREFLIGHT_MAX_AGE_SECS,
    _WORKER_ASSET_MARKER,
    _WORKER_CACHE_CONTROL,
)
from kiro_crew.dashboard.server_runtime import listener as _owner_listener
from kiro_crew.dashboard.server_runtime import listener_claims as _owner_listener_claims
from kiro_crew.dashboard.server_runtime import middleware_chain as _owner_middleware_chain
from kiro_crew.dashboard.server_runtime import security_headers as _owner_security_headers
from kiro_crew.dashboard.server_runtime import security_middleware as _owner_security_middleware
from kiro_crew.dashboard.server_runtime import static_assets as _owner_static_assets
from kiro_crew.dashboard.server_runtime.listener import _holds_every_loopback_family  # noqa: F401
from kiro_crew.dashboard.server_runtime.listener import _is_windows_port_refusal  # noqa: F401
from kiro_crew.dashboard.server_runtime.listener import _log_port_refused  # noqa: F401
from kiro_crew.dashboard.server_runtime.listener import _log_port_still_in_use  # noqa: F401
from kiro_crew.dashboard.server_runtime.listener import _port_wait_message  # noqa: F401
from kiro_crew.dashboard.server_runtime.listener import (
    SecondaryLoopback,
    _bind_once,
    _export_reserved_bind_evidence,
    _host_lacks_address,
    _reserve_dashboard_port,
    _start_secondary_loopback_site,
)
from kiro_crew.dashboard.server_runtime.listener_claims import _live_sibling_port  # noqa: F401
from kiro_crew.dashboard.server_runtime.listener_claims import _write_secret_file  # noqa: F401
from kiro_crew.dashboard.server_runtime.listener_claims import (  # noqa: F401
    _arm_listener_guard,
    _arm_secondary_listener_guard,
    _listener_closed_before_arming,
    _listener_lost,
    _listener_restored,
    _login_host_lock,
    _loopback_literal,
    _note_listener_sidecar,
    _reconcile_listener_publication,
    _republish_listener_sidecar,
    _request_listener_lost_exit,
    _secondary_listener_given_up,
    _sync_login_host,
    _withdraw_listener_sidecar,
    _write_instance_credentials,
)
from kiro_crew.dashboard.server_runtime.middleware_chain import _dashboard_canonical_redirect
from kiro_crew.dashboard.server_runtime.security_headers import _asset_cache_control  # noqa: F401
from kiro_crew.dashboard.server_runtime.security_headers import _embed_parent_port  # noqa: F401
from kiro_crew.dashboard.server_runtime.security_headers import _extra_frame_ancestors  # noqa: F401
from kiro_crew.dashboard.server_runtime.security_headers import (  # noqa: F401
    _apply_security_headers,
    _finalize_asset_cache_control,
    _install_asset_cache_control_finalizer,
    parent_port_frame_ancestors,
)
from kiro_crew.dashboard.server_runtime.security_middleware import _audit_denied  # noqa: F401
from kiro_crew.dashboard.server_runtime.security_middleware import audit_actor  # noqa: F401
from kiro_crew.dashboard.server_runtime.security_middleware import (  # noqa: F401
    _make_csrf_middleware,
    _make_deny_audit_middleware,
    _make_host_validation_middleware,
    build_host_canonical_redirect,
)
from kiro_crew.dashboard.server_runtime.static_assets import _dist_file_handler  # noqa: F401
from kiro_crew.dashboard.server_runtime.static_assets import _is_anchored  # noqa: F401
from kiro_crew.dashboard.server_runtime.static_assets import _resolve_dist_file  # noqa: F401
from kiro_crew.dashboard.server_runtime.static_assets import _serve_dist_file  # noqa: F401
from kiro_crew.dashboard.server_runtime.static_assets import (
    _register_build_folders,
)
from kiro_crew.dashboard.slowloris import reject_compressed_body_middleware
from kiro_crew.dashboard.staged_runner import NotYet, StagedRunner
from kiro_crew.dashboard.token_auth import (  # noqa: F401
    _cookie_port_from_host,
    claims_an_app_unverified,
    is_csrf_exempt,
    is_pane_relay_bypass,
    redact_capability_in_path,
    token_auth_middleware,
    token_embed_parent_port,
    warm_auth_singletons,
)
from kiro_crew.dashboard.urls import _DEFAULT_PORT, is_local_only, parse_dashboard_url  # noqa: F401
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.executors import static_asset_executor  # noqa: F401
from kiro_crew.executors import (
    configure_default_executor,
    subprocess_executor,
)
from kiro_crew.instances import run_marker
from kiro_crew.numpy_blas_pool import load_numpy_single_threaded
from kiro_crew.sel import sel, sel_is_warm, warm_sel_singleton  # noqa: F401
from kiro_crew.sel_request_provenance import bind_request_forwarded  # noqa: F401
from kiro_crew.signing_key_preflight import refuse_unusable_signing_key
from kiro_crew.ui_prefs import load_ui_prefs

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

# The server's logger, by name: the borrowed owners log as it does.
logger = logging.getLogger("kiro_crew.dashboard.server")

#: How long after the process began a start may take before whoever waits for it is told that
#: it hangs. The wait for its port is left out. The desktop app gives a start the same time
#: (``LOCAL_GATEWAY_WAIT_MS`` in ``website/electron/gateway-wait.js``; ``test_first_stage``
#: pins them equal).
START_LIMIT_SECS: Final = 120.0

#: The page's documents, beside ``/chat/<session>``.
_DOCUMENTS: Final = frozenset({"/", "/index.html", "/chat"})
_BUILD_FOLDERS: Final = ("/assets/", "/sprites/", "/fonts/", "/vendor/", "/app-assets/")
_ROOT_FILES: Final = frozenset({"/manifest.json", "/sw.js", "/pcm-worklet.js", "/icon-192.png"})
_LOGOS: Final = frozenset({"/logo.png", "/favicon.ico"})
#: Answered to anybody on this machine, and the same whoever asks.
_OPEN: Final = frozenset({"/api/health", "/api/live", "/api/ready", "/api/theme/boot"})
#: Answered only to the owner.
_SIGNED_IN: Final = frozenset({"/api/chat/short-list", "/api/ui-prefs"})
#: Of the paths internal callers share with the browser (``server_internal_paths``, which
#: loads the app manager), the one the paths here fall under. None is admitted here; the
#: token check says less in a refusal of such a path, and so it does here.
_SHARED_WITH_INTERNAL_CALLERS: Final = frozenset({"/api/chat"})
#: The desktop app's two calls, by the method each takes.
_WITH_SECRET: Final = {"/api/token/local": "GET", "/api/shutdown": "POST"}

#: A chat's own address: this folder and one name.
_CHATS: Final = "/api/chat/slots"
#: Names in it that are no chat's but routes of their own.
_NOT_A_CHAT: Final = frozenset({"unrestored"})
#: How long the chats wait for the list a start has to read from the transcripts. The list
#: comes first for a person, and beside another read each takes twice as long.
_LIST_FIRST_SECS: Final = 0.5

#: What a browser on this machine calls it.
_OWN_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "::1", "kirocrew.localhost"})
#: A header no page of the dashboard sends with a read. Every ``X-`` header counts too:
#: forwarders, relays, internal callers and tools name themselves in one.
_FOREIGN_HEADERS: Final = frozenset({"authorization", "forwarded", "upgrade", "via"})
_FOREIGN_PREFIXES: Final = ("x-", "tailscale-", "proxy-")
_SECRET_HEADER: Final = "x-local-secret"

_T = TypeVar("_T")


class _FirstState:
    """What the barriers, the guards and the open answers here read of a dashboard state."""

    ready = False
    sessions = None
    #: The restore of the saved chats is ahead (``owed_tabs.over``).
    slot_list_rebuilding = True
    #: What ``api_shutdown`` notes of a stop.
    _shutdown_accepted = False
    _shutdown_is_restart = False
    _shutdown_is_overnight = False

    def __init__(self) -> None:
        self.owner_id = ""
        #: Decides one header (``security_headers``): the whole application has a manager
        #: for as long as the instances are on.
        self.instances_manager: object | None = None
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._listener_sidecars: dict[str, tuple[int, str, str]] = {}
        self._listener_guard: ListenerGuard | None = None
        self._secondary_listener_guard: ListenerGuard | None = None
        self._entry_listener_guards: list[ListenerGuard] = []


class FirstStage:
    """The open listener of a staged start, its small application, and the way it ends.

    :meth:`begin` once, on the gateway's loop. ``start_dashboard`` then takes the listener's
    parts and :meth:`take_over`; :meth:`close` is for a start that ends before that.
    """

    def __init__(self, cfg: KiroCrewConfig, *, port: int | None, no_open: bool, began: float):
        """*port* is ``--port``: a number, 0 for an ephemeral one, ``None`` for the config's.
        *began* is when the process began, by ``time.monotonic``."""
        self._cfg = cfg
        self.configured_host, configured_port = parse_dashboard_url(cfg.dashboard.url)
        self.port_asked = configured_port if port is None else port
        self._no_open = no_open
        self._began = began
        #: This run's local secret (``app["local_secret"]``).
        self.secret = os.urandom(16).hex()
        self.served_port = 0
        self.bind_ip = ""
        self.sock: socket.socket
        self.site: web.SockSite
        self.runner: StagedRunner
        self.second: SecondaryLoopback | None = None
        self.state: Any = _FirstState()
        #: The gateway's own, with the saved chats, once :meth:`open_chats` made it.
        self.dashboard_state: DashboardState
        self._whole: DashboardState | None = None
        #: The gateway ends its own start from here on (``start_stop.py``).
        self.gateway_stops_itself = False
        #: The task that told the person where the dashboard is, once a list was there.
        self.announcement: asyncio.Task[None] | None = None
        self._published = asyncio.Event()
        #: The write of this run's credential, which a stop does not end.
        self._writing: asyncio.Future[None] | None = None
        self._frames_known = asyncio.Event()
        self._chats_open = asyncio.Event()
        #: Nothing is answered here any more that is not known yet: the start was given up
        #: on, was stopped, or is over.
        self._over = asyncio.Event()
        self._computing = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._page_is_built = False
        self._nobody_signs_in = False
        self._list: asyncio.Future[first_stage_list.FirstList | None]
        #: A page has a list that leaves chats out, and asks again once its socket is open.
        self._page_lacks_chats = False
        self._chats: Any  # the module ``first_stage_chat``
        self._limit: asyncio.TimerHandle | None = None

    # ── the way up ────────────────────────────────────────────────────────

    async def begin(self) -> None:
        """Check, bind, accept, guard, publish. Whoever asks from the accept on is answered.

        Raises, or ends the process, wherever a start that opens its listener last does; the
        caller then calls :meth:`close`.
        """
        loop = asyncio.get_running_loop()
        # Below the listener guards, which hand on to it what is not theirs.
        crash_guard.install_loop_handler(loop)
        configure_default_executor()
        if runtime_fabric_on():  # on this thread: the work below asks for them off the loop
            from kiro_crew import execution_context_fabric  # noqa: F401, PLC0415
            from kiro_crew import resolved_pass_fabric  # noqa: F401, PLC0415
            from kiro_crew.crew_log import tree_checkpoint_fabric  # noqa: F401, PLC0415
            from kiro_crew.dashboard import listen_backlog  # noqa: F401, PLC0415
        # Nobody waits for the list yet, and the page asks for it before anything else.
        self._list = self._keep(self._read_list(), "first-stage-list")
        credentials = loop.run_in_executor(
            None, lambda: self._cfg.load_credentials(propagate=False)
        )
        look = loop.run_in_executor(None, self._look_around)
        await refuse_unusable_signing_key()
        await warm_auth_singletons()
        await warm_sel_singleton()
        self.state.owner_id = str((await credentials).get(CRED_OWNER_ID, "") or "")
        self.state.instances_manager = object() if self._cfg.instances.enabled else None
        await look
        # The port may be the last gateway's for minutes more, and that wait is no hang.
        left = self._began + START_LIMIT_SECS - time.monotonic()
        await self._listen()
        self._limit = loop.call_later(max(0.0, left), self._give_up)
        await self._publish_secret()
        self._keep(self._tell_the_person(), "first-stage-page")

    def _look_around(self) -> None:
        """What the disk says about this start's page. BLOCKING."""
        self._page_is_built = page_files._DIST_INDEX.is_file()
        self._nobody_signs_in = leftover_app_backends.may_run(data_home())
        if not last_scan_published():
            self._frames_known.set()

    async def _listen(self) -> None:
        host = bind_address_for(is_local_only(self.configured_host, False))
        other = SECONDARY_LOOPBACK_FOR.get(host)
        first: socket.socket | None = None
        pair = None
        if self.port_asked and other is not None:
            pair = await asyncio.to_thread(_bind_pair, other, host, self.port_asked)
            if pair is None:
                # Finding out who holds the port loads modules that load numpy.
                load_numpy_single_threaded()
        if pair is not None:
            first, self.sock = pair
        else:
            self.sock = await _reserve_dashboard_port(host, self.port_asked)
        try:
            self.bind_ip = _export_reserved_bind_evidence(self.sock)
            self.served_port = self.port_asked or self.sock.getsockname()[1]
            self.runner = StagedRunner(
                self._application(), mine=self._mine, max_field_size=_MAX_HEADER_FIELD_SIZE
            )
            await self.runner.setup()
            self.site = web.SockSite(self.runner, self.sock, **agent_ipc.fabric_backlog())
            await self.site.start()
            # At once: one failed accept() on Windows closes a listener for good.
            _arm_listener_guard(self.state, self.runner, self.site)
            if _listener_closed_before_arming(self.state):
                raise SystemExit(LISTENER_LOST_EXIT_CODE)
            self.second = await _start_secondary_loopback_site(
                self.runner, self.served_port, self.bind_ip, reserved=first
            )
            first = None
            if self.second is not None:
                _arm_secondary_listener_guard(
                    self.state, self.runner, self.second, self.served_port
                )
        except BaseException:
            if first is not None:
                first.close()
            raise

    async def _publish_secret(self) -> None:
        self._writing = asyncio.get_running_loop().run_in_executor(
            subprocess_executor(),
            _write_instance_credentials,
            data_home() / ".local_secret",
            self.served_port,
            self.bind_ip,
            self.secret,
            (self.second.address,) if self.second is not None else (),
        )
        await asyncio.shield(self._writing)
        held = {"primary": self.bind_ip}
        if self.second is not None:
            held["secondary"] = self.second.address
        for which, address in held.items():
            _note_listener_sidecar(self.state, which, self.served_port, address, self.secret)
            _reconcile_listener_publication(self.state, which, self.served_port, address)
        self._published.set()

    async def _read_list(self) -> first_stage_list.FirstList | None:
        """The session list: from the saved rows, else from the transcripts once this process
        can read them; ``None`` when only the whole application can say it."""
        found = await asyncio.to_thread(first_stage_list.read)
        if found is not None:
            return found
        try:
            await self.wait_for(self._chats_open)
            return await self.until(self._chats.list_from_transcripts(self.dashboard_state))
        except NotYet:
            return None
        except Exception:
            logger.warning("The first session list could not be read", exc_info=True)
            return None

    async def _tell_the_person(self) -> None:
        """Say that a page can open, once the list has a session to show and may be read."""
        found = await asyncio.shield(self._list)
        if self._nobody_signs_in or found is None or not found.has_rows or not self._page_is_built:
            return
        if self.gateway_stops_itself:
            return  # the gateway runs, and says it itself
        page_open.say_page_can_open(self.state)
        self.announcement = self._keep(
            start_announcement.announce(
                start_announcement.DashboardAddress(
                    port=self.served_port,
                    owner_id=self.state.owner_id,
                    local_only=True,
                    configured_host=self.configured_host,
                    dashboard_url=self._cfg.dashboard.url,
                    may_open=not self._no_open and self._cfg.dashboard.auto_open_browser,
                ),
                self.state._background_tasks,
            ),
            "first-stage-announcement",
        )

    # ── while the rest loads ──────────────────────────────────────────────

    async def open_chats(self) -> None:
        """Read the saved chats from here on: the ones on screen now, then each one somebody
        opens. For once the modules that takes are loaded (``gateway_imports.CHATS_MODULE``)."""
        from kiro_crew.dashboard import first_stage_chat

        self._chats = first_stage_chat
        self.dashboard_state = await first_stage_chat.open_state(self.state.owner_id)
        self._chats_open.set()
        self._keep(self._build_first_chats(), "first-stage-chats")

    async def _build_first_chats(self) -> None:
        if not self._list.done():
            with self._answering():
                await asyncio.wait({self._list}, timeout=_LIST_FIRST_SECS)
        if self._whole is None:  # else the start builds them itself
            self._chats.screen_restore.begin(self.dashboard_state, self._answering)

    async def give_way(self, limit: float) -> float:
        """Let an answer that is being made finish, for *limit* seconds at most; how long it
        took. At once when none is."""
        if not self._computing:
            return 0.0
        began = time.monotonic()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._idle.wait(), limit)
        return time.monotonic() - began

    async def read_frame_origins(self) -> None:
        """Answer the page that waits for the apps' frame origins, read again now. For once
        the app registry is loaded."""
        if not self._frames_known.is_set():
            from kiro_crew.apps.frame_sources import refresh_frame_sources

            await asyncio.to_thread(refresh_frame_sources)
            self._frames_known.set()

    def _give_up(self) -> None:
        self._limit = None
        logger.critical(
            "The gateway has not finished starting after %.0fs. Requests that wait for it are "
            "refused from now on; the page and its sessions are still answered, and the start "
            "goes on.\n%s",
            START_LIMIT_SECS,
            _every_stack(),
        )
        self._over.set()
        self.runner.refuse_rest("start_stalled")

    # ── the way out ───────────────────────────────────────────────────────

    def hand_over_to(self, state: DashboardState) -> None:
        """Give *state*, whose start is the gateway's from here on, the listener's guards and
        claims, the same objects, and what a stop asked for here says, now or later. The chats
        a page still lacks are read from here on."""
        state._listener_sidecars = self.state._listener_sidecars
        state._listener_guard = self.state._listener_guard
        state._secondary_listener_guard = self.state._secondary_listener_guard
        self._whole = state
        self._pass_the_stop_on()
        if self._page_lacks_chats:
            # The page asks once more when its socket is open. Beside the restore of the other
            # chats, which goes on after the takeover, this read takes three times as long.
            from kiro_crew.dashboard import short_list

            short_list.read_ahead(state)

    def _pass_the_stop_on(self) -> None:
        if self._whole is not None and self.state._shutdown_is_restart:
            self._whole._shutdown_is_restart = True
            self._whole._shutdown_is_overnight = self.state._shutdown_is_overnight

    def take_over(self) -> None:
        """The whole application answers from here on, what waited included."""
        if self._limit is not None:
            self._limit.cancel()
            self._limit = None
        self._over.set()
        self.runner.answer_from_whole()
        # The list is not kept for the life of the gateway. A request that is just about to
        # read it goes to the whole application.
        self._list = asyncio.get_running_loop().create_future()
        self._list.set_result(None)

    def stop_guards(self) -> None:
        """Before the listener is closed: an armed guard would open it again."""
        for guard in (self.state._secondary_listener_guard, self.state._listener_guard):
            if guard is not None:
                guard.stop()

    def exit_code(self) -> int:
        """The status of a process that stops because it lost this listener, else 0."""
        return listener_guard_exit_code(self.state._listener_guard) or listener_guard_exit_code(
            self.state._secondary_listener_guard
        )

    async def close(self) -> None:
        """End a start that did not become a gateway: the listener, and what it published. In
        the time every stop has, whatever a client does not read."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._close(), gateway_shutdown_budget.GRACEFUL_SHUTDOWN_SECS)
        sock = getattr(self, "sock", None)
        if sock is not None:
            sock.close()

    async def _close(self) -> None:
        if self._limit is not None:
            self._limit.cancel()
        self._over.set()
        self.stop_guards()
        tasks = set(self.state._background_tasks)
        if self._whole is None and self._chats_open.is_set():
            tasks |= self.dashboard_state._background_tasks
        for task in tasks:
            task.cancel()
        if self._writing is not None:
            await asyncio.wait({self._writing})  # else it writes behind the clearing below
        if self.served_port:
            # Before the port is free: a gateway that takes it next writes the same files.
            with contextlib.suppress(Exception):
                await asyncio.to_thread(run_marker.clear_marker, self.served_port)
        runner = getattr(self, "runner", None)
        if runner is not None:
            with contextlib.suppress(Exception):
                await runner.cleanup()

    def _keep(self, work: Any, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(work, name=name)
        self.state._background_tasks.add(task)
        task.add_done_callback(self.state._background_tasks.discard)
        return task

    # ── who is answered here ──────────────────────────────────────────────

    def _mine(self, request: web.Request) -> bool:
        """Whether this application may be asked *request* (the module docstring)."""
        path, method = request.path, request.method
        with_secret = _WITH_SECRET.get(path)
        if with_secret is not None:
            if method != with_secret or self._nobody_signs_in:
                return False
        elif method != "GET" or request.can_read_body:
            return False
        elif path in _SIGNED_IN or _is_chat(path):
            if self._nobody_signs_in:
                return False
        elif not (_is_document(path) or _is_file(path) or path in _OPEN):
            return False
        # HTTP/1.0 is what another gateway's start asks with (``staged_runner``).
        if request.version < HttpVersion11 or not is_direct_local_request(request):
            return False
        if self._on_another_port(request):
            return False
        for name in request.headers:
            low = name.lower()
            if low in _FOREIGN_HEADERS or (with_secret is not None and low == "origin"):
                return False
            if low.startswith(_FOREIGN_PREFIXES) and not (
                with_secret is not None and low == _SECRET_HEADER
            ):
                return False
        if not self._own_host(request.headers.get("Host", "")):
            return False
        link = request.query.get("token", "")
        if link and (not _is_document(path) or self._nobody_signs_in):
            # Only a document is opened with a sign-in link, and only it always has an answer
            # here: the link is used up by the check in front of the handler.
            return False
        cookie = request.cookies.get(f"mc_token_{self.served_port}", "")
        return not any(token and claims_an_app_unverified(token) for token in (link, cookie))

    def _on_another_port(self, request: web.Request) -> bool:
        """Whether *request* arrived on another port this runner serves (an entry port,
        the trusted-front port). Such a request is the whole application's, whose layers
        for that port decide it, whatever ``Host`` it names."""
        transport = request.transport
        name = transport.get_extra_info("sockname") if transport is not None else None
        return isinstance(name, (tuple, list)) and len(name) > 1 and name[1] != self.served_port

    def _own_host(self, host: str) -> bool:
        """Whether *host* is this listener as a program on this machine names it. A forward
        from another machine keeps the port of its own end."""
        parts = _split_authority(host)
        return (
            parts is not None
            and _canonical_host(parts[0]) in _OWN_HOSTS
            and parts[1] == f":{self.served_port}"
        )

    # ── the application ───────────────────────────────────────────────────

    def _application(self) -> web.Application:
        """The routes above behind the whole application's barriers, outermost first.

        The layers left out decide nothing for a request :meth:`_mine` admits: those of the
        relays, the entry port, app and Crew origins, internal callers, slot owners and the
        LTS gate, the route latency, and the request audit, whose record the one write here
        makes itself (``api_shutdown``). ``test_first_stage`` holds each answer against the
        whole application's.
        """
        app = web.Application(client_max_size=_CLIENT_MAX_SIZE)
        app["state"] = self.state
        app["port"] = self.port_asked
        app["served_port"] = self.served_port
        app["dashboard_url"] = self._cfg.dashboard.url
        app["local_secret"] = self.secret
        app["local_only"] = True
        app["tailnet_host"] = ""
        app["tailnet_trust"] = None
        app["allowed_origins"] = build_allowed_origins(
            self.port_asked, True, self.configured_host
        ) | build_allowed_origins(self.served_port, True, self.configured_host)
        app.middlewares[:] = [
            self._waited_for,
            _make_deny_audit_middleware("dashboard_user"),
            _dashboard_canonical_redirect(True, self.state),
            _make_host_validation_middleware("dashboard_user"),
            reject_compressed_body_middleware,
            _with_security_headers,
            _make_csrf_middleware("dashboard_user"),
            token_auth_middleware(
                mixed_internal_paths=_SHARED_WITH_INTERNAL_CALLERS,
                internal_secret=self.secret,
                port=self.port_asked,
                local_only=True,
                spa_shell_handler=page_files.index,
            ),
        ]
        get = app.router.add_get
        for path in (*_DOCUMENTS, "/chat/{name}"):
            get(path, page_files.index)
        _register_build_folders(app, page_files._DIST_DIR)
        for path in _LOGOS:
            get(path, self._logo)
        get("/api/health", api_health)
        get("/api/live", api_live)
        get("/api/ready", api_ready)
        get("/api/theme/boot", page_files.api_theme_boot)
        get("/api/chat/short-list", self._short_list)
        get("/api/ui-prefs", self._ui_prefs)
        get(f"{_CHATS}/{{slot}}", self._chat)
        get("/api/token/local", api_token_local)
        app.router.add_post("/api/shutdown", self._stop)
        get("/{name}", _root_file)  # last, and for _ROOT_FILES alone
        _install_asset_cache_control_finalizer(app)
        return app

    @web.middleware
    async def _waited_for(self, request: web.Request, handler: Any) -> web.StreamResponse:
        """Outermost: what a request waits for here, and the count of those being answered."""
        if request.path.startswith("/api/"):
            await self.wait_for(self._published)
        elif _is_document(request.path):
            if not self._page_is_built:
                raise NotYet  # the start may still put the build in place
            await self.wait_for(self._frames_known)
        with self._answering():
            return await handler(request)  # type: ignore[no-any-return]

    @contextlib.contextmanager
    def _answering(self) -> Iterator[None]:
        """An answer, or what one needs, is being made inside this block (:meth:`give_way`)."""
        self._count(1)
        try:
            yield
        finally:
            self._count(-1)

    @contextlib.contextmanager
    def _waiting(self) -> Iterator[None]:
        """The answer this handler makes waits for something inside this block."""
        self._count(-1)
        try:
            yield
        finally:
            self._count(1)

    def _count(self, more: int) -> None:
        self._computing += more
        if self._computing:
            self._idle.clear()
        else:
            self._idle.set()

    async def wait_for(self, known: asyncio.Event) -> None:
        """Return once *known* is set; ``NotYet`` when this stage is over first."""
        if not known.is_set():
            await self.until(known.wait())

    async def until(self, work: Awaitable[_T]) -> _T:
        """What *work* returns; ``NotYet`` when this stage is over first."""
        doing, over = asyncio.ensure_future(work), asyncio.ensure_future(self._over.wait())
        try:
            await asyncio.wait({doing, over}, return_when=asyncio.FIRST_COMPLETED)
            if not doing.done():
                raise NotYet
            return doing.result()
        finally:
            doing.cancel()
            over.cancel()

    async def _logo(self, request: web.Request) -> web.StreamResponse:
        if self._cfg.dashboard.avatar:
            raise NotYet  # a file of the person's own is checked by the file rules
        return await page_files.logo(request)

    async def _short_list(self, request: web.Request) -> web.Response:
        _for_the_owner(request)
        with self._waiting():
            found = await asyncio.shield(self._list)  # one read, for whoever asks
        if found is None:
            raise NotYet
        self._page_lacks_chats = not found.whole
        # Not kept: a page that asks again later must not read this header off its own copy.
        headers = {"X-Crew-Start": "1", "Cache-Control": "no-store"}
        return web.Response(body=found.body, content_type="application/json", headers=headers)

    async def _chat(self, request: web.Request) -> web.StreamResponse:
        """One page of a chat, once the chat is back."""
        _for_the_owner(request)
        asked = request.query
        if "limit" not in asked or "crew_chat_id" in asked or "identity" in asked:
            # The whole history, or a name the chat has in the list of all of them.
            raise NotYet
        with self._waiting():
            await self.wait_for(self._chats_open)
        chats, state, name = self._chats, self.dashboard_state, request.match_info["slot"]
        with chats.screen_restore.reading(state, name):
            with self._waiting():
                back = await self.until(chats.is_back(state, name))
            if not back:
                raise NotYet
            return await chats.read_page(request, state)  # type: ignore[no-any-return]

    async def _stop(self, request: web.Request) -> web.Response:
        answer = await api_shutdown(request)
        self._pass_the_stop_on()
        return answer

    async def _ui_prefs(self, request: web.Request) -> web.Response:
        _for_the_owner(request)
        return web.json_response({"prefs": await asyncio.to_thread(load_ui_prefs)})


async def _root_file(request: web.Request) -> web.StreamResponse:
    try:
        return await page_files.pwa_file(request)
    except web.HTTPNotFound:
        raise NotYet from None  # what a page gets for a file the build lacks


def _for_the_owner(request: web.Request) -> None:
    """Go on for the machine's owner. Whether anybody else may read this, and what they are
    told, is the whole application's to say."""
    if request.get("internal_auth") is True or not is_host_owner_dashboard_request(request):
        raise NotYet


@web.middleware
async def _with_security_headers(request: web.Request, handler: Any) -> web.StreamResponse:
    response: web.StreamResponse = await handler(request)
    _apply_security_headers(response, request.app, request.path, request)
    return response


def _is_document(path: str) -> bool:
    folder, _, name = path.rpartition("/")
    return path in _DOCUMENTS or (folder == "/chat" and bool(name))


def _is_chat(path: str) -> bool:
    folder, _, name = path.rpartition("/")
    return folder == _CHATS and bool(name) and name not in _NOT_A_CHAT


def _is_file(path: str) -> bool:
    return path in _ROOT_FILES or path in _LOGOS or path.startswith(_BUILD_FOLDERS)


def _bind_pair(
    first: str, main: str, port: int
) -> tuple[socket.socket | None, socket.socket] | None:
    """Both loopback families on *port*, *first* before *main*, or ``None``. BLOCKING.

    A browser that dials ``localhost`` tries both, and one that finds only the second waits
    a third of a second for the other (Windows does not say at once that nobody is there).
    On a host without *first* it is *main* alone. ``None`` gives back what was bound: a port
    somebody holds is the reservation's to judge.
    """
    held: socket.socket | None = None
    try:
        held = _bind_once(first, port)
    except OSError as error:
        if not _host_lacks_address(error):
            return None
    try:
        return held, _bind_once(main, port)
    except OSError:
        if held is not None:
            held.close()
        return None


def _every_stack() -> str:
    """Where every thread and every task of this process stands. On the loop."""
    parts = [
        f"Thread {ident}:\n{''.join(traceback.format_stack(frame))}"
        for ident, frame in sys._current_frames().items()
    ]
    for task in asyncio.all_tasks():
        frames = [frame for top in task.get_stack() for frame in traceback.format_stack(top)[-1:]]
        parts.append(f"Task {task.get_name()}:\n{''.join(frames)}")
    return "\n".join(parts)


# The borrowed functions read this module's names, as the server's copies read the server's.
borrow(
    globals(),
    (
        _owner_listener,
        _owner_listener_claims,
        _owner_middleware_chain,
        _owner_security_headers,
        _owner_security_middleware,
        _owner_static_assets,
    ),
)
