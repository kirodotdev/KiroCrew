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
* :func:`note_tool_call` and :func:`note_tool_result` where the ``tool_call`` and
  ``tool_result`` frames of the slot go out (``crew_api_chat_events.on_frame``, fed
  from ``state.broadcast_ws``), with the texts those frames carry, already redacted
  (``chat_utils._redact_tool_field``: exfiltration URLs, then credentials);
* :func:`note_approval` where the chat's native approval card registers its request
  (``crew_api_chat_events.approval_raised``), with the fields of its permission row;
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
``chat.turn.started`` and ``chat.turn.completed``); then, in turn order, one
``message`` output item per text segment, one ``mcp_call`` item per tool call and one
``mcp_approval_request`` item per approval the turn raised; then the terminal event by
the turn's result, after which the stream closes.

A tool call's item is added (``in_progress``) when its first ``tool_call`` frame goes
out, closing the open text item first, and done when its final ``tool_result`` frame
does (``completed``, with ``output``: that frame's, else the latest a mid-stream frame
sent, as the dashboard keeps it), or at the turn's end (``incomplete``). Its
fields follow ``crew_api_chat_items``: ``server_label`` is the frame's ``mcp_server``
else ``builtin``, ``name`` its ``tool_name`` else its title, ``arguments`` its input,
the latest a refining frame sent before the result. ``error`` stays null: no frame says
a call was refused, and the chat's items carry the refusal once the turn ends. An
approval's item is added and done at once, with the instance-wide ``apr_`` id the Owner
approval routes give it; how the approval ended arrives as its call's result. The id
is read from the approval record (``crew_api_approvals.record_raised``) when the first
reader reaches the item, or at once when the chat's event stream reads it too, so a
turn with no reader writes no record. Readers stop at an item whose id is being read;
an approval that ended before it was read, or whose record cannot be written, has no
item for any reader. Every reader builds the events from the start of the record, so
``sequence_number`` is the same for every reader. ``response_id`` with
``starting_after=N`` leaves out the events up to N of that response. A segment's cut
is applied when the next text of a new segment arrives, so a run given back after a
cut lands in the item it was cut from, as it lands in that row. An item whose text the
turn withdraws is left out of the ``Response``'s ``output``: the open one ends
``incomplete``, and one that a tool call or an approval closed inside the withdrawn
segment (its cut deferred over the call) keeps the end it was sent with;
``output_index`` still counts both.

Which chats: exactly the ids ``GET /v1/crew/chats`` lists to the machine owner now.
An unknown id and one the list leaves out are the same ``404 not_found``. No turn
running is ``404 turn_not_running``; a ``response_id`` that is not the running turn's
(it ended, or a regenerate reran the turn under a new id) is ``410 response_ended``.

Known limit: a run held at a tool call and given back after the call's frame lands in
a new ``message`` item after the call, not in the item the call closed; its row holds it
before the call. The text is the same and the chat's items show the rows.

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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

logger = logging.getLogger(__name__)

#: One record's budget: reply characters and the texts of its tool calls and approvals
#: (ids, names, arguments, output, and the latest output a call's mid-stream frames
#: sent), with each empty control part charged one character too. The basis is the
#: most one Crew API event stream keeps (``crew_api_event_records.MAX_FILE_BYTES``,
#: 8 MiB). It guards
#: the gateway's memory on a very long turn. Past it the record ends ``incomplete`` and
#: leaves the book: its readers get the terminal event and the turn runs on; the chat's
#: items hold the reply.
MAX_TEXT_CHARS: Final = 8 * 1024 * 1024

_TEXT: Final = "text"
_BACK: Final = "back"
_CUT: Final = "cut"
_DROP: Final = "drop"
_CALL: Final = "call"
_RESULT: Final = "result"
_ASK: Final = "ask"
#: The ``server_label`` of the agent's own tools, as ``crew_api_chat_items`` gives it.
BUILTIN: Final = "builtin"
#: The fields of a tool call a ``tool_call`` frame names.
_CALL_FIELDS: Final = ("server", "tool_name", "title", "arguments")
#: The most characters a record keeps of a tool's server, name or title: a name past it
#: is cut and ends with ``[cut]``. A call id past it is not kept, nor is its call.
LABEL_MAX: Final = 1024
_LABEL_CUT: Final = " [cut]"

