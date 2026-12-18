"""Keep the gateway's TCP listener alive after a failed ``accept()``.

The defect this guards against is Windows-only and lives in CPython, not in
Kiro Crew. ``asyncio.proactor_events.BaseProactorEventLoop._start_serving``
runs one ``loop()`` callback per completed ``AcceptEx``::

    except OSError as exc:
        if sock.fileno() != -1:
            self.call_exception_handler({
                'message': 'Accept failed on a socket', ...})
            sock.close()          # listener gone, accept never re-armed

One ``OSError`` from the accept completion -- observed as ``[WinError 64]``
(``ERROR_NETNAME_DELETED``) when a tunnelled peer aborts its half-open
connection before the accept completes -- closes the LISTEN
socket and never re-arms it. The event loop keeps running, every already
accepted connection keeps working, the process stays alive, and every new
connection is refused. The POSIX selector loop
(``selector_events._accept_connection``) treats the same error as a
per-connection event and keeps the listener registered, so macOS and Linux
never see this. :func:`kiro_crew.dashboard.server._arm_listener_guard`
therefore arms this guard on Windows only.

Switching Windows to ``WindowsSelectorEventLoopPolicy`` is NOT a fix: the
selector loop has no subprocess support on Windows and the gateway spawns its
runtimes with ``asyncio.create_subprocess_exec``. This module instead makes
the listener itself recoverable and, when it cannot be recovered, turns the
"alive but not listening" state into a non-zero exit so the supervisor
(systemd / launchd / a Windows scheduled task with restart-on-failure)
relaunches the gateway.

Two detectors feed one recovery path:

* **Loop exception hook.** The guard wraps the running loop's exception
  handler. When a context carries the proactor's ``Accept failed on a socket``
  message it schedules an immediate check; the wrapped handler (crash_guard's
  breadcrumb writer) still runs, so the traceback still lands in crash.log.
* **Periodic loopback HTTP self-probe.** Every ``interval`` seconds the guard
  opens a TCP connection to the address the listener actually bound and
  reads the status line of ``GET /api/live``. Any HTTP status line counts as
  serving; a refused connection, a timeout or a non-HTTP answer does not. A
  failed probe is re-confirmed after ``confirm_delay`` before acting. This is
  the health check that a process-alive or has-connections check cannot be:
  the failure mode leaves the process alive and its accepted connections
  ESTABLISHED.

Recovery releases the dead listener (``Server.close()`` + unregister -- the
accepted connections are untouched), creates a fresh ``TCPSite`` on the same
host and the port that was really bound, and starts it. Rebinding succeeds on
Windows with the old accepted connections still open (verified; a LISTEN
socket has no TIME_WAIT). Bind failures retry with exponential backoff up to
``max_attempts``.

Two ways out lead to :data:`LISTENER_LOST_EXIT_CODE` and the process-wide
shutdown event, so the gateway exits non-zero rather than idling unreachable:
binding keeps failing, or a probe-triggered rebind BINDS yet the probe still
gets no answer ``max_unverified`` times in a row. The second exists because a
rebind cures a closed listener and cannot cure one that is open but serving
nothing -- exactly the state only the HTTP probe detects.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Callable
from typing import Any, Protocol

from aiohttp import web

from kiro_crew.executors import subprocess_executor

logger = logging.getLogger(__name__)

#: The literal message CPython's proactor loop reports when an accept
#: completion raised ``OSError`` (``asyncio/proactor_events.py``,
#: ``BaseProactorEventLoop._start_serving.loop``). Matched verbatim: it is the
#: only signal the loop emits before it closes the listening socket.
ACCEPT_FAILED_MESSAGE = "Accept failed on a socket"

#: Process exit status when the listener is lost and cannot be rebound. Non-zero
#: on purpose: a supervisor with restart-on-failure semantics relaunches the
#: process only when it did NOT exit 0. 69 is ``EX_UNAVAILABLE`` from
#: ``sysexits.h`` ("service unavailable"), distinct from the persistence
#: watchdog's 72 and the bind refresh's 77 so a post-mortem can tell them apart.
LISTENER_LOST_EXIT_CODE = 69


class _HookRaised:
    """The answer a lifecycle hook gives by throwing. See :meth:`ListenerGuard._notify`."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return "HOOK_RAISED"


