"""What one ``POST /v1/responses`` turn said, in order: its reply text, its tool calls
and their results, and the approvals it raised.

The reply text is always the turn's rows': the text of its ``chunk`` rows, or of its
first ``assistant`` row (:attr:`Feed.collected`). The turn's live record
(``crew_api_chat_stream``), which the gateway keeps for every running turn and keeps on
for this route's slot after the turn ends (``crew_api_chat_stream.watch``), is read
when the turn has one, only to place each tool call, result and approval among that
text: each text part of the record marks where the row holding the same text goes.
Text the record holds that no row holds is left out, and a row's text the record did
not take (past its bounds) is given where the read reached. A drop in the record
withdraws nothing. A turn with no record, one that never reached its engine, is read
from its rows alone. The source is chosen once, when the turn first says something.
In a chat an app opened, the records read are those of the response's own turn and
its recoveries only: a turn the session runs after it, the owner's, keeps a record
under the same slot that this answer never reads.

What a caller is given of a call or an approval:

* The machine owner: the texts the dashboard shows, as the chat's items give them
  (``crew_api_chat_items``): ``server_label`` is the MCP server, else ``builtin``;
  ``name`` is the tool's name, else the call's title; ``arguments`` and ``output`` are
  the call's input and result. A refining frame right after the result (an engine
  that sends the last input with it) still names them, as the dashboard shows them
  (``crew_api_response_stream``).
* An app credential, as the public approval routes give an app a tool
  (``crew_api_public_approvals``): ``name`` only when the engine named the tool, never
  the call's title, which the model can write; else ``internal tool``. ``arguments``
  is empty and ``output`` is null: the input and the result can hold what the Bot
  read on the owner's machine. ``server_label`` is the engine's, as for the owner.

Every text of a call or an approval the live answer gives (its server, its name or
title, its arguments, its output) is passed through the redactor the Crew API gives
reply text, whatever the dashboard's own redaction setting is, before it is cut and
charged (:data:`TOOL_TEXT_MAX`); a cut never ends inside a redaction marker. The JSON
answer and the stream give the same redacted text, a refining frame's new arguments
included. A text the chat's frame already cut at its bound (``chat_utils._redact_tool_field``)
keeps none of what a stream redactor holds back at the cut (``crew_api_chat_stream._given``).

A tool's output reaches the chat's frames already cut by the gateway's ACP parser to
``session_directive.MAX_TOOL_RESULT_CHARS`` characters
(``acp/_dispatch_parts/tool_result_events.py`` ``_build_tool_result_event``,
``acp/client_tool_events.py``), with no mark, after a credential pass that stands down
in the chat turn when the owner turned redaction off. The record never has the whole
output, so an output that long is taken as cut there: the record keeps it as it keeps
a field the frame cut, with no part of a credential the cut could have split, and with
a mark of the cut (``crew_api_chat_stream._given``). A shorter output is given whole.

Known limit: a record stops taking what is past its bounds while the turn runs on
(``crew_api_chat_stream.MAX_TEXT_CHARS``, ``MAX_TOOL_CHARS``, ``MAX_PARTS``). The
output then holds the whole reply and every tool part the record kept,
:attr:`Feed.bounded` says the first bound passed, and :attr:`Feed.omitted` counts the
calls and approvals left out: the live answer is ``incomplete``.

Known limit, as in the chat's own stream (``crew_api_chat_stream``): text the engine
held at a tool call and gives back after the call's frame lands in the message item
after the call. The text is the same, and the chat's items show it before the call.

Only the live answer (the JSON answer and the stream) gives the tool items. The
response's record is made from the rows' text alone, as it always was
(``crew_api_responses._Answering.kept``), so a later read and the conversation's items
give the reply only.
"""

from __future__ import annotations

import json
from typing import Any, Final

from kiro_crew.dashboard import crew_api_chat_stream as live
from kiro_crew.dashboard.crew_api_response_records import MAX_REPLY_BYTES
from kiro_crew.dashboard.crew_api_response_stream import ASK, CALL, CUT, DROP, RESULT, Events
from kiro_crew.dashboard.openai_compat import _redact

