"""A chat turn against a real ACP session: the script is what the engine writes.

``turn_harness`` scripts the provider port, which is past the ACP layer. The provider of
this module is the production one on a real session handle and runtime
(``acp_runtime_helpers``) whose process is a pipe the script writes to. So each frame goes
through the reader loop, the session's frame queue and the dispatch loop before the turn
sees it, and what the turn answers (a permission, a steer) goes out through the same
session.

The events of a ``TurnScript`` with ``provider=EngineTurn`` are wire frames (:func:`say`,
:func:`think`, :func:`tool_call`, :func:`tool_end`, :func:`ask`), the
harness's ``Wait`` and ``Do``, :class:`Meanwhile`, :class:`Answered` and one of the ends
(:class:`Ends`, :class:`Fails`, :class:`Dies`). A script without an end of its own ends its
turn with ``end_turn``. What the engine still has to say when the turn stops reading is
dropped.

:class:`Tab` is a dashboard tab that looks at the chat: a socket on the real stream
routing, which a turn reaches once its ``setup`` called :func:`reach_tabs`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
from collections.abc import AsyncIterator, Callable, Coroutine, Sequence
from typing import Any

from acp_runtime_helpers import _feed, _make_runtime, _start_reader, _stop_reader
from turn_harness import Call, Do, ScriptedProvider, TurnContext, Wait

from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.providers.acp_turns import _to_llm_event

#: The one session of the engine.
SESSION = "engine-session-1"
#: How often the engine looks for something the turn does, in virtual seconds.
_LOOKS = 0.001


@dataclasses.dataclass(frozen=True)
class Meanwhile:
    """Start ``action(ctx)``, a coroutine, and go on writing while it runs.

    For what a person does that takes a while: the engine does not wait for it.
    """

    action: Callable[[TurnContext], Coroutine[Any, Any, Any]]


@dataclasses.dataclass(frozen=True)
class Answered:
    """The engine goes on once the turn answered its request *request_id*."""

    request_id: int


@dataclasses.dataclass(frozen=True)
class Ends:
    """The engine ends the turn with *stop_reason*."""

    stop_reason: str = "end_turn"


@dataclasses.dataclass(frozen=True)
class Fails:
    """The engine ends the turn with an error."""

    message: str = "the model is not available"


@dataclasses.dataclass(frozen=True)
class Dies:
    """The engine process is gone."""


def update(body: dict[str, Any]) -> dict[str, Any]:
    """One ``session/update`` frame of the session."""
    return {"method": "session/update", "params": {"sessionId": SESSION, "update": body}}


def say(text: str, message: str = "m-1") -> dict[str, Any]:
    """A piece of the reply's text, of the message *message*."""
    return update(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": text},
            "_meta": {"kiro": {"turnId": "t-1", "replayId": f"{message}-say"}},
        }
    )


def think(text: str) -> dict[str, Any]:
    """A piece of the model's reasoning."""
    return update(
        {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": text}}
    )


def tool_call(call_id: str, command: str = "ls") -> dict[str, Any]:
    """A shell call the model makes."""
    return update(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": call_id,
            "title": command,
            "kind": "execute",
            "status": "in_progress",
            "rawInput": {"command": command},
            "_meta": {"kiro": {"toolOrigin": "default"}},
        }
    )


def tool_end(call_id: str, output: str = "done", command: str = "ls") -> dict[str, Any]:
    """The end of that call."""
    return update(
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": call_id,
            "status": "completed",
            "title": command,
            "rawInput": {"command": command},
            "rawOutput": {"output": output, "exitCode": 0},
            "content": [{"type": "content", "content": {"type": "text", "text": output}}],
            "_meta": {"kiro": {"toolOrigin": "default"}},
        }
    )


def ask(request_id: int, call_id: str, command: str = "ls") -> dict[str, Any]:
    """The engine asks whether that call may run."""
    return {
        "id": request_id,
        "method": "session/request_permission",
        "params": {
            "sessionId": SESSION,
            "toolCall": {
                "toolCallId": call_id,
                "status": "pending",
                "title": command,
                "kind": "execute",
                "rawInput": {"command": command},
            },
            "options": [
                {"optionId": "accept", "name": "Allow", "kind": "allow_once"},
                {"optionId": "reject", "name": "Deny", "kind": "reject_once"},
            ],
        },
    }


