"""Fair admission for every chat turn, wherever it starts.

``POST /api/chat`` admits its turn before the user row is written. Every other
producer of a chat turn (the queue drain, regenerate, rewind, thread replies,
channel transports, app agents, nudges, the OpenAI shim and more) reaches the
same ``_run_chat`` without a request in hand. Its exit guard calls
:func:`gate_turn`, so all of them pass through one admission check.

* A turn already running inside admitted work (a chat send, a cron dispatch)
  is not admitted twice: :func:`mark_admitted` binds the work id in a context
  variable the admitted task inherits.
* A nested turn (``_prompt_depth > 0``) runs inside its parent's admission.
* With fair admission off, the turn runs without building a service.

The budget is the turn's initiator. A producer that knows the person sets it
with :func:`initiated_by` (the queue drain reads the queued entry's server
stamped author). An automation actor (``app``, ``cron``, ``gateway``, ...) is
charged to the bounded automation principal. Anything else is the bounded
Unknown bucket: unattributed work is never charged to an unlimited account.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import logging
from typing import Any, Awaitable, Callable, Coroutine, Iterable, Iterator, Mapping, TypeVar

from kiro_crew.metrics.feature_usage import record_channel_message
from kiro_crew.metrics.usage_attrs import TRIGGER_MONITOR, TRIGGER_USER, set_current_trigger
from kiro_crew.shared_crew import admission_entry
from kiro_crew.shared_crew import admission_gate as _gate
from kiro_crew.shared_crew import admission_parked as _parked
from kiro_crew.shared_crew.admission import OperationKind, ReasonCode
from kiro_crew.shared_crew.contracts import Principal
from kiro_crew.shared_crew.work_store import new_work_id

logger = logging.getLogger(__name__)

T = TypeVar("T")

_ADMITTED_WORK: contextvars.ContextVar[str] = contextvars.ContextVar(
    "shared_crew_admitted_work", default=""
)
_INITIATOR: contextvars.ContextVar[str] = contextvars.ContextVar(
    "shared_crew_turn_initiator", default=""
)
_IN_CHANNEL_TURN: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "shared_crew_in_channel_turn", default=False
)
_QUEUED_WORK: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "shared_crew_queued_work", default=()
)
#: The queue ids of the drained entries, so the transcript can find their rows.
_QUEUED_ENTRY_IDS: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "shared_crew_queued_entry_ids", default=()
)
#: The drained entries were all people's own sends (none restored), so a turn
#: admitted afresh for them waits while its chat is open, as their parked work did.
_QUEUED_BY_PERSON: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "shared_crew_queued_by_person", default=False
)

#: Turn actors that are a person. Every other recorded actor is automation.
_PERSON_ACTORS = frozenset({"", "user"})

#: Error-row CSS class, shared with the runner's own failure rows.
_ERROR_CLS = "msg msg-err"

#: Turn outcomes (``metrics.turns.turn_outcome``) that settle the work ``failed``.
_FAULT_OUTCOMES = frozenset({"error", "timeout", "stall_exhausted"})

#: Slot or session key -> (principal, task) of each turn running outside admitted
#: work (fair admission off), the newest last. Admitted work is stopped through the admission
#: service; this is how a removed person's unadmitted turn is found. In memory.
_UNADMITTED_RUNNING: dict[str, list[tuple[str, asyncio.Task[Any] | None]]] = {}


@contextlib.contextmanager
def _running_unadmitted(slot_key: str, principal_id: str) -> Iterator[None]:
    entry = (principal_id, asyncio.current_task())
    _UNADMITTED_RUNNING.setdefault(slot_key, []).append(entry)
    try:
        yield
    finally:
        # Turns of one key can overlap and end in any order: each takes out only itself.
        left = [e for e in _UNADMITTED_RUNNING.get(slot_key, ()) if e is not entry]
        if left:
            _UNADMITTED_RUNNING[slot_key] = left
        else:
            _UNADMITTED_RUNNING.pop(slot_key, None)


def unadmitted_slots(principal_ids: Iterable[str]) -> list[str]:
    """The keys running a turn charged to one of *principal_ids* outside admitted work."""
    wanted = frozenset(principal_ids)
    return [
        key
        for key, running in list(_UNADMITTED_RUNNING.items())
        if any(pid in wanted for pid, _t in running)
    ]


def cancel_unadmitted(key: str) -> bool:
    """Cancel the newest turn under *key* that runs in no chat slot (a thread or side reply)."""
    running = _UNADMITTED_RUNNING.get(key)
    task = running[-1][1] if running else None
    if task is None or task.done():
        return False
    task.cancel()
    return True


async def cancel_waiting_channel_turns(session_key: str, owner: str) -> int:
    """End *owner*'s channel messages waiting for admission on *session_key*, as a Stop.

    The session manager records a Stop only for a key with a live session, and
    a chat's first message has none while it waits, so the Stop reaches the
    waiting work itself: it ends at once, ``cancelled_by_user``, never runs and
    gets no capacity note. *owner* is the caller's queue token
    (``messaging.queue_drain.owner_token``): on a shared key (a unified DM, a
    group) only the caller's own waiting messages end, as only their queued
    entries are cleared. ``""`` ends nothing. How many it ended.
    """
    return await admission_entry.cancel_waiting_channel_turns(session_key, owner)


@contextlib.contextmanager
def mark_admitted(work_id: str) -> Iterator[None]:
    """Run the enclosed task creation as admitted work *work_id*."""
    token = _ADMITTED_WORK.set(work_id)
    try:
        yield
    finally:
        _ADMITTED_WORK.reset(token)


@contextlib.contextmanager
def independent_turn() -> Iterator[None]:
    """Dispatch a successor without its predecessor's admission or channel re-entry.

    Wrap task creation, not genuinely nested work inside the current turn.
    Other context (privacy, routing and tracing) is kept; the caller's marks
    are restored even if dispatch fails.
    """
    admitted = _ADMITTED_WORK.set("")
    initiator = _INITIATOR.set("")
    queued = _QUEUED_WORK.set(())
    entry_ids = _QUEUED_ENTRY_IDS.set(())
    by_person = _QUEUED_BY_PERSON.set(False)
    channel = _IN_CHANNEL_TURN.set(False)
    try:
        yield
    finally:
        _IN_CHANNEL_TURN.reset(channel)
        _QUEUED_BY_PERSON.reset(by_person)
        _QUEUED_ENTRY_IDS.reset(entry_ids)
        _QUEUED_WORK.reset(queued)
        _INITIATOR.reset(initiator)
        _ADMITTED_WORK.reset(admitted)


@contextlib.contextmanager
def initiated_by(principal_id: str) -> Iterator[None]:
    """Charge turns started inside the block to *principal_id*."""
    token = _INITIATOR.set(principal_id)
    try:
        yield
    finally:
        _INITIATOR.reset(token)


@contextlib.contextmanager
def queued_work(entries: Iterable[Mapping[str, Any]]) -> Iterator[None]:
    """Start the turn created inside the block as the parked work *entries* carry.

    A message sent to a busy session was accepted then as parked work
    (``admission_entry.admit_queued_send``); the drain's turn runs as that work
    rather than being admitted a second time.
    """
    entries = list(entries)
    work_ids = admission_entry.queued_work_ids(entries)
    # Their entries left the queue for this turn, not for a cancel: keep the work.
    _parked.note_handed_off(_gate.installed_service(), work_ids)
    token = _QUEUED_WORK.set(tuple(work_ids))
    ids = _QUEUED_ENTRY_IDS.set(
        tuple(e["id"] for e in entries if isinstance(e.get("id"), str) and e["id"])
    )
    person = _QUEUED_BY_PERSON.set(bool(_queued_people(entries)))
    try:
        yield
    finally:
        _QUEUED_BY_PERSON.reset(person)
        _QUEUED_ENTRY_IDS.reset(ids)
        _QUEUED_WORK.reset(token)


def queued_initiator(entries: Iterable[Mapping[str, Any]]) -> str:
    """The budget of the one person every live queue entry names as its author, else ``""``."""
    authors = _queued_people(entries)
    return authors.pop() if len(authors) == 1 else ""


def _queued_people(entries: Iterable[Mapping[str, Any]]) -> set[str]:
    """The budgets of the people who wrote *entries*; empty unless every one is a live person's."""
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY
    from kiro_crew.shared_crew.attribution import is_person, message_author
    from kiro_crew.shared_crew.identity import budget_id

    authors: set[str] = set()
    for entry in entries:
        if entry.get(RESTORED_QUEUE_KEY):
            return set()
        meta = entry.get("meta")
        author = message_author(meta if isinstance(meta, Mapping) else None)
        if not is_person(author):
            return set()
        authors.add(budget_id(author.id))
    return authors


