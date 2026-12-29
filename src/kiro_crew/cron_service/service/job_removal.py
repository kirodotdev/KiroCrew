"""Remove cron jobs: one, a batch, every job an owner holds, or a one-shot queued at fire.

Every removal runs under one store lock, kills the removed jobs' secret grants,
releases the jobs they own, deletes their run history and is audited after the
lock; a one-shot that ran is queued by :meth:`~kiro_crew.cron.CronService.defer_removal`
before its run's claim goes, and removed by its result merge or the next timer tick's
drain, whichever takes the store lock first.

Each function here is a :class:`~kiro_crew.cron.CronService` member: the class binds
it by name, so it reads and writes the service's own state on the instance, and a
patch of the member on the class or on an instance reaches every caller. A name
tests patch on :mod:`kiro_crew.cron`, or one that module defines, is read through
it on each call (``seams``).

Instance fields written: ``_fired_schedules``, ``_jobs``, ``_pending_removals``.

Instance fields read: ``_load_failed``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Callable

from kiro_crew import cron_script
from kiro_crew.cron_service.model import DENY_ALLOW_EPOCH_PREFIX, DENY_ALLOW_GEN_PREFIX, CronJob
from kiro_crew.cron_service.schedule import schedule_identity
from kiro_crew.cron_service.store import CronStoreUnreadable

if TYPE_CHECKING:
    from kiro_crew.cron import CronService
    from kiro_crew.cron_service.model import CronSchedule

#: The cron service's logger: operators filter, and tests ``caplog``, on ``kiro_crew.cron``.
logger = logging.getLogger("kiro_crew.cron")


def _remember_deleted_app_jobs(removed: Iterable[CronJob], *, actor: str) -> None:
    """Record each removed manifest app job, so app registration does not bring it back.

    *removed* is the rows the removal took out of the store, read under its lock
    after the reload, so a job another process created since this one last read
    the store is recorded too. Only a job with a manifest stamp counts: a job the
    app made at runtime is the app's to remake. A removal the app asked for itself
    (``actor`` ``app:<name>``) records nothing. A record that cannot be written is
    logged, never raised: the job is already gone, and the delete must not read as
    failed.
    """
    from kiro_crew.apps.cron_sdk import app_owner_name

    if app_owner_name(actor):
        return
    for job in removed:
        if not job.app_manifest_digest:
            continue
        app = app_owner_name(job.created_by)
        if not app:
            continue
        try:
            from kiro_crew.apps import protected_app_state

            protected_app_state.remember_deleted_app_cron(app, job.name)
        except (OSError, ValueError):
            logger.warning(
                "could not record the deletion of app %s's cron %r; it returns on the next start",
                app,
                job.name,
                exc_info=True,
            )


def remove_job(
    self: CronService,
    job_id: str,
    *,
    actor: str,
    source: str,
    one_shot_path: str | None = None,
) -> bool:
    """Remove a job by ID.

    ``actor`` and ``source`` are required so every caller-requested
    removal is attributable at this mutation seam. Automated one-shot
    callers additionally provide ``one_shot_path`` to retain their
    distinct audit outcome and path discriminator.

    Raises :class:`CronStoreBusy` on lock contention; see
    :meth:`remove_job_async` for the event-loop-safe variant.

    A caller-requested removal also deletes the job's run history, whichever
    surface asked for it. An automated one-shot removal keeps it: the run
    path appends that run's record after the removal.
    """
    row = self._remove_job_locked(job_id)
    ok = row is not None
    if row is not None and one_shot_path is None:
        _remember_deleted_app_jobs([row], actor=actor)
        self._delete_history_of([job_id])
    self._audit_requested_removal(
        job_id,
        removed=ok,
        actor=actor,
        source=source,
        one_shot_path=one_shot_path,
    )
    if ok:
        self._arm_timer()
    return ok


async def remove_job_async(
    self: CronService,
    job_id: str,
    *,
    actor: str,
    source: str,
    one_shot_path: str | None = None,
) -> bool:
    """Event-loop-safe :meth:`remove_job`: the lock+save runs off the loop.

    Raises :class:`CronStoreBusy` (retryable) on sustained contention.
    """
    row = await asyncio.to_thread(self._remove_job_locked, job_id)
    ok = row is not None
    if row is not None and one_shot_path is None:
        await asyncio.to_thread(_remember_deleted_app_jobs, [row], actor=actor)
        await asyncio.to_thread(self._delete_history_of, [job_id])
    self._audit_requested_removal(
        job_id,
        removed=ok,
        actor=actor,
        source=source,
        one_shot_path=one_shot_path,
    )
    if ok:
        self._arm_timer()
    return ok


async def remove_job_if_async(
    self: CronService,
    job_id: str,
    *,
    expected_revision: str,
    revision_of: Callable[["CronJob"], str],
    actor: str,
    source: str,
) -> str:
    """Compare-and-delete: remove *job_id* only while ``revision_of(job)`` still
    equals *expected_revision*, read and deleted under one store lock off the
    loop. Returns ``"removed"``, ``"not_found"`` or ``"changed"``; raises
    :class:`CronStoreBusy` on sustained contention.

    A removal here is caller-requested, so it deletes the job's run history
    like :meth:`remove_job_async` does.
    """
    outcome, row = await asyncio.to_thread(
        self._remove_job_if_locked, job_id, expected_revision, revision_of
    )
    if row is not None:
        await asyncio.to_thread(_remember_deleted_app_jobs, [row], actor=actor)
        await asyncio.to_thread(self._delete_history_of, [job_id])
    if outcome == "changed":
        self._audit_refused_removal(job_id, actor=actor, source=source)
    else:
        self._audit_requested_removal(
            job_id, removed=outcome == "removed", actor=actor, source=source
        )
    if outcome == "removed":
        self._arm_timer()
    return outcome


def _audit_refused_removal(self: CronService, job_id: str, *, actor: str, source: str) -> None:
    """Audit a compare-and-delete the live job's fingerprint refused."""
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    try:
        seams.sel.sel().log_api_access(
            caller=actor,
            operation="cron.remove",
            outcome="denied",
            source=source,
            resources=f"job_id={job_id} reason=changed_since_apply",
        )
    except Exception:
        logger.warning("SEL audit for cron removal failed (job %s)", job_id, exc_info=True)


