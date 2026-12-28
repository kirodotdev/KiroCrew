"""The questions the chats wait on, under the ``que_`` ids the Owner routes serve.

A question is one of two waits the gateway already holds: a question card a tool call
blocks on (``interaction_coordinator``), or a form or link (``chat_turn/elicitation_prompt.py``)
an MCP server sent, or a form some engines ask the agent's own question with. Each tells
this index when it starts to wait and how it ended; the index settles nothing itself.
The card that asks before a browser step runs approves a step, so it is no question here
and stays with the dashboard.

It is kept in memory only. A gateway restart ends the tool call that asked, so an id
from before it names nothing. Of an ended question only its ids, kind, state, times and
chat stay: its text, fields and link go, and an answer never enters this module.

Each start and each end is announced as ``question.requested`` and
``question.resolved`` on the machine owner's instance stream, and on the chat's own
stream when one is open, for a chat ``GET /v1/crew/chats`` lists to the owner
(``crew_api_chat_rows.listed``) and no other, judged again when each is announced.
Both carry ids and state words only.

The index also keeps the one time that says whether a question card may open with no
dashboard: when the machine owner was last sent the whole pending list in one answer
(:func:`note_owner_read`, :func:`owner_read_covers`).

Everything here runs on the event loop; only the write of a line goes to a thread. At
most ``QUEUE_MAX`` question lines wait on the instance stream's chain at once
(``crew_api_chat_list_events.Lines``), and each keeps its question and that chat's slot,
never a copy of a row. Past that a line is dropped, never the question: one line marks
the owner's stream lost, so its readers are told ``410 resync_required`` and read the
list again.
The calls the waits make never raise: a question never fails for its record.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Final

from kiro_crew.dashboard.crew_api_stream_pool import stream_write

logger = logging.getLogger(__name__)

CHOICE: Final = "choice"
FORM: Final = "form"
LINK: Final = "link"
KINDS: Final = (CHOICE, FORM, LINK)

PENDING: Final = "pending"
STATES: Final = (PENDING, "answered", "declined", "expired", "withdrawn")

#: A state and the reason a question ended in it.
Ending = tuple[str, "str | None"]
ANSWERED: Final[Ending] = ("answered", None)
DISMISSED: Final[Ending] = ("declined", "dismissed")
DECLINED: Final[Ending] = ("declined", "declined")
CANCELLED: Final[Ending] = ("declined", "cancelled")
TIMED_OUT: Final[Ending] = ("expired", "timeout")
TURN_CANCELLED: Final[Ending] = ("withdrawn", "turn_cancelled")
SUPERSEDED: Final[Ending] = ("withdrawn", "superseded")
TOOL_CANCELLED: Final[Ending] = ("withdrawn", "tool_cancelled")

#: How a question card's own terminal reason reads here. ``composer`` and ``queued``
#: are a message the person sent in place of an answer.
_CARD_ENDINGS: Final = {
    "answered": ANSWERED,
    "dismissed": DISMISSED,
    "composer": SUPERSEDED,
    "queued": SUPERSEDED,
    "expired": TIMED_OUT,
    "withdrawn": TURN_CANCELLED,
    "tool_cancelled": TOOL_CANCELLED,
}

#: How each reason an elicitation's wait ends for reads here, but ``resolved``.
#: ``app_call_ended`` is ``kas_app_calls.ASK_CALL_ENDED``.
_WAIT_ENDINGS: Final = {
    "window_expired": TIMED_OUT,
    "turn_cancelled": TURN_CANCELLED,
    "stopped": TURN_CANCELLED,
    "app_call_ended": TOOL_CANCELLED,
}

#: A proposal, the approval record's own bound: past it the questions that ended first
#: are dropped, never one that waits.
MAX_ENDED: Final = 1000

#: How long one answer that held the whole pending list lets a question card open. A client
#: reads the list every 20 to 30 seconds, so one missed read does not end it.
OWNER_READ_SECS: Final = 60.0

#: The wall clock of the times served. Tests replace it.
clock: Callable[[], float] = time.time

#: The clock :data:`OWNER_READ_SECS` is measured on. Tests replace it.
monotonic: Callable[[], float] = time.monotonic


@dataclass
class Seen:
    """What one pass over many questions reads once. Good only until it awaits."""

    #: The row of each slot, by its key.
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The slots that hold each transcript, read when an ended question first needs them.
    by_history: dict[str, list[Any]] | None = None


@dataclass
class Question:
    """One question, from the moment it waits."""

    kind: str
    #: The chat's live slot while it waits; let go once it ended.
    slot: Any
    slot_key: str
    history_key: str
    created_at: int
    expires_at: int
    #: What a reader may see of it while it waits; empty once it ended.
    view: dict[str, Any]
    #: A card's ``ask_id``; an elicitation's ACP request id. An engine chose it, at any
    #: length, so it is let go once the question ended.
    request_id: str
    #: The row an elicitation is bound to; empty once it ended.
    mid: str = ""
    #: The future an elicitation's answer resolves, or that of a card whose wait
    #: cancels it.
    future: Any = None
    id: str = field(default_factory=lambda: "que_" + secrets.token_hex(16))
    state: str = PENDING
    ended_reason: str | None = None
    ended_at: int | None = None
    #: The ``chat_`` id its events on the owner's instance stream carry.
    chat: str | None = None
    #: Whether the owner's instance stream was told it started. ``None`` until its line is
    #: reached, and for good when it was dropped or its chat had closed by then: a reader
    #: may know the question from the list.
    #: ``False`` when no reader can know it: its chat was hidden, or no stream is served.
    told: bool | None = None


def _elicitation_ending(question: Question) -> Ending:
    """How an elicitation whose future is done ended, read from the future.

    A Stop settles it in the permission registry's words and marks the id first
    (``turn_stop``). The registry's other words mean what
    ``elicitation_prompt.read_elicitation_answer`` sends the server for them.
    """
    future = question.future
    if question.request_id in getattr(question.slot, "_approval_stopped", ()):
        return TURN_CANCELLED
    if future.cancelled():
        return TIMED_OUT if clock() >= question.expires_at else TURN_CANCELLED
    result = future.result()
    if result == "accept":
        return ANSWERED
    return DECLINED if result in ("decline", "rejected", "rejected_once") else CANCELLED


class QuestionIndex:
    """The questions of one gateway, oldest first."""

    def __init__(self) -> None:
        from kiro_crew.dashboard.crew_api_chat_list_events import Lines

        self._questions: dict[str, Question] = {}
        #: The waiting question of each card's ``ask_id`` and each elicitation's future.
        self._waiting: dict[Any, Question] = {}
        #: The ids of the ended questions, in the order they ended.
        self._ended: deque[str] = deque()
        #: The questions that waited when shutdown stopped the event writes and ended since.
        self.unwritten: list[Question] = []
        #: The question lines waiting on the instance stream's chain.
        self.lines = Lines("question event", _mark_lost)
        #: When the machine owner was last sent the whole pending list in one answer, on
        #: :data:`monotonic`. :func:`note_owner_read` alone sets it.
        self.owner_read_at: float | None = None
        #: Told of each ending once; :func:`gateway_question_index` announces it.
        self.on_end: Callable[[Question], None] = lambda question: None

    def questions(self) -> list[Question]:
        """Every question, oldest first, with the ending of one just settled."""
        for question in list(self._waiting.values()):
            self._observe(question)
        return list(self._questions.values())

    def get(self, question_id: str) -> Question | None:
        question = self._questions.get(question_id)
        if question is not None:
            self._observe(question)
        return question

    def waiting(self) -> list[Question]:
        return list(self._waiting.values())

    def _observe(self, question: Question) -> None:
        """End a question whose future is done and whose waiting call has not woken yet:
        an elicitation something else settled, or a card whose wait was cancelled. A
        settled card is ended by :func:`card_ended`, in its own word."""
        future = question.future
        if question.state != PENDING or future is None or not future.done():
            return
        if question.kind != CHOICE:
            self._end(question, _elicitation_ending(question))
        elif future.cancelled():
            self._end(question, TIMED_OUT if clock() >= question.expires_at else TOOL_CANCELLED)

    def open(self, key: Any, question: Question) -> None:
        self._questions[question.id] = question
        self._waiting[key] = question

    def end(self, key: Any, ending: Ending) -> Question | None:
        """End the question waiting under *key*, or ``None``: the first ending stays."""
        question = self._waiting.get(key)
        if question is None:
            return None
        self._end(question, ending)
        return question

    def _end(self, question: Question, ending: Ending) -> None:
        for key, waiting in list(self._waiting.items()):
            if waiting is question:
                del self._waiting[key]
        question.state, question.ended_reason = ending
        question.ended_at = int(clock())
        question.view = {}
        self._ended.append(question.id)
        while len(self._ended) > MAX_ENDED:
            del self._questions[self._ended.popleft()]
        self.on_end(question)
        question.slot = question.future = None
        question.request_id = question.mid = ""


def gateway_question_index(state: Any) -> QuestionIndex:
    """The gateway's own index, created on the event loop, one per *state*."""
    index = state.__dict__.get("_crew_api_question_index")
    if index is None:
        index = state.__dict__["_crew_api_question_index"] = QuestionIndex()
        index.on_end = functools.partial(_announce_end, state, index)
    return index