def admission_active() -> bool:
    """Whether the installed admission service enforces fair admission. No I/O.

    Reflects config as of the service's last refresh; a caller that can await
    uses :func:`admission_on`, which picks up a config change itself.
    """
    service = _gate.installed_service()
    return service is not None and service.enabled


async def admission_on() -> bool:
    """Whether fair admission is on, re-reading config when it is due.

    The gateway builds its service at start (``session_restore``, before the
    restored parked sends drain); from then on every call refreshes it from
    config at most every few seconds, so enabling or disabling admission by
    config takes effect at the next turn. A process that never built one (a
    unit test, a CLI process) is off.
    """
    if _gate.installed_service() is None:
        return False
    service = await _gate.current_service()
    return service.enabled


def in_channel_turn() -> bool:
    """Whether the caller already runs inside :func:`run_channel_turn`."""
    return _IN_CHANNEL_TURN.get()


def capacity_note(reason: object) -> str:
    """The one-line answer a refused message gets on its own surface."""
    raw = str(getattr(reason, "value", reason) or "capacity")
    if raw == ReasonCode.ACCESS_REMOVED.value:
        return "This message did not start: its sender no longer has access to this Crew."
    label = raw.replace("_", " ")
    return f"This message did not start: Crew capacity ({label}). Try again later."