def defer_removal(self: CronService, job_id: str, fired: CronSchedule | None = None) -> None:
    """Queue a one-shot job for removal on the next timer tick.

    With *fired*, the schedule that fired, it queues a consumed ``delete_after_run``
    one-shot: the run finalizer (``_run_job_isolated``) calls it on the event loop
    before it releases the run's claim, and the result merge, under the store lock,
    for a consume it could not save. The merge that deletes the row first waits for
    the store lock (and may give up with :class:`CronStoreBusy`), and until a removal
    lands the finished job is still ENABLED on disk, so a tick that locks first would
    fire it again — duplicate execution and a duplicate user-visible notification.
    The consume is the fired schedule's: the drain keeps a row another writer gave a
    new one since.

    Without *fired* it queues a script's ``Done()``: the gateway calls it on the
    event loop when an immediate :meth:`remove_job_async` could not reach the store
    (busy, unreadable or not yet migrated), as nothing retries that fire-and-forget
    removal. It is the script's own request whatever the schedule, so its entry has
    no schedule (``None``), replaces a consume's, and is never replaced by one: it
    outranks a consume queued before or after it, one that lands while a drain runs
    included.

    Two-layer guarantee:

    * **Immediate** — the job is disabled IN MEMORY right now so the very
      next :meth:`_on_timer` due-scan skips it (covers the window where the
      store is unchanged and ``_sync`` does not reload).
    * **Durable** — the id is recorded so :meth:`_drain_pending_removals_locked`,
      invoked from the timer tick's worker-thread transaction while it
      already holds the store lock (:meth:`_tick_scan_locked`), deletes it
      from disk. The drain runs BEFORE the due-scan, so even a
      ``_sync`` reload that re-enables the job (``enabled`` is derived from
      persisted pause flags, not the removal intent) cannot let it fire.

    Idempotent and cheap; safe to call for an id already queued.
    """
    # A queued Done() is an entry of its own, not an absence: a drain claims the
    # queue before it reads these entries, so a consume that lands in between
    # finds the id in neither set and would read as the first request for it.
    if fired is None or self._fired_schedules.get(job_id, fired) is not None:
        self._fired_schedules[job_id] = fired
    for job in self._jobs:
        if job.id == job_id:
            job.enabled = False
            break
    self._pending_removals.add(job_id)


