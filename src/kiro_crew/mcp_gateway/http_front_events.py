"""What the loopback MCP front keeps of what a server sent: queued frames, open questions.

A server behind the front is a person's own program, so each table its frames fill is
bounded by count and by bytes:

* a session's event queue holds :data:`MAX_QUEUED_EVENTS` frames and about
  :data:`MAX_QUEUED_BYTES`; the oldest leaves first, and one that asked something is
  answered with an error (``http_front._VirtualSession._refuse_dropped``);
* a server's open questions (a request it sent that nobody has answered: an elicitation,
  a sampling request) are at most :data:`MAX_OPEN_ASKS`, each under an id of at most
  :data:`MAX_ASK_ID_CHARS`. Reading the event stream empties the queue and answers
  nothing, so the queue's bound does not cover them.

:func:`asks_changed` tells a stopping front, which listens only while a question is open
(``http_front_stop.follow_questions``).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
from collections import deque
from typing import Any, Container, Iterable, Optional

logger = logging.getLogger("kiro_crew.mcp_gateway.http_front")

#: How many server-initiated messages wait for a GET stream; the oldest go first.
MAX_QUEUED_EVENTS = 256
#: JSON bytes those messages hold together, with those a stream took and has not written.
#: Past it only a frame that is alone is taken, whatever its size (the transport bounds it).
MAX_QUEUED_BYTES = 16 * 1024 * 1024
#: A list change up to this size is queued past those bytes, so a full count of them adds
#: 128 KiB at most.
LIST_CHANGE_BYTES = 512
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


class CopyCalls(dict):  # type: ignore[type-arg]
    """What a per-chat copy's front and the daemon behind it share of the copy's calls.

    The mapping is the copy's request id -> the session that sent it, for audit rows. The
    daemon also notes here each frame it answered itself because it never sent it on. That
    is the one proof the call did not run: a server can write any text in an error, and
    both answers reach the front on one connection.
    """

    def __init__(self) -> None:
        super().__init__()
        self._not_run: set[str] = set()

    def note_not_run(self, req_id: Any) -> None:
        """The daemon answers *req_id* itself and did not send it on. Before the answer."""
        self._not_run.add(id_key(req_id))

    def take_not_run(self, req_id: Any) -> bool:
        """Whether the answer to *req_id* is the daemon's :meth:`note_not_run` one. Once."""
        key = id_key(req_id)
        noted = key in self._not_run
        self._not_run.discard(key)
        return noted


#: The answer to a request under an id its session still waits on.
ID_IN_FLIGHT = {"code": -32600, "message": "this request id is still in flight here"}
#: The front's own answer to a call its client cancelled, never a server's: a reader tells
#: it from one by identity (``http_per_chat.PerChatCopy._forward``).
CANCELLED = {"code": -32603, "message": "request cancelled"}


#: An id's JSON up to this length is its own key, a longer one goes by its digest.
_ID_KEY_CHARS = 128


def id_key(value: Any) -> str:
    """The key a table keeps the JSON-RPC id *value* under: never longer than a digest,
    since the client picks the id and a table outlives the call."""
    text = json.dumps(value, sort_keys=True)
    if len(text) <= _ID_KEY_CHARS:
        return text
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


#: Calls a session keeps on record as still owed an answer nobody waits for, oldest out first.
_OWED_KEPT = 1024


