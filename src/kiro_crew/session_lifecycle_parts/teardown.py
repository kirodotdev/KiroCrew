"""The per-key teardown verbs: ``reset``, ``remove``, ``remove_if_unclaimed``,
``destroy`` / ``destroy_if`` and ``discard_conversation``.

Each pops the session and forgets the key's per-key state in one registry lock hold,
records the session's end there, and then shuts the provider down, ends the parent's
sub-agent runs and releases its companion runtime. They differ in what survives: ``reset``
recycles the process and keeps the conversation and its queued follow-ups, ``remove``
keeps the session-map entry, ``discard_conversation`` drops only the native sid, and
``destroy`` deletes the map entry and drops what is parked for the key. A ``destroy``, and
a ``discard_conversation`` that replays nothing, also end the conversation, so the key's
next session is told none of its background-job results. A new way to end one key's
session goes here.

Instance fields written: none.

Instance fields read: ``_deps``, ``_owner``, ``state``.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk import background_tasks
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.kas_record_retirement import shutdown_retiring_unused
from kiro_crew.messaging import turn_ceiling
from kiro_crew.messaging.link import canonical_key
from kiro_crew.metrics.sessions import (
    END_REASON_DESTROYED,
    END_REASON_DISCARDED,
    END_REASON_REMOVED,
    END_REASON_RESET,
    END_REASON_UNCLAIMED,
    record_session_ended,
)
from kiro_crew.runtime_ownership import RUNTIME_TENANCY, is_shared_chat_runtime
from kiro_crew.session_lifecycle_parts.parked_queue import (
    _park_queue,
    allocation_identity,
    respawn_while_parked,
    take_parked_queue,
)

if TYPE_CHECKING:
    from kiro_crew.session_lifecycle import SessionLifecycleService, _SessionEntry, _TeardownScope


#: The teardown reason a destroy records when it could NOT establish that the ACP
#: id is globally revoked. Retention authorizes deleting a unit's history only on
#: ``destroyed``, which means "revocation completed", so this word records the same
#: teardown while leaving the log in place. The map delete in ``destroy`` removes
#: exactly one key, and two keys can legitimately point at one sid -- importing a
#: transferred session twice allocates a new slot key each time and leaves the
#: source intact -- so the tidier record is the wrong one to claim.
_END_REASON_SID_RETAINED = "destroyed_sid_retained"


#: Stands in for "a key may still map to this sid, but the map could not be read".
#: Not a real key, and never logged as one: it only has to be non-None so the claim
#: is withheld, because an unreadable map is not evidence of revocation.
_SID_RETENTION_UNKNOWN = "<unreadable session map>"


_ANY_SESSION = object()


def _pid_is_still_held(
    pid: int,
    *,
    holders: Callable[[int], int] | None = None,
    log_label: str = "Reset",
) -> bool:
    """Whether anyone still holds the live process at *pid* after a shutdown.

    Asked of the ownership registry, the one the kill gate consults, rather than
    of the session table: a joiner takes its lease during ``provider.start`` and
    enters the table only once that returns, so the table can show no survivor
    for a process somebody holds. A LEASE is a chat session resident on the
    process, a TENANCY is a subagent mid-turn on it; both are parties the gate
    refuses a kill for. The session being reset needs no excluding: its own
    shutdown already released what it held. A dead runtime's holdings are not
    counted, so a crashed process is still reaped and its children swept. With the
    runtime fabric on, a live warm SPARE is the table's to end and counts too.

    A session on a SHARED chat runtime counts both. Every other reset passes
    ``RUNTIME_TENANCY.claims_on_pid`` as *holders*, so only a tenancy spares its
    process.
    """
    from kiro_crew.runtime_ownership import RUNTIME_OWNERSHIP

    if holders is None and runtime_fabric_on():
        from typing import cast

        from kiro_crew.runtime_ownership import table
        from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
        from kiro_crew.runtime_spare import spares_on_pid

        def holders(p: int) -> int:
            return (
                table().leases_on_pid(p)
                + RUNTIME_TENANCY.claims_on_pid(p)
                + spares_on_pid(cast(FabricRuntimeOwnership, table()), p)
            )

    elif holders is None:

        def holders(p: int) -> int:
            return RUNTIME_OWNERSHIP.leases_on_pid(p) + RUNTIME_TENANCY.claims_on_pid(p)

    try:
        return bool(holders(pid))
    except Exception:
        logging.getLogger(__name__).debug(
            "%s: holders of PID %s unreadable", log_label, pid, exc_info=True
        )
        return False


def _turn_in_flight(session: Any, *, refuse_only_on_active_turn: bool = False) -> bool:
    """Whether *session* is busy, as this caller's ``skip_if_busy`` means it.

    A held lease is the default answer, and the stricter one: it also covers a turn that has
    acquired but put no prompt in flight yet, which ``has_active_turn`` cannot see, and it is
    what a background sweep needs. A channel member holds its lease for the whole listening
    lifetime and CACHES the provider it was handed, so a sweep that tore that provider down
    would leave every later message driving a dead one with nothing to re-fetch it.

    A caller acting on an explicit user request passes ``refuse_only_on_active_turn`` and gets
    the narrower question instead: refusing a lifecycle holder on the lease alone would refuse
    it for as long as it exists, so the retry-when-idle such a caller offers could never
    succeed.
    """
    if session is None or not session.semaphore.locked():
        return False
    if not refuse_only_on_active_turn or not getattr(session, "lifecycle_lease", False):
        return True
    # The holder's own answer comes first: its turn begins when it dequeues a message, and the
    # setup before the prompt goes out is a window ``has_active_turn`` reports as idle.
    if getattr(session, "lifecycle_turn_active", False):
        return True
    provider = getattr(session, "provider", None)
    has_active_turn = getattr(provider, "has_active_turn", None)
    # An unknown provider shape keeps the strict answer: refusing a teardown is recoverable,
    # tearing down a streaming reply is not.
    return bool(has_active_turn()) if callable(has_active_turn) else True


def _track_respawn(state: Any, key: str, task: asyncio.Task[Any]) -> None:
    """Record *task* as a successor respawn for *key* until it ends (``respawns``).

    Called before any await after the task is created, so a ``remove`` or
    ``destroy`` that lands before the task runs still finds it.
    """
    key = canonical_key(key)
    state.respawns.setdefault(key, set()).add(task)

    def _forget(done: asyncio.Task[Any]) -> None:
        state.closed_respawns.pop(done, None)
        _untrack_respawn(state, key, done)

    task.add_done_callback(_forget)


def _untrack_respawn(state: Any, key: str, task: object) -> None:
    """Drop *task* from the canonical *key*'s ``respawns`` entry."""
    tasks = state.respawns.get(key)
    if tasks is not None:
        tasks.discard(task)
        if not tasks:
            del state.respawns[key]