#: A hook that could not run, as distinct from one that ran and reported nothing
#: (``None``). Its own object rather than ``False`` or ``None`` because the caller
#: acts on all three differently: a reported failure and a refusal that threw both
#: mean "the advertisement is still standing", while a hook that answers nothing
#: says nothing about it and must not be read as either.
HOOK_RAISED = _HookRaised()

#: Seconds between periodic self-probes. The exception hook reacts instantly to
#: the CPython path above; the probe covers the two states that hook cannot
#: report -- a listener that is OPEN yet answers nothing (a wedged application,
#: loopback blocked), and a hook displaced by a later
#: ``loop.set_exception_handler`` call. Neither is urgent, so it can be slow.
DEFAULT_PROBE_INTERVAL_SECS = 60.0
#: Seconds before a failed probe is re-confirmed. A single probe can lose a race
#: against a momentarily saturated accept queue; a dead listener fails twice.
DEFAULT_CONFIRM_DELAY_SECS = 2.0
#: Per-connect / per-read budget of one probe.
DEFAULT_PROBE_TIMEOUT_SECS = 5.0
#: Rebind attempts per incident before giving up and exiting.
DEFAULT_MAX_REBIND_ATTEMPTS = 5
#: Consecutive probe-triggered rebinds that may end with the probe STILL failing
#: before the guard stops rebinding and exits instead. A rebind cures a closed
#: listener; it cannot cure one that binds fine and answers nothing, so that
#: state has to reach the supervisor rather than churn the listener forever.
DEFAULT_MAX_UNVERIFIED_RECOVERIES = 3
#: First backoff delay; doubles per failed attempt, capped at
#: :data:`DEFAULT_MAX_BACKOFF_SECS`.
DEFAULT_BACKOFF_BASE_SECS = 0.5
DEFAULT_MAX_BACKOFF_SECS = 8.0

_PROBE_PATH = "/api/live"


class _ShutdownSignal(Protocol):
    def is_set(self) -> bool: ...

    def set(self) -> None: ...

    async def wait(self) -> bool: ...


def probe_target(sockname: Any) -> tuple[str, int] | None:
    """Loopback-reachable ``(host, port)`` for a listener bound at *sockname*.

    A wildcard bind (``0.0.0.0`` / ``::``) is probed on the matching loopback
    address; a specific address is probed as bound. Returns ``None`` for a
    sockname that is not a TCP ``(host, port[, ...])`` tuple.
    """
    if not isinstance(sockname, (tuple, list)) or len(sockname) < 2:
        return None
    host, port = sockname[0], sockname[1]
    if not isinstance(host, str) or not isinstance(port, int):
        return None
    if host in ("", "0.0.0.0"):
        host = "127.0.0.1"
    elif host == "::":
        host = "::1"
    return host, port