class EngineTurn(ScriptedProvider):
    """The provider of one turn whose engine writes the script's frames."""

    def __init__(self, steps: Sequence[Any], ctx: TurnContext, calls: list[Call]) -> None:
        super().__init__(steps, ctx, calls)
        self.runtime, self._stdout, self._process = _make_runtime()
        self.runtime._acp_backend = ACP_BACKEND_KAS
        queue = self.runtime._session_queues[SESSION] = SessionFrameQueue()
        self.handle = AcpSessionHandle(SESSION, queue, self.runtime)
        self.session = AcpSessionProvider(self.handle, self.runtime)
        self._answered: set[Any] = set()
        self._started: list[asyncio.Future[Any]] = []

    @property
    def client(self) -> Any:
        return self.session

    def _request(self) -> Any:
        """The id of the prompt the turn waits for an answer to, or ``None``."""
        routed = self.runtime._routed_requests
        return next((rid for rid, session in routed.items() if session == SESSION), None)

    async def _play(self) -> None:
        while self._request() is None:
            await asyncio.sleep(_LOOKS)  # flake-ok: virtual clock, no real wait
        prompt = self._request()
        ended = False
        for step in self._steps:
            if isinstance(step, Wait):
                await asyncio.sleep(step.seconds)
            elif isinstance(step, Do):
                outcome = step.action(self._ctx)
                if inspect.isawaitable(outcome):
                    await outcome
            elif isinstance(step, Meanwhile):
                self._started.append(asyncio.ensure_future(step.action(self._ctx)))
            elif isinstance(step, Answered):
                while step.request_id not in self._answered:
                    await asyncio.sleep(_LOOKS)  # flake-ok: virtual clock, no real wait
            elif isinstance(step, Ends):
                _feed(self._stdout, {"id": prompt, "result": {"stopReason": step.stop_reason}})
                ended = True
            elif isinstance(step, Fails):
                error = {"code": -32603, "message": step.message}
                _feed(self._stdout, {"id": prompt, "error": error})
                ended = True
            elif isinstance(step, Dies):
                # What it wrote before is read first, as the end of a pipe is.
                await asyncio.sleep(_LOOKS)  # flake-ok: virtual clock, no real wait
                self.runtime._mark_dead("process exited (rc=-9)")
                ended = True
            else:
                _feed(self._stdout, step)
        if not ended:
            _feed(self._stdout, {"id": prompt, "result": {"stopReason": "end_turn"}})

    async def _turn(self, message: str) -> AsyncIterator[Any]:
        reading = await _start_reader(self.runtime)
        playing = asyncio.ensure_future(self._play())
        try:
            async for event in self.session.stream(message):
                yield _to_llm_event(event)
        finally:
            for task in (playing, reading, *self._started):
                await _stop_reader(task)

    def stream(self, message: str, *, allow_image: bool = True) -> AsyncIterator[Any]:
        self.record("stream", message)
        return self._turn(message)

    async def approve_tool(self, request_id: str | int, *, always: bool = False) -> bool:
        self.record("approve_tool", request_id)
        sent = await self.session.approve_tool(request_id)
        self._answered.add(request_id)
        return sent

    async def reject_tool(self, request_id: str | int, reason: str = "") -> None:
        self.record("reject_tool", request_id)
        await self.session.reject_tool(request_id)
        self._answered.add(request_id)


class Tab(dict):
    """A dashboard tab: what its socket was sent, in order."""

    def __init__(self) -> None:
        super().__init__(_is_dashboard_user=True)
        self.closed = False
        self.sent: list[tuple[str, Any]] = []

    __hash__ = object.__hash__

    def __eq__(self, other: object) -> bool:
        return self is other

    async def send_str(self, frame: str) -> None:
        body = json.loads(frame)
        self.sent.append((body["type"], body["data"]))

    def frames(self, kind: str) -> list[Any]:
        """What the frames of one kind said."""
        return [data for sent, data in self.sent if sent == kind]

    def connects(self, state: Any) -> Tab:
        """Connect as a tab that says which chats it shows (:meth:`shows`)."""
        state.register_ws(self, owner=True)
        state.set_chunk_scope_capable(self, True)
        return self

    def shows(self, state: Any, *chats: str) -> Tab:
        """Say which chats the tab shows from now on."""
        state.set_chunk_watch(self, list(chats))
        return self


def reach_tabs(ctx: TurnContext) -> None:
    """Send the turn's frames to the sockets that are connected, and record them as before."""
    state = ctx.state
    for name in ("broadcast_ws", "_broadcast"):
        record, send = getattr(state, name), getattr(type(state), name)

        def both(*args: Any, _record: Any = record, _send: Any = send, **kwargs: Any) -> Any:
            _record(*args, **kwargs)
            return _send(state, *args, **kwargs)

        setattr(state, name, both)