async def reset(
    self: SessionLifecycleService,
    key: str,
    *,
    expect_session: _SessionEntry | None = None,
    skip_if_busy: bool = False,
    skip_if_injecting: bool = False,
    refuse_only_on_active_turn: bool = False,
    clear_conversation: bool = False,
    ends_conversation: bool = False,
    stop_shared_children: bool = False,
    forget_unused_start: bool = False,
    refuse_if: Callable[[], bool] | None = None,
    scope: _TeardownScope | None = None,
) -> bool:
    """Kill a live session while preserving the exact reset semantics.

    Defaults to recycling a PROCESS while the conversation survives. The session-map
    entry keeps its resume sid, so the next turn on the key restores the same native
    conversation through ``session/load`` — which is why this is the verb every
    evict-and-retry path reaches for: a wedged prompt, a failed auto-compaction, a
    provider or model switch, an idle expiry, the channel watchdog, a per-step
    re-prompt. Those must NOT stop this parent's sub-agent runs: the child has a
    conversation to deliver into and is bounded by its own run timeout, so stopping it
    would discard live work belonging to a conversation that is coming back.

    ``scope`` is the caller's hold on the ``tearing_down`` entry this reset records
    at its pop (:class:`_TeardownScope`): the popped session stays readable through
    :meth:`tearing_down` until the scope is released, which the facade does when this
    call ends however it ends. Without a scope nothing is recorded, and the popped
    session is unreachable from the pop on -- a reader that arrives after it (the
    cron reaper, when the run's own finally reset popped the session and hung)
    then has no handle to the process this teardown holds.

    ``ends_conversation=True`` says the caller is ending the conversation, not
    recycling it, and then this parent's runs are stopped like any other parent end.
    Most endings are a different verb (``remove``, ``destroy``,
    ``discard_conversation``, ``remove_if_unclaimed``,
    ``retire_kiro_identity_sessions``), but some reach only this one, so the intent
    has to be sayable here. The callers that pass it are named in
    ``docs/system-specs/modules/session.md``; a test pins that they still do.

    The default is the recycle because that is what the overwhelming majority of the
    ~46 callers are, and the cost of the two mistakes is not symmetric -- but a MISSED
    flag costs MORE than an orphan, which is the number a new caller has to weigh. It
    arms no delivery gate either, so the child's report still reaches ``_on_done``,
    which resolves the parent through ``get_or_create`` -- the call that CREATES a
    session when none is live -- so the conversation the caller ended re-opens, seeded
    with that report. That is the headline defect in full, not a bounded process. A
    wrong ``True`` destroys live work for a conversation that comes right back, which
    is why the default stays the recycle. Nothing structural catches an omission,
    because a keyword is invisible to the AST ratchet, which is exactly why
    ``test_the_conversation_ending_reset_callers_say_so`` pins the callers BY PATH.

    ``stop_shared_children=True`` is the hard Stop's recycle (``stop_turn``). The
    conversation survives, but the provider shutdown below kills the process this
    parent's session-sharing runs live on, which would record each as a runtime
    death. The flag stops exactly those runs first, as a user stop named after the
    hard Stop, between the pop and the shutdown: after the pop so a holder of the
    popped permit is already recorded as orphaned, and before the shutdown so each
    run ends through its own teardown. Runs on a dedicated process keep running.
    Ignored with ``ends_conversation``, which stops every run of the parent.

    ``forget_unused_start=True`` drops the resume sid too, but only when the session
    popped here still holds its fresh first-turn observation (``FirstTurnState.FRESH``):
    a fresh start, an eager prewarm above all, that no turn ever prompted. Its native
    session holds no turn, so the pointer can only cost the successor a refused
    ``session/load`` and make a speculative start refuse the key as resumable. Decided
    from the popped session in the pop's lock hold, so a turn that claimed it first
    keeps the pointer. Unlike ``clear_conversation`` it arms no replay suppression:
    nothing is being thrown away.

    ``refuse_only_on_active_turn`` narrows ``skip_if_busy`` to a DECLARED turn, which a
    caller acting on an explicit user request needs: a channel member holds its lease for
    its whole listening life, so refusing on the lease alone refuses that caller forever
    and the retry-when-idle it offers can never succeed.

    ``refuse_if`` is :meth:`discard_conversation`'s predicate: busy-ness this layer
    cannot see (the agent switch's running KAS job), read in the pop's lock hold so
    no await separates the answer from the pop. A true answer declines the reset,
    changing nothing. It must be synchronous.
    """
    owner = self._owner
    logger = self._deps.logger
    key = owner._fold_key(key)
    # Set when a cancel reached the end record's hop and was absorbed there so
    # the cleanup below still runs; re-raised once it has.
    end_cancelled = False
    async with owner._lock:
        current = owner._sessions.get(key)
        if expect_session is not None and current is not expect_session:
            return False
        if refuse_if is not None and refuse_if():
            return False
        if skip_if_busy and _turn_in_flight(
            current, refuse_only_on_active_turn=refuse_only_on_active_turn
        ):
            return False
        # A completion injection commits a turn to this session BEFORE it
        # acquires the semaphore, so the check above cannot see one. A caller
        # that asks the counter itself still races this lock: acquiring it
        # suspends, and an injection beginning in that gap is invisible to
        # any read taken earlier. Asking again HERE is what makes the answer
        # atomic with the pop, which is why identity and the semaphore are
        # re-validated under this lock too. Opt-in, so a user-initiated reset
        # still wins over an injection. Fail closed and locally, so an
        # unreadable counter declines this reset rather than raising through
        # a sweep that has other candidates to visit.
        if skip_if_injecting:
            try:
                injecting = owner._has_pending_injection(key)
            except Exception:
                logger.debug(
                    "Injection probe failed for session %s; keeping it",
                    key,
                    exc_info=True,
                )
                injecting = True
            if injecting:
                return False
        # Recorded in the same lock hold as the pop and before it (``current`` is
        # what the pop removes: no await separates the two reads): from the pop
        # to the end of this method the live map does not name this session,
        # and every await below (the end record, the unlink, the child probes,
        # the provider shutdown) is where a teardown hangs. The scope keeps the
        # popped session readable through ``tearing_down`` for exactly the life
        # of this call -- the facade releases it when this method ends, however
        # it ends -- and tells the caller which session THIS reset popped: its
        # ``on_pop(session)`` hook, run here so a caller's read of the
        # session is atomic with the pop. One entry per teardown in flight
        # under the key, in pop order; no scope, no record.
        if scope is not None and current is not None:
            scope.note_pop(key, current)
        session = owner._sessions.pop(key, None)
        drop_sid = session is not None and (
            clear_conversation
            or (
                forget_unused_start
                and session.first_turn is self._deps.constants().first_turn_fresh
            )
        )
        # Snapshotted in the SAME lock hold as the pop, and only when the caller says
        # the conversation is ending: every await below is a window a cold start can
        # register a successor under this key in, and a selection made after one would
        # name the successor's runs. A recycle takes no snapshot at all -- its children
        # keep running and deliver into the resumed conversation.
        teardown_children = self._snapshot_parent_children(key) if ends_conversation else ()
        # Same lock hold, for the same reason: named before any await lets a
        # successor's runs register under this key.
        shared_children = (
            self._select_shared_children(key)
            if stop_shared_children and not ends_conversation and session is not None
            else ()
        )
        owner._advance_session_generation(key)
        owner._compact_cooldown_until.pop(key, None)
        owner._compact_timeout_backoff.pop(key, None)
        # ``clear_conversation`` means the conversation is being THROWN AWAY,
        # and the successor's replay is the one thing that can put it back.
        # Arming suppression here is what stops the reset that critical
        # context escalates to (``_reset_still_critical``, this flag's only
        # ``clear_conversation=True`` caller) from becoming a loop: the
        # successor cold-starts, ``build_session_replay`` re-injects the whole
        # conversation log as ONE prompt, a single prompt is not something
        # ``/compact`` can shrink, so the reading stays above
        # ``_POST_COMPACT_RESET_PCT`` and escalates again -- forever, since
        # the pop above also takes the cooldown that would have damped it.
        # A discard here is right for every OTHER reset (an idle expiry, a
        # provider switch, the watchdog): those keep the conversation, so
        # replaying it is the behaviour that preserves it. The manual
        # ``discard_conversation(replay=False)`` path already arms the flag
        # for exactly this reason; this branch is the one clear that forgot.
        # Gated on ``session is not None`` for the same reason the
        # ``clear_sid`` call below is: with nothing to clear there is no
        # conversation to throw away, so arming the flag would only make the
        # next cold start on an unrelated key amnesiac.
        if clear_conversation and session is not None:
            self._suppress_replay.add(key)
        else:
            self._suppress_replay.discard(key)
        owner._compact_pending_verdict.pop(key, None)
        self._origin_links.pop(key, None)
        # Same lock hold as the pop, so a successor that registers in any of
        # the awaits below already finds these entries parked and adopts them.
        rescued = (
            self._park_reset_queue(key, session)
            if session is not None and not ends_conversation
            else ()
        )
        if rescued and scope is not None:
            # The respawn below is created only after the teardown awaits, so the
            # scope stands in for it from this pop: a close during those awaits
            # marks it, and no successor starts for the closed chat.
            scope.fence_respawn(self.state, canonical_key(key))
        if session is not None:
            # Order matters: the holder is recorded BEFORE its waiters are
            # woken, so the successor a woken waiter creates is already
            # shielded from the holder's late release.
            self.retire_turn_permit(key, session)
            # Same event-loop tick as the pop, for the reason the clear_sid
            # call below documents: the awaits further down let a racing cold
            # start register a SUCCESSOR under this key, and recording the
            # end after them would consume the successor's start instead of
            # this session's. The pop and the sample happen before this call's
            # own suspension point, so that ordering still holds; only the
            # crumb unlink is deferred to a worker.
            # Append-only the session's log (flag-gated, fail-soft). Reset is
            # the teardown that ends a crew log's life, since the successor
            # cold-starts a new ACP session id. Written BEFORE the await
            # below: the emitter hands the entry to its own thread and
            # returns, so this adds no suspension point, while writing it
            # after would let a live turn's entries take a lower seq than the
            # teardown that already happened. Entries from turns that were
            # in flight still follow it -- see `on_session_closed` -- but the
            # teardown's own position stays where the decision was made.
            # Deferred, not module-scope: this module is reached from the gateway
            # boot path, and AUTOSDE's no-new-work-on-gateway-boot-path rule asks
            # for a flag-gated subsystem's IMPORT to be gated, not just its use.
            from kiro_crew.crew_log import emit as crew_log_emit

            crew_log_emit.on_session_closed(
                crew_log_emit.session_id_of(session.provider),
                END_REASON_RESET,
            )
            end_cancelled = await record_session_ended(key, end_reason=END_REASON_RESET)
    if drop_sid:
        # The registry lock, not an absence of suspension points, is what makes
        # this safe: the end record above awaits, but it awaits while this
        # coroutine still holds ``owner._lock`` -- the lock a racing cold start
        # must take to register and map a SUCCESSOR -- so no successor SID can
        # be published across that suspension. Releasing an ``asyncio.Lock``
        # wakes its waiter without yielding, so control reaches this line before
        # any of them runs, and this clear cannot erase a successor's pointer.
        owner._session_map.clear_sid(key)
    if shared_children:
        await self._stop_shared_children(key, shared_children)
    shutdown_error: BaseException | None = None
    if session:
        await asyncio.to_thread(self._deps.get_unlink_session_queue(), session)
        # Capture PID and child tree before shutdown clears them.
        client = getattr(session.provider, "_client", None)
        raw_pid = getattr(client, "_pid", None) if client else None
        if raw_pid is None:
            cc_proc = getattr(session.provider, "_proc", None)
            if cc_proc is not None and cc_proc.returncode is None:
                raw_pid = cc_proc.pid
        if raw_pid is None:
            cc_proc = getattr(session.provider, "_active_proc", None)
            if cc_proc is not None and cc_proc.returncode is None:
                raw_pid = cc_proc.pid
        pid = raw_pid if isinstance(raw_pid, int) else None
        raw_children = getattr(client, "_child_pids", None) if client else None
        child_pids: dict[Any, Any] = dict(raw_children) if isinstance(raw_children, dict) else {}
        capture_child_records, get_child_pids, kill_escaped_children = (
            self._deps.get_child_process_helpers()
        )

        if pid:
            # Snapshot descendants before shutdown; record capture retains
            # process start times so a recycled PID is never killed later.
            loop = asyncio.get_running_loop()
            fresh = await loop.run_in_executor(
                self._deps.get_subprocess_executor(),
                get_child_pids,
                pid,
            )
            new_pids = [candidate for candidate in fresh if candidate not in child_pids]
            if new_pids:
                child_pids.update(
                    await loop.run_in_executor(
                        self._deps.get_subprocess_executor(),
                        capture_child_records,
                        new_pids,
                    )
                )
        if pid and runtime_fabric_on() and is_shared_chat_runtime(session.provider):
            from kiro_crew.runtime_ownership import table

            # The last holder's reset ends its engine: closed, its release keeps no spare.
            if table().lease_keys_on_pid(pid) == {key}:
                table().close_to_joins(pid)
        try:
            await shutdown_retiring_unused(owner._session_map, key, session.provider)
        except BaseException as exc:  # noqa: BLE001 - re-raised below, after the cancel
            # DEFERRED rather than propagated, and re-raised at the end of the method.
            # The cancel that ends this parent's children lives past the bottom of this
            # block, so an exception leaving here skipped it and left children running
            # with no parent to report to -- the outcome this verb exists to prevent,
            # on the one path nobody exercises. A ``finally`` around the whole block
            # would say the same thing; deferring says it without re-indenting two
            # hundred lines of kill-and-sweep logic, which is its own risk.
            shutdown_error = exc
        platform_compat = self._deps.get_platform_compat()
        if pid:
            # A shared chat runtime (``chat_runtime_sharing`` preview) outlives
            # one session's shutdown by design: its co-tenants hold it and the
            # last to leave kills it. So a pid still held by anyone else is left
            # alone, and so are its children. Any other runtime is left alone only
            # for a TENANCY: a session-sharing sub-agent bound to or mid-turn on
            # it, which the gate just refused the shutdown's kill for. A lease
            # left on such a runtime does not spare it.
            shared_with_others = _pid_is_still_held(
                pid,
                holders=(
                    None
                    if is_shared_chat_runtime(session.provider)
                    else RUNTIME_TENANCY.claims_on_pid
                ),
                log_label=f"Reset {key}",
            )
            if shared_with_others:
                logger.info(
                    "Reset %s: PID %d is still held by another session or sub-agent; "
                    "leaving it and its children alone",
                    key,
                    pid,
                )
                if platform_compat.pid_exists(pid):
                    # Record the kill this reset owed, so when a subagent TENANCY
                    # is the last holder its release hands the process back for
                    # teardown instead of leaving it resident.
                    try:
                        RUNTIME_TENANCY.refuse_for_tenants(pid)
                    except Exception:
                        logger.debug(
                            "Reset %s: recording the tenancy reap debt for PID %d failed",
                            key,
                            pid,
                            exc_info=True,
                        )
            elif platform_compat.pid_exists(pid):
                logger.warning("Reset %s: PID %d survived shutdown, force-killing", key, pid)
                try:
                    await platform_compat.kill_process_tree_async(
                        pid,
                        platform_compat.SIGKILL,
                    )
                except (ProcessLookupError, OSError):
                    try:
                        await platform_compat.kill_pid_async(pid, platform_compat.SIGKILL)
                    except (ProcessLookupError, OSError):
                        pass
            if child_pids and not shared_with_others:
                try:
                    sweep_loop = asyncio.get_running_loop()
                    await sweep_loop.run_in_executor(
                        self._deps.get_subprocess_executor(),
                        kill_escaped_children,
                        child_pids,
                    )
                except Exception:
                    logger.exception("Reset %s: child sweep failed", key)
        logger.debug("Reset session: %s (pid=%s)", key, pid)
    # BEFORE the runtime release below, and outside the ``if session`` block above.
    #
    # Outside, because a live provider is not what makes this an ending: a RECYCLING
    # reset pops the session, so an ENDING reset that follows one arrives with
    # ``session is None`` while the children are still running -- the shape that
    # skipped the cancel in ``remove``. Gated on the INTENT rather than on the id set
    # being empty, because an empty set still reaches the durable-row sweep and a
    # recycle must not touch the store rows of a conversation that will resume.
    #
    # Before, because that is the order every other verb keeps and the helper's own
    # docstring requires: a child is stopped through its own teardown rather than by
    # having the runtime it is multiplexed onto pulled out from under a live turn.
    if ends_conversation:
        await self._cancel_parent_children(key, teardown_children, verb="reset")
    if session is not None and key in owner._subagent_runtimes:
        try:
            await owner.release_subagent_runtime(key)
        except Exception:
            logger.debug("Reset %s: subagent runtime cleanup failed", key, exc_info=True)
    if rescued and session is not None and scope is not None and scope.take_fence():
        # Closed during the teardown: ``remove`` left the follow-ups parked for the
        # key's next session, and ``destroy`` dropped them.
        logger.info("Reset %s: its chat closed during the teardown; no successor started", key)
    elif rescued and session is not None:
        # Nothing else starts a successor for a key whose turn just failed: the
        # next message might never come, and the end-of-turn drain of the failed
        # turn finds no live session. The respawn registers one, which adopts
        # the parked entries, and its release wakes their channels' drains.
        # It starts under the popped session's own identity: a later claim
        # takes a live session as-is, so a default-agent successor would run
        # every follow-up, and every message after them, as the wrong agent.
        task = asyncio.create_task(
            respawn_while_parked(
                owner,
                key,
                rescued,
                self._respawn_as,
                functools.partial(allocation_identity, owner, key, session),
            )
        )
        owner._background_tasks.add(task)
        task.add_done_callback(owner._background_tasks.discard)
        # ``_respawn_as`` runs inside this task, so it is the one a close marks.
        _track_respawn(self.state, key, task)
    if shutdown_error is not None:
        # The caller still sees what went wrong; it just sees it after this parent's
        # children have been dealt with rather than instead of that.
        raise shutdown_error
    if end_cancelled:
        # The cleanup the end record absorbed the cancel for has run. Raising it
        # now lets a timeout around this reset end its caller, which otherwise
        # runs on unbounded after the timeout already fired.
        raise asyncio.CancelledError
    return session is not None


