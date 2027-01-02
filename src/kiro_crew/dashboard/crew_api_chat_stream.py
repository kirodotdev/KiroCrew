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
  (``chat_utils._redact_tool_field``: exfiltration URLs, then credentials) as the
  dashboard redacts them, so with the owner's redaction off as written; a watched
  record keeps a text the frame or the ACP parser already cut as :func:`_given` says;
* :func:`note_approval` where the chat's native approval card registers its request
  (``crew_api_chat_events.approval_raised``), with the fields of its permission row;
* :func:`close_turn` right after the turn's end frame (``queue_cycle``,
  ``announce_turn_end``), with its result.

The result call the gateway gives a ``json_schema`` turn of ``POST /v1/responses``
(``crew_api_structured_output``) is never taken: not its call, its result nor its
approval (:func:`_gateway_result_call`).

:func:`open_turn` also keeps the ``meta.mid`` of the last row the chat held when the turn
opened, until :func:`close_turn`; :func:`turn_start` reads it for
``crew_api_chat_items``, which leaves the running turn's own rows out. It also keeps the
ids of the messages sent with ``POST /v1/crew/chats/{chat_id}/messages`` that the turn
answers (:func:`sent_ids`), and wakes the send that waits for one (:func:`expect`).
While a send waits, it also keeps the turn a steered message joins (:func:`joined`).

A cron-born tab's turns run elsewhere: the scheduler runs the job on the tab's
``cron:<id>`` session, outside the slot (``_ChatSlot.linked_turn_running``). That run
opens the tab's record itself (:func:`open_run`, from ``cron_turn._cron_run_single``
just before its stream), feeds it the text it streams, redacted as the wire is, cut
at each tool call and each continue after a transient error, and dropped where a
refusal hop withdraws it (``cron_dispatch._cron_stream_with_posttoken_resume``), and
closes it once its result is in the tab, as a typed turn's record ends: ``cancelled``
for a Cancel, ``failed`` for the reaper, otherwise by its stop reason. A job hidden from
chat (``hide_in_chat``) opens none, as delivery writes no row to its tab. A run that reads
its own KAS background jobs (``background_settle``) opens none either, as the turns their
ends start run after its prompt. An attempt the ACP-death retry re-runs ends its record
``incomplete`` before the retry, which opens its own as any run does. The run's tool calls
only cut its text: the tab shows none of them and no ``tool_call`` frame goes out for
them, so its record has no ``mcp_call`` or ``mcp_approval_request`` item.

The window rows and the slot's delivery queue (``_pending``) are never read: chunk
rows leave the window when their segment ends, and the queue belongs to the one
reader that drains it. Each seam call only appends to the record and never raises
into the turn, so with no reader every frame, row and queue entry is what it was.
Records are kept per slot key on the dashboard state, not on the slot: an
edit-resend or a rewind runs the turn on a copy of the slot under the same key.

