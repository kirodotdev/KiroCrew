"""A slot's lifecycle after create: the shared close path and delete, and the idle
cleanup sweep.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypeVar

from aiohttp import web

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import (
        _FILE_CHANGES_DRAIN_SECS,
        _GUARDED_WRITE_WAIT_SECS,
        _SLOW_CLOSE_STAGE_SECS,
        DashboardState,
        NudgeLoop,
        SlotCloseError,
        SlotRegistry,
        _ChatSlot,
        _history_key_for,
        _persist_handover_tail,
        _replacement_shares_transcript,
        _resettle_restricted_key,
        _sync_dashboard_slots,
        _teardown_drain_basis,
        _unblock_pending_waits,
        body_int,
        close_as_person,
        close_in_flight,
        cron_creator_admission,
        cron_slot_creator,
        deny_app_slot_access,
        effective_session_key,
        load_window_off_loop,
        logger,
        loop_slot_keys,
        note_slot_closed,
        read_bounded_json,
        record_deferred_dismissal,
        save_slot_off_loop,
        sel,
        select_idle_slot_keys,
        session_deletion_confirmed,
        slot_history_key,
        slot_not_found,
        time,
    )

from kiro_crew.dashboard.slot_close_handoff import (
    _begin_teardown,
    _hand_off_cards_when_the_turn_ends,
    _notify_unsaved_messages,
    _reopen_after_failed_close,
)

_T = TypeVar("_T")


def _slot_still_ours(state: DashboardState, name: str, slot: _ChatSlot) -> bool:
    """Return True iff no OTHER slot object has taken over ``name`` in ``_slots``.

    A close pops the slot, then awaits (task cancel, ``save_slot_off_loop``,
    ``sessions.remove``). A concurrent same-key recreate (POST /api/chat, or the
    session_close MCP verb) can mint a REPLACEMENT slot for the same key inside
    that window, and only THAT is what the destructive teardown steps must yield
    to. So the discriminator is "a DIFFERENT object owns the key", not "our object
    owns the key": an absent key is the ORDINARY post-pop state of every close, so
    ``None`` counts as still ours. Reading it the other way would make the guard
    fire on every close and skip the teardown it guards.

    Synchronous and purely read-only: no side effects, and it touches neither the
    loop, the session map, nor history. Callers use it to decide whether the
    KEY-SCOPED steps (``sessions.remove`` on ``dashboard:{name}``, the failure-arm
    ``_slots`` restore) would clobber a live replacement, and skip them if so. The
    archival history write is NOT key-scoped — see
    :func:`_replacement_shares_transcript`.
    """
    current = state._slots.get(name)
    return current is None or current is slot


def _session_still_live(state: DashboardState, session_key: str, context: str) -> bool:
    """Return whether a slot or runtime still owns *session_key*."""
    from kiro_crew.dashboard.session_owners import runtime_owns_session

    return runtime_owns_session(state, session_key, context)


async def _restore_original_after_failed_close(
    state: DashboardState,
    name: str,
    slot: "_ChatSlot",
    retired_loop: "NudgeLoop | None",
    appended: int = 0,
) -> bool:
    """Put a popped original back after its close could not persist it; True if it came back.

    The compensation the plain save-failure arm of :func:`_close_slot` performs,
    for every arm that reaches the same state -- an original popped from the
    registry whose unsaved tail did not reach disk. Restored only while the key
    is still free or still this slot's (:func:`_slot_still_ours`): a replacement
    already published owns the name, and clobbering it would lose ITS state for
    the original's. With the tab back, the loop retired for the close comes back
    too (a restored session with no clock is an abandoned unattended worker),
    and the app's record of the dismissal is taken back -- only when the tab did
    come back, since with a replacement on the key the dismissal DID happen for
    the original. The key-scoped restricted marker is re-derived from whoever
    holds the name afterwards. The caller reports the close as failed and, for
    a restored tab, releases the admission fence (``close_slot``'s outer
    ``finally`` does it for the single-tab close; the sweep does it itself).
    """
    restored = _slot_still_ours(state, name, slot)
    if restored:
        state._slots[name] = slot
        _emit_archived_rows(slot, appended)
    _resettle_restricted_key(state, name)
    await _restore_slot_nudge_loop(retired_loop, lambda: state.get_slot(name) is slot)
    if slot._app and restored:
        from kiro_crew.apps.teardown import (
            notify_slot_close_undone,  # circular: apps.teardown -> apps.bridges
        )

        if not await notify_slot_close_undone(slot._app, name):
            logger.error(
                "Could not take back the dismissal for app %r on %r; it may still "
                "consider this slot closed",
                slot._app,
                name,
            )
    elif slot._app:
        logger.warning(
            "Slot %s was taken over while its close was persisting, so app %r keeps "
            "the dismissal: the original tab is gone and resuming its worker would "
            "target the replacement now holding this key",
            name,
            slot._app,
        )
    _sync_dashboard_slots(state)
    state.push_slots_update()
    return restored


class _NudgeRetireFailed(Exception):
    """A slot close could not retire the slot's auto-nudge loop.

    Carries the loop so the caller can put it back in MEMORY, which is the point:
    the failure happens between ``remove()``'s in-memory drop and its registry
    write, so memory and disk disagree until one of them is corrected. Restoring
    memory re-agrees with the still-armed disk, leaving the session open and
    still driven rather than open and abandoned.
    """

    def __init__(self, loop: "NudgeLoop | None") -> None:
        super().__init__("autonudge loop removal on slot close failed")
        self.loop = loop


#: Bound on how long a close waits for the session's resource subscriptions to
#: go. The removal itself keeps running past it; the close does not wait longer.
_RESOURCE_SUBSCRIPTION_RETIRE_SECS = 5.0


async def _retire_resource_subscriptions(state: DashboardState, *session_keys: str) -> None:
    """Drop the closed sessions' MCP resource subscriptions (RFC §4.7).

    Runs only once the close has committed, so a close that is refused and
    rolled back keeps them. Fail-soft and bounded: it never fails or stalls the
    close it follows, and every key shares the one bound.
    """
    from kiro_crew.mcp_gateway.resource_subscriptions import (  # circular: mcp_gateway -> config -> dashboard
        retire_session,
        retire_within_bound,
    )

    async def _retire_all() -> int:
        results = await asyncio.gather(
            *(
                retire_session(
                    key,
                    keep=lambda candidate: _session_still_live(
                        state, candidate, f"retiring subscriptions for {candidate}"
                    ),
                )
                for key in session_keys
            ),
            return_exceptions=True,
        )
        removed = 0
        for key, result in zip(session_keys, results):
            if isinstance(result, BaseException):
                logger.error("Resource subscription removal failed for %s", key, exc_info=result)
            else:
                removed += result
        return removed

    what = session_keys[0] if len(session_keys) == 1 else f"{len(session_keys)} closed sessions"
    try:
        await retire_within_bound(_retire_all(), what, timeout=_RESOURCE_SUBSCRIPTION_RETIRE_SECS)
    except Exception:  # noqa: BLE001 - the close has committed; this must not undo its tail
        logger.error("Resource subscription removal failed for %s", what, exc_info=True)


async def _retire_slot_nudge_loop(name: str) -> "NudgeLoop | None":
    """Retire *name*'s auto-nudge loop and return it (None if it had none).

    Retire this slot's loop at the moment the user dismissed the tab.
    "Respect the close" cannot rest on the fire path's rehydrate miss, because
    the fire path adopts THROUGH that miss (see ``_fire_dashboard_nudge``'s
    ``adopt_closed``) or idle archival kills loops terminally. Making the user's
    ✕ the explicit retirement keeps the rule intact without relying on a cache
    miss to enforce it.

    The initial call MUST happen BEFORE the close path's first await, and the
    app-owned path calls it again after its close hook. Two reasons, both of
    which resurrect a session the user closed:

    * The loop's timer can EXPIRE during an await of the close (the turn-cancel
      wait, the history persist, the session teardown). The slot is already out
      of ``state._slots`` by then, so the fire path takes its rehydrate branch
      and restores the transcript with ``adopt_closed=True`` — the very
      transcript the persist is marking closed.
    * Cancelling ``slot.task`` runs ``_run_chat``'s finally, which re-arms the
      timer through ``notify_turn_complete``. Disarming without removing is
      therefore not enough: the clock comes straight back mid-close.

    ``remove_by_slot()`` is what makes this generation-safe: it acquires the
    maintenance transaction before resolving the current loop, so a queued arm
    either lands first and is removed or runs after the synchronous slot pop.
    Its uncontended acquire does not yield, so the initial retirement also
    cancels a scheduled timer before the fire callback gets another turn.
    Legacy loops are removed. Structured monitors instead retain their durable
    outcome and clear their timer, so terminal history remains inspectable.

    The returned loop lets the persist-failure path put the clock back (see
    :func:`_restore_slot_nudge_loop`).

    A removal that FAILS raises :exc:`_NudgeRetireFailed` rather than logging and
    carrying on. Removal drops the loop from memory first and only then writes
    the registry, so a write that raises leaves memory retired while the DISK
    still lists the loop. Swallowing that let the close finish and persist
    the slot as closed, and the next start read the surviving record back: the
    fire path answers the missing slot with ``adopt_closed=True``, so the loop
    rebuilt the dismissed session and ran an unattended turn in it. Locating a
    session the user closed is exactly the outcome this function exists to
    prevent, so the close must not proceed on a half-applied retirement.
    """
    try:
        from kiro_crew.autonudge import (
            get_instance as _autonudge_get,  # circular: autonudge -> dashboard.chat -> chat_handlers
        )

        svc = _autonudge_get()
        if svc is None:
            return None
    except Exception:
        # Only the LOOKUP is tolerated: no service and no loop both legitimately
        # mean "nothing to retire", and neither can leave state half-applied.
        logger.warning("autonudge loop lookup on slot close failed", exc_info=True)
        return None
    try:
        return await svc.remove_by_slot(name)
    except Exception as exc:
        logger.warning("autonudge loop removal on slot close failed", exc_info=True)
        loop = svc.get_by_slot(name)
        raise _NudgeRetireFailed(loop) from exc


async def _restore_slot_nudge_loop(
    loop: "NudgeLoop | None", admission_check: Callable[[], bool]
) -> None:
    """Give a session its clock back after a close that failed to persist.

    The close retires the loop before persisting, so a persist that raises would
    otherwise leave the restored session live with nothing driving it — an
    unattended babysit abandoned by a disk error, with no trace but a log line.

    The replacement carries the REMAINING budget, never a fresh one. ``add()``
    mints a new id and a new ``created_ts``, so the spent allowance is subtracted
    here instead: a failed close must not buy unattended cycles the user never
    granted. A loop whose cycle cap or runtime budget is already spent is not
    restored at all (it was one tick from terminal), and neither is a paused one
    — reviving that would override an explicit stop.
    """
    if loop is None:
        return
    from kiro_crew.autonudge_service.model import MonitorUpdateConflict, is_structured_monitor_loop
    from kiro_crew.probes import WORK_LEDGER

    monitor = getattr(loop, "monitor", None)
    # shortcut: a trust-record loop (self_armed, a default patrol, re-armed at its next bind) or an
    # approval-held one keeps the old path: a re-add carries neither. A gated prompt loop has a
    # monitor but was removed like a prompt loop, so only a structured monitor goes here.
    as_before = loop.self_armed is True or loop.default_patrol is True or loop.approval_stalled
    if monitor is not None and (as_before or is_structured_monitor_loop(loop)):
        if (
            not loop.active
            and monitor.outcome is not None
            and monitor.outcome.value == "session_close"
        ):
            try:
                from kiro_crew.autonudge import (
                    get_instance as _autonudge_get,  # circular: autonudge -> dashboard
                )

                svc = _autonudge_get()
                if svc is not None:
                    await svc.restore_monitor_after_failed_session_close(
                        loop.id,
                        admission_check=admission_check,
                    )
            except Exception:
                logger.warning(
                    "structured monitor restore after failed slot close failed",
                    exc_info=True,
                )
        return
    if not loop.active:
        return
    # Gate and watch are configuration, replayed whole like the banner below. Create-only:
    # a row the slot holds now (a rolled-back removal, a newer arm) stands, by add()'s rules.
    replay: dict = {}
    if not as_before:
        replay = {"gate": loop.gate, "judge": dict(loop.judge) or None, "replace_existing": False}
        if monitor is not None:
            replay["watch"] = WORK_LEDGER if monitor.kind == WORK_LEDGER else ""
            replay["creation_surface"] = monitor.creation_surface
    try:
        from kiro_crew import autonudge  # circular: autonudge -> dashboard.chat -> chat_handlers
        from kiro_crew.autonudge_service.model import runtime_elapsed

        svc = autonudge.get_instance()
        if svc is None:
            return
        cycles_left = loop.max_cycles
        if loop.max_cycles:
            cycles_left = loop.max_cycles - loop.cycle_count
            if cycles_left <= 0:
                return
        runtime_left = loop.max_runtime_secs
        if loop.max_runtime_secs and loop.created_ts:
            if autonudge.runtime_budget_exceeded(loop):
                return
            # >=1: a budget of 0 means UNLIMITED, so a spent-to-the-second
            # remainder must not round into "no budget at all".
            runtime_left = max(
                1, int(loop.max_runtime_secs - runtime_elapsed(loop, loop.created_ts))
            )
        await svc.add(
            loop.slot_key,
            loop.message,
            idle_secs=loop.idle_secs,
            max_cycles=cycles_left,
            stop_sentinel_path=loop.stop_sentinel_path,
            max_runtime_secs=runtime_left,
            # Configuration, so it is replayed WHOLE — unlike the two budgets
            # above, which are deliberately reduced. Omitting it fails silently:
            # ``add()`` defaults it to "", the loop keeps running, and only the
            # transcript rows change — back to the full multi-KB message every
            # cycle, which is the harm the banner exists to remove. The blank is
            # then persisted, so one failed close would discard the setting for
            # good.
            banner=loop.banner,
            admission_check=admission_check,
            **replay,
        )
    except MonitorUpdateConflict:
        logger.info("autonudge loop restore skipped: slot %s holds a loop", loop.slot_key)
    except Exception:
        # Same wedged disk that failed the persist most likely fails this write
        # too. The 500 already tells the caller the close did not happen; the
        # retired loop is visible as gone in the dashboard, not silently dead.
        logger.warning("autonudge loop restore after failed slot close failed", exc_info=True)


def _release_closed_execution(
    state: DashboardState, slot: "_ChatSlot", session_key: str, execution
) -> None:
    """Release a restricted identity after its last consumer and provider stop.

    A PERSISTENT session's vouch is deliberately retained across this close. The
    close is non-destructive -- the conversation is saved and recreated from the
    warm pool when the tab is resumed -- and the ordinary turn-start rebind
    publishes nothing when the selection is unchanged, so withdrawing here leaves
    a resumed member session unvouched and refuses its own-store dispatch until
    a gate-verified admission re-vouches it. That refusal belongs to a restart, which
    empties the map wholesale, not to closing a tab.

    The retained population is bounded by the count cap rather than by a
    withdrawal here, and eviction falls on the least recently USED entry, so a
    closed session is the first entry reclaimed instead of a permanent row.
    """
    from kiro_crew.execution_context import clear_session_execution

    if execution is not None and execution.memory_mode != "persistent":
        # A queued-prompt executor may start after the live carrier is released.
        # Keep the retired slot restricted so that late flush still cannot write.
        slot.memory_mode = execution.with_mode(slot.memory_mode).memory_mode
        closing_tasks = tuple(
            task
            for task in (slot.task, getattr(slot, "_eager_spawn_task", None))
            if isinstance(task, asyncio.Task)
        )

        def release_closed_execution(_finished=None) -> None:
            if any(not task.done() for task in closing_tasks):
                return
            if any(effective_session_key(live) == session_key for live in state._slots.values()):
                return
            if state.sessions.get_provider(session_key) is not None:
                return
            clear_session_execution(session_key, expected=execution)

        # Late cancellation completion retains the old identity until the final
        # consumer stops. CAS prevents this close from erasing a newer choice.
        for task in closing_tasks:
            if not task.done():
                task.add_done_callback(release_closed_execution)
        release_closed_execution()


def _pending_guarded_history_writes(slot: "_ChatSlot") -> set:
    """This slot's guarded history writes that have not finished yet.

    Read SYNCHRONOUSLY, which is what lets a caller decide against a fenced slot
    with no suspension between the read and its decision. Anything that is not a
    real set is an absent registry, the same rule the writer applies when it
    registers a future.
    """
    writes = getattr(slot, "_guarded_history_writes", None)
    if type(writes) is not set:
        return set()
    return {write for write in writes if not write.done()}


async def _await_guarded_history_write(slot: "_ChatSlot", name: str) -> bool:
    """Wait for this slot's guarded history writes to finish; True when none is left.

    ``save_slot_off_loop`` runs a guarded write (one carrying an authorized
    transcript key, which is every truncating save) on a worker thread, and that
    write re-reads the slot map INSIDE the transcript lock to confirm it still
    owns the key. The map is event-loop state, so a retraction landing between
    that re-read and the write's rename commits a truncated snapshot onto
    whatever adopts the key next, and a same-name replacement that resumes the
    same transcript inherits the truncation durably.

    Waiting here inverts the guard: the retraction waits for the write instead of
    the write trying to observe the retraction.

    The wait is on the writes' executor FUTURES, which complete with the worker
    thread. ``_metadata_persist_inflight`` cannot serve here even though it
    counts the same writes: it is released in the awaiting coroutine's
    ``finally``, so a handler cancelled mid-write reads as zero while its thread
    runs on -- precisely the case this wait exists for.

    Callers must fence the slot before calling, or a fresh write can be admitted
    into the wait. A ``False`` return means writes are still outstanding, and the
    caller must NOT retract the name.
    """
    deadline = time.monotonic() + _GUARDED_WRITE_WAIT_SECS
    waited = False
    while True:
        pending = _pending_guarded_history_writes(slot)
        if not pending:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.warning(
                "Slot %s close refused: %d guarded history write(s) still running "
                "after %.1fs, so retracting the name now could commit a truncated "
                "snapshot onto whatever adopts this key next",
                name,
                len(pending),
                _GUARDED_WRITE_WAIT_SECS,
            )
            return False
        if not waited:
            waited = True
            logger.debug("Slot %s close waiting for a guarded history write", name)
        # Wait on the futures themselves rather than polling a counter: a future
        # already awaited elsewhere admits further waiters, and this returns the
        # moment the worker finishes instead of on the next poll tick.
        await asyncio.wait(pending, timeout=remaining)


async def close_slot(
    state: DashboardState,
    slot: "_ChatSlot",
    name: str,
    *,
    pre_pop_check: Callable[[], None] | None = None,
    hand_back: bool = True,
    release_worktrees: bool = True,
    closed_by_self: bool = False,
) -> None:
    """Close a slot while releasing its admission fence on every aborted path.

    A close that returns has committed, so the sessions the closed one managed are
    handed up the manager line here (a no-op unless ``agent.session_manager_chain``),
    and a crewmate's worker loses the worktrees that were its own
    (``crewmate_worktree_scope.release_closed_worker``). The idle sweep passes
    ``hand_back=False`` and ``release_worktrees=False``: an idle archive keeps both,
    so reviving it finds them as they were, and a start still on the archived slot
    goes ahead in its worktree (``crewmate_worktree_scope.note_worker_exit``).
    """
    from kiro_crew.dashboard import crewmate_worktree_scope as worktree_scope

    session_key = effective_session_key(slot)
    cleanup_place: list[Any] = []

    def check_then_reserve_cleanup() -> None:
        # Runs with no await before the pop, so a worker's cleanup is in line for
        # its key, or an archive's exit recorded, before a resume can reopen it or
        # a start find the slot gone, whatever the teardown awaits next.
        if pre_pop_check is not None:
            pre_pop_check()
        if release_worktrees:
            cleanup_place.append(worktree_scope.reserve_worker_cleanup(state, slot))
        else:
            worktree_scope.note_worker_exit(state, slot)

    released = False
    try:
        # Published across the whole frame, restore included: a concurrent vocabulary
        # delete must be able to strip this object while it is out of ``_slots``.
        with close_in_flight(state, name, slot):
            try:
                await _close_slot(
                    state,
                    slot,
                    name,
                    pre_pop_check=check_then_reserve_cleanup,
                    closed_by_self=closed_by_self,
                )
            finally:
                if state.get_slot(name) is slot:
                    _reopen_after_failed_close(state, slot)
        if state.get_slot(name) is not slot:
            # Before the hand-back, so an untaken ready worker is closed, not handed up.
            from kiro_crew.dashboard import ready_worker

            await ready_worker.close_for(state, slot.key)
        if hand_back and state.get_slot(name) is not slot:
            from kiro_crew.dashboard.session_control import hand_back_on_close

            await _timed_close_stage(name, "hand-back", hand_back_on_close(state, slot))
        if release_worktrees and state.get_slot(name) is not slot:
            worktree_scope.release_closed_worker(
                state, slot, session_key, cleanup_place[0] if cleanup_place else None
            )
            released = True
    finally:
        if not released:
            worktree_scope.cancel_worker_cleanup(
                state, slot, cleanup_place[0] if cleanup_place else None
            )


async def _timed_close_stage(name: str, stage: str, step: Awaitable[_T]) -> _T:
    """Await one stage of closing *name*; a warning names it when it is slow."""
    started = time.monotonic()
    try:
        return await step
    finally:
        elapsed = time.monotonic() - started
        if elapsed >= _SLOW_CLOSE_STAGE_SECS:
            logger.warning("Closing slot %s: %s took %.1fs", name, stage, elapsed)


async def _drain_file_changes_flush(slot: "_ChatSlot") -> None:
    """Wait, bounded, for the turn's in-flight file-change flush before the archival save.

    The cancelled turn's ``finally`` reads the after-content of every file it
    wrote on a worker thread and attaches the chips when that read returns
    (``chat_runner._flush_file_changes_off_loop``). The bounded wait on the task
    above can give up while that read is still running; the archive below would
    then persist the window WITHOUT the chips, and the attach that follows lands
    on a slot already out of ``state._slots``, where no later save is admitted.
    So the archive waits for the flush itself, up to ``_FILE_CHANGES_DRAIN_SECS``.
    A read still running past that is a stuck filesystem or resolver, not a
    large file: the chips are dropped from the archive KNOWINGLY, with a warning
    naming the slot, and the close completes -- a close must never hang on a
    read that never returns.

    Never raises. A flush that fails leaves the archive to write what the window
    holds. A cancellation of the CLOSE while it waits here is absorbed, as the
    bounded task wait above absorbs its own: the slot is already popped, so a
    close that unwound here would leave the surviving flush attaching chips to a
    slot no periodic or shutdown save visits, and the archive below is the one
    write that still reaches disk. The worker thread cannot be cancelled either
    way, so absorbing the cancel changes only whether the archive runs, never
    how long the read takes; the deadline keeps counting across it.
    """
    flush = getattr(slot, "_file_changes_flush", None)
    if flush is None or flush.done():
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _FILE_CHANGES_DRAIN_SECS
    while not flush.done():
        remaining = deadline - loop.time()
        if remaining <= 0:
            logger.warning(
                "Slot %s closed while its file-change read was still running after "
                "%.0fs; the archive is written without this turn's file-change chips",
                slot.key,
                _FILE_CHANGES_DRAIN_SECS,
            )
            return
        try:
            await asyncio.wait_for(asyncio.shield(flush), timeout=remaining)
        except asyncio.CancelledError:
            continue
        except asyncio.TimeoutError:
            continue
        except Exception:
            return


def _emit_archived_rows(slot: "_ChatSlot", appended: int) -> None:
    """Deliver the rows a broadcast-free archival flush appended, once the slot owns its key again."""
    from kiro_crew.dashboard.crew_api_chat_turn_events import announce_restored

    announce_restored(slot)
    if appended <= 0 or not slot._on_message or slot._has_reader:
        return
    for msg in slot.messages[-appended:]:
        if msg.get("role") not in ("chunk", "done", "user"):
            slot._on_message(slot.key, msg)  # type: ignore[operator]


async def _close_slot(
    state: DashboardState,
    slot: "_ChatSlot",
    name: str,
    *,
    pre_pop_check: Callable[[], None] | None = None,
    closed_by_self: bool = False,
) -> None:
    """Close (archive) one live slot the way the tab ✕ does: tombstone it, retire
    its auto-nudge loop, notify its owning app, persist it as closed, and tear
    down the per-tab session.

    Non-destructive: the conversation is saved to history (``closed=True``) and
    recreated from the warm pool if the tab is resumed later — nothing is
    permanently deleted here.

    Shared by :func:`api_chat_slot_delete` and ``session_control.close_target``
    so neither can diverge on the ordering invariants that keep a nudge or an
    app watchdog from resurrecting the very tab being dismissed. The four
    failure paths raise :class:`SlotCloseError`, leaving the slot open with every
    partial step rolled back; the caller renders the refusal in its own idiom
    (an HTTP response, or a ``SessionControlError``). A slot that loses its name
    during any of the close's waits raises 409 ``slot_replaced`` before the next
    step that acts by key. The APP-OWNERSHIP check is
    deliberately NOT here — it is DELETE-endpoint policy (App Kit isolation for
    app tokens) and stays in that handler; session control scopes the caller
    through ``authorize_target`` instead.

    ``pre_pop_check`` runs SYNCHRONOUSLY at the point of no return — immediately
    before the slot is popped, after the nudge-retirement and app-hook awaits. It
    exists for a caller (``close_target``) that authorized the target BEFORE this
    coroutine and must re-assert that authorization against state those awaits
    could have changed: a target unmirrored/unlinked at admission can gain a
    channel mirror or link while the AutoNudge lock and the app hook are awaited,
    and archiving a now-channel-backed session it was never allowed to reach is
    the boundary the target guards exist to hold. It is SYNCHRONOUS on purpose —
    an awaited check would put a suspension back between the last retirement and
    the pop (reopening the retired-loop window) and between the re-authorization
    and the pop (reopening the mirror window); a synchronous check has neither, so
    nothing can change between the final authorization and the archival. It must
    therefore do no blocking I/O (``close_target`` passes ``skip_enabled_check=True``
    so its ``authorize_target`` never reads config on the loop). It raises
    :class:`SlotCloseError` to abort; the abort unwinds the teardown so far (the
    retired nudge loop is restored, an app notification is taken back) and
    re-raises, exactly like the persist-failure path. The human ✕ path passes
    ``None`` — the person owns the tab and closes it unconditionally.

    ``closed_by_self`` (``close_target`` only, when the caller closes its own
    slot) adds ``by: self`` to the ``session/closed`` edge, so the turn this close
    cancels reads as the one that asked for it, not as cut-off work.
    """
    from kiro_crew.dashboard.warm_task_brief import cancel_warm_task_brief

    cancel_warm_task_brief(state, name)
    state._warm_task_brief_not_before.pop(name, None)
    state._warm_task_brief_last_seen.pop(name, None)
    # Synchronous tombstone, BEFORE any await: a channel-slot reconcile pass
    # whose snapshot predates this close reads these after its last await, so
    # it cannot re-surface the tab this handler is dismissing (see
    # channel_slots._RECENT_CLOSES). The returned instant is persisted as
    # closed_at below — the save runs after the cancellation awaits, and
    # stamping save time would make channel activity landing in that window
    # compare as older than the close.
    # Fence monitor admission for this exact slot generation before retirement:
    # terminal replacement is otherwise allowed and could commit after this
    # close observed the already-terminal record, leaving an active orphan.
    slot.begin_close()
    closed_at = note_slot_closed(state, name)

    def refuse_if_replaced() -> None:
        # Each wait below can outlast this slot's hold on the name: another close pops
        # it and a send recreates the key. The steps after a wait act BY KEY (the
        # nudge retirements, the pop), so they would act on the replacement. The
        # original is gone, so neither its loop nor an app's dismissal is put back
        # (see _restore_original_after_failed_close); only this close's own fence is
        # released, which close_slot's finally skips for a slot out of the table.
        if state.get_slot(name) is not slot:
            slot.cancel_close()
            raise SlotCloseError(
                "the session was replaced during the close", code="slot_replaced", status=409
            )

    # The fence above is what makes this wait sound: it refuses a NEW truncating
    # save for the duration of the teardown, so the writes this drains cannot be
    # re-armed behind it. Placed here, after the synchronous tombstone and before
    # the retirement awaits, it adds no suspension near the pop: the pre-pop
    # re-check and the retraction stay adjacent, which is what keeps a retired
    # nudge loop and a late channel mirror from slipping between them.
    #
    # A breach REFUSES the close instead of proceeding. Proceeding would retract
    # the name with a worker thread still short of its rename, which is the
    # unrecoverable case this whole wait exists to prevent: the replacement
    # resumes from the file that worker rewrites, and nothing retries or
    # self-corrects on that path. Refusing is recoverable by contrast -- the tab
    # stays open with every step so far rolled back, and the person can close it
    # again -- and it returns within the ceiling, so a stuck write delays the
    # close rather than hanging it.
    if not await _await_guarded_history_write(slot, name):
        raise SlotCloseError(
            "a history write for this conversation is still running; the tab stays "
            "open, close it again in a moment",
            code="history_write_running",
        )
    refuse_if_replaced()
    from kiro_crew.execution_context import read_live_session_execution

    closing_key = effective_session_key(slot)
    closing_execution = read_live_session_execution(closing_key)
    # Retire the auto-nudge loop BEFORE the awaits below, so no nudge can expire
    # into the session being closed and resurrect it. See
    # _retire_slot_nudge_loop for why disarming alone does not hold.
    try:
        retired_loop = await _timed_close_stage(
            name, "nudge-loop retire", _retire_slot_nudge_loop(name)
        )
    except _NudgeRetireFailed as exc:
        # The loop could not be retired, so the close CANNOT proceed: persisting
        # the slot as closed while the registry still lists the loop is what lets
        # the next start rebuild this session and nudge it. Put the in-memory
        # loop back so memory agrees with the armed disk, and report the failure
        # the same way a failed history save does — the tab stays open and driven,
        # which is a state the user can see and retry, unlike a closed tab that
        # quietly wakes up later.
        await _restore_slot_nudge_loop(exc.loop, lambda: state.get_slot(name) is slot)
        logger.error("Failed to retire nudge loop for slot %s, close aborted", name)
        _sync_dashboard_slots(state)
        state.push_slots_update()
        raise SlotCloseError("failed to retire nudge loop", code="nudge_retire_failed")
    # Remove from the registry only AFTER the loop is retired, because the ORDER
    # is what decides whether a nudge landing in between is harmless or fatal.
    # Retiring takes the AutoNudge lock, so it awaits; with the pop first, a
    # timer expiring inside that await finds the slot already gone from `_slots`,
    # and the fire path's response to a missing slot is
    # `rehydrate_slot_from_history_async(..., adopt_closed=True)` — it rebuilds
    # the session and adopts it DESPITE the closed flag (deliberately, so
    # idle-archived workers survive). Popping first therefore turns "the user
    # dismissed this tab" into "the tab comes back".
    #
    # With the loop retired first there is no timer left to fire, so the removal
    # below cannot be undone. A nudge that fires BEFORE the retire begins still
    # runs a turn, but that is the ordinary race with the ✕ click itself and it
    # resurrects nothing.
    # Tell the app BEFORE anything durable happens. For a crew this hook is the
    # write that pauses the worker, so it has to succeed for the dismissal to
    # mean anything — and it must be undoable if it does not. Sequenced here, a
    # failure costs nothing: the slot is still in `_slots`, history still says
    # open, and the only thing to put back is the loop. Sequenced after the
    # persist there is nothing to abort INTO — the close is already committed, so
    # a lost pause leaves a live auto-approved crew whose watchdog relaunches the
    # tab, with only a log line to say so.
    #
    # Stopping the worker first is also the right order on its own terms: quiet
    # the thing, then dismantle its surface. The reverse opens exactly the window
    # this hook exists to close.
    #
    # Deliberately NOT in the bulk idle-archive path below: that one closes a slot
    # for quietness, and an app worker stopped by idleness alone is a silent
    # failure. Which call site fires IS the signal.
    if slot._app:
        from kiro_crew.apps.teardown import (
            notify_slot_closed,  # circular: apps.teardown -> apps.bridges -> dashboard
        )

        if not await _timed_close_stage(
            name, "app close hook", notify_slot_closed(slot._app, name)
        ):
            # The app could not record the dismissal. Refuse the close rather
            # than leave a worker running behind a tab the user believes is gone.
            await _restore_slot_nudge_loop(retired_loop, lambda: state.get_slot(name) is slot)
            logger.error("Slot-close hook for app %r failed on %r, close aborted", slot._app, name)
            _sync_dashboard_slots(state)
            state.push_slots_update()
            raise SlotCloseError("failed to notify the app", code="app_close_hook_failed")
        refuse_if_replaced()
        # The app hook awaits external work while the slot is still visible.
        # Re-arbitrate the nudge registry after it returns: an arm that committed
        # during that await must be retired before the synchronous pop below.
        # There is no await between a successful second retirement and the pop,
        # so a later queued arm revalidates against the now-missing slot.
        try:
            late_retired_loop = await _timed_close_stage(
                name, "late nudge-loop retire", _retire_slot_nudge_loop(name)
            )
        except _NudgeRetireFailed as exc:
            await _restore_slot_nudge_loop(exc.loop, lambda: state.get_slot(name) is slot)
            from kiro_crew.apps.teardown import (
                notify_slot_close_undone,  # circular: apps.teardown -> apps.bridges
            )

            if not await notify_slot_close_undone(slot._app, name):
                logger.error(
                    "Could not take back the dismissal for app %r on %r after "
                    "late nudge retirement failed",
                    slot._app,
                    name,
                )
            logger.error("Late nudge retirement failed for slot %s; close aborted", name)
            _sync_dashboard_slots(state)
            state.push_slots_update()
            raise SlotCloseError("failed to retire nudge loop", code="nudge_retire_failed")
        if late_retired_loop is not None:
            retired_loop = late_retired_loop
    # The retirements await the AutoNudge lock, and the pop below is by key too.
    refuse_if_replaced()
    if pre_pop_check is not None:
        # Point of no return: re-assert authorization that the awaits above could
        # have staled (nudge retirement takes the AutoNudge lock; the app hook
        # awaits external work). Called SYNCHRONOUSLY so there is NO suspension
        # between the last retirement above, this re-check, and the pop below —
        # nothing can change between the final authorization and the archival, and
        # the retirement stays adjacent to the removal. A raised SlotCloseError
        # unwinds the teardown so far — restore the retired nudge loop, take back
        # an app notification — and re-raises, exactly like a failed persist.
        try:
            pre_pop_check()
        except SlotCloseError:
            await _restore_slot_nudge_loop(retired_loop, lambda: state.get_slot(name) is slot)
            if slot._app:
                from kiro_crew.apps.teardown import (
                    notify_slot_close_undone,  # circular: apps.teardown -> apps.bridges
                )

                if not await notify_slot_close_undone(slot._app, name):
                    logger.error(
                        "Could not take back the dismissal for app %r on %r after a "
                        "pre-pop re-check aborted the close",
                        slot._app,
                        name,
                    )
            _sync_dashboard_slots(state)
            state.push_slots_update()
            raise
    # ── Teardown takeover watch ─────────────────────────────────────────
    # Opened BEFORE the pop, because the pop is what frees the key for a
    # same-name recreate: every await in the teardown below (the task-cancel
    # wait, the app notifications, the saves' executor hops) is a window a
    # resume can begin in, and a resume that begins mid-teardown fires its
    # takeover note before any of this frame's saves could open a watch of
    # their own. Carrying ONE watch across the whole teardown — the archive
    # save, the hand-over drains, the failure arms — is what lets a
    # rewrite-shaped write (``_pending_rewrite``) lose to that takeover no
    # matter which of those writes ends up carrying it. Closed in the
    # ``finally``, on every exit.
    _teardown_basis = _begin_teardown(state, name)
    try:
        if state._slots.pop(name, None) is slot:
            # Only now has the close become real: a refusal above leaves the chat open
            # with its waiting owner wakes.
            from kiro_crew.dashboard import yolo_lineage
            from kiro_crew.dashboard.crew_api_owner_bot_wake import chat_closed

            chat_closed(state, name)
            yolo_lineage.note_closed(slot)
        # Release any blocking wait before cancelling the task: a question pending on
        # the blocking POST /api/ask-question path holds an MCP worker on an open
        # HTTP request, and the slot is going away, so nobody will answer its card.
        _unblock_pending_waits(state, slot)
        # Cancel any pending speculative session creation. Without this, an
        # eager task mid-debounce or mid-handshake outlives the slot; combined
        # with the task's own post-create liveness re-check this closes both
        # halves of the delete/recreate race.
        _eager = getattr(slot, "_eager_spawn_task", None)
        if _eager is not None and not _eager.done():
            _eager.cancel()
        # A pending resume-prefetch TTL timer is deliberately NOT cancelled here:
        # its removal is conditional (no-ops once the slot is gone or the session
        # was claimed), while a cancel landing mid-removal would interrupt
        # provider.shutdown() after the registry entry was already popped and
        # leak the process holding kiro-cli's native session lock.
        _teardown_tasks = {task for task in (slot.task,) if task is not None and not task.done()}
        if _teardown_tasks:
            for task in _teardown_tasks:
                task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.shield(asyncio.gather(*_teardown_tasks, return_exceptions=True)),
                    timeout=2.0,
                )
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass
        await _drain_file_changes_flush(slot)
        # After the cancelled turn was awaited, so a card it put back is handed over
        # too: a twin of this chat that stays open is never hydrated, and without this
        # it would not see a merge card queued here.
        from kiro_crew.dashboard.chat_runner import hand_merge_cards_to_open_twin

        await _timed_close_stage(
            name, "merge-card hand-off", hand_merge_cards_to_open_twin(state, slot)
        )
        for task in _teardown_tasks:
            _hand_off_cards_when_the_turn_ends(state, slot, task)
        # Post-pop teardown race: across the awaits above (and the app-notify awaits
        # before the pop) a concurrent same-key recreate — a POST /api/chat or the
        # session_close MCP verb — can mint a REPLACEMENT slot under `name`. When that
        # replacement writes the SAME transcript, writing THIS (original) slot as
        # closed=True would stamp the archive flag on a conversation the replacement is
        # still using, and the sessions.remove below would tear down the session it now
        # uses. The original was already popped and its task cancelled, so the close is
        # effectively complete for it; leave the replacement's slot and session
        # untouched and report success.
        #
        # The gate is TRANSCRIPT sharing, not key ownership, because those are two
        # different questions and the save answers to the transcript: a linked slot
        # (channel-, cron- or workflow-born) writes its `linked_session_key`, while an
        # unbound same-name replacement writes `dashboard:{name}`. Yielding the archive
        # on that pair would leave the ORIGINAL's transcript with no `closed` flag, and
        # the channel reconcile reads an absent flag as "never dismissed" and resurfaces
        # the tab. So a replacement that shares nothing takes nothing: the archive below
        # runs normally on the original's own file, and only the KEY-SCOPED steps
        # (`sessions.remove`, the failure-arm restore) still yield to it.
        #
        # Yielding the archive is NOT the same as discarding the original's content. Its
        # own unsaved rows still belong on its own transcript — what must not happen is
        # the `closed` stamp and the session teardown, not the write.
        # `_persist_handover_tail` is that distinction made explicit: the same window
        # this frame was about to save, saved OPEN instead of closed.
        #
        # Scope, precisely: this closes the WIDE window — the app-notify awaits before
        # the pop and the up-to-2.0s task cancel above — and NOT the durable write
        # itself. `save_slot_off_loop` reaches its commit through the process-wide
        # default executor, so a recreate can still land between this synchronous
        # check and the in-lock write. That residual is the one an unguarded close
        # carries too, and the row it leaves is what a plain sequential
        # close-then-reopen of a reused key already produces: `closed`/`closed_at` are
        # slot-owned metadata, so the replacement's next full save drops them, and
        # `api_chat_slot_resume` compensates a stale flag with an in-lock
        # compare-and-clear. Closing it AT the commit needs an ownership predicate
        # evaluated inside `_locked(history_key)` — on the write and on the resume's
        # read-then-clear both — which is a durable-metadata contract change, not a
        # loop-side ordering one.
        if _replacement_shares_transcript(state, name, slot):
            # Yielding the archive must not silently discard what this slot never got to
            # disk. The original is out of `_slots` and about to be unreferenced, and
            # the periodic flush only ever visits `_slots`, so this frame is the last
            # thing that can persist its tail — as an OPEN-key write, which is the
            # single difference from the archival save this exit declines.
            drained = await _persist_handover_tail(
                state,
                name,
                slot,
                takeover_basis=_teardown_drain_basis(state, name, slot, _teardown_basis),
            )
            # The key belongs to the replacement now, and so does every KEY-SCOPED
            # marker sitting on it. Hand the restricted flag over before letting go:
            # the discard below the save is the only thing that would have cleared the
            # original's, and this exit skips it. After the drain above, so the marker
            # is derived from the newest observation of who holds the key.
            _resettle_restricted_key(state, name)
            _sync_dashboard_slots(state)
            state.push_slots_update()
            if slot._app:
                # Same decision the failure arm below takes, and it must be as visible:
                # this is the MORE common hand-over, so a silent one would hide every
                # ordinary occurrence of an app worker left paused.
                logger.warning(
                    "Slot %s was recreated while its close was tearing down, so app %r "
                    "keeps the dismissal: the original tab is gone and resuming its "
                    "worker would target the replacement now holding this key",
                    name,
                    slot._app,
                )
            if not drained.rows_committed:
                # The drain was this frame's last chance at those rows, so a close that
                # reported success here would be reporting durability it does not have —
                # and unlike the arm below there is nothing to roll back and nothing that
                # will retry, so the report IS the whole remedy. Same code as the
                # ordinary save failure: from the caller's side this is one thing, a
                # close whose history write did not land.
                raise SlotCloseError("failed to save history", code="history_save_failed")
            # Otherwise return, do not raise: for the ORIGINAL the close is complete
            # (popped, task cancelled, tail durable), so every caller — the DELETE
            # handler and session-control's close_target — must read this as success.
            if not _session_still_live(state, closing_key, f"closing slot {name}"):
                await _retire_resource_subscriptions(state, closing_key)
            return
        rows_before = slot.total_messages
        try:
            # A turn that outlived the cancel wait has not run its own teardown flush,
            # and this frame is the last one that can commit the hold before the pop.
            # The key may already name a replacement, so nothing is delivered live.
            slot.flush_deferred_notes(markers_only=False, broadcast=False, retain=False)
            archived_ok = await _timed_close_stage(
                name,
                "archive save",
                save_slot_off_loop(
                    state,
                    slot,
                    closed=True,
                    closed_at=closed_at,
                    best_effort=False,
                    after_commit_under_lock=slot.note_close_recorded,
                    # Discriminated, not raw: this archive writes the ORIGINAL's
                    # routed transcript, and a divergent same-name takeover (an
                    # unbound recreate over a linked tab) took the key without
                    # touching that file — its moved watch must not refuse the
                    # archive the divergent branch of this close deliberately runs.
                    takeover_basis=_teardown_drain_basis(state, name, slot, _teardown_basis),
                ),
            )
        except Exception:
            # Save failed — restore slot so data isn't lost
            logger.error("Failed to save slot %s to history, restoring", name, exc_info=True)
            # ...but only if the key is still free or still ours. A recreate that
            # landed while save_slot_off_loop was in flight now owns `name`; blindly
            # writing `state._slots[name] = slot` would clobber that live replacement
            # with the failed original. Restore only when the slot is genuinely still
            # ours (or the key is now empty).
            restored = _slot_still_ours(state, name, slot)
            if restored:
                state._slots[name] = slot
                _emit_archived_rows(slot, slot.total_messages - rows_before)
            else:
                # Not restored means not referenced: the periodic flush that would have
                # retried this write only visits `_slots`, so without this the failure
                # arm's own stated invariant — "restores the slot so data isn't lost" —
                # is not met for the hand-over case. Re-attempt the write as the
                # open-key save the state actually is, which also clears a failure that
                # was only lock contention with the recreate instead of treating one as
                # permanent, and reports the row count when it is not.
                #
                # Its answer needs no branch HERE — unlike the pre-save exit above, this
                # arm already ends in `SlotCloseError`, so a lost tail is reported to the
                # caller either way. The drain only decides whether the rows survived.
                await _persist_handover_tail(
                    state,
                    name,
                    slot,
                    takeover_basis=_teardown_drain_basis(state, name, slot, _teardown_basis),
                )
            # Whichever way that went, the key-scoped restricted marker has to describe
            # whoever holds `name` when this frame ends — the restored original, or the
            # replacement that kept the key. This arm never reaches the discard below
            # the save, so it settles the marker itself.
            _resettle_restricted_key(state, name)
            # Keep monitor admission fenced until every rollback await completes.
            # ``close_slot`` releases the fence in its outer finally.
            # The close did not happen, so the loop retired for it must come back —
            # a restored session with no clock is an abandoned unattended worker.
            await _restore_slot_nudge_loop(retired_loop, lambda: state.get_slot(name) is slot)
            # ...and the app's record of the dismissal has to come back too — but ONLY
            # if the tab did. The notification above already SUCCEEDED, which for a crew
            # means the worker is durably paused; a close that puts the tab back and
            # leaves the worker stopped hands the user an error AND a silently disabled
            # worker. Unwound in reverse order of commitment, which is the only
            # arrangement that leaves no pair of the three stores disagreeing.
            #
            # The undo is COUPLED TO THE RESTORE, not to `_app` alone, because with a
            # replacement on the key there is no tab to put back: the original is
            # popped, cancelled, and not coming back, so the dismissal DID happen for it
            # and taking it back would be a lie with teeth. Resuming a crew re-arms an
            # autonomous worker whose `slot_key` its watchdog resolves straight through
            # `state.get_slot(...)` with no ownership test — so the auto-approve grant,
            # and then an unbounded nudge clock, would land on the USER-owned
            # replacement now sitting on that key. Leaving the pause is the same answer
            # the pre-save guard above gives from the identical state, and it is a
            # first-class visible one (a paused_reason row with a resume control), not a
            # silent stop.
            if slot._app and restored:
                from kiro_crew.apps.teardown import (
                    notify_slot_close_undone,  # circular: apps.teardown -> apps.bridges
                )

                if not await notify_slot_close_undone(slot._app, name):
                    logger.error(
                        "Could not take back the dismissal for app %r on %r; it may still "
                        "consider this slot closed",
                        slot._app,
                        name,
                    )
            elif slot._app:
                logger.warning(
                    "Slot %s was recreated while its close was persisting, so app %r keeps "
                    "the dismissal: the original tab is gone and resuming its worker would "
                    "target the replacement now holding this key",
                    name,
                    slot._app,
                )
            _sync_dashboard_slots(state)
            state.push_slots_update()
            raise SlotCloseError("failed to save history", code="history_save_failed")
        else:
            if not archived_ok and await asyncio.to_thread(session_deletion_confirmed, state, slot):
                # Definitive evidence only (a missing file, or a readable line
                # contradicting the recorded identity): the session was
                # permanently deleted while this save awaited the lock, and the
                # delete already disposed of what this frame was archiving. An
                # unverifiable probe lands in the retry arm below instead —
                # discarding a tail on a transient stat failure is not a
                # deletion outcome. Probed BEFORE the takeover branch: a
                # delete-won refusal can coincide with a moved watch (a resume
                # noted the key, then the delete landed), and the takeover
                # drain writes with no deletion guard — its append recreates
                # the deleted transcript with a fresh metadata line, silently
                # un-deleting what the user permanently removed. Deletion is
                # the stronger verdict: there is no transcript left for a
                # takeover to own.
                logger.info(
                    "Slot %s close archive skipped: the session was deleted while "
                    "the archive awaited the lock",
                    name,
                )
            elif not archived_ok and SlotRegistry.basis_moved(
                state, _teardown_drain_basis(state, name, slot, _teardown_basis)
            ):
                # A refusal is not a commit, and this one names its cause: the
                # teardown watch moved, so a same-key takeover — published, or a
                # resume whose read is still queued behind the history lock —
                # won the ordering and the archive wrote nothing. The transcript
                # belongs to the takeover now, so take the same exit the
                # published-replacement branch above takes: drain the original's
                # own tail (the same watch rides along, so a rewrite-shaped
                # drain loses to the takeover exactly like the archive did),
                # yield every key-scoped step, and report the close honestly.
                # The DISCRIMINATED basis, the same one the archive save was
                # handed: a divergent same-key takeover that never touched this
                # slot's routed transcript maps to ``None`` (which
                # ``basis_moved`` answers ``False`` for), so an unrelated
                # refusal — the stale-queue guard, say — coinciding with such a
                # takeover routes to the retry arm below rather than being
                # mislabeled a settled takeover.
                drained = await _persist_handover_tail(
                    state,
                    name,
                    slot,
                    takeover_basis=_teardown_drain_basis(state, name, slot, _teardown_basis),
                )
                if not drained.rows_committed:
                    # The drain was the popped original's last writer and it did
                    # not land -- and unlike the published-replacement exit above,
                    # the takeover here may still be UNPUBLISHED (a resume whose
                    # read waits on this teardown's watch), so the key can be
                    # free. Dropping the original then loses its only copy of the
                    # tail with nothing left to retry. Same compensation as a save
                    # that raised: the tab comes back while the key is still
                    # free (the pending resume then dedups to it and the flush
                    # retries the dirty window); a replacement already on the key
                    # keeps it, and the failure is reported as the drain's own
                    # arm already did for the rows.
                    logger.error(
                        "Slot %s: the hand-over to a takeover did not land the original's "
                        "tail; restoring the original where the key allows",
                        name,
                    )
                    await _restore_original_after_failed_close(
                        state, name, slot, retired_loop, slot.total_messages - rows_before
                    )
                    raise SlotCloseError("failed to save history", code="history_save_failed")
                if state._slots.get(name) is None:
                    # The taker is still unpublished (its read is pending), so
                    # the refused archive's ``closed`` marker is OWED, not
                    # settled: a taker that gives up after this close has
                    # returned would leave the key to nobody and the transcript
                    # open, and the recent-session restore would bring back the
                    # tab the user dismissed. The teardown watch stays open --
                    # non-truncating, so the taker's read is not held --
                    # until the taker publishes (the key is live, nothing to
                    # write) or the last standing taker retracts (its exit
                    # writes the marker). Nobody standing means write it now.
                    owed_now = SlotRegistry.hand_basis_to_dismissal(
                        state,
                        _teardown_basis,
                        transcript=slot_history_key(slot),
                        closed_at=closed_at,
                        created_at=str(getattr(slot, "_disk_meta_created_at", "") or ""),
                        slot=slot,
                    )
                    if (
                        owed_now is not None
                        and await asyncio.to_thread(record_deferred_dismissal, state, owed_now)
                        == "failed"
                    ):
                        # Nobody stands to retry an owed write for this key, so
                        # a marker that did not land is a close that did not
                        # commit (a publication that took the key meanwhile and
                        # settled the dismissal is a committed close -- the tab
                        # is legitimately live): the tail is on disk (the drain committed) and
                        # the dismissal stays owed on its watch for any later
                        # exit, but the answer is the failure, not a 200 the
                        # recent-session restore then contradicts.
                        _resettle_restricted_key(state, name)
                        _sync_dashboard_slots(state)
                        state.push_slots_update()
                        raise SlotCloseError("failed to save history", code="history_save_failed")
                _resettle_restricted_key(state, name)
                _sync_dashboard_slots(state)
                state.push_slots_update()
                if slot._app:
                    logger.warning(
                        "Slot %s was taken over while its close was persisting, so "
                        "app %r keeps the dismissal: the original tab is gone and "
                        "resuming its worker would target the takeover now holding "
                        "this key",
                        name,
                        slot._app,
                    )
                return
            elif not archived_ok:
                # A refusal is not a commit, and this one is neither a takeover
                # (the watch did not move) nor a verified deletion — the
                # stale-queue guard, for one, refuses when another writer
                # committed a newer queued-prompt value while this save held an
                # older snapshot. The state is retryable and the popped slot
                # holds the only copy of its unsaved tail, so this is the same
                # outcome as a save that raised: restore the tab when the key
                # is still free, otherwise drain the tail, and report the close
                # as failed either way rather than discarding acknowledged rows
                # as if they were archived.
                logger.warning(
                    "Slot %s close archive refused (not a deletion, not a takeover); "
                    "treating the close as failed",
                    name,
                )
                if not _slot_still_ours(state, name, slot):
                    await _persist_handover_tail(
                        state,
                        name,
                        slot,
                        takeover_basis=_teardown_drain_basis(state, name, slot, _teardown_basis),
                    )
                await _restore_original_after_failed_close(
                    state, name, slot, retired_loop, slot.total_messages - rows_before
                )
                raise SlotCloseError("failed to save history", code="history_save_failed")
            # Through the shared postcondition rather than a bare discard: on the
            # ordinary close the key is gone and this drops the marker, and a recreate
            # that landed during the save gets the marker re-derived from ITSELF instead
            # of inheriting the original's.
            _resettle_restricted_key(state, name)
            # The archival flush ran after the hand-off above, so a held merge card it
            # queued here goes to an open twin now. After the committed archive: an
            # await between that flush and the save would reopen the window the
            # shared-transcript check above closed.
            await _timed_close_stage(
                name, "late merge-card hand-off", hand_merge_cards_to_open_twin(state, slot)
            )
            # Record the DELIBERATE close as a ``session/closed`` crew-log edge with
            # ``END_REASON_REMOVED`` so a later ``session_status`` gone row for this
            # worker reads ``closed`` ("finished, nothing to re-dispatch") rather than
            # ``lost``. This lives HERE, in the one deliberate-close caller, not in
            # ``SessionManager.remove``: ``remove`` has many callers (archive sweeps,
            # mid-handshake teardowns, Slack command paths) that are NOT a worker
            # finishing, and stamping ``removed`` from inside it would make a reaped or
            # torn-down worker read ``closed`` too. The sid is resolved from the session
            # MAP (``mapped_sid``, in-memory, no prune), not from a live provider,
            # because a worker that finished and sat idle may already have been
            # process-recycled by ``reset`` -- which pops the live session and wrote a
            # ``reset`` close -- before its tab was closed; the map still names the sid,
            # and this ``removed`` edge, written after that ``reset``, is the newest
            # lifecycle entry, so the gone row reads ``closed``.
            #
            # AWAITED before the wake below, not fire-and-forget: the conductor is woken
            # on the strength of this close, and a ``session_status`` it runs then folds
            # this worker's lifecycle. If the ``removed`` edge had not yet landed, that
            # fold would read the earlier ``reset`` and report ``lost`` -- a redundant
            # re-dispatch of a worker that is actually finished. So we hand the append to
            # ``awaiting_commit`` and only wake once it has committed. Key-scoped
            # ``_slot_still_ours`` guard first: a recreate can land between the save and
            # here, and ``_history_key_for(name)`` is the session an unbound replacement
            # runs on, so emitting for it would mis-stamp a live replacement. Fail-soft
            # and bounded: a drop or timeout from ``awaiting_commit`` leaves the edge
            # unwritten and the row reads ``lost`` -- the fail-safe direction (a transient
            # redundant re-dispatch, never a lost worker), so we wake regardless.
            if _slot_still_ours(state, name, slot):
                close_sid = state.sessions.mapped_sid(_history_key_for(name))
                if close_sid:
                    from kiro_crew.crew_log import emit as crew_log_emit
                    from kiro_crew.metrics.sessions import END_REASON_REMOVED

                    await crew_log_emit.awaiting_commit(
                        lambda on_settled: crew_log_emit.on_session_closed(
                            close_sid,
                            END_REASON_REMOVED,
                            on_settled=on_settled,
                            by_self=closed_by_self,
                        ),
                        what=f"session/closed(removed) for {close_sid}",
                    )
            # Durable, so no rollback can retract this frame — a client pruning its
            # per-slot cards on it can never be pruning a slot that comes back.
            state.push_slot_removed(name)
    finally:
        SlotRegistry.close_takeover_basis(state, _teardown_basis)
        await _notify_unsaved_messages(state, slot)
    # The app was already told, and compensated if the persist above failed — see
    # the notify block before the pop and the rollback in the except branch.
    # Kill the per-tab session to free resources. Re-check identity ONE more
    # time, and KEY-scoped here rather than transcript-scoped: a recreate can land
    # between the save above and this remove, and `_history_key_for(name)` is the
    # session an unbound replacement runs on, so removing it would tear down a live
    # replacement's session no matter which transcript that replacement writes. Skip
    # it unless the key is still ours.
    try:
        if _slot_still_ours(state, name, slot):
            from kiro_crew.dashboard.closed_chat_jobs import end_jobs

            end_jobs(_history_key_for(name))
            await _timed_close_stage(
                name,
                "session teardown",
                state.sessions.remove(_history_key_for(name), forget_unused_start=True),
            )
            # Stop the archived session's remote workspace and keep it for retention:
            # background, best effort, a no-op without one. Inside the identity check,
            # so a replacement's is never touched.
            from kiro_crew.coder.retention import feed_notifier, schedule_archived

            schedule_archived((_history_key_for(name), closing_key), feed_notifier(state))
            # The browser tabs that session opened close with it; other chats keep theirs.
            # A linked slot's session (slack:<ts>) outlives its tab and shares the hub key,
            # so it keeps its tabs. Imported here, never at boot: it loads the handlers.
            if not slot.linked_session_key:
                from kiro_crew.dashboard.handlers.browser_ops import close_chat_tabs

                close_chat_tabs(state, _history_key_for(name))
    finally:
        # The close committed at the save, so the retirement runs even when the
        # remove raises. The remove pops the runtime before any await that can
        # raise, so the owner check still answers for the closed key; both calls
        # are fail-soft and never replace the remove's exception.
        if not _session_still_live(state, closing_key, f"closing slot {name}"):
            await _retire_resource_subscriptions(state, closing_key)
    _release_closed_execution(state, slot, closing_key, closing_execution)
    _sync_dashboard_slots(state)
    state.push_slot_removed(name)
    state.push_refresh("history")
    if state._slots.get(name) is None:
        # Remote dispatch: a hub's work item bound to this slot closes with it.
        # Imported here, never at boot, and a no-op for a slot bound to none.
        from kiro_crew.dashboard.handlers.remote_work_item import close_work_item_for_slot

        await _timed_close_stage(name, "work item close", close_work_item_for_slot(name))


async def api_chat_slot_delete(request: web.Request) -> web.Response:
    """DELETE /api/chat/slots/{slot} — stop and remove a UI slot.

    Kills the per-tab kiro-cli session and saves history.  The session
    will be recreated from the warm pool if the tab is resumed later.

    The close sequence itself lives in :func:`close_slot`, shared with
    session-control's ``close_target``; this handler adds only the
    DELETE-endpoint's App Kit ownership check and maps the outcome to a
    response.

    When the person closes a conductor (a conductor mode root or a Bot thread, no
    app token), the open sessions it manages close with it, down the whole line.
    Any other session keeps the sessions it opened. A worker left behind a closed
    conductor can neither be steered nor report to anyone. A worker that fails
    to close stays open and is named in ``failed_workers``.

    A ``?incarnation=`` that does not name the slot holding the key answers 409
    ``target_replaced`` before any teardown step, so the slot is untouched.

    A script cron (``ScriptContext.close_session``) closes only a slot it created;
    any other slot answers 403 ``not_creator`` and stays open.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return slot_not_found()

    # App ownership check (App Kit §5.2): app can only delete slots it created.
    # Unscoped slots (empty _app) cannot be deleted by app tokens.
    # Dashboard users (empty request_app) can delete anything.
    request_app = request.get("app", "")
    denied = deny_app_slot_access(request_app, slot, name, "slot_delete")
    if denied is not None:
        return denied
    # A script cron closes only a slot it created, the fence its other chat routes keep.
    cron_creator = await cron_slot_creator(request)
    if cron_creator:
        refusal, _, _ = await cron_creator_admission(request, state, name, cron_creator)
        if refusal is not None:
            return refusal
    if state._slots.get(name) is not slot:
        # The creator read awaits: the slot it judged is the one closed below.
        return slot_not_found()

    expected = request.query.get("incarnation", "")
    if expected and slot._dashboard_card_identity != expected:
        return web.json_response(
            {"error": "the target session was replaced", "code": "target_replaced"},
            status=409,
        )
    from kiro_crew.dashboard.sandboxed_internal_caller import OWN_SESSION_KEY, rebound_refusal

    def _still_own_session() -> None:
        # A sandboxed caller admitted on its own session: re-checked at the pop.
        if rebound_refusal(request, effective_session_key(slot), slot) is not None:
            raise SlotCloseError(
                "the slot was rebound to another session", code="owner_only", status=403
            )

    from kiro_crew.dashboard.closed_chat_jobs import JobsAtClose  # counted at the pop

    check = JobsAtClose(slot, _still_own_session if request.get(OWN_SESSION_KEY) else None)
    try:
        if request_app:
            # An app's close takes only its own slot, never the sessions it manages.
            await close_slot(state, slot, name, pre_pop_check=check)
            closed: list[str] = []
            failed: list[str] = []
        else:
            closed, failed = await close_as_person(
                state,
                slot,
                name,
                pre_pop_check=check,
                before_worker=check.add,
                by_agent=request.get("internal_auth") is True,
            )
    except SlotCloseError as exc:
        if exc.status == 403:
            return web.json_response({"error": exc.message, "code": exc.code}, status=403)
        # A slot replaced while the close waited is a 409 (`slot_replaced`); every
        # other failure `close_slot` raises is a server-side 500 (history write
        # running / nudge retire / app hook / history save). Literal statuses keep
        # the error-code contract gate able to verify the `code` statically (a
        # `status=<expr>` would read as an un-verifiable dynamic-status response).
        if exc.status == 409:
            return web.json_response({"error": exc.message, "code": exc.code}, status=409)
        return web.json_response({"error": exc.message, "code": exc.code}, status=500)
    reply: dict = {"ok": True}
    reply.update({"closed_workers": closed, "failed_workers": failed} if closed or failed else {})
    return web.json_response({**reply, **check.reply(failed)})