def _park_reset_queue(
    self: SessionLifecycleService, key: str, session: _SessionEntry
) -> tuple[Any, ...]:
    """Park the popped *session*'s live queue entries for the key's successor.

    A recycling reset ends a process, not a conversation, and the queue holds
    follow-ups people sent while the turn ran: acknowledged messages nobody
    asked to drop. Entries a mid-turn cancel marked in ``cancelled`` stay on
    the popped queue, so the teardown's unlink removes their files as before.
    Parking is bounded (``PARKED_QUEUE_MAX``); what does not fit is dropped,
    counted and logged by ``_park_queue``. Returns the entries handed to it.
    """
    cancelled = session.cancelled
    kept = tuple(entry for entry in session.queue if entry[0] not in cancelled)
    if not kept:
        return ()
    wanted = {id(entry) for entry in kept}
    remaining = [entry for entry in session.queue if id(entry) not in wanted]
    session.queue.clear()
    session.queue.extend(remaining)
    _park_queue(self._owner, key, kept)
    return kept


def _release_turn_ceiling(self: SessionLifecycleService, folded: str, requested: str) -> None:
    """Forget a channel conversation's turn-ceiling latch, beside the other
    per-key state a reset verb forgets.

    A channel conversation that reached its turn ceiling is latched under its
    key, and the key survives every one of these verbs -- channel linkage is
    retained by design. The refusal text tells the user to reset the
    conversation, so each verb the product calls a reset has to be what
    clears it: otherwise the only thing that releases a latched conversation
    is a gateway restart and the notice names a remedy that does nothing.
    Slack's ``!agent default`` answers "Reset to default agent" and reaches
    ``remove``, so a reset on one verb and not another is the same trap with a
    different spelling.

    BOTH spellings, because the ceiling counts under the key the CHANNEL holds
    while ``_fold_key`` resolves an alias onto the live key, so the two can
    differ and clearing only the folded one would leave the latch standing
    under the channel's own spelling.
    """
    ceiling = turn_ceiling.shared_ceiling()
    ceiling.reset(folded)
    if requested != folded:
        ceiling.reset(requested)