#: A part of what the turn said, in order: ``("text", str)``, ``(CALL, call id,
#: fields, late)`` (*late*: a refinement that came right after the call's result,
#: ``Events.call``), ``(RESULT, call id, output)``, ``(ASK, mcp_approval_request item)``,
#: ``(CUT,)`` where a run of text ended, or ``(DROP,)`` where the engine withdrew the
#: open run's text (a model fallback after a refusal, a clear).
Part = tuple[Any, ...]
TEXT: Final = "text"
#: Text given back to the run it was cut from (``crew_api_chat_stream.note_given_back``).
BACK: Final = "back"

#: The name an app is given of a tool the engine did not name.
INTERNAL_TOOL: Final = "internal tool"
#: The most bytes of call and approval texts (arguments and output) one turn's output
#: holds for the owner, counted as the JSON text the answer and the stream write
#: (:func:`json_bytes`), the cut mark included. Each value given is
#: charged in full and never given back: the first frame's, each refinement's new
#: arguments, each result's output and each approval's input, since the stream sends
#: each one. It guards the size of the answer and of the stream. Its size is the most
#: reply text a response's record keeps (``crew_api_response_records.MAX_REPLY_BYTES``).
#: The record keeps none of these texts: only the live answer gives them. A text past
#: it is cut and ends with :data:`CUT_MARK` while the budget has room for the mark, else
#: it is empty, and the turn answers ``incomplete`` with ``turn_token_limit`` unless an
#: earlier bound gave its reason (:attr:`Feed.bounded`).
TOOL_TEXT_MAX: Final = MAX_REPLY_BYTES
CUT_MARK: Final = " [cut]"
#: The characters ``json.dumps`` writes with a two-byte escape.
_SHORT_ESCAPES: Final = frozenset('"\\\b\f\n\r\t')


def _char_bytes(char: str) -> int:
    """The bytes ``json.dumps`` writes for *char*, with its default ``ensure_ascii``:
    printable ASCII as itself, a short escape as 2, any other character as one
    ``\\uXXXX`` escape, or two for a character past the Basic Multilingual Plane."""
    if char in _SHORT_ESCAPES:
        return 2
    if " " <= char <= "~":
        return 1
    return 12 if ord(char) > 0xFFFF else 6


def _shown(text: str) -> str:
    """*text* of a call or an approval as the live answer gives it: through the
    redactor the Crew API gives reply text (``openai_compat._redact``), whatever the
    dashboard's own redaction setting is, as the reply text is."""
    return _redact(text) if text else text


def json_bytes(text: str) -> int:
    """The bytes *text* takes in the JSON the answer and the stream write
    (``json.dumps`` with its default ``ensure_ascii``), its quotes left out."""
    return len(json.dumps(text)) - 2


_ROWS: Final = "rows"
_RECORD: Final = "record"


