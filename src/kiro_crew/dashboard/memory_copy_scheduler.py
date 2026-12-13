"""The gateway's one advancer of memory copy jobs (``memory_copy_job``).

A copy keeps going after the page that started it closes: this scheduler,
started with the dashboard, copies (or forgets) each job in small steps
until it is done, or ends it with a reason when it cannot go on. A page only
sends Start and Undo and reads views.

* **Small steps, then a pause.** A copy step reads one window of the source
  (``memory_copy_source``) on a short read of its own, then writes what it
  took in one short target transaction, then the job waits ``PAUSE_SECS``
  before its next step, so the bot's own writes and recalls are never held
  for long. A copy step takes ``COPY_STEP_ROWS`` rows and an undo step
  ``UNDO_STEP_ROWS``: the largest sizes whose other writers stayed under
  ~50 ms p99 in the 22,700-row bench (an undo row costs more than a copy row).
  Before a job's first step the target's episode lookup indexes are built if
  missing (``memory_copy_job.ensure_target_indexes``), never inside Start.

* **Discovery.** At boot, once memory is prepared, and every
  ``RECONCILE_SECS`` after, it reads only the job headers of every declared
  member store through a read-only connection (``memory_copy_job.headers``),
  so finding the few jobs with work never opens every bot's memory. Routes
  wake it after a Start or an Undo, and a wake gives the job a
  turn now; the periodic pass is the backstop for a lost wake. After a gateway
  restart the first pass finds every running copy and undo, so each one
  finishes with no page open.
* **One step at a time,** on one daemon thread that exit never joins, so a
  step stuck in storage I/O cannot hold the gateway's exit, and no step runs
  on the event loop. Jobs take turns, one step each.
* **Before every step,** :func:`copy_allowed` decides, with no HTTP request,
  what the Start route checks for a person: the target is a living bot's V2
  memory that no memory provider replaces, and the source is still a living
  memory. One config read per turn (:func:`binding_snapshot`). A reason that
  holds for ``MAX_TRIES`` turns in a row ends the job with it
  (``target_unavailable``, ``source_unavailable``, ``provider_active``), so a
  config gap never leaves a row saying Copying while nothing happens. A
  delete or a restore ends a running job too (``memory_copy_job.hold_file``
  changes the store's copy epoch); every step checks the epoch in its own
  transaction, so none writes after that. A source restored or renumbered
  since Start (``memory_copy_source.moved``) ends the copy at once with
  ``source_restored``.
* **A busy store** (another writer holds a write lock) is never a failure: the
  step is tried again after ``BUSY_SECS``, for as long as it takes. Any other
  error is a failed try, tried again after 1 s, then 2 s; the third in a row
  (``MAX_TRIES``) ends the job: ``source_gone`` when the source database could
  not be opened or read, ``disk_full`` for a full disk, else
  ``repeated_error``. From then on only that end is tried, on the run that
  failed, never another step; a target that will not open takes that end in
  its file (``end_run_in_file``), and when recording it fails ``MAX_TRIES``
  times, the job is left to the next discovery pass. Steps begin without
  waiting for the lock, so the bot's own turns never queue behind one. A
  gateway stop is not an end: the next start resumes.
* **Correctness is not decided here.** Every write checks phase, version and
  epoch in the transaction that writes, so a second advancer (another gateway
  on the same file) writes nothing twice; it only wastes a read.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import queue
import threading
import time
from typing import Any, Callable

from kiro_crew import memory_copy_job as jobs

logger = logging.getLogger(__name__)

#: Failed tries in a row (never a busy store) after which a job ends.
MAX_TRIES = 3
#: Waits before the next try of a job whose step failed, by failure count.
BACKOFF_SECS = (1.0, 2.0, 4.0)
#: The wait between two steps of one job.
PAUSE_SECS = 0.05
#: The wait before a step that found a store busy is tried again.
BUSY_SECS = 0.5
#: Rows one copy step writes, and one undo step forgets. Measured on a
#: 22,700-row store with a writer every 50 ms (load 10-29 on 32 cores): at 8 and
#: 4 that writer waited p99 30 / 37 ms; at 32 rows a copy step made it 65 ms,
#: and at 8 an undo step once held the lock 1.1 s.
COPY_STEP_ROWS = 8
UNDO_STEP_ROWS = 4
#: How long one turn keeps stepping one job (pausing between steps) before the
#: next turn's checks and the other jobs' turns. A turn takes one step at least.
TURN_SECS = 1.0
#: How often the headers are read again, so a lost wake cannot strand a job.
RECONCILE_SECS = 30.0
#: How often boot asks again whether memory is prepared.
READY_POLL_SECS = 1.0
#: Where a page or route finds the running scheduler.
STATE_ATTR = "memory_copy_scheduler"


class _SourceUnavailable(Exception):
    """The source could not be read for this step; the step stays pending."""


class _SourceRestored(Exception):
    """The source is not the file or rows the copy's cutoff was pinned on."""