def _run_unsettled(job: CronJob, settling: Collection[str] = ()) -> bool:
    """Whether *job* holds the claim of a delivered run that dispatched and has not settled.

    That claim is the run's only record until its row is filed (the run settles it,
    or the next start files it as cut), so the job is not removed with it.
    """
    # A claim marked ``merged`` whose run has finished (*settling*: its row is filed, and
    # it waits only for that merge) holds nothing: the merge owes the removal,
    # and the drain's own write lands both. One whose run is still before its row (the
    # held run record marks the claim in memory first) keeps holding it.
    return any(
        "note" not in c
        and not c.get("queued")
        and not c.get("held")
        and not (c.get("merged") and c.get("run") in settling)
        for c in job.delivery_claims
    )


def _save_drain_state(service: CronService) -> None:
    """Save a drain that removed nothing but changed a hold. Under the store lock.

    A store that cannot be written leaves the change in memory only, so the next
    ``_sync`` reloads the file rather than a later save landing it half-made.
    """
    try:
        service._save()
    except BaseException as exc:
        service._reset_fingerprint()
        if not isinstance(exc, CronStoreUnreadable):
            raise
        logger.warning("Deferred cron removal hold not persisted: %s", exc)


def _drain_pending_removals_locked(
    self: CronService, settling: Collection[str] = frozenset()
) -> list[str]:
    """Delete jobs queued via :meth:`defer_removal`. MUST hold the store lock.

    Returns the ids actually removed (sorted, empty when nothing drained)
    so the caller can SEL-audit them after releasing the store lock.

    Called from :meth:`_tick_scan_locked` (the timer tick's worker-thread
    transaction) inside its ``_file_lock`` block, so the delete+save is
    serialized against every other
    mutator exactly like the other locked cores. Removes only the queued
    ids still present after the tick's ``_sync``; saves once iff something
    was actually removed (an all-missing queue never rewrites the file).
    An id absent from the reloaded store was already removed elsewhere, so dropping it
    is correct -- but ONLY when the load succeeded. Under ``_load_failed``
    the list is unknown rather than empty, so this returns before claiming
    (see the guard below) instead of intersecting against nothing.

    Cross-thread safety: this drain runs in the timer tick's WORKER thread
    while :meth:`defer_removal` adds ids from the EVENT-LOOP thread. The
    queue is claimed with a single-bytecode tuple swap
    (``pending, self._pending_removals = self._pending_removals, set()``),
    which is atomic under the GIL. A concurrent ``defer_removal`` add
    therefore lands EITHER in ``pending`` (drained now) OR in the fresh
    replacement set (drained next tick) — it can never fall into the gap
    between a read and a reset and be silently erased. ``present`` is
    computed AFTER the swap so the intersection sees the post-swap job
    list, and the in-memory disable performed by ``defer_removal`` keeps
    even an id deferred to the next tick from re-firing meanwhile.
    """
    if self._load_failed:
        if not self._pending_removals:
            return []
        # Return WITHOUT claiming. The claim below is a reset, and `present`
        # is built from `self._jobs`, which a failed load has emptied -- so
        # the intersection would be empty and the early return below would
        # drop the whole queue before ever reaching the `_save` its requeue
        # arm guards. Absence from an unloaded list means "unknown", not
        # "already removed", and dropping the intent lets the repaired store
        # re-run a completed one-shot and notify a second time.
        logger.warning("Deferred cron removals held: store unreadable, retrying next tick")
        return []
    # A one-shot consume held until its rows file (``removal_held``, below) is in the
    # store, so the drain after a restart finishes it too. A job moved to another
    # schedule since is the owner's again: the hold goes, and the pause it set with it.
    lifted = False
    for job in self._jobs:
        if not job.removal_held:
            continue
        if job.removal_held != schedule_identity(job):
            # Only the hold's own pause goes: one the owner asked for, before the hold
            # or since (an edit saved paused), is ``user_pause_requested``. After a
            # restart this also drops a held Done(): the job is the owner's again.
            job.removal_held, job.user_paused = "", job.user_pause_requested
            job.enabled = not (job.user_paused or job.auto_paused)
            lifted = True
        elif job.id not in self._pending_removals:
            self._fired_schedules.setdefault(job.id, job.schedule)
            self._pending_removals.add(job.id)
    if not self._pending_removals:
        if lifted:
            _save_drain_state(self)
        return []
    # Atomic claim-and-reset (see docstring) — do NOT split into a read
    # (``& present``) followed by ``.clear()``; an id added between those
    # two steps would be erased without ever being deleted from disk, so
    # the completed one-shot would re-fire and re-notify.
    pending, self._pending_removals = self._pending_removals, set()
    # A one-shot's queued ``delete_after_run`` consume belongs to the schedule that
    # fired (``_fired_schedules``, written by ``defer_removal``), as in the result
    # merge: a row another writer made recurring since keeps it, enabled as the
    # store says rather than as ``defer_removal`` left it. A Done() removal's entry
    # is ``None``: it is the script's own request.
    for job in self._jobs:
        fired = self._fired_schedules.get(job.id) if job.id in pending else None
        if fired is not None and job.schedule != fired:
            pending.discard(job.id)
            # Only a drain deletes an entry. A Done() the event loop queued since
            # the read loses its entry here, but its id is in the fresh queue, and
            # a queued id with no entry is removed whatever its schedule.
            del self._fired_schedules[job.id]
            job.enabled = not (job.user_paused or job.auto_paused)
    present = {j.id for j in self._jobs}
    to_remove = pending & present
    for jid in pending - to_remove:
        self._fired_schedules.pop(jid, None)
    # A delivered schedule's claim can owe a history row (an append that failed while
    # the merge that would have deleted the job was busy, or a delivery decided during
    # its run), and the claim is that row's only durable copy. A job whose rows do not
    # all file stays, paused and its consume recorded on it (``removal_held``), so
    # neither a later tick nor a restart runs it again; a later drain files the rows
    # and removes it.
    owed = {j.id: len(j.delivery_claims) for j in self._jobs if j.id in to_remove}
    owing = {j.id for j in self._jobs if j.id in to_remove and self._file_owed_rows_locked(j)}
    # A run whose claim has not settled (its merge or row still to come) holds the
    # removal too, but in memory only: its claim, on disk, already keeps the job safe
    # through an exit (the next start's settle holds a cut one-shot's consume), and its
    # merge or settle follows within a tick, so nothing is written or told for it.
    # *settling*: the runs whose settle owes no row (``_settling_runs``), read on the
    # loop that writes them. One whose row is still owed in memory holds the removal
    # until its settle turns the claim into that row, which the drain files first.
    held = owing | {j.id for j in self._jobs if j.id in to_remove and _run_unsettled(j, settling)}
    # Written and told once per hold, not on every tick it lasts.
    newly_held = {j.id for j in self._jobs if j.id in owing and not j.removal_held}
    for job in (j for j in self._jobs if j.id in newly_held):
        job.enabled, job.user_paused = False, True
        job.removal_held = schedule_identity(job)
    if newly_held:
        logger.warning(
            "Deferred cron removals held until their history rows file: %s", sorted(newly_held)
        )
    to_remove -= held
    self._pending_removals |= held
    if not to_remove:
        filed = any(len(j.delivery_claims) != owed[j.id] for j in self._jobs if j.id in held)
        if newly_held or lifted or filed:
            _save_drain_state(self)
        return []
    # BACKGROUND tick: a failed epoch bump must not crash the scan, but
    # it must also not let the delete proceed (the saved grant record
    # would be replayable once the epoch state heals). Requeue exactly
    # like the store-unreadable case and retry next tick.
    try:
        if to_remove:
            self._bump_grant_epochs_for(to_remove)
    except (OSError, ValueError):
        logger.warning("Deferred cron removals held: grant-epoch bump failed", exc_info=True)
        self._pending_removals |= pending
        self._reset_fingerprint()  # the held rows' pause and filed entries are not saved
        return []
    # A Done()/delete_after_run job that self-removes retires its principal
    # just as a CLI remove does, so its children are released in the SAME
    # save (see _remove_job_rows).
    restore = self._remove_job_rows(to_remove)
    # BACKGROUND writer: this runs inside the due-scan, so an unreadable
    # store must not abort the tick and stop every other job. The deferred
    # delete simply stays pending until the store is readable again.
    try:
        self._save()
    except BaseException as exc:
        # EVERY save failure rolls back, not just CronStoreUnreadable. _save
        # also raises bare OSError (ENOSPC/EROFS/EIO out of atomic_write),
        # which a narrow `except CronStoreUnreadable` let past this block
        # entirely: the child owners stayed cleared in memory while disk still
        # named the old owner, the queue stayed empty, and the fingerprint
        # still matched the untouched file so no _sync would ever reload the
        # truth back. The next successful save then persisted the cleared
        # owners -- a silent release nothing asked for, from a removal that
        # never happened.
        for child, previous_owner, previous_origin in restore:
            child.session_key, child.released_app_origin = previous_owner, previous_origin
        # REQUEUE, or the intent is lost outright. The claim above already
        # emptied the queue, so the comment's promise that the delete "stays
        # pending until the store is readable again" only holds if it is put
        # back: the next _sync reloads the job from the file that still holds
        # it, and a completed one-shot would run and notify a SECOND time.
        # Union rather than assignment -- a concurrent defer_removal may have
        # added to the fresh replacement set since the swap.
        self._pending_removals |= to_remove
        # self._jobs still has the removed rows filtered out, and only a
        # reload can put them back -- so drop the fingerprint to force one.
        # Without it the retry above is a promise nothing can keep: the next
        # drain intersects the requeued ids against a _jobs that omits them,
        # finds nothing to remove, and silently drops the intent.
        self._reset_fingerprint()
        if isinstance(exc, CronStoreUnreadable):
            logger.warning("Deferred cron removal not persisted: %s", exc)
            # Empty list, not a bare return: the caller SEL-audits what came
            # back, and nothing was durably removed.
            return []
        # Anything else is a real write fault, not the tolerated
        # store-unreadable case: surface it rather than reporting a quiet
        # no-op tick after the disk refused the write.
        raise
    for jid in to_remove:
        self._fired_schedules.pop(jid, None)
        logger.info("Removed deferred one-shot cron job %s", jid)
    # SEL audit is the CALLER's job (post-lock): this method runs inside
    # the caller's ``_file_lock`` transaction, and the first ``sel()`` of a
    # process constructs the log (trust-dir + HMAC key read), which must
    # never extend the store-lock hold past the CronStoreBusy timeout.
    return sorted(to_remove)


