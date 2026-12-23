"""A turn the agent starts on its own between a chat's prompts: its watch and its start.

On a backend in ``ACP_BACKENDS_AGENT_STARTED_TURNS`` (claude) the agent can start a
turn after the dashboard's turn has ended, for example when a ``run_in_background``
command it launched exits and Claude Code answers the task notification, or a
background agent asks for a permission. The client's idle reader sees that turn and
calls back. This module registers that callback for a chat slot
(:func:`_watch_agent_turns`) and, when it fires, claims the slot the way the queue
drain does and starts a ``_run_chat(agent_started=True)`` turn
(:func:`_on_agent_turn`). That turn sends nothing and reads the session's pending
turn through the same event loop a user turn uses, so its tool rows, permission
cards, hooks, SEL audit, redaction and persistence are the user turn's own.

Design record: ``docs/request-for-change/rfc-agent-started-turns.md``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk import watch_agent_turns
from kiro_crew.dashboard.chat_utils import STEER_POSSIBLY_DELIVERED_META
from kiro_crew.dashboard.recovery_replays import ReplayFamily, replays_of

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.chat_runner import (
        EVENT_ELICITATION_REQUEST,
        EVENT_PERMISSION_REQUEST,
        DashboardState,
        _ChatSlot,
        _run_chat,
        _stop_pressed,
        effective_session_key,
        logger,
        spawn_guarded_turn,
    )
    from kiro_crew.dashboard.chat_turn.queue_drain import (
        _REPLAYS_COMPLETION_KEY,
        _is_own_recovery,
    )
    from kiro_crew.dashboard.chat_turn.recovery import _session_stop_generation_for
    from kiro_crew.dashboard.chat_turn.turn_end_row import _mark_turn_end
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn

#: The crew-log actor of a turn the agent started (``crew_log.emit_turn.ACTORS``).
AGENT_STARTED_ACTOR = "agent"
#: The assistant row meta key that says who started the turn the row answers.
AGENT_ORIGIN_META_KEY = "origin"
#: Set in ``meta.origin`` on the first row a turn the agent started writes.
AGENT_TURN_START_KEY = "turn_start"


#: The reasons a turn KAS started for a background job can name (``meta.origin.reason``).
AGENT_ORIGIN_REASONS = frozenset({"job_end", "check_in"})


def agent_origin_meta(wake: object = None) -> dict[str, Any]:
    """``meta.origin`` of an assistant row a turn the agent started wrote.

    ``{"kind": "agent"}``; a turn KAS started for a background job (*wake*, from
    ``agent_sdk.background_tasks.STORE.wake_origin``) adds its ``reason``
    (``job_end`` or ``check_in``) and ``task_id``. Only those two fixed words and an
    id that passed ``plain_id`` reach the stored field.
    """
    out: dict[str, Any] = {"kind": AGENT_STARTED_ACTOR}
    reason = wake.get("reason") if isinstance(wake, dict) else None
    if reason in AGENT_ORIGIN_REASONS:
        from kiro_crew.agent_sdk.background_tasks import plain_id

        out["reason"] = reason
        out["task_id"] = plain_id(wake.get("task_id")) if isinstance(wake, dict) else None
    return out


def agent_turn_opener_meta(meta: dict | None) -> dict:
    """*meta* for the first row a turn the agent started writes, whatever its role.

    That turn has no prompt row, so this row is where the transcript starts the
    turn's own group, and it exists for a turn that wrote only tool rows too.
    """
    out = dict(meta) if meta else {}
    # A reply segment already names its origin, with the background job of a
    # turn KAS started for one: keep that, the divider is drawn from it.
    origin = out.get(AGENT_ORIGIN_META_KEY)
    out[AGENT_ORIGIN_META_KEY] = {
        **agent_origin_meta(),
        **(origin if isinstance(origin, dict) else {}),
        AGENT_TURN_START_KEY: True,
    }
    return out


def is_agent_started_row(row: object) -> bool:
    """Whether a turn the agent started wrote *row* and marked it (:func:`agent_origin_meta`)."""
    meta = row.get("meta") if isinstance(row, dict) else None
    origin = meta.get(AGENT_ORIGIN_META_KEY) if isinstance(meta, dict) else None
    return isinstance(origin, dict) and origin.get("kind") == AGENT_STARTED_ACTOR


def _agent_turn_still_pending(client: Any) -> bool:
    """Whether *client*'s session still holds a turn the agent started, unread."""
    probe = getattr(client, "agent_turn_pending", None)
    if not callable(probe):
        return False
    try:
        return probe() is True
    except Exception:
        logger.debug("agent_turn_pending probe failed", exc_info=True)
        return False


