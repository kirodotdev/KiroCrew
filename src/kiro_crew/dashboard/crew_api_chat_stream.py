"""``GET /v1/crew/chats/{chat_id}/stream``: the running turn of one of the user's
dashboard chats, as Server-Sent Events of the Responses subset.

Nothing here is stored. The gateway keeps one record per running turn in memory, at
seams the turn already passes once each:

* :func:`open_turn` where the turn's crew-log turn opens (``turn/started``, in
  ``turn_dispatch_gates``), just before ``chat.turn.started`` is queued, so a reader
  told of a turn start finds its record;
* :func:`note_text` where reply text reaches the ``chat_chunk`` wire
  (``stream_chunks._on_text_chunk`` and ``turn_reply_seams._emit_wire``), with the
  text the wire frame carries, already redacted by the live stream redactor; or
  its redacted tail kept at a steer or abnormal end (``turn_reply_seams._drop_wire_tail``),
  which tabs recover from the saved row without another wire frame;
* :func:`note_given_back` where a run held at a tool call or approval boundary goes
  back on the row it was cut from (``segment_flush._give_back_run``): open tabs get
  it as a row patch, and stream readers on the slot's queue as a ``chunk``;
* :func:`cut` where a text segment ends (``segment_flush._flush_segment``);
* :func:`drop` where the turn withdraws the open segment's streamed text: a model
  fallback after a refusal (``session_events._on_model_fallback``), a clear
  (``session_events._keep_cleared_turns``), an agent switch
  (``session_events._on_agent_switched``) and ``/compact``'s streamed notice
  (``slash_commands._turn_compact_command``); refused text put back at the turn's
  end comes back as text (``session_events._restore_refused_text``);
* :func:`close_turn` right after the turn's end frame (``queue_cycle``,
  ``announce_turn_end``), with its result.

:func:`open_turn` also keeps the ``meta.mid`` of the last row the chat held when the turn
opened, until :func:`close_turn`; :func:`turn_start` reads it for
``crew_api_chat_items``, which leaves the running turn's own rows out.

The window rows and the slot's delivery queue (``_pending``) are never read: chunk
rows leave the window when their segment ends, and the queue belongs to the one
reader that drains it. Each seam call only appends to the record and never raises
into the turn, so with no reader every frame, row and queue entry is what it was.
Records are kept per slot key on the dashboard state, not on the slot: an
edit-resend or a rewind runs the turn on a copy of the slot under the same key.

What a reader gets: ``response.created`` and ``response.in_progress`` with a
``Response`` whose id is the record's (``resp_``, made when the turn opened) and whose
``metadata`` names the chat and the crew-log turn number (the ``turn`` of
``chat.turn.started`` and ``chat.turn.completed``); then one ``message`` output item
per text segment; then the terminal event by the turn's result, after which the
stream closes. Every reader builds the events from the start of the record, so
``sequence_number`` is the same for every reader. ``response_id`` with
``starting_after=N`` leaves out the events up to N of that response. A segment's cut
is applied when the next text of a new segment arrives, so a run given back after a
cut lands in the item it was cut from, as it lands in that row. An item whose text the
turn withdraws ends ``incomplete`` and is left out of the ``Response``'s ``output``;
``output_index`` still counts it.

Which chats: exactly the ids ``GET /v1/crew/chats`` lists to the machine owner now.
An unknown id and one the list leaves out are the same ``404 not_found``. No turn
running is ``404 turn_not_running``; a ``response_id`` that is not the running turn's
(it ended, or a regenerate reran the turn under a new id) is ``410 response_ended``.

Known limit: a tab whose turns the scheduler runs on its ``cron:<id>`` session opens
no turn in the slot, so its stream answers ``404 turn_not_running`` while the chat
list may say ``running``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
import weakref
from dataclasses import dataclass, field
from typing import Any, Final

logger = logging.getLogger(__name__)

#: One record's budget: reply characters, with each empty control part charged one
#: character too. The basis is the most one Crew API event stream keeps
#: (``crew_api_event_records.MAX_FILE_BYTES``, 8 MiB). It guards
#: the gateway's memory on a very long turn. Past it the record ends ``incomplete`` and
#: leaves the book: its readers get the terminal event and the turn runs on; the chat's
#: items hold the reply.
MAX_TEXT_CHARS: Final = 8 * 1024 * 1024

_TEXT: Final = "text"
_BACK: Final = "back"
_CUT: Final = "cut"
_DROP: Final = "drop"


@dataclass(eq=False)
class _Turn:
    """One running turn of one chat, as its stream readers see it."""

    key: str
    history_key: str
    turn: int
    response_id: str
    created_at: int
    model: str
    #: ``(kind, text)`` in the order the turn produced them.
    parts: list[tuple[str, str]] = field(default_factory=list)
    result: str | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    size: int = 0

    def add(self, kind: str, text: str = "") -> None:
        self.size += len(text) or 1
        self.parts.append((kind, text))
        self._wake()

    def end(self, result: str) -> None:
        self.result = result
        self._wake()

    def _wake(self) -> None:
        changed, self.changed = self.changed, asyncio.Event()
        changed.set()


@dataclass(eq=False)
class _Book:
    turns: dict[str, _Turn] = field(default_factory=dict)
    readers: int = 0
    #: Per slot key, the running turn's crew-log number and the ``meta.mid`` of the
    #: last row the chat held when it opened. Kept apart from ``turns``: a record
    #: past its text bound leaves ``turns`` while the turn runs on.
    starts: dict[str, tuple[int, str]] = field(default_factory=dict)


_BOOKS: weakref.WeakKeyDictionary[Any, _Book] = weakref.WeakKeyDictionary()


def book(state: Any) -> _Book | None:
    """The records of *state*'s running turns and its open reader count."""
    try:
        found = _BOOKS.get(state)
        if found is None:
            found = _BOOKS[state] = _Book()
    except TypeError:  # a state with no weak reference keeps no record
        return None
    return found


