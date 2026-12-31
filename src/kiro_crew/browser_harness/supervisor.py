"""The gateway-owned lifecycle of browser, relay and Harness daemon.

One :class:`HarnessSupervisor` per gateway (:func:`get_supervisor`). :meth:`ensure`
brings the three up in order -- pick the browser (:mod:`.discover`), reach its CDP
endpoint (the user's Chrome through its ``DevToolsActivePort`` file; Kiro's Chromium by
launching it), start the relay (:mod:`.relay`) and connect it, then start Harness's
daemon in the fenced environment (:mod:`.env`) pointed at the relay -- and
:meth:`stop` takes them down in reverse. :meth:`status` is what Settings and the
live card read, and :meth:`call` is the ONE way a helper reaches the daemon.

Helpers run in a worker process the venv's interpreter executes
(:mod:`.helper_worker`), because Harness's helpers are synchronous functions that
talk to the daemon over its IPC: in the gateway's own process they would block the
loop, and importing them there would mean importing an unpinned copy. The worker is
given an allowlist and so is this module (:data:`HELPERS`); a name outside it is
refused before anything is sent.

Why there is no deadline on connecting to the user's Chrome: Chrome 144+ shows an
"Allow remote debugging?" sheet per connection, and the connection that raised the
sheet is the only thing keeping it on screen. A timeout would drop the sheet and the
retry would raise another. ``waiting_allow`` therefore lasts until the person answers,
Chrome closes, or the gateway stops. Approval took 215 s in one measured run.

Everything the daemon writes -- its socket, pid file, log, screenshots -- lives in
``<home>/browser-harness-ipc``, a ``HIDDEN`` crew-home leaf, and Kiro's Chromium
profile in ``<home>/browser-profile``, another. The sandbox never sees the socket
path, the Windows IPC token, or a cookie a takeover login left behind. A data home
too deep for the socket path is refused (:meth:`HarnessSupervisor.runtime_dir`)
rather than served from an unmasked directory.

Kiro's Chromium is launched on ``--remote-debugging-pipe`` (fds 3 and 4 on macOS and
Linux, two inherited pipe handles on Windows): the browser then has no debugging port
at all, and the relay's own listener is the only CDP endpoint, behind a per-start
secret. A Windows pipe launch that fails falls back to a port (see
``_CHROMIUM_PORT_ARG``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import itertools
import json
import logging
import os
import subprocess
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from kiro_crew import platform_compat
from kiro_crew.browser_harness import (
    HARNESS_VERSION,
    budgets,
    chromium_io_pipes,
    chromium_stderr,
    credentials,
    desktop_session,
    discover,
)
from kiro_crew.browser_harness import governance as browse_governance
from kiro_crew.browser_harness import (
    install,
    local_network,
    sign_in_guard,
    user_agent,
    user_browser_proof,
)
from kiro_crew.browser_harness.earlier_chromium import held_profile_detail, prepare_profile
from kiro_crew.browser_harness.env import CDP_URL_ENV, browser_env, daemon_env, relay_url_stdin
from kiro_crew.browser_harness.helper_table import HELPERS
from kiro_crew.browser_harness.relay import (
    CdpRelay,
    PipeUpstream,
    RelayClosed,
    Upstream,
    fd_at_or_above,
    pipe_upstream_from_fds,
    request_browser_close,
)
from kiro_crew.browser_harness.retiring_lock import RetiringLock, lock_for
from kiro_crew.loop_lock import LoopBoundLock

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: Crew-home leaves this module owns. Spelled identically in ``sandbox_leaves`` and
#: ``security.paths_lists``; ``test_browser_harness_supervisor`` pins them equal.
IPC_LEAF = "browser-harness-ipc"
PROFILE_LEAF = "browser-profile"

#: Connection states ``status()`` reports.
CONNECTED = "connected"
WAITING_ALLOW = "waiting_allow"
DISCONNECTED = "disconnected"
ERROR = "error"

#: The daemon's instance name. Not ``default``: a named daemon creates its own tab
#: instead of attaching to the first page it finds, which on the user's Chrome would
#: be one of THEIR tabs.
DAEMON_NAME = "kirocrew"

#: Harness's runtime file names, ``bu-<BU_NAME>.*`` (``_ipc._stem``).
_SOCK_FILE = f"bu-{DAEMON_NAME}.sock"
_PORT_FILE = f"bu-{DAEMON_NAME}.port"
#: The names a 0.1.13 daemon used under ``BH_RUNTIME_DIR``. One a gateway before the
#: upgrade left running is found there and stopped like any stray daemon, before the
#: venv it runs from is rebuilt.
_LEGACY_SOCK_FILE = "bu.sock"
_LEGACY_PORT_FILE = "bu.port"

#: AF_UNIX ``sun_path`` is 104 bytes on macOS (108 on Linux). A data home whose socket
#: path would exceed this is REFUSED rather than relocated: the only other place a
#: short real path exists is the system temp dir, which no sandbox leaf masks, and the
#: daemon resolves symlinks before binding, so an alias inside the leaf cannot help.
#: Windows uses loopback TCP for the IPC and has no such limit.
_MAX_SOCKET_PATH = 100

#: Budgets. The daemon needs only a loopback websocket to the relay, so its start is
#: fast; the worker imports Pillow and friends once.
DAEMON_START_TIMEOUT_SECS = 60.0
WORKER_START_TIMEOUT_SECS = 60.0
#: A helper round trip. Screenshots and ``wait_for_load`` are the long ones.
CALL_TIMEOUT_SECS = 90.0
#: Kiro's Chromium writing ``DevToolsActivePort`` after launch.
CHROMIUM_START_TIMEOUT_SECS = 30.0
_POLL_SECS = 0.1
_IPC_TIMEOUT_SECS = 3.0
_STOP_GRACE_SECS = 5.0
#: The best-effort agent-tab close at teardown, all tabs together. They close in
#: milliseconds on a live connection; a stalled one (each send waits up to
#: ``relay.SEND_TIMEOUT_SECS``) must not spend the bound a caller gives the whole
#: stop before the daemon, worker and browser are stopped.
_TAB_CLOSE_SECS = 3.0

#: Longest reply line the gateway reads from the worker's stdout. asyncio's default
#: stream limit is 64 KiB, which an ordinary snapshot (hundreds of links with long
#: names) exceeds; a line over THIS limit is a protocol failure that discards the
#: worker. The worker bounds its own replies below it
#: (``helper_worker.REPLY_CAP_BYTES``), so a legitimate reply never reaches it.
WORKER_LINE_LIMIT = 8 * 1024 * 1024

#: How long the re-pull before a navigation waits for a start in flight before it
#: skips (a start can hold the lock without deadline on the person's Allow sheet),
#: and the most the re-pull itself may take. With the ``fingerprint()`` bound they
#: are ``budgets.CREDENTIAL_WORST_S``, which the shim's HTTP timeout includes.
CREDENTIAL_LOCK_WAIT_SECS = budgets.CREDENTIAL_LOCK_WAIT_S
NAV_REFRESH_BUDGET_SECS = budgets.CREDENTIAL_REPULL_S

#: Chromium flags. ``--remote-debugging-pipe`` speaks CDP over two pipes and opens NO
#: port, so nothing in the agent sandbox can reach the browser except through the
#: relay's secret-bearing URL. On POSIX the pipes are fds 3 and 4. Python cannot hand
#: a Windows child fds 3 and 4 (no CRT fd-table inheritance from ``CreateProcess``),
#: so there ``--remote-debugging-io-pipes=<in>,<out>`` names two inherited pipe
#: handles instead. Only where that launch fails does Windows fall back to
#: ``--remote-debugging-port=0`` -- a free port written to ``DevToolsActivePort`` and
#: reachable by any local process; browser.md's security table names that residual.
#: The window size is the screencast's native frame.
#:
#: The two keystore flags are what lets a navigation finish at all. Chrome's network
#: service encrypts its cookie store with a key it fetches from the OS keystore the
#: first time a profile is used: on macOS that is a Keychain item named after the
#: BINARY ("Chrome for Testing Safe Storage"), which a fresh Chrome for Testing never
#: has, so Keychain raises its "wants to use your confidential information" sheet --
#: and a headless browser can neither show it nor answer it. Every request, loopback
#: included, then waits behind the blocked network service and ``Page.navigate``
#: never returns (measured on macOS 15: ``data:`` pages load, ``http(s)`` hang
#: forever). ``--use-mock-keychain`` keeps the key in memory; ``--password-store=basic``
#: is the same guard for a Linux desktop keyring (GNOME Keyring / KWallet unlock
#: prompt). The profile is Kiro's hidden ``browser-profile`` leaf, not the person's,
#: so nothing of theirs is left less protected. Playwright and the dashboard page
#: check pass the same pair for the same reason.
_CHROMIUM_PIPE_ARG = "--remote-debugging-pipe"
_CHROMIUM_PORT_ARG = "--remote-debugging-port=0"
_CHROMIUM_ARGS: tuple[str, ...] = (
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-sync",
    "--disable-background-networking",
    "--use-mock-keychain",
    "--password-store=basic",
    # No extension is loaded into this profile, yet Chromium starts the background
    # page of its own component extensions: one more process and one more
    # service-worker target per launch.
    "--disable-component-extensions-with-background-pages",
    "--window-size=1280,800",
)
#: The keystore pair above, by name, so the regression test and the spec can point at it.
_KEYSTORE_ARGS: tuple[str, ...] = ("--use-mock-keychain", "--password-store=basic")
#: Where Chromium keeps the tabs it reopens at its next start: the ``Sessions``
#: directory and the older single files. Kiro's profile has no
#: ``session.restore_on_startup`` value, so every launch would reopen the last
#: life's tabs -- pages from chats already closed -- and no one would ever close
#: them. They are removed before each launch; cookies and logins live elsewhere in
#: the profile and are kept.
_SESSION_RESTORE_DIR = ("Default", "Sessions")
_SESSION_RESTORE_FILES: tuple[str, ...] = (
    "Current Session",
    "Current Tabs",
    "Last Session",
    "Last Tabs",
)
_HEADLESS_ARG = "--headless=new"
#: Headless only. With no screen, Chromium composites a headless tab through
#: SwiftShader WebGL in its GPU process, and a tab that never stops animating (a
#: carousel, a live-chat widget) grows that process by about 50 MB a minute, to
#: gigabytes over hours, and keeps it past the tab. Without GPU compositing the
#: frames are drawn in software, which screenshots and the live view read the same.
_DISABLE_GPU_ARG = "--disable-gpu"
#: Where Kiro's Chromium sends a hostname the operator listed as a local preview
#: origin (``dashboard.browser_local_origins``): such a name may resolve nowhere on
#: this computer (it is mapped only in another machine's hosts file), so the browser
#: is told the answer instead of asking DNS.
LOOPBACK_MAP_ADDRESS = "127.0.0.1"
#: Only as root: Chromium refuses to start sandboxed as uid 0 (a container), and a
#: sandbox-less Chromium for anyone else would be a widening for no reason.
_NO_SANDBOX_ARG = "--no-sandbox"
_ROOT_UID = 0

#: Chrome writes this file in the user-data directory when its debugging port is on.
DEVTOOLS_PORT_FILE = "DevToolsActivePort"
_LOOPBACK = "127.0.0.1"
#: How long the loopback probe of a ``DevToolsActivePort`` port may take.
_PORT_PROBE_SECS = 0.5

#: The POSIX launcher for Kiro's Chromium: ``/bin/sh`` moves the two pipe ends the
#: gateway passed (``$1`` read end, ``$2`` write end) onto fds 3 and 4, then ``exec``s
#: Chromium in its place. Every token is a constant here or a number the gateway chose.
#: The ends are reopened by path (``/dev/fd/N``) rather than duplicated with
#: ``3<&N``: dash, ``/bin/sh`` on Debian and Ubuntu, reads only a single-digit fd in
#: a redirection, and a gateway's pipe ends are usually 10 or above.
_SH = "/bin/sh"
_SH_REMAP = 'exec 3</dev/fd/"$1" 4>/dev/fd/"$2"; shift 2; exec "$@"'
#: The first fd a pipe end may occupy before the remap, so ``exec 3<... 4>...`` never
#: reads a descriptor it has just overwritten.
_FIRST_SAFE_FD = 5


#: The status detail while a Redownload replaces Kiro's Chromium.
CHROMIUM_REPLACING_DETAIL = "Kiro's Chromium is being redownloaded; try again when it finishes"
#: The status detail while an install job rebuilds the harness venv in place.
HARNESS_REINSTALLING_DETAIL = "Browser Harness is being reinstalled; try again when it finishes"
#: The status detail once the daemon's link to the relay is gone (a keepalive timeout).
DAEMON_LINK_LOST_DETAIL = "the Browser Harness daemon lost its connection; the next op restarts it"


class HarnessNotInstalled(RuntimeError):
    """``ensure()`` was called before Settings -> Browser installed the engine."""


class BrowserUnavailable(RuntimeError):
    """No browser can be reached: the detail says what the person has to do."""


class HelperError(RuntimeError):
    """The helper raised in the worker; the message is Harness's own."""