async def _close_event_stream(turn: _ChatTurn) -> asyncio.CancelledError | None:
    """Close the turn's event stream, whatever ended the turn.

    The client holds the next prompt back while that stream is open, and reads
    nothing between turns, so a turn that leaves its loop early (its completion, a
    Stop, a raise) must not leave it for the garbage collector to close.

    A turn the agent started that wrote no row leaves its opener unclaimed, and
    the next row on the slot is not this turn's, so the opener is dropped here.

    A cancellation landing on the close is HELD and returned, as
    ``_turn_flush_file_changes`` does: raised here it would skip the session's release.
    """
    turn.slot._owed_turn_opener = None
    stream = turn._event_stream
    if stream is None:
        return None
    turn._event_stream = None
    try:
        await stream.aclose()
    except asyncio.CancelledError as exc:
        return exc
    except Exception:
        logger.debug("closing the turn's event stream failed", exc_info=True)
    return None


def _note_kas_wake(state: Any, slot: Any, turn: Any, client: Any) -> None:
    """Mark an agent-started turn KAS began for a background job, and hold it to the cap.

    Only on a KAS session that started with background jobs on: its reply row names why (``slot._turn_kas_wake_sid``), its approvals follow
    the background-turn mode rule (``turn._kas_wake``), and past the wake cap the
    turn is stopped at its first event as a Stop pressed during its preparation
    is (``turn._agent_cancel_owed``), and the model is told that no person did it.
    """
    from kiro_crew.agent_sdk import background_tasks as _bg
    from kiro_crew.dashboard import background_tasks as _bg_dash

    try:
        session_id, backend = _bg.provider_session(client)
        # The session's own start decided it, not the config now.
        if backend != _bg.BACKEND_KAS or not session_id or not _bg.provider_jobs_on(client):
            return
        turn._kas_wake = True
        slot._turn_kas_wake_sid = session_id
        # This turn reads the oldest wake queued on the session; its rows name that one.
        if _bg.STORE.take_wake(session_id):
            _bg_dash.wake_origin_lost(state, slot.key)
        if not _bg_dash.wake_allowed(state, slot.key):
            turn._agent_cancel_owed = True
            _bg_dash.stop_notices.wake_turn_cut(
                state,
                slot.key,
                client,
                session_id,
                lambda: turn._stop_reason == "cancelled" and not _stop_pressed(turn),
            )
        else:
            _bg_dash.wake_turn_started(state, slot.key, session_id)
    except Exception:  # noqa: BLE001 -- the turn still reads as an agent-started one
        logger.debug("KAS wake turn not marked", exc_info=True)


async def _send_owed_agent_cancel(turn: _ChatTurn, client: Any, event: Any) -> None:
    """Send the Stop pressed while the agent-started turn was being prepared.

    That Stop found no turn to cancel (the agent's cycle had no open stream), so
    it is sent once the stream yields its first event, *event*, when the client
    holds the turn. The cycle then ends on its own end condition within the
    cancel grace window, as a Stop during the turn does (RFC section 7).
    """
    turn._agent_cancel_owed = False
    turn._agent_cancel_event = event
    try:
        await client.cancel()
    except Exception:
        logger.debug("cancelling the agent-started turn failed", exc_info=True)


def _ask_the_owed_cancel_answered(turn: _ChatTurn, event: Any) -> bool:
    """Whether *event* is the permission or MCP elicitation ask the owed cancel answered.

    The cancel is sent at the stream's first event, and ``cancel_session`` answers
    every ask the client holds open as cancelled, which is that event's ask when it
    is one: a card for it would wait on a person for an ask already closed and hold
    the turn until its window ran out. The stream builds the next event, and
    registers its ask, only once this turn reads on, so a later ask is still open
    and takes the normal card path, where a person or the approval window answers
    it and the answer is audited.
    """
    return event is turn._agent_cancel_event and getattr(event, "kind", None) in (
        EVENT_PERMISSION_REQUEST,
        EVENT_ELICITATION_REQUEST,
    )