def running(state: Any, key: str) -> _Turn | None:
    """The record of the turn running in the slot *key*, or ``None``."""
    records = book(state)
    return records.turns.get(key) if records is not None else None


def turn_start(state: Any, key: str) -> tuple[int, str] | None:
    """The crew-log number of the turn running in the slot *key* and the ``meta.mid``
    of the last row the chat held when it opened (``""`` for none), or ``None``.
    ``crew_api_chat_items`` lists the rows up to that one while the turn runs."""
    records = book(state)
    return records.starts.get(key) if records is not None else None


def open_turn(state: Any, slot: Any, turn: int, start_mid: str = "") -> None:
    """Open the record of crew-log turn *turn* of *slot*, whose last row when the
    turn opened has the ``meta.mid`` *start_mid*. Never raises."""
    try:
        from kiro_crew.dashboard.chat_utils_slots import slot_history_key

        records = book(state)
        if records is None:
            return
        records.starts[slot.key] = (turn, start_mid if isinstance(start_mid, str) else "")
        older = records.turns.get(slot.key)
        if older is not None:
            # Its end never came: it ends here so no reader waits on it.
            older.end("incomplete")
        agent = getattr(slot, "agent", "")
        records.turns[slot.key] = _Turn(
            key=slot.key,
            history_key=slot_history_key(slot),
            turn=turn,
            response_id="resp_" + uuid.uuid4().hex,
            created_at=int(time.time()),
            model=agent if isinstance(agent, str) else "",
        )
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat stream record not opened: %s", type(exc).__name__)


def _add(state: Any, key: str, kind: str, text: str = "") -> None:
    try:
        record = running(state, key)
        if record is None or record.result is not None or not (text or kind in (_CUT, _DROP)):
            return
        if record.size + (len(text) or 1) > MAX_TEXT_CHARS:
            records = book(state)
            if records is not None and records.turns.get(key) is record:
                del records.turns[key]
            record.end("incomplete")
            logger.warning("Crew API chat stream record ended at its text bound")
            return
        record.add(kind, text)
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat stream record not fed: %s", type(exc).__name__)


def note_text(state: Any, key: str, text: str) -> None:
    """Redacted reply text carried by the wire or kept at a quiet cut. Never raises."""
    _add(state, key, _TEXT, text)


def note_given_back(state: Any, key: str, text: str) -> None:
    """A held run given back to the row it was cut from. Never raises."""
    _add(state, key, _BACK, text)


def cut(state: Any, key: str) -> None:
    """A text segment of slot *key* ended. Never raises."""
    _add(state, key, _CUT)


def drop(state: Any, key: str) -> None:
    """The turn withdrew the open segment's streamed text of slot *key*. Never raises."""
    _add(state, key, _DROP)