async def remove(
    self: SessionLifecycleService, key: str, *, forget_unused_start: bool = False
) -> None:
    """Shut down a session while preserving its session-map entry.

    ``forget_unused_start=True`` drops the resume sid of a popped session no turn ever
    prompted, decided in the pop's lock hold, exactly as ``reset`` does.
    """
    owner = self._owner
    requested_key = key
    key = owner._fold_key(key)
    async with owner._lock:
        ending_for = self.state.successor_endings.get(asyncio.current_task())
        if ending_for is not None and owner._sessions.get(key) is not ending_for:
            # A closed respawn's ending whose successor already left the key.
            return
        session = owner._sessions.pop(key, None)
        drop_sid = (
            forget_unused_start
            and session is not None
            and session.first_turn is self._deps.constants().first_turn_fresh
        )
        # Snapshot the runs this key owns in the SAME lock hold as the pop: every
        # await below is a window a cold start can register a successor under
        # this key in, and a selection made after one would name the
        # successor's runs. The cancel itself happens after the teardown.
        teardown_children = self._snapshot_parent_children(key)
        owner._advance_session_generation(key)
        owner._compact_cooldown_until.pop(key, None)
        owner._compact_timeout_backoff.pop(key, None)
        self._suppress_replay.discard(key)
        owner._compact_pending_verdict.pop(key, None)
        self._origin_links.pop(key, None)
        self.state.stop_requests.pop(canonical_key(key), None)
        self._discard_replay_gap(key)
        # A successor a reset or a hard Stop is still starting for the key is not
        # wanted any more: it starts nothing, or ends what it registers.
        for task in self.state.respawns.get(canonical_key(key), ()):
            self.state.closed_respawns.setdefault(task, False)
        if session is not None and asyncio.current_task() in self.state.closed_respawns:
            # A closed respawn ending what it registered: its queue (what the
            # registration adopted, and anything sent since) waits for the key's
            # next session, decided with this verb's pop so no enqueue slips past.
            self._park_reset_queue(key, session)
        # ``orphaned_holders`` is deliberately kept: a holder an earlier reset
        # recorded still owes its late release, and dropping the record would
        # let that release unlock the next session registered under the key.
        self._release_turn_ceiling(key, requested_key)
        if session is not None:
            # Before the await below, in the same lock hold as the pop: see reset.
            self.retire_turn_permit(key, session)
            # Same tick as the pop: see reset for why recording after the
            # teardown awaits would consume a successor's start.
            await record_session_ended(key, end_reason=END_REASON_REMOVED)
    if drop_sid:
        # Before the first await past the lock, for the reason ``reset`` gives.
        owner._session_map.clear_sid(key)
    # OUTSIDE the ``if session`` guard, because a live provider is not what makes this
    # a parent end. A reset pops the session and keeps the conversation, so the tab
    # close that follows arrives with ``session is None`` while the children are still
    # running -- and this is the call that ends them. Guarding on the provider skipped
    # exactly the sequence the two verbs make ordinary. It is a no-op when the snapshot
    # is empty, which is what a key this gateway never held produces.
    await self._cancel_parent_children(key, teardown_children, verb="remove")
    if session:
        await asyncio.to_thread(self._deps.get_unlink_session_queue(), session)
        await shutdown_retiring_unused(owner._session_map, key, session.provider)
        # INSIDE the guard, unlike the cancel above, and the asymmetry is this verb's
        # own contract: ``remove`` on a key it never held must touch nothing
        # (`test_missing_key_teardown_persistence_matrix[remove]` pins zero
        # `clear_sid`, zero `delete`, zero release). ``destroy`` and
        # ``discard_conversation`` release unconditionally because they answer a
        # different question -- they are told to forget the key, whether or not a
        # process is behind it. Cancelling children is safe unconditionally because
        # the snapshot answers empty for an unheld key; releasing is not, because it
        # is the observable that contract names.
        await owner.release_subagent_runtime(key)
        self._deps.logger.info("Removed session (map preserved): %s", key)


