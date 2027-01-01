"""The service's copy of ``crons.json``: the store lock, the fingerprint, load, sync and save.

A transaction takes the cross-process store lock (never on a running event loop),
reloads when the file's digest changed, refuses a mutation while the store is
unreadable, and saves atomically, keeping what a newer build added to the document.
The job snapshots callers read are taken here too.

Each function here is a :class:`~kiro_crew.cron.CronService` member: the class binds
it by name, so it reads and writes the service's own state on the instance, and a
patch of the member on the class or on an instance reaches every caller. A name
tests patch on :mod:`kiro_crew.cron`, or one that module defines, is read through
it on each call (``seams``).

Instance fields written: ``_announced_pauses``, ``_auto_pause_alert``, ``_jobs``,
``_last_digest``, ``_last_mtime``, ``_last_mtime_ns``, ``_last_size``,
``_load_failed``, ``_path``, ``_path_writable``, ``_read_held``, ``_vouch_recheck_owed``.

Instance fields read: ``_dir``, ``_held_run_records_guard``, ``_loop``,
``_push_refresh``, ``_running``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from collections.abc import Mapping
from contextlib import contextmanager
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Iterator

from kiro_crew import platform_compat
from kiro_crew.cron_service.auto_vouch import (
    baseline_missing,
    ensure_baseline,
    hold_unchecked,
    publish_store,
    strip_unvouched_jobs,
    unchecked_job_ids,
    vouch_digest,
    vouch_loaded_jobs,
)
from kiro_crew.cron_service.model import CronJob
from kiro_crew.cron_service.readers import enabled_count_from_disk
from kiro_crew.cron_service.store import (
    _FILE_LOCK_POLL_SECS,
    _FILE_LOCK_TIMEOUT_SECS,
    _STORE_VERSION,
    CronStoreBusy,
    CronStoreHeld,
    CronStoreUnreadable,
    StoreDocument,
    cron_store_lock,
    decode_store,
    encode_store,
)
from kiro_crew.cron_service.store_location import (
    CronStoreMigrationError,
    store_path,
    writable_store_path,
)
from kiro_crew.cron_service.zone_default_migration import (
    DEFERRED_STORE_VERSION,
    store_extra_for_save,
)
from kiro_crew.platform_compat_files import _SHARING_VIOLATION_WINERRORS

if TYPE_CHECKING:
    from pathlib import Path

    from kiro_crew.cron import CronService

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")


def list_jobs(self: CronService, include_disabled: bool = False) -> list[CronJob]:
    """List jobs from the in-memory snapshot — CACHE-ONLY, never touches disk.

    A hot path called on the gateway event loop, so it does no file I/O
    (``no-blocking-call-on-event-loop``); ``list(self._jobs)`` is never torn.
    The timer tick and every mutator refresh the snapshot off the loop, so an
    external write shows up within ``_TIMER_POLL_SECS``. For an immediate
    cross-process read use :meth:`list_jobs_async`.
    """
    return self._snapshot(list(self._jobs), include_disabled)


def count_enabled_from_disk(self: CronService) -> int:
    """Count enabled jobs by reading ``crons.json`` directly — thread-safe.

    It only parses the file and never touches ``self._jobs`` or the timer, so a
    worker thread may call it. The dashboard status count uses it to see a job
    the CLI or MCP just added, before the next timer tick.

    Enabled means neither user-paused nor auto-paused (``_record_is_enabled``).
    The ``_read_job_records`` guards keep a corrupt store from killing the
    status pusher; it counts 0 there. The ``loadable`` half of
    :func:`enabled_count_from_disk` is dropped: the pusher needs a number.
    """
    self._refresh_read_path()
    return enabled_count_from_disk(self._path)[0]


def get_job(self: CronService, job_id: str) -> CronJob | None:
    """Find a job by its id in the in-memory snapshot — CACHE-ONLY, no disk I/O.

    See :meth:`list_jobs` for the cache-only rationale and the
    off-loop freshness contract. Use :meth:`get_job_async` when a
    guaranteed cross-process-fresh read is required.
    """
    for job in self._jobs:
        if job.id == job_id:
            return job
    return None


def _snapshot(jobs: list[CronJob], include_disabled: bool) -> list[CronJob]:
    """Filter a job snapshot by the ``include_disabled`` flag."""
    if include_disabled:
        return jobs
    return [j for j in jobs if j.enabled]


def _synced_snapshot(
    self: CronService,
    include_disabled: bool,
    strict: bool = False,
    wait_secs: float | None = None,
) -> list[CronJob]:
    """Refresh from disk under the store lock, then snapshot. WORKER-THREAD ONLY.

    Runs the blocking read/hash/parse + bounded lock spin OFF the event
    loop (via :meth:`list_jobs_async` / :meth:`get_job_async` /
    :meth:`run_job` -> ``asyncio.to_thread``). Degrades to the current
    in-memory snapshot if the store is too contended to lock, so a read
    never raises :class:`CronStoreBusy` into a caller -- unless *strict*,
    which re-raises it for a caller that must not decide on a stale cache, and
    raises :class:`CronStoreUnreadable` when the store file could not be read.
    A worker-thread ``_sync()`` may reach ``_arm_timer``, which hands the
    (re)arm back to the bound event loop thread-safely (see :meth:`_arm_timer`),
    so no caller-side drain is required. *wait_secs* bounds the wait for the store lock
    and for a program that holds the store open, both together.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    deadline = None if wait_secs is None else seams.time.monotonic() + wait_secs
    try:
        with self._file_lock() if wait_secs is None else self._file_lock(timeout=wait_secs):
            self._sync() if deadline is None else self._sync(deadline)
            if strict and self._load_failed:
                # The store could not be read, so _jobs is the cache: refuse.
                raise self._unreadable_error()
            if strict and not self._path.exists():
                # _sync keeps _jobs when the store is gone (an unsaved reaper
                # update). Held jobs would be written back beside whatever the
                # caller decides from an empty list, so refuse; decided here, under
                # the lock, so a save that lands after it cannot be read as the gap.
                if self._jobs:
                    raise CronStoreUnreadable(
                        "the cron store file is gone while jobs are still held"
                    )
                return []
    except CronStoreBusy:
        if strict:
            raise
        # too contended for a guaranteed-fresh read — use the cache
    except CronStoreMigrationError as exc:
        if strict:
            # The old-location store is not moved yet, so _jobs is the cache: refuse.
            raise CronStoreUnreadable(f"cannot read the cron store: {exc}") from exc
        # a read never fails because the store is not moved yet — use the cache
    return self._snapshot(list(self._jobs), include_disabled)