# ------------------------------------------------------- what the waits report


def _approves_a_step(questions: list[dict[str, Any]]) -> bool:
    """Whether the card of *questions* takes one of its choices only: the approval of a
    browser step (``browser_card_ask``), not a question."""
    # Imported here: the handlers package imports the coordinator, which imports this.
    from kiro_crew.dashboard.handlers.browser_card_ask import CHOICES_ONLY

    return any(asked.get(CHOICES_ONLY) for asked in questions)


def _given(source: dict[str, Any], *names: str) -> dict[str, str]:
    """Those of *names* that *source* has a text for: a field the agent did not send is
    no key of the view."""
    return {name: str(source[name]) for name in names if source.get(name)}


def card_opened(state: Any, payload: dict[str, Any], expires_at: float, future: Any = None) -> None:
    """The question card of *payload* is on a screen, or opened because the owner read the
    list lately. *future* is given when the card's wait cancels it to end. A step's
    approval is not recorded. *payload* is the one the dashboard is sent: its text is
    redacted and cut already."""
    try:
        if _approves_a_step(payload["questions"]):
            return
        slot = state._slots.get(payload["slot"])
        if slot is None:
            return
        view = {
            **_given(payload.get("brief") or {}, "background", "why_you"),
            "questions": [
                {
                    "id": f"q{number}",
                    "question": str(asked.get("question", "")),
                    "header": str(asked.get("header", "")),
                    "options": [
                        {
                            "label": str(option.get("label", "")),
                            "description": str(option.get("description", "")),
                            **_given(option, "consequence"),
                        }
                        for option in asked.get("options") or []
                    ],
                    "multi_select": bool(asked.get("multiSelect")),
                    **_given(asked, "recommended", "recommended_reason"),
                }
                for number, asked in enumerate(payload["questions"], start=1)
            ],
        }
        ask_id = payload["ask_id"]
        _open(state, ask_id, slot, CHOICE, expires_at, view, ask_id, future=future)
    except Exception as exc:  # noqa: BLE001 - the card never fails for its record
        logger.warning("Crew API question not recorded: %s", type(exc).__name__)