def close_turn(state: Any, key: str, turn: int, result: str | None) -> None:
    """End the record of turn *turn* of slot *key* with *result*. Never raises."""
    try:
        records = book(state)
        if records is not None and records.starts.get(key, (None,))[0] == turn:
            del records.starts[key]
        record = records.turns.get(key) if records is not None else None
        if records is None or record is None or record.turn != turn:
            return
        del records.turns[key]
        record.end(result or "incomplete")
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat stream record not closed: %s", type(exc).__name__)


class _Builder:
    """The stream events of one record, made in order; the same for every reader."""

    def __init__(self, record: _Turn, chat: str) -> None:
        self._record = record
        self._chat = chat
        self._sequence = 0
        #: The items the ``Response``'s ``output`` holds: a dropped item is not one.
        self._items: list[dict[str, Any]] = []
        #: Every item opened so far, dropped ones too: the next ``output_index``.
        self._index = 0
        self._text = ""
        self._open = False
        self._cut = False

    def _event(self, kind: str, **fields: Any) -> dict[str, Any]:
        event = {"type": kind, "sequence_number": self._sequence, **fields}
        self._sequence += 1
        return event

    def _item_id(self) -> str:
        return f"msg_{self._record.response_id[5:]}_{self._index}"

    def _at(self) -> dict[str, Any]:
        return {"item_id": self._item_id(), "output_index": self._index, "content_index": 0}

    def response(self, status: str) -> dict[str, Any]:
        record = self._record
        return {
            "id": record.response_id,
            "object": "response",
            "created_at": record.created_at,
            "status": status,
            "model": record.model,
            "output": list(self._items) if status != "in_progress" else [],
            "error": (
                {"code": "server_error", "message": "the turn failed"}
                if status == "failed"
                else None
            ),
            "incomplete_details": None,
            "metadata": {"chat": self._chat, "turn": str(record.turn)},
            "usage": None,
        }

    def start(self) -> list[dict[str, Any]]:
        running_now = self.response("in_progress")
        return [
            self._event("response.created", response=running_now),
            self._event("response.in_progress", response=running_now),
        ]

    def _close_item(self, status: str, *, kept: bool = True) -> list[dict[str, Any]]:
        part = {"type": "output_text", "text": self._text, "annotations": []}
        item = {
            "type": "message",
            "id": self._item_id(),
            "role": "assistant",
            "status": status,
            "content": [part],
        }
        events = [
            self._event("response.output_text.done", **self._at(), text=self._text),
            self._event("response.content_part.done", **self._at(), part=part),
            self._event("response.output_item.done", output_index=self._index, item=item),
        ]
        if kept:
            self._items.append(item)
        self._index += 1
        self._text, self._open, self._cut = "", False, False
        return events

    def feed(self, kind: str, text: str) -> list[dict[str, Any]]:
        if kind == _DROP:
            # With a cut pending the open item is the segment that ended, whose row
            # stays, and the withdrawn segment has opened no item yet.
            if not self._open or self._cut:
                return []
            return self._close_item("incomplete", kept=False)
        if kind == _CUT:
            # Kept even with no item open: a segment the redactor held whole comes back
            # as a run given back after the cut, and the next text is a new item.
            self._cut = True
            return []
        events: list[dict[str, Any]] = []
        if kind == _TEXT and self._cut:
            self._cut = False
            if self._open:
                events += self._close_item("completed")
        if not self._open:
            self._open = True
            empty = {"type": "output_text", "text": "", "annotations": []}
            item = {
                "type": "message",
                "id": self._item_id(),
                "role": "assistant",
                "status": "in_progress",
                "content": [],
            }
            events += [
                self._event("response.output_item.added", output_index=self._index, item=item),
                self._event("response.content_part.added", **self._at(), part=empty),
            ]
        self._text += text
        return [*events, self._event("response.output_text.delta", **self._at(), delta=text)]

    def end(self, result: str) -> list[dict[str, Any]]:
        # Imported here so this module stays stdlib-only at import time; the gateway
        # has already loaded it on the turn path.
        from kiro_crew.dashboard.crew_api_response_stream import terminal_event

        status = result
        try:
            last = terminal_event(status)
        except KeyError:
            status = "incomplete"
            last = terminal_event(status)
        events = []
        if self._open:
            events = self._close_item("completed" if status == "completed" else "incomplete")
        return [*events, self._event(last, response=self.response(status))]