class _Worker:
    """One daemon thread that runs calls in order. Exit never joins it.

    Not a ``ThreadPoolExecutor``: its exit hook joins every worker, and a
    group stuck in SQLite I/O would then hold the gateway's exit past its
    budget. The copy is safe to cut anywhere: a group commits or it does not.
    """

    def __init__(self) -> None:
        self._calls: queue.SimpleQueue = queue.SimpleQueue()
        # Started by the first call, so a gateway with no copy starts no thread.
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        while True:
            item = self._calls.get()
            if item is None:
                return
            future, fn, args = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001 - handed to the awaiting turn
                future.set_exception(exc)

    async def call(self, fn: Callable[..., Any], *args: Any) -> Any:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="memory-copy", daemon=True)
            self._thread.start()
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._calls.put((future, fn, args))
        return await asyncio.wrap_future(future)

    def close(self) -> None:
        if self._thread is not None:
            self._calls.put(None)


def binding_snapshot() -> tuple[Any, frozenset]:
    """The config and the set of living store names, read ONCE.

    Both :func:`copy_allowed` calls of a turn and every store of one outgoing
    poll share this, so a turn (or a poll) builds the config once instead of
    two-to-four times per group / per store (a cost cubic in the stores).
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.memory_stores import active_store_names

    config = KiroCrewConfig.load()
    return config, frozenset(active_store_names(config))


def copy_allowed(
    target: str, source: str | None, snapshot: tuple[Any, frozenset] | None = None
) -> str | None:
    """Why the next group of a copy into *target* may not run, or ``None``. No request.

    The checks the Start and Undo routes make for a person, and the
    scheduler before every group, against one :func:`binding_snapshot` (built
    here when *snapshot* is omitted). A store is living by the one binding rule
    every maintenance pass uses (``active_store_names``). Reasons:

    * ``target_unavailable`` -- the target is not a V2 store bound to a living
      bot right now (a config gap: a dropped ``owner_member_id``, two bots on
      one store). No route or group may open such a store, so the scheduler
      judges and ends it from its file alone. Transient: Undo is offered
      again once the config binds it. ``bot_deleted`` is NOT returned here;
      only the delete path (``hold_file``) sets that, so a config gap is never
      taken for a deletion.
    * ``provider_active`` -- a memory provider replaces the target's memory.
    * ``source_unavailable`` -- *source* (a copy group's source; ``None`` for an
      undo) is not Global memory and not bound to a living bot. Transient like
      the target case, so the same config gap stops a copy and a source read
      the same bounded way, not one forever and one for good.
    """
    from kiro_crew.memory_provider import resolver
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE

    config, living = snapshot if snapshot is not None else binding_snapshot()
    record = config.memory_stores.get(target)
    if target not in living or record is None or getattr(record, "memory_version", 1) != 2:
        return "target_unavailable"
    if not resolver.builtin_writes_allowed(target, config=config):
        return "provider_active"
    if source is not None and source != DEFAULT_MEMORY_STORE and source not in living:
        return "source_unavailable"
    return None


def live_check(target: str, snapshot: tuple[Any, frozenset] | None = None) -> jobs.Check:
    """The check a view's actions are computed from: :func:`copy_allowed` into
    *target* against one config read, so every action a page is offered is one
    the routes and the scheduler would accept now."""
    snap = snapshot if snapshot is not None else binding_snapshot()
    return lambda source: copy_allowed(target, source, snap)


def _outcome(result: dict) -> dict:
    """A seed result as a step's outcome for that row (``memory_copy_job.OUTCOMES``)."""
    outcome = result["outcome"]
    if outcome == "imported":
        return {"state": "copied"}
    if outcome in ("existing", "kept_own"):
        return {"state": outcome}
    if outcome == "unavailable" and result.get("code") == "source_forgotten":
        return {"state": "deleted"}
    return {"state": "failed"}


