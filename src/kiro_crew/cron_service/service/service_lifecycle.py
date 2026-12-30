"""Start and stop the cron service: the async factory, the timer's start and the shutdown.

:meth:`~kiro_crew.cron.CronService.create` builds the service off the event loop and
moves an unreadable store aside under the store lock; ``start`` loads the jobs, runs
the loop-stall breaker and arms the timer; ``stop`` cancels the reaper, the timer and
every run, saves the run records and removals the store lock refused, and waits, bounded, for the
notices of the runs it interrupted.

Each function here is a :class:`~kiro_crew.cron.CronService` member: the class binds
it by name, so it reads and writes the service's own state on the instance, and a
patch of the member on the class or on an instance reaches every caller. A name
tests patch on :mod:`kiro_crew.cron`, or one that module defines, is read through
it on each call (``seams``).

Instance fields written: ``_loop``, ``_reaper_task``, ``_running``, ``_timer_task``,
``quarantined_store``.

Instance fields read: ``_held_run_records``, ``_history``, ``_interrupt_alerts``, ``_jobs``,
``_load_failed``, ``_path``, ``_pending_removals``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Awaitable, Callable

from kiro_crew import host_timezone
from kiro_crew.cron_service.model import CronJob
from kiro_crew.cron_service.store import (
    CronStoreBusy,
    quarantine_dir,
    quarantine_unreadable_store,
)
from kiro_crew.cron_service.store_location import CronStoreMigrationError

if TYPE_CHECKING:
    from kiro_crew.cron import CronService

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")


# ── Lifecycle ──


async def create(
    cls: type[CronService],
    base_dir: Path | None = None,
    on_job: Callable[[CronJob], Awaitable[str | None]] | None = None,
    *,
    quarantine_unreadable: bool = False,
) -> "CronService":
    """Async factory for event-loop contexts (the gateway).

    Equivalent to ``CronService(...)`` but SAFE to call from a running
    event loop: the plain constructor performs its initial ``_load()`` —
    a whole-file ``read_bytes()`` + blake2b hash of ``crons.json`` —
    synchronously, which would block the sole gateway loop (chat, WS,
    timers, heartbeat) during async startup. This factory constructs with
    ``_defer_initial_load=True`` (so the constructor does no store I/O) and
    then runs that initial ``_load()`` in a worker thread via
    ``asyncio.to_thread``. ``_running`` is still ``False`` at this point, so
    ``_load()`` arms no timer — running it off-loop is safe.

    Genuinely-sync, loop-less processes (CLI, MCP server, apps SDK, tests)
    must keep using the plain constructor, which loads inline.

    ``quarantine_unreadable`` is for gateway startup. A store that failed to
    load refuses every write, and startup writes to it (app cron cleanup), so
    a corrupt file stopped the gateway from serving at all. With the flag, an
    unparseable file is renamed aside -- never rewritten or deleted -- and the
    store reloads as missing: empty and writable. :attr:`quarantined_store`
    then names the copy so the caller can tell the user where the jobs are.
    """
    self = cls(base_dir=base_dir, on_job=on_job, _defer_initial_load=True)
    # Bind to the gateway loop so off-loop mutation paths (async mutators'
    # worker cores, app-hook/SDK calls offloaded via asyncio.to_thread) can
    # re-arm the timer thread-safely — see _arm_timer / __init__ _loop.
    self._loop = asyncio.get_running_loop()
    await asyncio.to_thread(self._load)
    if quarantine_unreadable and self._load_failed:
        self.quarantined_store = await asyncio.to_thread(self._quarantine_unreadable_locked)
    # Resolve history usability off the loop too (deferred in __init__).
    await asyncio.to_thread(self._history.prepare)
    return self


def _quarantine_unreadable_locked(self: CronService) -> Path | None:
    """Rename an unparseable store aside under the store lock and reload."""
    try:
        with self._file_lock():
            moved = quarantine_unreadable_store(self._path)
            if moved is not None:
                self._load()
    except (CronStoreBusy, OSError, CronStoreMigrationError):
        # The startup this exists to rescue must not fail on the lock itself (busy, or an
        # unwritable lock file) or on an old-location store that could not be moved yet:
        # keep the refusing store as-is.
        logger.warning("Could not lock the cron store; leaving the unreadable store in place")
        return None
    if moved is not None:
        logger.warning(
            "Cron store %s could not be parsed; moved it to %s and started with an "
            "empty schedule. Run `kirocrew doctor` for how to restore it.",
            self._path,
            moved,
        )
    return moved


async def start(self: CronService) -> None:
    """Load jobs and start the timer loop.

    ``_load()`` is offloaded to a worker thread (``asyncio.to_thread``):
    ``start()`` is always awaited on the gateway event loop, and the load
    does a whole-file read+hash of ``crons.json`` — synchronous filesystem
    I/O that must never run on the loop. ``_running`` is still ``False``
    here, so the load arms no timer; ``_arm_timer()`` is called explicitly
    on the loop afterwards.
    """
    # Bind to the running loop (idempotent if create() already did) so any
    # off-loop re-arm during this service's lifetime self-heals to it.
    self._loop = asyncio.get_running_loop()
    self._stopped = False
    await asyncio.to_thread(self._load)
    # The host zone a "local" schedule follows: read once now, off the loop, so
    # the first due check and the first prompt do not run before it is known.
    # The timer's scan keeps it current from here (see _tick_scan_locked).
    await asyncio.to_thread(host_timezone.refresh_host_timezone)
    self._running = True
    # A failed load or a store moved aside lists no job though its jobs exist, so
    # the history sweep keeps every file then.
    live = None
    if not self._load_failed and self.quarantined_store is None:
        live = await asyncio.to_thread(_history_live_ids, self._path, list(self._jobs))
    await self._history.rotate_all(live)
    # BEFORE the timer is armed: a job the previous gateway died running
    # has no last_run_ts for that run, so it is due again the moment the
    # timer fires. The breaker must have paused it by then or the boot
    # re-runs the crash.
    await asyncio.to_thread(self._apply_loop_stall_breaker)
    self._arm_timer()
    logger.info("Cron service started with %d jobs", len(self._jobs))


def _history_live_ids(store: Path, jobs: list[CronJob]) -> set[str] | None:
    """The job ids whose history files the start's sweep keeps, or ``None`` to sweep none. Blocking.

    Every ``jobs[]`` row on disk counts, including one this build could not load,
    so a row fixed by hand later still finds its runs. ``None`` when the store
    cannot be read whole, when a row has no string id, or while a quarantine or
    migration copy of a store waits under ``cron-history``: those copies hold
    jobs the loaded store does not list, and the user may restore them.
    """
    held = quarantine_dir(store)
    if _has_entries(held) or _has_entries(held.parent / "migrated"):
        return None
    ids = {job.id for job in jobs}
    try:
        data = json.loads(store.read_bytes())
    except FileNotFoundError:
        return ids
    except (OSError, ValueError, RecursionError):
        return None
    records = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(records, list):
        return None
    for record in records:
        job_id = record.get("id") if isinstance(record, dict) else None
        if not isinstance(job_id, str):
            return None
        ids.add(job_id)
    return ids


def _has_entries(folder: Path) -> bool:
    """Whether *folder* lists anything; True when it cannot be listed."""
    try:
        return any(folder.iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True


async def stop(self: CronService) -> None:
    """Stop the timer loop and cancel running jobs.

    Each run cancelled before it recorded an outcome starts its notice
    (``_alert_interrupt``) as it unwinds. Those are awaited last, for at most
    ``_INTERRUPT_ALERT_WAIT_SECS``, because the gateway exits once this returns
    and a notice still in flight then reaches no one; one still running after
    the bound is cancelled.

    A script or command run's child is a process of its own, which no task cancel ends, so
    ``cron_script.end_children`` ends them beside the cancels.

    A caller's bound that cuts this stop cancels again only the runs still in
    their callback; a run already in its ``finally`` settles for as long as the
    loop runs, and one the process ends first keeps its in-flight marker, which
    the next ``start()`` files (``_file_cut_run``).
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us
    from kiro_crew import cron_script

    self._running = False
    self._stopped = True
    if self._reaper_task:
        self._reaper_task.cancel()
        try:
            await self._reaper_task
        except (asyncio.CancelledError, Exception):
            pass
        self._reaper_task = None
    if self._timer_task:
        self._timer_task.cancel()
        self._timer_task = None
    claims = [claim for claim in self._claims.values() if claim.task is not None]
    tasks = [claim.task for claim in claims if claim.task is not None]
    for claim in claims:
        claim.stopped = True
    # A thread of its own: in a shared pool the first SIGTERM could wait behind other
    # teardown work until a planned restart cuts this stop.
    ender = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cron-stop")
    children = asyncio.get_running_loop().run_in_executor(
        ender, cron_script.end_children, list(self._claims)
    )
    ender.shutdown(wait=False)
    for claim in claims:
        # One already in its finally is settling its own outcome: a cancel there
        # would end it at its marker clear, before its row and its merge.
        if not claim.settling and claim.task is not None:
            claim.task.cancel()
    if tasks:
        try:
            # Shielded: a bound that cuts this stop (the gateway's graceful budget,
            # a planned restart's) must not cancel a run again inside the finally
            # that files its row, consumes or parks it, and starts its notice.
            await asyncio.shield(asyncio.gather(*tasks, return_exceptions=True))
        except asyncio.CancelledError:
            # A run not yet settling is still in its callback's teardown, which
            # the cut ends, so the run files before the exit.
            for claim in claims:
                if not claim.settling and claim.task is not None:
                    claim.task.cancel()
            raise
    self._claims.clear()
    # A record or a removal the store lock refused is held in memory only; save it before
    # this process goes, or the next one finds the job due again.
    if self._held_run_records or self._pending_removals:
        await asyncio.to_thread(self._flush_held_run_records)
    try:
        # After the flush, which a cut must not lose to a slow child. Shielded: a cut
        # leaves the thread to send its SIGKILL.
        await asyncio.shield(children)
    except Exception:
        logger.warning("Cron: could not end the running scripts at the stop", exc_info=True)
    notices = set(self._interrupt_alerts)
    if notices:
        _, late = await asyncio.wait(notices, timeout=seams._INTERRUPT_ALERT_WAIT_SECS)
        if late:
            logger.warning("Cron: %d interrupted-run notice(s) cut at shutdown", len(late))
        for task in late:
            task.cancel()
