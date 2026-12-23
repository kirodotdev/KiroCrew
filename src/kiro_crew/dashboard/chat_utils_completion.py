"""Describing the end of a turn: the chunk generation stamped on every stream frame, the
attached sub-agent probes and synthesis verdict a turn's end consults, whether background
work will wake the session again, and ``chat_done_payload``.

Served through :mod:`kiro_crew.dashboard.chat_utils`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from kiro_crew import crew_pause
from kiro_crew.dashboard.chat_utils_injected_rows import (
    SUBAGENT_DELIVERY_KINDS,
    signout_hold_active,
    teardown_hold_active,
)
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger("kiro_crew.dashboard.chat_utils")


#: The generation every chat_chunk of this process carries (see chunk_generation).
_CHUNK_GENERATION: str = uuid.uuid4().hex[:8]

#: The wall clock a loop's ``next_due_ts`` is read against; tests freeze it here.
_wall_clock = time.time


def chunk_generation() -> str:
    """The ``gen`` stamped on every chat_chunk frame and window row this process
    emits: one random value per gateway process.

    Chunk ``seq`` numbers are a per-slot counter that continues across turns,
    so a client's replay floor -- the newest seq its transcript holds -- orders
    every later chunk above it. The counter lives in memory and restarts with
    the gateway, so a floor from before a restart could sit above the new
    process's early seqs; the client compares ``gen`` first and replaces its
    floor when the generation changes, instead of dropping those chunks as
    replays. Not a secret and not an identity: it only says "same process".
    """
    return _CHUNK_GENERATION


def subagents_attached(
    state: DashboardState, slot: _ChatSlot | None, session_key: str, operation: str
) -> bool:
    """Whether sub-agent children are attached to *session_key*.

    True means an action that tears the session down, or dispatches into it,
    would discard a child's work. Every such caller shares THIS predicate: a
    second copy is how the probes diverge, and both callers must fail toward
    keeping a child's work.

    *slot* may be ``None`` when no tab displays the session: the in-flight
    delivery probe then reads as 0 (``getattr`` on ``None`` returns its
    default) and the two registry probes still decide.

    Three probes, none optional:

    * ``running_agents_for`` on the true session key. QUEUED children count too:
      a spawn that hit the concurrency/stagger gate is deliberately absent from
      ``_agents`` (see ``SubagentInfo.queued``), yet it WILL start on its own.
    * IN-FLIGHT RESULT DELIVERY: the last child can finish — emptying both
      probes — while its ``[Subagent completion event]`` injection is still
      landing, and that injection needs both the transcript order and the
      session it reports to.
    * Fail closed on a None running-probe: that is the probe FAILING, not a slot
      with no children, and mistaking the two is exactly the hazard this guard
      exists to prevent.

    The queued probe fails closed in TWO layers, because a raise is not how the
    common failure arrives: an unreadable task store is absorbed one layer down
    and answers ``taskq_bridge.UNKNOWN_PENDING`` rather than 0, so the ``except``
    below is what covers a probe that raises for any OTHER reason — a registry
    double without the count, an attribute gone. Neither layer may answer 0 for a
    queue nobody could read.

    A state with no ``subagents`` registry answers False — there is no runtime
    for a child to be attached to.

    The ``slot_subagents_running`` 409 names what each probe found
    (``chat_api.slot_guards._subagents_attached_detail``), so a probe added here
    needs a field there too.

    SYNCHRONOUS variant, for a caller with no event loop under it. The queued
    probe counts rows that live only in the task store, so it takes the SQLite
    connection: a caller ON the gateway loop takes
    :func:`subagents_attached_async` instead.
    """
    subs = getattr(state, "subagents", None)
    if subs is None:
        return False
    running = subs.running_agents_for(session_key)
    queued = 0
    if running is not None:
        try:
            queued = subs._queued_depth(session_key)
        except Exception:
            # An unreadable queue is unknown children, not zero children.
            logger.debug("%s: queued-depth probe failed", operation, exc_info=True)
            queued = 1
    return _attached_verdict(running, queued, slot)


async def subagents_attached_async(
    state: DashboardState, slot: _ChatSlot | None, session_key: str, operation: str
) -> bool:
    """:func:`subagents_attached` for a caller on the event loop.

    The same three probes with the same fail-closed rules; only WHERE the
    queued half runs differs. ``_queued_depth`` counts this parent's rows that
    live only in the store, so it takes the connection — and the store's writer
    thread holds that connection's lock across ``BEGIN IMMEDIATE``'s busy wait,
    so taking it here would stall every session's turn and the watchdog
    heartbeat behind one teardown probe. ``queued_count_for_async`` is the same
    count with the read on the writer thread.

    A manager double without the async sibling is asked synchronously — it
    models the pre-queue manager and has no store to block on — which is the
    probe ``slack.gateway._subagent_queued_count`` and
    ``handlers.messaging._spawn_on_loop`` already make.
    """
    subs = getattr(state, "subagents", None)
    if subs is None:
        return False
    running = subs.running_agents_for(session_key)
    if _attached_verdict(running, 0, slot):
        # Running, unknown, or still delivering: attached whatever the store
        # says, so the store read is not taken.
        return True
    try:
        queued = await _queued_depth_off_loop(subs, session_key)
    except Exception:
        # An unreadable queue is unknown children, not zero children.
        logger.debug("%s: queued-depth probe failed", operation, exc_info=True)
        queued = 1
    return _attached_verdict(running, queued, slot)


#: :func:`synthesis_fire_verdict` answers.
SYNTHESIS_CLEAR = "clear"
SYNTHESIS_HELD = "held"
SYNTHESIS_UNKNOWN = "unknown"


async def synthesis_fire_verdict(state: DashboardState, slot: _ChatSlot) -> str:
    """Whether the post-fan-out synthesis may fire for *slot* now.

    The ONE place the synthesis decision reads the task store (the arm in the
    gateway's completion path is in-memory only). The registry terms read the
    slot's real session key (:func:`effective_session_key`, which a channel- or
    cron-born tab does not spell ``dashboard:<slot>``):

    * a result waiting in the slot's own queue: a sign-in hold keeps the queue
      while still allowing a successor, and synthesis would then claim a
      result was processed before its turn ran;
    * a RUNNING child, or a result still being delivered to the slot;
    * the in-memory pending work ``has_pending_work_for`` adds: a spawn in the
      dispatch window, a run whose report still waits on its teardown, a live
      follow-up watcher;
    * a QUEUED child that lives only in the store: gate-deferred, waiting for a
      slot, or claimed and not registered.

    ``SYNTHESIS_UNKNOWN`` is a store nobody could read (or a probe that
    failed), told apart from children that are really waiting, because only
    the first can resolve without a further completion to re-trigger the
    check (the caller re-checks on a timer).
    """
    subs = getattr(state, "subagents", None)
    if subs is None:
        return SYNTHESIS_HELD
    if _slot_holds_delivery(slot):
        return SYNTHESIS_HELD
    key = effective_session_key(slot)
    try:
        running = subs.running_agents_for(key)
        if running is None:
            return SYNTHESIS_UNKNOWN
        if running:
            return SYNTHESIS_HELD
        if subs.has_in_memory_pending_work_for(key) is True:
            return SYNTHESIS_HELD
        queued = await subs.queued_count_or_none_async(key)
    except Exception:
        logger.debug("synthesis fire probe failed for slot %s", slot.key, exc_info=True)
        return SYNTHESIS_UNKNOWN
    if queued is None:
        return SYNTHESIS_UNKNOWN
    # Read the slot again after the store await: a child that finished during
    # it is now delivering to the slot or queued in it.
    if int(queued) > 0 or _slot_holds_delivery(slot):
        return SYNTHESIS_HELD
    return SYNTHESIS_CLEAR


def _slot_holds_delivery(slot: _ChatSlot) -> bool:
    """A sub-agent result is being delivered to *slot* or waits in its queue."""
    if getattr(slot, "_subagent_deliveries_inflight", 0):
        return True
    return any(
        entry.get("kind") in SUBAGENT_DELIVERY_KINDS
        for entry in getattr(slot, "_queue", None) or ()
    )


async def _queued_depth_off_loop(subs: Any, session_key: str) -> int:
    """This parent's queued-spawn count with its store half off the loop."""
    import inspect

    entry = getattr(subs, "queued_count_for_async", None)
    if inspect.iscoroutinefunction(entry):
        return int(await entry(session_key))
    return int(subs._queued_depth(session_key))