def _watch_agent_turns(
    state: DashboardState,
    slot: _ChatSlot,
    client: Any,
    loaded_cfg: KiroCrewConfig | None,
) -> None:
    """Have *slot* run the turns *client*'s agent starts between its prompts.

    Called by every turn once it holds its session, so ``agent.agent_started_turns``
    applies from the next turn: off, or a config that did not load, registers
    nothing and the client's idle reader never starts, which is main's behaviour.
    A session whose backend starts no such turn registers nothing either
    (``agent_sdk.watch_agent_turns`` answers False), and nor does a session
    another provider serves.
    """
    # The chat's background tasks follow its current session (a no-op for a
    # non-ACP session).
    from kiro_crew.dashboard import background_tasks

    background_tasks.watch(state, slot, client)
    try:
        enabled = loaded_cfg is not None and loaded_cfg.agent.agent_started_turns is True
        if enabled:
            watch_agent_turns(client, lambda: _on_agent_turn(state, slot, client))
        else:
            watch_agent_turns(client, None)
    except Exception:
        logger.debug("registering the agent-started turn watch failed", exc_info=True)


def _on_agent_turn(state: DashboardState, slot: _ChatSlot, provider: Any) -> None:
    """Start the turn *provider*'s agent began on its own, on *slot*.

    Runs synchronously on the event loop, so the slot is claimed (``slot.task``)
    before anything else can start a turn on it. Nothing starts when the slot was
    closed or replaced, when its session now runs another process, or when a
    prompt already read the turn as its own. While another turn holds the slot
    (the previous turn still ending, or a user turn waiting for its session), the
    start is retried when that turn's task ends: a user turn that read the frames
    by then leaves nothing pending, and the retry starts nothing.
    """
    try:
        if state._slots.get(slot.key) is not slot:
            return
        if state.sessions.get_provider(effective_session_key(slot)) is not provider:
            return
        if not _agent_turn_still_pending(provider):
            return
        task = slot.task
        if task is not None and not task.done():
            task.add_done_callback(lambda _task: _on_agent_turn(state, slot, provider))
            return
        if slot.running:
            # Admitted but not yet started: that turn reads the frames as its own.
            return
        _spawn_agent_turn(state, slot)
    except Exception:
        logger.warning("Could not start the agent-started turn on slot %s", slot.key, exc_info=True)


def _spawn_agent_turn(state: DashboardState, slot: _ChatSlot) -> None:
    """Give *slot* to a turn that reads the one its agent began. Synchronous."""
    # Imported here, as the queue drain does.
    from kiro_crew.shared_crew.turn_gate import independent_turn

    # Called in the context of the turn that finished (the client's idle reader, the
    # queue hand-off): without ``independent_turn`` this turn would run as that
    # turn's already-settled admitted work instead of being admitted itself.
    # Protected, so a message sent meanwhile queues behind it rather than
    # cancelling it (the client refuses a steer into this turn).
    with independent_turn():
        task = spawn_guarded_turn(
            state,
            slot,
            _run_chat(
                state,
                slot,
                "",
                _agent_started=True,
                _turn_actor=AGENT_STARTED_ACTOR,
                _synthetic_payload=True,
                _responsive_protected=True,
            ),
        )
    slot.task = task
    state.push_slots_update()


def _waiting_job_wake(state: DashboardState, slot: _ChatSlot) -> object | None:
    """The turn a background job began on *slot*'s live KAS session, while it waits unread.

    Its first frame, which is one object for as long as it waits. None with none, and when
    it cannot be told: the queue then goes on. Never raises.
    """
    from kiro_crew.agent_sdk import background_tasks as _bg
    from kiro_crew.dashboard import background_tasks as _bg_dash

    try:
        if not _bg_dash.is_kas_wake_slot(state, slot):
            return None
        provider = state.sessions.get_provider(effective_session_key(slot))
        return _bg.provider_waiting_turn(provider) if _agent_turn_still_pending(provider) else None
    except Exception:  # noqa: BLE001
        logger.debug("a waiting job's turn could not be read", exc_info=True)
        return None


#: Process-local key on the retry of a turn that a job's turn ran before: that turn's
#: actor and id, its re-send counts and its first-token clock, which the job's turn
#: replaces with its own. Never persisted: a kinded entry is not durable.
_AFTER_JOB_TURN_KEY = "_after_job_turn"