#: Reads the approval records of the requests waiting on the slot, as
#: ``crew_api_approvals.record_raised`` returns them; never raises.
Lookup = Callable[[], Awaitable[list[tuple[dict[str, Any], Any]]]]


@dataclass(eq=False)
class _Turn:
    """One running turn of one chat, as its stream readers see it."""

    key: str
    history_key: str
    turn: int
    response_id: str
    created_at: int
    model: str
    #: ``(kind, payload)`` in the order the turn produced them: the text of a text
    #: part, a dict of a tool call or result, an :class:`_Ask` of an approval.
    parts: list[tuple[str, Any]] = field(default_factory=list)
    result: str | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    size: int = 0
    #: Per tool call id, the fields its frames named so far.
    calls: dict[str, dict[str, str]] = field(default_factory=dict)
    #: The tool call ids whose final result came.
    done: set[str] = field(default_factory=set)
    #: Per open tool call id, the latest non-empty output its mid-stream frames sent:
    #: the dashboard keeps it when the final frame carries none.
    outputs: dict[str, str] = field(default_factory=dict)
    #: Kept for a reader of its slot after it ends (:func:`watch`).
    watched: bool = False

    def add(self, kind: str, text: Any = "", size: int | None = None) -> None:
        self.size += (len(text) or 1) if size is None else size
        self.parts.append((kind, text))
        self._wake()

    def end(self, result: str) -> None:
        # An approval whose id is still unread has no item: every reader then agrees.
        # On a watched record a read already under way settles it instead: its reader
        # waits for that read (``crew_api_response_feed.Feed.pending``).
        for kind, ask in self.parts:
            if kind == _ASK and not (self.watched and ask.task is not None and not ask.task.done()):
                ask.settle(None, wake=False)
        self.result = result
        self._wake()

    def _wake(self) -> None:
        changed, self.changed = self.changed, asyncio.Event()
        changed.set()


@dataclass(eq=False)
class _Ask:
    """One approval the turn raised, in its place in the record. Its ``apr_`` id is
    read once, by :meth:`start`; until it is settled no reader passes it."""

    record: _Turn
    request_id: str
    server_label: str
    name: str
    arguments: str
    lookup: Lookup
    #: The tool name the engine gave, read when the card was registered: an app is
    #: given only this name, and the card's row can be gone by the time it reads.
    tool_name: str = ""
    approval_id: str | None = None
    settled: bool = False
    task: Any = None

    def start(self) -> None:
        """Read the id, once. On the loop; never raises."""
        if self.settled or self.task is not None:
            return
        try:
            self.task = asyncio.ensure_future(self._read())
        except Exception as exc:  # noqa: BLE001 - the reader never fails for it
            logger.warning("Crew API chat stream approval not read: %s", type(exc).__name__)
            self.settle(None)

    async def _read(self) -> None:
        found = None
        try:
            for record, _future in await self.lookup():
                if str(record.get("request_id", "")) == self.request_id:
                    found = record.get("id")
                    break
        except Exception as exc:  # noqa: BLE001
            logger.warning("Crew API chat stream approval not read: %s", type(exc).__name__)
        self.settle(found if isinstance(found, str) and found.startswith("apr_") else None)

    def settle(self, approval_id: str | None, *, wake: bool = True) -> None:
        if self.settled:
            return
        self.approval_id, self.settled = approval_id, True
        if wake:
            self.record._wake()


@dataclass(eq=False)
class _Book:
    turns: dict[str, _Turn] = field(default_factory=dict)
    readers: int = 0
    #: Per slot key, the running turn's crew-log number and the ``meta.mid`` of the
    #: last row the chat held when it opened. Kept apart from ``turns``: a record
    #: past its text bound leaves ``turns`` while the turn runs on.
    starts: dict[str, tuple[int, str]] = field(default_factory=dict)
    #: Per watched slot key, the records of its turns in the order they opened, kept
    #: after each turn ends (:func:`watch`).
    watched: dict[str, list[_Turn]] = field(default_factory=dict)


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


def watch(state: Any, key: str) -> None:
    """Keep the records of the turns of slot *key* that open from now on for
    :func:`watched` until :func:`unwatch`, even once each turn ends: a ``POST
    /v1/responses`` turn reads its own records, and a turn can end before its reader
    first looks. Never raises."""
    records = book(state)
    if records is not None:
        records.watched[key] = []