def _attached_verdict(running: Any, queued: int, slot: _ChatSlot | None) -> bool:
    """The verdict both entry points return, so the two cannot drift.

    *slot* may be ``None``: ``getattr`` on ``None`` reads the in-flight
    delivery probe as 0 and the two registry probes still decide.
    """
    inflight = getattr(slot, "_subagent_deliveries_inflight", 0)
    return bool(running is None or running or queued or inflight)


async def background_wake_pending(state: DashboardState, slot: _ChatSlot, operation: str) -> bool:
    """Whether something outside the finished turn will start another one here.

    The four owners of a later turn in this session: a pending post-fan-out
    synthesis, attached sub-agent children (running, queued or still
    delivering), unfinished workflow runs, and an active monitor loop. One
    predicate for every caller that asks "will this session wake on its own?",
    so the completion sound and the deferred-follow-up notice cannot disagree.

    A probe failure RAISES rather than answering False: each caller decides
    which way unknown activity must fail.
    """
    # circular import: stop_report_hold loads this module through the queue drain.
    from kiro_crew.dashboard import stop_report_hold

    # After a person's Stop the tab's children and the synthesis they arm wait for the
    # person's next turn: neither starts one.
    held = stop_report_hold.holds(slot)
    if slot._pending_synthesis and not held:
        return True
    session_key = effective_session_key(slot)
    if not held and await subagents_attached_async(state, slot, session_key, operation):
        return True
    workflows = getattr(state, "workflow_service", None)
    if workflows is not None and workflows.registry.has_pending_work_for(session_key):
        return True
    # Avoid a circular import: autonudge's slot lookup imports dashboard.state.
    from kiro_crew import autonudge_watches
    from kiro_crew.autonudge import get_instance

    service = get_instance()
    # Every watch on the session (off: exactly its one loop, as before), so a paused
    # first watch does not hide a sibling that will wake it.
    rows = autonudge_watches.slot_rows(service, slot.key) if service is not None else []
    return any(loop.active for loop in rows)