class BrowserRestarted(RuntimeError):
    """The browser was restarted since the op bound: its context is gone with it."""


@dataclass
class HarnessHandle:
    """What ``ensure()`` hands back: the live pieces, for the stream and tool lanes."""

    choice: discover.BrowserChoice
    relay: CdpRelay
    daemon: asyncio.subprocess.Process | None
    worker: asyncio.subprocess.Process | None
    browser: asyncio.subprocess.Process | None
    started_at: float = field(default_factory=time.monotonic)
    #: One helper worker per chat window, by daemon owner (``windows.owner_for``).
    workers: dict[str, asyncio.subprocess.Process] = field(default_factory=dict)
    #: The relay's last daemon websocket closed; with none open again, the session is dead.
    daemon_link_lost: bool = False
    #: When a helper call through this handle last succeeded (monotonic).
    last_ok_at: float | None = None
    #: The hostnames this browser maps to :data:`LOOPBACK_MAP_ADDRESS` itself; empty
    #: for the person's own Chrome or Edge, which Kiro launches with no flags.
    loopback_names: frozenset[str] = frozenset()


class HarnessSupervisor:
    """Browser, relay and daemon for one gateway. See the module docstring."""

    def __init__(
        self,
        home: Path,
        *,
        config_reader: Callable[[], Mapping[str, Any]] | None = None,
        base_env: Mapping[str, str] | None = None,
        credential_provider: Callable[[], Any] | None = None,
    ) -> None:
        self.home = Path(home)
        self._home_resolved: Path | None = None
        self._config_reader = config_reader or _default_config_reader
        self._base_env = base_env
        self._credential_provider = credential_provider or _default_credential_provider
        self._credentials = credentials.CredentialStatus()
        #: The relay the last apply wrote through; its outcome is shown only while
        #: that browser is still the connected one.
        self._credentials_relay: CdpRelay | None = None
        #: The provider cookies the gateway set in the browser behind that relay.
        self._placed = credentials.PlacedCookies()
        #: The sign-in guard on the browser behind that relay (``sign_in_guard``).
        self._guard: sign_in_guard.SignInGuard | None = None
        #: The provider's ``fingerprint()`` and the settings at the last apply; a
        #: navigation re-pulls when either differs.
        self._applied_key: tuple[str | None, credentials.CredentialSettings] | None = None
        self._handle: HarnessHandle | None = None
        #: A handle whose teardown was cut before its last stop. It is never the
        #: live handle again: the next teardown finishes stopping it.
        self._cut_handle: HarnessHandle | None = None
        self._connection = DISCONNECTED
        self._detail = ""
        self._choice: discover.BrowserChoice | None = None
        self._ensure_lock = LoopBoundLock()
        self._starts_running = 0
        self._call_lock = LoopBoundLock()
        #: One lock per chat window's worker, by daemon owner; ``_call_lock`` is the
        #: gateway's own worker's.
        self._owner_locks: dict[str, RetiringLock] = {}
        self._ensure_task: asyncio.Task[HarnessHandle] | None = None
        #: The newest stderr bytes of the Kiro's Chromium launched last (POSIX),
        #: and its oldest, which hold the cause when the browser dies after a dump
        #: longer than the tail buffer (:func:`chromium_stderr.keep_ends`).
        self._chromium_stderr = bytearray()
        self._chromium_stderr_head = bytearray()
        #: The stop a ``capabilities.browse`` deny started (:meth:`stop_soon`).
        self._stop_task: asyncio.Task[None] | None = None
        #: Set while a Redownload replaces Kiro's Chromium (:meth:`stop_for_chromium_replace`):
        #: a start that would launch it is refused instead of running from files the
        #: swap is about to move.
        self.replacing_chromium = False
        #: Set while an install job installs the harness: ``python -m venv --clear``
        #: empties the venv in place, so a start then would spawn a missing
        #: interpreter. The job's owner sets it back to ``False`` when the job ends.
        self.installing_harness = False
        #: The person's browsers the last start, under ``auto``, found not accepting
        #: debugging connections, so it moved on to the next one in the order.
        #: ``_choose`` skips them, for status too while no browser is held; each
        #: start clears the set before it checks the person's browsers again.
        self._auto_refused: frozenset[discover.BrowserKind] = frozenset()
        self._request_ids = itertools.count(1)
        #: A helper round trip; tests shorten it.
        self.call_timeout = CALL_TIMEOUT_SECS

    # ── paths ──

    @property
    def ipc_dir(self) -> Path:
        return self.home / IPC_LEAF

    @property
    def profile_dir(self) -> Path:
        return self.home / PROFILE_LEAF

    def runtime_dir(self) -> Path:
        """Where the daemon's socket lives: ``run/`` inside the hidden IPC leaf.

        Raises :class:`BrowserUnavailable` on POSIX when the socket path would exceed
        the ``sun_path`` limit (see :data:`_MAX_SOCKET_PATH`): a relocated socket
        would sit outside every sandbox mask, so the control is refused, not skipped.
        """
        preferred = self.ipc_dir / "run"
        if platform_compat.IS_WINDOWS:
            return preferred
        # Measured on the RESOLVED path: Harness binds ``Path(BH_RUNTIME_DIR).resolve()``
        # (``_ipc.py``), so a short symlinked home whose real path is deep would pass
        # a check on the spelling and fail at bind with a message that names the
        # wrong cause. Resolved once; the home does not move under a running gateway.
        resolved = self._resolved_home()
        real = resolved / IPC_LEAF / "run" / _SOCK_FILE
        length = len(str(real).encode())
        if length <= _MAX_SOCKET_PATH:
            return preferred
        raise BrowserUnavailable(
            f"the data home is too deep for the browser daemon's socket "
            f"({length} bytes, limit {_MAX_SOCKET_PATH}): {real}"
        )

    def _resolved_home(self) -> Path:
        if self._home_resolved is None:
            try:
                self._home_resolved = self.home.resolve()
            except OSError:
                self._home_resolved = self.home
        return self._home_resolved

    def _runtime_dir_or_none(self) -> Path | None:
        try:
            return self.runtime_dir()
        except BrowserUnavailable:
            return None

    @property
    def relay(self) -> CdpRelay | None:
        return self._handle.relay if self._handle is not None else None

    # ── status ──

    def status(self) -> dict[str, Any]:
        """The Settings/live-card shape: install, browser, connection, detail."""
        state = install.install_state(self.home)
        choice = self._choice if self.holds_browser else None
        if choice is None:
            choice = self._choose(state)
        return {
            "installed": state.installed,
            "version": state.version if state.installed else None,
            "wanted_version": HARNESS_VERSION,
            "browser": choice.as_dict() if choice is not None else None,
            "connection": self._connection,
            "detail": self._detail,
            "agent_tabs": len(self.relay.agent_targets()) if self.relay else 0,
            "chromium": state.chromium.as_dict(),
            "credentials": self._credentials_snapshot(),
        }

    def _credentials_snapshot(self) -> dict[str, Any]:
        """Who supplies credentials NOW, plus the live browser's last apply. No value.

        ``provider``, ``enabled`` and ``domains`` are read from the live config on
        every call, so Settings shows a switch flipped while no browser runs. The
        apply's outcome (``state``, count) is kept only while the browser it filled
        is still connected and the settings are the ones it applied; otherwise
        ``state`` says what comes next.
        """
        provider = self._provider()
        name = credentials.provider_name(provider)
        settings = self._credential_settings(provider)
        # The browser the last apply filled is still up: the connected handle's,
        # or a start still in flight (no handle yet) whose relay is open.
        relay, handle = self._credentials_relay, self._handle
        live = (
            relay is not None
            and not relay.closed
            and (handle is None or handle.relay is relay)
            and self._applied_key is not None
            and self._applied_key[1] == settings
        )
        snap = (self._credentials if live else credentials.CredentialStatus()).as_dict()
        snap.update(provider=name, enabled=settings.enabled, domains=list(settings.domains))
        if not live and name is not None:
            if settings.enabled:
                snap["state"] = credentials.STATE_PENDING
            else:
                snap["state"], snap["reason"] = credentials.STATE_DISABLED, "disabled"
        return snap

    def _credential_settings(self, provider: Any) -> credentials.CredentialSettings:
        """``browser.credentials`` from the live config, with the edition's defaults."""
        try:
            section = self._config_reader().get("credentials")
        except Exception:  # noqa: BLE001 - an unreadable config means the defaults
            section = None
        return credentials.effective_settings(section, provider)

    def _provider(self) -> Any:
        from kiro_crew.platform.context import PlatformCompositionError

        try:
            return self._credential_provider()
        except PlatformCompositionError:
            raise
        except Exception:  # noqa: BLE001 - a broken seam reads as no provider
            logger.warning("browser credentials: provider lookup failed; none used")
            return None

    @property
    def connected(self) -> bool:
        handle = self._handle
        return (
            handle is not None
            and not handle.relay.closed
            and not (handle.daemon_link_lost and handle.relay.client_count == 0)
            and _alive(handle.daemon)
        )

    @property
    def holds_browser(self) -> bool:
        """Anything is up or coming up: a handle (even one whose daemon died, or one
        a cut stop left half-stopped) or a start, a helper call's direct one included.

        What a policy stop asks, rather than :attr:`connected`: a browser whose daemon
        exited still runs its pages, and a start parked on Chrome's Allow sheet would
        finish once Allow is clicked.
        """
        task = self._ensure_task
        return (
            self._handle is not None
            or self._cut_handle is not None
            or (task is not None and not task.done())
            or self._starts_running > 0
        )

    # ── lifecycle ──

    async def ensure(self) -> HarnessHandle:
        """Bring browser, relay and daemon up (or return the live handle).

        Serialised: a second caller waits for the first instead of launching a
        second browser. Raises :class:`HarnessNotInstalled` or
        :class:`BrowserUnavailable`; waits without deadline on the Allow sheet.
        """
        async with self._ensure_lock:
            live = self._handle if self.connected else None
            old = await desktop_session.outgrown(self, live)
            # ``connected`` again after the await: the browser can close during it.
            if live and not old and self.connected:
                if live.daemon_link_lost:  # the daemon connected again
                    live.daemon_link_lost = False
                    self._set(CONNECTED, "")
                return live
            await self._teardown()
            self._starts_running += 1
            try:
                return await self._start()
            finally:
                self._starts_running -= 1

    def ensure_in_background(self) -> asyncio.Task[HarnessHandle]:
        """Start ``ensure()`` as a task the caller does not wait for (the HTTP routes)."""
        task = self._ensure_task
        if task is not None and not task.done():
            return task
        task = asyncio.create_task(self.ensure(), name="browser-harness-ensure")
        self._ensure_task = task
        task.add_done_callback(_log_ensure_outcome)
        return task

    async def stop(self) -> None:
        """Close the agent's tabs, stop daemon, worker, relay and Kiro's Chromium."""
        task = self._ensure_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - stopping anyway
                pass
        async with self._ensure_lock:
            await self._teardown()
        self._set(DISCONNECTED, "")

    @property
    def loopback_names(self) -> frozenset[str]:
        """The hostnames the running browser maps to loopback itself; empty with none up."""
        return self.loopback_binding()[1]

    def loopback_binding(self) -> tuple[CdpRelay | None, frozenset[str]]:
        """The running browser's relay and the hostnames it maps, read together.

        An op that judges a URL by these names pins its helpers to that relay
        (``browser_ops.build_context``), so a restart onto another set refuses it.
        """
        handle = self._handle
        return (handle.relay, handle.loopback_names) if handle is not None else (None, frozenset())

    @property
    def kiro_chromium_starting(self) -> bool:
        """A start of Kiro's Chromium holds the ensure lock, from ``ensure()`` itself too.

        :attr:`runs_kiro_chromium` sees only a background start; one a helper call runs
        directly (``call`` -> ``ensure``) reads the listed hostnames inside it, so a
        list edit while it runs must still restart the browser it starts.
        """
        choice = self._choice
        return (
            self._handle is None
            and self._ensure_lock.locked()
            and (choice is None or choice.kind == "kiro_chromium")
        )

    @property
    def runs_kiro_chromium(self) -> bool:
        """Kiro's own Chromium is up, or a start that chose it is under way."""
        handle = self._handle
        if handle is not None:
            return handle.choice.kind == "kiro_chromium"
        task = self._ensure_task
        choice = self._choice
        return (
            task is not None
            and not task.done()
            and (choice is None or choice.kind == "kiro_chromium")
        )

    async def stop_for_chromium_replace(self) -> None:
        """Before a Redownload: refuse new starts of Kiro's Chromium, stop a running one.

        The caller sets :attr:`replacing_chromium` back to ``False`` when the install
        ends. A chat whose op was cut short reads why in the status detail.
        """
        self.replacing_chromium = True
        if self.runs_kiro_chromium:
            await self.stop()
            self._set(DISCONNECTED, CHROMIUM_REPLACING_DETAIL)

    async def stop_for_harness_rebuild(self) -> None:
        """Before the install clears the venv: refuse new starts, end the browser session.

        Its daemon and worker run from the venv's interpreter; :meth:`stop` also
        reclaims a daemon a previous gateway left. The caller sets
        :attr:`installing_harness` back to ``False`` when the install ends.
        """
        self.installing_harness = True
        await self.stop()
        # A call still starting a worker from the venv stops it before letting go,
        # on the gateway's own worker and on every chat window's.
        for lock in (self._call_lock, *list(self._owner_locks.values())):
            async with lock:
                pass

    def stop_soon(self) -> asyncio.Task[None]:
        """Start :meth:`stop` once, or return the one already running.

        For the policy stops (``browser_harness.governance``): every refused route and
        helper asks for one, and a second ``stop()`` cancelling the start a first one
        is still tearing down would interrupt that cleanup and leak the browser.
        """
        task = self._stop_task
        if task is None or task.done():
            task = asyncio.create_task(self.stop(), name="browser-harness-policy-stop")
            self._stop_task = task
        return task

    async def test(self, wait_secs: float) -> dict[str, Any]:
        """``ensure()`` with a bounded wait, then the status; the Allow sheet outlasts it."""
        task = self.ensure_in_background()
        try:
            await asyncio.wait_for(asyncio.shield(task), wait_secs)
        except asyncio.TimeoutError:
            pass
        except asyncio.CancelledError:
            # The start was stopped by someone else (Disconnect, a policy stop): report
            # the status. A cancel of THIS call leaves the shielded start running.
            if not task.cancelled():
                raise
        except Exception:  # noqa: BLE001 - the failure is in status()["detail"]
            pass
        # status() reads the config: off the loop.
        report = await asyncio.to_thread(self.status)
        if self.connected:
            try:
                tabs = await self.call("list_tabs", include_chrome=False)
                report["tabs"] = len(tabs) if isinstance(tabs, list) else None
            except Exception as exc:  # noqa: BLE001 - reported, not raised
                report["tabs"] = None
                report["detail"] = str(exc)
        return report

    # ── helpers ──

    async def call(
        self, helper: str, *, relay: CdpRelay | None = None, owner: str = "", **kwargs: Any
    ) -> Any:
        """Run ONE allowlisted Harness helper through a worker; return its result.

        *owner* names a chat window (``windows.owner_for``): the helper runs on that
        window's own worker, started with ``BH_OWNER`` set to it, so it acts on that
        window's current tab, and calls of different windows run at the same time.
        ``""`` is the gateway's own worker (status reads, tab lists). Calls on one
        worker run one at a time.

        Every request carries its own id and the reply is matched to it; a reply the
        worker writes after its request was cancelled or timed out is never read as
        the answer to a later call, because the worker is stopped on either and the
        next call starts a fresh one.

        *relay* pins the call to the browser an isolated op bound on: ``ensure()``
        restarts a dead daemon onto a fresh relay that has none of the chat's
        contexts, and a helper run there would open or drive a tab in the shared
        default context with isolation on, so the call raises
        :class:`BrowserRestarted` instead.
        """
        accepted = HELPERS.get(helper)
        if accepted is None:
            raise HelperError(f"helper not allowed: {helper}")
        unknown = sorted(set(kwargs) - set(accepted))
        if unknown:
            raise HelperError(f"{helper}: unexpected arguments {unknown}")
        # Every helper an op or a reflex loop runs passes here, so a deny that lands
        # mid-op stops it at its next step, and the running browser with it.
        if await browse_governance.browse_denied_async(browse_governance.HOST_KEY, audit=False):
            await asyncio.shield(self.stop_soon())
            raise browse_governance.BrowsingDenied()
        handle = await self.ensure()
        if relay is not None and handle.relay is not relay:
            raise BrowserRestarted("the browser restarted during the op; its context is gone")
        lock = self._call_lock if not owner else lock_for(self._owner_locks, owner)
        async with lock:
            # A stop or restart retires the handle without this lock; its call ends here.
            if self._handle is not handle:
                raise BrowserRestarted("the browser stopped or restarted before the call ran")
            worker = handle.workers.get(owner) if owner else handle.worker
            if not _alive(worker):
                worker = await (
                    self._start_worker(handle, owner) if owner else self._start_worker(handle)
                )
                if self._handle is not handle:
                    await _stop_unowned(worker)
                    raise BrowserRestarted("the browser stopped or restarted as the call began")
                if owner:
                    handle.workers[owner] = worker
                else:
                    handle.worker = worker
            assert worker is not None
            call = next(self._request_ids)
            request = {"id": call, "helper": helper, "kwargs": kwargs}
            try:
                reply = await _worker_request(worker, request, self.call_timeout)
            except asyncio.CancelledError:
                await self._discard_worker(handle, owner)
                handle.relay.end_call(call)
                raise
            if reply.get("fatal"):
                await self._discard_worker(handle, owner)
                handle.relay.end_call(call)
        if not reply.get("ok"):
            raise HelperError(str(reply.get("error") or "helper failed"))
        handle.last_ok_at = time.monotonic()
        return reply.get("result")

    async def _discard_worker(self, handle: HarnessHandle, owner: str = "") -> None:
        """Stop a worker whose reply stream cannot be trusted (it owes a reply nobody wants)."""
        if owner:
            worker = handle.workers.pop(owner, None)
        else:
            worker, handle.worker = handle.worker, None
        await _stop_process(worker)

    def owner_call(self, owner: str) -> Callable[..., Any]:
        """:meth:`call` bound to the chat window *owner* (``windows.owner_for``)."""
        return functools.partial(self.call, owner=owner)

    async def release_owner(self, owner: str) -> None:
        """Stop the worker of the chat window *owner*, once its window closed.

        Waits for the call it may be running. Nothing for an owner with no worker.
        """
        handle = self._handle
        if not owner:
            return
        # Its lock leaves ``_owner_locks`` once this and any call queued on it end.
        async with lock_for(self._owner_locks, owner):
            if handle is not None:
                await self._discard_worker(handle, owner)

    # ── internals ──

    def forget_failed_try(self) -> None:
        """Drop the last try's failure: an install that just finished answers it.

        The same for the text that a Redownload left on the browser it stopped. A live
        connection, a start in progress and a stop in progress keep their state.
        """
        if self._connection == ERROR or self._detail == CHROMIUM_REPLACING_DETAIL:
            self._set(DISCONNECTED, "")

    def _set(self, connection: str, detail: str) -> None:
        self._connection = connection
        self._detail = detail

    def _choose(self, state: install.InstallState) -> discover.BrowserChoice | None:
        """The browser a start would use now.

        Under ``auto``, a browser the last start found not accepting debugging
        connections (:meth:`_auto_falls_back`) is skipped: Edge on Windows, then
        Kiro's Chromium.
        """
        try:
            cfg = self._config_reader()
        except Exception:  # noqa: BLE001 - a config read failure means defaults
            cfg = {}
        try:
            choice = discover.choose_browser(
                cfg,
                kiro_chromium=state.chromium.executable,
                kiro_profile=self.profile_dir,
                refused=self._auto_refused,
            )
        except Exception:  # noqa: BLE001 - a probe failure is "unknown", not a crash
            logger.debug("browser discovery failed", exc_info=True)
            return None
        # The headless shell has no window: a windowed pin on a display host still
        # runs headless, and status, the live card and the startup warm must say so.
        if (
            choice.kind == "kiro_chromium"
            and state.chromium.build == install.chromium.BUILD_HEADLESS_SHELL
        ):
            return dataclasses.replace(choice, headless=True)
        return choice

    async def _start(self) -> HarnessHandle:
        # Nothing is launched, and no credential is pulled, under a deny.
        if await browse_governance.browse_denied_async(browse_governance.HOST_KEY):
            self._set(DISCONNECTED, browse_governance.DENIED_TEXT)
            raise browse_governance.BrowsingDenied()
        if self.installing_harness:
            self._set(DISCONNECTED, HARNESS_REINSTALLING_DETAIL)
            raise HarnessNotInstalled(self._detail)
        # Disk reads and the discovery probes (stat, plist, which) run off the loop:
        # ``ensure()`` is awaited from HTTP handlers on the gateway's one loop.
        state = await asyncio.to_thread(install.install_state, self.home)
        if not state.installed or state.python is None:
            self._set(DISCONNECTED, "Browser Harness is not installed")
            raise HarnessNotInstalled(self._detail)
        try:
            await asyncio.to_thread(self.runtime_dir)  # resolves the home once (lstat chain)
        except BrowserUnavailable as exc:
            self._set(ERROR, str(exc))
            raise
        # The person's own browser is checked again at every start, so turning its
        # remote debugging on takes effect at the next one.
        self._auto_refused = frozenset()
        choice = await asyncio.to_thread(self._choose, state)
        while (
            choice is not None
            and choice.kind != "kiro_chromium"
            and choice.kind not in self._auto_refused
            and await self._auto_falls_back(choice)
        ):
            self._auto_refused = self._auto_refused | {choice.kind}
            choice = await asyncio.to_thread(self._choose, state)
        if choice is None:
            self._set(ERROR, "could not pick a browser")
            raise BrowserUnavailable(self._detail)
        if choice.kind == "kiro_chromium" and self.replacing_chromium:
            self._set(DISCONNECTED, CHROMIUM_REPLACING_DETAIL)
            raise BrowserUnavailable(self._detail)
        self._choice = choice
        browser_proc: asyncio.subprocess.Process | None = None
        daemon: asyncio.subprocess.Process | None = None
        relay = CdpRelay()
        try:
            upstream: str | Upstream
            names: frozenset[str] = frozenset()
            if choice.kind == "kiro_chromium":
                names = await _unresolved(await asyncio.to_thread(_listed_loopback_names))
                browser_proc, upstream = await self._launch_chromium(choice, state, names)
                self._set(DISCONNECTED, "connecting to Kiro's Chromium")
            else:
                upstream = await self._user_browser_ws_url(choice)
                self._set(WAITING_ALLOW, "click Allow in the browser's remote debugging prompt")
            relay_url = await relay.start(upstream)
            relay.on_upstream_closed = self._on_upstream_closed
            relay.on_clients_gone = functools.partial(self._on_daemon_link_lost, relay)
            # Again after the Allow wait, which has no deadline: a deny that landed
            # meanwhile must not finish the start.
            if await browse_governance.browse_denied_async(browse_governance.HOST_KEY):
                raise browse_governance.BrowsingDenied()
            # Before the daemon: no agent op can reach the browser until this returns.
            async with chromium_stderr.naming_exit(browser_proc, self._chromium_exit_detail):
                await local_network.grant_if_on(relay, choice.kind, self._config_reader, "")
                await self._apply_credentials(relay, choice, "start")
            daemon = await self._start_daemon(state.python, relay_url, browser_proc)
            handle = HarnessHandle(choice, relay, daemon, None, browser_proc, loopback_names=names)
            handle.worker = await self._start_worker(handle)
        except asyncio.CancelledError:
            # The daemon too: started before the worker, it would otherwise outlive a
            # cancelled ensure(), holding the hidden socket until a later start reaps it.
            await self._abandon_start(relay, browser_proc, daemon)
            self._set(DISCONNECTED, "")
            raise
        except browse_governance.BrowsingDenied:
            await self._abandon_start(relay, browser_proc, daemon)
            self._set(DISCONNECTED, browse_governance.DENIED_TEXT)
            raise
        except Exception as exc:
            await self._abandon_start(relay, browser_proc, daemon)
            self._set(ERROR, str(exc))
            raise
        self._handle = handle
        self._set(CONNECTED, "")
        return handle

    async def _credential_key(
        self, provider: Any
    ) -> tuple[str | None, credentials.CredentialSettings]:
        """What an apply depends on: the provider's ``fingerprint()`` and the settings."""
        settings = await asyncio.to_thread(self._credential_settings, provider)
        return await credentials.provider_fingerprint(provider), settings

    async def _apply_credentials(
        self, relay: CdpRelay, choice: discover.BrowserChoice, reason: str
    ) -> None:
        """Fill the browser behind *relay* from the edition provider."""
        target = credentials.Target(kind=choice.kind, headless=choice.headless, reason=reason)
        provider = self._provider()
        # Read BEFORE the cookies, so a source that changes during the pull is seen
        # as changed at the next navigation rather than missed.
        key = await self._credential_key(provider)
        if relay is not self._credentials_relay:  # a new browser holds none of them
            self._placed = credentials.PlacedCookies()
        # One pull for the default context and every open per-chat context but a read-only
        # app's (``session_contexts.prepare_bare``), under one ``NAV_REFRESH_BUDGET_SECS``.
        bare = getattr(relay, "bare_contexts", ())
        contexts = ("", *(c for c in relay.session_context_ids() if c not in bare))
        self._placed.retain(contexts)
        self._credentials = await credentials.apply(
            relay,
            provider=provider,
            target=target,
            settings=key[1],
            contexts=contexts,
            placed=self._placed,
        )
        self._credentials_relay = relay
        # Held before any await, so a cut run leaves the guard reachable to the next.
        self._guard = sign_in_guard.prepare(
            self._guard,
            relay,
            provider,
            key[1],
            choice,
            self._credential_settings,
            self.refresh_credentials_if_source_changed,
        )
        _audit_injection(self._credentials, reason)
        if self._guard is not None and not await sign_in_guard.converge(self._guard):
            if reason == "start":
                # No op may run on a browser whose sign-in interception is not on:
                # the start fails and its own cleanup stops the browser.
                raise BrowserUnavailable("could not turn on the browser's sign-in interception")
            return  # not all of it landed: not applied; the guard is unsettled, so the
            # next navigation retries
        self._applied_key = key

    def active_sign_in_guard(self) -> sign_in_guard.SignInGuard | None:
        """The live browser's guard while it intercepts, else ``None``."""
        return sign_in_guard.live(self._guard, self._handle and self._handle.relay)

    async def seed_context(self, relay: CdpRelay, browser_context_id: str) -> None:
        """Fill one chat's new browser context from the edition provider.

        The same cookies and settings the default context got, so a chat isolated by
        ``browser.isolation`` still starts signed in where the edition signs it in.
        Bare contexts receive only the configured local-network permission.
        Never raises for a provider failure.
        """
        handle = self._handle
        if handle is None or handle.relay is not relay:
            logger.debug(
                "browser: context %s is not on the connected browser; not seeded",
                browser_context_id,
            )
            return
        choice = handle.choice
        await local_network.grant_if_on(relay, choice.kind, self._config_reader, browser_context_id)
        if browser_context_id in getattr(relay, "bare_contexts", ()):
            return
        target = credentials.Target(kind=choice.kind, headless=choice.headless, reason="context")
        provider = self._provider()
        try:
            status = await asyncio.wait_for(
                self._seed(relay, provider, target, browser_context_id), NAV_REFRESH_BUDGET_SECS
            )
        except asyncio.TimeoutError:
            logger.warning(
                "browser: seeding context %s timed out; it starts signed out",
                browser_context_id,
            )
            return
        _audit_injection(status, "context")

    async def _seed(
        self, relay: CdpRelay, provider: Any, target: credentials.Target, browser_context_id: str
    ) -> credentials.CredentialStatus:
        settings = await asyncio.to_thread(self._credential_settings, provider)
        return await credentials.apply(
            relay,
            provider=provider,
            target=target,
            settings=settings,
            contexts=(browser_context_id,),
            placed=self._placed if relay is self._credentials_relay else None,
        )

    async def refresh_credentials_if_source_changed(self) -> bool:
        """Before an agent navigation, and when the sign-in guard lets a bounce go on
        to the sign-in host or sees a main-frame 401: re-pull when the source or the
        settings moved, or a cookie the gateway set has reached its ``expires``.

        Cheap when nothing changed (one bounded ``fingerprint()`` call and a config
        read; nothing at all without a provider). The re-pull is bounded by
        :data:`NAV_REFRESH_BUDGET_SECS`, so a slow provider cannot hold the
        navigation: past the bound it goes ahead with what the browser holds, the
        status says ``refresh_timeout``, and the old key is kept so the next
        navigation tries again. A start in flight is not waited on past
        :data:`CREDENTIAL_LOCK_WAIT_SECS`. Returns whether it re-applied. Never
        raises for a provider failure.
        """
        handle = self._handle
        if handle is None or handle.choice.kind != "kiro_chromium":
            return False
        # A guard whose interception did not all land is owed a run, applied key or not.
        unsettled = self._guard is not None and not self._guard.settled
        if self._applied_key is None and not unsettled:
            return False
        provider = self._provider()
        if credentials.provider_name(provider) is None:
            return False
        fingerprint, settings = await self._credential_key(provider)
        # A ``None`` fingerprint means "cannot tell" (a slow stat): not a change.
        expiry = self._placed.next_expiry()
        due = expiry is not None and expiry <= time.time()
        applied = self._applied_key
        if (
            not due
            and not unsettled
            and applied
            and (fingerprint or applied[0], settings) == applied
        ):
            return False
        if not await self._acquire_briefly():
            return False
        try:
            handle = self._handle
            if handle is None or not self.connected or handle.choice.kind != "kiro_chromium":
                return False
            try:
                # The key is recorded only once the apply finished, so a timeout or
                # a cancellation leaves the old one and the next navigation retries.
                await asyncio.wait_for(
                    self._apply_credentials(handle.relay, handle.choice, "source_changed"),
                    NAV_REFRESH_BUDGET_SECS,
                )
            except asyncio.TimeoutError:
                self._credentials.reason = "refresh_timeout"
                logger.warning("browser credentials: re-pull before navigation timed out")
                return False
            return True
        finally:
            self._ensure_lock.release()

    async def _acquire_briefly(self) -> bool:
        """Take the ensure lock within :data:`CREDENTIAL_LOCK_WAIT_SECS`, or report it busy."""
        try:
            await asyncio.wait_for(self._ensure_lock.acquire(), CREDENTIAL_LOCK_WAIT_SECS)
        except asyncio.TimeoutError:
            return False
        return True

    async def _abandon_start(
        self,
        relay: CdpRelay,
        browser_proc: asyncio.subprocess.Process | None,
        daemon: asyncio.subprocess.Process | None,
    ) -> None:
        """Undo a ``_start`` that did not reach a handle: nothing it spawned survives."""
        await relay.close()
        await _stop_process(daemon)
        await _stop_browser(browser_proc, self.profile_dir)

    async def _teardown(self) -> None:
        # Never both: a start runs only after a teardown that finished.
        retry = self._handle is None and self._cut_handle is not None
        handle = self._handle if self._handle is not None else self._cut_handle
        self._handle = self._cut_handle = None
        if handle is None:
            await self._shutdown_stray_daemon()
            return
        # A retry skips the tab close the cut teardown already began: a stall
        # there is what can cut a teardown, and it would cut this one too.
        await self._stop_handle(handle, close_tabs=not retry)

    async def _stop_handle(self, handle: HarnessHandle, *, close_tabs: bool) -> None:
        # The provider cookies this browser holds, read before the deletes forget them.
        placed = self._placed.keys() if handle.relay is self._credentials_relay else []
        try:
            guard = await sign_in_guard.halt(self._guard, handle.relay)  # no sign lands after
            placed += guard.placed.keys() if guard is not None else []
            if close_tabs and not handle.relay.closed:
                if handle.relay is self._credentials_relay:
                    # Chromium can keep session cookies in the profile on disk; the
                    # ones the gateway set go before it stops.
                    try:
                        for held in (self._placed, *([guard.placed] if guard else [])):
                            await asyncio.wait_for(held.delete_all(handle.relay), _TAB_CLOSE_SECS)
                    except (RelayClosed, Exception):  # noqa: BLE001 - best effort at teardown
                        pass
                try:
                    await asyncio.wait_for(handle.relay.close_agent_targets(), _TAB_CLOSE_SECS)
                except (RelayClosed, Exception):  # noqa: BLE001 - best effort at teardown
                    pass
            await self._ipc_shutdown()
            await _stop_process(handle.worker)
            for owner in list(handle.workers):
                await _stop_process(handle.workers.pop(owner, None))
            await _stop_process(handle.daemon)
            await handle.relay.close()
            await _stop_browser(handle.browser, self.profile_dir)
            if placed and handle.choice.kind == "kiro_chromium":
                # A delete Chromium had not committed is lost at its exit.
                await asyncio.to_thread(credentials.purge_from_profile, self.profile_dir, placed)
        except BaseException:
            # Cut before its last stop: the next teardown (the gateway's exit
            # path, the next stop or ensure) stops the children this one never
            # got to, and skips the ones already stopped.
            self._cut_handle = handle
            raise

    async def _on_upstream_closed(self) -> None:
        if self._connection == CONNECTED:
            self._set(DISCONNECTED, "the browser closed the connection")

    async def _on_daemon_link_lost(self, relay: CdpRelay, code: int | None, reason: str) -> None:
        """The relay's last client left: ``ensure()`` starts a fresh session at the next op.

        One WARNING when the link is first marked lost: the client's close code and
        reason, the time since the last successful helper call and the browser's age.
        """
        handle = self._handle
        if handle is None or handle.relay is not relay:
            return
        if not handle.daemon_link_lost:
            if code is None:
                closed = "no close frame"
            else:
                closed = f"code {code} ({reason})" if reason else f"code {code}"
            now = time.monotonic()
            last = "none" if handle.last_ok_at is None else f"{now - handle.last_ok_at:.0f}s ago"
            logger.warning(
                "browser: the Harness daemon's CDP connection closed (%s); last successful "
                "browser call: %s; browser up %.0fs; the next browser call restarts it",
                closed,
                last,
                now - handle.started_at,
            )
        handle.daemon_link_lost = True
        if self._connection == CONNECTED:
            self._set(DISCONNECTED, DAEMON_LINK_LOST_DETAIL)

    async def _auto_falls_back(self, choice: discover.BrowserChoice) -> bool:
        """Under ``auto``: whether the person's browser *choice* cannot take a connection.

        "Automatic" promises Chrome, then Edge, then Kiro's Chromium. A Chrome whose
        remote debugging is off (no live ``DevToolsActivePort``) can never connect,
        so the start moves on to the next browser instead of failing. A hand pick of
        Chrome keeps failing with the reason: the person chose that browser.
        """
        try:
            cfg = await asyncio.to_thread(self._config_reader)
        except Exception:  # noqa: BLE001 - a config read failure means defaults
            cfg = {}
        if discover.configured_choice(cfg) != discover.CHOICE_AUTO:
            return False
        if await _user_browser_url(choice):
            return False
        logger.info(
            "browser: %s is not accepting debugging connections; trying the next browser",
            choice.kind,
        )
        return True

    async def _user_browser_ws_url(self, choice: discover.BrowserChoice) -> str:
        name = "Chrome" if choice.kind == "user_chrome" else "Edge"
        if choice.user_data_dir is None:
            raise BrowserUnavailable(f"{name} has no profile directory on this machine")
        url = await _user_browser_url(choice)
        if url is None:
            self._set(DISCONNECTED, f"turn on {name}'s remote debugging")
            raise BrowserUnavailable(
                f"{name} is not accepting debugging connections: open "
                "chrome://inspect/#remote-debugging and turn on 'Allow remote debugging', "
                "then try again"
            )
        return url

    async def _launch_chromium(
        self,
        choice: discover.BrowserChoice,
        state: install.InstallState,
        loopback_names: frozenset[str] = frozenset(),
    ) -> tuple[asyncio.subprocess.Process, str | PipeUpstream]:
        """Start Kiro's Chromium; return it and the relay's upstream: the pipe, or a URL
        from the Windows port fallback.

        Each of *loopback_names* is mapped to :data:`LOOPBACK_MAP_ADDRESS` for this
        browser's whole life (``--host-resolver-rules``); a changed list restarts it
        (``dashboard.server_runtime.config_watch``).
        """
        exe = state.chromium.executable
        if exe is None:
            if self._auto_refused:
                raise BrowserUnavailable(
                    "your browser is not accepting debugging connections, so Kiro switched "
                    "to its own Chromium, which is not downloaded yet: click Install in "
                    "Settings > Browser"
                )
            raise BrowserUnavailable("Kiro's Chromium is not downloaded: install it in Settings")
        profile = self.profile_dir
        await prepare_profile(profile)
        argv = [
            str(exe),
            *_CHROMIUM_ARGS,
            *local_network.METADATA_LAUNCH_ARGS,
            f"--user-data-dir={profile}",
        ]
        if choice.headless:
            argv.extend(
                [
                    _HEADLESS_ARG,
                    _DISABLE_GPU_ARG,
                    *user_agent.headless_launch_args(state.chromium),
                ]
            )
        if platform_compat.effective_uid() == _ROOT_UID:
            argv.append(_NO_SANDBOX_ARG)
        if loopback_names:
            argv.append(host_resolver_rules(loopback_names))
        if platform_compat.IS_WINDOWS:
            return await self._launch_chromium_windows(argv, profile)
        return await self._launch_chromium_pipe(argv)

    async def _launch_chromium_pipe(
        self, argv: list[str]
    ) -> tuple[asyncio.subprocess.Process, PipeUpstream]:
        """POSIX: ``--remote-debugging-pipe`` over two pipes; no port is ever opened.

        Its stderr goes to a third pipe the gateway drains for the browser's whole
        life (:func:`chromium_stderr.keep_ends`). The pipe is the gateway's own, not
        asyncio's: an asyncio pipe would make reaping the browser wait for every
        descendant that inherited it.
        """
        to_browser_r, to_browser_w = os.pipe()
        from_browser_r, from_browser_w = os.pipe()
        stderr_r, stderr_w = os.pipe()
        try:
            to_browser_r = fd_at_or_above(to_browser_r, _FIRST_SAFE_FD)
            from_browser_w = fd_at_or_above(from_browser_w, _FIRST_SAFE_FD)
            sh_argv = [
                _SH,
                "-c",
                _SH_REMAP,
                "kirocrew-chromium",
                str(to_browser_r),
                str(from_browser_w),
                *argv,
                _CHROMIUM_PIPE_ARG,
            ]
            env = await asyncio.to_thread(self._env)
            proc = await self._spawn(
                sh_argv,
                env=await desktop_session.launch_env(env, _HEADLESS_ARG not in argv),
                pipes=False,
                pass_fds=(to_browser_r, from_browser_w),
                stderr=stderr_w,
            )
        except BaseException:
            for fd in (to_browser_w, from_browser_r, stderr_r):
                os.close(fd)
            raise
        finally:
            # The browser holds its ends now (or never started); the gateway
            # keeps only its own.
            for fd in (to_browser_r, from_browser_w, stderr_w):
                os.close(fd)
        try:
            upstream = await pipe_upstream_from_fds(from_browser_r, to_browser_w)
        except BaseException:
            # pipe_upstream_from_fds has closed the gateway's two ends already.
            os.close(stderr_r)
            await _stop_unowned(proc)
            raise
        self._chromium_stderr_head, self._chromium_stderr = chromium_stderr.keep_ends(stderr_r)
        return proc, upstream

    async def _launch_chromium_windows(
        self, argv: list[str], profile: Path
    ) -> tuple[asyncio.subprocess.Process, str | PipeUpstream]:
        """Windows: the debugging pipe; a debugging port only where the pipe launch fails."""
        try:
            return await self._launch_chromium_io_pipes(argv, profile)
        except (OSError, BrowserUnavailable) as exc:
            logger.warning(
                "browser: Kiro's Chromium did not start on the debugging pipe, so it is "
                "started with a debugging port instead: %s",
                exc,
            )
        return await self._launch_chromium_port(argv, profile)

    async def _launch_chromium_io_pipes(
        self, argv: list[str], profile: Path
    ) -> tuple[asyncio.subprocess.Process, PipeUpstream]:
        """Windows: ``--remote-debugging-pipe`` over two inherited pipe handles; no port.

        :mod:`.chromium_io_pipes` makes the pipes and proves them; a browser that does
        not answer on them is stopped and raises :class:`BrowserUnavailable`. A port
        file an earlier port launch left goes first, so nothing reads a port this
        browser never opened.
        """
        await asyncio.to_thread((profile / DEVTOOLS_PORT_FILE).unlink, missing_ok=True)
        env = await asyncio.to_thread(self._env)

        def spawn(handles: tuple[int, int], named: str) -> Awaitable[asyncio.subprocess.Process]:
            on_pipes = [*argv, _CHROMIUM_PIPE_ARG, named]
            return self._spawn(on_pipes, env=env, pipes=False, handles=handles)

        stop = functools.partial(_stop_unowned, profile=profile)
        launched = await chromium_io_pipes.launch(spawn, stop, CHROMIUM_START_TIMEOUT_SECS)
        if launched is None:
            raise BrowserUnavailable("Kiro's Chromium did not answer on the debugging pipe")
        return launched

    async def _launch_chromium_port(
        self, argv: list[str], profile: Path
    ) -> tuple[asyncio.subprocess.Process, str]:
        """Windows fallback: a free debugging port, read back from ``DevToolsActivePort``."""
        await asyncio.to_thread((profile / DEVTOOLS_PORT_FILE).unlink, missing_ok=True)
        env = await asyncio.to_thread(self._env)
        proc = await self._spawn([*argv, _CHROMIUM_PORT_ARG], env=env, pipes=False)
        try:
            deadline = time.monotonic() + CHROMIUM_START_TIMEOUT_SECS
            while time.monotonic() < deadline:
                url = await _devtools_ws_url(profile)
                if url is not None:
                    return proc, url
                if proc.returncode is not None:
                    detail = self._chromium_exit_detail(proc.returncode)
                    raise BrowserUnavailable(await held_profile_detail(profile, detail))
                await asyncio.sleep(_POLL_SECS)
            raise BrowserUnavailable("Kiro's Chromium did not open its debugging port")
        except BaseException:
            await _stop_unowned(proc, profile)
            raise

    def _env(self) -> dict[str, str]:
        return browser_env(self._base_env if self._base_env is not None else os.environ)

    def _daemon_env(self) -> dict[str, str]:
        ipc = self.ipc_dir
        runtime = self.runtime_dir()
        for path in (ipc, ipc / "tmp", ipc / "workspace", runtime):
            platform_compat.make_owner_only_dir(path)
        env = daemon_env(self._env())
        env.update(
            {
                "BU_NAME": DAEMON_NAME,
                "BH_HOME": str(ipc),
                "BH_CONFIG_DIR": str(ipc),
                "BH_RUNTIME_DIR": str(runtime),
                "BH_TMP_DIR": str(ipc / "tmp"),
                "BH_AGENT_WORKSPACE": str(ipc / "workspace"),
                "PYTHONIOENCODING": "utf-8",
            }
        )
        return env

    async def _start_daemon(
        self,
        python: Path,
        relay_url: str,
        browser: asyncio.subprocess.Process | None = None,
    ) -> asyncio.subprocess.Process:
        """Start the daemon and wait for its ping.

        *browser* is the Kiro's Chromium this start launched, if any: a browser that
        exits meanwhile fails the start at once, with what it wrote to stderr, since
        a daemon whose browser is gone never answers.
        """
        await self._shutdown_stray_daemon()
        env = await asyncio.to_thread(self._daemon_env)
        # ``-I`` as for the worker: isolated mode keeps the working directory and
        # ``PYTHONPATH`` off ``sys.path``, so the launcher's ``browser_harness.daemon``
        # resolves to the package in the venv (installed from the lock or copied from
        # the runtime), never to a ``browser_harness/`` directory in the gateway's
        # working directory. On Linux and macOS the relay URL goes on its stdin, never
        # in its environment.
        proc: asyncio.subprocess.Process | None = None
        try:
            if platform_compat.IS_LINUX or platform_compat.IS_MACOS:
                launcher = Path(__file__).with_name("daemon_launch.py")
                # Both socket hops run off the loop, to the end: a cancel cannot lose the fd.
                made = asyncio.ensure_future(asyncio.to_thread(relay_url_stdin, relay_url))
                try:
                    url_stdin = await _to_the_end(made)
                    proc = await self._spawn_venv_python(
                        [str(python), "-I", str(launcher)], env=env, pipes=False, stdin=url_stdin
                    )
                finally:
                    if not made.cancelled() and made.exception() is None:
                        await _to_the_end(asyncio.to_thread(os.close, made.result()))
            else:
                # shortcut: Windows still reads the URL from the daemon's own
                # environment; move it to the launcher once it has had a real run.
                env[CDP_URL_ENV] = relay_url
                proc = await self._spawn_venv_python(
                    [str(python), "-I", "-m", "browser_harness.daemon"], env=env, pipes=False
                )
            deadline = time.monotonic() + DAEMON_START_TIMEOUT_SECS
            while time.monotonic() < deadline:
                if await self._ipc_ping():
                    return proc
                if browser is not None and browser.returncode is not None:
                    raise BrowserUnavailable(self._chromium_exit_detail(browser.returncode))
                if proc.returncode is not None:
                    raise BrowserUnavailable(
                        f"the Harness daemon exited with code {proc.returncode}"
                    )
                await asyncio.sleep(_POLL_SECS)
            raise BrowserUnavailable("the Harness daemon did not start in time")
        except BaseException:
            if proc is not None:
                await _stop_unowned(proc)
            raise

    def _chromium_exit_detail(self, code: int) -> str:
        """Kiro's Chromium's exit code and the redacted excerpt of its stderr
        (:func:`chromium_stderr.exit_detail`)."""
        return chromium_stderr.exit_detail(code, self._chromium_stderr_head, self._chromium_stderr)

    async def _start_worker(
        self, handle: HarnessHandle, owner: str = ""
    ) -> asyncio.subprocess.Process:
        state = await asyncio.to_thread(install.install_state, self.home)
        if state.python is None:
            raise HarnessNotInstalled("Browser Harness is not installed")
        env = await asyncio.to_thread(self._daemon_env)
        if owner:
            # A chat window's worker: the daemon holds this window's tabs for it alone.
            env["BH_OWNER"] = owner
        worker_py = Path(__file__).with_name("helper_worker.py")
        proc = await self._spawn_venv_python(
            [str(state.python), "-I", str(worker_py)], env=env, pipes=True
        )
        try:
            reply = await _worker_request(proc, {"id": 0, "ping": True}, WORKER_START_TIMEOUT_SECS)
            if not reply.get("ok"):
                raise BrowserUnavailable(
                    str(reply.get("error") or "the helper worker did not start")
                )
        except BaseException:
            await _stop_unowned(proc)
            raise
        return proc

    async def _spawn(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        pipes: bool,
        pass_fds: tuple[int, ...] = (),
        handles: tuple[int, ...] = (),
        stderr: int = subprocess.DEVNULL,
        stdin: int = subprocess.DEVNULL,
    ) -> asyncio.subprocess.Process:
        """The supervisor's one spawn: the venv's interpreter or Kiro's Chromium.

        Every argv token is a module constant, a path under the data home or the
        read-only harness prefix, or a pipe fd number or handle the gateway chose;
        nothing an agent says reaches it. Each child gets its own process group so
        :func:`_stop_process` can take the tree. *stderr* and *stdin* apply without
        *pipes*. *handles* (Windows) are inherited, and no other handle of the
        gateway's is besides the child's standard handles.
        """
        kwargs: dict[str, Any] = {"env": env, "stdin": stdin}
        if pass_fds:
            kwargs["pass_fds"] = pass_fds
        if handles:
            startupinfo = subprocess.STARTUPINFO()  # type: ignore[attr-defined,unused-ignore]
            startupinfo.lpAttributeList = {"handle_list": list(handles)}
            kwargs["startupinfo"] = startupinfo
        if pipes:
            kwargs["stdin"] = subprocess.PIPE
            kwargs["stdout"] = subprocess.PIPE
            kwargs["stderr"] = subprocess.DEVNULL
            kwargs["limit"] = WORKER_LINE_LIMIT
        else:
            kwargs["stdout"] = subprocess.DEVNULL
            kwargs["stderr"] = stderr
        if platform_compat.IS_WINDOWS:
            kwargs["creationflags"] = (
                platform_compat.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined,unused-ignore]
            )
        else:
            kwargs["start_new_session"] = True
        return await asyncio.create_subprocess_exec(*argv, **kwargs)

    async def _spawn_venv_python(
        self,
        argv: list[str],
        *,
        env: dict[str, str],
        pipes: bool,
        stdin: int = subprocess.DEVNULL,
    ) -> asyncio.subprocess.Process:
        """:meth:`_spawn` of the venv's interpreter, which a reinstall can empty in place
        between the install read and the spawn: that reads as the reinstall it is."""
        try:
            return await self._spawn(argv, env=env, pipes=pipes, stdin=stdin)
        except FileNotFoundError as exc:
            raise HarnessNotInstalled(HARNESS_REINSTALLING_DETAIL) from exc

    # ── Harness IPC (the daemon's own protocol, client side) ──

    async def _ipc_ping(self) -> bool:
        reply = await self._ipc_request({"meta": "ping"})
        return isinstance(reply, dict) and reply.get("pong") is True

    async def _ipc_shutdown(self) -> None:
        await self._ipc_request({"meta": "shutdown"})

    async def _shutdown_stray_daemon(self) -> None:
        """A daemon from a previous gateway life would make ours exit as 'already running'.

        Waits for its process, by the pid its ping reply carries, not only for its
        socket: once it stops answering it still runs its shutdown cleanup from the
        venv's interpreter, and a venv rebuild must not clear the venv under that.
        """
        runtime = self._runtime_dir_or_none()
        if runtime is None:
            return
        reply = await self._ipc_request({"meta": "ping"})
        if isinstance(reply, dict) and reply.get("pong") is True:
            pid = reply.get("pid")
            await self._ipc_shutdown()
            started = time.monotonic()
            deadline = started + _STOP_GRACE_SECS
            running = True
            while running:
                running = await self._ipc_ping() or (
                    isinstance(pid, int) and platform_compat.pid_exists(pid)
                )
                if not running or time.monotonic() >= deadline:
                    break
                await asyncio.sleep(_POLL_SECS)
            logger.log(
                logging.WARNING if running else logging.DEBUG,
                "child stop: what=browser_daemon pid=%s outcome=%s waited=%.1fs",
                pid if isinstance(pid, int) else None,
                "still_running" if running else "exited",
                time.monotonic() - started,
            )
        for name in (_SOCK_FILE, _PORT_FILE):
            try:
                (runtime / name).unlink(missing_ok=True)
            except OSError:
                pass
        await self._shutdown_legacy_daemon(runtime)

    async def _shutdown_legacy_daemon(self, runtime: Path) -> None:
        """:meth:`_shutdown_stray_daemon` for a daemon on the 0.1.13 file names."""
        request = functools.partial(self._ipc_request_at, _LEGACY_SOCK_FILE, _LEGACY_PORT_FILE)
        reply = await request({"meta": "ping"})
        if isinstance(reply, dict) and reply.get("pong") is True:
            pid = reply.get("pid")
            await request({"meta": "shutdown"})
            deadline = time.monotonic() + _STOP_GRACE_SECS
            while time.monotonic() < deadline and (
                await request({"meta": "ping"}) is not None
                or (isinstance(pid, int) and platform_compat.pid_exists(pid))
            ):
                await asyncio.sleep(_POLL_SECS)
        for name in (_LEGACY_SOCK_FILE, _LEGACY_PORT_FILE):
            try:
                (runtime / name).unlink(missing_ok=True)
            except OSError:
                pass

    async def _ipc_request(self, body: dict[str, Any]) -> Any:
        return await self._ipc_request_at(_SOCK_FILE, _PORT_FILE, body)

    async def _ipc_request_at(self, sock_file: str, port_file: str, body: dict[str, Any]) -> Any:
        runtime = self._runtime_dir_or_none()
        if runtime is None:
            return None
        try:
            if platform_compat.IS_WINDOWS:
                port_text = await asyncio.to_thread(
                    (runtime / port_file).read_text, encoding="utf-8"
                )
                port_info = json.loads(port_text)
                body = {**body, "token": port_info["token"]}
                opener = asyncio.open_connection(_LOOPBACK, int(port_info["port"]))
            else:
                opener = asyncio.open_unix_connection(str(runtime / sock_file))
            reader, writer = await asyncio.wait_for(opener, _IPC_TIMEOUT_SECS)
        except (OSError, ValueError, KeyError, asyncio.TimeoutError):
            return None
        try:
            writer.write((json.dumps(body) + "\n").encode("utf-8"))
            await writer.drain()
            line = await asyncio.wait_for(reader.readline(), _IPC_TIMEOUT_SECS)
            return json.loads(line.decode("utf-8")) if line else None
        except (OSError, ValueError, asyncio.TimeoutError):
            return None
        finally:
            writer.close()