def _goes_on_after_job_turn(slot: _ChatSlot, ended: tuple[str, str]) -> tuple[str, str]:
    """Which turn's end drains *slot*'s queue: *ended*, or the one it only ran in between.

    After a job's turn, with the retry it ran before still at the head, that is the turn
    the retry goes on with (:func:`_start_waiting_job_wake`), whose counts and clock are
    put back on *slot*.
    """
    kept = slot._queue[0].get(_AFTER_JOB_TURN_KEY) if slot._queue else None
    if not kept or ended[0] != AGENT_STARTED_ACTOR:
        return ended
    failed, slot._turn_retries, slot._carried_ttft_clock = kept
    return failed


def _let_a_stop_end(state: DashboardState, slot: _ChatSlot, retry: dict[str, Any]) -> None:
    """Have a Stop pressed from now on cancel *retry*, which waits at the head of the queue.

    A first Stop keeps the queue, so the replay ledger's counts are what tells it; a Run now
    moves them too, and is no Stop of it (``RecoveryReplays.let_run_now_pass``). What the
    retry was charged stays on its record. A sub-agent's result the model has not read is
    never cancelled: a Stop sets it aside (``stop_report_hold``).
    """
    if retry.get(_REPLAYS_COMPLETION_KEY):
        return
    replays = replays_of(slot)
    entry_id = str(retry.get("id") or "")
    session_key = effective_session_key(slot)
    replays.arm(
        ReplayFamily.ENGINE_RETRY,
        entry_id=entry_id,
        session_key=session_key,
        stop_gen=slot._stop_generation,
        session_stop_gen=_session_stop_generation_for(state.sessions, session_key),
        charged=replays.take_charge(entry_id),
    )


def _keep_retry_past_pause(state: DashboardState, slot: _ChatSlot) -> None:
    """Have Resume all still send the message that waits behind a job's turn a pause stopped.

    Resume all does not continue a Bot's job turn, so nothing stands in for the message a
    person typed before it, and the pause is no Stop of that message.
    """
    retry = slot._queue[0] if slot._queue else None
    if retry is not None and retry.get(_AFTER_JOB_TURN_KEY):
        _let_a_stop_end(state, slot, retry)


def _start_waiting_job_wake(state: DashboardState, slot: _ChatSlot, ended: tuple[str, str]) -> bool:
    """Read the turn KAS began for a background job before *slot*'s queue starts a prompt.

    True when that turn was started; its own end drains the queue. KAS runs the turn
    already, with nobody reading it while another turn still held the slot (a retry
    waiting out its delay): the next prompt would cancel it, and the step the agent
    takes once the job ended would never happen. Once per wake: one whose turn ended
    with its frames unread (its admission was refused) does not hold the queue again.

    *ended* is the actor and the id of the turn whose end drains the queue, empty with
    none. That end is marked here, unless the head is that turn's own retry: it still goes
    on (:func:`_goes_on_after_job_turn`), and a Stop that names it reaches the job's turn
    and the retry alike: the replay ledger holds the retry with the Stop counts of now,
    before the job's turn exists, so the drain and the start of the retry's turn both drop
    it after a Stop (:func:`_let_a_stop_end`). The engine can still hold the prompt, and the
    agent answers it in the job's turn, so the retry goes out with
    ``STEER_POSSIBLY_DELIVERED_NOTE`` before its text.

    False with that retry at the head and a caller still reading the slot's output for its
    answer (an app's stream, the OpenAI and Responses APIs, a Bot's wake): the job's reply
    is not that caller's to read.
    """
    if not slot._queue:
        return False
    wake = _waiting_job_wake(state, slot)
    if wake is None or wake is slot._job_wake_read:
        return False
    own_retry = _is_own_recovery(slot._queue[:1], *ended)
    if own_retry and slot.pending_has_consumer:
        return False
    slot._job_wake_read = wake
    # Closes the reply on open pages: this turn's text would go on in the same bubble.
    state.broadcast_ws("chat_segment", {"slot": slot.key})
    if not own_retry:
        if ended[0]:
            _mark_turn_end(slot)
        _spawn_agent_turn(state, slot)
        return True
    retry = slot._queue[0]
    retry[_AFTER_JOB_TURN_KEY] = (ended, slot._turn_retries, slot._carried_ttft_clock)
    retry["meta"] = {**retry["meta"], STEER_POSSIBLY_DELIVERED_META: True}
    _let_a_stop_end(state, slot, retry)
    lineage = slot._turn_lineage_generation()
    _spawn_agent_turn(state, slot)
    slot._turn_lineage = (slot._turn_generation, lineage)
    return True