async def api_chat_slots_cleanup(request: web.Request) -> web.Response:
    """POST /api/chat/slots/cleanup — bulk-archive inactive sessions to history.

    Body: ``{"max_inactive_days": 3, "active_slot": "chat-1-123"}``
    Skips the active slot and pinned sessions.
    """
    from kiro_crew.dashboard import gateway_notice as gn

    state: DashboardState = request.app["state"]
    body, body_err = await read_bounded_json(request, allow_absent=True)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    max_days = 3
    try:
        # Capped at 100 years: any cap past the epoch archives nothing, the same
        # answer a larger value gives, and a JSON integer too large for a float
        # would otherwise raise OverflowError in the cutoff arithmetic below.
        max_days = max(1, min(body_int(body.get("max_inactive_days", 3)), 36500))
    except (ValueError, TypeError):
        pass
    active_slot = body.get("active_slot", "")
    dry_run = body.get("dry_run", False)
    request_app = request.get("app", "")
    cutoff = time.time() - max_days * 86400
    # Read once for this pass, and before the loop registry: this read can await
    # the store, and nothing below reads the loops again before a pop.
    from kiro_crew.dashboard.slot_retention import (
        resource_subscribed_slot_keys,
        service_subscribed_slot_keys,
    )

    subscribed = await resource_subscribed_slot_keys()
    # Slots owning an ARMED auto-nudge loop are exempt from idle archival.
    # Archiving one marks it closed, and the nudge fire path then cannot reach
    # it and REMOVES the loop — terminally. An unattended worker is idle by
    # nature between cycles (a 6h CI wait looks exactly like abandonment), so
    # the 3-day idle heuristic would shoot the longest-running loops. Resolved
    # once, outside the per-slot loop, so a large registry costs one pass.
    try:
        from kiro_crew.autonudge import (
            get_instance as _autonudge_get,  # circular: autonudge -> dashboard.chat -> chat_handlers
        )

        _svc = _autonudge_get()
        _looped = loop_slot_keys(_svc.list_all()) if _svc is not None else set()
    except Exception:
        # Fail CLOSED for the loops: if the registry cannot be read we do not
        # know which slots are protected, so archive nothing this pass rather
        # than risk destroying a loop. Cleanup is a convenience; the loop is not.
        logger.warning("Cleanup: auto-nudge registry unreadable; skipping this pass", exc_info=True)
        return web.json_response(
            {"ok": True, "archived": 0, "keys": [], "failed": [], "skipped": "autonudge_unknown"}
        )
    # One selection for this button and the background idle sweep: pinned slots,
    # loop-driven slots, other apps' slots and slots of unknown activity are kept.
    stale_keys, active_is_stale = select_idle_slot_keys(
        state,
        looped=_looped,
        cutoff=cutoff,
        subscribed=subscribed,
        request_app=request_app,
        active_slot=active_slot,
    )
    # Dry-run: return the exact list without archiving
    if dry_run:
        sel().log_api_access(
            caller="dashboard",
            operation="chat.cleanup_dry_run",
            outcome="allowed",
            source="dashboard",
            resources=f"count={len(stale_keys)} threshold={max_days}d",
        )
        return web.json_response(
            {
                "ok": True,
                "dry_run": True,
                "keys": stale_keys,
                "count": len(stale_keys),
                "active_is_stale": active_is_stale,
            }
        )
    archived: list[str] = []
    failed: list[str] = []
    retiring: list[str] = []
    _tasks_to_cancel: list[asyncio.Task] = []
    from kiro_crew.execution_context import read_live_session_execution

    for name in stale_keys:
        candidate = state._slots.get(name)
        if candidate is None:
            continue
        closing_key = effective_session_key(candidate)
        closing_execution = read_live_session_execution(closing_key)
        if candidate.is_closing:
            # Another retraction already owns this slot -- a close the person
            # asked for, suspended inside its own wait for guarded writes. Leave
            # it alone: it is being archived anyway, and two retractions racing
            # one name is what the fence exists to prevent, not something to join.
            continue
        # Fence, then decide SYNCHRONOUSLY, then pop -- with no await in
        # between. A sweep has no obligation to finish this retraction, unlike a
        # close the person asked for, so it does not wait for a guarded write: it
        # defers the slot to the next sweep.
        #
        # Waiting here would be worse than useless. The handlers that produce a
        # guarded write publish a task on the same slot in the same breath, so a
        # pending write and a live turn co-occur by construction; a wait would
        # hold the sweep open exactly while the tab is being edited, and the pop
        # after it would cancel that turn. Deferring removes the window rather
        # than re-checking for it, and a pending guarded write is itself proof the
        # tab is not idle, whatever its last recorded activity says.
        #
        # The fence is what makes the synchronous read sound: with it up, no NEW
        # guarded write can be dispatched (the saver refuses one, and rewind
        # refuses at admission and again at its dispatch seam), so an empty
        # reading stays empty through the pop below.
        candidate.begin_close()
        if _pending_guarded_history_writes(candidate) or state._slots.get(name) is not candidate:
            candidate.cancel_close()
            if state._slots.get(name) is candidate:
                logger.info(
                    "Cleanup: slot %s has a history write in flight, so it is not idle; "
                    "leaving it for the next sweep",
                    name,
                )
                failed.append(name)
            continue
        # The pass read its subscribed set once, and a subscribe can commit while
        # an earlier tab in this loop is being archived.
        if name in service_subscribed_slot_keys():
            candidate.cancel_close()
            continue
        removed = state._slots.pop(name, None)
        if not removed:
            candidate.cancel_close()
            continue
        from kiro_crew.dashboard import yolo_lineage
        from kiro_crew.dashboard.crew_api_owner_bot_wake import chat_closed

        chat_closed(state, name)
        yolo_lineage.note_closed(removed)
        # Same teardown takeover watch as the single-tab close, for the same
        # window: opened before any teardown await so a resume beginning while
        # this pass cancels the task or waits on the archive is observed by
        # every save this iteration dispatches. Closed on every exit of the
        # iteration, ``continue`` included.
        _teardown_basis = _begin_teardown(state, name)
        _close_registration = contextlib.ExitStack()
        try:
            _close_registration.enter_context(close_in_flight(state, name, removed))
            # Same tombstone as the single-tab close: the archive pass must not
            # race a concurrent channel reconcile into resurrecting the slot. Its
            # instant is persisted as closed_at for the same teardown-window
            # reason as the single-tab path.
            closed_at = note_slot_closed(state, name)
            # Cancel BEFORE the flush, mirroring the single-tab close at :3271-3276.
            # The flush promotes a held note's context half into ``_pending_context``,
            # and the save below is an await a still-running turn resumes across: it
            # drains and CLEARS that queue, then is cancelled, so the context reaches
            # nobody. Bounded and shielded; a task outliving the timeout still leaves
            # ``running`` true, so the collect branch below hands it to the one
            # batched wait rather than serialising a hung turn's full teardown here.
            _turn_killed = False
            if removed.running and removed.task is not None:
                removed.task.cancel()
                _turn_killed = True
                try:
                    await asyncio.wait_for(asyncio.shield(removed.task), timeout=2.0)
                except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                    pass
            # Same obligation as the single-tab close: the cancelled turn's file-change
            # flush may still be reading on a worker thread past the wait above, and
            # both writes below (the hand-over drain and the archive) must carry its
            # chips, or the late attach lands on this popped slot where no save admits it.
            await _drain_file_changes_flush(removed)
            # Same hand-off as the single-tab close, for the same reason: an open twin
            # of this chat is never hydrated again, so it would miss a card queued here.
            from kiro_crew.dashboard.chat_runner import hand_merge_cards_to_open_twin

            await hand_merge_cards_to_open_twin(state, removed)
            if _turn_killed and removed.task is not None:
                _hand_off_cards_when_the_turn_ends(state, removed, removed.task)
            # Post-pop teardown race (same as the single-tab close, same gate): across
            # the cancel await above a concurrent same-key recreate can mint a
            # REPLACEMENT slot under `name`. When that replacement writes the SAME
            # transcript, saving THIS (original) slot as closed=True would stamp a
            # conversation it is still using, and the sessions.remove below would tear
            # down the session it now uses. Skip the ARCHIVE — the closed stamp, the
            # session teardown, and the ``archived`` report, which must never claim a
            # live replacement was archived over — while still persisting the original's
            # own unsaved rows and held notes onto the transcript the two share.
            #
            # A replacement that writes a DIFFERENT transcript (an unbound recreate over
            # a channel-, cron- or workflow-linked tab) takes none of that: leaving the
            # linked transcript unarchived is what makes the reconcile pass resurface it,
            # so the archive below runs on the original's own file and only the
            # key-scoped steps yield.
            if _replacement_shares_transcript(state, name, removed):
                # Same obligation as the single-tab hand-over, and here it also covers
                # the notes: this exit skips the ``flush_deferred_notes()`` below, and
                # held notes live nowhere but this popped object. The drain flushes them
                # into the window and writes the whole tail as an OPEN-key save.
                drained = await _persist_handover_tail(
                    state,
                    name,
                    removed,
                    takeover_basis=_teardown_drain_basis(state, name, removed, _teardown_basis),
                )
                # Hand the KEY-SCOPED restricted marker to the replacement on the way
                # out: this exit skips the discard below the save, which is the only
                # thing that would otherwise have cleared the original's.
                _resettle_restricted_key(state, name)
                if not drained.rows_committed:
                    # This frame was the last reference to those rows, so a pass that
                    # said nothing here would report a clean sweep over a slot whose
                    # tail it dropped. ``failed`` is the honest column: the key is not
                    # in ``archived`` either way, and the two together say "not
                    # archived, and something was lost" rather than "nothing to do".
                    failed.append(name)
                if not _session_still_live(state, closing_key, f"cleaning up slot {name}"):
                    retiring.append(closing_key)
                continue
            rows_before = removed.total_messages
            handover_attempted = False
            try:
                # Order is load-bearing: the cancel above, then the flush, then
                # the save. The flush shares the save's ``except`` arm rather than
                # logging and falling through. ``_deferred_notes`` has a durable copy in the
                # slot's metadata line, so a note put back by a partial flush is
                # not held ONLY by this popped object — a restart replays the
                # persisted hold. The restore below still
                # matters for THIS gateway lifetime: falling through would write
                # the transcript WITHOUT that note, discard the slot, and still
                # report the key in ``archived`` — delivery deferred to the next
                # restart and reported as success. Sharing the arm restores the
                # slot with its notes still held and reports the key in ``failed``
                # instead.
                # Gated on the hold: ``flush_deferred_notes`` returns 0 on an
                # empty hold before it loads anything. An empty hold has nothing to
                # flush, so loading would read a whole idle restored tab's
                # transcript for no delivery, and a read that raises would land in
                # the arm below and leave the tab unarchivable.
                if removed._deferred_notes:
                    await load_window_off_loop(removed)
                # The preload is an await after the first transcript-sharing check.
                # A same-key replacement can register while the window is read, so
                # recheck before flushing and saving the original as closed.
                if _replacement_shares_transcript(state, name, removed):
                    handover_attempted = True
                    drained = await _persist_handover_tail(
                        state,
                        name,
                        removed,
                        takeover_basis=_teardown_drain_basis(state, name, removed, _teardown_basis),
                    )
                    _resettle_restricted_key(state, name)
                    if not drained.rows_committed:
                        failed.append(name)
                    continue
                removed.flush_deferred_notes(markers_only=False, broadcast=False, retain=False)
                # The flush just queued the held notes' context halves here, merge
                # cards among them.
                await hand_merge_cards_to_open_twin(state, removed)
                # That hand-off can await a transcript read, so recheck for the same
                # reason as after the preload.
                if _replacement_shares_transcript(state, name, removed):
                    handover_attempted = True
                    drained = await _persist_handover_tail(
                        state,
                        name,
                        removed,
                        takeover_basis=_teardown_drain_basis(state, name, removed, _teardown_basis),
                    )
                    _resettle_restricted_key(state, name)
                    if not drained.rows_committed:
                        failed.append(name)
                    continue
                archived_ok = await save_slot_off_loop(
                    state,
                    removed,
                    closed=True,
                    closed_at=closed_at,
                    best_effort=False,
                    after_commit_under_lock=removed.note_close_recorded,
                    # Discriminated for the same reason as the single-tab close:
                    # a divergent takeover's moved watch must not refuse the
                    # archive of a transcript it never touches.
                    takeover_basis=_teardown_drain_basis(state, name, removed, _teardown_basis),
                )
            except Exception:
                logger.error(
                    "Cleanup: failed to flush held notes or archive slot %s", name, exc_info=True
                )
                # Restore only if the key is still free or still ours: a recreate that
                # landed while save_slot_off_loop was in flight now owns `name`, and
                # blindly writing `state._slots[name] = removed` would clobber that
                # live replacement with the failed original. Skip the restore in that
                # case; the error-row / dead-task handling below still applies to the
                # original object we hold.
                if _slot_still_ours(state, name, removed):
                    state._slots[name] = removed
                    _emit_archived_rows(removed, removed.total_messages - rows_before)
                    # The slot is live under its own name again, so its close is
                    # over: release the admission fence or the restored tab refuses
                    # every regenerate, edit-resend and rewind for good.
                    _reopen_after_failed_close(state, removed)
                else:
                    # The restore is what this arm's own comment relies on to keep the
                    # flushed notes reachable ("restores the slot with its notes still
                    # held"). Skipping it for a live replacement removes that guarantee,
                    # so drain the tail — flushed notes included — onto the slot's own
                    # transcript instead of dropping the only object holding it.
                    #
                    # Deliberately BEFORE the error row appended below, and that row is
                    # deliberately left in memory on this branch: "the tab was kept" is
                    # false here (the replacement's tab is the one on screen), so
                    # persisting it would put a lie on a transcript a live slot may hold.
                    # The ``failed`` report is what carries the outcome instead — which
                    # is also why the drain's answer needs no branch here, unlike at the
                    # pre-save exit above: this key reaches ``failed`` regardless.
                    if not handover_attempted:
                        await _persist_handover_tail(
                            state,
                            name,
                            removed,
                            takeover_basis=_teardown_drain_basis(
                                state, name, removed, _teardown_basis
                            ),
                        )
                # Either way the key-scoped restricted marker must describe whoever holds
                # `name` now — the restored original, or the replacement that kept it.
                # This arm never reaches the discard below, so it settles it here.
                _resettle_restricted_key(state, name)
                # Restoring the slot does not undo the cancel above, and ``running`` is
                # derived from the task, so a cancel that already completed reads False:
                # the tab returns looking idle and dispatchable with that turn's output
                # silently gone. Report it as an error row instead, and drop the dead
                # task so nothing downstream treats it as this slot's live turn. A task
                # that outlived the shielded wait is still running, so the restore loses
                # nothing there and this stays quiet.
                if _turn_killed and removed.task is not None and removed.task.done():
                    removed.task = None
                    removed.append(
                        "error",
                        "⚠️ Archiving this tab failed after its running turn was "
                        "cancelled. The tab was kept, but that turn did not finish "
                        "-- re-send to continue.",
                        "msg msg-err",
                        meta=gn.gateway_notice_meta(
                            gn.GATEWAY_NOTICE_ARCHIVE_FAILED_TURN_CANCELLED
                        ),
                    )
                failed.append(name)
                continue
            else:
                if not archived_ok and await asyncio.to_thread(
                    session_deletion_confirmed, state, removed
                ):
                    # Definitive evidence only, same rule as the single-tab
                    # close: the delete already disposed of what this pass was
                    # archiving, while an unverifiable probe lands in the retry
                    # arm below. Probed BEFORE the takeover branch, also as in
                    # the single-tab close: a delete-won refusal coinciding
                    # with a moved watch must not enter the drain, whose
                    # unguarded append recreates the deleted transcript.
                    logger.info(
                        "Cleanup: archive for slot %s skipped, the session was "
                        "deleted while the archive awaited the lock",
                        name,
                    )
                elif not archived_ok and SlotRegistry.basis_moved(
                    state, _teardown_drain_basis(state, name, removed, _teardown_basis)
                ):
                    # A refusal is not a commit: the teardown watch moved, so a
                    # same-key takeover won the ordering and the archive wrote
                    # nothing. Same exit as the published-replacement branch
                    # above — drain the original's own tail under the same
                    # watch, hand over the key-scoped marker, and report the
                    # key in ``failed`` when the rows did not land; ``archived``
                    # must not name a conversation whose archive never
                    # committed. The DISCRIMINATED basis, matching the one the
                    # archive save was handed: a divergent takeover that never
                    # touched this slot's routed transcript maps to ``None``,
                    # so an unrelated refusal routes to the retry arm instead
                    # of being mislabeled a settled takeover.
                    drained = await _persist_handover_tail(
                        state,
                        name,
                        removed,
                        takeover_basis=_teardown_drain_basis(state, name, removed, _teardown_basis),
                    )
                    if not drained.rows_committed:
                        # Same as the single-tab close: the takeover may be
                        # unpublished and the key free, so the popped original
                        # -- the only holder of its unsaved tail -- comes back
                        # rather than being dropped, with its close over
                        # (``cancel_close`` releases the admission fence, as
                        # the raised arm below does). ``failed`` carries the
                        # outcome either way.
                        if _slot_still_ours(state, name, removed):
                            state._slots[name] = removed
                            _emit_archived_rows(removed, removed.total_messages - rows_before)
                            _reopen_after_failed_close(state, removed)
                        _resettle_restricted_key(state, name)
                        failed.append(name)
                        continue
                    if state._slots.get(name) is None:
                        # Same as the single-tab close: the taker is still
                        # unpublished, so the refused archive's ``closed``
                        # marker is owed, not settled -- kept on the watch
                        # until the taker publishes or the last one standing
                        # retracts and writes it; written now when nobody stands.
                        owed_now = SlotRegistry.hand_basis_to_dismissal(
                            state,
                            _teardown_basis,
                            transcript=slot_history_key(removed),
                            closed_at=closed_at,
                            created_at=str(getattr(removed, "_disk_meta_created_at", "") or ""),
                            slot=removed,
                        )
                        if (
                            owed_now is not None
                            and await asyncio.to_thread(record_deferred_dismissal, state, owed_now)
                            == "failed"
                        ):
                            # Same as the single-tab close: a marker that did
                            # not land, with nobody left to retry it, is a
                            # sweep that did not commit -- ``failed`` carries
                            # it rather than ``archived``.
                            _resettle_restricted_key(state, name)
                            failed.append(name)
                            continue
                    _resettle_restricted_key(state, name)
                    continue
                elif not archived_ok:
                    # Neither a takeover nor a verified deletion: a retryable
                    # refusal (the stale-queue guard, for one). Same handling
                    # as a save that raised — restore the tab when the key is
                    # still free (the periodic flush then retries the write),
                    # otherwise drain the tail — and report the key in
                    # ``failed``, never in ``archived``.
                    logger.warning(
                        "Cleanup: archive for slot %s refused (not a deletion, not a "
                        "takeover); reporting it failed",
                        name,
                    )
                    if _slot_still_ours(state, name, removed):
                        state._slots[name] = removed
                        _emit_archived_rows(removed, removed.total_messages - rows_before)
                        # Live under its own name again, so its close is over:
                        # release the admission fence, as the raised arm does.
                        _reopen_after_failed_close(state, removed)
                    else:
                        await _persist_handover_tail(
                            state,
                            name,
                            removed,
                            takeover_basis=_teardown_drain_basis(
                                state, name, removed, _teardown_basis
                            ),
                        )
                    _resettle_restricted_key(state, name)
                    failed.append(name)
                    continue
                # Through the shared postcondition rather than a bare discard, for the
                # same reason as the single-tab close: an archive that succeeded onto a
                # key a recreate has since taken must leave the marker describing the
                # REPLACEMENT, not the original it just wrote out.
                _resettle_restricted_key(state, name)
        finally:
            SlotRegistry.close_takeover_basis(state, _teardown_basis)
            _close_registration.close()
            await _notify_unsaved_messages(state, removed)
        # Re-check identity ONE more time, and KEY-scoped here rather than
        # transcript-scoped: `_history_key_for(name)` is the session an unbound
        # replacement runs on, so a recreate landing between the save above and here
        # would have its session torn down. Skip the teardown, and do NOT report the
        # key archived — ``archived`` names SLOT KEYS, and this one has a live holder
        # whatever became of the transcript, so listing it would tell the UI a tab on
        # screen was swept. Move on without touching the replacement's session or its
        # running task.
        if not _slot_still_ours(state, name, removed):
            if not _session_still_live(state, closing_key, f"cleaning up slot {name}"):
                retiring.append(closing_key)
            continue
        # Session cleanup is best-effort — history is already written.
        try:
            await state.sessions.remove(_history_key_for(name), forget_unused_start=True)
        except Exception:
            logger.warning("Cleanup: session remove failed for %s", name, exc_info=True)
        else:
            _release_closed_execution(state, removed, closing_key, closing_execution)
            # Same browser tab close as a single archive (see _close_slot).
            if not removed.linked_session_key:
                from kiro_crew.dashboard.handlers.browser_ops import close_chat_tabs

                close_chat_tabs(state, _history_key_for(name))
        # The same archive as a tab close, so the same §4.7 retirement, done for
        # every archived session together after the loop under one bound.
        if not _session_still_live(state, closing_key, f"cleaning up slot {name}"):
            retiring.append(closing_key)
        # Same retention as a single archive (see _close_slot).
        from kiro_crew.coder.retention import feed_notifier, schedule_archived

        schedule_archived((_history_key_for(name), closing_key), feed_notifier(state))
        archived.append(name)
        # Collect running tasks for concurrent cancellation after the loop
        if removed.running and removed.task is not None:
            removed.task.cancel()
            _tasks_to_cancel.append(removed.task)
    if retiring:
        await _retire_resource_subscriptions(state, *retiring)
    # Await all cancelled tasks concurrently with a single bounded timeout
    if _tasks_to_cancel:
        await asyncio.wait(_tasks_to_cancel, timeout=5.0)
    if archived:
        _sync_dashboard_slots(state)
        state.push_slots_update()
        state.push_refresh("history")
        # Remote dispatch: an archived worker's hub item closes as on a single
        # close, unless a successor took its key. Imported only when something
        # was archived.
        from kiro_crew.dashboard.handlers.remote_work_item import close_work_item_for_slot

        for name in archived:
            if state._slots.get(name) is None:
                await close_work_item_for_slot(name)
    if not failed:
        cleanup_outcome = "ok"
    elif archived:
        cleanup_outcome = "partial"
    else:
        cleanup_outcome = "error"
    sel().log_api_access(
        caller="dashboard",
        operation="chat.slots_cleanup",
        outcome=cleanup_outcome,
        source="dashboard",
        resources=f"archived={len(archived)} failed={len(failed)} threshold={max_days}d keys={','.join(archived[:10])}",
    )
    return web.json_response(
        {"ok": True, "archived": len(archived), "keys": archived, "failed": failed}
    )
