"""The events of ``POST /v1/responses`` with ``stream: true``: rows in, events out.

No I/O here. :class:`Events` turns one turn's reply text, its tool calls and its
approvals, and its final ``Response``, into the Responses stream events
(``docs/request-for-change/rfc-crew-api.md``, section 3.3; ``ResponseStreamEvent`` in
the contract), each with its ``sequence_number``. The route in ``crew_api_responses.py``
writes them.

The turn's output is its items in turn order: one ``message`` item per run of text,
one ``mcp_call`` item per tool call and one ``mcp_approval_request`` item per approval.
A tool call or an approval ends the run of text before it, so the text after it is a
new ``message`` item. The text the stream redactor still holds back there goes on in
the item after it, redacted with the text that follows: the stream's text, joined, is
the reply alone's. A call's item is added ``in_progress``
(``response.output_item.added``, then ``response.mcp_call.in_progress``) and done when
its result came (``response.mcp_call.completed``, then ``response.output_item.done``,
``completed``), or at the turn's end (``response.output_item.done`` alone,
``incomplete``). No event says a call failed: no frame says a call was refused.

An engine can send a call's last input with its result, in one update that the gateway
gives as the result and then a refinement of the call (an OpenCode edit's diff). So a
call's ``done`` events wait for the next part that is not a refinement of that call, or
the turn's end: a refinement right after the result shows in them, its status still
``completed``. A refinement after any other part comes once the call's ``done`` left,
and changes nothing.

``sequence_number`` goes up by one per event, until the first event that a stream of
the reply alone would not send: there it jumps to :data:`TOOL_SEQUENCE_START`. The
response's record keeps the reply alone, so a resume past that point is told apart.

The terminal event follows the JSON answer's status (:func:`terminal_event`), but its
``Response`` carries this stream's items, each message with the concatenation of its
redacted text deltas.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from typing import Any, Final

from kiro_crew.dashboard.openai_compat import _redact
from kiro_crew.security import StreamRedactor

#: The event that ends a stream, by the ``Response``'s status. The contract and the
#: ``openai`` client have no event for a stopped turn: it ends ``response.incomplete``
#: and the ``Response`` inside says ``cancelled``, as the JSON answer does.
_TERMINAL_EVENTS: Final = {
    "completed": "response.completed",
    "failed": "response.failed",
    "incomplete": "response.incomplete",
    "cancelled": "response.incomplete",
}

#: The kinds of a boundary between two pieces of reply text: a tool call, its result,
#: an approval, the end of a run of text (the message item goes on), and
#: the engine withdrawing the open run's text.
CALL: Final = "call"
RESULT: Final = "result"
ASK: Final = "ask"
CUT: Final = "cut"
DROP: Final = "drop"

#: The ``sequence_number`` a live stream jumps to at its first event that a stream of
#: the reply alone does not send: a tool call's, an approval's, or one a withdrawn
#: run sends. Its numbers go on up from there. A response's record keeps the
#: reply alone, and :func:`rebuilt` makes at most ``MAX_REPLY_BYTES`` + 8 events of it
#: (``crew_api_response_records``): each delta carries at least one byte of the reply,
#: and no reply past that many bytes is kept. So a number below this one names the
#: same event in the live stream and in the record's, and a number at or past it names
#: an event the record's stream does not have.
TOOL_SEQUENCE_START: Final = 1 << 21


def terminal_event(status: str) -> str:
    """The event type that ends the stream of a ``Response`` with *status*."""
    return _TERMINAL_EVENTS[status]


def encode(event: dict[str, Any]) -> bytes:
    """*event* as one SSE frame: its type on the ``event:`` line, the object as ``data:``."""
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()


#: The most bytes of ready events that leave in one write, except one event that alone is
#: larger. An app's credential is judged once per write, so this is also the most an app is
#: sent after a permission was taken away. A number we chose, not a measured limit: large
#: enough that a long reply is some tens of judgements, small enough to stop it partway.
WRITE_BYTES: Final = 64 * 1024


def writes(frames: Sequence[bytes], most: int | None = None) -> Iterator[tuple[int, int, bytes]]:
    """*frames*, all ready to send, as the writes they leave in: the index of each write's
    first frame, the index after its last, and its bytes, at most *most* of them
    (:data:`WRITE_BYTES`) or one frame. The bytes of all the writes are those of
    *frames*."""
    most = WRITE_BYTES if most is None else most
    first = size = 0
    for index, frame in enumerate(frames):
        if index > first and size + len(frame) > most:
            yield first, index, b"".join(frames[first:index])
            first, size = index, 0
        size += len(frame)
    if frames:
        yield first, len(frames), b"".join(frames[first:])


def item_id(first: str, index: int, prefix: str = "msg_") -> str:
    """The id of the item at *index* of a turn whose first message item is *first*.

    A message at index 0 is *first* itself, so a turn that only replies has the one id
    it always had. Every other id is the first 24 hex digits of *first* and its last 8
    XOR the index, so no two places share an id. No hash: this module is imported where
    OpenSSL must not load.
    """
    if index == 0 and prefix == "msg_":
        return first
    return f"{prefix}{first[4:28]}{int(first[28:36] or '0', 16) ^ index:08x}"


def mcp_call(item: str, fields: dict[str, str]) -> dict[str, Any]:
    """A running tool call's item: *fields* are its ``server_label``, ``name`` and
    ``arguments``, as the caller may see them."""
    return {
        "type": "mcp_call",
        "id": item,
        "status": "in_progress",
        "server_label": fields["server_label"],
        "name": fields["name"],
        "arguments": fields["arguments"],
        "output": None,
        "error": None,
    }


class Events:
    """One response's stream events, in order. Its first message item is *item_id*.

    Each item's id is :func:`item_id` of its place, or the id a delta names
    (:meth:`delta`).

    :attr:`deltas` is the text of each delta made so far. The response's record keeps
    those of a stream of the reply alone, and :func:`rebuilt` makes that stream's events
    again from them.
    """

    def __init__(self, item_id: str) -> None:
        self._first = item_id
        #: The id of the open message item.
        self._message_id = ""
        self._sequence = 0
        self._redactor = StreamRedactor(_redact)
        #: The text of the open message item.
        self._sent = ""
        self._open = False
        #: A cut came and no text of a new segment since: a drop withdraws nothing.
        self._cut = False
        #: The message items a call or an approval closed in the open segment (since
        #: the last cut): the engine withdraws the whole segment, so a drop takes them
        #: out of the output too.
        self._segment: list[str] = []
        #: The ``output_index`` the next item takes.
        self._index = 0
        #: The items so far in ``output_index`` order; the open message is not one yet.
        self._items: list[dict[str, Any]] = []
        #: Per running tool call id, its ``output_index`` and its item.
        self._calls: dict[str, tuple[int, dict[str, Any]]] = {}
        #: The tool call ids whose result came.
        self._done: set[str] = set()
        #: The call whose result was the last part, with its ``output_index`` and its
        #: item: its ``done`` events wait for the next part (:meth:`_settle`).
        self._ending: tuple[str, int, dict[str, Any]] | None = None
        #: The text of each delta made so far, in order.
        self.deltas: list[str] = []

    @property
    def text_sent(self) -> str:
        """The text the deltas of the open message item have carried so far."""
        return self._sent

    @property
    def items(self) -> list[dict[str, Any]]:
        """The items so far, as a turn cut short here ends them: the open message with
        the text it has carried, and each running call ``incomplete``."""
        running = {item["id"] for _index, item in self._calls.values()}
        items = [
            {**item, "status": "incomplete"} if item["id"] in running else dict(item)
            for item in self._items
        ]
        if self._open:
            items.append(self._message("incomplete", [self._part(self._sent)]))
        return items

    def _event(self, kind: str, **fields: Any) -> dict[str, Any]:
        event = {"type": kind, "sequence_number": self._sequence, **fields}
        self._sequence += 1
        return event

    def _part(self, text: str) -> dict[str, Any]:
        return {"type": "output_text", "text": text, "annotations": []}

    def _id(self, prefix: str) -> str:
        """The id of the item taking the next place."""
        return item_id(self._first, self._index, prefix)

    def _message(self, status: str, content: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "type": "message",
            "id": self._message_id,
            "role": "assistant",
            "status": status,
            "content": content,
        }

    def _at(self) -> dict[str, Any]:
        return {
            "item_id": self._message_id,
            "output_index": self._index,
            "content_index": 0,
        }

    def _delta(self, delta: str, item: str | None = None) -> list[dict[str, Any]]:
        """Emit safe text, opening the item first: as *item*, or as its place's id."""
        if not delta:
            return []
        events = []
        if not self._open:
            self._open = True
            self._message_id = item or self._id("msg_")
            events = [
                self._event(
                    "response.output_item.added",
                    output_index=self._index,
                    item=self._message("in_progress", []),
                ),
                self._event("response.content_part.added", **self._at(), part=self._part("")),
            ]
        self._sent += delta
        self.deltas.append(delta)
        return [*events, self._event("response.output_text.delta", **self._at(), delta=delta)]

    def _close_text(self, status: str, *, kept: bool = True) -> list[dict[str, Any]]:
        """End the open message item as *status*. An item not *kept* is sent ended and
        left out of the output."""
        self._cut = False
        if not self._open:
            return []
        part = self._part(self._sent)
        closed = self._message(status, [part])
        events = [
            self._event("response.output_text.done", **self._at(), text=self._sent),
            self._event("response.content_part.done", **self._at(), part=part),
            self._event("response.output_item.done", output_index=self._index, item=closed),
        ]
        if kept:
            self._items.append(closed)
        self._index += 1
        self._sent, self._open = "", False
        return events

    def _part_ways(self) -> None:
        """From here on this stream sends what a stream of the reply alone does not:
        its numbers jump to :data:`TOOL_SEQUENCE_START`."""
        self._sequence = max(self._sequence, TOOL_SEQUENCE_START)

    def _boundary(self) -> list[dict[str, Any]]:
        """End the open message: a call or an approval comes after the text before it.
        With a cut pending the open message is the segment that ended; otherwise it is
        the open segment's, which a drop withdraws.

        The text the redactor holds back is not flushed here: it is carried across the
        tool item and sent, redacted with the text after it, in the next message item
        or at the turn's end. So the stream's text, joined, is the reply alone's at
        every point (what a stopped or failed turn's record keeps), and a secret a
        tool item splits is still redacted whole. A message item whose text was all
        held is not opened."""
        self._part_ways()
        in_segment = self._open and not self._cut
        closed = self._message_id
        events = self._close_text("completed")
        if in_segment:
            self._segment.append(closed)
        return events

    def _settle(self) -> list[dict[str, Any]]:
        """The ``done`` events of the call whose result was the last part: a part that
        is not a refinement of that call came, or the turn ended."""
        if self._ending is None:
            return []
        _call, index, item = self._ending
        self._ending = None
        return [
            self._event("response.mcp_call.completed", item_id=item["id"], output_index=index),
            self._event("response.output_item.done", output_index=index, item=dict(item)),
        ]

    def delta(self, text: str, item: str | None = None) -> list[dict[str, Any]]:
        """The events of one delta whose *text* the redactor has already passed. A
        message item it opens has the id *item*, when given: the JSON answer's item."""
        return self._settle() + self._delta(text, item)

    def cut(self) -> list[dict[str, Any]]:
        """The segment ended. It sends nothing of its own: the next segment's text goes
        on in the open message item, as a reply with no tool item has one message. Only
        a call or an approval ends a message item. A drop after it withdraws nothing."""
        self._cut = True
        self._segment = []
        return self._settle()

    def drop(self) -> list[dict[str, Any]]:
        """The engine withdrew the open segment's text: the item it has open ends
        ``incomplete``, and it and the segment's items a call closed are left out of
        the output. With a cut pending there is nothing to withdraw: the segment that
        ended stays."""
        events = self._settle()
        if self._cut:
            return events
        self._part_ways()
        self._redactor = StreamRedactor(_redact)
        withdrawn = set(self._segment)
        self._items = [item for item in self._items if item.get("id") not in withdrawn]
        self._segment = []
        return events + self._close_text("incomplete", kept=False)

    def start(self, response: dict[str, Any]) -> list[dict[str, Any]]:
        """The two events that open a stream; *response* is the turn still running."""
        return [
            self._event("response.created", response=response),
            self._event("response.in_progress", response=response),
        ]

    def text(self, content: str) -> list[dict[str, Any]]:
        """Feed reply text through the stream redactor; emit only its safe prefix."""
        events = self._settle()
        if not content:
            return events
        # The text of a new segment: a drop withdraws from here on.
        self._cut = False
        return events + self._delta(self._redactor.feed(content))

    def back(self, content: str) -> list[dict[str, Any]]:
        """Text given back to the run it was cut from: it stays in the open item,
        and the segment that ended stays ended."""
        return self.run(content)

    def run(self, content: str) -> list[dict[str, Any]]:
        """Feed *content* through the redactor the whole stream shares, a cut pending
        or not; emit only its safe prefix."""
        events = self._settle()
        return events + self._delta(self._redactor.feed(content)) if content else events

    def call(
        self, call: str, fields: dict[str, str], *, late: bool = False
    ) -> list[dict[str, Any]]:
        """Tool call *call* opened, or a later frame named its *fields* anew: a refined
        call shows its new fields when it is done. A *late* frame came after the call's
        result: it refines the call while its ``done`` waits (:meth:`_settle`), and its
        status stays ``completed``; once that ``done`` left it changes nothing."""
        if late and self._ending is not None and self._ending[0] == call:
            self._ending[2].update(fields)
            return []
        events = self._settle()
        if late or call in self._done:
            return events
        if call in self._calls:
            self._calls[call][1].update(fields)
            return events
        events += self._boundary()
        item = mcp_call(self._id("mcp_"), fields)
        self._calls[call] = (self._index, item)
        self._items.append(item)
        events += [
            self._event("response.output_item.added", output_index=self._index, item=dict(item)),
            self._event(
                "response.mcp_call.in_progress", item_id=item["id"], output_index=self._index
            ),
        ]
        self._index += 1
        return events

    def result(self, call: str, output: str | None) -> list[dict[str, Any]]:
        """Tool call *call* ended with *output*. A call never opened is not one. Its
        ``done`` events wait for the next part (:meth:`_settle`)."""
        events = self._settle()
        if call not in self._calls:
            return events
        index, item = self._calls.pop(call)
        self._done.add(call)
        item.update(status="completed", output=output)
        self._ending = (call, index, item)
        return events

    def ask(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        """An approval the turn raised: its ``mcp_approval_request`` *item*."""
        events = self._settle() + self._boundary()
        self._items.append(dict(item))
        events += [
            self._event("response.output_item.added", output_index=self._index, item=dict(item)),
            self._event("response.output_item.done", output_index=self._index, item=dict(item)),
        ]
        self._index += 1
        return events

    def end(self, response: dict[str, Any]) -> list[dict[str, Any]]:
        """Flush held text and close with exactly the items the stream sent."""
        events = self._settle() + self._delta(self._redactor.flush())
        if self._open:
            # The last message ends as the JSON answer's item of the same id does, else
            # as the turn did. A failed JSON answer has no item; its stream still closes
            # the opened item.
            same = [i for i in response["output"] if i.get("id") == self._message_id]
            if same:
                status = same[0]["status"]
            else:
                status = "completed" if response["status"] == "completed" else "incomplete"
            events += self._close_text(status)
        events += self._close_calls()
        response = {**response, "output": list(self._items)}
        return [*events, self._event(terminal_event(response["status"]), response=response)]

    def error(self, message: str) -> list[dict[str, Any]]:
        """The events for a turn that could not be run; the stream closes after them.
        A call still open ends ``incomplete`` before the ``error`` event."""
        return [
            *self._settle(),
            *self._close_calls(),
            self._event("error", code="internal_error", message=message, param=None),
        ]

    def refused(self, code: str, message: str, number: int | None) -> dict[str, Any]:
        """The one event for a reader that may not be sent the rest of the turn. Nothing the
        stream still held is sent with it. *number* is that of the event it takes the place
        of, ``None`` when no event was about to be sent."""
        if number is not None:
            self._sequence = number
        return self._event("error", code=code, message=message, param=None)

    def _close_calls(self) -> list[dict[str, Any]]:
        """A call whose result never came ended with the turn: its ``incomplete`` item."""
        events: list[dict[str, Any]] = []
        for call in list(self._calls):
            index, item = self._calls.pop(call)
            item["status"] = "incomplete"
            events.append(
                self._event("response.output_item.done", output_index=index, item=dict(item))
            )
        return events


def opening(response: dict[str, Any]) -> list[dict[str, Any]]:
    """The two events that open the stream of *response*, a turn still running."""
    return Events("").start(response)


def rebuilt(response: dict[str, Any], stream: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The stream events of a turn that ended, made from its kept *response*, whose
    output is its reply alone (``crew_api_responses._Answering.kept``).

    *stream* is what the record keeps of a turn that was answered as a stream: the
    text of each delta, the message item's id, and whether the stream closed on an
    ``error`` event. With it the events are the ones that stream sent of its reply.
    Without it the turn was answered as JSON, or what the record kept of its stream is
    not used, and the events are the ones a stream would have sent had the engine
    given the whole reply at once.

    Either way the text is sent as it stands in *response*, which the caller has
    redacted. It is not passed through the stream's redactor again, so the stream
    closes on *response* itself, the object a JSON read answers.
    """
    output = response["output"]
    running = {
        **response,
        "status": "in_progress",
        "output": [],
        "error": None,
        "incomplete_details": None,
        # A turn that has just started was billed nothing yet.
        "usage": None,
    }
    if stream is None:
        events = Events(output[0]["id"] if output else "")
        made = events.start(running)
        if output:
            made += events.delta(output[0]["content"][0]["text"])
        return made + events.end(response)
    events = Events(stream["item_id"])
    made = events.start(running)
    for text in stream["deltas"]:
        made += events.delta(text)
    if stream["error"]:
        return made + events.error(response["error"]["message"])
    return made + events.end(response)
