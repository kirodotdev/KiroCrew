"""What the loopback MCP front keeps of what a server sent: queued frames, open questions.

A server behind the front is a person's own program, so each table its frames fill is
bounded by count and by bytes:

* a session's event queue holds :data:`MAX_QUEUED_EVENTS` frames and about
  :data:`MAX_QUEUED_BYTES`; the oldest leaves first, and one that asked something is
  answered with an error (``http_front._VirtualSession._refuse_evicted``);
* a server's open questions (a request it sent that nobody has answered: an elicitation,
  a sampling request) are at most :data:`MAX_OPEN_ASKS`, each under an id of at most
  :data:`MAX_ASK_ID_CHARS`. Reading the event stream empties the queue and answers
  nothing, so the queue's bound does not cover them.

:func:`asks_changed` tells a stopping front, which listens only while a question is open
(``http_front_stop.follow_questions``).
"""

from __future__ import annotations

import asyncio
import json
from collections import deque
from typing import Any, Iterable, Optional

#: How many server-initiated messages wait for a GET stream; the oldest go first.
MAX_QUEUED_EVENTS = 256
#: JSON bytes those messages hold together. One frame is always taken, whatever its
#: size (the transport bounds it), so a queue holds at most this and one frame more.
MAX_QUEUED_BYTES = 16 * 1024 * 1024
#: Requests one server may have open at once: past it a new one is answered with an
#: error, and those already with the client keep their answers' way back.
MAX_OPEN_ASKS = 256
#: The longest JSON-RPC id kept for one. MCP ids are a number or a short string.
MAX_ASK_ID_CHARS = 1024


class SizedFrame(dict):  # type: ignore[type-arg]
    """A parsed frame that remembers its length on the wire, so nothing serializes it again."""

    wire_bytes = 0


def sized(frame: dict[str, Any], wire_bytes: int) -> SizedFrame:
    out = SizedFrame(frame)
    out.wire_bytes = wire_bytes
    return out


def frame_bytes(frame: Any) -> int:
    """*frame*'s JSON length: the one it was read with, else counted."""
    known = getattr(frame, "wire_bytes", 0)
    return known or len(json.dumps(frame, separators=(",", ":"), default=str))


#: The answer to a request under an id its session still waits on.
ID_IN_FLIGHT = {"code": -32600, "message": "this request id is still in flight here"}


class EventQueue(asyncio.Queue):  # type: ignore[type-arg]
    """The frames waiting for a session's stream, bounded by count and by bytes."""

    def __init__(self) -> None:
        super().__init__(maxsize=MAX_QUEUED_EVENTS)
        self._sizes: deque[int] = deque()
        self.held_bytes = 0

    def _put(self, item: Any) -> None:
        super()._put(item)  # type: ignore[misc]
        self._sizes.append(frame_bytes(item))
        self.held_bytes += self._sizes[-1]

    def _get(self) -> Any:
        self.held_bytes -= self._sizes.popleft()
        return super()._get()  # type: ignore[misc]

    def make_room(self, frame: Any) -> list[Any]:
        """Take off the oldest frames until *frame* fits; those taken, for refusal."""
        size, evicted = frame_bytes(frame), []
        while self.qsize() and (self.full() or self.held_bytes + size > MAX_QUEUED_BYTES):
            evicted.append(self.get_nowait())
        return evicted


def is_ask(frame: Any) -> bool:
    """Whether *frame* asks its reader something: a request, not a notification or answer."""
    return "method" in frame and "id" in frame


def ask_refusal(open_asks: int, id_key: str) -> Optional[str]:
    """Why a server's new request is not taken, or ``None``."""
    if len(id_key) > MAX_ASK_ID_CHARS:
        return f"its id is longer than {MAX_ASK_ID_CHARS} characters"
    if open_asks >= MAX_OPEN_ASKS:
        return f"{open_asks} requests of this server are still unanswered"
    return None


class OpenAsks:
    """A shared server's requests its session's client was handed and has not answered.

    Kept only to know that one is open (:func:`questions_open`): answers are routed by
    the server's own id, so each stays answerable whatever is kept here. The first
    :data:`MAX_OPEN_ASKS` are kept by name. None is dropped or refused for the bound: one
    past it, or under an id too long to keep, sets ``untracked``, which says that such a
    question may be open. It cannot be told answered, so it stands until the server is
    lost or the session closes (:meth:`clear`), and a front that stops meanwhile goes on
    listening for the answer to the end of its drain.
    """

    def __init__(self) -> None:
        self._keys: dict[str, None] = {}
        self.untracked = False

    def __len__(self) -> int:
        return len(self._keys) + self.untracked

    def opened(self, id_key: str) -> None:
        if len(id_key) > MAX_ASK_ID_CHARS or len(self._keys) >= MAX_OPEN_ASKS:
            self.untracked = True
        else:
            self._keys[id_key] = None
        asks_changed()

    def closed(self, id_key: str) -> None:
        if self._keys.pop(id_key, self) is None:
            asks_changed()

    def clear(self) -> None:
        if len(self):
            self._keys.clear()
            self.untracked = False
            asks_changed()


def questions_open(grants: Iterable[Any]) -> bool:
    """Whether a session of *grants* was asked something its client has not answered."""
    for grant in grants:
        for session in grant.sessions.values():
            copy = getattr(session, "copy", None)
            if len(session.asked) if copy is None else copy._owner_of:
                return True
    return False


def asks_changed() -> None:
    """Tell a stopping front a question was asked, answered or voided."""
    from kiro_crew.mcp_gateway import http_front as front

    if front._STATE.get("stopping"):
        from kiro_crew.mcp_gateway import http_front_stop

        http_front_stop.follow_questions()
