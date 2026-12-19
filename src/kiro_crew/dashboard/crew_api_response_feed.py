"""What one ``POST /v1/responses`` turn said, in order: its reply text, its tool calls
and their results, and the approvals it raised.

The turn's live record (``crew_api_chat_stream``), which the gateway keeps for every
running turn and keeps on for this route's slot after the turn ends
(``crew_api_chat_stream.watch``), is read when the turn has one: it holds the reply text as the chat's
wire sent it, already redacted, and each tool call, result and approval in its place.
A turn with no record, one that never reached its engine, is read from its rows as
before: the reply text of its ``chunk`` rows, or of its first ``assistant`` row. The
source is chosen once, when the turn first says something, so the two are never
mixed.

What a caller is given of a call or an approval:

* The machine owner: the texts the dashboard shows, as the chat's items give them
  (``crew_api_chat_items``): ``server_label`` is the MCP server, else ``builtin``;
  ``name`` is the tool's name, else the call's title; ``arguments`` and ``output`` are
  the call's input and result, redacted.
* An app credential, as the public approval routes give an app a tool
  (``crew_api_public_approvals``): ``name`` only when the engine named the tool, never
  the call's title, which the model can write; else ``internal tool``. ``arguments``
  is empty and ``output`` is null: the input and the result can hold what the Bot
  read on the owner's machine. ``server_label`` is the engine's, as for the owner.

Known limit: past its text bound (``crew_api_chat_stream.MAX_TEXT_CHARS``) the record
keeps the reply and its cuts, each approval without its arguments, each call with its
arguments ``[cut]``, and the end of each call, with no output (``[cut]`` for the
owner).

Known limit, as in the chat's own stream (``crew_api_chat_stream``): text the engine
held at a tool call and gives back after the call's frame lands in the message item
after the call. The text is the same, and the chat's items show it before the call.
"""

from __future__ import annotations

from typing import Any, Final

from kiro_crew.dashboard import crew_api_chat_stream as live
from kiro_crew.dashboard.crew_api_response_records import MAX_REPLY_BYTES
from kiro_crew.dashboard.crew_api_response_stream import ASK, CALL, CUT, DROP, RESULT, Events
from kiro_crew.dashboard.openai_compat import _redact

#: A part of what the turn said, in order: ``("text", str)``, ``(CALL, call id,
#: fields)``, ``(RESULT, call id, output)``, ``(ASK, mcp_approval_request item)``,
#: ``(CUT,)`` where a run of text ended, or ``(DROP,)`` where the engine withdrew the
#: open run's text (a model fallback after a refusal, a clear).
Part = tuple[Any, ...]
TEXT: Final = "text"
#: Text given back to the run it was cut from (``crew_api_chat_stream.note_given_back``).
BACK: Final = "back"

#: The name an app is given of a tool the engine did not name.
INTERNAL_TOOL: Final = "internal tool"
#: The most characters of call and approval texts (arguments and output) one turn's
#: output holds for the owner: the most reply text a response's record keeps
#: (``crew_api_response_records.MAX_REPLY_BYTES``), so a turn whose calls read large
#: files is still kept. A text past it is cut and ends with :data:`CUT_MARK`.
TOOL_TEXT_MAX: Final = MAX_REPLY_BYTES
CUT_MARK: Final = " [cut]"

_ROWS: Final = "rows"
_RECORD: Final = "record"