def card_ended(state: Any, ask_id: str, reason: str) -> None:
    """The question card *ask_id* stopped waiting for *reason*, its own word for why."""
    try:
        gateway_question_index(state).end(ask_id, _CARD_ENDINGS.get(reason, TURN_CANCELLED))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Crew API question end not recorded: %s", type(exc).__name__)


def elicitation_opened(
    state: Any, slot: Any, future: Any, request_id: str, meta: dict[str, Any], expires_at: float
) -> None:
    """An MCP server's form or link waits on *future*. *meta* is its card's, whose text
    was redacted for display."""
    try:
        from kiro_crew.agent_sdk.elicitation import ELICITATION_MODE_URL

        view: dict[str, Any] = {
            "message": str(meta.get("message") or ""),
            "mcp_server": meta.get("mcp_server") or None,
            "tool_name": meta.get("tool_name") or None,
            "tool_call_id": meta.get("tool_call_id") or None,
        }
        link = meta.get("mode") == ELICITATION_MODE_URL
        if link:
            view["url"] = str(meta.get("url") or "")
        else:
            view["fields"] = [dict(item) for item in meta.get("fields") or []]
        kind = LINK if link else FORM
        mid = slot.approval_instance(request_id) or ""
        _open(state, future, slot, kind, expires_at, view, request_id, mid=mid, future=future)
    except Exception as exc:  # noqa: BLE001 - the ask never fails for its record
        logger.warning("Crew API question not recorded: %s", type(exc).__name__)