async def list_jobs_async(
    self: CronService,
    include_disabled: bool = False,
    *,
    strict: bool = False,
    wait_secs: float | None = None,
) -> list[CronJob]:
    """Freshness-guaranteed :meth:`list_jobs`: offloads a locked sync to a worker.

    For the rare loop-side caller that must observe a write made by another
    process (CLI/MCP) *right now* rather than within the ≤``_TIMER_POLL_SECS``
    timer refresh. The read/hash/parse and the bounded lock spin run in an
    ``asyncio.to_thread`` worker so the event loop is never blocked; the
    deferred timer arm (if the worker's ``_sync()`` reloaded an external
    change) is drained back on the loop.

    *strict* raises :class:`CronStoreBusy` or :class:`CronStoreUnreadable` instead of
    answering from the cache, for a caller that decides, writes or deletes from the list.
    *wait_secs* is the longest the read may wait for a busy store, for a caller a person
    waits on; without it the lock and the read each wait their own full time.
    """
    # The plain read keeps its two-argument call, which tests patch.
    extra = () if wait_secs is None else (wait_secs,)
    jobs = await asyncio.to_thread(self._synced_snapshot, include_disabled, strict, *extra)
    return jobs


async def get_job_async(self: CronService, job_id: str, *, strict: bool = False) -> CronJob | None:
    """Freshness-guaranteed :meth:`get_job` — see :meth:`list_jobs_async`.

    *strict* raises :class:`CronStoreBusy` instead of answering from the cache
    when the store lock cannot be taken, and :class:`CronStoreUnreadable` as
    :meth:`list_jobs_async` does; an access check passes it so a stale owner never
    reads as the current one.
    """
    # The plain read keeps its one-argument call, which run-path tests patch.
    extra = (True,) if strict else ()
    jobs = await asyncio.to_thread(self._synced_snapshot, True, *extra)
    for job in jobs:
        if job.id == job_id:
            return job
    return None


def status(self: CronService) -> dict[str, Any]:
    """Service status summary."""
    return {
        "running": self._running,
        "jobs": len(self._jobs),
        "enabled": sum(1 for j in self._jobs if j.enabled),
    }


@contextmanager
def _file_lock(
    self: CronService,
    *,
    timeout: float = _FILE_LOCK_TIMEOUT_SECS,
    poll: float = _FILE_LOCK_POLL_SECS,
) -> Iterator[None]:
    """Cross-process advisory lock on the cron store.

    A bounded non-blocking spin, not a blocking ``flock``: a blocking wait
    behind one slow holder would park the thread with no way out. The spin
    sleeps between tries (freeing the GIL) and raises :class:`CronStoreBusy`
    (a :class:`TimeoutError`) after ``timeout``. ``flock`` on separate open
    descriptions also excludes within one process, so worker threads serialize.

    Loop callers use the ``*_async`` mutators, which run this in a worker and
    turn :class:`CronStoreBusy` into a retryable error; the sync path serves
    the loop-less CLI/MCP processes. :meth:`_guard_off_event_loop` raises
    :class:`CronLoopSafetyError` (strict) or warns if entered on a running loop.
    """
    self._guard_off_event_loop()
    self._prepare_writable_path()
    with cron_store_lock(self._dir, timeout=timeout, poll=poll):
        yield


