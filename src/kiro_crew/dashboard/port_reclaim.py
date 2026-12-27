"""Reclaim the dashboard bind port from a *stale* KiroCrew gateway.

Background
----------
The gateway binds its dashboard port once at startup (:func:`_start_site` in
:mod:`kiro_crew.dashboard.server`). If the port is already taken it retries for
~15s and then exits. That is correct when the port is briefly held during a
graceful handover, but it fails the far more common case: a *previous* gateway
that died uncleanly (the ``os._exit`` force-exit path, a faulthandler
dump-then-exit from :mod:`kiro_crew.dashboard.loop_watchdog`, or a ``kill -9``)
left a process — itself or an inheriting child — still holding a LISTEN socket
on the port. Waiting cannot help: nothing will ever release it, so every
relaunch dies with "Port N still in use" until the OS or the user intervenes.

Why not just ``SO_REUSEADDR``
-----------------------------
asyncio's ``create_server`` already sets ``SO_REUSEADDR`` on POSIX, and that
flag only clears ``TIME_WAIT`` remnants — it does **not** let a new process
steal a socket another live process is actively ``LISTEN``ing on. The gateway
integration test (``test_start_site_real_bind_retry``) demonstrates exactly
this: a live occupier blocks the bind until it closes. So the only way to
"rebind cleanly" after an unclean exit is to *reclaim* the port by terminating
the stale holder.

Safety
------
Reclaim is deliberately conservative — it terminates a holder **only** when all
of these hold:

* the holder is identifiable via the port->PID lookup (``lsof`` on POSIX,
  ``netstat -ano`` on Windows) — else we cannot know who to signal → fall back
  to the old wait/retry;
* the holder is a *KiroCrew gateway* process — reusing the same structural
  command-line check that gates ``kirocrew stop`` (:func:`_is_kirocrew_process`)
  so we never signal an unrelated process that merely grabbed the port; and
* the holder does **not** answer an HTTP liveness probe — a *responsive*
  gateway is a legitimate owner (e.g. a second gateway on a different
  ``KIROCREW_HOME`` sharing the port) and is never killed; and
* the holder is not a *booting* gateway. A gateway reserves its port (bound
  and listening, accept deferred) for its whole boot pass, so for that window
  it is as silent as a wedged one. A holder younger than
  :data:`BOOTING_PEER_MAX_AGE_SECS` is spared unless it is a single-threaded
  fork, which no running gateway is (see :func:`_describe_holders`).

Complements — does not replace — :class:`kiro_crew.gateway_lock.GatewayLock`,
which enforces the single-*writer* invariant per home (and whose ``flock`` the
kernel auto-releases on death) but says nothing about the *port*.

Every collaborator (listener lookup, identity check, health probe, terminator)
is injectable so the decision logic is unit-testable without real processes,
``lsof``, or process-killing signals — mirroring the testability split used by
:class:`kiro_crew.dashboard.loop_watchdog.LoopStallWatchdog`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
from collections.abc import Awaitable, Callable

from kiro_crew import platform_compat
from kiro_crew.subprocess_utf8 import UTF8_TEXT

logger = logging.getLogger("kiro_crew.dashboard.port_reclaim")

# Reclaim outcomes (returned by :func:`reclaim_stale_gateway_port`).
NO_HOLDER = "no_holder"          # port already free (race) — nothing to do
UNAVAILABLE = "unavailable"      # cannot determine/verify holder (lsof/ps missing)
FOREIGN_HOLDER = "foreign_holder"  # held by a non-KiroCrew process — never touched
HEALTHY_PEER = "healthy_peer"    # held by a live, responsive gateway — never touched
BOOTING_PEER = "booting_peer"    # held by a young gateway still in its boot pass — never touched
RECLAIMED = "reclaimed"          # stale gateway terminated; port should now be free
RECLAIM_FAILED = "reclaim_failed"  # holder identified as stale but could not be killed

#: A silent holder younger than this is read as a gateway still in its boot
#: pass, not a wedged one. The boot pass (app-backend spawns, then the runner's
#: startup hooks) holds the port reserved but unanswered; two minutes covers a
#: slow host's pass with room to spare. The cost of a wrong guess is bounded: a
#: young gateway that really is wedged is reclaimed by the first relaunch after
#: it ages past this, and a wedged fork is never spared (one thread, see
#: :func:`_holder_is_booting_peer`).
BOOTING_PEER_MAX_AGE_SECS = 120.0


def _holder_age_secs(pid: int) -> float | None:
    """Seconds since *pid* started, or ``None`` when it cannot be read."""
    from kiro_crew.session_pid import _pid_age_seconds

    return _pid_age_seconds(pid)


def _holder_is_booting_peer(
    pid: int,
    holder_age: Callable[[int], float | None],
    thread_count: Callable[[int], int | None],
) -> bool:
    """True when silent holder *pid* looks like a gateway still booting.

    Young AND not a single-threaded fork. An unreadable age is not read as
    young: that is what an exited or recycled pid shows, and the identity
    re-check before signalling already guards that case. An unreadable thread
    count (every platform but Linux) leaves the age to decide alone.
    """
    age = holder_age(pid)
    if age is None or age >= BOOTING_PEER_MAX_AGE_SECS:
        return False
    return thread_count(pid) != 1


def _listeners_on_port(port: int) -> list[int] | None:
    """PIDs holding a ``LISTEN`` socket on *port*.

    Returns the (de-duplicated) list of PIDs, an empty list when nothing is
    listening, or ``None`` when the lookup tool is unavailable so the caller can
    fall back to plain wait/retry instead of guessing. POSIX uses ``lsof``;
    Windows has no ``lsof`` and parses ``netstat -ano`` through
    ``platform_compat.find_listening_pids`` instead.
    """
    if platform_compat.IS_WINDOWS:
        # ``find_listening_pids`` folds a missing tool into an empty list, so
        # distinguish "netstat absent" (None -> wait/retry) from "genuinely no
        # listener" ([]), mirroring the lsof-missing branch below.
        if not platform_compat.listening_pid_tool_available():
            return None
        return platform_compat.find_listening_pids(port)
    # Resolve lsof from the trusted system directories, never from PATH: a
    # same-uid-writable dir leading PATH could otherwise substitute the tool
    # whose output decides which PIDs get signalled.
    lsof_bin = platform_compat.trusted_system_bin("lsof")
    if lsof_bin is None:
        return None
    try:
        out = subprocess.check_output(
            [lsof_bin, "-ti", f"TCP:{port}", "-sTCP:LISTEN"],
            **UTF8_TEXT,
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).strip()
    except FileNotFoundError:
        return None
    except subprocess.TimeoutExpired:
        # A wedged lsof is as useless as a missing one — degrade to wait/retry.
        return None
    except subprocess.CalledProcessError:
        # lsof exits non-zero when nothing matches the filter.
        return []
    return list(dict.fromkeys(int(p) for p in out.splitlines() if p.strip().isdigit()))


async def _probe_gateway_healthy(port: int, timeout: float) -> bool:
    """Return ``True`` iff ``127.0.0.1:port`` answers an HTTP request in time."""
    return await _probe_host("127.0.0.1", port, timeout)


async def _probe_v6_loopback_healthy(port: int, timeout: float) -> bool:
    """Return ``True`` iff ``[::1]:port`` answers an HTTP request in time."""
    return await _probe_host("::1", port, timeout)


def _holder_reaches_v6_loopback(port: int, pids: list[int]) -> bool | None:
    """True when one of *pids*' own LISTEN sockets on *port* takes ``::1``.

    A gateway bound to ``::`` sets ``IPV6_V6ONLY``; its ``127.0.0.1`` second
    listener is best-effort and may be missing, so ``::1`` is the address its
    primary always answers on. Probing ``::1`` is credited to *pids* only
    when their own socket is the one that probe lands on, so a different
    program listening there cannot vouch for a stale holder. ``None`` when the
    listener lookup did not complete, so the answer is unknown.
    """
    from kiro_crew.gateway_lock import _listener_reaches

    listeners, completed = platform_compat.probe_port_listeners(port)
    if not completed:
        return None
    wanted = set(pids)
    return any(
        _listener_reaches(listener, "::1") for listener in listeners if listener.pid in wanted
    )


async def _probe_host(host: str, port: int, timeout: float) -> bool:
    """Return ``True`` iff ``host:port`` answers an HTTP request in time.

    A plain TCP connect is insufficient: a wedged gateway's kernel still
    ``accept()``s the connection even though the (blocked) loop never replies,
    so connect-success would misclassify a wedge as healthy. We therefore send a
    minimal request and require an ``HTTP/`` status line back within *timeout*.
    Every step is bounded — including the teardown ``wait_closed`` — so this
    probe can never itself wedge on a half-dead socket (the very failure mode
    the loop watchdog exists to catch).
    """
    try:
        # Probe loopback deliberately: we only ever want to check the *local*
        # instance — never an external NIC.
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        writer.write(b"GET / HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        await asyncio.wait_for(writer.drain(), timeout)
        data = await asyncio.wait_for(reader.read(16), timeout)
        return data[:5] == b"HTTP/"
    except (OSError, asyncio.TimeoutError):
        return False
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout)
        except (OSError, asyncio.TimeoutError):
            pass


async def _wait_all_exited(
    pids: list[int],
    timeout: float,
    poll: float,
    pid_exited: Callable[[int], bool],
) -> bool:
    """Poll until every pid in *pids* has exited or *timeout* elapses."""
    loops = max(1, int(timeout / poll))
    for _ in range(loops):
        if all(pid_exited(p) for p in pids):
            return True
        await asyncio.sleep(poll)
    return all(pid_exited(p) for p in pids)


async def _terminate_pids(
    pids: list[int],
    *,
    term_wait: float = 3.0,
    kill_wait: float = 2.0,
    poll: float = 0.1,
) -> bool:
    """SIGTERM *pids*, escalating to SIGKILL, and report whether all exited.

    Returns ``False`` immediately if we lack permission to signal a holder (the
    caller then surfaces a clear "run with sudo" style failure rather than
    silently looping).
    """
    from kiro_crew.cli_server import _pid_exited

    async def _signal(pid: int, sig: int) -> bool:
        if platform_compat.IS_WINDOWS:
            # No POSIX signals for a detached console-less gateway. taskkill /T
            # (kill_process_tree) reaps the gateway's kiro-cli / MCP children too
            # — a single-PID kill would orphan them and leak trees. Mirrors the
            # Windows branch of `kirocrew stop`. Awaited, because taskkill and the
            # walk after it block, and this runs on the gateway's event loop.
            try:
                await platform_compat.kill_process_tree_async(pid, sig)
            except ProcessLookupError:
                pass  # already gone — success for our purposes
            except PermissionError:
                return False
            except OSError as exc:
                # Generic tree-kill failure (taskkill itself, or a drain that left
                # tree members unconfirmed) — re-check liveness rather than
                # guessing denied vs already-exited.
                if platform_compat.pid_exists(pid):
                    return False
                logger.warning(
                    "Stale gateway pid %d is gone, but its process-tree kill reported: %s",
                    pid,
                    exc,
                )
            return True
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass  # already gone — success for our purposes
        except PermissionError:
            return False
        return True

    for pid in pids:
        if not await _signal(pid, platform_compat.SIGTERM):
            return False
    if await _wait_all_exited(pids, term_wait, poll, _pid_exited):
        return True

    # Escalate to SIGKILL for any survivor.
    for pid in pids:
        if not _pid_exited(pid) and not await _signal(pid, platform_compat.SIGKILL):
            return False
    return await _wait_all_exited(pids, kill_wait, poll, _pid_exited)


def _describe_holders(pids: list[int]) -> str:
    """Render *pids* with their thread counts, for an actionable log line.

    Thread count is what separates a running gateway (dozens of threads) from a
    **wedged fork** of one -- a child forked before ``exec`` carries exactly the
    one thread that called ``fork()``. By the time we get here the caller already
    holds this home's ``gateway.lock``, so a single-threaded holder of the port
    is provably an orphan of a dead gateway, and naming it is the whole
    difference between a message a user can act on and one they cannot.
    """
    parts: list[str] = []
    for pid in pids:
        threads = platform_compat.process_thread_count(pid)
        if threads is None:
            parts.append(str(pid))
        elif threads == 1:
            parts.append(f"{pid} (1 thread — a wedged fork, not a gateway)")
        else:
            parts.append(f"{pid} ({threads} threads)")
    return ", ".join(parts)


async def reclaim_stale_gateway_port(
    port: int,
    *,
    list_listeners: Callable[[int], list[int] | None] = _listeners_on_port,
    is_kirocrew: Callable[[int], bool] | None = None,
    probe_healthy: Callable[[int, float], Awaitable[bool]] = _probe_gateway_healthy,
    probe_v6_healthy: Callable[[int, float], Awaitable[bool]] = _probe_v6_loopback_healthy,
    holder_reaches_v6: Callable[[int, list[int]], bool | None] | None = None,
    terminate: Callable[[list[int]], Awaitable[bool]] | None = None,
    holder_age: Callable[[int], float | None] | None = None,
    thread_count: Callable[[int], int | None] | None = None,
    probe_timeout: float = 2.0,
    identity_timeout: float = 5.0,
    log: logging.Logger = logger,
) -> str:
    """Reclaim *port* iff it is held by a stale/unresponsive KiroCrew gateway.

    Returns one of the module-level outcome constants. Only :data:`RECLAIMED`
    (and, transiently, :data:`NO_HOLDER`) means the port is now bindable; the
    other outcomes leave the holder untouched and signal the caller to fall back
    to plain wait/retry.
    """
    listeners = await asyncio.to_thread(list_listeners, port)
    if listeners is None:
        log.warning(
            "Cannot identify what holds port %d (%s unavailable) — "
            "falling back to wait/retry.",
            port,
            "netstat" if platform_compat.IS_WINDOWS else "lsof",
        )
        return UNAVAILABLE
    if not listeners:
        # Freed between the failed bind and this probe — the retry will succeed.
        return NO_HOLDER

    # Resolve the identity check (structural command-line match — the same gate
    # as `kirocrew stop`). Bound to an explicit non-Optional local so the call
    # sites below type-check cleanly.
    #
    # argv stays the gate here: this path SIGKILLs, and no other proof exists. The caller already holds this home's gateway.lock, so the lock
    # cannot vouch for the holder, and the holder is reclaimed only because it
    # does not answer, so it proved nothing over HTTP either.
    checker: Callable[[int], bool]
    if is_kirocrew is not None:
        checker = is_kirocrew
    else:
        try:
            from kiro_crew.cli_server import _is_kirocrew_process
        except Exception:  # pragma: no cover - import shape is stable
            log.warning(
                "Cannot load gateway identity check — not reclaiming port %d.", port
            )
            return UNAVAILABLE
        checker = _is_kirocrew_process

    # ``lsof``/``ps`` can stall for seconds (fd enumeration, stale NFS/socket
    # entries). Run the identity filter off the event loop AND cap it with
    # ``identity_timeout``: the shared ``_is_kirocrew_process`` shells out to
    # ``ps`` with no timeout of its own, so a wedged ``ps`` would otherwise hang
    # the worker thread and leave reclaim unresolved. On timeout we degrade to
    # UNAVAILABLE (fall back to wait/retry) rather than block startup.
    try:
        kiro_pids = await asyncio.wait_for(
            asyncio.to_thread(
                lambda: list(dict.fromkeys(pid for pid in listeners if checker(pid)))
            ),
            timeout=identity_timeout,
        )
    except FileNotFoundError:
        log.warning(
            "Cannot verify holder of port %d (ps unavailable) — not reclaiming.", port
        )
        return UNAVAILABLE
    except asyncio.TimeoutError:
        log.warning(
            "Identity check (ps) for port %d did not complete within %.0fs "
            "(possibly a wedged/stale-NFS ps) — not reclaiming.",
            port,
            identity_timeout,
        )
        return UNAVAILABLE

    if not kiro_pids:
        log.error(
            "Port %d is held by a non-KiroCrew process (pid %s) — refusing to "
            "terminate it. Free the port or choose another with --port.",
            port,
            _describe_holders(listeners),
        )
        return FOREIGN_HOLDER

    healthy = await probe_healthy(port, probe_timeout)
    if not healthy:
        reaches_v6 = holder_reaches_v6 or _holder_reaches_v6_loopback
        try:
            on_v6 = await asyncio.wait_for(
                asyncio.to_thread(reaches_v6, port, kiro_pids), timeout=identity_timeout
            )
        except asyncio.TimeoutError:
            on_v6 = None
        if on_v6 is None:
            # Unknown is not "not on ::1": a healthy v6-only holder would be
            # killed on a guess, so fall back to wait/retry instead.
            log.warning(
                "Cannot read which addresses the holder of port %d listens on — "
                "not reclaiming.",
                port,
            )
            return UNAVAILABLE
        if on_v6:
            healthy = await probe_v6_healthy(port, probe_timeout)
    if healthy:
        log.error(
            "Port %d is owned by a live, responsive KiroCrew gateway (pid %s) — "
            "not reclaiming. Stop it with `kirocrew stop` or use a different port.",
            port,
            kiro_pids,
        )
        return HEALTHY_PEER

    # Re-verify identity immediately before signalling to shrink the TOCTOU /
    # PID-reuse window opened by the health probe: if a stale holder exited and
    # the OS recycled its PID, drop it rather than signal an unrelated process.
    # Same timeout cap as the initial filter so a wedged ps here cannot hang.
    try:
        kiro_pids = await asyncio.wait_for(
            asyncio.to_thread(lambda: [pid for pid in kiro_pids if checker(pid)]),
            timeout=identity_timeout,
        )
    except (FileNotFoundError, asyncio.TimeoutError):
        log.warning(
            "Pre-signal identity re-check for port %d could not complete — "
            "not reclaiming.",
            port,
        )
        return UNAVAILABLE
    if not kiro_pids:
        return NO_HOLDER

    # A booting gateway holds its port reserved and silent for its whole boot
    # pass, so the failed probe above cannot tell it from a wedged one. Spare
    # every holder when any of them is young: killing the rest would not free a
    # port the booting peer still holds.
    age_of = holder_age if holder_age is not None else _holder_age_secs
    threads_of = (
        thread_count if thread_count is not None else platform_compat.process_thread_count
    )
    try:
        booting = await asyncio.wait_for(
            asyncio.to_thread(
                lambda: [
                    pid
                    for pid in kiro_pids
                    if _holder_is_booting_peer(pid, age_of, threads_of)
                ]
            ),
            timeout=identity_timeout,
        )
    except asyncio.TimeoutError:
        log.warning(
            "Age check for the holder of port %d did not complete — not reclaiming.",
            port,
        )
        return UNAVAILABLE
    if booting:
        log.error(
            "Port %d is held by a Kiro Crew gateway that is still starting (pid %s) "
            "— not reclaiming. Stop it with `kirocrew stop` or use a different port.",
            port,
            _describe_holders(booting),
        )
        return BOOTING_PEER

    if terminate is None:
        terminate = _terminate_pids
    log.warning(
        "Port %d is held by an unresponsive KiroCrew gateway (pid %s) left by an "
        "unclean exit — terminating it to reclaim the port.",
        port,
        _describe_holders(kiro_pids),
    )
    ok = await terminate(kiro_pids)
    if ok:
        log.warning("Reclaimed port %d from stale gateway (pid %s).", port, kiro_pids)
        return RECLAIMED
    # Deferred like the cli_server imports above: the CLI modules import the
    # dashboard, so a top-level import here would be circular.
    from kiro_crew.cli_server_stop import _force_stop_command

    log.error(
        "Failed to terminate stale gateway (pid %s) on port %d — you may need to "
        "kill it manually: %s",
        _describe_holders(kiro_pids),
        port,
        _force_stop_command(kiro_pids),
    )
    return RECLAIM_FAILED
