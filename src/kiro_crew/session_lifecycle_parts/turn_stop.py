"""A key's turn across a Stop or a reset.

The per-key Stop record a turn runner reads at its end-of-turn gates, the replay gap that
holds a key while a turn resets its session and replays on the successor, the orphaned
permit a popped session's holder still owes, ``cancel_current`` / ``cancel_owned_turn``,
``stop_turn``'s cooperative stop with its escalation to abort, reset and respawn, and the
successor respawns. A new rule for what a Stop does to a running turn goes here.

Instance fields written: none.

Instance fields read: ``_deps``, ``_owner``, ``state``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.messaging.link import canonical_key
from kiro_crew.session_lifecycle_parts.parked_queue import _park_queue, allocation_identity
from kiro_crew.session_lifecycle_parts.stop_decline import StopOutcome, _compaction_waits_for_turn
from kiro_crew.session_lifecycle_parts.teardown import _track_respawn, _untrack_respawn

if TYPE_CHECKING:
    from kiro_crew.session_lifecycle import SessionLifecycleService, _SessionEntry


CancelOutcome = Literal["acked", "timeout", "no_turn", "error"]

#: How often stopping a parent's shared runs re-reads whether each run's reap has
#: started. Short: the caller is held until they have.
_SHARED_CHILD_POLL_SECS = 0.05

#: Cap on how long stopping a parent's shared runs holds its caller. The wait
#: ends once every reap has started, which takes a few loop turns, so this only
#: bounds a reap that never starts. Short, because the hard Stop is the escape
#: hatch for a parent process that has stopped responding.
_SHARED_CHILD_STOP_WAIT_SECS = 2.0

#: How long a cancelled respawn waits for the teardown of the closed chat's successor
#: it already took out of the registry (``_end_closed_successor``): long enough for a
#: provider shutdown, bounded so a hung one cannot hold ``close_all`` past it.
_CLOSED_SUCCESSOR_END_WAIT_SECS = 10.0


@dataclass(slots=True)
class _ReplayGap:
    """One open reset-to-reacquire window; see ``replay_gaps``."""

    owner: asyncio.Task[Any] | None
    closed: asyncio.Event = field(default_factory=asyncio.Event)


# Named by the path callers import it from, which is what tracebacks and
# reprs render as ``module.qualname``.
_ReplayGap.__module__ = "kiro_crew.session_lifecycle"


def stop_generation(self: SessionLifecycleService, key: str) -> int:
    """How many Stop requests have been recorded for *key*.

    Monotonic per canonical key, so a Slack thread has one count whether its session
    lives under the bare thread ts, under ``slack:<ts>`` or is gone; 0 for a key never
    stopped. A turn runner snapshots this at turn start and treats any later change as a
    user Stop, whichever surface issued it. Recorded by :meth:`stop_turn` and by
    :meth:`note_stop`, which the channel stop paths that cancel the provider
    directly call instead.
    """
    return self.state.stop_requests.get(canonical_key(key), 0)


def note_stop(self: SessionLifecycleService, key: str) -> bool:
    """Record one user Stop against *key*; True when it was recorded.

    Recorded when the key has a live session, while it sits in a replay gap
    (:meth:`open_replay_gap`), or when it already has a count (an earlier Stop,
    or :meth:`keep_stops_recordable`). A Stop on any other key is not
    recorded, so the per-key dict grows only with conversations that exist.
    Recording happens before anything is awaited on every caller, so a
    turn's end-of-turn gates can see the Stop as soon as it was issued.
    """
    bucket = canonical_key(key)
    if (
        self._owner._fold_key(key) not in self._owner._sessions
        and bucket not in self.state.replay_gaps
        and bucket not in self.state.stop_requests
    ):
        return False
    self.state.stop_requests[bucket] = self.state.stop_requests.get(bucket, 0) + 1
    return True


def keep_stops_recordable(self: SessionLifecycleService, key: str) -> None:
    """Count Stops for *key* from now on, with or without a live session.

    For a caller that queues a retry and then tears the session down: the retry
    runs in another task, so it cannot hold a replay gap, which would make that
    task wait. The count goes with the others when the conversation ends for good.
    """
    self.state.stop_requests.setdefault(canonical_key(key), 0)


def open_replay_gap(self: SessionLifecycleService, key: str) -> None:
    """Hold *key* for the calling task across a reset-to-reacquire window.

    Called by a turn that is about to reset its session and replay the
    same message on the successor; paired with :meth:`close_replay_gap`
    once that turn has settled and released its permit. While open,
    Stops for the key stay recordable (:meth:`note_stop`) and every OTHER
    task's ``get_or_create`` for the key waits (:meth:`await_replay_gap`).
    Reopening an open gap keeps the existing record.
    """
    gap_key = canonical_key(key)
    if gap_key not in self.state.replay_gaps:
        self.state.replay_gaps[gap_key] = _ReplayGap(owner=asyncio.current_task())


def has_open_replay_gap(self: SessionLifecycleService, key: str) -> bool:
    """Whether *key* is held in a reset-to-reacquire window right now.

    While the gap is open the live session is popped, so ``is_busy`` reads
    False even though a turn is mid-reprojection on the key. The dashboard
    Stop probe reads this too, so a Stop pressed during the gap routes through
    :meth:`stop_turn` (which records it via :meth:`note_stop`) instead of
    returning idle and letting the re-claimed turn run.
    """
    return canonical_key(key) in self.state.replay_gaps


def close_replay_gap(self: SessionLifecycleService, key: str) -> None:
    """End the window :meth:`open_replay_gap` opened. Idempotent.

    Only the task that opened the gap can close it this way. The pipelines
    close from a ``finally`` that runs on EVERY turn for the key, so a
    concurrent turn on the same key (a hook auto-reply that never acquires
    a session, an interaction-originated Slack turn) would otherwise end the
    owner's gap early and let a newer message claim the successor ahead of
    the replay. Teardown paths and ``close_all`` use the forced discard.
    """
    gap = self.state.replay_gaps.get(canonical_key(key))
    if gap is None:
        return
    if gap.owner is not None and gap.owner is not self._calling_task():
        return
    self._discard_replay_gap(canonical_key(key))


def _discard_replay_gap(self: SessionLifecycleService, gap_key: str) -> None:
    gap = self.state.replay_gaps.pop(gap_key, None)
    if gap is not None:
        gap.closed.set()


def _orphan_turn_holder(self: SessionLifecycleService, key: str, session: Any) -> bool:
    """Remember the task holding a popped session's permit; see ``orphaned_holders``.

    Returns whether a holder was recorded. A locked permit with no named holder
    is one a release has just handed to a parked claimant that has not run yet
    (``release`` clears ``turn_owner`` in the same step): nobody here owes it a
    release, and the claimant gives it back itself when it finds the session
    gone. Records of holders that already finished are dropped on the way in,
    so a holder that never made its owed release cannot pin the entry.
    """
    holder = getattr(session, "turn_owner", None)
    if holder is None or not getattr(session, "semaphore").locked():
        return False
    holders = self.state.orphaned_holders.setdefault(canonical_key(key), set())
    holders.difference_update([task for task in holders if task.done()])
    holders.add(holder)
    return True


def retire_turn_permit(self: SessionLifecycleService, key: str, session: Any) -> None:
    """Settle the turn permit of a session every teardown verb has just popped.

    Run in the same lock hold as the pop, before any await. When a turn still
    holds the popped permit, the holder is recorded first, so its late
    key-only release is absorbed rather than landing on a successor, and the
    permit is then released once so the claimants parked on it wake, find the
    session gone and re-enter the claim. That release ends the holding, so it
    clears ``turn_owner`` as every release does. A permit nobody holds, or one
    already handed to a claimant that has not run yet, is left alone: releasing
    it again would over-release the semaphore.
    """
    if self._orphan_turn_holder(key, session):
        if runtime_fabric_on():
            # The holder's agent-budget claim dies with its permit: its late release is
            # absorbed (``absorb_orphaned_release``) and ends no claim, and a claim it
            # makes on the successor is a claim of its own. A holder that took no count
            # (a compaction or recycle task) ends none.
            holder = getattr(session, "turn_owner", None)
            session.turn_owner = None
            self._wake_turn_waiters(session)
            from kiro_crew.claims_fabric import end_turn_claim  # noqa: PLC0415 -- on only

            end_turn_claim(holder, key)
            return
        session.turn_owner = None
        self._wake_turn_waiters(session)


def _calling_task() -> asyncio.Task[Any] | None:
    """The current task, or None off the loop (``release`` is also called
    synchronously from non-async code, where nothing can be orphaned)."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def absorb_orphaned_release(self: SessionLifecycleService, key: str) -> bool:
    """True when the calling task's release is owed to a session already reset.

    The permit that task held died with the popped session; letting the
    key-only release through would unlock whatever now occupies the key --
    a successor mid-turn -- so the release is consumed here instead.
    """
    holders = self.state.orphaned_holders.get(canonical_key(key))
    task = self._calling_task()
    if not holders or task is None or task not in holders:
        return False
    holders.discard(task)
    if not holders:
        self.state.orphaned_holders.pop(canonical_key(key), None)
    return True


