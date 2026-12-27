"""The daemon's periodic liveness and reclamation sweeps.

Idle eviction, backend temp reclamation, the two self-exit watches (the listening
socket's path and the owning gateway's PID), and the heartbeat that probes stub
transports and pooled backends. Each sweep runs until the daemon's
``stop_event`` is set or ``run_gatewayd`` cancels it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from kiro_crew.atomic_write import atomic_write
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.executors import maintenance_executor
from kiro_crew.mcp_gateway import backend_record, hazards, lifecycle_log, temp_result_copy
from kiro_crew.mcp_gateway.daemon import logger
from kiro_crew.mcp_gateway.pool import BackendPool
from kiro_crew.metrics.provider import recheck_consent

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway import gatewayd as facade
else:
    from kiro_crew.mcp_gateway.daemon import facade


# Interval between per-backend heartbeat sweeps. A backend
# that is gone, or wedged with an in-flight request outstanding past
# ``backend.HEARTBEAT_TIMEOUT_SECS``, is recycled on the next sweep. 60s
# balances recovery latency against ping overhead; the first sweep fires one
# interval after startup so short-lived runs (tests) never trigger it.
_HEARTBEAT_SWEEP_INTERVAL_SECS = 60.0


async def _idle_sweeper(
    pool: BackendPool,
    idle_timeout_secs: int,
    interval: float,
    stop_event: asyncio.Event,
    keep_alive_servers: frozenset[str] = frozenset(),
) -> None:
    """Periodically drop idle backends from ``pool`` until ``stop_event``
    is set. One sweep per ``interval`` seconds; sweeps themselves are
    non-blocking. For each launch of ``keep_alive_servers``
    (``PoolKey.without_build``), the build a stub attached to last is never
    dropped for being idle (``mcp_gateway.keep_alive_servers``).
    """
    try:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break  # stop_event fired — exit cleanly
            except asyncio.TimeoutError:
                pass
            try:
                evicted = await pool.evict_idle(
                    idle_timeout_secs, keep_alive_servers=keep_alive_servers
                )
                if evicted:
                    logger.debug("idle sweep evicted %d backends", evicted)
                if runtime_fabric_on():
                    # A per-chat copy started only for a handshake and lists ends
                    # once idle, as the lazy launcher's server does.
                    from kiro_crew.mcp_gateway import http_per_chat  # noqa: PLC0415

                    http_per_chat.stop_idle_copies()
            except Exception:  # pragma: no cover — defensive
                logger.exception("idle sweep failed; continuing")
    except asyncio.CancelledError:
        pass


async def _telemetry_consent_sweeper(interval: float, stop_event: asyncio.Event) -> None:
    """Re-read telemetry consent once per ``interval`` so a change is applied.

    The recorder re-reads ``telemetry.enabled`` only from inside
    ``get_recorder()``, and in this daemon that is otherwise called only when a
    backend is acquired. The observable gauges keep exporting from the reader's
    own thread, so an idle daemon would never notice a withdrawal.

    Each tick FORCES a recheck (``recheck_consent``) rather than calling
    ``get_recorder()``: that one rechecks only once a full window has passed
    since the worker's last stamp, which lands after the tick that started the
    read, so a tick per window would re-read only every other tick. A forced
    tick bounds a withdrawal at ``interval`` plus the read; gatewayd ticks at
    half the provider's window. The read and any rebuild run on the provider's
    worker thread, never on the loop.
    """
    try:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass
            try:
                recheck_consent()
            except Exception:  # telemetry must never break the daemon
                logger.debug("telemetry consent recheck failed", exc_info=True)
    except asyncio.CancelledError:
        pass


async def _backend_tmp_sweeper() -> None:
    """Reclaim per-process backend temp dirs whose owner is dead AND whose content is idle.

    Deletion deliberately lives ONLY here, never on a shutdown path, because a
    launcher's exit is not proof its process tree is gone (see ``backend_tmp``).
    The first pass runs at task start (the same boot posture as the spool sweep),
    then hourly; offloaded and best-effort.

    Each later pass also removes the files and copied folders in ``mcp_spill/``
    older than 24 h. ``run_gatewayd`` does that itself at start, so they come
    after the sleep. One that fails does not hold up the other.
    """
    old_results = (facade.cleanup_old_spill_files, temp_result_copy.cleanup_spill_copy_folders)
    while True:
        try:
            await asyncio.to_thread(facade.sweep_all_backend_tmp)
        except Exception:
            logger.debug("backend-tmp: sweep failed", exc_info=True)
        await asyncio.sleep(3600)
        for cleanup in old_results:
            try:
                await asyncio.get_running_loop().run_in_executor(maintenance_executor(), cleanup)
            except Exception:
                logger.debug("spill cleanup failed", exc_info=True)


#: Consecutive missing-socket observations required before the daemon
#: self-exits. A single stat is not trusted: a transient tmpfs/NFS hiccup
#: must not kill a healthy daemon, so only an uninterrupted run of misses
#: counts as proof of unreachability.
_SOCKET_LIVENESS_MISSES = 3

#: How often the daemon confirms its owning gateway is still the process
#: that spawned it. Coarse on purpose: a stat of one /proc entry, and a
#: dead owner costs nothing but idle pooled backends until the next probe.
_OWNER_LIVENESS_INTERVAL_SECS = 15.0

#: Consecutive owner-gone observations before self-exit. Two, not one: the
#: start-time read and the pid-exists read are separate syscalls, and a
#: transient EACCES/EIO between them must not end a serving daemon.
_OWNER_LIVENESS_MISSES = 2


async def _owner_liveness_sweeper(
    owner_pid: int,
    baseline: Optional[str],
    owner_gone: bool,
    interval: float,
    stop_event: asyncio.Event,
) -> None:
    """Self-exit when the gateway that spawned this daemon is gone.

    ``owner_pid`` is the PID the launcher passed on argv. ``baseline`` is its
    start time, which ``run_gatewayd`` reads ONCE before the bind, and every
    probe compares against it: a PID number is recycled by the kernel, so
    ``pid_exists`` alone would let a daemon keep running for whatever
    unrelated process later took its owner's number. ``owner_gone`` is read
    only when ``baseline`` is None: ``run_gatewayd`` sets it, also before the
    bind, when ``pid_exists`` found no owner.

    Fail-safe rules mirror :func:`_socket_liveness_sweeper`: a start time that
    was unreadable *while the owner still existed* disables the check (nothing
    to compare against, and refusing to serve would be worse than serving one
    generation too long); an owner that was conclusively **gone** before the
    bind takes the graceful drain path immediately, because "unreadable" then
    means gone rather than unknown; a probe that cannot read the start time is
    inconclusive and neither counts nor resets;
    :data:`_OWNER_LIVENESS_MISSES` consecutive conclusive misses set
    ``stop_event``, which is the graceful drain path.
    """
    if baseline is None:
        # No baseline has two causes that need OPPOSITE answers, and treating
        # them alike is what let a daemon outlive its owner. The owner can be
        # gone before the bind, and the daemon then binds and serves anyway.
        # Disabling the check there retired the only mechanism that would ever
        # have ended this daemon, so it served an owner that had already exited
        # until something killed it from outside. Both answers come from reads
        # made before the bind: a ``pid_exists`` read here could land after a
        # caller was served, saw a live owner die and sent an orphan stand-down,
        # and would stop the daemon under that caller.
        if owner_gone:
            logger.warning(
                "gatewayd: owning gateway pid %d was already gone before the bind; "
                "this daemon serves no live gateway -- initiating graceful "
                "self-shutdown",
                owner_pid,
            )
            stop_event.set()
            return
        logger.warning(
            "gatewayd: owner pid %d is alive but has no readable start time; the "
            "owner-liveness check is disabled for this daemon",
            owner_pid,
        )
        return
    misses = 0
    try:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass
            alive = await asyncio.to_thread(facade._pid_exists, owner_pid)
            if alive:
                now = await asyncio.to_thread(facade._get_process_start_id, owner_pid)
                if now is None:
                    continue  # inconclusive: neither a miss nor a reset
                if now == baseline:
                    misses = 0
                    continue
            misses += 1
            if misses >= _OWNER_LIVENESS_MISSES:
                logger.warning(
                    "gatewayd: owning gateway pid %d is gone (%s); this daemon serves "
                    "no live gateway and would only be adopted by a newer one running "
                    "different code -- initiating graceful self-shutdown",
                    owner_pid,
                    "pid recycled" if alive else "process exited",
                )
                stop_event.set()
                break
    except asyncio.CancelledError:
        raise


async def _socket_liveness_sweeper(
    socket_path: Path,
    interval: float,
    stop_event: asyncio.Event,
) -> None:
    """Self-exit when the daemon's own listening socket path disappears.

    The daemon is spawned with ``start_new_session=True``, making it a
    session and process-group leader: when its launcher dies without
    signalling it, no ``killpg`` from the launcher's tree can reach it and it
    stays resident forever. The one unreachability signal observable from
    inside is the listening socket path this daemon created at bind — once
    that path is gone, no stub can ever connect again, so the process is
    provably useless regardless of who launched it. Exiting through
    ``stop_event`` takes exactly the graceful drain path SIGTERM takes:
    in-flight work drains and every pooled backend is shut down.

    Fail-closed rules:

    * The caller arms this task only AFTER a successful bind — before that,
      an absent path is a startup race, not unreachability.
    * Only ``FileNotFoundError`` (ENOENT) counts as a miss. Any other stat
      failure (EACCES, EIO, …) is inconclusive: it neither counts toward
      exit nor resets an in-progress miss streak.
    * :data:`_SOCKET_LIVENESS_MISSES` CONSECUTIVE misses are required; a
      successful stat resets the streak.
    * POSIX-only — a Windows named pipe has no directory entry to observe,
      so the caller never creates this task there.
    """
    misses = 0
    try:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break  # stop_event fired — exit cleanly
            except asyncio.TimeoutError:
                pass
            try:
                await asyncio.to_thread(os.stat, socket_path)
                misses = 0
            except FileNotFoundError:
                misses += 1
                if misses >= _SOCKET_LIVENESS_MISSES:
                    logger.warning(
                        "gatewayd socket %s missing for %d consecutive checks — "
                        "no stub can reach this daemon again; initiating "
                        "graceful self-shutdown",
                        socket_path,
                        misses,
                    )
                    stop_event.set()
                    break
            except OSError:
                logger.debug(
                    "socket liveness probe inconclusive for %s",
                    socket_path,
                    exc_info=True,
                )
    except asyncio.CancelledError:
        pass


async def _backend_record_writer(pool: BackendPool, path: Path, interval: float) -> None:
    """Keep ``path`` (``<socket>.backends``) naming every backend ``pool`` holds.

    The supervising manager and the next daemon reap from this record when a
    daemon dies without draining (:mod:`backend_record`), so it is rewritten as
    soon as the pool's live set changes (``pool.live_set_changed``): a backend is
    on record as soon as the pool holds it. Changes that land together cost
    one write, and an unchanged record is not rewritten. The write runs off the
    event loop and replaces the file whole, so a failed one leaves the previous
    record in place; it is retried every ``interval``.
    """
    if runtime_fabric_on():
        # The fabric's record also names each per-chat copy's scope unit, and a copy's
        # start waits for the write that names it (``backend_record.publish``).
        return await backend_record.write_loop(pool, path, interval, atomic_write)
    written: Optional[str] = None
    try:
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(pool.live_set_changed.wait(), timeout=interval)
            pool.live_set_changed.clear()
            # Each pid carries the start id its backend captured at spawn, so a
            # reap from this record cannot signal a recycled pid.
            record = backend_record.render(pool.live_backend_identities())
            if record != written:
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(atomic_write, path, record)
                    written = record
    except asyncio.CancelledError:
        pass


async def _heartbeat_sweeper(
    pool: BackendPool,
    interval: float,
    stop_event: asyncio.Event,
) -> None:
    """Probe stub transports and every pooled backend once per ``interval``,
    until ``stop_event`` is set.

    Two independent responsibilities, in this order:

    1. **Stub transports** (:func:`_probe_stub_transports`) -- write a keepalive
       to every live stub connection. A half-open transport is invisible to the
       parked reader and surfaces only on a write, so without this probe a stub
       that died mid-session never detaches and its backend's refcount never
       reaches 0 -- putting it permanently out of reach of the idle sweep. A
       failed write cancels that stub's handler, whose teardown detaches it.
    2. **Backends** -- :meth:`Backend._heartbeat_once` classifies each one:

    * ``"gone"`` / ``"wedged"`` -- the classify call has already errored every
      attached stub (via ``_broadcast_backend_gone``); the sweeper evicts the
      backend from the pool, shuts it down, and records the death against the
      circuit breaker so a crash loop trips it.
    * ``"alive"`` -- record a healthy signal that closes any OPEN breaker for
      the server.
    * ``"idle"`` -- left untouched; the idle sweeper owns eviction.

    Each sweep then names any session claim whose stubs never registered
    (:func:`identity._warn_unmatched_claims`).

    The first sweep fires one full ``interval`` after startup, so short-lived
    runs (tests) never trigger the periodic logic.
    """
    try:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break  # stop_event fired — exit cleanly
            except asyncio.TimeoutError:
                pass
            try:
                now = time.monotonic()
                # Probe stub transports FIRST. A dead stub detected here
                # detaches on this same sweep, so the backend sweep below and
                # the idle sweep see the corrected refcount immediately rather
                # than one interval late.
                try:
                    await facade._probe_stub_transports()
                except Exception:  # pragma: no cover — defensive
                    logger.exception("stub transport probe crashed")
                for key, backend in await pool.snapshot():
                    try:
                        state = await backend._heartbeat_once(now)
                    except Exception:  # pragma: no cover — defensive
                        logger.exception("heartbeat probe crashed for %s", key.human_readable())
                        continue
                    if state in ("gone", "wedged"):
                        pool.note_backend_death(key.stable_hash(), now - backend.created_at)
                        evicted = await pool.evict(key, expected=backend)
                        if evicted is not None:
                            # Tracked, so the record keeps it until it is down.
                            await asyncio.shield(pool.spawn_shutdown(evicted))
                        logger.warning(
                            "heartbeat recycled %s backend pool=%s %s",
                            state,
                            key.human_readable(),
                            backend.lifecycle_fields(
                                "backend_gone",
                                lifecycle_log.heartbeat_recycle_reason(
                                    state, backend.process.returncode
                                ),
                            ),
                        )
                    elif state == "alive":
                        pool.note_backend_healthy(key.stable_hash())
                # Reap draining backends (blue-green cutover) whose refcount
                # hit 0 or whose deadline expired.
                reaped = await pool.reap_draining()
                for backend in reaped:
                    logger.info(
                        "heartbeat reaped draining backend server=%s pid=%s "
                        "refcount=%d (credential-rotation cutover)",
                        backend.pool_key.server_name,
                        backend.pid,
                        backend.refcount,
                    )
                # Persist any per-client behaviour observed since the last
                # sweep. Offloaded: it is otherwise a synchronous file write on
                # the event loop. Cheap when nothing was observed (the flush is a
                # no-op unless the in-memory ledger is dirty).
                await asyncio.to_thread(hazards.flush_sink)
                facade._warn_unmatched_claims(now)
            except Exception:  # pragma: no cover — defensive
                logger.exception("heartbeat sweep failed; continuing")
    except asyncio.CancelledError:
        pass
    finally:
        # The periodic flush above only persists what was observed before the
        # last tick. A clean shutdown cancels this task, so anything observed in
        # the final interval would be lost — and a hazard is the strongest
        # evidence the system has, so losing one means a server that misbehaved
        # keeps its recommendation until it misbehaves again. Shutdown is the
        # ordinary path here, not the exceptional one, so it flushes as well.
        with contextlib.suppress(Exception):
            await asyncio.to_thread(hazards.flush_sink)