def watched(state: Any, key: str) -> list[_Turn]:
    """The records kept for the watched slot *key*, oldest first; none when unwatched."""
    records = book(state)
    return records.watched.get(key, []) if records is not None else []


def _is_watched(state: Any, key: str, record: _Turn) -> bool:
    records = book(state)
    return records is not None and any(r is record for r in records.watched.get(key, []))


def unwatch(state: Any, key: str) -> None:
    """Stop keeping the record of slot *key*. Never raises."""
    records = book(state)
    if records is not None:
        records.watched.pop(key, None)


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
        record = records.turns[slot.key] = _Turn(
            key=slot.key,
            history_key=slot_history_key(slot),
            turn=turn,
            response_id="resp_" + uuid.uuid4().hex,
            created_at=int(time.time()),
            model=agent if isinstance(agent, str) else "",
        )
        if slot.key in records.watched:
            record.watched = True
            records.watched[slot.key].append(record)
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat stream record not opened: %s", type(exc).__name__)


def _fits(state: Any, key: str, record: _Turn, cost: int) -> bool:
    """Whether *record* can keep *cost* more characters; past its bound it ends and
    leaves the book. A watched record (:func:`watch`) does not end: it keeps no more
    tool texts, so its reader still reads the reply. The caller charges the cost."""
    if record.size + cost <= MAX_TEXT_CHARS:
        return True
    if _is_watched(state, key, record):
        return False
    records = book(state)
    if records is not None and records.turns.get(key) is record:
        del records.turns[key]
    record.end("incomplete")
    logger.warning("Crew API chat stream record ended at its text bound")
    return False


def _add(
    state: Any, key: str, kind: str, text: str = "", *, payload: Any = None, size: int = 0
) -> bool:
    """Append one part to the record of slot *key*: *text*, or *payload* costing *size*
    characters. Whether it was appended; never raises."""
    try:
        record = running(state, key)
        if record is None or record.result is not None:
            return False
        if payload is None and not (text or kind in (_CUT, _DROP)):
            return False
        cost = (len(text) or 1) if payload is None else max(size, 1)
        # A watched record keeps its reply text past the bound: the rows a reader
        # would otherwise read hold that text too.
        watched = payload is None and _is_watched(state, key, record)
        if not watched and not _fits(state, key, record, cost):
            return False
        if payload is None:
            record.add(kind, text)
        else:
            record.add(kind, payload, cost)
        return True
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat stream record not fed: %s", type(exc).__name__)
        return False


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _label(value: object) -> str:
    """*value*'s text, cut to :data:`LABEL_MAX`."""
    text = _text(value)
    if len(text) <= LABEL_MAX:
        return text
    return text[: LABEL_MAX - len(_LABEL_CUT)] + _LABEL_CUT


def note_tool_call(state: Any, key: str, frame: dict[str, Any]) -> None:
    """A ``tool_call`` frame of slot *key* went out, with its redacted texts: the call
    opens, or a refining frame names its fields anew. Never raises."""
    try:
        call = frame.get("tool_call_id")
        record = running(state, key)
        if record is None or not isinstance(call, str) or not call or call in record.done:
            return
        if len(call) > LABEL_MAX:
            return
        named = {
            "server": _label(frame.get("mcp_server")),
            "tool_name": _label(frame.get("tool_name")),
            "title": _label(frame.get("tool")),
            "arguments": _text(frame.get("input_preview")),
        }
        known = record.calls.get(call)
        # A refining frame keeps what it leaves out, as the dashboard merges it.
        merged = {k: named[k] or (known or {}).get(k, "") for k in _CALL_FIELDS}
        if merged == known:
            return
        part = {"call": call, **merged}
        size = len(call) + sum(len(v) for v in merged.values())
        added = _add(state, key, _CALL, payload=part, size=size)
        if not added and _is_watched(state, key, record):
            # Past the bound a watched record still keeps the call, so its reader still
            # gives the call's item: with its arguments cut, unless they were kept
            # before the bound and this refinement leaves them be.
            if known is None or known["arguments"] != merged["arguments"]:
                merged = {**merged, "arguments": "[cut]"}
            if merged == known:
                # A refinement that names the same fields again adds nothing.
                return
            part = {"call": call, **merged}
            record.add(_CALL, part, len(call) + sum(len(v) for v in merged.values()))
            added = True
        if added:
            record.calls[call] = merged
    except Exception as exc:  # noqa: BLE001 - the broadcast never fails for it
        logger.warning("Crew API chat stream call not fed: %s", type(exc).__name__)