def adopt_turn(self: SessionLifecycleService, key: str) -> None:
    """The calling task acquired *key*'s live permit; its release is genuine.

    A turn that reset its own session and then reacquired (a replay) owes
    the successor exactly the release it will make, so the orphan record
    from the reset must not swallow it.
    """
    holders = self.state.orphaned_holders.get(canonical_key(key))
    task = self._calling_task()
    if holders and task is not None:
        holders.discard(task)
        if not holders:
            self.state.orphaned_holders.pop(canonical_key(key), None)


def _wake_turn_waiters(session: Any) -> None:
    """Let tasks parked on a just-popped session's turn permit move on.

    A claimant that found the key busy waits on ``session.semaphore``
    (``_reacquire_and_validate``). Popping the session from the registry
    does not wake it: the permit stays held by the turn that is being torn
    down, and that turn's own release lands on the SUCCESSOR (``release``
    folds the key), so the waiter would hang until a restart. Releasing the
    popped permit once wakes the first waiter, whose re-validation sees the
    session is gone and re-enters the claim; if more are queued, its own
    release wakes the next. Called in the same tick as the pop, so the
    woken task's validation cannot observe the session still registered.
    A permit nobody holds has nobody waiting on it and is left alone.
    Reached only through ``retire_turn_permit``, once a holder is recorded.
    """
    semaphore = getattr(session, "semaphore", None)
    if semaphore is not None and semaphore.locked():
        semaphore.release()