def admitted_work() -> str:
    return _ADMITTED_WORK.get()


def turn_budget(kwargs: Mapping[str, Any], initiator: str = "") -> str:
    """The budget key a turn with these ``_run_chat`` keywords is charged to."""
    if initiator:
        return initiator
    actor = kwargs.get("_turn_actor") or ""
    if actor not in _PERSON_ACTORS or kwargs.get("_synthetic_payload") is True:
        return _gate.AUTOMATION_PRINCIPAL.id
    return Principal.unknown().id


def turn_failure(stop_reason: str | None, new_rows: Iterable[object]) -> str:
    """Why a turn that returned normally failed, or ``""`` when it did not.

    *stop_reason* is the terminal event's stop reason, or None when the turn
    reached no terminal event. With one, a fault outcome is a failure. Without
    one, the turn failed when it wrote an error row (a runtime that could not
    start, a dead transport); a local command with no row is not a failure.
    """
    from kiro_crew.metrics.turns import turn_outcome

    if stop_reason is not None:
        outcome = turn_outcome(stop_reason)
        return f"turn ended: {outcome}" if outcome in _FAULT_OUTCOMES else ""
    for row in new_rows:
        if isinstance(row, Mapping) and row.get("role") == "error":
            return "turn ended on an error with no terminal event"
    return ""


def _rows_since(slot: Any, start_total: int) -> list[object]:
    messages = getattr(slot, "messages", None)
    total = getattr(slot, "total_messages", None)
    if not isinstance(messages, list) or not isinstance(total, int):
        return []
    added = total - start_total
    return list(messages[-added:]) if added > 0 else []


def _judge_turn(
    slot: Any, work_id: str, start_total: int, stop_reason: Callable[[], str | None] | None
) -> None:
    """Report a failed or cancelled turn to its admitted work before settlement."""
    if not work_id or stop_reason is None:
        return
    from kiro_crew.metrics.turns import turn_outcome

    try:
        reason = stop_reason()
        detail = turn_failure(reason, _rows_since(slot, start_total))
    except Exception:  # noqa: BLE001 -- judging is best effort; the turn already ended
        logger.debug("shared crew: could not judge a turn's outcome", exc_info=True)
        return
    service = _gate.installed_service()
    if service is not None:
        if turn_outcome(reason) == "cancelled":
            service.note_cancelled(work_id)
        elif detail:
            service.note_failure(work_id, detail)