async def remove_if_unclaimed(self: SessionLifecycleService, key: str) -> bool:
    """Remove a speculative session only while its first turn is unclaimed
    and it owes no sub-agent work.

    A free semaphore proves only that the parent's own turn is over: children
    it spawned keep running on its runtime, and a finished child still owes
    the parent its report. The decision follows the identity sweep's
    spare-children shape. A tentative teardown fence opens under the lock,
    the off-loop read asks the manager's single pending-work signal
    (``has_pending_work_for_async``) plus the fence-aware store read, and the
    commit re-asks the in-memory half under the lock before promoting the
    fence. A report still running for a child whose task is gone
    (``has_unfinished_report_for``) is asked at both points, because the
    pending-work signal stops seeing a run once its task ends. Any child, an
    unfinished report, a failed read, or a pending injection keeps the parent.
    So does a key the installed idle hold names (``set_idle_hold``): the
    dashboard's launch route starts a Kiro Workflows run on a chat's session
    without claiming it, so a session a run is working in can still be a
    pre-warm here.

    A removed session still holding its fresh first-turn observation drops its
    resume sid as ``reset(forget_unused_start=True)`` does: its native session holds
    no turn, so restoring it would run the first message as a resume without the
    agent prompt. A resumed prefetch keeps its pointer.
    """
    owner = self._owner
    constants = self._deps.constants()
    requested_key = key
    key = owner._fold_key(key)
    handler = self._child_teardown
    drop_sid = False
    async with owner._lock:
        session = owner._sessions.get(key)
        if (
            session is None
            or session.first_turn is constants.first_turn_nothing_armed
            or session.semaphore.locked()
            or key in owner._idle_held_keys()
        ):
            return False
        fence = self._open_teardown_fence(key)
    committed = False
    try:
        if handler is not None:
            try:
                if await self._parent_owes_child_work(key):
                    return False
            except Exception:
                self._deps.logger.warning(
                    "Unclaimed removal: reading the sub-agents of %s failed; keeping it",
                    key,
                    exc_info=True,
                )
                return False
        async with owner._lock:
            if (
                owner._sessions.get(key) is not session
                or session.first_turn is constants.first_turn_nothing_armed
                or session.semaphore.locked()
                or owner._has_pending_injection(key)
                or key in owner._idle_held_keys()
            ):
                return False
            if handler is not None:
                if self._parent_owes_child_work_now(key):
                    return False
                if fence is not None and not handler.commit_identity_sweep_retire(key, fence):
                    return False
            committed = True
            del owner._sessions[key]
            drop_sid = session.first_turn is constants.first_turn_fresh
            # Select the runs this key owns in the SAME lock hold as the pop: every
            # await below is a window a cold start can register a successor under
            # this key in, and a selection made after one would name the
            # successor's runs. The cancel itself happens after the teardown. A
            # promoted fence is already the committed one, so only the selection
            # half runs; re-opening it would drop the admissions it carries.
            if handler is not None and fence is not None:
                teardown_children = tuple(handler.snapshot_teardown_children_only(key))
            else:
                teardown_children = self._snapshot_parent_children(key)
            owner._advance_session_generation(key)
            owner._compact_cooldown_until.pop(key, None)
            owner._compact_timeout_backoff.pop(key, None)
            self._suppress_replay.discard(key)
            owner._compact_pending_verdict.pop(key, None)
            self._origin_links.pop(key, None)
            self.state.stop_requests.pop(canonical_key(key), None)
            self._discard_replay_gap(key)
            # ``orphaned_holders`` is kept, as in ``remove``. The popped permit is
            # idle (checked above), so there is no holder to record or waiter to wake.
            self._release_turn_ceiling(key, requested_key)
            # Same tick as the removal: see reset.
            await record_session_ended(key, end_reason=END_REASON_UNCLAIMED)
    finally:
        # A kept parent (or a cancellation mid-read) runs no cancel sweep, so its
        # tentative fence has no consumer; a commit promoted it instead.
        if not committed and handler is not None and fence is not None:
            handler.release_teardown_fence(key, fence)
    if drop_sid:
        # Before any await, for the reason ``reset``'s clear gives: no successor can
        # have mapped a sid for the key since the lock was released.
        owner._session_map.clear_sid(key)
    await asyncio.to_thread(self._deps.get_unlink_session_queue(), session)
    try:
        await shutdown_retiring_unused(owner._session_map, key, session.provider)
    finally:
        # See ``destroy``: the entry is already gone, so a shutdown that raises must
        # not carry the exception past the cancel and leave orphaned children behind.
        await self._cancel_parent_children(key, teardown_children, verb="remove_if_unclaimed")
        await owner.release_subagent_runtime(key)
    self._deps.logger.info(
        "Removed unclaimed speculative session (map preserved): %s",
        key,
    )
    return True


