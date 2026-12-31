"""Adapters between the admission gate and the entry points that call it.

Each adapter is the whole of what one entry point adds: build the request from
what the handler already validated, call the gate, and translate the answer
into that entry point's own response or bookkeeping. They hold no state but
the in-memory marks of a chat turn still waiting for admission; the gate
(``admission_gate``) holds the rest.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import Any, Awaitable, Callable, Coroutine, Iterable, Mapping

from kiro_crew.shared_crew import admission_gate as _gate
from kiro_crew.shared_crew import admission_parked as _parked
from kiro_crew.shared_crew.admission import (
    TASKQ_STATE_MAP,
    AcceptedWork,
    InvalidTransition,
    OperationKind,
    OperationState,
    ReasonCode,
)
from kiro_crew.tracing import turns as trace_turns

logger = logging.getLogger(__name__)

#: Response header naming the accepted work of a streamed chat send.
WORK_ID_HEADER = "X-Shared-Crew-Work"
WORK_STATE_HEADER = "X-Shared-Crew-Work-State"

#: Cancel tasks the hooks below start and do not await, held until each finishes:
#: the loop keeps only a weak reference to a task.
_BACKGROUND_TASKS: set["asyncio.Future[Any]"] = set()


def _hold(task: "asyncio.Future[Any]") -> None:
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


# -- chat turns ------------------------------------------------------------------

#: Slot key -> the work id of its dispatched turn still waiting for admission.
_PENDING_SLOTS: dict[str, str] = {}
#: Slot key -> the queue ids of the drained sends its waiting turn runs, in send order.
_PENDING_QUEUE_IDS: dict[str, tuple[str, ...]] = {}
#: Slot key -> the ``meta.mid`` of the row its waiting turn runs on, boxed per turn
#: so a turn clears only its own entry, even when a successor names the same row.
_PENDING_ROW_MIDS: dict[str, tuple[str]] = {}
#: Slot key -> the work id of its admitted turn that passed revalidation and runs.
_RUNNING_SLOTS: dict[str, str] = {}
#: Slot key -> the admission a dashboard send waits in before its runner starts.
_WAITING_SENDS: dict[str, _gate.Admission] = {}
#: Canonical session key -> (owner token, admission) of each person's channel
#: message waiting for admission on it (:func:`hold_waiting_channel_turn`).
_WAITING_CHANNEL_TURNS: dict[str, list[tuple[str, _gate.Admission]]] = {}


def mark_admission_pending(slot_key: str, pending: bool, work_id: str | None = None) -> None:
    """Set or clear *slot_key*'s pending mark; a clear naming *work_id* spares a successor's."""
    if pending:
        _PENDING_SLOTS[slot_key] = work_id or ""
    elif work_id is None or _PENDING_SLOTS.get(slot_key) == work_id:
        _PENDING_SLOTS.pop(slot_key, None)


def admission_pending(slot_key: str) -> bool:
    """Whether *slot_key*'s turn is accepted but not yet started. In memory."""
    return slot_key in _PENDING_SLOTS


def pending_work_id(slot_key: str) -> str:
    """The work id of *slot_key*'s turn still waiting for admission, else ``""``."""
    return _PENDING_SLOTS.get(slot_key, "")


def pending_queue_ids(slot_key: str) -> list[str]:
    """The queue ids of the drained sends *slot_key*'s waiting turn runs, else ``[]``."""
    return list(_PENDING_QUEUE_IDS.get(slot_key, ()))


def pending_row_mid(slot_key: str) -> str:
    """The ``meta.mid`` of the row *slot_key*'s waiting turn runs on, else ``""``."""
    return _PENDING_ROW_MIDS.get(slot_key, ("",))[0]


def startable_work_id(slot: Any, named: object) -> str:
    """*named* when it is *slot*'s waiting or running turn, else ``""``; a parked one never is."""
    ids = (_PENDING_SLOTS.get(slot.key), _RUNNING_SLOTS.get(slot.key))
    return named if isinstance(named, str) and named and named in ids else ""


def slot_work_id(slot: Any) -> str:
    """*slot*'s waiting turn, else ``""``; a parked one, or the turn it waits behind, never is."""
    return _PENDING_SLOTS.get(slot.key) or ""


async def cancel_waiting_send(slot_key: str) -> bool:
    """Cancel the work a dashboard send on *slot_key* waits in, as a person's Stop.

    Whether it did. The send's turn then ends unstarted through its own
    ``on_ended``, which hands the slot's queue off. False when no send waits or
    its work already ended before the cancel landed.
    """
    admission = _WAITING_SENDS.get(slot_key)
    return admission is not None and await _cancel_waiting(admission)


async def _cancel_waiting(admission: _gate.Admission) -> bool:
    """Cancel the work *admission* still waits in, ``cancelled_by_user``; whether it did."""
    service = admission.service
    work = admission.work
    if service is None or work is None:
        return False
    live = service.live_work(work.work_id)
    if live is None:
        return False
    try:
        await service.cancel(work.work_id, expected_revision=live.revision)
    except InvalidTransition:
        return False
    return True