def _note_not_started(slot: Any, reason: ReasonCode | None) -> str:
    note = "⚠ " + capacity_note(reason or ReasonCode.CREW_ACTIVE_LIMIT)
    try:
        slot.append("error", note, _ERROR_CLS)
    except Exception:  # noqa: BLE001 -- the note is best effort
        logger.debug("shared crew: could not note an unstarted turn", exc_info=True)
    return note


def note_turn_opener(slot: Any, turn_kwargs: Mapping[str, Any]) -> None:
    """Mark whose request *slot*'s dispatched turn answers, from its dispatch on.

    ``turn_entry._turn_open`` sets the same mark, but only after the admission wait. A
    dispatcher whose message has just left the queue or the composer sets it itself, so
    no moment is left in which the message is in neither place.
    """
    slot._turn_person_asked = bool(
        turn_kwargs.get("_directive_user_origin")
        and not turn_kwargs.get("_directive_channel_origin")
    )


def note_admission_ended(slot: Any, admission: _gate.Admission) -> None:
    """A dispatched chat turn whose admission ended before it ran (expiry, refusal).

    Marks the dispatch unstarted, so its done callback hands the slot's queue off
    and ends the chat cycle (``turn_dispatch.mark_turn_unstarted``), and tells the
    sender why unless a person stopped it.
    """
    from kiro_crew.dashboard.turn_dispatch import mark_turn_unstarted

    mark_turn_unstarted(slot)
    work = admission.work
    reason = work.reason if work is not None else None
    if reason not in (ReasonCode.CANCELLED_BY_USER, ReasonCode.ACCESS_REMOVED):
        _note_not_started(slot, reason)


def session_stop_count(state: Any, slot: Any) -> Callable[[], int]:
    """A reader of the Stop count of the session *slot* is keyed to now.

    The key is fixed here, so a rebinding later does not move the count read. A
    state with no session manager reads 0, as a manager with no count does.
    """
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.messaging.dispatch import session_stop_generation

    key = effective_session_key(slot) or slot.key
    return lambda: session_stop_generation(getattr(state, "sessions", None), key)


async def admit_turn(
    *,
    budget_key: str,
    session_key: str,
    text: str,
    operation: OperationKind = OperationKind.CHAT_TURN,
    wait_while: Callable[[], bool] | None = None,
) -> _gate.Admission | None:
    """Admit one turn charged to *budget_key*; None when it runs unadmitted.

    None means fair admission is off (config re-read through
    :func:`admission_on`), or the caller already runs inside admitted work.
    """
    if _ADMITTED_WORK.get() or not await admission_on():
        return None
    service = await _gate.current_service()
    admission = await service.admit(
        budget_key=budget_key,
        session_key=session_key,
        operation=operation,
        idempotency_key="srv-" + new_work_id(),
        digest=_gate.request_digest(operation.value, session_key, text),
        request_bytes=len(text.encode("utf-8", "replace")),
        wait_while=wait_while,
    )
    return None if admission.passthrough else admission