# ── module helpers ──


#: How many domains one injection's SEL row names before it counts the rest.
_AUDIT_DOMAINS = 20


def _audit_injection(status: credentials.CredentialStatus, reason: str) -> None:
    """One SEL row per apply that set or removed a cookie: provider, counts, domains.

    With per-chat contexts the row also carries each context's landed count, so a
    chat's context the cookies missed is visible in the audit.
    """
    if not status.applied and not any(status.applied_per_context) and not status.removed:
        return
    contexts = ""
    if len(status.applied_per_context) > 1:
        contexts = " contexts=" + ",".join(str(n) for n in status.applied_per_context)
    domains = status.applied_domains
    shown = ",".join("".join(ch for ch in d if ch.isprintable()) for d in domains[:_AUDIT_DOMAINS])
    if len(domains) > _AUDIT_DOMAINS:
        shown += f",+{len(domains) - _AUDIT_DOMAINS} more"
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="gateway",
            operation="browser_harness.credentials_injected",
            outcome="applied",
            source="browser_api",
            resources=(
                f"provider={status.provider or '-'} reason={reason} cookies={status.applied} "
                f"domains={shown}{contexts}"
                + (f" removed={status.removed}" if status.removed else "")
            ),
        )
    except Exception:  # noqa: BLE001 - an audit failure never stops the browser
        logger.warning("browser credentials: SEL write failed", exc_info=True)