What a reader gets: ``response.created`` and ``response.in_progress`` with a
``Response`` whose id is the record's (``resp_``, made when the turn opened) and whose
``metadata`` names the chat and the crew-log turn number (the ``turn`` of
``chat.turn.started`` and ``chat.turn.completed``), and whose ``crew.message_ids`` lists
every message sent through the Crew API that the turn took, in order (``[]`` for none;
the terminal event's ``Response`` carries the same); then, in turn order, one
``message`` output item per text segment, one ``mcp_call`` item per tool call and one
``mcp_approval_request`` item per approval the turn raised; then the terminal event by
the turn's result, after which the stream closes. A record that left calls or approvals
out past :data:`MAX_PARTS` still gives the rest of the reply and the results of the
calls it holds, and a turn that completed or ended ``incomplete`` then ends
``response.incomplete`` with ``incomplete_details.reason`` :data:`PART_LIMIT`.

A tool call's item is added (``in_progress``) when its first ``tool_call`` frame goes
out, closing the open text item first, and done when its final ``tool_result`` frame
does (``completed``, with ``output``: that frame's, else the latest a mid-stream frame
sent, as the dashboard keeps it), or at the turn's end (``incomplete``). Its
fields follow ``crew_api_chat_items``: ``server_label`` is the frame's ``mcp_server``
else ``builtin``, ``name`` its ``tool_name`` else its title, ``arguments`` its input,
the latest a refining frame sent before the result. ``error`` stays null: no frame says
a call was refused, and the chat's items carry the refusal once the turn ends. Its
``crew`` holds what the engine itself said of the call (:func:`note_tool_data`, fed by
``chat_tool_data`` just before the frame): its ``failed`` status is only there, as the
item's own ``status`` says that the call ended, not how. The input, the edits, the files
and the output's size are given nowhere else: the chat's row keeps only the kind and the
status. An approval's ``crew`` names
its call and the options the engine offered, and the ``Response``'s ``crew.stop_reason``
is the engine's own word for the turn's end (:func:`note_stop_reason`), ``null`` when the
gateway ended it. ``POST /v1/responses``, which apps call too, gives none of these. An
approval's item is added and done at once, with the instance-wide ``apr_`` id the Owner
approval routes give it; how the approval ended arrives as its call's result. The id
is read from the approval record (``crew_api_approvals.record_raised``) when the first
reader reaches the item, or at once when the chat's event stream reads it too, so a
turn with no reader writes no record. Readers stop at an item whose id is being read;
an approval that ended before that read began, or whose record cannot be written, has
no item for any reader. Every reader builds the events from the start of the record, so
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
(it ended, a regenerate reran the turn, or a close let its streams go, the last two
under a new id) is ``410 response_ended``.

Known limit: a run held at a tool call and given back after the call's frame lands in
a new ``message`` item after the call, not in the item the call closed; its row holds it
before the call. The text is the same and the chat's items show the rows.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

logger = logging.getLogger(__name__)

#: One record's budget: reply characters and the texts of its tool calls and approvals
#: (ids, names, arguments, output, and the latest output a call's mid-stream frames
#: sent), with each empty control part charged one character too on a record nobody
#: watches (a watched record's segment marks are free: :func:`_keeps_mark`). It guards the
#: gateway's memory: a record is held in memory for the whole turn, however long the
#: turn runs. Its size is the most one Crew API event stream keeps
#: (``crew_api_event_records.MAX_FILE_BYTES``, 8 MiB). Past it a record nobody watches
#: ends ``incomplete`` and leaves the book: its readers get the terminal event and the
#: turn runs on. In an app's turn the app's items then end with the part that passed the
#: bound, with no mark of their own; the owner's chat holds the whole reply. A watched record (:func:`watch`)
#: charges only its reply text to this bound, and its tool texts to
#: :data:`MAX_TOOL_CHARS`, so no tool output takes room from the reply. Past it the
#: watched record keeps everything it holds and takes no more reply text, and its
#: reader answers ``incomplete`` with :data:`TEXT_LIMIT`. It is well past the most
#: reply a response's record keeps (``crew_api_response_records.MAX_REPLY_BYTES``), so
#: a reply cut here is one no record could keep whole either. The watched records of
#: one slot share the bound.
MAX_TEXT_CHARS: Final = 8 * 1024 * 1024
#: The most characters of tool texts (call ids, labels, arguments, outputs, an
#: approval's input) a watched record holds. It guards the gateway's memory. Past it
#: each later long text (arguments, output, an approval's input) is kept as
#: :data:`_TEXT_CUT`, so what it holds past here is bounded by :data:`MAX_PARTS` and
#: :data:`LABEL_MAX`; the reply text is still taken, and the reader answers
#: ``incomplete`` with :data:`TEXT_LIMIT`. The watched records of one slot share it.
#: What only ``crew`` shows is charged apart, to a second budget of this size
#: (:attr:`_Turn.data_size`), so it never changes what is kept of these texts.
MAX_TOOL_CHARS: Final = 8 * 1024 * 1024
#: The most tool parts one record keeps: tool call frames (a call's first frame and
#: each frame that refines it) and approvals. A call's result is not counted: a call has
#: one. Apart from these it is also the most segment marks (cuts and drops) a record
#: keeps. It guards the gateway's memory and the size of the live answer: with
#: :data:`LABEL_MAX` it bounds what the labels of one record hold, and the number of
#: items and marks, which no budget of the reply's bytes does. Its size is well past
#: what one turn calls in practice. Past it a record, watched or not, keeps its reply
#: and every part it holds, keeps taking reply text and the results of the calls it
#: holds until the turn ends, takes no more of these parts, and counts each call and
#: approval it left out (:attr:`_Turn.omitted`); its reader ends ``incomplete`` with
#: :data:`PART_LIMIT`. What it takes after that stays bounded: on a record nobody
#: watches the reply text and those results are charged to :data:`MAX_TEXT_CHARS`,
#: on a watched one to :data:`MAX_TEXT_CHARS` and :data:`MAX_TOOL_CHARS`; a result
#: comes only for a call it holds, so at most this many of them. At the mark bound one
#: more mark is kept on a watched record to close the text recorded since the last
#: one, and the record then takes no more text and no more marks (:func:`_keeps_mark`);
#: a record nobody watches charges each mark to :data:`MAX_TEXT_CHARS`. The watched
#: records of one slot share the bound.
MAX_PARTS: Final = 1024
#: The ``incomplete_details.reason`` of a turn whose record passed :data:`MAX_TEXT_CHARS`
#: or :data:`MAX_TOOL_CHARS`, or cut a label it shows (:data:`LABEL_MAX`).
TEXT_LIMIT: Final = "turn_token_limit"
#: The ``incomplete_details.reason`` of a turn whose record passed :data:`MAX_PARTS`.
PART_LIMIT: Final = "tool_call_limit"

_TEXT: Final = "text"
_BACK: Final = "back"
_CUT: Final = "cut"
_DROP: Final = "drop"
_CALL: Final = "call"
_RESULT: Final = "result"
_ASK: Final = "ask"
#: The tool parts :data:`MAX_PARTS` counts.
_COUNTED: Final = (_CALL, _ASK)
#: The segment marks :data:`MAX_PARTS` counts apart.
_MARKS: Final = (_CUT, _DROP)
#: What a watched record past :data:`MAX_TOOL_CHARS` keeps of a tool part's long text.
_TEXT_CUT: Final = "[cut]"
#: The ``server_label`` of the agent's own tools, as ``crew_api_chat_items`` gives it.
BUILTIN: Final = "builtin"
#: The fields of a tool call a ``tool_call`` frame names.
_CALL_FIELDS: Final = ("server", "tool_name", "title", "arguments")
#: The most characters a watched record (:func:`watch`) keeps of a tool's server, name
#: or title: a label past it is cut and ends with ``[cut]``. When the output shows the
#: cut label (a server, a tool name, or a title that names a call with no tool name),
#: the answer's reason is then :data:`TEXT_LIMIT`: the record's for a server or a tool
#: name, which every reader shows, and the owner's reader's for a title
#: (:attr:`_Turn.cut_titles`, :attr:`_Ask.title_cut`), as an app is never given one. A
#: title the output does not show (a shell call's command, beside its tool name, or any
#: title an app's output names ``internal tool``) is cut without changing the answer. A
#: call id past it is not kept, nor is its call: it is counted as left out, with
#: :data:`PART_LIMIT`. It guards the memory a watched record holds past
#: :data:`MAX_TOOL_CHARS`, where each label is kept per part (:data:`MAX_PARTS`), and the
#: size of the live answer. A record nobody watches keeps labels and ids whole: its text
#: bound guards its memory. Its size holds any server or tool name an MCP server gives.
LABEL_MAX: Final = 256
_LABEL_CUT: Final = " [cut]"
#: The id ``crew_api_chat_send`` gives a message, as the row's ``meta.sendId`` keeps it.
#: The dashboard's own send ids have another shape and are never shown.
MESSAGE_ID: Final = re.compile(r"msg_[0-9a-f]{32}")

#: Reads the approval records of the requests waiting on the slot, as
#: ``crew_api_approvals.record_raised`` returns them; never raises.
Lookup = Callable[[], Awaitable[list[tuple[dict[str, Any], Any]]]]


def _new_response_id() -> str:
    return "resp_" + uuid.uuid4().hex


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
    #: Per open tool call id, the latest non-empty output of its mid-stream frames that the
    #: record kept, or :data:`_TEXT_CUT` when a watched record refused the call's first one
    #: past :data:`MAX_TOOL_CHARS`: the dashboard keeps it when the final frame carries none.
    outputs: dict[str, str] = field(default_factory=dict)
    #: The tool call ids open, or opened, while a steer was sent (:data:`PAST_APP`).
    past_app: set[str] = field(default_factory=set)
    #: A steer was sent to it while an app's, so a call it does not hold is past the app's part.
    steered: bool = False
    #: Kept for a reader of its slot after it ends (:func:`watch`).
    watched: bool = False
    #: How many tool parts :data:`MAX_PARTS` counts it holds.
    tools: int = 0
    #: How many segment marks it holds.
    marks: int = 0
    #: It passed :data:`MAX_TEXT_CHARS`: it takes no more reply text.
    full: bool = False
    #: On a watched record, the characters of tool texts it holds (:data:`MAX_TOOL_CHARS`).
    tool_size: int = 0
    #: A watched record passed :data:`MAX_TOOL_CHARS`: its later long tool texts are cut.
    tools_full: bool = False
    #: Reply text was recorded since its last kept segment mark.
    open_text: bool = False
    #: A watched record at its mark bound closed its last segment: it takes no more text or marks.
    closed: bool = False
    #: Why it holds less than the turn said, the first bound it passed:
    #: :data:`TEXT_LIMIT` or :data:`PART_LIMIT`, else ``None``.
    bounded: str | None = None
    #: How many tool calls and approvals it left out past a bound.
    omitted: int = 0
    #: The call ids it left out (:func:`_id_key`), each counted once; at most :data:`MAX_PARTS`.
    left_out: set[str] = field(default_factory=set)
    #: The tool call ids whose kept title was cut at :data:`LABEL_MAX`; at most one per call held.
    cut_titles: set[str] = field(default_factory=set)
    #: The ids of the gateway's own result calls it holds nothing of
    #: (:func:`_gateway_result_call`); at most :data:`MAX_PARTS` of them.
    own_calls: set[str] = field(default_factory=set)
    #: Per tool call id, what the engine said of the call so far (:func:`note_tool_data`).
    #: Each value is replaced, never changed, so a part that holds one keeps it. At most
    #: :data:`MAX_PARTS` of them.
    data: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: What only ``crew`` shows, watched or not: the bytes of the inputs, edits and
    #: locations :attr:`data` was ever given, and the characters of each approval's options
    #: and call id. Past :data:`MAX_TOOL_CHARS` only these are cut.
    data_size: int = 0
    #: The engine's own word for why the turn ended, redacted, else ``None``.
    stop_reason: str | None = None
    #: The ids of the messages sent through the Crew API that the turn answers.
    message_ids: tuple[str, ...] = ()
    #: The grant that started the turn in its own chat (``crew_api_app_chats.turn_starter``),
    #: ``""`` for the owner's. Cleared when a steer joins the turn (:func:`steer_sending`).
    starter: str = ""
    #: How many parts it held when a steer joined it; none of the later ones is an app's.
    joined_at: int | None = None
    #: The steers being sent to it (:func:`steer_sending`): while one is, the turn is no
    #: app's to approve for, a tool output that lands is no app's (:data:`PAST_APP`), and
    #: its stream is cut only once a steer is delivered.
    steering: int = 0
    #: A scheduler's run (:func:`open_run`): no close of the chat stops it.
    elsewhere: bool = False
    #: The closes under way that end this record's streams themselves once over. A count:
    #: two closes can hold one record, and each takes back only its own mark.
    closing: int = 0
    #: How often its readers were let go while the turn runs on (:meth:`let_go`).
    let_goes: int = 0
    #: ``crew_api_chat_cancel`` stops it (:func:`close_turn`).
    stopping: bool = False
    #: The task that held the turn's session when the turn opened (:func:`session_holder`).
    holder: Any = None

    def add(self, kind: str, text: Any = "", size: int | None = None) -> None:
        cost = (len(text) or 1) if size is None else size
        if self.watched and (kind in _COUNTED or kind == _RESULT):
            self.tool_size += cost
        else:
            self.size += cost
        if kind in _COUNTED:
            self.tools += 1
        elif kind in _MARKS:
            self.marks += 1
            self.open_text = False
        elif kind in (_TEXT, _BACK):
            self.open_text = True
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

    def let_go(self) -> None:
        """End the streams that follow it now, as ``incomplete``. The turn runs on, and so
        does this record: a stream opened later has all of it. That stream is under a new
        response id: the ended ones spent sequence numbers on their last events, so a
        cursor taken from one would skip what the turn writes next."""
        self.response_id = _new_response_id()
        self.let_goes += 1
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
    #: The call the approval is for and the options the engine offered, for display.
    tool_call_id: str | None = None
    options: list[dict[str, Any]] | None = None
    options_truncated: bool | None = None
    tool_call_id_truncated: bool | None = None
    #: Its title was cut at :data:`LABEL_MAX`: a reader that gives the title as its
    #: name (no tool name) says the turn was cut.
    title_cut: bool = False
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
    #: past its bound leaves ``turns`` while the turn runs on.
    starts: dict[str, tuple[int, str]] = field(default_factory=dict)
    #: Per watched slot key, the records of its turns in the order they opened, kept
    #: after each turn ends (:func:`watch`).
    watched: dict[str, list[_Turn]] = field(default_factory=dict)
    #: Per message id a send waits on, what its turn's record resolves (:func:`expect`).
    expected: dict[str, asyncio.Future[_Turn]] = field(default_factory=dict)
    #: Per message id of ``expected``, its slot key and the turn it joins when it is
    #: steered (:func:`joined`).
    joins: dict[str, tuple[str, _Turn | None]] = field(default_factory=dict)
    #: Per message id that waits in a chat's queue, the futures of those who ran it
    #: (:func:`expect_queued`): its own send can still wait on ``expected``.
    takers: dict[str, list[asyncio.Future[_Turn]]] = field(default_factory=dict)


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


def slots_with_a_turn(state: Any) -> list[Any]:
    """The open chats whose running turn has a record."""
    records = book(state)
    keys = records.turns if records is not None else ()
    return [slot for key in keys if (slot := state._slots.get(key)) is not None]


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


def unwatch(state: Any, key: str) -> None:
    """Stop keeping the record of slot *key*. Never raises."""
    records = book(state)
    if records is not None:
        records.watched.pop(key, None)


def meta_message_ids(meta: Any) -> list[str]:
    """The Crew API message ids a row's or queue entry's *meta* names: ``sendId``, and
    on a row that merges several sends ``sendIds``."""
    if not isinstance(meta, dict):
        return []
    many = meta.get("sendIds")
    named = [*(many if isinstance(many, list) else []), meta.get("sendId")]
    return list(dict.fromkeys(i for i in named if isinstance(i, str) and MESSAGE_ID.fullmatch(i)))


def without_message_ids(meta: Any) -> Any:
    """*meta* as a client sent it, without an id that only ``crew_api_chat_send`` gives:
    the client's message would pass for one sent through the Crew API."""
    if not meta_message_ids(meta):
        return meta

    def ours(value: Any) -> bool:
        return isinstance(value, str) and MESSAGE_ID.fullmatch(value) is not None

    kept = {key: value for key, value in meta.items() if key != "sendId" or not ours(value)}
    if isinstance(many := kept.get("sendIds"), list):
        kept["sendIds"] = [value for value in many if not ours(value)]
    return kept


def sent_ids(turn: Any) -> tuple[str, ...]:
    """The Crew API message ids that *turn* (``turn_locals``) answers: those of each
    queue entry it took and of the row it was started on. Never raises."""
    entries = getattr(turn, "_queued_entries", None)
    sources = [
        *(entries if isinstance(entries, (list, tuple)) else []),
        getattr(turn, "_current_message", None),
    ]
    metas = [source.get("meta") for source in sources if isinstance(source, dict)]
    return tuple(dict.fromkeys(i for meta in metas for i in meta_message_ids(meta)))


def steer_sending(state: Any, slot: Any) -> Any:
    """Mark the running turn of the chat *key* while a steer is sent to it, before the
    send: from here it is no app's to approve for (``crew_api_app_chats.running_starter``).
    Returns the function that ends the mark: ``delivered`` true (the steer was taken, or
    may have been) makes the turn the owner's for good and cuts the app's stream there;
    false (refused, kept to queue, or queued by the turn's own end) gives the turn back to
    its starter. Called by ``chat_delivery.steer_into_running_turn`` alone, once it knows
    where the text went; every steer row passes it, and an app never steers."""
    records = book(state)
    record = records.turns.get(slot.key) if records is not None else None
    if record is None or record.joined_at is not None:
        return lambda delivered: None
    record.steering += 1
    if record.starter:  # an answer to a call open now is no app's, even once refused
        record.past_app.update(set(record.calls) - record.done)
        record.steered = True

    def sent(delivered: bool) -> None:
        record.steering -= 1
        if delivered and record.joined_at is None:
            if record.starter:
                slot._app_rows_end = True  # its later rows are no app's either
            record.starter, record.joined_at = "", len(record.parts)
            record._wake()

    return sent


#: A result part's key (:func:`note_tool_result`): an app's stream gives its call without it.
PAST_APP: Final = "past_app"


def expect(state: Any, key: str, message_id: str) -> asyncio.Future[_Turn]:
    """A future of the record of the turn that will answer the message *message_id*, sent
    to the slot *key*.
    Made before the message is sent, as a turn can open and end before its sender looks;
    :func:`forget` drops it."""
    waiting: asyncio.Future[_Turn] = asyncio.get_running_loop().create_future()
    records = book(state)
    if records is not None:
        records.expected[message_id] = waiting
        records.joins[message_id] = (key, records.turns.get(key))
    return waiting


def joined(state: Any, message_id: str) -> _Turn | None:
    """The record of the turn *message_id* joins when it is steered, ended or not: the
    last one that opened in its chat before the steer was written, or ``None``. Read as
    the send returns, before a next turn can open."""
    records = book(state)
    return records.joins.get(message_id, ("", None))[1] if records is not None else None


def forget(state: Any, message_id: str) -> None:
    """Drop what :func:`expect` made for *message_id*."""
    records = book(state)
    if records is not None:
        records.expected.pop(message_id, None)
        records.joins.pop(message_id, None)


def session_holder(state: Any, session_key: str) -> Any:
    """The task that holds *session_key*'s turn permit, or None."""
    held_by = getattr(getattr(state, "sessions", None), "turn_holder", None)
    return held_by(session_key) if callable(held_by) and session_key else None


def expect_queued(state: Any, message_id: str) -> asyncio.Future[_Turn]:
    """A future of the record of the turn that takes the waiting message *message_id*.
    Several can wait on one message; :func:`forget_queued` drops one."""
    waiting: asyncio.Future[_Turn] = asyncio.get_running_loop().create_future()
    records = book(state)
    if records is not None:
        records.takers.setdefault(message_id, []).append(waiting)
    return waiting


def forget_queued(state: Any, message_id: str, waiting: asyncio.Future[_Turn]) -> None:
    """Drop *waiting*, which :func:`expect_queued` made for *message_id*."""
    records = book(state)
    if records is None:
        return
    left = [one for one in records.takers.get(message_id, []) if one is not waiting]
    if left:
        records.takers[message_id] = left
    else:
        records.takers.pop(message_id, None)


def open_turn(
    state: Any,
    slot: Any,
    turn: int,
    start_mid: str = "",
    message_ids: tuple[str, ...] = (),
    session_key: str = "",
    starter: str = "",
) -> None:
    """Open the record of crew-log turn *turn* of *slot*, whose last row when the
    turn opened has the ``meta.mid`` *start_mid*, which answers the messages
    *message_ids* (:func:`sent_ids`), runs on *session_key* and was started by the grant
    *starter* (``""``: the owner). Never raises."""
    try:
        from kiro_crew.dashboard.chat_utils_slots import slot_history_key

        records = book(state)
        if records is None:
            return
        records.starts[slot.key] = (turn, start_mid if isinstance(start_mid, str) else "")
        slot._app_rows_end = False
        older = records.turns.get(slot.key)
        if older is not None:
            # Its end never came: it ends here so no reader waits on it.
            older.end("incomplete")
        agent = getattr(slot, "agent", "")
        record = records.turns[slot.key] = _Turn(
            key=slot.key,
            history_key=slot_history_key(slot),
            turn=turn,
            response_id=_new_response_id(),
            created_at=int(time.time()),
            model=agent if isinstance(agent, str) else "",
            message_ids=message_ids,
            holder=session_holder(state, session_key),
            starter=starter,
        )
        for message_id in message_ids:
            waiting = records.expected.pop(message_id, None)
            for one in (waiting, *records.takers.pop(message_id, [])):
                if one is not None and not one.done():
                    one.set_result(record)
        # A steer already written went to the turn before this one.
        written = set(getattr(slot, "_steer_send_ids", {}).values()) if records.joins else ()
        for message_id, (key, _) in records.joins.items():
            if key == slot.key and message_id not in written:
                records.joins[message_id] = (key, record)
        if slot.key in records.watched:
            kept = records.watched[slot.key]
            if kept:
                # One reader reads them all: they share the bounds.
                earlier = kept[-1]
                record.size, record.full = earlier.size, earlier.full
                record.tool_size, record.tools_full = earlier.tool_size, earlier.tools_full
                record.tools, record.marks = earlier.tools, earlier.marks
                record.data_size = earlier.data_size
                record.closed = earlier.closed
            record.watched = True
            kept.append(record)
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat stream record not opened: %s", type(exc).__name__)


def _bound(record: _Turn, reason: str) -> None:
    """*record* passed the bound of *reason*; the first bound passed is its reason."""
    if record.bounded is None:
        record.bounded = reason
        logger.warning(
            "Crew API chat stream record passed its %s bound",
            "text" if reason == TEXT_LIMIT else "part",
        )


def _full(record: _Turn) -> None:
    record.full = True
    _bound(record, TEXT_LIMIT)


def _past_text(state: Any, key: str, record: _Turn, cost: int) -> bool:
    """Whether *cost* more characters pass :data:`MAX_TEXT_CHARS` for *record*. The
    first time, a record nobody watches ends and leaves the book; a watched one
    (:func:`watch`) keeps what it holds and takes no more reply text."""
    if record.full:
        return True
    if record.size + cost <= MAX_TEXT_CHARS:
        return False
    _full(record)
    if not record.watched:
        _leave(state, key, record)
    return True


def _past_tools(record: _Turn, cost: int) -> bool:
    """Whether *cost* more characters of tool texts pass :data:`MAX_TOOL_CHARS` for the
    watched *record*. The first time, its reason becomes :data:`TEXT_LIMIT`."""
    if record.tools_full:
        return True
    if record.tool_size + cost <= MAX_TOOL_CHARS:
        return False
    record.tools_full = True
    _bound(record, TEXT_LIMIT)
    return True


def _past(state: Any, key: str, record: _Turn, cost: int) -> bool:
    """Whether *cost* more characters of a tool text pass the bound *record* charges
    them to: :data:`MAX_TOOL_CHARS` when watched, else :data:`MAX_TEXT_CHARS`."""
    if record.watched:
        return _past_tools(record, cost)
    return _past_text(state, key, record, cost)


def _leave(state: Any, key: str, record: _Turn) -> None:
    """End *record*, which nobody watches, ``incomplete`` past :data:`MAX_TEXT_CHARS`:
    it leaves the book, its readers get the terminal event, and the turn runs on."""
    records = book(state)
    if records is not None and records.turns.get(key) is record:
        del records.turns[key]
    slot = getattr(state, "_slots", {}).get(key)
    if record.starter and slot is not None and not getattr(slot, "_app_rows_end", False):
        # The reply so far, the part that passed the bound included, is a row of its own
        # and stays the app's; nothing the turn writes after it is. A turn a steer joined has no starter:
        # its cut and mark stand.
        cut = getattr(slot, "_steer_segment_cut", None)
        if cut is not None:
            try:
                cut(interrupted=False)
            except Exception:  # noqa: BLE001 - the record still ends
                logger.warning("Crew API chat stream segment cut failed for slot %s", key)
        slot._app_rows_end = True
    record.end("incomplete")


def _fits(state: Any, key: str, record: _Turn, kind: str, cost: int, *, cut: bool) -> bool:
    """Whether *record* can keep one more part of *kind* costing *cost* characters.
    *cut* when the caller already kept a tool part's long text as :data:`_TEXT_CUT`
    because the record is past its bound (:func:`_past`). The caller charges the cost.
    A part past :data:`MAX_PARTS` is refused before its cost is weighed, so it never
    ends a record or fills its tool budget."""
    if kind in _COUNTED or kind == _RESULT:
        if kind in _COUNTED and not _has_room(record):
            # Only the excess part is refused, watched or not: the reply text and the
            # results of the calls already kept still come, until the turn ends.
            _bound(record, PART_LIMIT)
            return False
        return cut or not _past(state, key, record, cost)
    if kind in _MARKS and record.watched:
        return _keeps_mark(record, kind)
    return not _past_text(state, key, record, cost)


def _has_room(record: _Turn) -> bool:
    """Whether *record* holds fewer than :data:`MAX_PARTS` counted tool parts."""
    return record.tools < MAX_PARTS


def _keeps_mark(record: _Turn, kind: str) -> bool:
    """Whether a watched *record* keeps one more segment mark of *kind*.

    The rule: a drop withdraws only text recorded after the last kept cut, and text the
    record holds is never withdrawn because a cut is missing. So a mark costs nothing
    toward :data:`MAX_TEXT_CHARS` and is never refused for it; once the record takes
    no more text, a mark is kept only while text came since the last kept mark (else
    it changes nothing). At :data:`MAX_PARTS` marks one more mark is kept to close that
    text, and the record then takes no more text and no more marks. A drop refused
    after that leaves its withdrawn text in the record, in a turn already
    ``incomplete``: losing recorded text is worse."""
    if record.closed:
        return False
    if record.marks >= MAX_PARTS:
        record.closed = True
        _bound(record, PART_LIMIT)
        _full(record)
        return record.open_text
    if not record.open_text and (record.full or kind == _DROP):
        # A drop with no text since the last mark withdraws nothing.
        return False
    return True


def open_run(state: Any, session_key: str) -> tuple[str, int] | None:
    """Open the record of the scheduler's run on *session_key* in the tab bound to it.

    Returns the record's slot key and turn, which the run feeds and closes it by, or
    ``None`` when no tab is bound to *session_key* or the tab runs a turn of its own.
    The run is numbered as the tab's next turn would be, its prompt counted. Never
    raises.
    """
    try:
        from kiro_crew.dashboard.state import durable_row_count
        from kiro_crew.session_surface import cron_tab_name

        if state is None:
            return None
        slot = state.get_slot(cron_tab_name(session_key))
        if slot is None or slot.linked_session_key != session_key or slot.running:
            return None
        turn = int(getattr(slot, "_disk_older_durable_count", 0) or 0)
        turn += durable_row_count(slot.messages) + 1
        open_turn(state, slot, turn, session_key=session_key)
        record = running(state, slot.key)
        if record is None or record.turn != turn:
            return None
        record.elsewhere = True
        return slot.key, turn
    except Exception as exc:  # noqa: BLE001 - the run never fails for it
        logger.warning("Crew API chat stream run not opened: %s", type(exc).__name__)
        return None


def _add(
    state: Any,
    key: str,
    kind: str,
    text: str = "",
    *,
    payload: Any = None,
    size: int = 0,
    cut: bool = False,
) -> bool:
    """Append one part to the record of slot *key*: *text*, or *payload* costing *size*
    characters (*cut*: see :func:`_fits`). Whether it was appended; never raises."""
    try:
        record = running(state, key)
        if record is None or record.result is not None:
            return False
        if payload is None and not (text or kind in _MARKS):
            return False
        cost = (len(text) or 1) if payload is None else max(size, 1)
        if not _fits(state, key, record, kind, cost, cut=cut):
            return False
        if kind in _MARKS and record.watched:
            # Free for a watched record (:func:`_keeps_mark`); MAX_PARTS bounds them.
            record.add(kind, text, 0)
        elif payload is None:
            record.add(kind, text)
        else:
            record.add(kind, payload, cost)
        return True
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat stream record not fed: %s", type(exc).__name__)
        return False


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


#: How every redaction marker of the Crew API's redactor begins
#: (``kiro_crew.security``: ``[REDACTED: credential]`` and the like).
REDACTION_MARK_OPEN: Final = "[REDACTED: "


def whole_marks(text: str, end: int) -> int:
    """*end*, or the start of the redaction marker it would cut in half, so that
    ``text[:end]`` never ends inside a marker."""
    start = text.rfind(REDACTION_MARK_OPEN, 0, end + len(REDACTION_MARK_OPEN) - 1)
    if start == -1 or start >= end:
        return end
    close = text.find("]", start)
    return end if 0 <= close < end else start


#: How ``chat_utils._redact_tool_field`` ends a field it cut at its bound (its 1 MB
#: cap, or a label's 200 bytes): ``"\n… [truncated at 1,000,000 bytes]"``.
_TRUNCATED: Final = re.compile(r"\n… \[truncated at [0-9][0-9,]* bytes\]\Z")


def _full_scan(redact: Callable[[str], str], text: str) -> str:
    """*redact* applied to *text* in full, whatever the owner's redaction setting.

    The seams that feed a record run inside the turn's chat output seam, where the
    credential pass stands down when the owner turned redaction off: the dashboard
    shows the owner the text as written. The Crew API's answer is redacted whatever
    that setting is, and a text cut here or before must be redacted before the cut,
    or the answer's own pass meets only a fragment it cannot match."""
    from kiro_crew.security.redaction_switch import always_scan

    with always_scan():
        return redact(text)


def _engine_cut_mark(cap: int) -> str:
    """The mark a watched record adds to a tool output the gateway's ACP parser cut at
    *cap* characters, which it cuts with no mark of its own."""
    return f"\n… [truncated at {cap:,} characters]"


def _given(record: _Turn, value: object, *, output: bool = False) -> str:
    """*value*'s text as a watched *record* keeps it for the Crew API's answer.

    The seams that feed a record get a tool's texts as the chat's frames carry them,
    which ``chat_utils._redact_tool_field`` has already cut at its bound, after a
    credential pass that stands down with the owner's redaction off. The whole text is
    gone by then, so a field that arrives cut is kept as far as a stream redactor
    would send it with more still to come: what it holds back at the cut, where a
    credential the cut split would begin, is never kept. The rest is redacted in full,
    and the cut's mark stays. A tool's *output* is cut before that, by the gateway's
    ACP parser, to ``session_directive.MAX_TOOL_RESULT_CHARS`` with no mark
    (``acp/_dispatch_parts/tool_result_events.py``, ``acp/client_tool_events.py``): an
    output that long is taken as cut there, kept by the same rule, and given a mark
    (:func:`_engine_cut_mark`). Any other text is kept as given: the answer redacts it
    whole (``crew_api_response_feed``). A record nobody watches keeps every text as
    given: its readers get the texts the dashboard shows."""
    text = _text(value)
    if not record.watched or not text:
        return text
    found = _TRUNCATED.search(text)
    if found is not None:
        kept, mark = text[: found.start()], found.group(0)
    else:
        from kiro_crew.session_directive import MAX_TOOL_RESULT_CHARS

        if not output or len(text) < MAX_TOOL_RESULT_CHARS:
            return text
        kept, mark = text, _engine_cut_mark(MAX_TOOL_RESULT_CHARS)
    from kiro_crew.security import StreamRedactor

    return _full_scan(StreamRedactor().feed, kept) + mark


def _label_cut(record: _Turn, value: object) -> tuple[str, bool]:
    """*value*'s text, and whether it was cut: cut to :data:`LABEL_MAX` on a watched
    *record*. A record nobody watches keeps it whole, as its text bound already guards
    its memory. A watched record's long label is first passed whole through the
    redactor the Crew API gives reply text (``openai_compat._redact``), whatever the
    owner's redaction setting (:func:`_full_scan`), so the cut keeps no part of a
    credential that the answer's own redaction would miss once cut, and never cuts a
    redaction marker in half."""
    text = _given(record, value)
    if len(text) <= LABEL_MAX or not record.watched:
        return text, False
    from kiro_crew.dashboard.openai_compat import _redact

    text = _full_scan(_redact, text)
    if len(text) <= LABEL_MAX:
        return text, False
    return text[: whole_marks(text, LABEL_MAX - len(_LABEL_CUT))] + _LABEL_CUT, True


def _label(record: _Turn, value: object) -> str:
    """*value*'s text as :func:`_label_cut` gives it; a cut sets the watched *record*'s
    reason to :data:`TEXT_LIMIT`, as the output shows the label."""
    text, cut = _label_cut(record, value)
    if cut:
        _bound(record, TEXT_LIMIT)
    return text


def _gateway_result_call(slot: Any, server: object, tool_name: object) -> bool:
    """Whether a call of *slot* that names *server* and *tool_name* is the result tool
    the gateway gave the slot's own ``json_schema`` turn (``submit_result`` on
    ``kirocrew-core``, ``crew_api_structured_output``). It is Kiro Crew's way to hand
    that turn its answer, not a tool the caller or the Bot chose: the record holds
    nothing of it, so no reader gives it as an item and no bound counts it. The names
    are the identity the host read from the frame (``chat_utils._tool_identity_fields``),
    and only while the slot runs a result turn: the same names on any other session
    are an ordinary call."""
    from kiro_crew.mcp_tools.catalog.result import RESULT_TOOL
    from kiro_crew.session_directive import CORE_MCP_SERVER

    if server != CORE_MCP_SERVER or tool_name != RESULT_TOOL or slot is None:
        return False
    from kiro_crew.dashboard.crew_api_structured_output import turn_of

    return turn_of(slot) is not None


def _ending(record: _Turn, call: str) -> bool:
    """Whether a refining frame of *call*, whose result came, is kept by *record*: a
    watched one, with that result or a refinement of the call its last part. An engine
    can send a call's last input with its result (an OpenCode edit's diff), and the
    gateway gives that update as the result, then the refinement
    (``acp/client_turn.py``). The Crew API's answer shows it (``crew_api_response_stream``,
    ``Events.call``); a record nobody watches keeps the input as of the result."""
    if not record.watched or not record.parts:
        return False
    kind, payload = record.parts[-1]
    return kind in (_RESULT, _CALL) and payload["call"] == call


def note_tool_call(state: Any, key: str, frame: dict[str, Any]) -> None:
    """A ``tool_call`` frame of slot *key* went out, with its redacted texts: the call
    opens, or a refining frame names its fields anew, right after the call's result too
    (:func:`_ending`). Never raises."""
    try:
        call = frame.get("tool_call_id")
        record = running(state, key)
        if record is None or not isinstance(call, str) or not call:
            return
        if call in record.done and not _ending(record, call):
            return
        if _id_key(call) in record.left_out or _id_key(call) in record.own_calls:
            return
        server, tool_name = frame.get("mcp_server"), frame.get("tool_name")
        if call not in record.calls and _gateway_result_call(
            getattr(state, "get_slot", lambda _key: None)(key), server, tool_name
        ):
            # Its later frames and its result are left out too: none is counted.
            record.data.pop(call, None)
            if len(record.own_calls) < MAX_PARTS:
                record.own_calls.add(_id_key(call))
            return
        if len(call) > LABEL_MAX and record.watched:
            # Not kept, nor its call: it is left out, and counted once.
            _bound(record, PART_LIMIT)
            _leave_out(record, call)
            return
        # A shell call's title is its whole command; it is cut to bound memory.
        title, title_cut = _label_cut(record, frame.get("tool"))
        named = {
            "server": _label(record, frame.get("mcp_server")),
            "tool_name": _label(record, frame.get("tool_name")),
            "title": title,
            "arguments": _given(record, frame.get("input_preview")),
        }
        known = record.calls.get(call)
        # A refining frame keeps what it leaves out, as the dashboard merges it.
        merged = {k: named[k] or (known or {}).get(k, "") for k in _CALL_FIELDS}
        if merged == known:
            return
        size = len(call) + sum(len(v) for v in merged.values())
        # A call past MAX_PARTS is refused by _add before its size is weighed.
        cut = record.watched and _has_room(record) and _past_tools(record, size)
        if cut:
            held = known["arguments"] if known else ""
            merged["arguments"] = held if merged["arguments"] == held else _TEXT_CUT
            size = len(call) + sum(len(v) for v in merged.values())
        if merged == known:
            return
        # The title is the item's name only when the call has no tool name, and only
        # the owner's reader gives it: that reader says the turn was cut.
        # A refining frame that names no title keeps the cut fact of the one kept.
        cut_title = title_cut if named["title"] else call in record.cut_titles
        part = {"call": call, **merged, "title_cut": cut_title, **_said(record, call)}
        if _add(state, key, _CALL, payload=part, size=size, cut=cut):
            record.calls[call] = merged
            if record.starter and record.steering > 0:
                record.past_app.add(call)  # opened while a steer is sent (:data:`PAST_APP`)
            # Only a call it holds is marked, so the set stays within MAX_PARTS.
            if cut_title:
                record.cut_titles.add(call)
            else:
                record.cut_titles.discard(call)
        elif known is None and record.bounded is not None:
            # Left out past a bound: its later frames and its result are left out too.
            _leave_out(record, call)
    except Exception as exc:  # noqa: BLE001 - the broadcast never fails for it
        logger.warning("Crew API chat stream call not fed: %s", type(exc).__name__)


def _id_key(call: str) -> str:
    """How :attr:`_Turn.left_out` holds *call*: a digest of an id past :data:`LABEL_MAX`."""
    if len(call) <= LABEL_MAX:
        return call
    import hashlib

    return "#" + hashlib.sha256(call.encode("utf-8", "surrogatepass")).hexdigest()


def _leave_out(record: _Turn, call: str) -> None:
    """Count the tool call *call* left out, once while :attr:`_Turn.left_out` has room."""
    record.omitted += 1
    record.data.pop(call, None)
    if len(record.left_out) < MAX_PARTS:
        record.left_out.add(_id_key(call))
    # shortcut: past MAX_PARTS left-out ids a refining frame of a call not kept counts
    # it again; keep a bounded digest of the ids if real turns ever get there.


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
        output = _given(record, frame.get("output"), output=True)
        held = record.outputs.get(call)
        if frame.get("final") is not True:
            if output and output != held:
                # Only the latest is kept, so only the change is charged.
                cost = len(output) - len(held) if held is not None else len(call) + len(output)
                if not _past(state, key, record, cost):
                    if record.watched:
                        record.tool_size += cost
                    else:
                        record.size += cost
                    record.outputs[call] = output
                elif record.watched and held is None:
                    # Refused past the bound: a final frame with no output gives it as cut.
                    record.tool_size += len(call) + len(_TEXT_CUT)
                    record.outputs[call] = _TEXT_CUT
            return
        if held is not None:
            # The result part holds the output now and is charged for it below.
            del record.outputs[call]
            if record.watched:
                record.tool_size -= len(call) + len(held)
            else:
                record.size -= len(call) + len(held)
        output = output or held or ""
        cut = record.watched and _past_tools(record, len(call) + len(output))
        if cut and output:
            output = _TEXT_CUT
        part = {"call": call, "output": output, **_said(record, call)}
        if call in record.past_app:
            part[PAST_APP] = True
        if _add(state, key, _RESULT, payload=part, size=len(call) + len(output), cut=cut):
            record.done.add(call)
    except Exception as exc:  # noqa: BLE001 - the broadcast never fails for it
        logger.warning("Crew API chat stream result not fed: %s", type(exc).__name__)


def note_tool_data(
    state: Any, key: str, call: str, patch: dict[str, Any], sizes: dict[str, int]
) -> None:
    """The engine said *patch* of the tool call *call* of slot *key*
    (``crew_tool_data.shown_facts``), whose long parts take *sizes* bytes. It is noted
    before the frame that draws it, so the item the frame opens or ends carries it. Only
    the owner's stream gives it. Never raises.

    It is charged to :attr:`_Turn.data_size`, with the approvals' options, so it never ends
    a record or takes room from the texts: past :data:`MAX_TOOL_CHARS` a later input, edit
    list or location list that does not fit is left out, and its flag says so
    (``crew_tool_data.fitted``)."""
    try:
        record = running(state, key)
        if record is None or record.result is not None or call in record.done:
            return
        if _id_key(call) in record.left_out or _id_key(call) in record.own_calls:
            return
        held = record.data.get(call)
        if held is None and len(record.data) >= MAX_PARTS:
            return
        from kiro_crew.dashboard import crew_tool_data

        patch, used = crew_tool_data.fitted(patch, sizes, MAX_TOOL_CHARS - record.data_size)
        record.data_size += used
        record.data[call] = crew_tool_data.merged(held, patch)
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat stream call data not fed: %s", type(exc).__name__)


def forget_tool_data(state: Any, key: str, call: str) -> None:
    """Hold nothing more of what the engine said of the call *call* of slot *key*: its id
    is another call's too (``chat_tool_data``). A part already in the record keeps what it
    said, so every reader gets the same events."""
    record = running(state, key)
    if record is not None:
        record.data.pop(call, None)


def _said(record: _Turn, call: str) -> dict[str, Any]:
    """What a part of *call* carries of what the engine said so far; nothing for none."""
    data = record.data.get(call)
    return {} if data is None else {"data": data}


def note_stop_reason(state: Any, key: str, word: str | None) -> None:
    """The engine ended the turn of slot *key* with *word* (redacted), or gave none."""
    record = running(state, key)
    if record is not None and record.result is None:
        record.stop_reason = word


def _permission_meta(slot: Any, request_id: str) -> dict[str, Any] | None:
    """The meta of the permission row the card of *request_id* drew, as the approval
    record reads it (``crew_api_approvals.live_approvals``), else ``None``."""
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
        from kiro_crew.dashboard.crew_tool_data import ask_of

        if _gateway_result_call(slot, meta.get("mcp_server"), meta.get("tool_name")):
            return
        server, name = _label(record, meta.get("mcp_server")), _label(record, meta.get("tool_name"))
        title, title_cut = _label_cut(record, meta.get("tool_title"))
        arguments = _given(record, meta.get("tool_input"))
        if not record.watched:
            # The bound the Owner approval list gives the same request's input. A watched
            # record keeps it whole: its text bound guards its memory, and the answer
            # cuts it to TOOL_TEXT_MAX with a mark (crew_api_response_feed).
            arguments = arguments[:PENDING_ARGUMENTS_MAX]
        future = getattr(slot, "_approval_futures", {}).get(request_id)
        said = ask_of(future, meta.get("tool_call_id"))
        ask = _Ask(
            record=record,
            request_id=request_id,
            server_label=server or BUILTIN,
            name=name or title,
            arguments=arguments,
            lookup=lookup,
            tool_name=name,
            title_cut=title_cut,
            tool_call_id=said.tool_call_id,
            options=said.options,
            options_truncated=said.options_truncated,
            tool_call_id_truncated=said.tool_call_id_truncated,
        )

        def size() -> int:
            return len(request_id) + len(ask.server_label) + len(ask.name) + len(ask.arguments)

        said_size = len(ask.tool_call_id or "")
        if ask.options is not None:
            said_size += len(json.dumps(ask.options, ensure_ascii=False))
        if record.data_size + said_size > MAX_TOOL_CHARS:
            # What stays is bounded by MAX_PARTS: how to answer, and an id of at most what
            # a watched record would keep of a call.
            said_size = 0
            if ask.options is not None:
                ask.options, ask.options_truncated = said.least, True
            if len(ask.tool_call_id or "") > LABEL_MAX:
                ask.tool_call_id, ask.tool_call_id_truncated = None, True
        # An approval past MAX_PARTS is refused by _add before its size is weighed.
        cut = record.watched and _has_room(record) and _past_tools(record, size())
        if cut and ask.arguments:
            ask.arguments = _TEXT_CUT
        if not _add(state, slot.key, _ASK, payload=ask, size=size(), cut=cut):
            if record.bounded is not None:
                record.omitted += 1
            return
        record.data_size += said_size
        if now or record.watched:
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


def close_turn(state: Any, key: str, turn: int, result: str | None) -> str | None:
    """End the record of turn *turn* of slot *key* with *result*. Never raises. Returns the
    result the turn's other events give, None when *result* is.

    A turn the Crew API stops whose agent does not confirm has its session restarted, and
    its runner reads that as a failure: the record ends ``cancelled``, as its caller was
    told. So does a scheduled run cut between an attempt that died and its retry.
    """
    try:
        records = book(state)
        if records is not None and records.starts.get(key, (None,))[0] == turn:
            del records.starts[key]
            if (slot := getattr(state, "_slots", {}).get(key)) is not None:
                slot._app_rows_end = False
        record = records.turns.get(key) if records is not None else None
        if records is None or record is None or record.turn != turn:
            return result
        del records.turns[key]
        if record.stopping and (
            result == "failed" or (record.elsewhere and result in (None, "incomplete"))
        ):
            result = "cancelled"
        record.end(result or "incomplete")
    except Exception as exc:  # noqa: BLE001 - the turn never fails for it
        logger.warning("Crew API chat stream record not closed: %s", type(exc).__name__)
    return result


class _Builder:
    """The stream events of one record, made in order; the same for every reader."""

    def __init__(self, record: _Turn, chat: str, *, app: bool = False) -> None:
        self._record = record
        #: An app reads this stream: a result part marked :data:`PAST_APP` gives its
        #: call without the output.
        self._app = app
        #: Kept to the end: a let-go gives the record a new one for later streams.
        self._response_id = record.response_id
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
        #: The tool call ids whose item is done: a refining frame of one that a
        #: watched record keeps after its result (:func:`_ending`) changes nothing here.
        self._ended: set[str] = set()

    def _event(self, kind: str, **fields: Any) -> dict[str, Any]:
        event = {"type": kind, "sequence_number": self._sequence, **fields}
        self._sequence += 1
        return event

    def _item_id(self) -> str:
        return f"msg_{self._response_id[5:]}_{self._index}"

    def _at(self) -> dict[str, Any]:
        return {"item_id": self._item_id(), "output_index": self._index, "content_index": 0}

    def response(self, status: str, *, incomplete: str | None = None) -> dict[str, Any]:
        record = self._record
        return {
            "id": self._response_id,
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
            "incomplete_details": None if incomplete is None else {"reason": incomplete},
            "metadata": {"chat": self._chat, "turn": str(record.turn)},
            "usage": None,
            "crew": {
                "stop_reason": record.stop_reason if status != "in_progress" else None,
                "message_ids": list(record.message_ids),
            },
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

    @staticmethod
    def _call_crew(call: str | None, data: dict[str, Any] | None) -> dict[str, Any]:
        from kiro_crew.dashboard.crew_tool_data import fields

        return {"tool_call_id": call, **fields(data)}

    def _call(self, part: dict[str, Any]) -> list[dict[str, Any]]:
        named = {k: part[k] for k in _CALL_FIELDS}
        call = part["call"]
        if call in self._ended:
            return []
        if call in self._calls:
            # A refining frame: its fields show when the call is done.
            self._calls[call][1].update(self._call_fields(named))
            return []
        from kiro_crew.dashboard.crew_tool_data import shown_id

        events = self._close_text()
        item = {
            "type": "mcp_call",
            "id": f"mcp_{self._response_id[5:]}_{self._index}",
            "status": "in_progress",
            **self._call_fields(named),
            "output": None,
            "error": None,
            "crew": self._call_crew(shown_id(call), part.get("data")),
        }
        self._calls[call] = (self._index, item)
        self._items.append(item)
        events.append(
            self._event("response.output_item.added", output_index=self._index, item=dict(item))
        )
        self._index += 1
        return events

    def _call_done(
        self, call: str, status: str, output: str | None, data: dict[str, Any] | None
    ) -> list[dict[str, Any]]:
        index, item = self._calls.pop(call)
        self._ended.add(call)
        crew = self._call_crew(item["crew"]["tool_call_id"], data)
        item.update(status=status, output=output, crew=crew)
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
            "crew": {
                "tool_call_id": ask.tool_call_id,
                "tool_call_id_truncated": ask.tool_call_id_truncated,
                "options": ask.options,
                "options_truncated": ask.options_truncated,
            },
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
            if self._app and text.get(PAST_APP):
                return self._call_done(text["call"], "completed", None, None)
            return self._call_done(text["call"], "completed", text["output"], text.get("data"))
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
        incomplete = None
        if self._record.bounded == PART_LIMIT and status in ("completed", "incomplete"):
            # It left calls or approvals out past MAX_PARTS: the end says so.
            status, incomplete = "incomplete", PART_LIMIT
            last = terminal_event(status)
        events = []
        if self._open:
            events = self._close_item("completed" if status == "completed" else "incomplete")
        # A call whose result never came ended with the turn.
        for call in list(self._calls):
            events += self._call_done(call, "incomplete", None, self._record.data.get(call))
        return [*events, self._event(last, response=self.response(status, incomplete=incomplete))]