async def gate_turn(
    state: Any,
    slot: Any,
    message: object,
    kwargs: Mapping[str, Any],
    run: Callable[[], Coroutine[Any, Any, None]],
    *,
    stop_reason: Callable[[], str | None] | None = None,
) -> None:
    """Run *run()* as one admitted chat turn, or note why it did not start.

    Both marks are consumed here, in the turn's own task: a task the turn
    creates later (the queue drain starting the next entry) copies this
    context, and must face admission itself rather than inherit this turn's.
    *stop_reason* reads the turn's terminal stop reason once it returned (None
    for no terminal event); a failed turn settles its work ``failed``.
    """
    admitted = _ADMITTED_WORK.get()
    initiator = _INITIATOR.get()
    parked = list(_QUEUED_WORK.get())
    queue_ids = _QUEUED_ENTRY_IDS.get()
    by_person = _QUEUED_BY_PERSON.get()
    _ADMITTED_WORK.set("")
    _INITIATOR.set("")
    _QUEUED_WORK.set(())
    _QUEUED_ENTRY_IDS.set(())
    _QUEUED_BY_PERSON.set(False)
    nested = int(kwargs.get("_prompt_depth") or 0) > 0
    if not nested:  # Before the first await: a close can run during any of them.
        note_turn_opener(slot, kwargs)
    if admitted or nested:
        start_total = getattr(slot, "total_messages", 0)
        await run()
        if not nested:
            _judge_turn(slot, admitted, start_total, stop_reason)
        return
    from kiro_crew.dashboard import turn_credit_cap
    from kiro_crew.dashboard.chat_slack import slot_is_live
    from kiro_crew.dashboard.chat_utils import effective_session_key

    def _refused(reason: ReasonCode | None) -> None:
        # A capped request whose own turn never runs answers with why.
        turn_credit_cap.note_not_started(slot, kwargs, _note_not_started(slot, reason))

    budget = turn_budget(kwargs, initiator)
    text = message if isinstance(message, str) else ""
    admission = await _start_parked(parked, admission_entry.chat_digest(slot.key, text), budget)
    if admission is None:
        admission = await admit_turn(
            budget_key=budget,
            session_key=effective_session_key(slot) or slot.key,
            text=text,
            # A person's drained messages (re-admitted after a merge was dropped)
            # wait while their chat is open; every other turn keeps the expiry.
            wait_while=(lambda: slot_is_live(state, slot)) if by_person else None,
        )
    if admission is None:
        from kiro_crew.shared_crew import access_set

        if access_set.principal_removed(budget):
            # Removed while this turn waited (a queued follow-up being drained).
            _refused(ReasonCode.ACCESS_REMOVED)
            return
        with _running_unadmitted(slot.key, budget):
            await run()
        return
    if admission.rejected:
        _refused(admission.reason)
        return

    def _ended() -> None:
        work = admission.work
        reason = work.reason if work is not None else None
        if reason is not ReasonCode.CANCELLED_BY_USER:
            _refused(reason)
        state.push_slots_update()

    async def _judged() -> None:
        work_id, start_total = admitted_work(), getattr(slot, "total_messages", 0)
        await run()
        _judge_turn(slot, work_id, start_total, stop_reason)

    await admission_entry.admitted_chat_turn(
        slot.key,
        admission,
        _judged(),
        still_live=lambda: slot_is_live(state, slot),
        on_ended=_ended,
        # An agent-started turn is left out: its cycle already runs natively, and
        # only its own open stream can cancel it (the dispatch gate's Stop branch).
        stop_count=(
            None if kwargs.get("_agent_started") is True else session_stop_count(state, slot)
        ),
        queue_ids=queue_ids,
        row_mid=_row_mid(kwargs.get("_current_message")),
    )


def _row_mid(row: object) -> str:
    """*row*'s ``meta.mid``, or ``""``: the drain hands the turn its row as ``_current_message``."""
    meta = row.get("meta") if isinstance(row, dict) else None
    mid = meta.get("mid") if isinstance(meta, dict) else None
    return mid if isinstance(mid, str) else ""


async def _start_parked(
    work_ids: list[str], digest: str, budget_key: str
) -> _gate.Admission | None:
    """The parked work a drained turn runs as, or None to admit it afresh."""
    if not work_ids or not await admission_on():
        return None
    service = await _gate.current_service()
    return await service.start_parked(work_ids, (digest, budget_key))