class Feed:
    """The parts of one turn of *slot*, read as the turn goes. Event-loop only.

    *app* when the turn is an app credential's: its calls and approvals are given as
    an app sees them.
    """

    def __init__(self, state: Any, slot: Any, *, app: bool) -> None:
        self._state = state
        self._slot = slot
        self._app = app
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
        #: Per call, its arguments as named, as given, and what they were charged: a
        #: refining part of the call is charged only for what it changed.
        self._arguments: dict[str, tuple[str, str, int]] = {}
        #: Every part so far, in order.
        self.parts: list[Part] = []

    def _found(self) -> Any:
        """The first record kept for this slot (``crew_api_chat_stream.watch``), or
        ``None``: a cycle's later turns have records of their own after it."""
        kept = live.watched(self._state, self._slot.key)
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
        kept = live.watched(self._state, self._slot.key)
        return (kept[-1] if kept else self._record).changed

    def from_row(self, row: dict[str, Any]) -> list[Part]:
        """The text of a drained *row*, when the turn is read from its rows: a ``chunk``
        row's, or the first ``assistant`` row's while no text came before it."""
        role = row.get("role")
        if role != "chunk" and not (role == "assistant" and not self.parts):
            return []
        text = row.get("content") or ""
        self._bind()
        if self._source != _ROWS:
            return []
        part: Part = (TEXT, text)
        self.parts.append(part)
        return [part]

    @property
    def from_rows(self) -> bool:
        """Whether the turn is read from its rows, or has said nothing yet."""
        return self._source != _RECORD

    def from_record(self, *, final: bool = False) -> list[Part]:
        """The parts the record added since the last read. An approval whose id is not
        read yet is asked for and the read stops before it, unless *final*: at the
        turn's end such an approval is passed over."""
        if self._source is None and self._found() is not None:
            self._bind()
        if self._source != _RECORD:
            return []
        added: list[Part] = []
        while True:
            record = self._record
            while self._read < len(record.parts):
                kind, payload = record.parts[self._read]
                if kind == live._ASK and not payload.settled:
                    if not final:
                        payload.start()
                        self.parts.extend(added)
                        return added
                self._read += 1
                part = self._part(kind, payload)
                if part is not None:
                    added.append(part)
            # A later turn of the same cycle (a sub-agent's synthesis, a queued
            # continuation) opened a record of its own once this one ended: read it
            # next, its text a new message item.
            kept = live.watched(self._state, self._slot.key)
            if self._turns + 1 >= len(kept) or record.result is None:
                break
            self._turns += 1
            self._record, self._read = kept[self._turns], 0
            added.append((CUT,))
        self.parts.extend(added)
        return added

    def pending(self) -> list[Any]:
        """The id reads still under way of the approvals in this turn's records."""
        return [
            payload.task
            for record in live.watched(self._state, self._slot.key)
            for kind, payload in record.parts
            if kind == live._ASK and payload.task is not None and not payload.task.done()
        ]

    def _part(self, kind: str, payload: Any) -> Part | None:
        if kind == live._TEXT:
            return (TEXT, payload) if payload else None
        if kind == live._BACK:
            return (BACK, payload) if payload else None
        if kind == live._CALL:
            call = self._call_id(payload["call"])
            return (CALL, call, self._call_fields(call, payload))
        if kind == live._RESULT:
            if self._app:
                output = None
            elif payload.get("cut"):
                # The record kept no more of it: past its bound.
                output, self._budget = CUT_MARK.strip(), 0
            else:
                output = self._bounded(payload["output"])
            return (RESULT, self._call_id(payload["call"]), output)
        if kind == live._ASK:
            return self._ask(payload)
        if kind == live._CUT:
            return (CUT,)
        if kind == live._DROP:
            return (DROP,)
        return None

    def _call_id(self, call: str) -> str:
        return call if not self._turns else f"{self._turns}:{call}"

    def _bounded(self, text: str) -> str:
        """*text*, cut to what is left of the turn's budget for call texts."""
        if len(text) <= self._budget:
            self._budget -= len(text)
            return text
        kept, self._budget = text[: self._budget], 0
        return kept + CUT_MARK

    def _call_arguments(self, call: str, arguments: str) -> str:
        """*arguments* of *call*, bounded, charged once however many parts name them."""
        known = self._arguments.get(call)
        if known is not None and known[0] == arguments:
            return known[1]
        if known is not None:
            self._budget += known[2]
        before = self._budget
        given = self._bounded(arguments)
        self._arguments[call] = (arguments, given, before - self._budget)
        return given

    def _call_fields(self, call: str, named: dict[str, str]) -> dict[str, str]:
        if self._app:
            return {
                "server_label": named["server"] or live.BUILTIN,
                "name": named["tool_name"] or INTERNAL_TOOL,
                "arguments": "",
            }
        return {
            "server_label": named["server"] or live.BUILTIN,
            "name": named["tool_name"] or named["title"],
            "arguments": self._call_arguments(call, named["arguments"]),
        }

    def _ask(self, ask: Any) -> Part | None:
        if ask.approval_id is None or ask.approval_id in self._asked:
            return None
        self._asked.add(ask.approval_id)
        item = {
            "type": "mcp_approval_request",
            "id": ask.approval_id,
            "server_label": ask.server_label,
            "name": ask.name,
            "arguments": ask.arguments,
        }
        if self._app:
            item["name"] = ask.tool_name or INTERNAL_TOOL
            item["arguments"] = ""
        else:
            item["arguments"] = self._bounded(item["arguments"])
        return (ASK, item)

    def output(self, item_id: str, status: str) -> list[dict[str, Any]]:
        """The ``Response``'s output for a turn that ended as *status*, its first message
        item *item_id*: each run of text redacted whole, as the JSON answer has always
        redacted its reply."""
        events = Events(item_id)
        run: list[str] = []

        def flush() -> None:
            if run:
                events.delta(_redact("".join(run)))
                run.clear()

        for part in self.parts:
            if part[0] == TEXT:
                if events.cut_pending and not run:
                    events.split()
                run.append(part[1])
                continue
            if part[0] == BACK:
                # It belongs to the run it was cut from: the run still open.
                flush()
                events.delta(_redact(part[1]))
                continue
            if part[0] == DROP:
                # The open segment's text is withdrawn: it was never said.
                run.clear()
                events.drop()
                continue
            flush()
            if part[0] == CUT:
                events.cut()
            elif part[0] == CALL:
                events.call(part[1], part[2])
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
        return events.call(part[1], part[2])
    if part[0] == RESULT:
        return events.result(part[1], part[2])
    if part[0] == CUT:
        return events.cut()
    if part[0] == DROP:
        return events.drop()
    return events.ask(part[1])