def _prepare_writable_path(self: CronService) -> None:
    """Move an old-location store into place before a write, once per service.

    Construction reads through ``store_path`` and writes nothing, so a read-only caller
    (``cron list``, a sandboxed reader) never needs the move and the async factory never
    waits on its lock. A writer reaches this before it takes the store lock, because the
    move takes that lock itself. Raises :class:`CronStoreBusy` when the move only waited
    on a held store lock, and :class:`CronStoreMigrationError` when anything else stopped
    it, so nothing is saved beside the old-location jobs.
    """
    if self._path_writable:
        return
    path = writable_store_path(self._dir)
    if path != self._path:
        self._path = path
        self._reset_fingerprint()
    self._path_writable = True


def _refresh_read_path(self: CronService) -> None:
    """Point a service that has not written yet at where the store is now.

    Construction resolves :func:`store_path` once, and until this service writes nothing
    re-resolves it, but another writer can move an old-location store in between: a
    startup migration of the same gateway or another process. A read of the old path
    after that would find no store. Every disk read of a not-yet-writable service starts
    here, so it reads the moved store; the fingerprint is reset so the next sync reloads.
    """
    if self._path_writable:
        return
    path = store_path(self._dir)
    if path != self._path:
        self._path = path
        self._reset_fingerprint()


def _fingerprint(store_dir: Path, store_digest: bytes) -> bytes:
    """What :meth:`_sync` compares: the store's digest and the approval record's.

    A change to the record alone (an owner revoking auto in another process) must
    reload, so a cached job never keeps a grant whose record was dropped.
    """
    return store_digest + vouch_digest(store_dir)


def _record_fingerprint(self: CronService) -> None:
    """Snapshot the store file's fingerprint as the last-loaded state.

    Called after a successful load and after a save so :meth:`_sync` treats
    the current on-disk contents as already in memory and only reloads on a
    genuine external change. Records a content digest (authoritative) plus
    the (mtime_ns, size) tuple (diagnostic) from the bytes now on disk.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    try:
        st = self._path.stat()
        raw = self._path.read_bytes()
    except OSError:
        self._reset_fingerprint()
        return
    self._last_mtime = st.st_mtime
    self._last_mtime_ns = st.st_mtime_ns
    self._last_size = st.st_size
    self._last_digest = _fingerprint(self._dir, seams.store_digest(raw))


def _keep_store_document(self: CronService, document: StoreDocument) -> None:
    """Hold what a newer build added to the store just loaded, and the records no job
    could be built from, for :meth:`_save` to write back."""
    self._store_version = document.version
    self._store_extra = MappingProxyType(dict(document.extra))
    self._unknown_fields = MappingProxyType(dict(document.unknown_fields))
    self._skipped_records = document.skipped


def _forget_store_document(self: CronService) -> None:
    """Back to this build's own empty document (no file, or one that did not load)."""
    self._store_version = _STORE_VERSION
    self._store_extra = MappingProxyType({})
    self._unknown_fields = MappingProxyType({})
    self._skipped_records = ()


def _reset_fingerprint(self: CronService) -> None:
    """Clear the fingerprint so the next :meth:`_sync` forces a reload."""
    self._last_mtime = 0.0
    self._last_mtime_ns = 0
    self._last_size = -1
    self._last_digest = b""