async def run_admitted(
    work: Coroutine[Any, Any, T],
    *,
    session_key: str,
    text: str = "",
    budget_key: str = "",
    automation: bool = False,
    operation: OperationKind = OperationKind.CHAT_TURN,
    refused: Callable[[ReasonCode | str | None], Any] | None = None,
    stop_key: str = "",
    owner: str = "",
) -> T | None:
    """Run *work* (model work that starts a runtime of its own) as one admitted turn.

    For the entry points that do not reach ``_run_chat``: side chat, thread
    replies, the hooks agent, a remote crew turn, dashboard channel agents,
    app background spawns. Charged to *budget_key*, else the initiator a
    producer set with :func:`initiated_by`, else automation (*automation*) or
    the bounded Unknown bucket. Inside admitted work, or with fair admission
    off, *work* runs unchanged. A refused or unstarted turn never runs: *work*
    is closed, *refused* (sync or async) is told why, and this returns None.
    A *stop_key* with a non-empty *owner* (a person's channel message) makes
    the wait stoppable: that owner's Stop on that key while the turn waits
    (:func:`cancel_waiting_channel_turns`) ends it unstarted,
    ``cancelled_by_user``.
    """
    budget = budget_key or _INITIATOR.get()
    if not budget:
        budget = _gate.AUTOMATION_PRINCIPAL.id if automation else Principal.unknown().id

    async def _tell(reason: ReasonCode | str | None) -> None:
        if refused is None:
            return
        try:
            result = refused(reason)
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001 -- the note is best effort
            logger.debug("shared crew: refusal note failed", exc_info=True)

    # Imported here: the task queue is optional and stays unloaded at route setup.
    from kiro_crew.taskq.store import TaskStoreUnavailable

    try:
        admission = await admit_turn(
            budget_key=budget, session_key=session_key, text=text, operation=operation
        )
    except TaskStoreUnavailable:
        work.close()
        await _tell(_gate.TASK_STORE_UNAVAILABLE_CODE)
        return None
    if admission is None:
        from kiro_crew.shared_crew import access_set

        if access_set.principal_removed(budget):
            work.close()
            await _tell(ReasonCode.ACCESS_REMOVED)
            return None
        with _running_unadmitted(session_key, budget):
            return await work

    if admission.rejected:
        work.close()
        await _tell(
            _gate.TASK_STORE_UNAVAILABLE_CODE if admission.store_unavailable else admission.reason
        )
        return None
    release: Callable[[], None] = lambda: None
    revalidate: Callable[[], Awaitable[ReasonCode | None]] | None = None
    if stop_key and owner:
        release = admission_entry.hold_waiting_channel_turn(stop_key, owner, admission)

        async def _starting() -> ReasonCode | None:
            # The wait is over and the turn starts: no Stop may cancel it as waiting.
            release()
            return None

        revalidate = _starting

    try:
        return await admission.run(work, revalidate=revalidate)
    except _gate.AdmissionEnded as ended:
        await _tell(ended.work.reason)
        return None
    finally:
        release()


class TurnRefused(RuntimeError):
    """Fair admission refused (or ended unstarted) a turn run by :func:`run_admitted_or_raise`."""

    def __init__(self, reason: ReasonCode | str | None) -> None:
        super().__init__(capacity_note(reason or ReasonCode.CREW_ACTIVE_LIMIT))
        self.reason = reason


async def run_admitted_or_raise(
    work: Coroutine[Any, Any, T],
    *,
    session_key: str,
    text: str = "",
    budget_key: str = "",
    automation: bool = False,
    operation: OperationKind = OperationKind.CHAT_TURN,
) -> T:
    """:func:`run_admitted` for a caller whose failure path is an exception.

    Raises :class:`TurnRefused` (a ``RuntimeError`` naming the limit) when the
    turn was refused or ended before it ran; *work* never ran.
    """
    reasons: list[ReasonCode | str | None] = []
    result = await run_admitted(
        work,
        session_key=session_key,
        text=text,
        budget_key=budget_key,
        automation=automation,
        operation=operation,
        refused=reasons.append,
    )
    if reasons:
        raise TurnRefused(reasons[0])
    return result  # type: ignore[return-value]