def note_tool_result(state: Any, key: str, frame: dict[str, Any]) -> None:
    """A ``tool_result`` frame of a call of slot *key* went out: the final one ends the
    call, with the latest output a mid-stream frame sent when it carries none, as the
    dashboard keeps it (``tool_results``: absent stays absent). Never raises."""
    try:
        call = frame.get("tool_call_id")
        record = running(state, key)
        if record is None or record.result is not None or not isinstance(call, str):
            return
        if call not in record.calls or call in record.done:
            return
        output = _text(frame.get("output"))
        held = record.outputs.get(call)
        if frame.get("final") is not True:
            if output and output != held:
                # Only the latest is kept, so only the change is charged.
                cost = len(output) - len(held) if held is not None else len(call) + len(output)
                if _fits(state, key, record, cost):
                    record.size += cost
                    record.outputs[call] = output
            return
        if held is not None:
            # The result part holds the output now and is charged for it below.
            del record.outputs[call]
            record.size -= len(call) + len(held)
        output = output or held or ""
        part: dict[str, Any] = {"call": call, "output": output}
        added = _add(state, key, _RESULT, payload=part, size=len(call) + len(output))
        if not added and _is_watched(state, key, record):
            # Past the bound a watched record still keeps that the call ended, with no
            # output and ``cut`` set, so its reader does not report it unfinished.
            part = {"call": call, "output": "", "cut": True}
            record.add(_RESULT, part, len(call) or 1)
            added = True
        if added:
            record.done.add(call)
    except Exception as exc:  # noqa: BLE001 - the broadcast never fails for it
        logger.warning("Crew API chat stream result not fed: %s", type(exc).__name__)


def _permission_meta(slot: Any, request_id: str) -> dict[str, Any] | None:
    """The meta of the permission row the card of *request_id* drew, as the approval
    record reads it (``crew_api_approvals.live_approvals``), else ``None``."""
    import json

    from kiro_crew.dashboard.state import row_mid

    mid = slot.approval_instance(request_id)
    if not mid:
        return None
    for row in reversed(slot.messages):
        if row_mid(row) == mid:
            try:
                parsed = json.loads(row.get("cls") or "")
            except (TypeError, ValueError):
                return None
            return parsed if isinstance(parsed, dict) else None
    return None