def _sync(self: CronService, read_deadline: float | None = None) -> None:
    """Reload from disk if the file changed externally.

    *read_deadline* (``time.monotonic``) ends the wait for a program that holds the store
    open early; see :func:`_read_store_bytes`.

    Compares a content DIGEST rather than only ``(mtime_ns, size)``: an
    external atomic write can preserve both the coarse timestamp and the
    byte length while changing content (e.g. renaming a job to an
    equal-length name), which an mtime/size fingerprint misses — the stale
    in-memory state would then be re-saved over the external change, losing
    it. The bytes read here are the same bytes :meth:`_load` parses when a
    reload is needed, so the file is read at most once per changed sync.

    INVARIANT: no ``_sync()`` or whole-file read + hash runs on the gateway
    loop (``test_cron_locking_regression.py::TestReadPathsLocked``). Callers:
    the ``*_locked`` mutators (reached via ``*_async`` -> ``to_thread``, or a
    loop-less CLI/MCP process), ``_synced_snapshot``, ``_tick_scan_locked`` and
    ``_merge_job_result`` (all in workers). The gateway's first ``_load()``
    runs in a worker via ``CronService.create()`` / ``start()``; the plain
    constructor loads inline only in loop-less processes. ``list_jobs``,
    ``get_job`` and the reaper's ``jobs_by_id`` read the cache and do no I/O.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    self._refresh_read_path()
    if not self._path.exists():
        _forget_gone_store(self)
        return
    try:
        raw = _read_store_bytes(self, read_deadline)
    except CronStoreBusy:
        # Not the latch: the store is healthy. _read_held, set at the first hold
        # seen, makes raise_if_store_unreadable refuse until a read gets the bytes.
        raise
    except OSError as exc:
        if isinstance(exc, FileNotFoundError) and self._read_held:
            # Removed after a read saw a hold (this one or the last): gone, not unreadable.
            _forget_gone_store(self)
            return
        # Latch, as _load's failure paths do, so _save() will not overwrite a
        # store that went unreadable after a good load (EIO, EACCES). _jobs is
        # kept: it may hold an unsaved reaper update. Reset the fingerprint with
        # the latch, or an unchanged file never reloads and the latch never
        # clears once the store is healthy again.
        self._reset_fingerprint()
        self._load_failed = True
        self._read_held = False
        return
    if _fingerprint(self._dir, seams.store_digest(raw)) == self._last_digest:
        # The cache is what the store holds, so a held read missed nothing.
        self._read_held = False
    else:
        logger.info("Cron file changed externally, reloading")
        self._load(_preread=raw)
        # Another process wrote the store (`kirocrew cron add`, pause, update,
        # remove, adopt): no writer in this process announced it, so an open
        # Schedule page would keep the old list. Only a process with a refresh
        # callback (the gateway) announces; this process's own saves record their
        # digest and never reach this branch. The callback writes to asyncio
        # queues, so from this worker thread it is handed to the bound loop, as
        # ``_arm_timer`` hands its arm; a loop-less process calls it inline.
        # A load that could not read the store announces nothing: it forgets the
        # digest, so every later sync is a reload, and the page answers each
        # refresh with a read that syncs again.
        push = self._push_refresh
        if push is not None and not self._load_failed:
            bound = self._loop
            if bound is None:
                push("crons")
            elif not bound.is_closed():
                try:
                    bound.call_soon_threadsafe(push, "crons")
                except RuntimeError:
                    pass  # the loop closed between the check and the hand-off


def _forget_gone_store(service: CronService) -> None:
    """``_sync``'s answer to a store that is gone: no latch, and no cache it cannot confirm."""
    if baseline_missing(service._dir):
        # The start-up baseline was skipped (its lock was busy): retry it.
        ensure_baseline(service._dir)
    # A GONE store is not an unreadable one: clear the refusal latch, or
    # "move the unreadable file aside" never unblocks a live gateway.
    # Not a call to _load(): it empties _jobs, losing a reaper update made
    # in memory but not yet saved (test_reaper_persists_state). Empty the
    # list and forget the store document (its kept records and newer-build
    # keys) only when the latch was set: they came from the store that was
    # moved aside, and writing them back could resurrect an external removal.
    # The fingerprint was already reset by that failed load. A read a hold
    # refused set no latch but kept the cache it could not confirm: the same.
    if service._read_held:
        service._reset_fingerprint()
    if service._load_failed or service._read_held:
        service._jobs = []
        service._forget_store_document()
    service._load_failed = False
    service._read_held = False