async def await_replay_gap(self: SessionLifecycleService, key: str) -> None:
    """Wait out an open replay gap on *key*, unless this task owns it.

    The allocation path calls this before it claims a session, so a
    message arriving while an older one is between its reset and its
    replay claims the successor AFTER the replay has run and released it.
    The owning task passes straight through: its own successor claims are
    the replay.
    """
    gap = self.state.replay_gaps.get(canonical_key(key))
    if gap is None or gap.owner is asyncio.current_task():
        return
    await gap.closed.wait()


async def cancel_current(
    self: SessionLifecycleService,
    key: str,
    *,
    wait_ack_timeout: float = 0.0,
    owner_task: Any = None,
) -> CancelOutcome:
    """Cancel the in-flight operation without destroying its session.

    With *owner_task*, cancel only while that task still holds the session's
    turn lease, and answer ``no_turn`` otherwise. A caller cleaning up its own
    prompt passes itself: if a reset popped its session in the meantime, the
    key may already hold a successor whose live turn belongs to another task,
    and an unfenced cancel by key would interrupt that turn instead. Unlike
    :meth:`cancel_owned_turn` this arms no replay, so a cancel that finds the
    caller's own turn already finished leaves the next turn's context alone.
    """
    owner = self._owner
    key = owner._fold_key(key)
    session = owner._sessions.get(key)
    if not session:
        return "no_turn"
    if owner_task is not None and session.turn_owner is not owner_task:
        return "no_turn"
    outcome = await session.provider.cancel(wait_ack_timeout=wait_ack_timeout)
    self._deps.logger.info("Cancelled in-flight operation for %s: %s", key, outcome)
    return outcome