def _bump_grant_epochs_for(self: CronService, removed_ids: set[str]) -> None:
    """Kill the secret grants of jobs about to be deleted from the store.

    A deleted job's record (mapping + active pin) survives as
    agent-readable history, and the store file is agent-writable:
    without an epoch bump, re-creating the job from the saved record
    would let the runner verify the old pin and inject the secret
    again. Bumping BEFORE the store swap keeps the revoke fence's
    fail-closed direction — and a FAILED bump (unwritable/corrupt epoch
    state) raises so the caller ABORTS the delete: deleting while the
    old epoch is still live would leave the saved record replayable the
    moment the epoch state heals. Owner-driven removal paths propagate
    the error; background ticks catch it and requeue/skip the delete
    instead of crashing the scan.
    """
    # An id with a LIVE epoch entry must bump even when the record no
    # longer carries grant fields: the store is agent-writable, so an
    # agent can CLEAR the fields, delete the job, and replay the saved
    # mapping+pin into a re-created job — the pin was minted under the
    # still-committed epoch. An id with neither grant fields nor an
    # epoch entry never had an active pin minted (pins are HMAC-keyed
    # and only the approval path commits entries), so skipping it is
    # safe and keeps the epoch file bounded across one-shot job churn.
    epoch_ids = cron_script.grant_epoch_ids() if removed_ids else set()
    for j in self._jobs:
        if j.id in removed_ids and (j.secret_env or j.secret_env_pin or j.id in epoch_ids):
            cron_script.bump_grant_epoch(j.id)
        # The job's allowed deny rules are pinned the same way, under their own key.
        # A plain bump could land on a minted generation, so it moves to a fresh one.
        allow_keys = {f"{DENY_ALLOW_EPOCH_PREFIX}{j.id}", f"{DENY_ALLOW_GEN_PREFIX}{j.id}"}
        if j.id in removed_ids and (j.deny_rule_allows_pin or allow_keys & epoch_ids):
            from kiro_crew.dashboard.cron_deny_allow import kill_allows

            kill_allows(j.id)