class CallNames:
    """The id each of a session's calls goes to its shared server under.

    A client that hung up or cancelled may use that id again while the server still works
    on the first call, whose answer would then be taken for the second's. So while an
    answer is owed under an id, the next call under it goes under a name of its own, and
    once an owed id was forgotten for room, every call does.

    *unique*: a per-chat copy's calls, whose ids it makes and never uses again.
    """

    def __init__(self, unique: bool = False) -> None:
        self._unique = unique
        self._forgot = False
        self._owed: dict[str, None] = {}
        self._named: dict[str, str] = {}

    def busy(self, key: str, waiting: Container[str]) -> bool:
        """Whether a call under *key* is still in flight."""
        return key in waiting or key in self._named

    def sent(self, msg: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """*msg* as it goes to the server, and the key of its id there."""
        key = id_key(msg.get("id"))
        if key not in self._owed and not self._forgot:
            return msg, key
        name = self._named[key] = f"kirocrew-again-{secrets.token_hex(8)}"
        return dict(msg, id=name), id_key(name)

    def cancel(self, msg: dict[str, Any]) -> dict[str, Any]:
        """A client's cancel, naming its call as the server knows it."""
        params = msg.get("params")
        if msg.get("method") != "notifications/cancelled" or not isinstance(params, dict):
            return msg
        name = self._named.get(id_key(params.get("requestId")))
        return msg if name is None else dict(msg, params=dict(params, requestId=name))

    def over(self, key: str, sent_key: str, call: Optional[asyncio.Future[Any]]) -> None:
        """The call under *key* ended here; its answer is still owed unless *call* holds it.

        *call* is ``None`` for a per-chat copy, which names its own calls.
        """
        if id_key(self._named.get(key)) == sent_key:  # a call after it keeps its own name
            del self._named[key]
        if call is None or (call.done() and not call.cancelled() and call.exception()):
            return  # not kept here, or its session is over
        if not call.done() or call.cancelled() or call.result().get("error") is CANCELLED:
            self._keep(sent_key)

    def cancelled(self, sent_key: str) -> dict[str, Any]:
        """What the call sent under *sent_key* is answered now that its client cancelled it.
        The server may answer it all the same, so that answer is owed."""
        self._keep(sent_key)
        return {"jsonrpc": "2.0", "error": CANCELLED}

    def _keep(self, sent_key: str) -> None:
        if self._unique:
            return
        self._owed[sent_key] = None
        while len(self._owed) > _OWED_KEPT:
            del self._owed[next(iter(self._owed))]
            self._forgot = True

    def came(self, answer: dict[str, Any]) -> str:
        """The key of the id the server gave *answer* to; that answer is not owed now."""
        self._owed.pop(key := id_key(answer.get("id")), None)
        return key


class EventQueue(asyncio.Queue):  # type: ignore[type-arg]
    """The frames waiting for a session's stream, bounded by count and by bytes."""

    def __init__(self) -> None:
        super().__init__(maxsize=MAX_QUEUED_EVENTS)
        self._sizes: deque[int] = deque()
        self.held_bytes = 0
        #: Of the frames streams took (:meth:`take`) and have not written yet: how many, and
        #: their bytes. Each keeps its place until then, so giving it back passes no bound.
        self.taken, self.taken_bytes = 0, 0
        #: Frames dropped for room; the first is logged.
        self.dropped = 0

    def _put(self, item: Any) -> None:
        super()._put(item)  # type: ignore[misc]
        self._sizes.append(frame_bytes(item))
        self.held_bytes += self._sizes[-1]

    def _get(self) -> Any:
        self.held_bytes -= self._sizes.popleft()
        return super()._get()  # type: ignore[misc]

    async def take(self) -> Any:
        """The next frame, for a stream to write: its place is held until :meth:`written`
        or :meth:`put_back`."""
        item = await self.get()  # no suspension from the queue's hand-over to the count
        self.taken += 1
        self.taken_bytes += frame_bytes(item)
        return item

    def written(self, item: Any) -> None:
        """*item*, taken, needs its place no more: it was written, or is refused."""
        self.taken -= 1
        self.taken_bytes -= frame_bytes(item)

    def put_back(self, item: Any) -> None:
        """Put *item*, taken and handed to nobody, back in its place at the front."""
        self.written(item)
        self._queue.appendleft(item)  # type: ignore[attr-defined]
        self._sizes.appendleft(frame_bytes(item))
        self.held_bytes += self._sizes[0]
        self._wakeup_next(self._getters)  # type: ignore[attr-defined]

    def admit(self, frame: Any) -> list[Any]:
        """Queue *frame*, taking off the oldest until it fits (:meth:`_oldest`); the frames
        that lost their place, for refusal. *frame* is the one, and none is taken off, when an empty queue
        would not hold it beside what streams took and have not written. Alone, with
        nothing waiting or taken, it is queued whatever its size. A small list change is
        queued past the bytes, within the count: nothing sends it again. One equal to one
        that waits is not queued again: its reader asks the list after reading that one."""
        if _is_list_change(frame) and frame in self._queue:  # type: ignore[attr-defined]
            return []
        size = frame_bytes(frame) + self.taken_bytes
        if (self.taken or self.qsize()) and (self.taken >= self.maxsize or size > MAX_QUEUED_BYTES):
            if _is_list_change(frame) and frame_bytes(frame) <= LIST_CHANGE_BYTES:
                if self.qsize() + self.taken < self.maxsize:
                    self.put_nowait(frame)  # nothing sends it again
                    return []
            self._note_dropped(1)
            return [frame]
        dropped = []
        while self.qsize() and (
            self.qsize() + self.taken >= self.maxsize or self.held_bytes + size > MAX_QUEUED_BYTES
        ):
            dropped.append(self._oldest())
        self._note_dropped(len(dropped))
        self.put_nowait(frame)
        return dropped

    def _note_dropped(self, count: int) -> None:
        """Count frames that got or kept no place; the first is logged."""
        if count and not self.dropped:
            logger.warning("http_front: a session's event queue is full; frames are dropped")
        self.dropped += count

    def _oldest(self) -> Any:
        """Take off the oldest frame that is no answer, or the oldest when all are. A list
        change goes only when nothing but those and answers waits: nothing sends it again.

        Only a per-chat copy's queue holds answers, one at most to each request the copy
        sent, and its relay acts on each (``http_per_chat.PerChatCopy._answered``).
        """
        frames: Any = self._queue  # type: ignore[attr-defined]
        asked = [i for i, frame in enumerate(frames) if "method" in frame]
        at = next((i for i in asked if not _is_list_change(frames[i])), (asked or [0])[0])
        frame = frames[at]
        del frames[at]
        self.held_bytes -= self._sizes[at]
        del self._sizes[at]
        return frame


def _is_list_change(frame: Any) -> bool:
    return str(frame.get("method", "")).endswith("/list_changed")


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

    The client is given an id of this session's own (:meth:`opened`), which names the run
    of the server that asked: an answer to a server that has died since names no request of
    the one that took its place, which may number its own from the start again. The id
    carries the server's, so each question stays answerable whatever is kept here. The
    first :data:`MAX_OPEN_ASKS` are kept by name. None is dropped or refused for the bound:
    one past it, or under an id too long to keep, sets ``untracked``, which says that such a
    question may be open. It cannot be told answered, so it stands until the server is
    lost or the session closes, and a front that stops meanwhile goes on
    listening for the answer to the end of its drain.
    """

    def __init__(self) -> None:
        #: The client's id -> the server's own.
        self._open: dict[str, Any] = {}
        self.untracked = False
        self._nonce, self._run = secrets.token_hex(4), 0

    def __len__(self) -> int:
        return len(self._open) + self.untracked

    def _prefix(self) -> str:
        return f"kirocrew-ask-{self._nonce}-{self._run}-"

    def client_id(self, server_id: Any) -> str:
        return self._prefix() + json.dumps(server_id, sort_keys=True)

    def opened(self, server_id: Any) -> tuple[str, list[str]]:
        """``(the client's id for it, the client's ids now void)``.

        A server that asks again under an id still open is not the one that asked first:
        it was replaced with no call in flight to say so.
        """
        void = self.lost() if self.client_id(server_id) in self._open else []
        client_id = self.client_id(server_id)
        if len(client_id) > MAX_ASK_ID_CHARS or len(self._open) >= MAX_OPEN_ASKS:
            self.untracked = True
        else:
            self._open[client_id] = server_id
        asks_changed()
        return client_id, void

    def server_id(self, client_id: Any) -> Optional[tuple[Any]]:
        """``(the server's id,)`` of the question open under *client_id*, else ``None``."""
        if isinstance(client_id, str) and client_id in self._open:
            return (self._open[client_id],)
        return self.named_in(client_id) if self.untracked else None

    def named_in(self, client_id: Any) -> Optional[tuple[Any]]:
        """``(the server's id,)`` *client_id* carries, if this run of the server asked it."""
        if not str(client_id).startswith(self._prefix()):
            return None
        try:
            return (json.loads(str(client_id)[len(self._prefix()) :]),)
        except ValueError:
            return None

    def closed(self, client_id: Any) -> None:
        if isinstance(client_id, str) and self._open.pop(client_id, self) is not self:
            asks_changed()

    def take_all(self) -> dict[str, Any]:
        """Every question kept, the client's id to the server's; none is open after."""
        was_open, taken = len(self), self._open
        self._open, self.untracked = {}, False
        if was_open:
            asks_changed()
        return taken

    def lost(self) -> list[str]:
        """The server is gone: the client's ids of what it asked, void from here on."""
        self._run += 1
        return list(self.take_all())


def questions_open(grants: Iterable[Any]) -> bool:
    """Whether a session of *grants* was asked something its client has not answered."""
    for grant in grants:
        if any(question_open(session) for session in grant.sessions.values()):
            return True
    return False


def question_open(session: Any) -> bool:
    """Whether *session* was asked something its client has not answered."""
    copy = getattr(session, "copy", None)
    if copy is None:
        return len(session.asked) > 0
    return any(asked.owner is session for asked in copy._owner_of.values())


def asks_changed() -> None:
    """Tell a stopping front a question was asked, answered or voided."""
    from kiro_crew.mcp_gateway import http_front as front

    if front._STATE.get("stopping"):
        from kiro_crew.mcp_gateway import http_front_stop

        http_front_stop.follow_questions()


def _not_delivered(server_id: Any, why: str) -> dict[str, Any]:
    """The answer to a server's request no client will answer."""
    error = {"code": -32603, "message": f"not delivered: {why}"}
    return {"jsonrpc": "2.0", "id": server_id, "error": error}


def _void(client_ids: list[str]) -> list[dict[str, Any]]:
    """The cancels that take back questions whose server is gone."""
    why = "the MCP server ended"
    return [
        {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": client_id, "reason": why},
        }
        for client_id in client_ids
    ]