async def cancel_owned_turn(
    self: SessionLifecycleService,
    key: str,
    owner_task: Any,
    *,
    wait_ack_timeout: float = 0.0,
) -> CancelOutcome | None:
    """Cancel only when *owner_task* still owns this session's turn lease."""
    owner = self._owner
    key = owner._fold_key(key)
    session = owner._sessions.get(key)
    if session is None or session.turn_owner is not owner_task:
        return None
    # The Python owner can still be finishing transcript teardown after the
    # native prompt reached its done boundary. Prove that state independently
    # before arming replay or sending session/cancel; ``no_turn`` alone is not
    # proof because a cancel request can make a still-unfinished turn inactive.
    # Unknown providers stay on the fail-closed cancellation path.
    if self._deps.provider_turn_is_known_terminal(session.provider):
        self._deps.logger.info(
            "Owner-fenced turn already terminal for %s; native cancel skipped",
            key,
        )
        return None
    # No await occurs between the owner check and entering provider.cancel,
    # so a successor cannot acquire this lease before the native request
    # starts. The provider object remains the exact target even if teardown
    # later replaces the registry entry under the folded key.
    # ACP discards cancelled turns from its native transcript. Arm replay
    # before the first await so an acknowledgement cannot release this lease
    # to a successor before the interrupted context is marked. On an
    # unacknowledged outcome this is deliberately fail-closed: the warning
    # forbids resume, and a forced successor still receives the context
    # instead of silently losing it.
    session.prev_turn_cancelled = True
    outcome = await session.provider.cancel(wait_ack_timeout=wait_ack_timeout)
    self._deps.logger.info(
        "Cancelled owner-fenced in-flight operation for %s: %s",
        key,
        outcome,
    )
    return outcome