def _stamp_released_app_origin(job: CronJob, maker_jobs: list[CronJob]) -> None:
    """Record in ``released_app_origin`` the app whose job made *job*, before release.

    Call it while ``job.session_key`` still names the maker. A job with its own
    ``app:`` stamp keeps that, and a maker chain that ends at a person records
    nothing. ``created_by`` is never written here, so app cleanup, pause and the
    app's own listing still select only the jobs the app created.
    """
    from kiro_crew.apps.cron_sdk import app_owner_name
    from kiro_crew.dashboard.token_auth_callers import _cron_job_owner

    if not app_owner_name(job.created_by):
        app = _cron_job_owner(maker_jobs, job.id)
        if app:
            job.released_app_origin = app


def _remove_job_rows(self: CronService, removed_ids: set[str]) -> list[tuple[CronJob, str, str]]:
    """Filter ``removed_ids`` out of ``self._jobs`` and cascade the release.

    The ONLY sanctioned spelling of a structural remove. Every site that
    drops a job's row from ``self._jobs`` must route through this helper so
    the removal and the release of the removed jobs' children land in the
    SAME save -- a bare list-comprehension filter compiles and passes tests
    while silently skipping the cascade, stranding every child the removed
    cron owns. ``test_cron_remove_rows_structural.py`` fails any filter
    site that bypasses this helper.

    Same contract as :meth:`_release_children_of_removed`: IN-LOCK ONLY,
    after ``_sync_for_write()``; the caller must ``_save()`` afterwards and
    on save failure restore the returned ``(job, previous_owner, previous_origin)`` triples
    (and reset the fingerprint where its path requires it). Grant-epoch
    bumps read the live rows, so callers bump BEFORE calling this.
    """
    maker_jobs = self._jobs
    self._jobs = [j for j in maker_jobs if j.id not in removed_ids]
    return self._release_children_of_removed(removed_ids, maker_jobs=maker_jobs)