def _channel_wait_key(session_key: str) -> str:
    # Imported here: this module loads no messaging module at import time.
    from kiro_crew.messaging.link import canonical_key

    return canonical_key(session_key)


def hold_waiting_channel_turn(
    session_key: str, owner: str, admission: _gate.Admission
) -> Callable[[], None]:
    """Record a person's channel message waiting in *admission*; returns its release.

    *owner* is the ``messaging.queue_drain.owner_token`` the sender's channel
    builds for that person, so a Stop ends only the caller's own waiting
    messages (:func:`cancel_waiting_channel_turns`), as its queue clear does.
    The release is idempotent and is called once the wait is over.
    """
    key = _channel_wait_key(session_key)
    entry = (owner, admission)
    _WAITING_CHANNEL_TURNS.setdefault(key, []).append(entry)

    def _release() -> None:
        # By identity: two admissions can compare equal field by field.
        entries = [e for e in _WAITING_CHANNEL_TURNS.get(key, ()) if e is not entry]
        if entries:
            _WAITING_CHANNEL_TURNS[key] = entries
        else:
            _WAITING_CHANNEL_TURNS.pop(key, None)

    return _release


async def cancel_waiting_channel_turns(session_key: str, owner: str) -> int:
    """Cancel *owner*'s channel messages waiting for admission on *session_key*, as a Stop.

    Each one's work ends ``cancelled_by_user`` at once: it never runs, it leaves
    the queue now, and its channel is told it was cancelled rather than refused
    for capacity. Only waiting work is touched: work that already started is
    never cancelled here. An empty *owner* cancels nothing. How many it cancelled.
    """
    if not owner or not _WAITING_CHANNEL_TURNS:
        return 0
    key = _channel_wait_key(session_key)
    cancelled = 0
    for waiting in list(_WAITING_CHANNEL_TURNS.get(key, ())):
        # Still registered: an earlier cancel's await can let this one start.
        if not any(e is waiting for e in _WAITING_CHANNEL_TURNS.get(key, ())):
            continue
        entry_owner, admission = waiting
        if entry_owner == owner and await _cancel_waiting(admission):
            cancelled += 1
    return cancelled


#: Work payload key holding the prompt a chat turn was accepted with.
CHAT_PROMPT_PAYLOAD_KEY = "prompt"
#: Work payload key holding that prompt's author, in the public principal shape.
CHAT_AUTHOR_PAYLOAD_KEY = "author"
#: Work payload key identifying the accepted user row independently of its text.
CHAT_SEND_ID_PAYLOAD_KEY = "sendId"
#: Work payload flag marking a Dashboard card's reply, so a crash-recovery that
#: rebuilds the user row stamps it back as a card turn rather than a trusted one.
CHAT_CARD_ORIGIN_PAYLOAD_KEY = "cardOrigin"
#: Work payload key holding the meta the accepted user row is written with (its
#: marks, attachments, quote and banner), so a crash-recovery that rebuilds the
#: row writes it back whole. Server-written.
CHAT_ROW_META_PAYLOAD_KEY = "rowMeta"
#: The most encoded bytes of row meta a payload keeps. The work store holds the
#: payload until the work ends, outside the request-size cap and the storage
#: charge, so past this the server's own marks are kept and the other entries
#: fill what is left, smallest first.
_ROW_META_PAYLOAD_MAX_BYTES = 64 * 1024


def _bounded_row_meta(row_meta: Mapping[str, Any]) -> dict[str, Any]:
    """Every entry of *row_meta* while they fit the cap.

    Past the cap, every mark the server writes, then the smallest other entries
    that still fit. A caller cannot write those marks and each is small, so a meta
    of many tiny caller entries cannot push them out.
    """
    sizes = {key: len(json.dumps([key, value], default=str)) for key, value in row_meta.items()}
    if sum(sizes.values()) <= _ROW_META_PAYLOAD_MAX_BYTES:
        return dict(row_meta)
    # Lazy import: chat_handlers pulls the dashboard in.
    from kiro_crew.dashboard.chat_handlers import RESERVED_ROW_META_KEYS

    kept = {key: value for key, value in row_meta.items() if key in RESERVED_ROW_META_KEYS}
    used = sum(sizes[key] for key in kept)
    for key in sorted((name for name in sizes if name not in kept), key=lambda name: sizes[name]):
        if used + sizes[key] > _ROW_META_PAYLOAD_MAX_BYTES:
            break
        kept[key] = row_meta[key]
        used += sizes[key]
    logger.info(
        "shared crew: row meta over %d bytes; %d of %d entries kept for a crash rebuild",
        _ROW_META_PAYLOAD_MAX_BYTES,
        len(kept),
        len(sizes),
    )
    return kept