async def stop_turn(
    self: SessionLifecycleService,
    key: str,
    *,
    force: bool = False,
    preserve_queue: bool = False,
    owned_by: Callable[[dict], bool] | None = None,
    on_soft: Callable[[], Awaitable[None]] | None = None,
    on_hard: Callable[[], Awaitable[None]] | None = None,
    ack_budget: float | None = None,
    holder: Any = None,
) -> StopOutcome:
    """Cooperatively stop a turn, escalating to reset and eager respawn.

    *ack_budget* replaces ``agent.soft_stop_budget_secs`` as the wait for the
    cancel's acknowledgement, for a caller that knows the turn acknowledges late.

    *holder* fences the stop to one turn: the task that holds the session's turn
    permit for it (``turn_holder``). It is read in the step that cancels and again
    in the reset's own lock hold, so a turn that gave the session back while its
    cancel was unanswered never costs the next holder its session. A stop that
    finds another holder, or none, answers ``"idle"`` and restarts nothing.

    *owned_by* narrows the queue clear to the entries it selects, for a Stop
    pressed by ONE member of a shared session: every member of a Slack thread
    queues under that thread's key, so a whole-queue clear drops messages the
    others are still owed an answer to. It runs at the same point as the
    whole-queue clear, before the cancel, so the cancelled turn's end-of-turn
    drain cannot start a message this Stop was aimed at. Ignored with
    *preserve_queue*, which clears nothing.
    """
    owner = self._owner
    logger = self._deps.logger
    key = owner._fold_key(key)
    session = owner._sessions.get(key)
    if holder is not None and (session is None or session.turn_owner is not holder):
        logger.info("stop_turn outcome=idle session=%s (another turn holds it)", key)
        return "idle"
    # BEFORE the Stop is recorded: a Stop this method declines is not a Stop
    # the turn saw, and recording it would make the compaction path below
    # read its own later failure as user-cancelled. ``getattr`` because the
    # owner protocol does not declare the compacting set; a double without it
    # keeps the old behaviour. Not while the compaction still waits for the
    # turn permit: the turn holding it owns the session, and this Stop is aimed
    # at that turn (the same answer ``compaction_in_flight`` gives).
    if (
        not force
        and session is not None
        and key in getattr(owner, "_compacting", ())
        and not _compaction_waits_for_turn(owner, key)
    ):
        logger.info("stop_turn outcome=compacting session=%s (cooperative stop declined)", key)
        return "compacting"
    # Record the Stop against the session key before anything is awaited:
    # the runner's end-of-turn gates may run as soon as the provider's
    # cancel lands, and `prev_turn_cancelled` (set only after the ack) is
    # too late for them. Before the idle return too: a key inside a replay
    # gap has no session yet still owes the record, or the replay that
    # follows would run the prompt this Stop was aimed at.
    self.note_stop(key)
    if not session:
        return "idle"

    if not preserve_queue:
        owner.clear_queue(key, owned_by)
    budget: float = owner._cfg.agent.soft_stop_budget_secs if ack_budget is None else ack_budget
    t0 = self._deps.monotonic()

    if not force:
        outcome = await session.provider.cancel(wait_ack_timeout=budget)
        logger.debug("stop_turn: provider.cancel outcome=%r for %s", outcome, key)
        if outcome == "acked":
            elapsed = self._deps.monotonic() - t0
            logger.info(
                "stop_turn outcome=soft-acked session=%s elapsed=%.2fs",
                key,
                elapsed,
            )
            # The native harness discards cancelled turns from its log; the
            # next prompt must therefore re-inject the cancelled context.
            session.prev_turn_cancelled = True
            if on_soft:
                try:
                    await on_soft()
                except Exception:
                    logger.warning("on_soft hook failed for %s", key, exc_info=True)
            return "soft"
        if outcome == "no_turn":
            logger.info("stop_turn outcome=idle session=%s (no active turn)", key)
            return "idle"
        logger.info(
            "stop_turn outcome=escalated-to-hard session=%s " "cancel_result=%r elapsed=%.2fs",
            key,
            outcome,
            self._deps.monotonic() - t0,
        )

    # A close during the cancel wait popped this session, and a reopened chat may
    # have registered its own since: the Stop then has nothing left to end and
    # starts no successor. ``expect_session`` keeps the reset on this session
    # across the abort's await too.
    ck = canonical_key(key)
    marker = asyncio.current_task()
    torn = closed = handed_on = False

    def _park_late() -> None:
        # ``reset`` pops the session and unlinks whatever its queue still
        # holds. A caller that asked to keep the queue has usually detached
        # it already, but an entry admitted between that detach and the pop
        # sits on the session now: parked here, so the successor handoff
        # (``hand_queue_to_successor``) delivers it too.
        late = tuple(session.queue) if session is not None and preserve_queue else ()
        if session is not None and late:
            session.queue.clear()
            _park_queue(owner, key, late)

    def _handed_on() -> bool:
        # The reset's ``refuse_if``, read in the lock hold that pops the session.
        nonlocal handed_on
        # Only passed with a holder, and a holder means the session was there.
        handed_on = session is None or session.turn_owner is not holder
        if not handed_on:
            _park_late()
        return handed_on

    if owner._sessions.get(key) is session:
        if holder is not None and session.turn_owner is not holder:
            logger.info("stop_turn outcome=idle session=%s (the turn gave it back)", key)
            return "idle"
        # Tracked like a respawn until the reset returns, so a ``remove`` or
        # ``destroy`` during the abort or the reset's teardown marks it.
        if marker is not None:
            self.state.respawns.setdefault(ck, set()).add(marker)
        try:
            # Abort pooled gateway work before killing the owning provider.
            await owner._send_abort_for_session(key, session)
            # The runs that share this parent's process die with it, so the reset
            # stops them first, by name, after its pop (``stop_shared_children``).
            if holder is not None:
                torn = await owner.reset(
                    key,
                    expect_session=session,
                    stop_shared_children=True,
                    refuse_if=_handed_on,
                )
            else:
                if owner._sessions.get(key) is session:
                    _park_late()
                torn = await owner.reset(key, expect_session=session, stop_shared_children=True)
        finally:
            if marker is not None:
                closed = self.state.closed_respawns.pop(marker, None) is not None
                _untrack_respawn(self.state, ck, marker)
    if handed_on:
        logger.info("stop_turn outcome=idle session=%s (the turn gave it back)", key)
        return "idle"
    elapsed = self._deps.monotonic() - t0
    logger.info(
        "stop_turn outcome=hard-done session=%s elapsed=%.2fs",
        key,
        elapsed,
    )
    # The successor starts under the stopped session's own identity, as the
    # reset successor does: a later claim takes a live session as-is, so the
    # chat runs on the agent it is set to. Retain the task strongly until
    # completion; the event loop alone keeps only a weak reference.
    if torn and not closed:
        task = asyncio.create_task(self._respawn_as(key, allocation_identity(owner, key, session)))
        owner._background_tasks.add(task)
        task.add_done_callback(owner._background_tasks.discard)
        _track_respawn(self.state, key, task)
    else:
        logger.info("stop_turn: %s closed during the Stop; no successor started", key)
    if on_hard:
        try:
            await on_hard()
        except Exception:
            logger.warning("on_hard hook failed for %s", key, exc_info=True)
    return "hard"