def note_approval(
    state: Any, slot: Any, request_id: str, lookup: Lookup, *, now: bool = False
) -> None:
    """The chat's native approval card registered *request_id*. Its id is read with
    *lookup* at once when *now* or the record is watched, else when a reader reaches
    it. Never raises."""
    try:
        record = running(state, slot.key)
        if record is None or record.result is not None:
            return
        meta = _permission_meta(slot, request_id)
        if meta is None:
            return
        from kiro_crew.dashboard.crew_api_approvals import PENDING_ARGUMENTS_MAX

        server, name = _label(meta.get("mcp_server")), _label(meta.get("tool_name"))
        ask = _Ask(
            record=record,
            request_id=request_id,
            server_label=server or BUILTIN,
            name=name or _label(meta.get("tool_title")),
            # The bound the Owner approval list gives the same request's input.
            arguments=_text(meta.get("tool_input"))[:PENDING_ARGUMENTS_MAX],
            lookup=lookup,
            tool_name=name,
        )
        size = len(request_id) + len(ask.server_label) + len(ask.name) + len(ask.arguments)
        added = _add(state, slot.key, _ASK, payload=ask, size=size)
        if not added and _is_watched(state, slot.key, record):
            # Past the bound a watched record still keeps the approval, without its
            # arguments: its reader gives the approval's item.
            ask.arguments = ""
            record.add(_ASK, ask, len(request_id) + len(ask.server_label) + len(ask.name))
            added = True
        if added and (now or record.watched):
            # Read while the request still waits: a quick answer ends it, an ended
            # request is not listed, and a watched record's reader can be busy.
            ask.start()
    except Exception as exc:  # noqa: BLE001 - the prompt never fails for it
        logger.warning("Crew API chat stream approval not fed: %s", type(exc).__name__)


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
        #: Per open tool call id, its ``output_index`` and its item.
        self._calls: dict[str, tuple[int, dict[str, Any]]] = {}
        #: The text items a tool call or an approval closed inside the open segment:
        #: a cut is deferred over such a boundary, so a drop withdraws them too.
        self._segment: list[dict[str, Any]] = []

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

    def _close_text(self) -> list[dict[str, Any]]:
        """End the open text item before a tool call's or an approval's item."""
        if not self._open:
            self._cut = False
            return []
        # With a cut pending the open item is the segment that ended.
        in_segment = not self._cut
        events = self._close_item("completed")
        if in_segment:
            self._segment.append(self._items[-1])
        return events

    @staticmethod
    def _call_fields(named: dict[str, str]) -> dict[str, str]:
        # The rules of ``crew_api_chat_items._tool_item``.
        return {
            "server_label": named["server"] or BUILTIN,
            "name": named["tool_name"] or named["title"],
            "arguments": named["arguments"],
        }

    def _call(self, part: dict[str, Any]) -> list[dict[str, Any]]:
        named = {k: part[k] for k in _CALL_FIELDS}
        call = part["call"]
        if call in self._calls:
            # A refining frame: its fields show when the call is done.
            self._calls[call][1].update(self._call_fields(named))
            return []
        events = self._close_text()
        item = {
            "type": "mcp_call",
            "id": f"mcp_{self._record.response_id[5:]}_{self._index}",
            "status": "in_progress",
            **self._call_fields(named),
            "output": None,
            "error": None,
        }
        self._calls[call] = (self._index, item)
        self._items.append(item)
        events.append(
            self._event("response.output_item.added", output_index=self._index, item=dict(item))
        )
        self._index += 1
        return events

    def _call_done(self, call: str, status: str, output: str | None) -> list[dict[str, Any]]:
        index, item = self._calls.pop(call)
        item.update(status=status, output=output)
        return [self._event("response.output_item.done", output_index=index, item=dict(item))]

    def _ask(self, ask: _Ask) -> list[dict[str, Any]]:
        if ask.approval_id is None:
            return []
        events = self._close_text()
        item = {
            "type": "mcp_approval_request",
            "id": ask.approval_id,
            "server_label": ask.server_label,
            "name": ask.name,
            "arguments": ask.arguments,
        }
        self._items.append(item)
        events += [
            self._event("response.output_item.added", output_index=self._index, item=dict(item)),
            self._event("response.output_item.done", output_index=self._index, item=dict(item)),
        ]
        self._index += 1
        return events

    def take(self, parts: list[tuple[str, Any]]) -> tuple[list[dict[str, Any]], int]:
        """The events of *parts* up to an approval whose id is not read yet, which is
        asked for; and how many parts that was."""
        events: list[dict[str, Any]] = []
        for used, (kind, payload) in enumerate(parts):
            if kind == _ASK and not payload.settled:
                payload.start()
                return events, used
            events += self.feed(kind, payload)
        return events, len(parts)

    def feed(self, kind: str, text: Any) -> list[dict[str, Any]]:
        if kind == _CALL:
            return self._call(text)
        if kind == _RESULT:
            if text["call"] not in self._calls:
                return []
            return self._call_done(text["call"], "completed", text["output"])
        if kind == _ASK:
            return self._ask(text)
        if kind == _DROP:
            # With a cut pending the open item is the segment that ended, whose row
            # stays, and the withdrawn segment has opened no item yet.
            if self._cut:
                return []
            # Text of the withdrawn segment that a call closed is withdrawn with it:
            # the chat empties that text too, and no row saves it.
            withdrawn = {id(item) for item in self._segment}
            self._items = [item for item in self._items if id(item) not in withdrawn]
            self._segment = []
            if not self._open:
                return []
            return self._close_item("incomplete", kept=False)
        if kind == _CUT:
            # Kept even with no item open: a segment the redactor held whole comes back
            # as a run given back after the cut, and the next text is a new item.
            self._cut = True
            self._segment = []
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
        # A call whose result never came ended with the turn.
        for call in list(self._calls):
            events += self._call_done(call, "incomplete", None)
        return [*events, self._event(last, response=self.response(status))]