def plan_step(source_tier: Any, target_tier: Any, job: dict, limit: int) -> dict:
    """The rows *job*'s next step copies, read from the source on a short read of its own.

    Raises :class:`_SourceRestored` when the source is not the file or rows its
    cutoff was pinned on.
    """
    from kiro_crew import memory_copy_source as source

    plan, cursor = job["plan"], job["cursor"]
    if plan["mode"] == "named":
        entries = jobs.named_entries(target_tier, job, limit)
        chosen = source.named(source_tier, plan, entries)
        at = cursor["named"] + len(entries)
        return {
            "from": cursor,
            "rows": chosen["rows"],
            "cursor": {"named": at},
            "checked": at,
            "deleted": chosen["deleted"],
            "revisions": chosen.get("revisions") or {},
        }
    cutoff = plan["cutoff"]
    if source.moved(source_tier, cutoff):
        raise _SourceRestored(job["source_store"])
    tables = cutoff["tables"]
    for name, table in tables.items():
        at = cursor[name]
        if at >= table["hi"]:
            continue
        got = source.window(
            source_tier, plan, name, at, min(table["hi"], at + source.WINDOW_ROWS), limit
        )
        moved = {**cursor, name: got["reached"]}
        return {
            "from": cursor,
            "rows": got["rows"],
            "cursor": moved,
            "checked": sum(moved[key] - value["lo"] for key, value in tables.items()),
            "deleted": got["deleted"],
        }
    return {"from": cursor, "rows": [], "cursor": cursor, "checked": job["span"], "deleted": 0}


def copy_group(
    target_tier: Any, source_tier: Any, source_name: str, job: dict, limit: int = 1
) -> dict:
    """Copy *job*'s next step (at most *limit* rows) at the version it was read at.

    Runs off the loop. Builds the target's lookup indexes first when it lacks them.
    """
    from kiro_crew._sqlite_compat import sqlite3
    from kiro_crew.dashboard.handlers.memory_member import copy_source_row, read_copy_source

    jobs.ensure_target_indexes(target_tier)

    # One classifier at the read boundary: a busy/locked/I/O source is retried
    # (the step stays pending); an unreadable database (corruption, "not a
    # database") is _SourceUnavailable -> source_gone, Undo kept. A single
    # row's bad metadata is handled inside read_copy_source (that row fails).
    try:
        step = plan_step(source_tier, target_tier, job, limit)
    except sqlite3.Error as exc:
        if jobs.retryable(exc):
            raise
        raise _SourceUnavailable(source_name) from exc

    revisions = step.get("revisions") or {}

    def read_row(kind: str, identity: str) -> dict:
        try:
            # A reviewed pick is copied only as it was reviewed.
            return read_copy_source(source_tier, kind, identity, revisions.get((kind, identity)))
        except sqlite3.Error as exc:
            if jobs.retryable(exc):
                raise
            raise _SourceUnavailable(source_name) from exc

    def copy_row(kind: str, identity: str, read: dict, after: list, on_receipt: Any) -> dict:
        return _outcome(
            copy_source_row(
                target_tier,
                source_name,
                kind,
                identity,
                read,
                copy_job=job["job_id"],
                on_receipt=on_receipt,
                after_commit=after,
            )
        )

    return jobs.advance(
        target_tier, job["job_id"], job["version"], step=step, read_row=read_row, copy_row=copy_row
    )