async def destroy(
    self: SessionLifecycleService,
    key: str,
    *,
    should_destroy: Callable[[], bool] | None = None,
    expect_generation: object = _ANY_SESSION,
    skip_if_busy: bool = False,
    preserve_autocompact_override: bool = False,
) -> bool:
    """Destroy *key* only while every synchronous under-lock guard allows it."""
    owner = self._owner
    constants = self._deps.constants()
    requested_key = key
    async with owner._lock:
        key = owner._fold_key(key)
        if expect_generation is not _ANY_SESSION and owner._has_allocation_reservation(key):
            return False
        current = owner._sessions.get(key)
        if (
            expect_generation is not _ANY_SESSION
            and owner.session_generation(key) != expect_generation
        ):
            return False
        if skip_if_busy and current is not None and current.semaphore.locked():
            return False
        if should_destroy is not None:
            try:
                allowed = should_destroy()
            except Exception:
                self._deps.logger.warning(
                    "Conditional session destroy guard failed for %s; skipping",
                    key,
                    exc_info=True,
                )
                return False
            if not allowed:
                return False
        session = owner._sessions.pop(key, None)
        # Snapshot the runs this key owns in the SAME lock hold as the pop: every
        # await below is a window a cold start can register a successor under
        # this key in, and a selection made after one would name the
        # successor's runs. The cancel itself happens after the teardown.
        teardown_children = self._snapshot_parent_children(key)
        # What a recycling reset or a forced Stop parked for the key's successor
        # is this conversation's queue in transit, and a destroy drops the queue:
        # left parked, the reset's respawn or the key's next session answers it.
        parked = take_parked_queue(key)
        if parked:
            # Their staged files, as the unlink below removes the popped queue's own.
            owner.clear_queue(key, only=parked)
        owner._advance_session_generation(key)
        owner._compact_cooldown_until.pop(key, None)
        owner._compact_timeout_backoff.pop(key, None)
        self._suppress_replay.discard(key)
        owner._compact_pending_verdict.pop(key, None)
        self.state.stop_requests.pop(canonical_key(key), None)
        self._discard_replay_gap(key)
        # The key's next session is another conversation: it is told no background-job
        # result this one left unread.
        background_tasks.STORE.conversation_over(canonical_key(key))
        # As in ``remove``, and one already closed by a ``remove`` now destroys.
        for task in self.state.respawns.get(canonical_key(key), ()):
            self.state.closed_respawns[task] = True
        if session is not None and asyncio.current_task() in self.state.closed_respawns:
            # As in ``remove``. The deleted conversation's own entries went with
            # the first destroy, so what is left was sent to the key since.
            self._park_reset_queue(key, session)
        # ``orphaned_holders`` is kept, as in ``remove``.
        self._release_turn_ceiling(key, requested_key)
        if session is not None:
            # Same lock hold as the pop, before any await: see reset.
            self.retire_turn_permit(key, session)
        # Ordinary permanent destroy starts a new conversation on reuse and
        # therefore clears the old threshold. History deletion can race a
        # same-key transcript claim in another process, so its explicit
        # conditional mode preserves this independently owned sidecar.
        if not preserve_autocompact_override:
            owner.set_autocompact_pct(key, None)
        # _origin_links deliberately survives destroy; existing callers
        # rely on the historical asymmetry with reset/remove.
        # The map delete is the destructive persistence linearization point.
        # It must run before record_session_ended can suspend: dashboard slot
        # publication does not take this registry lock and could otherwise
        # adopt the predecessor's still-visible binding during that await.
        owner._session_map.delete(
            key,
            reason=constants.unbind_reason_session_destroyed,
        )
        if session is not None:
            # Append-only the session's log (flag-gated, fail-soft). Destroy is a
            # teardown and has to record itself, for the same reason the reset
            # route above does -- and for one more: without this entry the
            # unit is never collected by EITHER half of retention. The emitter
            # holds this session's cached handle, and the write lease that
            # handle carries, so a removal claiming the lease `sole` answers
            # `owned`; the sweep is blocked from the other side, because a unit
            # whose newest lifecycle entry is not a close reads as OPEN
            # whatever its age. One missing entry, both paths defeated.
            #
            # The REASON asserts how far the teardown got, and retention treats
            # only `destroyed` as authorization to delete the unit's history.
            # That word means the ACP id is globally revoked, so it is claimed
            # only after checking that no OTHER key still maps to this sid: the
            # map delete above removes exactly ONE key, and a second key
            # pointing at the same sid still resolves it, which keeps the
            # conversation resumable and its log needed. Two keys on one sid is
            # a state the system itself produces -- importing a transferred
            # session twice allocates a new slot key each time and deliberately
            # leaves the source intact (see dashboard/session_transfer.py) --
            # so this is not only an adversarial shape and the other holder must
            # not be revoked to make this record tidy.
            #
            # Reading the map to WITHHOLD the claim is safe in a way that
            # reading it to grant one is not: a forged or emptied map can only
            # make this assert less than the truth, never more, and the sweep
            # itself still reads nothing but the ledger.
            #
            # Placed here, before the await below, for the reason the reset
            # site documents: the emitter hands the entry to its own thread and
            # returns, so this adds no suspension point, while writing it after
            # the await would let a live turn's entries take a lower seq than
            # the teardown that already happened. Entries from turns that were
            # in flight still follow it by design -- see `on_session_closed`.
            #
            # It cannot start a crew log for a session that has none: `_handle`
            # never creates one, so a close for an unopened session writes
            # nothing rather than leaving a header behind for a conversation
            # that is being destroyed.
            #
            # Deferred, not module-scope: this module is reached from the
            # gateway boot path, and AUTOSDE's no-new-work-on-gateway-boot-path
            # rule asks for a flag-gated subsystem's IMPORT to be gated too.
            from kiro_crew.crew_log import emit as crew_log_emit

            crew_log_sid = crew_log_emit.session_id_of(session.provider)
            retained_key: str | None = None
            if crew_log_sid:
                try:
                    retained_key = owner._session_map.find_key_by_sid(crew_log_sid)
                except Exception:
                    # An unreadable map is not evidence that the id is revoked.
                    retained_key = _SID_RETENTION_UNKNOWN
            if retained_key is not None:
                self._deps.logger.info(
                    "Session destroy: %s still maps to session id of %s; recording a "
                    "non-terminal teardown so its crew log is retained",
                    retained_key,
                    key,
                )
            crew_log_emit.on_session_closed(
                crew_log_sid,
                END_REASON_DESTROYED if retained_key is None else _END_REASON_SID_RETAINED,
            )
            # Still under the same lock as the pop; a manager successor cannot
            # register until its predecessor's end record is sampled.
            await record_session_ended(key, end_reason=END_REASON_DESTROYED)
    try:
        if session:
            await asyncio.to_thread(self._deps.get_unlink_session_queue(), session)
            await shutdown_retiring_unused(owner._session_map, key, session.provider)
    finally:
        # In the FINALLY, because the parent has already been removed by the time the
        # provider is asked to stop. A shutdown that raises must not carry the
        # exception past both of these: that leaves children running with no parent to
        # report to and the runtime they share still held -- the one outcome this verb
        # exists to prevent, reached by the one path nobody exercises. Cancel first,
        # then release: a child is stopped through its own teardown rather than by
        # having the runtime pulled out from under a live turn.
        await self._cancel_parent_children(key, teardown_children, verb="destroy")
        await owner.release_subagent_runtime(key)
        self._deps.logger.info("Destroyed session (map deleted): %s", key)
    return True