def _read_store_bytes(service: CronService, deadline: float | None = None) -> bytes:
    """Read the store, waiting while another Windows program holds it open (GH-58955).

    On Windows a backup, sync or scan program that holds ``crons.json`` without read
    sharing makes the read raise ``PermissionError`` while the store is healthy. The
    read is retried while :func:`platform_compat.file_held_open_elsewhere` sees that
    hold, for up to the store lock's timeout again, with the lock held, and a hold that
    outlasts it raises :class:`CronStoreBusy`, so the caller answers busy rather than
    unreadable. Any other refusal, a POSIX one, or one on a running event loop raises
    as before. A hold that ended before the probe gets one more read at once, as
    :func:`_enter_lock_file` does; a refusal of that read is probed again, so a new
    hold keeps waiting under the same deadline and a second refusal with no hold seen
    raises. A *deadline* the caller gives replaces that timeout. The first hold seen
    sets ``_read_held``, so a reader on another thread refuses the cache while this read
    waits, not only once it has given up.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us
    from kiro_crew.atomic_write import on_event_loop

    path = service._path
    started = seams.time.monotonic()
    if deadline is None:
        deadline = started + _FILE_LOCK_TIMEOUT_SECS
    rereading = False
    while True:
        try:
            return path.read_bytes()
        except PermissionError as exc:
            if not platform_compat.IS_WINDOWS or on_event_loop():
                raise
            # The probe, not exc.winerror: the C runtime's open reports a sharing
            # violation as plain EACCES and drops the winerror (platform-compat spec).
            if not platform_compat.file_held_open_elsewhere(path):
                if rereading:
                    raise
                rereading = True
                continue
            rereading = False
            service._read_held = True
            if seams.time.monotonic() >= deadline:
                waited = round(seams.time.monotonic() - started, 1)
                logger.warning(
                    "Cron store %s is still held open by another program after %gs",
                    path,
                    waited,
                )
                raise CronStoreBusy(
                    f"cron store held open by another program for over {waited:g}s"
                ) from exc
        seams.time.sleep(_FILE_LOCK_POLL_SECS)


def _keep_unzoned_jobs_on_utc(
    jobs: list[CronJob], extra: Mapping[str, Any], skipped: tuple[Any, ...]
) -> bool:
    """Stamp UTC on an older store's unzoned jobs that fired in UTC (``zone_default_migration``).

    The *skipped* records the save keeps get the same stamp: they are written under
    the new version too, so a record fixed by hand later keeps its wall clock.

    ``False`` when the config cannot be read: the zone those jobs inherited is
    unknown, so nothing is stamped, they run in UTC in memory meanwhile, and the
    caller keeps the store's older version for the next load to settle. A job an
    earlier such save listed as following the default (*extra*) is never one of
    them. It never makes the store unreadable.
    """
    from kiro_crew.cron_service.zone_default_migration import (
        configured_default_zone,
        follows_default_ids,
        hold_jobs_on_utc_in_memory,
        pin_jobs_read_in_utc,
        pin_records_read_in_utc,
    )

    follows_default = follows_default_ids(extra)

    try:
        zone = configured_default_zone()
    except Exception:
        logger.warning(
            "Cron store upgrade deferred: config unreadable, jobs with no zone are not "
            "stamped until it can be read",
            exc_info=True,
        )
        hold_jobs_on_utc_in_memory(jobs, follows_default)
        return False
    pin_jobs_read_in_utc(jobs, zone, follows_default)
    pin_records_read_in_utc(skipped, zone, follows_default)
    return True


def _load(self: CronService, _preread: bytes | None = None) -> None:
    """Deserialize jobs from crons.json and record the fingerprint.

    ``_preread`` lets :meth:`_sync` hand in the bytes it already read for
    the change check so the file is not read twice for one reload.

    Clears :attr:`_load_failed` on entry and sets it again only on the paths
    that could not read the store, so a load that DOES resolve — including
    a missing file and an honestly empty one — leaves the store writable,
    and a store repaired between two loads heals itself. Clears
    :attr:`_read_held` once it has put its jobs in place or set the latch: this
    read, not the earlier held one, is the latest, and no reader sees the old
    jobs unflagged meanwhile.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    if _preread is None:
        self._refresh_read_path()
    self._load_failed = False
    self._forget_store_document()
    if not self._path.exists():
        self._jobs = []
        self._read_held = False
        self._reset_fingerprint()
        # A store written later starts from a recorded empty vouch (auto_vouch).
        ensure_baseline(self._dir)
        return
    try:
        st = self._path.stat()
        raw = _preread if _preread is not None else self._path.read_bytes()
        document = decode_store(raw)
        if document is None:
            # Parses but holds no jobs list ([], a scalar, {"jobs": null}):
            # nothing to salvage, and building entries would raise into startup.
            logger.warning("Failed to load cron store: document is not an object with a jobs list")
            self._jobs = []
            self._reset_fingerprint()
            self._load_failed = True
            self._read_held = False
            return
        settled = not document.predates_local_default or _keep_unzoned_jobs_on_utc(
            document.jobs, document.extra, document.skipped
        )
        # decode_store skips a malformed record with a warning and keeps an
        # object a snapshot restore accepts for _save to write back; only a file
        # with nothing parseable resets the whole store.
        # Fingerprint from the stat taken BEFORE the read: a writer racing in
        # between costs one redundant reload, never a lost update. The digest
        # is of the exact bytes parsed, so _sync compares like for like.
        self._last_mtime = st.st_mtime
        self._last_mtime_ns = st.st_mtime_ns
        self._last_size = st.st_size
        self._last_digest = _fingerprint(self._dir, seams.store_digest(raw))
        self._vouch_recheck_owed = False  # this load checked the approval record again
        # The disk copies never received a run whose merge the lock refused.
        # They become the job list only once they carry it: a reader of the
        # list while this reload runs (the timer's due check on the loop,
        # with the reload on a worker thread) never sees a copy without it.
        # Under the guard, as the hold's lookup and apply are.
        # The DISK's pause states, read before the held-record applies below
        # re-land a pause in memory: a pause read from disk is not this
        # process's transition — it was announced by the save that landed it
        # (here or in another process), or predates this boot — but a held
        # pause re-applied over a fresh copy is still unannounced, and the
        # save that persists it must see the edge. Only a SAVE announces.
        disk_pauses = {job.id: job.auto_paused for job in document.jobs}
        # A grant only a sandboxed writer could have put there is not honoured.
        stripped = strip_unvouched_jobs(self._dir, raw, document.jobs)
        vouch_loaded_jobs(
            self._dir, raw, document.jobs, stripped, document.unknown_fields, deferred=not settled
        )
        with self._held_run_records_guard:
            self._apply_held_run_records_to(document.jobs)
            self._jobs = document.jobs
        _tell_running_routines(document.jobs)
        self._read_held = False
        self._announced_pauses = disk_pauses
        self._keep_store_document(document)
        if not settled:
            # Saves keep the older version, so a load that can read the config
            # still settles these jobs (zone_default_migration).
            self._store_version = DEFERRED_STORE_VERSION
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        # Same class set as _read_job_records' guard: ValueError covers
        # UnicodeDecodeError, RecursionError is deeply nested JSON, and OSError
        # covers stat()/read_bytes() at construction, which _sync does not guard.
        logger.warning("Failed to load cron store: %s", exc)
        self._jobs = []
        self._reset_fingerprint()
        self._load_failed = True
        self._read_held = False

    # Restore timers for active jobs loaded from disk
    if self._running:
        restored = sum(1 for j in self._jobs if j.enabled)
        if restored:
            self._arm_timer()
            logger.info("Restored %d cron timer(s) from disk", restored)


