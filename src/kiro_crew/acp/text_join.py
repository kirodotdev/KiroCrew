"""Pieces of text that arrive together are read as one frame.

A model's text comes in pieces of a few characters, and each piece costs the turn that
reads it the same whatever its length: a wait with its timer, the classification, the
parse, the redaction, the transcript row, the browser frame. The pieces come in groups:
about eight within 3 ms, then none for about 250 ms. So while a turn loop reads a
session's frame queue (``SessionFrameQueue``), a piece of text with nothing behind it waits
up to :data:`JOIN_SECS` before it is read, and each further piece of the same message is
added to it.

There is one rule, whoever reads the turn (a chat, a sub-agent, a scheduled run, a channel)
and whether or not anybody watches it. Apart from the shorter list of pieces, a loop reads
what a plain queue would hand it:

* **Any other frame ends the wait at once**: a tool call, a thought behind a reply, a
  permission request, the answer that ends the turn, the ``None`` that says the engine died.
  It stands behind the text in the queue, so the text is read first.
* **Order and characters stay.** A piece is only ever added to the newest unread frame, so
  no text passes another frame, and ``JsonRpcMessage.pieces`` keeps the count of pieces.
* **The wait counts from the first piece's arrival.** Text a busy loop comes back to later
  than that is read at once.
* **Nothing is lost.** The text that waits stands in the queue, where the idle clocks see
  it. A wait of the loop that runs out returns it, and so does one that is cancelled: the
  loop handles the text and meets the cancel where it next waits.

Only plain pieces of the session's own reply, or of its own thinking, are touched
(:func:`_is_piece`). The marker that ends a turn when it is a whole piece is never joined,
and no joined text becomes it. KAS alone (:func:`begin`): the shape of a piece is the one KAS
sends, and what else a harness tells by a piece of text is known for KAS.

``KIROCREW_TEXT_JOIN=0`` in the gateway's environment turns it off. All of it runs on the
event loop; nothing here may be called from another thread.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
from collections import deque
from typing import TYPE_CHECKING, Any

from kiro_crew.acp import kas_profile, kas_wire
from kiro_crew.acp.client import _is_tool_interrupted_marker
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.types import (
    METHOD_SESSION_UPDATE,
    UPDATE_AGENT_MESSAGE_CHUNK,
    UPDATE_AGENT_THOUGHT_CHUNK,
    JsonRpcMessage,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

if TYPE_CHECKING:
    from kiro_crew.acp.session_handle import AcpSessionHandle

#: The longest a piece of text waits for the rest of its group.
JOIN_SECS = 0.008
#: The most characters one joined frame holds.
MAX_JOINED_CHARS = 8192
#: ``0`` leaves every turn with the plain queue.
TEXT_JOIN_ENV = "KIROCREW_TEXT_JOIN"

_PIECES = frozenset({UPDATE_AGENT_MESSAGE_CHUNK, UPDATE_AGENT_THOUGHT_CHUNK})


def _is_piece(msg: Any, session_id: str) -> bool:
    """Whether *msg* is a plain piece of what session *session_id* itself says or thinks."""
    if not isinstance(msg, JsonRpcMessage) or msg.id is not None:
        return False
    params = msg.params
    if msg.method != METHOD_SESSION_UPDATE or not isinstance(params, dict):
        return False
    update = params.get("update")
    if params.get("sessionId") != session_id or not isinstance(update, dict):
        return False
    content = update.get("content")
    if update.get("sessionUpdate") not in _PIECES or not isinstance(content, dict):
        return False
    text = content.get("text")
    if content.get("type") != "text" or not isinstance(text, str) or not text:
        return False
    kiro = kas_wire.kiro_meta(update)
    if kiro is not None and kiro.get(kas_wire.FIELD_AGENT_SUBTASK_ID):
        return False  # a sub-agent's text, which goes on that agent's card
    return not _is_tool_interrupted_marker(text)


def _with_text(msg: JsonRpcMessage, text: str) -> dict[str, Any]:
    """The params of the piece *msg* with *text* as its text. *msg* stays as it is."""
    update = msg.params["update"]
    return {**msg.params, "update": {**update, "content": {**update["content"], "text": text}}}


def _goes_on(first: JsonRpcMessage, second: JsonRpcMessage) -> bool:
    """Whether *second* is more of what *first* says: the two differ in their text alone,
    or in the time stamps too that KAS puts on the first piece of a turn."""
    one, two = _with_text(first, ""), _with_text(second, "")
    if one == two:
        return True
    update = one["update"]
    kiro = kas_wire.kiro_meta(update)
    if kiro is None or kas_profile.FIELD_TTFT not in kiro:
        return False
    plain = {name: value for name, value in kiro.items() if name != kas_profile.FIELD_TTFT}
    meta = {**update[kas_wire.META_KEY], kas_wire.KIRO_KEY: plain}
    return {**one, "update": {**update, kas_wire.META_KEY: meta}} == two


def _joined(first: Any, second: Any, session_id: str) -> JsonRpcMessage | None:
    """One new frame with the text of both, or ``None`` when they stay two."""
    if not (_is_piece(second, session_id) and _is_piece(first, session_id)):
        return None
    if not _goes_on(first, second):
        return None
    text = first.params["update"]["content"]["text"] + second.params["update"]["content"]["text"]
    if len(text) > MAX_JOINED_CHARS or _is_tool_interrupted_marker(text):
        return None
    return dataclasses.replace(
        first, params=_with_text(first, text), pieces=first.pieces + second.pieces
    )


class TextJoin:
    """Joins the text in *queue*, and says when its next frame is read, for one turn loop."""

    def __init__(self, queue: SessionFrameQueue, session_id: str) -> None:
        self._frames: deque[Any] = queue._queue  # type: ignore[attr-defined]
        self._session_id = session_id
        #: When the newest frame is read at the latest, in loop time, and the timer for it.
        self._due = 0.0
        self._timer: asyncio.TimerHandle | None = None
        #: One future per reader that waits for a frame. ``_wait_for_response`` reads too.
        self._waiting: list[asyncio.Future[None]] = []
        self._ended = False
        #: The loop was cancelled while text waited; it got the text and not more.
        self.cancelled = False

    def join(self, item: Any) -> bool:
        """Add *item*'s text to the newest unread frame; whether that was possible."""
        frames = self._frames
        if not frames:
            return False
        joined = _joined(frames[-1], item, self._session_id)
        if joined is None:
            return False
        frames[-1] = joined
        return True

    def queued(self) -> None:
        """A frame was queued: wake who waits, if the next one may be read."""
        self._due = asyncio.get_running_loop().time() + JOIN_SECS
        if self._waiting and self._may_read():
            self._wake()

    async def readable(self) -> None:
        """Return once the next frame may be read, or the turn loop reads no more."""
        while not self._ended and not self._may_read():
            wake = asyncio.get_running_loop().create_future()
            self._waiting.append(wake)
            try:
                await wake
            finally:
                self._waiting.remove(wake)
        self._stop_timer()

    def keeps_text(self) -> bool:
        """Whether the next unread frame is text."""
        return bool(self._frames) and _is_piece(self._frames[0], self._session_id)

    def end(self) -> None:
        """The turn loop reads no more: whoever still waits reads a plain queue."""
        self._ended = True
        self._stop_timer()
        self._wake()

    def _may_read(self) -> bool:
        """Whether the next frame may be read now. Text that has to wait gets its timer."""
        if len(self._frames) != 1 or not self.keeps_text():
            return bool(self._frames)
        loop = asyncio.get_running_loop()
        if loop.time() >= self._due:
            return True
        if self._timer is None:
            self._timer = loop.call_at(self._due, self._end_wait)
        return False

    def _end_wait(self) -> None:
        # A timer may run up to the clock's resolution early (15.6 ms on Windows).
        self._due = asyncio.get_running_loop().time()
        self._timer = None
        self._wake()

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _wake(self) -> None:
        for wake in self._waiting:
            if not wake.done():
                wake.set_result(None)