async def background_wake_absent(state: DashboardState, slot: _ChatSlot) -> bool:
    """True only when nothing PROVABLY owns a later turn in this session.

    For a caller about to tell the person nothing will wake the session. On top
    of :func:`background_wake_pending` it counts a sub-agent result being
    delivered and any entry waiting in the slot queue, in-memory sub-agent work still
    owed to this session (a pending follow-up watcher), an MCP resource subscription
    this session holds and an enabled scheduled job this
    session created or whose runs land in this session: a cron job is not "continuing" work for the completion
    sound, but it is a wake. A probe that fails answers False, so an unknown
    state never becomes that claim.
    """
    try:
        if await background_wake_pending(state, slot, "deferred_followup"):
            return False
        # A sub-agent result being delivered, or ANY entry waiting in the slot
        # queue (a cron notification, a hook continuation, a queued message),
        # starts the next turn once this one ends, as ``chat_done_payload``
        # counts ``queue_depth``.
        if _slot_holds_delivery(slot) or getattr(slot, "_queue", None):
            return False
        # A spawn in its dispatch window, a run still tearing down, or a live
        # ``spawn_steer(mode="follow_up")`` watcher will still report back here.
        # Anything but a definite False counts as pending work.
        subs = getattr(state, "subagents", None)
        if subs is not None and (
            subs.has_in_memory_pending_work_for(effective_session_key(slot)) is not False
        ):
            return False
        # An MCP resource subscription wakes this session when its resource
        # changes; a subscribed set that cannot be read is not a definite "none".
        from kiro_crew.dashboard.slot_retention import resource_subscribed_slot_keys

        subscribed = await resource_subscribed_slot_keys()
        if subscribed is None or slot.key in subscribed:
            return False
        crons = getattr(state, "crons", None)
        if crons is None:
            return True
        owners = {effective_session_key(slot), slot.key} - {""}
        jobs = await crons.list_jobs_async(include_disabled=False)
        # A job wakes this session when this session created it, or when this
        # session IS the job's own transcript (a ``cron:<id>`` tab).
        return not any(
            getattr(job, "session_key", "") in owners or f"cron:{getattr(job, 'id', '')}" in owners
            for job in jobs
        )
    except Exception:
        logger.debug("Background wake probe failed for slot %s", slot.key, exc_info=True)
        return False