def elicitation_ended(state: Any, future: Any, ending: Ending | None = None) -> None:
    """The elicitation on *future* stopped waiting; *ending* when the caller knows why,
    else read from the future."""
    try:
        index = gateway_question_index(state)
        question = index._waiting.get(future)
        if question is not None:
            index.end(future, ending or _elicitation_ending(question))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Crew API question end not recorded: %s", type(exc).__name__)


def elicitation_wait_ended(state: Any, future: Any, reason: str) -> None:
    """The wait on *future* is over for *reason*, the audit row's word for why. A
    ``resolved`` one was answered, or settled through the permission registry."""
    elicitation_ended(state, future, _WAIT_ENDINGS.get(reason))


def _open(
    state: Any,
    key: Any,
    slot: Any,
    kind: str,
    expires_at: float,
    view: dict[str, Any],
    request_id: str,
    *,
    mid: str = "",
    future: Any = None,
) -> None:
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    question = Question(
        kind=kind,
        slot=slot,
        slot_key=slot.key,
        history_key=str(slot_history_key(slot) or ""),
        created_at=int(clock()),
        expires_at=int(expires_at),
        view=view,
        request_id=request_id,
        mid=mid,
        future=future,
    )
    gateway_question_index(state).open(key, question)
    try:
        _announce_start(state, question)
    except Exception as exc:  # noqa: BLE001 - it waits and can be answered all the same
        logger.warning("Crew API question not announced: %s", type(exc).__name__)


# ------------------------------------------------------------- which chat it is


async def owner_chats(state: Any) -> Any:
    """What :func:`visible_chat` reads the owner's chat list with. Raises what reading
    it raises."""
    from kiro_crew.dashboard.crew_api_chats import _Context

    owner_id = str(getattr(state, "owner_id", "") or "")
    return await asyncio.to_thread(_Context, None, owner_id)


def _slots_of(state: Any, question: Question, seen: Seen) -> list[Any]:
    """The slots *question*'s chat can be in now. A waiting question stays with the slot it
    waits in, and an ended one while that slot keeps its transcript. Otherwise an ended one
    follows its transcript: a chat that was closed and resumed can have another slot name,
    and a workflow's result tab holds the transcript of the chat it came from."""
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    slot = state._slots.get(question.slot_key)
    if question.state == PENDING:
        return [slot]
    if slot is not None and slot_history_key(slot) == question.history_key:
        return [slot]
    if seen.by_history is None:
        seen.by_history = {}
        for each in state._slots.values():
            seen.by_history.setdefault(slot_history_key(each), []).append(each)
    return seen.by_history.get(question.history_key, [])