def run_steps(step: Callable[[dict], dict], job: dict) -> dict:
    """One turn of one job, off the loop: steps with a ``PAUSE_SECS`` sleep between
    them, for ``TURN_SECS`` (one step at least), so a long copy pays the turn's
    checks and thread hops once a second instead of once a step.

    Returns the header after the last step.
    """
    end = time.monotonic() + TURN_SECS
    while True:
        after = step(job)
        if after.get("stale") or after["phase"] != job["phase"] or time.monotonic() >= end:
            return after
        # The bot's own writes and recalls take the lock between two steps.
        time.sleep(PAUSE_SECS)
        job = after


def copy_steps(target_tier: Any, source_tier: Any, source_name: str, job: dict) -> dict:
    """:func:`run_steps` of :func:`copy_group`, ``COPY_STEP_ROWS`` a step."""
    return run_steps(
        lambda head: copy_group(target_tier, source_tier, source_name, head, COPY_STEP_ROWS),
        job,
    )


def undo_steps(target_tier: Any, job: dict) -> dict:
    """:func:`run_steps` of ``memory_copy_job.undo_group``, ``UNDO_STEP_ROWS`` a step."""
    return run_steps(
        lambda head: jobs.undo_group(target_tier, head["job_id"], head["version"], UNDO_STEP_ROWS),
        job,
    )