def _release_children_of_removed(
    self: CronService, removed_ids: set[str], *, maker_jobs: list[CronJob]
) -> list[tuple[CronJob, str, str]]:
    """Clear ownership on jobs whose cron principal is among ``removed_ids``.

    IN-LOCK ONLY: callers must already hold :meth:`_file_lock`, must have
    reloaded through ``_sync_for_write()``, must have filtered the removed
    rows out of ``self._jobs`` first (so a removed job cannot release
    itself), and must ``_save()`` afterwards — the point is that a removal
    and the release it implies land in ONE atomic write, never as two
    transactions a crash could split.

    Removing a cron retires its principal: ``cron:<job id>`` is presented
    only by runs of that job, so once the row is gone no session can ever
    present the key again and any job it created is manageable by nobody —
    ``cron_list`` omits it, ``cron_update``/``cron_remove`` answer "job not
    found", and it keeps firing. That is the same dead-owner state the
    history-delete funnel exists to prevent, and the funnel cannot cover it:
    it deliberately SKIPS a live cron principal, so a transcript deleted
    before the cron is removed leaves nothing behind to notice later.

    Released, not deleted or re-parented — the same semantics the delete
    funnel uses. A child is the user's own scheduled work; only its owner is
    gone, so it drops to the documented ownerless state the CLI and the
    Schedule page manage rather than a third state or a guessed new parent.

    Matches through :func:`cron_owner_matches`, the one matcher every release
    path shares, so a child stamped under a longer spelling
    (``cron:<parent>:<run id>``, ``cron:<parent>:<agent>``) is caught too.
    A released child whose maker chain is an app's keeps that app in
    ``released_app_origin``; ``maker_jobs`` includes the removed rows so their
    maker chains can still be resolved. Returns ``(job, previous_owner,
    previous_origin)`` triples so a failed ``_save()`` can restore both fields.
    """
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    if not removed_ids:
        return []
    targets = {f"cron:{job_id}" for job_id in removed_ids if job_id}
    restore: list[tuple[CronJob, str, str]] = []
    for job in self._jobs:
        if not job.session_key:
            continue
        if not any(seams.cron_owner_matches(job.session_key, target) for target in targets):
            continue
        restore.append((job, job.session_key, job.released_app_origin))
        _stamp_released_app_origin(job, maker_jobs)
        job.session_key = ""
    if restore:
        logger.info(
            "Released %d cron job(s) whose owning cron was removed: %s",
            len(restore),
            ", ".join(sorted(job.id for job, _, _ in restore)),
        )
    return restore


def _remove_jobs_locked(self: CronService, job_ids: list[str]) -> tuple[list[CronJob], list[str]]:
    """Sync core of :meth:`remove_jobs` — lock/reload/mutate/save only.

    Deliberately does NO timer work so it is safe to run in an executor
    thread (``_arm_timer`` needs the event loop). Cross-thread safety:
    every other store mutation also takes ``_file_lock`` — flock on
    separate fds mutually excludes within the process too — so a
    concurrent loop-side mutation blocks until this completes.

    Returns ``(removed_rows, missing_ids)`` in input order; each removed row
    is the job as the reloaded store held it.
    """
    removed: list[CronJob] = []
    missing: list[str] = []
    with self._file_lock():
        self._sync_for_write()
        present = {j.id: j for j in self._jobs}
        targets = set()
        for jid in job_ids:
            if jid in present:
                removed.append(present[jid])
                targets.add(jid)
            else:
                missing.append(jid)
        if targets:
            self._bump_grant_epochs_for(targets)
            restore = self._remove_job_rows(targets)
            try:
                self._save()
            except BaseException:
                for child, previous_owner, previous_origin in restore:
                    child.session_key, child.released_app_origin = previous_owner, previous_origin
                # The removed rows are still filtered out of self._jobs and only
                # a reload can put them back, so drop the fingerprint to force
                # one. Without it the cache is missing rows that are still on
                # disk while the fingerprint says it agrees with disk: the next
                # _save() skips the reload and persists the removal this caller
                # was told had failed, completing the parent's removal while its
                # children keep the ownership just rolled back.
                self._reset_fingerprint()
                raise
            logger.info("Removed %d cron job(s) in batch", len(targets))
    return removed, missing