def visible_chat(
    state: Any, chats: Any, question: Question, seen: Seen | None = None
) -> str | None:
    """The ``chat_`` id of *question*'s chat, or ``None`` when the owner's clients are
    not shown it: the chat list does not hold the chat now, because the chat is closed
    or left out. *chats* is a ``crew_api_chats._Context``. *seen* keeps what was read
    for a caller that asks about many questions without awaiting between them. A
    question whose chat was hidden when it started and is shown now is owed its end from
    here on. On the loop."""
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events
    from kiro_crew.dashboard import crew_api_chat_rows

    seen = Seen() if seen is None else seen
    rows = (_listed_row(state, chats, slot, seen) for slot in _slots_of(state, question, seen))
    if not any(row and row.get("history_key") == question.history_key for row in rows):
        return None
    if question.told is False and state in list_events._SERVED:
        question.told = None
    return crew_api_chat_rows.chat_id(chats.key, question.history_key)


def _listed_row(state: Any, chats: Any, slot: Any, seen: Seen) -> dict[str, Any] | None:
    """The row of the chat in *slot* when the chat list shows it to the owner now.
    *chats* and *seen* as in :func:`visible_chat`."""
    from kiro_crew.dashboard import crew_api_chat_rows

    if slot is None:
        return None
    row = seen.rows.get(slot.key)
    if row is None:
        row = seen.rows[slot.key] = state.serialize_slot(slot)
    if not crew_api_chat_rows.listed(row, slot, chats.is_owner(), shared=chats.shared):
        return None
    return row


# ------------------------------------------- whether the owner reads what waits


def note_owner_read(state: Any, transport: Any) -> None:
    """The machine owner's ``GET`` on *transport* was sent the pending list of every chat,
    whole, in one answer. One whose connection is gone does not count. Call it only for a
    request that passed the owner check, once its answer was written."""
    if transport is not None and not transport.is_closing():
        gateway_question_index(state).owner_read_at = monotonic()


def _owner_read_lately(state: Any) -> bool:
    read_at = gateway_question_index(state).owner_read_at
    return read_at is not None and monotonic() - read_at <= OWNER_READ_SECS


async def owner_read_covers(state: Any, slot_key: str, questions: list[dict[str, Any]]) -> bool:
    """Whether the machine owner was sent the whole pending list in one answer in the last
    :data:`OWNER_READ_SECS`, and the chat list shows the owner the chat of *slot_key*.
    Never for a card of *questions* that approves a step: the list does not hold it.
    Never raises."""
    try:
        if _approves_a_step(questions) or not _owner_read_lately(state):
            return False
        chats = await owner_chats(state)
        # Nothing awaits from here: the read may have become too old, or the chat may
        # have been hidden, during the await above.
        slot = state._slots.get(slot_key)
        return _owner_read_lately(state) and _listed_row(state, chats, slot, Seen()) is not None
    except Exception as exc:  # noqa: BLE001 - an unanswered check opens no card
        logger.warning("Crew API question reader not judged: %s", type(exc).__name__)
        return False


# -------------------------------------------------------------------- the events


def _mark_lost() -> None:
    """Tell the owner's readers to read the list again. Blocks."""
    from kiro_crew.dashboard import crew_api_instance_events as instance_events

    instance_events.gateway_instance_log().lost(instance_events.OWNER_STREAM)


def _announce_start(state: Any, question: Question) -> None:
    from kiro_crew.dashboard import crew_api_chat_events
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events
    from kiro_crew.dashboard.crew_api_event_records import QUESTION_REQUESTED

    if state in list_events._SERVED:
        # The slot tells a hidden chat from one that closed before the line is reached.
        write = functools.partial(_write_requested, state, question, question.slot)
        gateway_question_index(state).lines.put(state, write, on_loop=True)
    else:
        question.told = False
    crew_api_chat_events.question_event(
        state, question.slot, QUESTION_REQUESTED, question_id=question.id, kind=question.kind
    )