def _unreadable_error(self: CronService) -> CronStoreUnreadable:
    """The one wording for a refusal caused by an unreadable store.

    Three guards raise it (:meth:`_sync_for_write`, :meth:`_save`,
    :meth:`raise_if_store_unreadable`), and the CLI, dashboard, MCP and Slack
    show the message verbatim, so it is built in one place.
    """
    return CronStoreUnreadable(
        f"refusing to write cron store: the last load could not read {self._path}, "
        "so the in-memory job list is empty for that reason rather than because the "
        "store is empty. Move the unreadable file aside to start fresh."
    )


def raise_if_store_unreadable(self: CronService) -> None:
    """Refuse if the last load could not read the store. NO I/O of its own.

    For a caller that compares loaded jobs with a desired state before writing:
    an unreadable store loads as an EMPTY list without raising, so no write is
    tried and the caller would report a no-op over a corrupt file.

    Reads only the latch, so it is safe on the loop. Call it AFTER a
    :meth:`list_jobs_async`, which refreshes the latch, or it is one poll stale.
    RAISES :exc:`CronStoreHeld` (busy and unreadable alike) from the first hold a
    read sees until a read confirms the cache or a load installs its jobs, so the
    cache is refused meanwhile; it says to retry, never to move the store aside.
    """
    if self._read_held:
        # The latest read saw the hold, even when a load before it set the latch.
        raise CronStoreHeld("cron store busy, please retry: another program is holding it open")
    if self._load_failed:
        raise self._unreadable_error()


def _sync_for_write(self: CronService) -> None:
    """:meth:`_sync` for a MUTATING transaction — refuse BEFORE the mutation.

    A mutator edits ``self._jobs`` before ``_save()``, so a refusal only at the
    disk boundary would leave the change in memory (a resumed job the timer can
    still fire, via :meth:`_tick_scan_locked`'s cache fallback). ``_save()``
    cannot roll back fields it never saw, so the ten user-facing writers refuse
    here first; the check follows ``_sync()``, which sets ``_load_failed``.

    ``_save()`` keeps its own guard as the backstop: the three BACKGROUND
    writers wrap only their ``_save()`` call, so raising earlier would abort
    the reaper and the tick instead of degrading them.
    """
    self._sync()
    if self._load_failed:
        raise self._unreadable_error()


def _tell_running_routines(jobs: list[CronJob]) -> None:
    """Once *jobs* are what the store holds: a routine's run follows them
    (``run_mode.jobs_stored``). Only a process that runs one has that module loaded; a helper
    process stays without it."""
    run_mode = sys.modules.get("kiro_crew.cron_service.run_mode")
    if run_mode is not None:
        run_mode.jobs_stored(jobs)