async def destroy_if(
    self: SessionLifecycleService,
    key: str,
    expected_generation: int,
    should_destroy: Callable[[], bool],
    *,
    preserve_autocompact_override: bool = False,
) -> bool:
    """Destroy the captured idle generation if its slot guard stays true."""
    return await self.destroy(
        key,
        should_destroy=should_destroy,
        expect_generation=expected_generation,
        skip_if_busy=True,
        preserve_autocompact_override=preserve_autocompact_override,
    )


async def discard_conversation(
    self: SessionLifecycleService,
    key: str,
    *,
    replay: bool = True,
    skip_if_busy: bool = False,
    refuse_only_on_active_turn: bool = False,
    refuse_if: Callable[[], bool] | None = None,
    teardown_reason: str = "",
    confirm_teardown: bool = False,
    unconfirmed_handle_out: list | None = None,
    on_discarded: Callable[[], None] | None = None,
) -> bool:
    """Drop only the native conversation while preserving channel linkage.

    Returns whether a session was actually torn down. ``False`` means
    ``skip_if_busy`` made it a no-op; nothing was changed, including the
    replay flag and the session map.  When ``confirm_teardown=True``,
    ``False`` is also returned when the session was popped and shutdown was
    called but the shared-KAS ``session/close`` did not get a confirmation
    from the host (timed out or refused): the local record is gone, but the
    session may still be resident.  Other callers should leave
    ``confirm_teardown`` at its default ``False``: for them an unconfirmed
    close is equivalent to a confirmed one (best-effort semantics).

    ``teardown_reason`` is appended to the verb the stopped sub-agents' records
    name ("parent conversation ended (discard_conversation: <reason>)"), so a
    caller that tried to keep them first can say why it could not.

    ``skip_if_busy`` refuses the teardown when the session has a turn in
    flight, and is enforced HERE, atomically with the pop, for the same
    reason :meth:`reset` enforces its own: a caller that probes busy-ness
    first and calls this second leaves a window between the two in which a
    turn can be admitted — a channel message acquiring the session's
    semaphore, say — and the teardown then removes the provider from under a
    reply that has started. The probe is the SEMAPHORE rather than
    ``provider.has_active_turn()``, which is deliberately stricter: a turn
    that holds the semaphore but has not yet put a prompt in flight is
    invisible to ``has_active_turn`` and is exactly the case a caller-side
    pre-check cannot close.

    ``refuse_if`` extends that same contract to busy-ness this layer cannot
    see. ``skip_if_busy`` reads the session; a caller whose own idea of busy
    lives elsewhere — a dashboard slot holding an admission reservation that
    has not yet reached a semaphore — has nothing here to read it from, and a
    pre-call check of its own leaves the window above: acquiring
    ``owner._lock`` can wait arbitrarily long, because another key's teardown
    holds it across ``record_session_ended``. So the predicate is evaluated
    HERE, in the same lock hold as the busy check and the pop, and a true
    answer refuses exactly as ``skip_if_busy`` does, changing nothing. It
    must be synchronous: an await inside the lock hold would reopen the very
    window it closes.

    The sid clear runs in the SAME event-loop tick as the pop, with no await
    between them, so a cold start racing this teardown cannot have mapped a
    replacement sid for the key by the time it runs — the clear can never
    erase a successor's pointer. Clearing it after the shutdown awaits would
    do exactly that, since the shutdown is the window a concurrent channel
    turn needs to create and map a new session under the same key.
    """
    owner = self._owner
    requested_key = key
    key = owner._fold_key(key)
    async with owner._lock:
        if refuse_if is not None and refuse_if():
            return False
        current = owner._sessions.get(key)
        if skip_if_busy and _turn_in_flight(
            current, refuse_only_on_active_turn=refuse_only_on_active_turn
        ):
            return False
        session = owner._sessions.pop(key, None)
        # Snapshot the runs this key owns in the SAME lock hold as the pop: every
        # await below is a window a cold start can register a successor under
        # this key in, and a selection made after one would name the
        # successor's runs. The cancel itself happens after the teardown.
        teardown_children = self._snapshot_parent_children(key)
        owner._advance_session_generation(key)
        owner._compact_cooldown_until.pop(key, None)
        owner._compact_timeout_backoff.pop(key, None)
        owner._compact_pending_verdict.pop(key, None)
        self._release_turn_ceiling(key, requested_key)
        # Store replay suppression atomically with the pop. Origin-link
        # state intentionally survives this operation.
        if replay:
            self._suppress_replay.discard(key)
        else:
            self._suppress_replay.add(key)
            # As in ``destroy``: the fresh conversation is told none of the old one's results.
            background_tasks.STORE.conversation_over(canonical_key(key))
        if on_discarded is not None:
            # Synchronous and in the pop's lock hold: what it records lands before
            # a successor can register under this key.
            try:
                on_discarded()
            except Exception:
                self._deps.logger.warning("on_discarded failed for %s", key, exc_info=True)
        if session is not None:
            # Before the await below, in the same lock hold as the pop: see reset.
            self.retire_turn_permit(key, session)
            # Same lock hold as the pop, exactly like the clear_sid below.
            await record_session_ended(key, end_reason=END_REASON_DISCARDED)
    # The registry lock, not an absence of suspension points, is what keeps a
    # cold start racing this teardown from registering a replacement sid for the
    # key in between, so this clear cannot erase a SUCCESSOR's pointer. The end
    # record above awaits, but it does so while ``owner._lock`` is still held --
    # the lock that cold start must take to register and map a successor -- and
    # releasing an ``asyncio.Lock`` wakes its waiter without yielding, so control
    # reaches this line before any of them runs.
    # Deferring it past the shutdown awaits below is exactly that bug: the
    # provider shutdown is slow, a concurrent channel turn creates and maps a
    # new session under the same key while it runs, and a clear in the
    # ``finally`` then wipes the new session's sid. Mirrors ``reset``'s
    # ``clear_conversation``, which clears in this same position for this
    # same reason. Outside the lock rather than inside it because
    # ``clear_sid`` persists to disk, and the lock must not span blocking IO.
    owner._session_map.clear_sid(key)
    if not replay:
        # A reset that replays nothing also forgets an idle context-cap trim's owed
        # seed, whose on-disk copy would otherwise outlive the in-memory
        # suppression across a restart and replay the transcript tail.
        from kiro_crew.session_map import CONTEXT_CAP_SEED_FLAG

        owner._session_map.set_flag(key, CONTEXT_CAP_SEED_FLAG, False)
    try:
        if session:
            await asyncio.to_thread(self._deps.get_unlink_session_queue(), session)
            await shutdown_retiring_unused(owner._session_map, key, session.provider)
            if getattr(session.provider, "_kas_shutdown_unconfirmed", False):
                rt = getattr(session.provider, "_kas_unconfirmed_runtime", None)
                sid = getattr(session.provider, "_kas_unconfirmed_session_id", None)
                # Always fire any registered hook so callers that need to persist the
                # handle (e.g. bot_chat_app_tools' reset/fresh-start path) are notified
                # even when confirm_teardown is False.
                if rt is not None and sid is not None:
                    # Only call note_unconfirmed_close when this session key is
                    # recorded as having a mounted app server.  Calling it for
                    # every discarded session would register close-retry timers
                    # (30-480 s backoff) for sessions that never mounted any app
                    # server, which is wasteful and an undeclared side-effect of
                    # discard_conversation.
                    try:
                        from kiro_crew.bot_chat_app_tools import (
                            _MOUNTED_SESSION_KEYS,
                            note_unconfirmed_close,
                        )

                        if key in _MOUNTED_SESSION_KEYS.values():
                            note_unconfirmed_close(key, rt, sid)
                    except Exception:  # noqa: BLE001
                        logging.getLogger(__name__).warning(
                            "discard_conversation: note_unconfirmed_close failed for %s",
                            key,
                            exc_info=True,
                        )
                if confirm_teardown:
                    # The KAS session/close was not confirmed: the session may still be
                    # resident on the shared engine.  Return False so security-critical
                    # callers (bot app stop) can treat this as a stop failure.
                    if unconfirmed_handle_out is not None and rt is not None and sid is not None:
                        unconfirmed_handle_out.append((rt, sid))
                    return False
    finally:
        # See ``destroy``: in the finally because a shutdown that raises must not
        # carry the exception past the cancel, and cancel before release.
        await self._cancel_parent_children(
            key, teardown_children, verb="discard_conversation", reason=teardown_reason
        )
        await owner.release_subagent_runtime(key)
        self._deps.logger.info(
            "Discarded native conversation (sid cleared, map entry kept): %s",
            key,
        )
    return True