async def remove_jobs(
    self: CronService, job_ids: list[str], *, actor: str, source: str
) -> tuple[list[str], list[str]]:
    """Remove many jobs under ONE lock/reload/save, off the event loop.

    ``actor`` and ``source`` are required so the completed batch is
    audited here after persistence, outside the store lock.

    Returns ``(removed_ids, missing_ids)`` preserving input order. Looping
    :meth:`remove_job` per id would pay the file-lock + reload +
    full-serialize + atomic-write cost PER id on the event loop — with up to
    500 ids that starves every other gateway task (and on slow/network
    storage even one save can stall). The disk work
    runs in a worker thread; only ``_arm_timer`` (asyncio.create_task)
    runs back on the loop, and only when something was actually removed.
    """
    requested = list(job_ids)
    rows, missing = await asyncio.to_thread(self._remove_jobs_locked, requested)
    removed = [j.id for j in rows]
    if removed:
        await asyncio.to_thread(_remember_deleted_app_jobs, rows, actor=actor)
        await asyncio.to_thread(self._delete_history_of, removed)
    self._audit_requested_batch_removal(requested, removed, missing, actor=actor, source=source)
    if removed:
        self._arm_timer()
    return removed, missing


def _audit_requested_batch_removal(
    self: CronService,
    requested: list[str],
    removed: list[str],
    missing: list[str],
    *,
    actor: str,
    source: str,
) -> None:
    """Audit one caller-requested batch after persistence and off-lock."""
    from kiro_crew import cron as seams  # the facade holds the patched names; it imports us

    try:
        seams.sel.sel().log_api_access(
            caller=actor,
            operation="cron.batch_delete",
            outcome="ok" if removed else "failed",
            source=source,
            resources=f"requested={requested} deleted={removed} failed={missing}",
        )
    except Exception:
        logger.warning("SEL audit for cron batch removal failed", exc_info=True)


def remove_jobs_sync(
    self: CronService, job_ids: list[str], *, actor: str, source: str
) -> tuple[list[str], list[str]]:
    """Synchronous sibling of :meth:`remove_jobs` — ONE atomic locked batch.

    Removes every id in ``job_ids`` under a SINGLE :meth:`_remove_jobs_locked`
    lock/reload/save transaction (not a per-id loop), so a contended store
    either removes them all or removes none and raises :class:`CronStoreBusy`
    — there is no partial-removal state that could leave some jobs orphaned
    and still enabled. Returns ``(removed_ids, missing_ids)``.

    Synchronous: only for loop-less callers / the offloaded ``CronSDK``
    facade (the ``_file_lock`` loop-safety guard rejects it on a running
    loop). On the loop use :meth:`remove_jobs`. Like :meth:`remove_jobs`, it
    deletes the removed jobs' run history.
    """
    requested = list(job_ids)
    rows, missing = self._remove_jobs_locked(requested)
    removed = [j.id for j in rows]
    if removed:
        _remember_deleted_app_jobs(rows, actor=actor)
        self._delete_history_of(removed)
    self._audit_requested_batch_removal(requested, removed, missing, actor=actor, source=source)
    if removed:
        self._arm_timer()
    return removed, missing