class Feed:
    """The parts of one turn of *slot*, read as the turn goes. Event-loop only.

    *app* when the turn is an app credential's: its calls and approvals are given as
    an app sees them. *turn* is the turn's lineage generation in a session other turns
    run in too (``crew_api_response_records.turn_task``): only the records of that turn
    and its own recoveries are read, never a later turn's, such as the owner's next
    turn in a chat an app opened. ``None`` reads every record kept for the slot.
    """

    def __init__(
        self,
        state: Any,
        slot: Any,
        *,
        app: bool,
        collected: list[str] | None = None,
        turn: int | None = None,
    ) -> None:
        self._state = state
        self._slot = slot
        self._app = app
        self._turn = turn
        #: The reply text of the turn's rows, as they were read: each ``chunk`` row's,
        #: or the first ``assistant`` row's while none came before it. It is the
        #: reply: text the record holds that no row holds is left out.
        self.collected: list[str] = [] if collected is None else collected
        #: The rows' texts read and not yet placed among the record's parts.
        self._rows: list[str] = []
        self._source: str | None = None
        self._record: Any = None
        self._read = 0
        #: The approval ids given so far: an id is one item of the output.
        self._asked: set[str] = set()
        #: How many records were read before this one: an engine numbers each turn's
        #: calls afresh, so a call's id is kept with its turn's.
        self._turns = 0
        #: What is left of :data:`TOOL_TEXT_MAX` for this turn.
        self._budget = TOOL_TEXT_MAX
        #: Per call, its arguments as named and as given: a refining part that names
        #: the same arguments is not charged again.
        self._arguments: dict[str, tuple[str, str]] = {}
        #: The calls whose result was given: a refining part of one is late.
        self._ended: set[str] = set()
        #: The reason this read itself left something out (a text cut at
        #: :data:`TOOL_TEXT_MAX`, an approval with no id), or the records' reason when
        #: theirs came first.
        self._reason: str | None = None
        #: The approvals left out with no id: their read found none, or was still
        #: under way at the turn's end.
        self._unread = 0
        #: Every part so far, in order.
        self.parts: list[Part] = []

    def _kept(self) -> list[Any]:
        """The records kept for this slot (``crew_api_chat_stream.watch``) that are this
        turn's, oldest first: all of them unless the feed names its turn."""
        kept = live.watched(self._state, self._slot.key)
        if self._turn is None:
            return kept
        return [record for record in kept if record.lineage == self._turn]

    def _found(self) -> Any:
        """The first record of this turn, or ``None``: a cycle's later turns have
        records of their own after it."""
        kept = self._kept()
        return kept[0] if kept else None

    def _bind(self) -> None:
        """Choose the source, once: the turn's record when it has one now."""
        if self._source is not None:
            return
        record = self._found()
        if record is not None:
            self._source, self._record = _RECORD, record
        else:
            self._source = _ROWS

    def changed(self) -> Any:
        """The record's change signal to wait on, taken before :meth:`from_record`
        reads, so a change made between the two is not missed; ``None`` with no record."""
        if self._source is None and self._found() is not None:
            self._bind()
        if self._source != _RECORD:
            return None
        kept = self._kept()
        return (kept[-1] if kept else self._record).changed

    def from_row(self, row: dict[str, Any]) -> list[Part]:
        """The text of a drained *row*: a ``chunk`` row's, or the first ``assistant``
        row's while no text came before it. Given now when the turn is read from its
        rows; else placed among the record's parts by :meth:`from_record`."""
        role = row.get("role")
        if role != "chunk" and not (role == "assistant" and not self.collected):
            return []
        text = row.get("content") or ""
        self.collected.append(text)
        self._bind()
        if self._source != _ROWS:
            self._rows.append(text)
            return []
        part: Part = (TEXT, text)
        self.parts.append(part)
        return [part]

    def _placed(self, kind: str, text: str) -> list[Part]:
        """The rows' texts the record's *text* part of *kind* places: the row that
        holds that text and the unplaced rows before it. A text no row holds is the
        record's alone (a run the chat withheld and settled): it is left out."""
        if text not in self._rows:
            return []
        at = self._rows.index(text)
        placed: list[Part] = [(TEXT, earlier) for earlier in self._rows[:at] if earlier]
        if text:
            placed.append((BACK if kind == live._BACK else TEXT, text))
        del self._rows[: at + 1]
        return placed

    @property
    def from_rows(self) -> bool:
        """Whether the turn is read from its rows, or has said nothing yet."""
        return self._source != _RECORD

    def from_record(self, *, final: bool = False) -> list[Part]:
        """The parts the record added since the last read. An approval whose id is not
        read yet is asked for and the read stops before it, unless *final*: at the
        turn's end such an approval is passed over and counted (:meth:`_ask`)."""
        if self._source is None and self._found() is not None:
            self._bind()
        if self._source != _RECORD:
            return []
        added: list[Part] = []
        while True:
            record = self._record
            while self._read < len(record.parts):
                kind, payload = record.parts[self._read]
                if kind == live._ASK and not payload.settled and not final:
                    payload.start()
                    self.parts.extend(added)
                    return added
                self._read += 1
                if kind in (live._TEXT, live._BACK):
                    added.extend(self._placed(kind, payload))
                    continue
                part = self._part(kind, payload)
                if part is not None:
                    added.append(part)
            # A later turn of the same cycle (a sub-agent's synthesis, a queued
            # continuation) opened a record of its own once this one ended: read it
            # next, its text after a cut.
            kept = self._kept()
            if self._turns + 1 >= len(kept) or record.result is None:
                break
            self._turns += 1
            self._record, self._read = kept[self._turns], 0
            added.append((CUT,))
        # The rows' texts the records did not take, past a bound: the reply is the
        # rows', so they are given here, where the read reached.
        added.extend((TEXT, text) for text in self._rows if text)
        self._rows.clear()
        self.parts.extend(added)
        return added

    def _read_records(self) -> list[Any]:
        if self._source != _RECORD:
            return []
        return self._kept()[: self._turns + 1]

    def _records_bounded(self) -> str | None:
        return next((r.bounded for r in self._read_records() if r.bounded), None)

    def _left_out(self, reason: str) -> None:
        """This read left something out for *reason*; an earlier bound's reason stays."""
        if self._reason is None:
            self._reason = self._records_bounded() or reason

    @property
    def bounded(self) -> str | None:
        """Why the turn said more than its output holds, the first bound passed: the
        ``incomplete_details`` reason of this read's own cut, or of the first record this
        turn was read from that passed a bound."""
        return self._reason or self._records_bounded()

    @property
    def omitted(self) -> int:
        """How many tool calls and approvals the records this turn was read from left
        out past a bound, and the approvals left out with no id."""
        return self._unread + sum(record.omitted for record in self._read_records())

    def pending(self) -> list[Any]:
        """The id reads still under way of the approvals in this turn's records."""
        return [
            payload.task
            for record in self._kept()
            for kind, payload in record.parts
            if kind == live._ASK and payload.task is not None and not payload.task.done()
        ]

    def _part(self, kind: str, payload: Any) -> Part | None:
        if kind == live._CALL:
            call = self._call_id(payload["call"])
            return (CALL, call, self._call_fields(call, payload), call in self._ended)
        if kind == live._RESULT:
            output = None if self._app else self._bounded(payload["output"])
            call = self._call_id(payload["call"])
            self._ended.add(call)
            return (RESULT, call, output)
        if kind == live._ASK:
            return self._ask(payload)
        if kind == live._CUT:
            return (CUT,)
        # A drop withdraws nothing here: the rows it came after still hold the text.
        return None

    def _call_id(self, call: str) -> str:
        return call if not self._turns else f"{self._turns}:{call}"

    def _bounded(self, text: str) -> str:
        """*text*, redacted (:func:`_shown`), then cut to what is left of the turn's
        budget for call texts: the charge counts the redacted text, and a cut never
        ends inside a redaction marker. With no budget left the text is given as empty,
        so it is not redacted."""
        if text and self._budget > 0:
            text = _shown(text)
        cost = json_bytes(text)
        if cost <= self._budget:
            self._budget -= cost
            return text
        self._left_out(live.TEXT_LIMIT)
        # The mark is charged too: the cut text and its mark stay within the budget.
        room = self._budget - len(CUT_MARK)
        self._budget = 0
        if room < 0:
            return ""
        end = 0
        for char in text:
            room -= _char_bytes(char)
            if room < 0:
                break
            end += 1
        return text[: live.whole_marks(text, end)] + CUT_MARK

    def _call_arguments(self, call: str, arguments: str) -> str:
        """*arguments* of *call*, bounded. A part naming the arguments the call holds
        adds no mark of them and is not charged; new arguments are a refinement mark's
        and are charged in full, the old charge kept: the stream keeps each value."""
        known = self._arguments.get(call)
        if known is not None and known[0] == arguments:
            return known[1]
        given = self._bounded(arguments)
        self._arguments[call] = (arguments, given)
        return given

    def _call_fields(self, call: str, named: dict[str, str]) -> dict[str, str]:
        if self._app:
            return {
                "server_label": _shown(named["server"]) or live.BUILTIN,
                "name": _shown(named["tool_name"]) or INTERNAL_TOOL,
                "arguments": "",
            }
        if not named["tool_name"] and named["title_cut"]:
            # The name is the title the record cut at its label bound.
            self._left_out(live.TEXT_LIMIT)
        return {
            "server_label": _shown(named["server"]) or live.BUILTIN,
            "name": _shown(named["tool_name"] or named["title"]),
            "arguments": self._call_arguments(call, named["arguments"]),
        }

    def _ask(self, ask: Any) -> Part | None:
        if ask.approval_id is None:
            # Its read found no id, or was not done at the turn's end: it is left out,
            # and said so.
            self._unread += 1
            self._left_out(live.PART_LIMIT)
            return None
        if ask.approval_id in self._asked:
            return None
        self._asked.add(ask.approval_id)
        item = {
            "type": "mcp_approval_request",
            "id": ask.approval_id,
            "server_label": _shown(ask.server_label),
            "name": _shown(ask.name),
            "arguments": ask.arguments,
        }
        if self._app:
            item["name"] = _shown(ask.tool_name) or INTERNAL_TOOL
            item["arguments"] = ""
        else:
            if not ask.tool_name and ask.title_cut:
                # The name is the title the record cut at its label bound.
                self._left_out(live.TEXT_LIMIT)
            item["arguments"] = self._bounded(item["arguments"])
        return (ASK, item)

    def output(self, item_id: str, status: str, *, text: bool = True) -> list[dict[str, Any]]:
        """The ``Response``'s output for a turn that ended as *status*, its first message
        item *item_id*: the text between two tool items is one message item. A cut ends
        no item. Without *text* it is the tool items alone, each in the place the stream
        of a turn that sends no reply text gives it.

        A turn with no tool item has its reply redacted whole, as the JSON answer has
        always redacted it. With tool items the runs of text are redacted as one
        stream, as the stream redacts them: each run is fed to the one redactor, and
        what it holds back at a tool item goes on in the next message item, or the
        last, so a secret a tool item splits is redacted whole. A run whose text was
        all held back opens no message item."""
        events = Events(item_id)
        run: list[str] = []
        whole = not any(part[0] in (CALL, ASK) for part in self.parts)

        def flush() -> None:
            if run:
                if whole:
                    events.delta(_redact("".join(run)))
                else:
                    events.run("".join(run))
                run.clear()

        for part in self.parts if text else [p for p in self.parts if p[0] in (CALL, RESULT, ASK)]:
            if part[0] in (TEXT, BACK):
                run.append(part[1])
                continue
            if part[0] == CUT:
                events.cut()
                continue
            if part[0] == DROP:
                # The open segment's text is withdrawn: it was never said.
                run.clear()
                events.drop()
                continue
            flush()
            if part[0] == CALL:
                events.call(part[1], part[2], late=part[3])
            elif part[0] == RESULT:
                events.result(part[1], part[2])
            else:
                events.ask(part[1])
        flush()
        ended = events.end({"status": status, "output": []})
        output: list[dict[str, Any]] = ended[-1]["response"]["output"]
        return output


def feed_events(events: Events, part: Part) -> list[dict[str, Any]]:
    """The stream events of one *part*."""
    if part[0] == TEXT:
        return events.text(part[1])
    if part[0] == BACK:
        return events.back(part[1])
    if part[0] == CALL:
        return events.call(part[1], part[2], late=part[3])
    if part[0] == RESULT:
        return events.result(part[1], part[2])
    if part[0] == CUT:
        return events.cut()
    if part[0] == DROP:
        return events.drop()
    return events.ask(part[1])