def _default_credential_provider() -> Any:
    """The composed edition provider (the public Default supplies nothing)."""
    from kiro_crew.platform.context import current_context

    return current_context().browser_credentials


def host_resolver_rules(names: Iterable[str]) -> str:
    """The Chromium flag that resolves each of *names* to :data:`LOOPBACK_MAP_ADDRESS`.

    The names come from ``coerce_browser_local_origins``, which admits only DNS
    letters, digits, hyphens and dots, so none can carry a ``,`` or a space that would
    start another rule.
    """
    rules = ",".join(f"MAP {name} {LOOPBACK_MAP_ADDRESS}" for name in sorted(names))
    return f"--host-resolver-rules={rules}"


def _listed_loopback_names() -> frozenset[str]:
    """The hostnames in ``dashboard.browser_local_origins``; fail-CLOSED to none."""
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.config.sections import browser_local_hostnames

    try:
        return browser_local_hostnames(KiroCrewConfig.load().dashboard.browser_local_origins)
    except Exception:  # noqa: BLE001 - an unreadable config maps no name
        return frozenset()


async def _unresolved(names: frozenset[str]) -> frozenset[str]:
    """Those of *names* that resolve nowhere on this computer: the ones to map.

    A listed name this computer already resolves keeps its own answer, so a dev
    server on ``::1`` alone stays reachable. Asked afresh, past the gate's answer
    cache, so a hosts entry added since the last check counts; a lookup that times
    out counts as none.
    shortcut: judged once per launch, so a hosts-file edit for a listed name takes
    effect at the next browser start; re-check per navigation if that proves too late.
    """
    from kiro_crew.browser_harness import host_vet, url_gate

    async def unanswered(name: str) -> bool:
        if url_gate.public_dns_name(f"http://{name}/") is None:
            return False  # no name to resolve: ``ip6-localhost``, the system answers it
        try:
            return not await asyncio.wait_for(host_vet.resolve(name), host_vet.RESOLVE_TIMEOUT_S)
        except (OSError, UnicodeError, ValueError, asyncio.TimeoutError):
            return True

    ordered = sorted(names)
    found = await asyncio.gather(*(unanswered(name) for name in ordered))
    return frozenset(name for name, none in zip(ordered, found) if none)