async def chat_done_payload(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    continuing: bool = False,
    queue_held: bool = False,
    ends_turn: bool = True,
) -> dict[str, Any]:
    """Describe whether a turn boundary actually hands the floor to the user.

    Slot snapshots are coalesced, so a sound decision cannot use stale
    child/plan state from the browser when this frame arrives. Read the same
    attached-child guard that protects session teardown, including queued spawns
    and results still being delivered. This is a notification hint only; it never
    changes dispatch, transcript finalization, or the slot's running state.

    ``turn`` / ``turn_gen`` name the turn this frame ENDS, and the dashboard
    records that turn as ended. A caller whose turn keeps running past the frame
    (the deferred ``/compact`` acknowledgement) passes ``ends_turn=False`` and
    the identity is omitted, so the frame cannot fence the live turn.

    A coroutine for one reason: that guard's queued half reads the task store,
    and every caller here is a turn-boundary frame on the gateway loop, so the
    read belongs on the store's writer thread
    (:func:`subagents_attached_async`).

    ``queue_held`` says the turn ending here held the queue (a sign-in,
    memory-preparation or setup failure): nothing drains it until the user's
    next send, so its entries are not work that continues.
    """
    # Capture before the queued-subagent probe yields: a successor can start
    # while that store read is in flight, but this frame still ends the turn
    # that called the helper.
    turn = slot._turn_generation
    turn_gen = chunk_generation()

    # Restored cards the user has not sent wait for them: no drain runs them, so
    # a queue holding only those is not work that continues. Imported here so the
    # two keys do not become names this facade owner serves.
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_QUEUE_KEY,
        RESTORED_SEND_CHOSEN_KEY,
    )

    queue = getattr(slot, "_queue", None)
    only_restored_cards = (
        isinstance(queue, list)
        and bool(queue)
        and all(
            isinstance(item, dict)
            and item.get(RESTORED_QUEUE_KEY)
            and not item.get(RESTORED_SEND_CHOSEN_KEY)
            for item in queue
        )
    )
    try:
        continuing = bool(
            continuing
            or (
                slot.queue_depth
                and not queue_held
                and not only_restored_cards
                and not signout_hold_active(slot)
                and not teardown_hold_active(state, slot)
            )
            or await background_wake_pending(state, slot, "completion_sound")
        )
    except Exception:
        # Unknown activity must not announce a finished conversation, but a
        # notification failure must never prevent the terminal frame itself.
        logger.warning("Completion activity unavailable for slot %s", slot.key, exc_info=True)
        continuing = True
    payload: dict[str, Any] = {"slot": slot.key}
    if ends_turn:
        payload["turn"] = turn
        payload["turn_gen"] = turn_gen
    payload["continuing"] = continuing
    payload["needs_input"] = bool(slot._question_pending)
    return payload


def wire_session_subagent_probe(state: DashboardState) -> None:
    """Hand ``SessionManager`` the sub-agent probe its RSS ceiling consults.

    The manager cannot see the dashboard's sub-agent registry or slots, so the
    predicate is built here, over :func:`subagents_attached_async`, and
    installed via ``set_subagent_probe``. The slot is the open tab showing the
    session (``_displaying_slot``, so a Task Runner result chat and a workflow
    result tab are found); a session with no open tab passes ``None``, which the
    predicate accepts.

    A COROUTINE predicate: the RSS sweep that consults it runs on the gateway
    loop, and the queued half of the guard reads the task store. The manager
    accepts either shape and awaits an awaitable answer, so a sync probe (a
    test double, a build with no queue) still works.
    """

    async def _probe(session_key: str) -> bool:
        from kiro_crew.dashboard.state import _displaying_slot

        slot = _displaying_slot(state, session_key)
        return await subagents_attached_async(state, slot, session_key, "rss_recycle")

    state.sessions.set_subagent_probe(_probe)
    # The idle-compaction probe reads the same slots and is wired at the same
    # two points, so it is installed with this one.
    wire_session_idle_compaction_probe(state)