def start_in_flight(self: SessionLifecycleService, key: str) -> bool:
    """Whether a successor or any other start is under way for *key*."""
    key = self._owner._fold_key(key)
    return bool(self.state.respawns.get(canonical_key(key))) or (
        self._owner._has_allocation_reservation(key)
    )


def _select_shared_children(self: SessionLifecycleService, key: str) -> tuple[Any, ...]:
    """The run records of *key*'s sub-agents that share its process, for a hard Stop's reset.

    The reset is a recycle and spares the parent's runs by design, but it shuts
    down the process a session-sharing run lives on (the parent's own runtime, or
    the companion runtime the reset releases). Left to that, each such run dies
    as a runtime death nothing claimed: ``_run`` reads the death as an echo of a
    teardown only under ``_reap_started``, so it records a failure with
    "killed (provider shutdown)" for a run the user just stopped. The reset
    therefore stops these runs itself (:func:`_stop_shared_children`) before the
    provider shutdown. A run on a dedicated process survives the recycle and is
    left alone. The compaction restart's wait for co-tenants
    (``CompactionCoordinator._live_cotenants``) reads the same selection.

    Synchronous, for the reason ``_snapshot_parent_children`` is: the reset calls
    it in the lock hold that pops the session, before any await could let a
    successor's runs register under the same key.
    """
    runs: Any = self._child_teardown
    if runs is None or not key:
        return ()
    try:
        return tuple(
            info
            for info in runs.running
            if info.parent_session_key == key
            and runs.has_live_shared_session(info.conversation_key or f"subagent:{info.id}")
        )
    except Exception:
        self._deps.logger.exception(
            "Listing the sub-agents that share the process of %s failed", key
        )
        return ()


async def _stop_shared_children(
    self: SessionLifecycleService,
    key: str,
    targets: "tuple[Any, ...]",
    *,
    origin: str = "stopped by a hard Stop of the parent",
) -> None:
    """Stop the runs :func:`_select_shared_children` named, ahead of the shutdown.

    The one stop step for runs that share a parent's process, used by a hard
    Stop's reset and by the compaction restart's wait for co-tenants. Each run is
    named as a neutral user stop with *origin*, unless a reap already in flight
    wrote its own cause. The stamps go on inside each run's cancel coroutine,
    with no await before ``cancel``, so a deadline reap cannot start between the
    stamp and the cancel.

    ``cancel`` is the ordinary single-run Stop. The cancels run as a background
    task, and this waits only until each run's reap has started
    (``_reap_started``) or its ending is recorded (``done``). That is what makes
    the death the shutdown then causes read as the echo of this stop, and a reap
    sets it before its first await, so the wait is normally a few loop turns
    even when the shared process has stopped responding. The rest of each reap, its
    session teardown and the "stopped" report into the conversation that
    resumes, continues in the background. ``_SHARED_CHILD_STOP_WAIT_SECS`` caps
    the wait for a reap that never starts.
    """
    runs: Any = self._child_teardown
    if runs is None or not targets:
        return
    logger = self._deps.logger

    async def _cancel_one(info: Any) -> bool:
        if not info._reap_started:
            if not info._reap_reason:
                info._reap_reason = "user_stop"
            if not info._stop_origin:
                info._stop_origin = origin
        return await runs.cancel(info.id)

    async def _cancel_targets() -> None:
        await asyncio.gather(*(_cancel_one(info) for info in targets), return_exceptions=True)

    ids = [info.id for info in targets]
    logger.warning("%s: stopping sub-agents %s that share the process of %s", origin, ids, key)
    task = asyncio.create_task(_cancel_targets())
    self._owner._background_tasks.add(task)
    task.add_done_callback(self._owner._background_tasks.discard)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _SHARED_CHILD_STOP_WAIT_SECS
    while not task.done() and not all(info._reap_started or info.done for info in targets):
        remaining = deadline - loop.time()
        if remaining <= 0:
            logger.warning(
                "%s: the reaps of sub-agents %s of %s did not start within %.0fs; they "
                "continue in the background",
                origin,
                ids,
                key,
                _SHARED_CHILD_STOP_WAIT_SECS,
            )
            return
        # ``asyncio.wait`` never cancels the task it watches.
        await asyncio.wait({task}, timeout=min(remaining, _SHARED_CHILD_POLL_SECS))