async def _write_requested(state: Any, question: Question, slot: Any) -> None:
    """Write ``question.requested`` when the chat list shows the chat now. One gone since
    it asked is not named, and its reader is owed the end as for a dropped line."""
    from kiro_crew.dashboard.crew_api_event_records import QUESTION_REQUESTED

    chats = await owner_chats(state)
    question.chat = visible_chat(state, chats, question)
    if question.chat is None:
        if not _slot_listed(state, chats, slot):
            question.told = False
        return
    # Set first: a line that fails to be written still owes its reader the end.
    question.told = True
    data = {"chat": question.chat, "question_id": question.id, "kind": question.kind}
    await stream_write(_write, QUESTION_REQUESTED, data)


def _slot_listed(state: Any, chats: Any, slot: Any) -> bool:
    """Whether the chat list lists the chat of *slot* to the owner, read from the slot
    itself: its tab may be closed. *chats* as in :func:`visible_chat`."""
    from kiro_crew.dashboard import crew_api_chat_rows

    row = state.serialize_slot(slot)
    return crew_api_chat_rows.listed(row, slot, chats.is_owner(), shared=chats.shared)


def _write(kind: str, data: dict[str, Any]) -> None:
    """One line on the owner's instance stream. Blocks."""
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events
    from kiro_crew.dashboard import crew_api_instance_events as instance_events

    keys = (instance_events.OWNER_STREAM,)
    instance_events.gateway_instance_log().prepare_if_open(keys)
    list_events._write(kind, keys, **data)


def _announce_end(state: Any, index: QuestionIndex, question: Question) -> None:
    from kiro_crew.dashboard import crew_api_chat_events
    from kiro_crew.dashboard import crew_api_chat_list_events as list_events
    from kiro_crew.dashboard.crew_api_event_records import QUESTION_RESOLVED

    try:
        ending = {"question_id": question.id, "state": question.state}
        if question.ended_reason is not None:
            ending["ended_reason"] = question.ended_reason
        if state in list_events._SERVED:
            write = functools.partial(_write_resolved, state, question, question.slot, ending)
            index.lines.put(state, write, on_loop=True)
        elif question.told is not False:
            # Its start may still be queued to be written.
            index.unwritten.append(question)
        crew_api_chat_events.question_event(state, question.slot, QUESTION_RESOLVED, **ending)
    except Exception as exc:  # noqa: BLE001 - an answer never fails for its event
        logger.warning("Crew API question end not announced: %s", type(exc).__name__)


async def _write_resolved(
    state: Any, question: Question, slot: Any, ending: dict[str, Any]
) -> None:
    """Write ``question.resolved``. A question whose start was told gets it unless its
    chat is hidden now: ``chat.closed`` tells its reader that. One whose start was not
    told gets it only while the list shows its chat; when it does not and a reader may
    know the question from the list, the stream is marked lost and names nothing."""
    from kiro_crew.dashboard.crew_api_event_records import QUESTION_RESOLVED

    chats = await owner_chats(state)
    if question.told:
        chat = question.chat if _slot_listed(state, chats, slot) else None
    else:
        chat = visible_chat(state, chats, question)
    if chat is not None:
        await stream_write(_write, QUESTION_RESOLVED, {"chat": chat, **ending})
    elif question.told is None:
        await stream_write(_mark_lost)


def unfinished(state: Any) -> bool:
    """Whether a reader of the owner's stream may know a question whose end was not
    written when shutdown stopped the event writes. The stream then keeps its open
    marker, so its readers are told ``410 resync_required`` after the restart."""
    index = getattr(state, "__dict__", {}).get("_crew_api_question_index")
    if index is None:
        return False
    return any(question.told is not False for question in [*index.unwritten, *index.waiting()])