def _default_config_reader() -> Mapping[str, Any]:
    """The ``browser`` config section, tolerant of a build that has not shipped it."""
    from kiro_crew.config import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    section = getattr(cfg, "browser", None)
    out: dict[str, Any] = {}
    if dataclasses.is_dataclass(section) and not isinstance(section, type):
        out = dataclasses.asdict(section)
    elif isinstance(section, Mapping):
        out = dict(section)
    if getattr(cfg, "_base_unreadable", False) or getattr(cfg, "_overlay_unreadable", False):
        out[local_network.CONFIG_UNREADABLE] = True
    return out


async def _devtools_ws_url(profile: Path) -> str | None:
    """The websocket URL Chrome wrote to ``<profile>/DevToolsActivePort``, if live.

    The file read and the loopback probe both leave the event loop: a port whose
    listener neither answers nor refuses would otherwise hold every other task
    for the probe's wait.
    """
    try:
        text = await asyncio.to_thread((profile / DEVTOOLS_PORT_FILE).read_text, encoding="utf-8")
        lines = text.splitlines()
        port = int(lines[0].strip())
        path = lines[1].strip()
    except (OSError, ValueError, IndexError):
        return None
    if not path.startswith("/"):
        return None
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(_LOOPBACK, port), _PORT_PROBE_SECS
        )
    except (OSError, asyncio.TimeoutError):
        return None
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return f"ws://{_LOOPBACK}:{port}{path}"