async def http_probe(host: str, port: int, *, timeout: float) -> bool:
    """True when something at ``host:port`` answers ``GET /api/live`` with an HTTP status line.

    The status code is irrelevant -- a 503 (not ready) or 401 still proves the
    HTTP server accepted the connection and is serving. Only a refused or timed
    out connect, or a non-HTTP first line, is a failure. Never raises.
    """
    writer: asyncio.StreamWriter | None = None
    try:
        reader, stream = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        writer = stream
        # Named as a client names it: a gateway that still starts answers no other name.
        named = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        request = (
            f"GET {_PROBE_PATH} HTTP/1.1\r\nHost: {named}\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        stream.write(request)
        await asyncio.wait_for(stream.drain(), timeout)
        line = await asyncio.wait_for(reader.readline(), timeout)
        return line.startswith(b"HTTP/1.")
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        return False
    except Exception:  # a probe must never take the guard down with it
        logger.debug("listener self-probe failed unexpectedly", exc_info=True)
        return False
    finally:
        if writer is not None:
            writer.close()


def _listening_sockets(site: web.TCPSite | web.SockSite) -> tuple[Any, ...]:
    """The LISTEN sockets behind *site*'s asyncio ``Server`` (``()`` when none).

    ``asyncio.Server.sockets`` is a tuple of ``TransportSocket`` wrappers; a
    closed listener stays in it with ``fileno() == -1``. Typed through
    ``AbstractServer`` by aiohttp, hence the ``getattr`` — and the site itself
    is read with ``getattr`` too, so a site-shaped double that never grew a
    ``_server`` (aiohttp's ``BaseSite.__init__`` sets it to ``None``) reads as
    "no listener" instead of crashing the caller.
    """
    server = getattr(site, "_server", None)
    if server is None:
        return ()
    return tuple(getattr(server, "sockets", None) or ())


def release_site(site: web.TCPSite | web.SockSite) -> None:
    """Close *site*'s LISTEN socket and unregister it, without ``TCPSite.stop``.

    ``stop()`` is deliberately not used. Across this project's declared
    ``aiohttp>=3.9,<4`` range it is not a listener-only operation: on 3.9 and
    3.10 it also runs the application's ``on_shutdown`` signals and then waits
    up to the runner's shutdown timeout (60s by default) for every ACCEPTED
    connection to finish. Neither belongs to releasing a port: the guard's
    rebind keeps the application serving, and the boot retry has an application
    that has not started serving yet.

    Closing the asyncio ``Server`` is the whole of what a release needs: it
    frees the LISTEN socket and leaves accepted connections alone. Tolerant of
    a half-started site (``start()`` raised, so it is registered with no
    server) and of one already unregistered.
    """
    server = getattr(site, "_server", None)
    if server is not None:
        try:
            server.close()
        except Exception:
            logger.debug("closing the dead listener socket raised", exc_info=True)
    sites = getattr(getattr(site, "_runner", None), "_sites", None)
    if sites is None:
        return
    try:
        if site in sites:
            sites.remove(site)
    except Exception:
        logger.debug("unregistering the dead listener site raised", exc_info=True)


class ListenerGuard:
    """Watch one just-started site and rebind it when its listener dies.

    Construct with the *runner* and the site that was just started — the
    ``TCPSite`` from :func:`_start_site`, or the dashboard's ``SockSite``
    wrapping the reserved socket (see ``_reserve_dashboard_port``) — then
    :meth:`arm` on the running loop. :meth:`stop` on shutdown. Recovery
    rebinds the captured host/port: a plain ``TCPSite`` keeps its own
    requested posture, while the reserved-socket ``SockSite`` is recovered
    through *bind_factory* — the reservation's own bind primitive — wrapped
    in a fresh ``SockSite``, so the rebound listener carries the SAME
    exclusive-ownership option set (Windows ``SO_EXCLUSIVEADDRUSE``,
    ``IPV6_V6ONLY``) the reservation held. A recovery must never hold the
    port more weakly than the socket it replaces: the guard exists on
    Windows precisely because a co-resident overlap-bind can capture
    loopback callbacks carrying app secrets.
    """

    def __init__(
        self,
        runner: web.BaseRunner,
        site: web.TCPSite | web.SockSite,
        shutdown_event: _ShutdownSignal,
        *,
        interval: float = DEFAULT_PROBE_INTERVAL_SECS,
        confirm_delay: float = DEFAULT_CONFIRM_DELAY_SECS,
        probe_timeout: float = DEFAULT_PROBE_TIMEOUT_SECS,
        max_attempts: int = DEFAULT_MAX_REBIND_ATTEMPTS,
        backoff_base: float = DEFAULT_BACKOFF_BASE_SECS,
        max_backoff: float = DEFAULT_MAX_BACKOFF_SECS,
        max_unverified: int = DEFAULT_MAX_UNVERIFIED_RECOVERIES,
        probe: Callable[..., Any] | None = None,
        bind_factory: Callable[[str, int], socket.socket] | None = None,
        on_listener_lost: Callable[[], Any] | None = None,
        on_listener_restored: Callable[[], None] | None = None,
        on_give_up: Callable[[str], None] | None = None,
    ) -> None:
        self._runner = runner
        self._site = site
        self._shutdown_event = shutdown_event
        self._interval = interval
        self._confirm_delay = confirm_delay
        self._probe_timeout = probe_timeout
        self._max_attempts = max(1, max_attempts)
        self._backoff_base = backoff_base
        self._max_backoff = max_backoff
        self._max_unverified = max(1, max_unverified)
        self._probe = probe if probe is not None else http_probe
        # Listener-lifecycle hooks. The guard's own recovery is unchanged by
        # them; they exist because something OUTSIDE the guard publishes "this
        # gateway holds this address" on disk, and that claim has to track the
        # listener rather than the process. ``on_listener_lost`` fires once a
        # death is confirmed and BEFORE the first rebind attempt, so the address
        # stops being advertised while it is free for anyone to take;
        # ``on_listener_restored`` fires after a rebind actually binds.
        # ``on_give_up`` REPLACES the default terminal action -- see
        # :meth:`_give_up` -- which is what lets a best-effort listener degrade
        # to uncovered instead of exiting a gateway that is still serving.
        self._on_listener_lost = on_listener_lost
        self._on_listener_restored = on_listener_restored
        self._on_give_up = on_give_up
        # Bind parameters are captured from the live site so the rebind lands on
        # the SAME host and the port that was REALLY bound (``--port auto`` binds
        # 0 and reads the OS-assigned port back; rebinding 0 would move it).
        # A ``SockSite`` (the dashboard's reserved-socket handoff — see
        # ``_reserve_dashboard_port``) carries no requested host/port of its
        # own, so both are read from the live LISTEN socket's real name; the
        # rebind after a listener death is a fresh ``TCPSite`` on that same
        # name, which is exactly where the reservation bound. Reading the
        # REAL name here is strictly narrower than a requested-host capture —
        # a loopback reservation can never be re-opened as a wildcard bind.
        if isinstance(site, web.TCPSite):
            self._host = site._host
            self._port = self._bound_port(site) or site._port
            self._reuse_address = site._reuse_address
            self._reuse_port = site._reuse_port
            self._bind_factory: Callable[[str, int], socket.socket] | None = None
        else:
            self._host = self._bound_host(site)
            self._port = self._bound_port(site)
            self._reuse_address = None
            self._reuse_port = None
            # The reserved socket carries an exclusive-ownership option set
            # (Windows SO_EXCLUSIVEADDRUSE, IPV6_V6ONLY — see server._bind_once)
            # that a plain TCPSite with reuse_address=None does NOT reproduce:
            # on Windows that combination sets neither flag, so a co-resident
            # process could overlap-bind the recovered port and receive the
            # loopback callbacks carrying app secrets. Recovery of a SockSite
            # therefore REQUIRES the reservation's own bind primitive; refusing
            # here beats arming a guard whose recovery would weaken the port.
            if bind_factory is None:
                raise ValueError(
                    "ListenerGuard over a reserved-socket site needs bind_factory: "
                    "recovery must rebind with the reservation's exclusive option "
                    "set, not a plain TCPSite"
                )
            self._bind_factory = bind_factory
        self._backlog = site._backlog
        self._ssl_context = site._ssl_context
        self._loop: asyncio.AbstractEventLoop | None = None
        self._previous_handler: Callable[..., Any] | None = None
        self._probe_task: asyncio.Task[None] | None = None
        self._recover_task: asyncio.Task[bool] | None = None
        self._stopped = False
        self._exit_code = 0
        self._unverified_recoveries = 0
        self.recoveries = 0

    # ── public surface ───────────────────────────────────────────────────

    @property
    def site(self) -> web.TCPSite | web.SockSite:
        """The site currently serving (replaced on every successful rebind)."""
        return self._site

    @property
    def port(self) -> int:
        return self._port

    @property
    def exit_code(self) -> int:
        """:data:`LISTENER_LOST_EXIT_CODE` once the guard gave up, else ``0``."""
        return self._exit_code

    @property
    def unverified_recoveries(self) -> int:
        """Consecutive probe-triggered rebinds after which the probe still failed."""
        return self._unverified_recoveries

    def arm(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Hook the loop's exception handler and start the periodic self-probe."""
        loop = loop or asyncio.get_running_loop()
        self._loop = loop
        self._previous_handler = loop.get_exception_handler()
        loop.set_exception_handler(self._on_loop_exception)
        self._probe_task = loop.create_task(self._probe_loop(), name="listener-guard-probe")

    def stop(self) -> None:
        """Detach from the loop; safe to call twice. Never rebinds afterwards."""
        self._stopped = True
        if self._probe_task is not None:
            self._probe_task.cancel()
            self._probe_task = None
        self._detach_handler()

    def retire(self) -> None:
        """Stop guarding while the loop keeps running; safe to call twice.

        Unlike :meth:`stop`, the probe task is not cancelled. A rebind that has
        already begun, in the probe task or in the task the exception handler
        started, runs to its end: its listener becomes :attr:`site` and
        ``on_listener_restored`` fires, so the caller can close that listener.
        Cancelling it instead could cut it off after the listener opened, with
        nothing holding that listener. No rebind begins afterwards, and the probe
        task ends by itself at its next check.

        For a caller that closes the listener for good and goes on serving.
        :meth:`stop` stays the call at shutdown.
        """
        self._stopped = True
        self._detach_handler()

    def _detach_handler(self) -> None:
        """Restore the handler this guard displaced, if it is still the installed one.

        Guards CHAIN: :meth:`arm` captures whatever handler is installed and
        delegates to it, so a second guard armed on the same loop sits in front
        of the first. The equality check is what keeps that chain intact -- an
        inner guard restores its outer neighbour, and a guard that is not the
        installed handler restores nothing rather than tearing a live
        neighbour out of the chain. Hence the ordering rule at the call sites:
        guards must be detached in the REVERSE of the order they were armed, or
        the inner one stays installed for the life of the loop.
        """
        loop = self._loop
        if loop is not None and loop.get_exception_handler() == self._on_loop_exception:
            loop.set_exception_handler(self._previous_handler)
        self._loop = None

    async def _notify(self, hook: Callable[..., Any] | None, what: str, *args: Any) -> Any:
        """Run one lifecycle hook off the loop. A hook must never break recovery.

        OFF the loop, not inline, because a hook's work is filesystem work on the
        data home: the sidecar hooks unlink, ``mkdir`` and ``os.open`` under
        ``run/``, and each of those applies an owner-only DACL on Windows -- the
        only platform this guard arms on -- which costs an unbounded SMB round
        trip when the home is a UNC or mapped-drive path. Running that inline
        would freeze the loop, and so every request on the listener that is still
        alive, at the moment the gateway is already degraded; a freeze long enough
        is what the shell's liveness probe force-kills the gateway for.

        On the ``subprocess_executor`` bulkhead rather than the default one, for
        the same reason the boot paths publish these very files there: a hook's
        stall is UNBOUNDED, and a stall parked in the default executor is a stall
        every other ``asyncio.to_thread`` caller in the process waits behind.

        A hook raising is contained here for the same reason the offload exists:
        recovery is the caller, and a rebind must land whether or not the
        advertisement around it did.

        Returns the hook's own value, so a caller that must ACT on the outcome
        can -- the withdrawal hook reports whether the address is still
        advertised, and a recovery that cannot tell is a recovery that proceeds
        with a live credential on a freed address.

        THREE answers, not two, because a hook that reports nothing and a hook
        that could not run are different facts: its value, ``None`` for a hook
        that answers nothing (including no hook at all), and :data:`HOOK_RAISED`
        for one that threw. A hook whose work is filesystem work throws for the
        same reason it would have reported failure, so a caller that reads
        ``None`` as "proceed" must still read :data:`HOOK_RAISED` as "did not
        land"; collapsing the two would make every hook that returns nothing look
        like a refusal.
        """
        if hook is None:
            return None
        try:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(subprocess_executor(), hook, *args)
        except Exception:
            logger.warning("listener guard %s hook raised", what, exc_info=True)
            return HOOK_RAISED

    def listener_open(self) -> bool:
        """Whether the current site still holds an open LISTEN socket.

        This is the state the CPython bug leaves behind: the asyncio ``Server``
        object survives but its socket's ``fileno()`` is ``-1``.
        """
        sockets = _listening_sockets(self._site)
        if not sockets:
            return False
        return all(sock.fileno() != -1 for sock in sockets)

    async def check_now(self, reason: str) -> bool:
        """Verify the listener and recover if it is dead. Returns True when serving."""
        if self._stopped or self._shutdown_event.is_set():
            return True
        if self.listener_open():
            return True
        return await self._recover(reason)

    # ── detectors ─────────────────────────────────────────────────────────

    def _on_loop_exception(self, loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        try:
            if context.get("message") == ACCEPT_FAILED_MESSAGE and not self._stopped:
                logger.warning(
                    "asyncio reported %r (%s); verifying the gateway listener",
                    ACCEPT_FAILED_MESSAGE,
                    context.get("exception"),
                )
                # call_soon, not inline: the proactor closes the socket right
                # AFTER the handler returns, so the check must run one tick
                # later to see the closed fileno rather than a still-open one.
                loop.call_soon(self._schedule_check, "accept failed on the listening socket")
        finally:
            previous = self._previous_handler
            if previous is not None:
                previous(loop, context)
            else:
                loop.default_exception_handler(context)

    def _schedule_check(self, reason: str) -> None:
        if self._stopped or self._loop is None:
            return
        if self._recover_task is not None and not self._recover_task.done():
            return
        self._recover_task = self._loop.create_task(
            self.check_now(reason), name="listener-guard-recover"
        )

    async def _probe_loop(self) -> None:
        while not self._stopped and not self._shutdown_event.is_set():
            try:
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=self._interval)
                return
            except asyncio.TimeoutError:
                pass
            if self._stopped:
                return
            if self._recover_task is not None and not self._recover_task.done():
                continue  # a recovery is already in flight; do not race it
            if not self.listener_open():
                await self._recover_in_slot("listening socket is closed")
                continue
            if await self._probe_once():
                continue
            # Re-confirm before acting: one probe can lose a race against a
            # saturated accept queue; a dead listener fails again.
            try:
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=self._confirm_delay)
                return
            except asyncio.TimeoutError:
                pass
            if self._stopped or await self._probe_once():
                continue
            await self._recover_in_slot("loopback HTTP self-probe failed twice", verify=True)

    async def _recover_in_slot(self, reason: str, *, verify: bool = False) -> bool:
        """Run the probe's recovery as the task the exception hook checks for.

        Both detectors share one ``_recover_task``. A failed accept reported while
        this rebind awaits its bind then finds a recovery in flight
        (:meth:`_schedule_check`) instead of starting a second one, whose retry
        would release the listener this one has just bound. A recovery the hook
        started first is awaited rather than raced.
        """
        task = self._recover_task
        if task is None or task.done():
            task = asyncio.get_running_loop().create_task(
                self._recover(reason, verify=verify), name="listener-guard-recover"
            )
            self._recover_task = task
        return await task

    async def _probe_once(self) -> bool:
        target = self._current_target()
        if target is None:
            return False
        host, port = target
        answered = bool(await self._probe(host, port, timeout=self._probe_timeout))
        if answered:
            # A listener that answers ends the futile-rebind streak, whoever
            # probed. The escalation counts CONSECUTIVE rebinds that fixed
            # nothing, so separated incidents that each healed on their own
            # must not accumulate toward the exit -- that would exit a
            # recovered gateway.
            self._unverified_recoveries = 0
        return answered

    def _current_target(self) -> tuple[str, int] | None:
        sockets = _listening_sockets(self._site)
        if not sockets:
            return None
        try:
            return probe_target(sockets[0].getsockname())
        except OSError:
            return None

    # ── recovery ──────────────────────────────────────────────────────────

    async def _recover(self, reason: str, *, verify: bool = False) -> bool:
        if self._stopped or self._shutdown_event.is_set():
            return False
        logger.critical(
            "Gateway listener on %s:%d is not accepting connections (%s); "
            "the process is alive but unreachable -- rebinding",
            self._host or "*",
            self._port,
            reason,
        )
        # BEFORE the first attempt, not after the last. From here until a rebind
        # lands, this address is one nobody holds -- so any on-disk claim that
        # this gateway covers it is false for the whole of the recovery window,
        # and a co-resident that takes the freed address during it would receive
        # whatever a client sends to the name. Withdrawing first costs a client
        # one explicit sign-in during a recovery that usually succeeds, which is
        # the degradation this design already accepts everywhere else.
        #
        # The withdrawal's ANSWER, when it gives one, decides whether a recovery
        # may proceed at all.
        # Withdrawing is what makes the freed address safe to leave free, so a
        # withdrawal that did not land turns the rebind loop -- up to
        # ``_max_attempts`` with exponential backoff between them -- into a long
        # window in which the address is unheld and its credential is still
        # readable, which is exactly what a co-resident needs. There is nothing
        # to gain by spending that window: the terminal action ends the process
        # (or, for a best-effort listener, the injected one escalates), and a
        # credential a dead process does not accept authenticates nobody.
        # A hook that RAISED counts as "did not land" for the same reason -- the
        # filesystem refused -- while a hook that answers nothing proceeds, because
        # most hooks report no outcome at all and silence is not a refusal.
        if self._on_listener_lost is not None:
            withdrawn = await self._notify(self._on_listener_lost, "on_listener_lost")
            if withdrawn is False or withdrawn is HOOK_RAISED:
                logger.critical(
                    "The %s:%d listener sidecar could not be withdrawn after the "
                    "listener died, so the address is free while its credential is "
                    "still readable; ending this listener's life rather than "
                    "rebinding behind a claim that is false",
                    self._host or "*",
                    self._port,
                )
                await self._give_up("the listener sidecar could not be withdrawn")
                return False
        for attempt in range(1, self._max_attempts + 1):
            if self._stopped or self._shutdown_event.is_set():
                return False
            release_site(self._site)
            new_site: web.TCPSite | web.SockSite | None = None
            try:
                new_site = await self._new_site()
                await new_site.start()
            except OSError as exc:
                # A factory bind failure leaves no site (the factory closes its
                # socket on the way out); a start() failure leaves one to release.
                if new_site is not None:
                    release_site(new_site)
                delay = min(self._backoff_base * (2 ** (attempt - 1)), self._max_backoff)
                logger.error(
                    "Listener rebind attempt %d/%d failed: %s -- retrying in %.1fs",
                    attempt,
                    self._max_attempts,
                    exc,
                    delay,
                )
                try:
                    await asyncio.wait_for(self._shutdown_event.wait(), timeout=delay)
                    return False
                except asyncio.TimeoutError:
                    continue
            self._site = new_site
            self.recoveries += 1
            # The bind is what makes the claim true again: this generation holds
            # the address once more, whatever the app then answers on it. The
            # verify pass below tests a different property (does it SERVE), and
            # its failure path ends in _give_up, which is where a listener that
            # binds and answers nothing stops being advertised.
            await self._notify(self._on_listener_restored, "on_listener_restored")
            logger.warning(
                "Gateway listener rebound on %s:%d after %d attempt(s) "
                "(recovery #%d this process); existing connections were kept",
                self._host or "*",
                self._port,
                attempt,
                self.recoveries,
            )
            if verify:
                return await self._verify_recovery()
            return True

        await self._give_up(f"rebinding failed {self._max_attempts} time(s) in a row")
        return False

    async def _verify_recovery(self) -> bool:
        """Re-probe after a probe-triggered rebind; escalate once rebinding is futile.

        A rebind cures a CLOSED listener. It cannot cure a listener that binds
        fine and still answers nothing -- a wedged application, loopback
        blocked -- which is the one state the HTTP probe detects and
        :meth:`listener_open` does not. Without this check that state would
        stop and rebind the listener every ``interval`` for the life of the
        process, dropping the backlog each time and never reaching the exit
        that hands the problem to the supervisor.
        """
        if await self._probe_once():
            return True
        self._unverified_recoveries += 1
        logger.error(
            "Rebound listener on %s:%d still does not answer %s "
            "(%d/%d consecutive rebinds that fixed nothing)",
            self._host or "*",
            self._port,
            _PROBE_PATH,
            self._unverified_recoveries,
            self._max_unverified,
        )
        if self._unverified_recoveries >= self._max_unverified:
            await self._give_up(
                f"the listener rebound {self._unverified_recoveries} time(s) and still "
                f"does not answer {_PROBE_PATH}, so rebinding cannot fix it"
            )
            return False
        return True

    async def _give_up(self, reason: str) -> None:
        """Terminal action: exit non-zero by default, or run the injected one.

        The default is right for the listener a gateway EXISTS to serve: alive
        but unreachable is worse than dead, so the exit status hands the problem
        to a supervisor that will relaunch.

        It is wrong for a best-effort listener whose loss is supposed to degrade.
        An additional loopback family is one of those: losing it costs a client
        dialling a name one explicit sign-in, and killing a gateway that is still
        serving its primary listener to avoid that would turn a degradation into
        an outage. Such a caller injects *on_give_up*, which REPLACES this --
        neither the exit code nor the shutdown event is touched on that path.

        Either way the guard stops here: without it the probe loop would keep
        rediscovering the same dead listener and rebinding it forever. The task
        is not cancelled, because this can run INSIDE that task; ``_stopped`` is
        what the loop and every recovery entry point check, so setting it is
        enough and cancelling would raise inside the caller.
        """
        if self._on_give_up is not None:
            self._stopped = True
            await self._notify(self._on_give_up, "on_give_up", reason)
            self._detach_handler()
            return
        self._exit_code = LISTENER_LOST_EXIT_CODE
        logger.critical(
            "Gateway listener on %s:%d cannot be restored (%s); exiting with "
            "status %d so the supervisor restarts the gateway instead of "
            "leaving it alive and unreachable",
            self._host or "*",
            self._port,
            reason,
            LISTENER_LOST_EXIT_CODE,
        )
        self._shutdown_event.set()

    def request_exit(self, reason: str) -> None:
        """Ask for the process-wide exit this guard's default terminal action takes.

        The seam for a caller whose INJECTED terminal action discovers a condition
        the degradation it implements does not cover -- a best-effort listener
        whose sidecar can be neither removed nor blanked, so its credential stays
        readable for an address nothing holds. Ending the process is what stops
        that value authenticating, and the exit status is what gets the gateway
        relaunched.

        CALLED FROM A WORKER THREAD, always: the only caller is a terminal hook,
        and :meth:`_notify` runs every hook in the executor. So both loop-owned
        things this touches are marshalled onto the loop rather than done inline.

        * ``shutdown_event.set()`` off-loop wakes nobody. The process-wide event
          binds an ``asyncio.Event`` to the loop that waits on it, and a thread
          with no running loop only flips the proxy's flag while the bound Event,
          the one the gateway's main task is parked on, stays clear. The shutdown
          would be requested and never begin, and nothing revisits it, because
          this method is the last thing that runs.
        * ``_detach_handler`` reads and replaces the loop's exception handler,
          which is not thread-safe either.

        The loop is captured BEFORE anything else, because ``_detach_handler``
        clears it. With no loop -- a guard never armed, or already detached --
        there is nothing to marshal onto and the direct call is all there is.

        Idempotent, and it stops the guard for the same reason ``_give_up`` does:
        a guard that keeps probing would rediscover the same dead listener.
        """
        if self._exit_code == LISTENER_LOST_EXIT_CODE:
            return
        loop = self._loop
        self._exit_code = LISTENER_LOST_EXIT_CODE
        self._stopped = True
        logger.critical(
            "Listener guard on %s:%d requested exit with status %d: %s",
            self._host or "*",
            self._port,
            LISTENER_LOST_EXIT_CODE,
            reason,
        )
        if loop is None:
            self._detach_handler()
            self._shutdown_event.set()
            return

        def _on_loop() -> None:
            self._detach_handler()
            self._shutdown_event.set()

        loop.call_soon_threadsafe(_on_loop)

    async def _new_site(self) -> web.TCPSite | web.SockSite:
        # shutdown_timeout is deliberately not forwarded: aiohttp owns it on the
        # runner, and the runner is shared with the site being replaced.
        if self._bind_factory is not None:
            # Reserved-socket recovery: rebind through the reservation's own
            # primitive so the recovered listener carries the SAME exclusive
            # option set the dead one held (Windows SO_EXCLUSIVEADDRUSE,
            # IPV6_V6ONLY), then hand the live socket to a fresh SockSite —
            # exactly the boot shape. The factory blocks (getaddrinfo + bind
            # syscall), so it runs off the loop.
            # The factory path only arises on the SockSite branch, where the
            # host was read from the live socket's real name (a str); the
            # `or ""` only narrows the TCPSite-side Optional for the checker.
            sock = await asyncio.to_thread(self._bind_factory, self._host or "", self._port)
            return web.SockSite(self._runner, sock)
        return web.TCPSite(
            self._runner,
            self._host,
            self._port,
            ssl_context=self._ssl_context,
            backlog=self._backlog,
            reuse_address=self._reuse_address,
            reuse_port=self._reuse_port,
        )

    @staticmethod
    def _bound_port(site: web.TCPSite | web.SockSite) -> int:
        sockets = _listening_sockets(site)
        if not sockets:
            return 0
        try:
            target = probe_target(sockets[0].getsockname())
        except OSError:
            return 0
        return target[1] if target else 0

    @staticmethod
    def _bound_host(site: web.TCPSite | web.SockSite) -> str:
        """The live LISTEN socket's own bind address, for a rebind on the same name.

        Read at construction, when the just-started site's socket is live.
        Falls back to the IPv4 loopback when no socket name is readable — the
        narrowest possible surface, so a degraded capture can never widen a
        loopback deployment to a wildcard bind.
        """
        sockets = _listening_sockets(site)
        if sockets:
            try:
                name = sockets[0].getsockname()
            except OSError:
                name = None
            if isinstance(name, (tuple, list)) and name and isinstance(name[0], str):
                return name[0]
        return "127.0.0.1"


def listener_guard_exit_code(guard: ListenerGuard | None) -> int:
    """Exit status contributed by *guard*: its code once it gave up, else ``0``."""
    return guard.exit_code if guard is not None else 0