def _save(self: CronService, jobs: list[CronJob] | None = None) -> None:
    """Atomic write (tmp → rename) and update mtime tracking.

    ``jobs`` is the list to write, ``self._jobs`` by default; the held-record
    save passes copies so a running job is written without being changed, and a
    batch removal passes the list as it will be, so memory changes after the disk.

    RAISES :exc:`CronStoreUnreadable` when the last :meth:`_load` could not
    read the store: that load left an empty list, and writing it would wipe a
    store that still holds records. Raising, not returning, keeps the caller
    from reporting success for a write that never happened. The three
    BACKGROUND writers catch it and degrade. A missing or honestly empty store
    is not a failure, so a fresh install still writes. RAISES :exc:`CronStoreBusy`
    when, on Windows, the rename onto the store is refused while another program
    holds it open.

    WRITE-PATH AUDIT — every ``_save()`` call site and every structural
    ``self._jobs`` mutation. INVARIANT: every writer holds :meth:`_file_lock`
    and is reached from the gateway loop ONLY via ``asyncio.to_thread`` (or
    runs in a loop-less CLI/MCP process). Keep this table in sync when adding
    a writer.

    ==============================  ==========  ======================================
    Writer (method)                 Locked?     Loop entry
    ==============================  ==========  ======================================
    _persist_add_locked             _file_lock  add_job_async → to_thread; sync CLI/MCP
    _persist_add_if_absent_locked   _file_lock  add_job_if_absent_async → to_thread; sync
    _update_job_locked              _file_lock  update_job_async → to_thread; sync CLI/MCP
    _remove_job_locked              _file_lock  remove_job_async → to_thread; sync CLI/MCP
    _remove_jobs_locked             _file_lock  remove_jobs → to_thread
    _remove_jobs_by_owner_locked    _file_lock  app/owner teardown → to_thread; sync
    _adopt_job_locked               _file_lock  adopt path → to_thread; sync
    _enable_job_locked              _file_lock  enable_job_async → to_thread; sync CLI/MCP
    _ack_job_locked                 _file_lock  ack_job_async → to_thread; sync
    _unack_job_locked               _file_lock  unack_job_async → to_thread; sync
    _record_crew_api_stop_locked    _file_lock  record_crew_api_stop_async → to_thread
    _take_later_success_locked      _file_lock  take_later_success → to_thread
    _merge_job_result               _file_lock  _run_job_isolated → to_thread; BACKGROUND
    _merge_terminal_state_locked    _file_lock  _force_reap / cancel → to_thread; BACKGROUND
    _drain_pending_removals_locked    (caller)  _tick_scan_locked holds _file_lock; BACKGROUND
    _load (self._jobs = …)            (caller)  _sync() under _file_lock; else construction/start
    ==============================  ==========  ======================================

    In-memory-only job field writes that DON'T call ``_save()`` and are
    persisted later under lock: ``defer_removal`` (sets ``enabled=False``
    so the next due-scan skips it; the durable delete happens in the locked
    ``_drain_pending_removals_locked``), and the pre-persist snapshot writes
    in ``_force_reap``/``cancel`` (authoritative persist is the offloaded
    ``_merge_terminal_state_locked``).
    """
    if self._load_failed:
        raise self._unreadable_error()
    self._dir.mkdir(parents=True, exist_ok=True)
    # Read once: a load without the store lock (start) may replace the list meanwhile.
    written = self._jobs if jobs is None else jobs
    # The jobs it writes that a load could not check are not signed by this save (auto_vouch).
    unchecked = unchecked_job_ids(self._dir, written)
    document = encode_store(
        written,
        version=self._store_version,
        extra=store_extra_for_save(
            self._store_extra,
            written,
            deferred=self._store_version == DEFERRED_STORE_VERSION,
            skipped=self._skipped_records,
        ),
        unknown_fields=self._unknown_fields,
        skipped=self._skipped_records,
    )
    # Atomic write: unique tmp → fsync → rename, then sync the directory so
    # the rename itself survives a sudden host restart. Without both syncs a
    # save that returned can come back as an empty or missing crons.json.
    # Deferred import to avoid a circular dependency.
    from kiro_crew.atomic_write import fsync_dir

    record_before = vouch_digest(self._dir) if unchecked else b""
    try:
        published = publish_store(self._dir, self._path, document, unchecked=unchecked)
    except PermissionError as exc:
        # A Windows program holding the store open refuses the rename onto it past
        # atomic_write's short retry: contention, which callers retry, as a held lock is.
        # A sharing violation says so itself; a plain access denial needs the probe.
        if (
            platform_compat.IS_WINDOWS
            and exc.filename2 == os.fspath(self._path)
            and (
                getattr(exc, "winerror", None) in _SHARING_VIOLATION_WINERRORS
                or platform_compat.file_held_open_elsewhere(self._path)
            )
        ):
            raise CronStoreBusy("cron store held open by another program") from exc
        raise
    if not published:
        # The record could not be checked, so this save signed none of its grants: they
        # wait, with the list it saves, for a load that checks the record (auto_vouch).
        hold_unchecked(self._dir, [*written, *self._jobs])
    # Best-effort: the replace has already published the new store, so a
    # filesystem that refuses a directory fsync must not turn a committed
    # save into a reported failure.
    fsync_dir(self._path.parent, best_effort=True)
    # Refresh the (mtime_ns, size) fingerprint so _sync recognizes this as
    # our own write and does not reload it back over the in-memory state.
    self._record_fingerprint()
    _tell_running_routines(written)
    if unchecked and vouch_digest(self._dir) != record_before:
        # This save changed the approval record its load could not check, so it may
        # have dropped what stopped the check (a stale pending mark): the next sync
        # reloads and checks every record again, as a restart would (auto_vouch). A
        # later save before that load keeps the reload owed.
        self._vouch_recheck_owed = True
    if self._vouch_recheck_owed:
        self._reset_fingerprint()
    self._announce_saved_pause_edges(written, document)