def _remove_jobs_by_owner_locked(
    self: CronService,
    owner_prefix: str,
    *,
    keep: Callable[[CronJob], bool] | None = None,
) -> list[str]:
    """Select AND remove every job owned by ``owner_prefix`` under ONE lock.

    A job for which ``keep(job)`` is true is left in place: same id, same run
    history, same enabled state. ``keep`` is called inside the lock on the
    reloaded jobs, so it judges the same snapshot the removal acts on; it must
    not touch the store.

    Sync core of :meth:`remove_jobs_by_owner` — lock/reload/select/mutate/
    save only, no timer work (so it is safe in an executor thread;
    ``_arm_timer`` needs the event loop). The critical property over
    passing in a pre-computed id list: the ownership SELECTION happens
    AFTER the in-lock ``_sync()`` reload, against the authoritative on-disk
    state — not against a possibly-stale in-memory/cache snapshot taken
    before the lock. A job created by this owner in another process since
    the last cache refresh is therefore still seen and removed, closing the
    cross-process orphan window where a cache-only ``list_jobs()`` id
    snapshot would miss it and leave it ENABLED after the app is deleted.

    All-or-nothing within the single ``_file_lock`` transaction: a contended
    store raises :class:`CronStoreBusy` before any mutation. Returns the
    list of removed ids.

    Selects through :meth:`_sync_for_write`, not ``_sync()``, because an EMPTY
    owned set is not an authoritative one. ``_load`` degrades an unreadable
    store to an empty job list, so the selection below would answer zero for a
    reason unrelated to ownership, skip the ``if removed`` branch, never reach
    ``_save()`` -- the only raiser on this path -- and return ``[]``. Uninstall
    reads that as "this app owned nothing" and deletes the app while its
    still-ENABLED jobs remain on disk to resume once the store parses again.
    ``_sync_for_write`` refuses first. A missing or honestly empty store leaves
    ``_load_failed`` clear, so a fresh install still tears down silently.
    """
    removed: list[str] = []
    with self._file_lock():
        self._sync_for_write()
        removed = [
            j.id
            for j in self._jobs
            if getattr(j, "created_by", "") == owner_prefix and not (keep is not None and keep(j))
        ]
        if removed:
            targets = set(removed)
            self._bump_grant_epochs_for(targets)
            restore = self._remove_job_rows(targets)
            try:
                self._save()
            except BaseException:
                for child, previous_owner, previous_origin in restore:
                    child.session_key, child.released_app_origin = previous_owner, previous_origin
                # The removed rows are still filtered out of self._jobs and only
                # a reload can put them back, so drop the fingerprint to force
                # one. Without it the cache is missing rows that are still on
                # disk while the fingerprint says it agrees with disk: the next
                # _save() skips the reload and persists the removal this caller
                # was told had failed, completing the parent's removal while its
                # children keep the ownership just rolled back.
                self._reset_fingerprint()
                raise
            logger.info("Removed %d cron job(s) owned by %s", len(removed), owner_prefix)
    return removed


async def remove_jobs_by_owner(
    self: CronService,
    owner_prefix: str,
    *,
    keep: Callable[[CronJob], bool] | None = None,
) -> list[str]:
    """Remove every job owned by ``owner_prefix`` under ONE lock, off-loop.

    Jobs ``keep`` accepts are kept (see :meth:`_remove_jobs_by_owner_locked`).
    Selects and removes in a SINGLE :meth:`_remove_jobs_by_owner_locked`
    lock/reload/select/save transaction — the owner scan runs against the
    in-lock reloaded on-disk state, so a job another process created for
    this owner since the last cache refresh is still removed (no
    cross-process orphan window). All-or-nothing; propagates
    :class:`CronStoreBusy` on a contended store. The disk work runs in a
    worker thread; only ``_arm_timer`` runs back on the loop, and only when
    something was actually removed. Returns the removed ids.
    """
    removed = await asyncio.to_thread(self._remove_jobs_by_owner_locked, owner_prefix, keep=keep)
    if removed:
        self._arm_timer()
    return removed


def remove_jobs_by_owner_sync(self: CronService, owner_prefix: str) -> list[str]:
    """Synchronous sibling of :meth:`remove_jobs_by_owner` — ONE atomic
    locked select+remove batch.

    Selects and removes every job whose ``created_by == owner_prefix``
    under a SINGLE :meth:`_remove_jobs_by_owner_locked` transaction (the
    owner scan runs on the in-lock reloaded state, so a cross-process
    creation is still caught). All-or-nothing; raises
    :class:`CronStoreBusy` on a contended store.

    Synchronous: only for loop-less callers / the offloaded ``CronSDK``
    facade (the ``_file_lock`` loop-safety guard rejects it on a running
    loop). On the loop use :meth:`remove_jobs_by_owner`. Returns the removed
    ids.
    """
    removed = self._remove_jobs_by_owner_locked(owner_prefix)
    if removed:
        self._arm_timer()
    return removed