def begin(handle: AcpSessionHandle) -> TextJoin | None:
    """Join the text of *handle*'s queue for the turn loop that starts, until :func:`end`.

    ``None`` when this loop has nothing of its own to end: its session is not KAS's, the
    join is off, or the loop runs inside another one that reads the same queue.
    """
    queue = handle._queue
    if handle.backend == ACP_BACKEND_KAS and isinstance(queue, SessionFrameQueue):
        if queue.text is None and os.environ.get(TEXT_JOIN_ENV) != "0":
            queue.text = TextJoin(queue, handle._session_id)
            return queue.text
    return None


def end(handle: AcpSessionHandle, join: TextJoin | None) -> None:
    """Undo :func:`begin`, which returned *join*: the queue is a plain one again."""
    if join is not None:
        handle._queue.text = None  # type: ignore[attr-defined]
        join.end()


async def read(queue: asyncio.Queue[Any], wait: float) -> JsonRpcMessage | None:
    """The turn loop's next frame; ``asyncio.TimeoutError`` after *wait* seconds.

    Text that waits when *wait* runs out, or when the loop is cancelled, is returned. The
    cancel is then asked for again, so the loop meets it where it next waits: here at the
    latest, before it reads another frame.
    """
    join = queue.text if isinstance(queue, SessionFrameQueue) else None
    if join is None:
        return await asyncio.wait_for(queue.get(), timeout=wait)
    if join.cancelled:
        join.cancelled = False
        await asyncio.sleep(0)
    try:
        return await asyncio.wait_for(queue.get(), timeout=wait)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if not join.keeps_text():
            raise
        if isinstance(exc, asyncio.CancelledError):
            join.cancelled = True
            _cancel_again(exc)
        return queue.get_nowait()


def _cancel_again(exc: asyncio.CancelledError) -> None:
    """Cancel the current task the way *exc* did, for it to be raised at the next wait."""
    task = asyncio.current_task()
    if task is None:  # pragma: no cover - a coroutine always runs in a task here
        raise exc
    task.uncancel()  # a task counts its cancels, and this one is counted already
    task.cancel(*exc.args[:1])