def _shared_child_tokens(service: SessionLifecycleService, key: str) -> "tuple[str, ...] | None":
    """The stub tokens of *key*'s running sub-agents that share a process, or ``None``.

    ``None`` when the runs cannot be listed or one has no token to name: the
    abort then covers the whole process, so no child's call is left running. With the
    runtime fabric on it never does: the process serves other people's chats too."""
    runs: Any = service._child_teardown
    if runs is None or not key:
        return ()
    try:
        children = [
            info
            for info in runs.running
            if info.parent_session_key == key
            and runs.has_live_shared_session(info.conversation_key or f"subagent:{info.id}")
        ]
    except Exception:
        service._deps.logger.debug("Listing the shared sub-agents of %s failed", key, exc_info=True)
        return () if runtime_fabric_on() else None
    tokens: list[str] = []
    for info in children:
        handle = getattr(getattr(info, "_shared_provider", None), "_handle", None)
        token = getattr(handle, "stub_session_token", "")
        if not isinstance(token, str) or not token:
            if runtime_fabric_on():
                continue  # its engine serves many chats: a process-wide abort stops theirs
            return None
        tokens.append(token)
    return tuple(tokens)


async def _send_abort_for_session(self: SessionLifecycleService, key: str, session: Any) -> None:
    """Best-effort gateway abort for the runtime serving ``key``.

    The provider answers with an opaque target or with ``None``, and this
    layer never opens it. Holding one already means the address is complete
    and routable, so there is nothing here to validate and no pid to read:
    the runtime is one process that may serve several sessions, and a session
    able to name that process could attribute it to itself.
    """
    logger = self._deps.logger
    try:
        target = session.provider.runtime_abort_target()

        if target is not None:
            # Audit at the decision point: downstream logging happens only
            # if the fire-and-forget gateway abort eventually succeeds. The
            # target names itself, so the record says which runtime was asked
            # without this layer deriving it.
            try:
                self._deps.get_audit_logger().log_api_access(
                    caller="session",
                    operation="mcp-gateway.abort-initiated",
                    outcome="initiated",
                    source="session",
                    resources=f"{target.audit_label} session={key}",
                    error="reason=hard-stop",
                )
            except Exception:  # pragma: no cover - audit cannot block kill
                logger.debug("SEL audit for abort initiation failed", exc_info=True)
            # Its sub-agents that share a process die with it, and their stubs
            # carry their own tokens: the abort names those too, and covers the
            # whole process when they cannot all be named (``None``). The target
            # itself is handed on unopened.
            self._deps.schedule_runtime_abort(
                target,
                reason=f"hard-stop session={key}",
                sessions=_shared_child_tokens(self, key),
            )
        else:
            logger.warning(
                "abort-push skipped for %s: the provider named no reachable "
                "runtime — in-flight tool calls will not be cancelled",
                key,
            )
    except Exception:
        logger.debug("_send_abort_for_session failed for %s", key, exc_info=True)


async def _eager_respawn(self: SessionLifecycleService, key: str) -> None:
    """Respawn after hard kill and release its acquired turn semaphore.

    A start that succeeds here also delivers what a forced channel stop parked:
    ``get_or_create`` adopts it at registration or claim, and the ``release``
    wakes the adopted entries' channel drains.
    """
    try:
        await self._owner.get_or_create(key)
        self._owner.release(key)
    except Exception:
        self._deps.logger.debug("Eager respawn failed for %s", key, exc_info=True)