async def _user_browser_url(choice: discover.BrowserChoice) -> str | None:
    """The first live :func:`_devtools_ws_url` among *choice*'s directories whose port's
    holder may be attached (:mod:`.user_browser_proof`), else ``None``."""
    for profile in (choice.user_data_dir, *choice.more_data_dirs):
        url = await _devtools_ws_url(profile) if profile is not None else None
        if url is None:
            continue
        why = await asyncio.to_thread(user_browser_proof.listener_refusal, url, _PORT_PROBE_SECS)
        if not why:
            return url
        logger.info("browser: %s debugging port is not attached: %s", choice.kind, why)
    return None


def _clear_restored_session(profile: Path) -> None:
    """Remove the tabs Chromium would reopen from *profile* at its next start.

    Only the session files go (:data:`_SESSION_RESTORE_DIR`,
    :data:`_SESSION_RESTORE_FILES`); cookies, logins and preferences stay. Links are
    removed, never followed, so nothing outside the profile is touched. A file that
    cannot be removed is logged and left: the launch goes on, at worst with the old
    tabs back.
    """
    default = profile / _SESSION_RESTORE_DIR[0]
    if default.is_symlink() or not default.is_dir():
        return
    targets = [default / name for name in _SESSION_RESTORE_FILES]
    sessions = default / _SESSION_RESTORE_DIR[1]
    if sessions.is_symlink():
        targets.append(sessions)
    elif sessions.is_dir():
        try:
            entries = list(sessions.iterdir())
        except OSError as exc:
            logger.warning(
                "browser: could not list the restored session files %s: %s", sessions, exc
            )
            entries = []
        targets.extend(entry for entry in entries if not entry.is_dir() or entry.is_symlink())
    for path in targets:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("browser: could not clear the restored session file %s: %s", path, exc)