def _chat_payload(
    request: Any,
    message: str,
    send_id: str = "",
    card_origin: bool = False,
    row_meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from kiro_crew.shared_crew.attribution import author_meta

    payload: dict[str, Any] = {CHAT_PROMPT_PAYLOAD_KEY: message}
    if send_id:
        payload[CHAT_SEND_ID_PAYLOAD_KEY] = send_id
    actor = _gate.actor_of(request)
    if actor is not None:
        payload[CHAT_AUTHOR_PAYLOAD_KEY] = author_meta(actor)
    if card_origin:
        payload[CHAT_CARD_ORIGIN_PAYLOAD_KEY] = True
    if row_meta:
        payload[CHAT_ROW_META_PAYLOAD_KEY] = _bounded_row_meta(row_meta)
    return payload


async def admit_chat_turn(
    request: Any,
    *,
    session_key: str,
    slot_key: str,
    message: str,
    send_id: str = "",
    card_origin: bool = False,
    row_meta: Mapping[str, Any] | None = None,
) -> _gate.Admission:
    """Admit one chat turn charged to the request's initiator.

    A person's own send (:data:`PERSON_SEND_KEY` on the request) waits for
    capacity as long as its chat is open: the queue expiry never ends it then.

    The prompt is stored with the work (``CHAT_PROMPT_PAYLOAD_KEY``) until the
    work ends, so a crash before the session saves its user row still leaves
    the accepted text for reconciliation to put back in the session. No chat
    relauncher exists, so the payload is never replayed. ``card_origin`` rides the
    payload too, so a recovered card row keeps its card marker and a later Continue
    stays untrusted. ``row_meta`` is the meta the live user row is written with;
    it rides the payload so the recovered row keeps every mark the live one had.
    """
    service = await _gate.current_service()
    return await service.admit(
        budget_key=_gate.actor_budget(request),
        session_key=session_key or slot_key,
        operation=OperationKind.CHAT_TURN,
        idempotency_key=_gate.idempotency_key_of(request),
        digest=chat_digest(slot_key, message),
        request_bytes=len(message.encode("utf-8", "replace")),
        payload=_chat_payload(request, message, send_id, card_origin, row_meta),
        wait_while=_person_wait(request, slot_key),
    )


#: Queue-entry meta key naming the parked work a message sent to a busy session holds.
QUEUED_WORK_META_KEY = "sharedCrewWork"


def admission_enforced() -> bool:
    """Whether the installed service enforces fair admission. In memory."""
    service = _gate.installed_service()
    return service is not None and service.enabled


def explicit_idempotency_key(request: Any) -> str:
    """The client's own ``Idempotency-Key`` when it sent a well-formed one, else ``""``."""
    from kiro_crew.shared_crew.admission import validate_idempotency_key
    from kiro_crew.shared_crew.codec import ContractError

    headers = getattr(request, "headers", None)
    raw = headers.get(_gate.IDEMPOTENCY_HEADER, "") if headers is not None else ""
    key = raw.strip() if isinstance(raw, str) else ""
    if not key:
        return ""
    try:
        return validate_idempotency_key(key)
    except ContractError:
        return ""


def chat_digest(slot_key: str, message: str) -> str:
    """The request digest every chat send path records, so a retry matches either path."""
    return _gate.request_digest("chat", slot_key, message)


async def chat_replay(
    request: Any, *, session_key: str, slot_key: str, message: str
) -> _gate.Admission | None:
    """The recorded answer to a retried chat send, or None when the send is new.

    Only a client-supplied key can match (a server key is fresh every time).
    Reads only: the caller answers with :func:`chat_replay_response` and
    writes no row, queues nothing and starts nothing.
    """
    key = explicit_idempotency_key(request)
    if not key:
        return None
    service = _gate.installed_service()
    if service is None or not service.enabled:
        return None
    service = await _gate.current_service()
    return await service.lookup(
        budget_key=_gate.actor_budget(request),
        session_key=session_key or slot_key,
        idempotency_key=key,
        digest=chat_digest(slot_key, message),
    )


def chat_replay_response(admission: _gate.Admission, *, slot_key: str) -> Any:
    """The JSON answer to a retried send: the recorded work, never a second stream."""
    from aiohttp import web

    if admission.rejected:
        return admission.refusal_response()
    work = admission.work
    body: dict[str, Any] = {"ok": True, "slot": slot_key, "replayed": True}
    receipt = admission_receipt(admission)
    if receipt is not None:
        body["admission"] = receipt
    if work is not None and work.state is OperationState.QUEUED:
        body["queued"] = True
        queue_id = admission.service.queue_id_for(work.work_id) if admission.service else ""
        if queue_id:
            body["queue_id"] = queue_id
    return web.json_response(body, headers=admission_headers(admission))


#: Request key the chat send route sets to its ``_person_send`` verdict: True only
#: for a person's own send, never for an app, a script cron or an agent.
PERSON_SEND_KEY = "kirocrew.person_send"


def _person_wait(request: Any, slot_key: str) -> Callable[[], bool] | None:
    """While a person's own send waits, whether its chat (the slot it was sent to) is open."""
    get = getattr(request, "get", None)
    if not callable(get) or get(PERSON_SEND_KEY) is not True:
        return None
    state = request.app["state"]
    slot = state.get_slot(slot_key)
    if slot is None:
        return None
    from kiro_crew.dashboard.chat_slack import slot_is_live

    return lambda: slot_is_live(state, slot)


async def admit_queued_send(
    request: Any,
    *,
    session_key: str,
    slot_key: str,
    message: str,
) -> _gate.Admission:
    """Accept a message sent to a busy session as parked work charged to its sender.

    Bounded by the sender's and the Crew's queue depth and by the request size,
    and idempotent under the client's key; the session's drain starts it
    through :func:`kiro_crew.shared_crew.turn_gate.gate_turn`. A pass-through
    with fair admission off.
    """
    if _gate.installed_service() is None:
        return _gate.Admission(None, "passthrough")
    service = await _gate.current_service()
    return await service.admit(
        budget_key=_gate.actor_budget(request),
        session_key=session_key or slot_key,
        operation=OperationKind.CHAT_TURN,
        idempotency_key=_gate.idempotency_key_of(request),
        digest=chat_digest(slot_key, message),
        request_bytes=len(message.encode("utf-8", "replace")),
        park=True,
        wait_while=_person_wait(request, slot_key),
    )


async def refuse_if_slot_closed(state: Any, slot: Any, admission: _gate.Admission) -> Any:
    """409 ``slot_closed`` when *slot* closed while its queued send was admitted, else None.

    The admission await can outlive a close; the accepted parked work is then
    cancelled rather than acknowledged onto a slot nothing will drain.
    """
    from aiohttp import web

    from kiro_crew.dashboard.chat_slack import slot_is_live

    if slot_is_live(state, slot):
        return None
    await cancel_parked(admission)
    return web.json_response({"error": "session closed", "code": "slot_closed"}, status=409)


async def cancel_parked(admission: _gate.Admission) -> None:
    """Cancel the parked work of a queued send refused after its admission."""
    work = admission.work
    if not admission.passthrough and admission.service is not None and work is not None:
        try:
            await admission.service.cancel(
                work.work_id, expected_revision=work.revision, reason=ReasonCode.CANCELLED_BY_USER
            )
        except Exception:  # noqa: BLE001 -- the refusal stands; restart reconcile settles it
            logger.debug("shared crew: cancelling %s for a refused send failed", work.work_id)


def stamp_queued_work(slot: Any, queue_id: str, admission: _gate.Admission) -> None:
    """Name *admission*'s parked work on the queue entry *queue_id*, for the drain."""
    if admission.passthrough or admission.work is None or not queue_id:
        return
    work_id = admission.work.work_id
    if admission.service is not None:
        admission.service.note_queue_id(work_id, queue_id)
    stamped = False
    for entry in getattr(slot, "_queue", None) or ():
        if isinstance(entry, dict) and entry.get("id") == queue_id:
            meta = entry.get("meta")
            if not isinstance(meta, dict):
                meta = entry["meta"] = {}
            meta[QUEUED_WORK_META_KEY] = work_id
            stamped = True
            break
    if stamped:
        _parked.note_stamped(admission.service, work_id)


def queued_work_ids(entries: Any) -> list[str]:
    """The parked work ids a drain's consumed queue entries carry, in order."""
    ids: list[str] = []
    for entry in entries or ():
        meta = entry.get("meta") if isinstance(entry, dict) else None
        work_id = meta.get(QUEUED_WORK_META_KEY) if isinstance(meta, dict) else None
        if isinstance(work_id, str) and work_id and work_id not in ids:
            ids.append(work_id)
    return ids


def admission_receipt(admission: _gate.Admission) -> dict[str, Any] | None:
    """The ``admission`` key a send receipt carries, or None with admission off."""
    if admission.passthrough or admission.work is None:
        return None
    return {"state": admission.work.state.value, "work": admission.work.to_public_dict()}


def admission_headers(admission: _gate.Admission) -> dict[str, str]:
    if admission.passthrough or admission.work is None:
        return {}
    return {WORK_ID_HEADER: admission.work.work_id, WORK_STATE_HEADER: admission.work.state.value}


async def admitted_chat_turn(
    slot_key: str,
    admission: _gate.Admission,
    turn: Coroutine[Any, Any, Any],
    *,
    still_live: Callable[[], bool],
    on_ended: Callable[[], Any],
    stop_count: Callable[[], int] | None = None,
    stoppable: bool = False,
    queue_ids: Iterable[str] = (),
    row_mid: str = "",
) -> Any:
    """Run a dispatched chat turn through its admission: wait, revalidate, run.

    While it waits the slot is marked pending (:func:`admission_pending`) so a
    later send cannot steer into a turn that has not started; a *stoppable* wait
    (a dashboard send, whose runner has not started) can also be cancelled by a
    Stop (:func:`cancel_waiting_send`). Right before the turn runs the slot must
    still be live and *stop_count* (the Stop count of the session the turn runs
    on) must not have grown since the wait began; either ends the work unstarted.
    Only growth is a Stop: teardown resets the count. *queue_ids* name the drained
    sends the turn runs (:func:`pending_queue_ids`); *row_mid* the row it runs on
    (:func:`pending_row_mid`), which a merge ending in a requeued steer anchors on
    the steer's own row, a row no queue id names.
    """
    work_id = admission.work.work_id if admission.work is not None else ""
    mark_admission_pending(slot_key, True, work_id)
    own_queue_ids = tuple(queue_ids)
    _PENDING_QUEUE_IDS[slot_key] = own_queue_ids
    own_row_mid = (row_mid,)
    if row_mid:
        _PENDING_ROW_MIDS[slot_key] = own_row_mid
    else:
        _PENDING_ROW_MIDS.pop(slot_key, None)
    if stoppable:
        _WAITING_SENDS[slot_key] = admission
    stops_before = stop_count() if stop_count is not None else 0

    def _clear_own() -> None:
        mark_admission_pending(slot_key, False, work_id)
        if _PENDING_QUEUE_IDS.get(slot_key) is own_queue_ids:
            del _PENDING_QUEUE_IDS[slot_key]
        if _PENDING_ROW_MIDS.get(slot_key) is own_row_mid:
            del _PENDING_ROW_MIDS[slot_key]
        # A later send on the same slot may already hold the entry.
        if _WAITING_SENDS.get(slot_key) is admission:
            del _WAITING_SENDS[slot_key]

    async def _revalidate() -> ReasonCode | None:
        _clear_own()
        stopped = stop_count is not None and stop_count() > stops_before
        if still_live() and not stopped:
            if work_id:
                _RUNNING_SLOTS[slot_key] = work_id
            return None
        return ReasonCode.CANCELLED_BY_USER

    try:
        return await admission.run(turn, revalidate=_revalidate)
    except _gate.AdmissionEnded as ended:
        logger.info(
            "shared crew: turn %s ended before it ran (%s, %s)",
            ended.work.work_id,
            ended.work.state.value,
            ended.work.reason.value if ended.work.reason else "",
        )
        # The callback reads why it ended from the admission it was handed.
        admission.work = ended.work
        on_ended()
        return None
    finally:
        _clear_own()
        if work_id and _RUNNING_SLOTS.get(slot_key) == work_id:
            del _RUNNING_SLOTS[slot_key]


def admitted_or_direct(
    slot_key: str,
    admission: _gate.Admission,
    turn: Coroutine[Any, Any, Any],
    *,
    still_live: Callable[[], bool],
    on_ended: Callable[[], Any],
    stop_count: Callable[[], int] | None = None,
) -> Coroutine[Any, Any, Any]:
    """*turn* itself when *admission* is a pass-through, else :func:`admitted_chat_turn`.

    The dashboard send path: its runner has not started, so the wait is stoppable.
    """
    if admission.passthrough:
        return turn
    return admitted_chat_turn(
        slot_key,
        admission,
        turn,
        still_live=still_live,
        on_ended=on_ended,
        stop_count=stop_count,
        stoppable=True,
    )


# -- subagents -------------------------------------------------------------------


def subagent_probe(manager: Any) -> Callable[[str], OperationState | None]:
    """A child probe answering a subagent run's state from the manager, then the task row.

    None means still running (or not decidable yet). Runs off-loop (the gate
    calls it through ``asyncio.to_thread``), so the task-row read is allowed.
    """

    def probe(agent_id: str) -> OperationState | None:
        agents = getattr(manager, "_agents", None)
        info = agents.get(agent_id) if isinstance(agents, dict) else None
        if info is not None:
            if not getattr(info, "done", False):
                return None
            if getattr(info, "user_stopped", False):
                return OperationState.CANCELLED
            return OperationState.FAILED if getattr(info, "error", "") else OperationState.COMPLETED
        # Absence is proof only after a successful read of an open queue store.
        # While the store is still opening, failed to open (a retry is armed) or
        # the read raises, a run it holds may still dispatch: decide later.
        pending = getattr(manager, "_taskq_init_task", None)
        if pending is not None and not pending.done():
            return None
        try:
            store = manager.taskq_store()
        except Exception:
            return None
        if store is None:
            if getattr(manager, "_taskq_unavailable", None):
                return None
            # The durable queue is off: no row can survive a restart to run later.
            return OperationState.UNKNOWN_OUTCOME
        try:
            row = store.get(agent_id)
        except Exception:
            return None
        if row is not None:
            mapped = TASKQ_STATE_MAP.get(str(row.state))
            return mapped if mapped is not None and mapped.value in _TERMINAL_VALUES else None
        # Neither the manager nor the queue knows it: it may have run, and is gone.
        return OperationState.UNKNOWN_OUTCOME

    return probe


_TERMINAL_VALUES = frozenset(
    {"completed", "failed", "cancelled", "expired", "rejected", "unknown_outcome"}
)


def subagent_cancel(manager: Any, loop: Any) -> Callable[[AcceptedWork], None]:
    """A child cancel hook: stop the subagent run the record names."""

    async def stop_child(work: AcceptedWork, agent_id: str) -> None:
        # Queued stops hold parent refill while the store writer cancels the row.
        if await manager.cancel_queued(agent_id, work.session_key):
            return
        info = manager._agents.get(agent_id)
        starting = manager._admission.starting_claim_of(agent_id)
        if starting is not None or (info is not None and not info.done and not info.queued):
            await manager.cancel(agent_id)

    def cancel(work: AcceptedWork) -> None:
        agent_id = str(work.extra.get("execution_id") or "")
        stop = getattr(manager, "cancel", None)
        if not agent_id or stop is None:
            return
        try:
            _hold(loop.create_task(stop_child(work, agent_id)))
        except Exception:
            logger.debug("shared crew: subagent cancel failed", exc_info=True)

    return cancel


def admitted_scope(admission: _gate.Admission) -> Any:
    """Run a manager launch in *admission*'s principal slice; no-op when it has none.

    The run task copies this scope when it is created, which can be before
    ``attach_child`` binds the run key (an immediate, parentless start).
    """
    import contextlib

    from kiro_crew.shared_crew.containment import principal_scope

    if admission.passthrough or admission.work is None:
        return contextlib.nullcontext()
    return principal_scope(admission.work.budget_key)


async def admit_subagent(request: Any, state: Any, parent_session: str) -> _gate.Admission:
    """Admit a spawn as a child of whatever runs in *parent_session*."""
    service = await _gate.current_service()
    if not service.enabled:
        return _gate.Admission(service, "passthrough")
    manager = getattr(state, "subagents", None)
    if manager is not None:
        service.set_child_probe(subagent_probe(manager))
        service.set_child_cancel(subagent_cancel(manager, asyncio.get_running_loop()))
    internal = request.get("internal_auth") is True
    if internal:
        await _gate.attest_internal_session(request)
    admission = await service.admit_child(
        parent_session_key=parent_session,
        fallback_budget=_gate.actor_budget(request, automation=internal),
    )
    if admission.admitted and admission.work is not None:
        await service.prepare_principal_slice(admission.work.budget_key)
    return admission


async def admit_app_spawn(manager: Any, app: str) -> _gate.Admission:
    """Admit an app's background spawn (``apps.spawn_sdk``) as a child.

    An app spawns with no request and no parent turn, so the child is charged
    to the app's bounded system principal, the one ``actor_budget`` names for
    an app token. The caller attaches the started run or abandons the slot.
    First use reads config off-loop; disabled admission builds no service.
    """
    if _gate.installed_service() is None:
        from kiro_crew.config.sections_shared_crew import load_shared_crew_config

        config = await asyncio.to_thread(load_shared_crew_config)
        if not config.admission_enabled:
            return _gate.Admission(None, "passthrough")
    service = await _gate.current_service()
    if not service.enabled:
        return _gate.Admission(service, "passthrough")
    if manager is not None:
        service.set_child_probe(subagent_probe(manager))
        service.set_child_cancel(subagent_cancel(manager, asyncio.get_running_loop()))
    from kiro_crew.shared_crew.contracts import Principal

    admission = await service.admit_child(
        parent_session_key=f"app:{app}",
        fallback_budget=Principal.system(f"app:{app}"[:64]).id,
    )
    if admission.admitted and admission.work is not None:
        await service.prepare_principal_slice(admission.work.budget_key)
    return admission


# -- cron -------------------------------------------------------------------------


def _claimed_initiator(job: Any) -> str:
    """The ``initiator`` named on the running claim of *job*, else ""."""
    # Local: importing this module loads no cron module.
    from kiro_crew.cron_service.claims import RUN_CLAIM

    own = RUN_CLAIM.get()
    return own[1].initiator if own is not None and own[0] == getattr(job, "id", None) else ""


def cron_run_budget(job: Any) -> str:
    """The budget key the running run of *job* is charged to.

    A run whose claim names an initiator (a person's Run now, an agent's ``cron_trigger``)
    is charged to it; any other run is charged to the principal the job recorded as its
    initiator, else to the bounded automation owner. Read inside the run's cron callback,
    where its claim is set.
    """
    return _claimed_initiator(job) or _gate.recorded_principal(
        getattr(job, "created_by_principal", "")
    )


async def run_initiator(request: Any) -> str:
    """The budget key a manual run *request* starts is charged to (its claim's ``initiator``).

    The caller's :func:`~kiro_crew.shared_crew.admission_gate.actor_budget`. An internal
    request (an agent's ``cron_trigger``) is charged to the person whose turn runs in its
    proven calling session, else to Unknown, as :func:`admit_background_run` charges one.
    An app's own credential starts none of a person's work, so its run has no initiator
    and is charged as ``CronSDK.run_job_async``'s is (:func:`cron_run_budget`).
    """
    internal = request.get("internal_auth") is True
    if internal:
        await _gate.attest_internal_session(request)
    elif request.get("app"):
        return ""
    return _gate.actor_budget(request, automation=internal)


async def admitted_cron_dispatch(
    job: Any,
    dispatch: Coroutine[Any, Any, Any],
    *,
    still_allowed: Callable[[], Awaitable[bool]] | None = None,
) -> Any:
    """Run one cron message dispatch through fair admission.

    Charged to :func:`cron_run_budget`. A refused or expired fire is skipped like a
    governance denial: recorded on the job, never fed to the auto-pause counter. A run
    whose claim names an initiator (a person's Run now, an agent's ``cron_trigger``) and
    that admission refuses or ends before it starts, other than on a fire-time denial
    or gate error, is also marked never started (``run_never_started``), so
    ``run_parks_one_shot`` does not park its one-shot.
    With fair admission off this awaits *dispatch* unchanged. A retry inside
    admitted work retains its outer reservation and deadline. Fair admission asks
    *still_allowed* once the run has its slot, before it starts, and False cancels the
    work (``policy_changed``) and starts nothing.
    """
    from kiro_crew.shared_crew.turn_gate import admitted_work

    if admitted_work():
        return await dispatch
    started = False
    gate_refused = False
    gate_error: Exception | None = None

    async def handed_over() -> Any:
        # Admitted work runs in a task of its own; the run's trace root stays its.
        nonlocal started
        trace_turns.adopt_root()
        started = True
        job.run_never_started = False
        return await dispatch

    async def gate_allows(allowed: Callable[[], Awaitable[bool]]) -> ReasonCode | None:
        # The wait for a slot can outlast the policy the run was vetted under.
        nonlocal gate_refused, gate_error
        mark = job.run_never_started
        try:
            if await allowed():
                # The gate's verdict clears the mark; the run has not started yet.
                job.run_never_started = mark
                return None
        except Exception as exc:
            gate_error = exc
        gate_refused = True
        return ReasonCode.POLICY_CHANGED

    # The wait starts nothing; handed_over clears the mark when the run starts.
    if _claimed_initiator(job):
        job.run_never_started = True
    try:
        return await _gate.admit_and_run(
            handed_over(),
            budget_key=cron_run_budget(job),
            session_key=f"cron:{job.id}",
            operation=OperationKind.CRON,
            revalidate=None if still_allowed is None else lambda: gate_allows(still_allowed),
        )
    except _gate.AdmissionRefused as refused:
        reason = refused.admission.reason
        job.last_status = "error"
        job.last_error = (
            f"fair admission refused this run ({reason.value if reason else 'refused'})"
        )
    except _gate.AdmissionEnded as ended:
        # A gate refusal is the gate's to record.
        if not gate_refused:
            job.last_status = "error"
            job.last_error = (
                f"fair admission ended this run before it started ({ended.work.state.value})"
            )
    finally:
        if not started:
            dispatch.close()
    if gate_error is not None:
        # A gate that failed fails the run, as it does before the wait.
        raise gate_error
    logger.info("cron %s: %s", getattr(job, "id", "?"), job.last_error)
    return None


# -- background runs (task runner, workflows) ---------------------------------------

_TASKRUNNER_TERMINAL: dict[str, OperationState] = {
    "completed": OperationState.COMPLETED,
    "done": OperationState.COMPLETED,
    "failed": OperationState.FAILED,
    "cancelled": OperationState.CANCELLED,
}

_WORKFLOW_TERMINAL: dict[str, OperationState] = {
    "finished": OperationState.COMPLETED,
    "failed": OperationState.FAILED,
    "cancelled": OperationState.CANCELLED,
    "paused": OperationState.CANCELLED,
}


def _starting(runner: Any, task_id: str) -> bool:
    """The run is being started, or the restart's adoption sweep may still resume it."""
    for attr in ("_start_ids_in_flight", "_recovery_pending"):
        ids = getattr(runner, attr, None)
        if isinstance(ids, set) and task_id in ids:
            return True
    tasks = getattr(runner, "_tasks", None)
    task = tasks.get(task_id) if isinstance(tasks, dict) else None
    return task is not None and not task.done()


def taskrunner_probe(runner: Any) -> Callable[[str], OperationState | None]:
    def probe(task_id: str) -> OperationState | None:
        runs = getattr(runner, "_runs", None)
        run = runs.get(task_id) if isinstance(runs, dict) else None
        if run is None:
            return OperationState.UNKNOWN_OUTCOME
        status = str(getattr(run, "status", ""))
        if status in ("planned", "paused"):
            if _starting(runner, task_id):
                return None  # execute, retry and a resume pass through these states
            # Neither holds a runtime: an execute cut before it set the run
            # running, or a pause. A later start is new work.
            return OperationState.CANCELLED
        return _TASKRUNNER_TERMINAL.get(status)

    return probe


def workflow_probe(service: Any) -> Callable[[str], OperationState | None]:
    def probe(run_id: str) -> OperationState | None:
        try:
            snap = service.status(run_id)
        except Exception:
            return None
        if not isinstance(snap, dict):
            return OperationState.UNKNOWN_OUTCOME
        return _WORKFLOW_TERMINAL.get(str(snap.get("status") or ""))

    return probe


def _cancel_hook(cancel: Callable[[str], Any]) -> Callable[[AcceptedWork], None]:
    def hook(work: AcceptedWork) -> None:
        run_id = str(work.extra.get("execution_id") or "")
        if not run_id:
            return
        try:
            result = cancel(run_id)
            if inspect.isawaitable(result):
                _hold(asyncio.ensure_future(result))
        except Exception:
            logger.debug("shared crew: cancelling run %s failed", run_id, exc_info=True)

    return hook


async def admit_background_run(
    request: Any,
    *,
    operation: OperationKind,
    session_key: str,
    probe: Callable[[str], OperationState | None] | None,
    cancel: Callable[[str], Any] | None = None,
    body: object = None,
    request_key: bool = True,
) -> _gate.Admission:
    """Admit a background run that starts now or is refused; it never queues here.

    *body* joins the replay digest, so a retry under the same key with a
    different body is an idempotency conflict, as a chat send is.

    *request_key* False keys the admission on a fresh server key instead of the
    request's ``Idempotency-Key``, so it never replays: for a route that already
    de-duplicates its retries itself (the Crew API's ``run_once``).

    The caller starts the run only when admitted, then calls
    ``attach_child(run_id)``; the gate's tick settles the record through
    *probe* and enforces the run deadline through *cancel*.
    """
    service = await _gate.current_service()
    if not service.enabled:
        return _gate.Admission(service, "passthrough")
    if probe is not None:
        service.register_probe(operation, probe)
    if cancel is not None:
        service.register_cancel(operation, _cancel_hook(cancel))
    internal = request.get("internal_auth") is True
    if internal:
        await _gate.attest_internal_session(request)
    # A request with no header gets the same fresh server key: never a replay.
    key_source = request if request_key else None
    admission = await service.admit(
        budget_key=_gate.actor_budget(request, automation=internal),
        session_key=session_key or operation.value,
        operation=operation,
        idempotency_key=_gate.idempotency_key_of(key_source),
        digest=_gate.request_digest(operation.value, session_key, body),
        allow_queue=False,
    )
    if admission.admitted and not admission.replayed and admission.work is not None:
        await service.prepare_principal_slice(admission.work.budget_key)
    return admission


async def admit_app_workflow_run(workflow_service: Any, app: str) -> _gate.Admission:
    """Admit a workflow run an app starts (``apps.workflows_sdk``); it starts now or is refused.

    An app starts its run with no request, so the run is charged to the app's bounded
    system principal, the one :func:`admit_app_spawn` charges, as the operation every
    workflow run takes, with the probe and the deadline cancel
    :func:`admit_background_run` registers. The caller attaches the started run or
    abandons the slot. First use reads config off-loop; disabled admission builds no
    service.
    """
    if _gate.installed_service() is None:
        from kiro_crew.config.sections_shared_crew import load_shared_crew_config

        config = await asyncio.to_thread(load_shared_crew_config)
        if not config.admission_enabled:
            return _gate.Admission(None, "passthrough")
    service = await _gate.current_service()
    if not service.enabled:
        return _gate.Admission(service, "passthrough")
    service.register_probe(OperationKind.WORKFLOW, workflow_probe(workflow_service))
    cancel = getattr(workflow_service, "cancel", None)
    if cancel is not None:
        service.register_cancel(OperationKind.WORKFLOW, _cancel_hook(cancel))
    from kiro_crew.shared_crew.contracts import Principal

    owner = f"app:{app}"[:64]
    admission = await service.admit(
        budget_key=Principal.system(owner).id,
        session_key=owner,
        operation=OperationKind.WORKFLOW,
        idempotency_key="",
        allow_queue=False,
    )
    if admission.admitted and not admission.replayed and admission.work is not None:
        await service.prepare_principal_slice(admission.work.budget_key)
    return admission


def background_replay_response(admission: _gate.Admission, *, execution_key: str = "run_id") -> Any:
    """Return the recorded run, or an accepted receipt while its start is in flight.

    A retry owns neither the original start nor its capacity and must not start,
    attach or abandon it. The work receipt remains available after a failed start.
    """
    from aiohttp import web

    body: dict[str, Any] = {"ok": True, "replayed": True}
    receipt = admission_receipt(admission)
    if receipt is not None:
        body["admission"] = receipt
    work = admission.work
    execution_id = str(work.extra.get("execution_id") or "") if work is not None else ""
    if execution_id:
        body[execution_key] = execution_id
    pending = work is not None and work.state in {
        OperationState.ADMITTED,
        OperationState.QUEUED,
    }
    if pending and not execution_id:
        return web.json_response(body, status=202)
    return web.json_response(body)


__all__ = [
    "background_replay_response",
    "CHAT_AUTHOR_PAYLOAD_KEY",
    "CHAT_CARD_ORIGIN_PAYLOAD_KEY",
    "CHAT_PROMPT_PAYLOAD_KEY",
    "CHAT_ROW_META_PAYLOAD_KEY",
    "CHAT_SEND_ID_PAYLOAD_KEY",
    "QUEUED_WORK_META_KEY",
    "admission_enforced",
    "admit_queued_send",
    "chat_digest",
    "chat_replay",
    "chat_replay_response",
    "explicit_idempotency_key",
    "pending_queue_ids",
    "pending_row_mid",
    "queued_work_ids",
    "refuse_if_slot_closed",
    "stamp_queued_work",
    "admit_app_spawn",
    "admit_app_workflow_run",
    "admit_background_run",
    "admitted_chat_turn",
    "admitted_or_direct",
    "admitted_cron_dispatch",
    "cron_run_budget",
    "run_initiator",
    "cancel_waiting_send",
    "taskrunner_probe",
    "workflow_probe",
    "WORK_ID_HEADER",
    "WORK_STATE_HEADER",
    "admission_headers",
    "admission_pending",
    "admission_receipt",
    "admit_chat_turn",
    "admit_subagent",
    "admitted_scope",
    "mark_admission_pending",
    "slot_work_id",
    "startable_work_id",
    "subagent_cancel",
    "subagent_probe",
]