async def _respawn_as(self: SessionLifecycleService, key: str, identity: dict[str, Any]) -> None:
    """Start a successor for *key* under *identity* and release its lease.

    The reset's and the hard Stop's counterpart of :meth:`_eager_respawn`:
    registration adopts the entries the reset parked, and the release wakes
    their channels' drains.
    The successor's first-turn observation belongs to the first queued turn,
    not to this call: a non-speculative creator registers its session with
    nothing armed and keeps the observation for itself, so it is re-armed
    here from the flags the start returned. A failed native resume then
    still reads as a fresh start and the queued turn replays the history.
    """
    owner = self._owner
    me = asyncio.current_task()
    if me in self.state.closed_respawns:
        self._deps.logger.debug("Respawn of %s skipped: its chat closed before it ran", key)
        return
    try:
        provider, is_new, resumed = await owner.get_or_create(key, **identity)
    except Exception:
        self._deps.logger.debug("Reset respawn failed for %s", key, exc_info=True)
        return
    try:
        live = owner._sessions.get(key)
        if not is_new or live is None or live.provider is not provider:
            live = None  # not the session this start registered
        constants = self._deps.constants()
        if live is not None and live.first_turn is constants.first_turn_nothing_armed:
            live.first_turn = (
                constants.first_turn_resumed if resumed else constants.first_turn_fresh
            )
        if live is not None and me in self.state.closed_respawns:
            registered_by = getattr(live, "registered_by", None)
            if registered_by is None or registered_by() is not me:
                # A concurrent start (a prewarm of the reopened chat) registered
                # the session and this start lost the race: it is not ours to end.
                self._deps.logger.info(
                    "Respawn of %s lost to another start after its chat closed", key
                )
                return
            # Closed (``remove``) or deleted (``destroy``) while this start was in
            # flight, so the close found no session to end. Ended here with the
            # same verb while this task still holds the permit, so no claim took
            # the session first; the release below is absorbed as the popped
            # permit's. ``destroy`` again deletes the map entry the registration
            # wrote, and keeps the autocompact override the first one already
            # handled. Each verb parks the session's queue for the key's next
            # session in its own pop's lock hold, because its task is closed.
            self._deps.logger.info("Respawn of %s started after its chat closed; ending", key)
            await _end_closed_successor(self, key, me, live)
    finally:
        owner.release(key)


async def _end_closed_successor(
    lifecycle: SessionLifecycleService,
    key: str,
    me: Any,
    successor: _SessionEntry,
) -> None:
    """End the successor a closed respawn registered, even if the respawn is cancelled.

    The verb ends *successor* only: in its pop's lock hold it checks that the key
    still holds that session (``remove`` through ``successor_endings``, ``destroy``
    through ``should_destroy``), so a close and a reopen that land before it leave
    the reopened chat's session alone. A ``destroy`` also runs when the key holds no
    session and no start is in flight, so a close that ended the successor first
    still leaves the deleted chat unmapped.

    After the verb pops the successor out of the registry, ``close_all`` cannot
    see it, so a cancel of the respawn there (``close_all`` cancels the background
    tasks) would leave its process running. The verb runs as its own task, carrying
    the respawn's closed mark so it parks the queue as the respawn would, and that
    mark holds it until it ends; it is kept out of the background tasks
    ``close_all`` cancels. A cancel waits for it, bounded, then propagates.
    """
    owner = lifecycle._owner
    closed = lifecycle.state.closed_respawns
    destroyed = closed[me]

    def still_the_successors() -> bool:
        current = owner._sessions.get(key)
        return current is successor or (
            current is None and not owner._has_allocation_reservation(key)
        )

    ending = asyncio.create_task(
        lifecycle.destroy(
            key, should_destroy=still_the_successors, preserve_autocompact_override=True
        )
        if destroyed
        else lifecycle.remove(key, forget_unused_start=True)
    )
    closed[ending] = destroyed
    endings = lifecycle.state.successor_endings
    endings[ending] = successor
    ending.add_done_callback(lambda done: (closed.pop(done, None), endings.pop(done, None)))
    try:
        await asyncio.shield(ending)
    except asyncio.CancelledError:
        if not ending.done():
            await asyncio.wait({ending}, timeout=_CLOSED_SUCCESSOR_END_WAIT_SECS)
        raise