def _alive(proc: asyncio.subprocess.Process | None) -> bool:
    return proc is not None and proc.returncode is None


async def _stop_process(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    if proc.stdin is not None:
        try:
            proc.stdin.close()
        except Exception:  # noqa: BLE001 - the pipe may already be gone
            pass
    started = time.monotonic()
    outcome = ""
    try:
        await platform_compat.terminate_and_reap(proc, grace=_STOP_GRACE_SECS)
    except Exception as exc:  # noqa: BLE001 - a child that will not die is logged, not raised
        outcome = f"error:{type(exc).__name__}"
        logger.debug("browser harness child did not stop cleanly", exc_info=True)
    outcome = outcome or ("exited" if proc.returncode is not None else "still_running")
    logger.log(
        logging.WARNING if outcome == "still_running" else logging.DEBUG,
        "child stop: what=browser_child pid=%s outcome=%s waited=%.1fs",
        getattr(proc, "pid", None),
        outcome,
        time.monotonic() - started,
    )


async def _close_browser_first(proc: asyncio.subprocess.Process | None, profile: Path) -> None:
    """Windows: ask Kiro's Chromium to close, and wait up to the grace for it to exit.

    ``terminate_and_reap`` has no graceful step there, and a forced tree kill leaves
    the profile marked ``Crashed`` and loses the cookies Chromium had not yet
    committed. A browser on the debugging pipe was asked when the gateway closed
    its end of the pipe: Chromium closes on that as it does on ``Browser.close``.
    One on the fallback port is sent ``Browser.close`` there. A browser that does
    not exit in the grace is left for the forced stop that follows.
    """
    if not platform_compat.IS_WINDOWS or proc is None or proc.returncode is not None:
        return

    async def _ask_and_wait() -> None:
        url = await _devtools_ws_url(profile)
        if url is not None:
            await request_browser_close(url)
        await proc.wait()

    try:
        await asyncio.wait_for(_ask_and_wait(), _STOP_GRACE_SECS)
    except Exception:  # noqa: BLE001 - a browser that will not close is stopped by force next
        logger.info("browser: Kiro's Chromium did not close on request", exc_info=True)


async def _stop_browser(proc: asyncio.subprocess.Process | None, profile: Path) -> None:
    """Stop Kiro's Chromium: a close request first on Windows, then the forced stop.

    The forced stop runs even when a cancellation cuts the close request short, so
    a restart's deadline cannot leave the browser running with its profile locked.
    """
    try:
        await _close_browser_first(proc, profile)
    finally:
        await _stop_process(proc)


async def _stop_unowned(proc: asyncio.subprocess.Process, profile: Path | None = None) -> None:
    """Stop a child its launcher spawned but never handed to its caller.

    With *profile* the child is Kiro's Chromium and gets the close-first stop.

    Runs from an ``except BaseException`` while a cancellation (a disconnect, a
    gateway shutdown) may be unwinding the launcher, so the stop is shielded: a
    second cancellation cannot leave the child running with its profile lock, its
    window and, on Windows, its debugging endpoint. The stop always runs to the
    end before this returns, and a cancellation that arrived meanwhile is raised
    afterwards rather than dropped.
    """
    await _to_the_end(_stop_process(proc) if profile is None else _stop_browser(proc, profile))


async def _to_the_end(aw: Awaitable[_T]) -> _T:
    """Await *aw* to its end through any cancellation, which is raised afterwards."""
    task = asyncio.ensure_future(aw)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return task.result()


async def _worker_request(
    proc: asyncio.subprocess.Process, body: dict[str, Any], timeout: float
) -> dict[str, Any]:
    """One request to the worker; the reply whose ``id`` matches, within *timeout*.

    A reply with another id is a leftover from a request that was abandoned and
    is skipped. A failure the worker cannot recover from (timeout, exit, garbage)
    is returned with ``fatal`` set so the caller stops the worker.

    A write to stdin can fail when the worker has already exited -- a broken
    harness install writes its ``{"id": null, "error": "import failed ..."}``
    reply and exits without reading stdin, so on a slow runner the exit beats the
    drain and it raises ``ConnectionResetError``. The reply the worker already
    wrote still waits in stdout, so the write failure is not reported on its own:
    the read loop runs anyway and surfaces that reply. "helper worker is gone" is
    the answer only when stdout has nothing to read.
    """
    assert proc.stdin is not None and proc.stdout is not None
    deadline = time.monotonic() + timeout
    try:
        proc.stdin.write((json.dumps(body) + "\n").encode("utf-8"))
        await proc.stdin.drain()
    except (OSError, ConnectionError, BrokenPipeError) as exc:
        # Do not report the write failure yet: the worker may have written its reply
        # before it exited (a broken harness install writes "import failed ..." and
        # exits without reading stdin). Read stdout anyway and surface that reply;
        # fall back to "helper worker is gone" only if stdout has nothing.
        return await _read_worker_reply(proc, body, deadline, timeout, write_error=exc)
    return await _read_worker_reply(proc, body, deadline, timeout, write_error=None)


async def _read_worker_reply(
    proc: asyncio.subprocess.Process,
    body: dict[str, Any],
    deadline: float,
    timeout: float,
    *,
    write_error: BaseException | None,
) -> dict[str, Any]:
    """Read lines until the reply for *body* arrives, the deadline passes, or stdout
    ends. *write_error* is set when writing the request failed: it becomes the
    "helper worker is gone" message only if stdout had no reply to surface.
    """
    assert proc.stdout is not None
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise asyncio.TimeoutError
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), remaining)
            except ValueError as exc:
                # ``readline`` past the stream limit: the rest of the line is still in
                # the pipe, so nothing read after it would frame correctly. Fatal.
                return {"ok": False, "error": f"helper reply too long: {exc}", "fatal": True}
            if not line:
                # Nothing left in stdout. If the request never reached the worker,
                # the write failure is the real cause; otherwise the worker exited.
                if write_error is not None:
                    return {
                        "ok": False,
                        "error": f"helper worker is gone: {write_error}",
                        "fatal": True,
                    }
                return {"ok": False, "error": "helper worker exited", "fatal": True}
            try:
                reply = json.loads(line.decode("utf-8"))
            except ValueError:
                return {"ok": False, "error": "helper worker answered garbage", "fatal": True}
            if not isinstance(reply, dict):
                return {"ok": False, "error": "bad reply", "fatal": True}
            # ``id: null`` is the worker's own protocol failure (import failed,
            # invalid JSON): about this request, since nothing else is in flight.
            if reply.get("id") == body.get("id") or reply.get("id") is None:
                return reply
            logger.debug("browser harness: dropping stale worker reply id=%r", reply.get("id"))
    except asyncio.TimeoutError:
        return {"ok": False, "error": f"helper timed out after {timeout:.0f}s", "fatal": True}
    except (OSError, ConnectionError, BrokenPipeError) as exc:
        return {"ok": False, "error": f"helper worker is gone: {exc}", "fatal": True}


def _log_ensure_outcome(task: asyncio.Task[HarnessHandle]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.info("browser harness not connected: %s", exc)


_SUPERVISORS: dict[Path, HarnessSupervisor] = {}


def get_supervisor(home: Path) -> HarnessSupervisor:
    """The one supervisor for *home*; created on first use."""
    key = Path(home)
    sup = _SUPERVISORS.get(key)
    if sup is None:
        sup = HarnessSupervisor(key)
        _SUPERVISORS[key] = sup
    return sup


def _reset_supervisors_for_tests() -> None:
    _SUPERVISORS.clear()


__all__ = [
    "BrowserUnavailable",
    "CONNECTED",
    "DISCONNECTED",
    "ERROR",
    "HELPERS",
    "HarnessHandle",
    "HarnessNotInstalled",
    "HarnessSupervisor",
    "HelperError",
    "IPC_LEAF",
    "PROFILE_LEAF",
    "WAITING_ALLOW",
    "get_supervisor",
]