class CopyScheduler:
    """Advances every copy job of this gateway, one group at a time. See the module."""

    def __init__(self, state: Any, *, resolve: Callable[[str], Any] | None = None) -> None:
        self._state = state
        self._resolve = resolve or self._resolve_store
        self._wake = asyncio.Event()
        #: (target, job_id) -> monotonic time before which it is not tried; insertion order
        #: is the turn order.
        self._queue: dict[tuple[str, str], float] = {}
        self._tries: dict[tuple[str, str], int] = {}
        #: The run each job had when its header was last read here.
        self._runs: dict[tuple[str, str], int] = {}
        #: Jobs whose tries ran out: ``(reason, run)`` of the stop still to record.
        self._holds: dict[tuple[str, str], tuple[str, int | None]] = {}
        #: Failed tries at recording a held stop, capped at ``MAX_TRIES``.
        self._hold_fails: dict[tuple[str, str], int] = {}
        self._worker = _Worker()
        self._task: asyncio.Task | None = None
        self._stopping = False

    async def _resolve_store(self, name: str) -> Any:
        from kiro_crew.dashboard.handlers._shared import vector_memory_for_store
        from kiro_crew.memory_stores import named_store_or_empty

        return await vector_memory_for_store(self._state, named_store_or_empty(name))

    # ── lifecycle ──────────────────────────────────────────────────────────────

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="memory-copy-scheduler")

    async def stop(self) -> None:
        """Stop admitting groups. A group in flight is not waited for: it commits or not."""
        self._stopping = True
        self._worker.close()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - exit path
                pass

    def wake(self, target: str, job_id: str) -> None:
        """A route committed a decision on this job: give it a turn now.

        Now, not at a wait an earlier turn set (a backoff): the decision is
        newer than that wait.
        """
        self._queue[(target, job_id)] = 0.0
        self._tries.pop((target, job_id), None)
        self._wake.set()

    # ── the loop ───────────────────────────────────────────────────────────────

    async def _run(self) -> None:
        from kiro_crew.memory_startup import memory_prepared

        while not self._stopping and not await asyncio.to_thread(memory_prepared):
            await asyncio.sleep(READY_POLL_SECS)
        next_scan = 0.0
        while not self._stopping:
            try:
                if time.monotonic() >= next_scan:
                    await self.discover()
                    next_scan = time.monotonic() + RECONCILE_SECS
                key = self._next_ready()
                if key is None:
                    await self._sleep(next_scan)
                    continue
                await self.turn(*key)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one bad turn never ends the scheduler
                logger.warning("memory copy scheduler turn failed", exc_info=True)
                await asyncio.sleep(READY_POLL_SECS)

    def _next_ready(self) -> tuple[str, str] | None:
        now = time.monotonic()
        for key, not_before in self._queue.items():
            if not_before <= now:
                return key
        return None

    async def _sleep(self, next_scan: float) -> None:
        now = time.monotonic()
        until = min([next_scan, *self._queue.values()]) if self._queue else next_scan
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=max(0.05, until - now))
        except asyncio.TimeoutError:
            pass

    async def discover(self) -> None:
        """Queue every job with work, from the job headers alone, and mark the
        cards of sends whose job ended (:meth:`settle_ended_sends`)."""
        found = await asyncio.to_thread(_headers_with_work)
        for target, job_id in found:
            self._queue.setdefault((target, job_id), 0.0)
        await self.settle_ended_sends()

    def _requeue(self, key: tuple[str, str], delay: float = 0.0) -> None:
        # To the back of the turn order.
        self._queue.pop(key, None)
        self._queue[key] = time.monotonic() + delay

    def _done(self, key: tuple[str, str]) -> None:
        self._queue.pop(key, None)
        self._tries.pop(key, None)
        self._runs.pop(key, None)
        self._holds.pop(key, None)
        self._hold_fails.pop(key, None)

    async def turn(self, target: str, job_id: str) -> None:
        """Give one job one turn of steps: copy, forget, or end it with a reason."""
        key = (target, job_id)
        if key in self._holds:
            return await self._hold(key)
        try:
            # One config read for this turn's checks.
            snapshot = await asyncio.to_thread(binding_snapshot)
            if await asyncio.to_thread(copy_allowed, target, None, snapshot) == (
                "target_unavailable"
            ):
                # No living bot binds the store, so it may not be opened: judged
                # from its job header, read-only, and stopped there after the tries.
                head = await asyncio.to_thread(_file_header, target, job_id)
                if head is None or head["phase"] not in ("running", "undoing"):
                    return self._done(key)
                self._runs[key] = head["run"]
                return await self._blocked(key, head, "target_unavailable")
            tier = await self._resolve(target)
            if tier is None:
                raise OSError(f"memory store {target!r} could not be opened")
            job = await self._worker.call(jobs.header, tier, job_id)
            if job is None:
                return self._done(key)
            self._runs[key] = job["run"]
            if job["phase"] not in ("running", "undoing"):
                return self._done(key)
            source = job["source_store"] if job["phase"] == "running" else None
            reason = await asyncio.to_thread(copy_allowed, target, source, snapshot)
            if reason is not None:
                # A target or source not bound to a living bot, or a provider:
                # bounded tries (a one-turn config blip is tolerated), then the
                # job ends with that reason. Never an unbounded wait while the
                # page says Copying.
                return await self._blocked(key, job, reason)
            if job["phase"] == "running":
                try:
                    source_tier = await self._resolve(job["source_store"])
                except (OSError, ValueError) as exc:
                    raise _SourceUnavailable(job["source_store"]) from exc
                if source_tier is None:
                    raise _SourceUnavailable(job["source_store"])
                after = await self._worker.call(
                    copy_steps, tier, source_tier, job["source_store"], job
                )
            else:
                after = await self._worker.call(undo_steps, tier, job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - every failure but a busy store is a try
            return await self._failed(key, exc)
        self._tries.pop(key, None)
        if after["phase"] in ("running", "undoing"):
            self._requeue(key, PAUSE_SECS)
        else:
            self._done(key)
            if after["phase"] in ("done", "ended"):
                await self._tell_receiver(tier, after)
            elif after["phase"] in ("undone", "undo_ended"):
                from kiro_crew.dashboard import memory_send_notice

                await memory_send_notice.hide_line_after_undo(self._state, tier, after)
            await self._settle_card(tier, after)

    async def _tell_receiver(self, tier: Any, job: dict) -> None:
        """Tell the receiving bot once that a ``memory.send`` card's copy ended."""
        from kiro_crew.dashboard import memory_send_notice

        note = None
        try:
            note = await self._worker.call(jobs.take_note, tier, job["job_id"])
            if note is None:
                return
            told = await memory_send_notice.post(self._state, note, job)
        except Exception as exc:  # noqa: BLE001 -- the copy is committed; only the notice is lost
            logger.debug("memory send notice skipped", exc_info=True)
            told = {"outcome": "error", "detail": type(exc).__name__}
        if note is not None:
            await memory_send_notice.record_on_card(self._state, note, job, told)

    async def _settle_card(self, tier: Any, job: dict) -> None:
        """A send's card learns how its copy or its undo ended, at that end."""
        from kiro_crew.dashboard import memory_send_notice

        try:
            card_id = await self._worker.call(jobs.note_card, tier, job["job_id"])
        except Exception:  # noqa: BLE001 -- discovery settles it on its next pass
            logger.debug("memory send card not read for its job's end", exc_info=True)
            return
        await memory_send_notice.settle_card_from_job_end(self._state, card_id or "", job)

    async def settle_ended_sends(self) -> None:
        """Settle the card of every finished job a send started, whatever ended it.

        The scheduler's own end settles its card at once. A hold, a restore, a bot
        delete and an Undo from the Memory page end a job without this scheduler's
        end (``memory_copy_job.hold_file`` runs at startup, before any card store
        exists), so each discovery pass reads the finished jobs from the store
        files and settles those cards; a card already settled is left as it is.
        """
        from kiro_crew.dashboard import memory_send_notice

        for row in await asyncio.to_thread(_ended_sends):
            await memory_send_notice.settle_card_from_job_end(self._state, row["card_id"], row)

    async def _failed(self, key: tuple[str, str], exc: BaseException) -> None:
        if jobs.busy(exc):
            # Another writer holds the lock: wait and try again, for as long as it takes.
            return self._requeue(key, BUSY_SECS)
        if isinstance(exc, _SourceRestored):
            self._holds[key] = ("source_restored", self._runs.get(key))
            return await self._hold(key)
        tries = self._tries.get(key, 0) + 1
        self._tries[key] = tries
        logger.info("memory copy %s: try %d failed: %s", key[1], tries, exc)
        if tries < MAX_TRIES:
            return self._requeue(key, BACKOFF_SECS[min(tries, len(BACKOFF_SECS)) - 1])
        if isinstance(exc, _SourceUnavailable):
            reason = "source_gone"
        elif jobs.disk_full(exc):
            reason = "disk_full"
        else:
            reason = "repeated_error"
        # From here only this stop is tried, never another group of this run.
        self._holds[key] = (reason, self._runs.get(key))
        await self._hold(key)

    async def _blocked(self, key: tuple[str, str], job: dict, reason: str) -> None:
        """A ``copy_allowed`` reason: bounded tries, then the job ends with that reason.

        A one-turn config blip (a store momentarily unbound during a config
        reload) is tolerated; a reason that persists past the tries ends the
        job so its page shows the reason and Undo, never an unbounded wait.
        """
        tries = self._tries.get(key, 0) + 1
        self._tries[key] = tries
        if tries < MAX_TRIES:
            return self._requeue(key, BACKOFF_SECS[min(tries, len(BACKOFF_SECS)) - 1])
        self._holds[key] = (reason, self._runs.get(key))
        await self._hold(key)

    async def _hold(self, key: tuple[str, str]) -> None:
        """Record the end the tries ran out for, on the run that failed."""
        reason, run = self._holds[key]
        try:
            if reason == "target_unavailable" and run is not None:
                # The store may not be opened now: the stop is written to its file.
                after = await self._worker.call(
                    jobs.end_run_in_file, _db_path(key[0]), key[1], run, reason
                )
                return self._held(key, after)
            try:
                tier = await self._resolve(key[0])
            except (OSError, ValueError):
                tier = None
            if tier is None:
                # The store will not open, so the end is written to its file:
                # the row shows its reason and Undo instead of retrying forever.
                if run is None:
                    head = await asyncio.to_thread(_file_header, key[0], key[1])
                    if head is None:
                        return self._done(key)
                    run = head["run"]
                after = await self._worker.call(
                    jobs.end_run_in_file, _db_path(key[0]), key[1], run, reason
                )
                return self._held(key, after)
            if run is None:
                job = await self._worker.call(jobs.header, tier, key[1])
                if job is None:
                    return self._done(key)
                run = job["run"]
                self._holds[key] = (reason, run)
            after = await self._worker.call(jobs.end_run, tier, key[1], run, reason)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the store cannot take the stop yet
            logger.warning("memory copy %s: could not record the stop", key[1], exc_info=True)
            fails = self._hold_fails.get(key, 0) + 1
            if fails >= MAX_TRIES:
                # Leave it to discovery (every RECONCILE_SECS), not a 4-s loop forever.
                return self._done(key)
            self._hold_fails[key] = fails
            return self._requeue(key, BACKOFF_SECS[-1])
        self._held(key, after)
        if not after.get("stale") and after["phase"] in ("ended", "undo_ended"):
            # As a job that ran to its end. A store that would not open is ended
            # in its file instead, and discovery settles that card.
            if after["phase"] == "ended":
                await self._tell_receiver(tier, after)
            else:
                from kiro_crew.dashboard import memory_send_notice

                await memory_send_notice.hide_line_after_undo(self._state, tier, after)
            await self._settle_card(tier, after)

    def _held(self, key: tuple[str, str], after: dict) -> None:
        self._holds.pop(key, None)
        self._tries.pop(key, None)
        self._hold_fails.pop(key, None)
        if after.get("stale") and after["phase"] in ("running", "undoing"):
            # The person started an Undo meanwhile (a newer run): it gets its turns.
            return self._requeue(key)
        self._done(key)


def _db_path(store: str) -> Any:
    from kiro_crew.memory_stores import MEMORY_DB_FILE, memory_store_dir_for

    return memory_store_dir_for(store) / MEMORY_DB_FILE


def _file_header(store: str, job_id: str) -> dict | None:
    """The job's header from *store*'s file, read-only, or ``None``."""
    return next((row for row in jobs.headers(_db_path(store)) if row["job_id"] == job_id), None)


def _headers_with_work() -> list[tuple[str, str]]:
    """``(target, job_id)`` of every job some declared member store holds with work."""
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, declared_store_names

    found = []
    for name in declared_store_names():
        if name == DEFAULT_MEMORY_STORE:
            continue  # Global memory is never a copy's target.
        try:
            rows = jobs.headers(_db_path(name))
        except Exception:  # noqa: BLE001 - an unreadable store is tried again next pass
            logger.debug("copy job headers of %s could not be read", name, exc_info=True)
            continue
        found += [(name, row["job_id"]) for row in rows if row["phase"] in ("running", "undoing")]
    return found


def send_header(store: str, job_id: str) -> dict | None:
    """*job_id*'s header (phase, run) in *store*'s file, read-only, or ``None``."""
    return _file_header(store, job_id)


def ended_send(store: str, job_id: str) -> dict | None:
    """*job_id*'s row in ``memory_copy_job.ended_sends`` of *store*; ``None`` until it ends."""
    return next((r for r in jobs.ended_sends(_db_path(store)) if r["job_id"] == job_id), None)


def _ended_sends() -> list[dict]:
    """``memory_copy_job.ended_sends`` of every declared member store."""
    from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, declared_store_names

    found: list[dict] = []
    for name in declared_store_names():
        if name == DEFAULT_MEMORY_STORE:
            continue
        try:
            found += jobs.ended_sends(_db_path(name))
        except Exception:  # noqa: BLE001 - an unreadable store is tried again next pass
            logger.debug("ended sends of %s could not be read", name, exc_info=True)
    return found


def scheduler_of(state: Any) -> CopyScheduler | None:
    return getattr(state, STATE_ATTR, None)


def wake(state: Any, target: str, job_id: str) -> None:
    """Tell the gateway's scheduler a job has work; a no-op where none runs."""
    scheduler = scheduler_of(state)
    if scheduler is not None:
        scheduler.wake(target, job_id)


async def start_scheduler(app: Any) -> None:
    """``on_startup``: start the gateway's one scheduler."""
    state = app["state"]
    scheduler = CopyScheduler(state)
    try:
        setattr(state, STATE_ATTR, scheduler)
    except AttributeError:
        # A bare app state (a test app serving a few routes) holds no
        # attributes: it runs no copies, and the app still starts.
        logger.warning("memory copy scheduler not started: the app state takes no attributes")
        return
    scheduler.start()


async def stop_scheduler(app: Any) -> None:
    """``on_cleanup``: stop admitting groups; never waits for one in flight."""
    scheduler = scheduler_of(app["state"])
    if scheduler is not None:
        await scheduler.stop()