#: :func:`swap_conversation` answers.
SWAP_SWAPPED = "swapped"
SWAP_BUSY = "busy"
SWAP_UNAVAILABLE = "unavailable"


async def swap_conversation(self: SessionLifecycleService, key: str) -> str:
    """Start a fresh native conversation for *key* on the process it already runs.

    The in-place sibling of :func:`discard_conversation` for a caller that replaces
    the conversation under the SAME key (the dashboard rewind behind Edit & Resend).
    The session stays registered and its process stays up, so the sub-agent runs
    that share that process keep running, and every run of the key keeps reporting
    to the key, which is now the fresh conversation. Nothing is cancelled.

    Answers ``SWAP_SWAPPED``; ``SWAP_BUSY`` when a turn holds the session, changing
    nothing (``discard_conversation(skip_if_busy=True)``'s refusal); or
    ``SWAP_UNAVAILABLE`` when no live session can swap
    (``LLMProvider.swaps_conversation_in_place``: another backend, a remote
    workspace) or the provider's ``new_conversation`` raised, as it does for a dead
    process. That call
    opens the fresh session BEFORE it closes the old one, so a raise leaves the old
    conversation in place, and the caller then takes ``discard_conversation``.

    The session's semaphore is held across the swap, so no turn can prompt the
    handle being replaced. The bookkeeping a discard and the successor's cold start
    would have done is done here: the session generation advances, the per-key
    compaction and turn-ceiling state is forgotten, replay is not suppressed, the
    first turn is armed FRESH (so it replays this slot's history like a cold start
    would), and the mapped sid moves to the fresh session, the old one stashed as
    ``discarded_sid``.
    """
    owner = self._owner
    requested_key = key
    key = owner._fold_key(key)
    async with owner._lock:
        session = owner._sessions.get(key)
        if session is None or not getattr(session.provider, "swaps_conversation_in_place", False):
            return SWAP_UNAVAILABLE
        if _turn_in_flight(session):
            return SWAP_BUSY
        # Free (``_turn_in_flight`` read it unlocked), so this returns without
        # suspending, in the same lock hold as the check.
        await session.semaphore.acquire()
    try:
        # A session the account check flagged runs as the old account: it must not
        # gain a fresh conversation, and the discard's cold start replaces it.
        if session.retire_on_identity_change:
            return SWAP_UNAVAILABLE
        try:
            await session.provider.new_conversation()
        except Exception:
            self._deps.logger.warning(
                "Could not start a fresh conversation on %s's live process", key, exc_info=True
            )
            return SWAP_UNAVAILABLE
        new_sid = getattr(session.provider, "session_id", "") or ""
        async with owner._lock:
            still_live = owner._sessions.get(key) is session
            if still_live:
                owner._advance_session_generation(key)
                owner._compact_cooldown_until.pop(key, None)
                owner._compact_timeout_backoff.pop(key, None)
                owner._compact_pending_verdict.pop(key, None)
                self._release_turn_ceiling(key, requested_key)
                self._suppress_replay.discard(key)
                session.first_turn = self._deps.constants().first_turn_fresh
        # Outside the lock, as ``discard_conversation``'s clear is: the map persists.
        # Re-pointed only where a sid was mapped, as the cold start would map it.
        if still_live and owner._session_map.clear_sid(key) and new_sid:
            # ``provider=""`` keeps the entry's recorded provider: the process is the same.
            owner._session_map.set(
                key,
                new_sid,
                provider="",
                kas_memory=getattr(session.provider, "kas_memory_mode", ""),
            )
    finally:
        session.semaphore.release()
    self._deps.logger.info("Swapped native conversation on the live process: %s", key)
    return SWAP_SWAPPED