async def run_channel_turn(
    *,
    session_key: str,
    text: str,
    automation: bool,
    run: Callable[[], Coroutine[Any, Any, T]],
    refused: Callable[[ReasonCode | str | None], Coroutine[Any, Any, T]],
    owner: str,
    stop_key: str = "",
) -> T:
    """Run one channel transport turn through admission.

    A channel sender has no Shared Crew principal, so a person's message is
    charged to the bounded Unknown bucket and a monitor wake to automation.
    *refused* answers a turn that was refused or ended before it ran. A
    person's message that waits ends unstarted, ``cancelled_by_user``, when
    its sender's Stop names *stop_key* (*session_key* when empty) during the
    wait (:func:`cancel_waiting_channel_turns`). *owner* is the token the
    channel's Stop path builds for that sender
    (``messaging.queue_drain.owner_token``); REQUIRED, and a caller that
    cannot name its sender passes ``""``, which no Stop reaches. A monitor
    wake is never stopped this way.
    """
    # Imported here: a gateway with no scheduler loads this module too.
    from kiro_crew.cron_service import run_mode

    # A conversation that resumed a dashboard chat runs its turns under that chat's key and
    # passes no turn of the chat. Its words end what a routine lent there as they arrive.
    run_mode.take_back(session_key)

    async def _inside() -> T:
        run_mode.taken_over(session_key)
        token = _IN_CHANNEL_TURN.set(True)
        # Admission let the message start a turn. Counted here, once admission
        # has decided and before the turn runs, so a turn that later fails is
        # still a received, admitted message. Who started it is declared for a
        # backend session the turn opens.
        record_channel_message(session_key, admitted=True, automation=automation)
        set_current_trigger(TRIGGER_MONITOR if automation else TRIGGER_USER)
        try:
            return await run()
        finally:
            _IN_CHANNEL_TURN.reset(token)

    reasons: list[ReasonCode | str | None] = []
    result = await run_admitted(
        _inside(),
        session_key=session_key,
        text=text,
        budget_key=_gate.AUTOMATION_PRINCIPAL.id if automation else Principal.unknown().id,
        operation=OperationKind.CHANNEL_TURN,
        refused=reasons.append,
        stop_key="" if automation else stop_key or session_key,
        owner="" if automation else owner,
    )
    if reasons:
        record_channel_message(session_key, admitted=False, automation=automation)
        return await refused(reasons[0])
    return result  # type: ignore[return-value]


async def run_slack_message(
    handle_message: Callable[..., Coroutine[Any, Any, None]], args: Mapping[str, Any]
) -> None:
    """Run one native Slack message (``slack.handler.handle_message``) through admission.

    *args* are the handler's own keyword arguments; the handler re-enters with
    them inside the admitted run. A refused message gets a reply in its thread.
    """
    # Imported here: this module loads no channel module at import time.
    from kiro_crew.slack.events_queue import _entry_owner

    slack = args["slack"]
    channel = args["channel"]
    reply_ts = args.get("thread_ts") or args["msg_ts"]
    linked = getattr(args.get("sessions"), "get_session_for_thread", None)

    async def _refused(reason: ReasonCode | str | None) -> None:
        if reason is ReasonCode.CANCELLED_BY_USER:
            # Stopped by a person while it waited: not a capacity refusal.
            return
        try:
            await slack.post_message(channel, capacity_note(reason), reply_ts)
        except Exception:  # noqa: BLE001 -- the note is best effort
            logger.debug("shared crew: slack capacity note failed", exc_info=True)

    await run_channel_turn(
        session_key=f"slack:{reply_ts}",
        text=str(args.get("text") or ""),
        automation=False,
        run=lambda: handle_message(**args),
        refused=_refused,
        # The token ``!stop`` and the queue name this sender by.
        owner=_entry_owner(args["user_id"], channel),
        # ``!stop`` names the session the thread is linked to, else the thread.
        stop_key=(linked(reply_ts) if callable(linked) else None) or f"slack:{reply_ts}",
    )


__all__ = [
    "admission_active",
    "admission_on",
    "admit_turn",
    "admitted_work",
    "cancel_waiting_channel_turns",
    "capacity_note",
    "in_channel_turn",
    "independent_turn",
    "gate_turn",
    "initiated_by",
    "mark_admitted",
    "note_admission_ended",
    "note_turn_opener",
    "queued_initiator",
    "queued_work",
    "TurnRefused",
    "run_admitted",
    "run_admitted_or_raise",
    "run_channel_turn",
    "run_slack_message",
    "session_stop_count",
    "turn_budget",
    "turn_failure",
    "cancel_unadmitted",
    "unadmitted_slots",
]