def idle_compaction_blocker(
    state: DashboardState, session_key: str, cache_left_secs: float | None = None
) -> str | None:
    """What keeps *session_key*'s chat from being idle, or ``None`` when nothing does.

    The dashboard half of the ``session.idle_compaction`` check: the manager
    reads its own turn permit, queue, recycle marker and probes, and asks this
    for the signals only the dashboard holds. Synchronous and in-memory, because
    the manager reads it in the step it commits the compaction. A session with no
    open tab is refused too: no one is about to return to it through the
    dashboard. *cache_left_secs* is how long the prompt cache still lives
    (``None`` when unknown); an active loop refuses only when it fires within it.
    """
    from kiro_crew.dashboard.state import _displaying_slot

    slot = _displaying_slot(state, session_key)
    if slot is None:
        return "no_slot"
    if slot.running:
        return "slot_turn"
    wake = slot._wake_starting_task
    if wake is not None and not wake.done():
        return "slot_turn"
    if slot.queue_depth:
        return "slot_queue"
    if slot._question_pending:
        return "question"
    # circular import: stop_report_hold loads this module through the queue drain.
    from kiro_crew.dashboard import stop_report_hold

    # A synthesis a person's Stop or a Pause all keeps armed waits for them, not this check.
    _synthesis = (
        slot._pending_synthesis
        and not stop_report_hold.holds(slot)
        and not crew_pause.holds_slot(slot)
    )
    if slot._compacting or _synthesis or slot._subagent_deliveries_inflight:
        return "slot_activity"
    approvals = getattr(state, "_pending_approvals", {}) or {}
    if any(record.get("slot") == slot.key for record in approvals.values()):
        return "approval"
    # An unfinished workflow run delivers into this session and starts a turn
    # there; the same registry signal ``background_wake_pending`` reads.
    workflows = getattr(state, "workflow_service", None)
    if workflows is not None and workflows.registry.has_pending_work_for(session_key):
        return "workflow"
    # Avoid a circular import: autonudge's slot lookup imports dashboard.state.
    from kiro_crew import autonudge_watches
    from kiro_crew.autonudge import get_instance

    service = get_instance()
    rows = autonudge_watches.slot_rows(service, slot.key) if service is not None else []
    if any(loop.active and _loop_fires_before(loop, cache_left_secs) for loop in rows):
        return "monitor_loop"
    return None


def _loop_fires_before(loop: Any, cache_left_secs: float | None) -> bool:
    """Whether *loop*'s next fire can come while the prompt cache still lives.

    A tick inside the cache lifetime reuses the warm cache, so compacting first
    would only add a model call. A tick after it starts cold either way, so the
    chat may compact between ticks. A loop with no deadline (``next_due_ts`` 0:
    a fire in flight, or a countdown not yet started) or an unknown lifetime
    counts as firing soon. ``next_due_ts`` is wall-clock and the cache time is
    measured on the monotonic clock, so only the two durations are compared,
    never the two timestamps.
    """
    if cache_left_secs is None or loop.next_due_ts <= 0:
        return True
    return bool(loop.next_due_ts - _wall_clock() <= cache_left_secs)


def wire_session_idle_compaction_probe(state: DashboardState) -> None:
    """Hand ``SessionManager`` the probe its idle compaction consults (see above).

    A manager double without the setter is left alone: it runs no idle
    compaction, and its manager answers every idle check busy.
    """
    setter = getattr(state.sessions, "set_idle_compaction_probe", None)
    if callable(setter):
        setter(lambda session_key, left: idle_compaction_blocker(state, session_key, left))