def set_auto_pause_alert(self: CronService, cb: Any) -> None:
    """Set the sync callback ``cb(job, streak, reason)`` for a persisted auto-pause.

    The gateway sets its auto-pause notice here, as it sets the timeout and
    interrupt alerts. The save that detects the rising edge runs on a worker
    thread under the store lock, so the callback must be thread-safe, must not
    block, and hands delivery to the gateway loop itself. ``streak`` and
    ``reason`` are read from the serialized document the save wrote; ``job``
    carries the stable routing identity. A one-shot's pause is never handed
    over — its failure alert is already unconditional. Without one, the pause
    reaches the audit trail and the Schedule page and no one is told.
    """
    self._auto_pause_alert = cb


def _announce_saved_pause_edges(self: CronService, written: list[CronJob], document: str) -> None:
    """Announce each auto-pause this save's *document* newly persisted.

    The auto-pause notice, on the ``_announced_pauses`` snapshot's RISING
    edge, after the write has published: the one owner for every pause writer
    (the merge, the terminal reap/cancel, the held-record flush, the
    loop-stall breaker), all serialized by the store lock the save runs
    under. It never outruns the disk — a pause a failed save rolled back
    never reached here — and never doubles: whichever save lands the pause
    first advances the snapshot, and the next save sees no edge. ``_load``
    rebuilds the snapshot silently, so a pause read from disk (boot, a reload
    of another process's write) is never announced by this one. The falling
    edge only advances the snapshot: a clear has its own delivery. Everything
    — the edge, the streak, the reason — is read from the DOCUMENT just
    written, never from the live objects: a concurrent ``record_failure`` on
    a shared job between serialization and this loop could otherwise announce
    a pause the disk does not hold (persist-before-you-publish). The live job
    supplies only routing identity. Best-effort: a failing callback logs.
    """
    # Notification bookkeeping must never fail a COMMITTED save: the write and
    # the fingerprint are already published, so an exception past this point
    # would report failure for a save that happened, and the caller's rollback
    # would diverge from disk. Hence the blanket except, and the defensive
    # reads: ``encode_store`` appends RETAINED MALFORMED records after the
    # valid jobs, one of which can share a valid job's id and carry fields of
    # any shape — only the first record per ``written`` id (the valid job,
    # serialized first) is read, and its fields are type-checked, not cast.
    cb = self._auto_pause_alert
    if cb is None:
        # No gateway registered (CLI, MCP, tests): the snapshot still
        # advances, so a later registration sees no stale edges.
        self._announced_pauses = {
            job.id: job.auto_paused for job in written if isinstance(job.id, str)
        }
        return
    try:
        by_id = {job.id: job for job in written}
        snapshot = self._announced_pauses
        current: dict[str, bool] = {}
        for rec in json.loads(document).get("jobs", []):
            if not isinstance(rec, dict):
                continue
            jid = rec.get("id")
            if not isinstance(jid, str) or jid not in by_id or jid in current:
                continue
            paused = bool(rec.get("auto_paused"))
            current[jid] = paused
            live = by_id[jid]
            if (
                paused
                and not snapshot.get(jid, False)
                and not live.delete_after_run
                and live.schedule.kind != "at"
            ):
                # The streak is the CAUSE only when it reached the stored
                # limit; the loop-stall breaker pauses jobs whose incidental
                # failures sit below it, and a notice blaming those failures
                # would misattribute the stall (its explanation is the written
                # last_error). The limit is config, read from the live job:
                # the written record omits it at its default.
                raw_cnt = rec.get("consecutive_failures")
                cnt = raw_cnt if isinstance(raw_cnt, int) else 0
                raw_reason = rec.get("last_error")
                reason = raw_reason if isinstance(raw_reason, str) else ""
                limit = live.auto_pause_limit()
                try:
                    cb(live, cnt if (limit is not None and cnt >= limit) else 0, reason)
                except Exception:
                    logger.debug("Cron '%s': auto-pause alert failed", live.name, exc_info=True)
        self._announced_pauses = current
    except Exception:
        logger.warning("auto-pause notice bookkeeping failed after a committed save", exc_info=True)
