"""Hold a call to a third-party server until the server's tool list is known.

Fabric-only. Which argument of a ``tools/call`` is a folder, and which calls take turns, is
read from the server's own tool list (``backend_caller_scope.note_tools_list``). A client
asks for that list once, when its session starts. A server or a gatewayd that was started
again meets a chat that replays its handshake and calls, so nobody has asked the new process
yet, and a call written to it then runs in the server's folder instead of the chat's.

The first such call makes the gateway ask, once in the life of the process, and waits for
the answer with every call that comes in meanwhile (:func:`ready`). A call that waits is not
written yet, like one queued at the call gate, so it waits in the gate's place
(:class:`HeldCalls`): a cancel, a Stop or a disconnect drops it there, and a server that
goes hands it back for its replacement.

Nothing waits longer than :data:`WAIT_SECS`. Without a list a folder argument is told by its
name (:func:`_adjusted`), the names the list is read for, so a call that gives one still goes
to the chat's folder, and a server that takes none works as ever. A required one that was
left out cannot be told from one the tool does not have, so it is not filled: a server that
checks its arguments says what it misses, one that falls back to its own folder works there.
"""

from __future__ import annotations

import asyncio
import logging
import time
from functools import partial
from typing import TYPE_CHECKING, Any, Callable, NamedTuple, Optional

from kiro_crew.mcp_caller import CallerContext
from kiro_crew.mcp_gateway import backend_caller_scope as scope
from kiro_crew.mcp_gateway import call_gate, folder_scope, per_chat_copy
from kiro_crew.mcp_gateway.backend_mcp_apps import _APPS_STUB_SENTINEL
from kiro_crew.mcp_gateway.backend_wire import (
    BackendGone,
    ForwardWithdrawn,
    _PendingRequest,
    _write_json_line,
)

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.backend import Backend

logger = logging.getLogger("kiro_crew.mcp_gateway.backend")

#: The longest a call waits for the list.
WAIT_SECS = 4.0

_STATE_ATTR = "_first_list"


class _Call(NamedTuple):
    """One call that waits."""

    pending: _PendingRequest
    #: As it goes upstream, and as its chat sent it.
    frame: dict[str, Any]
    origin: dict[str, Any]
    #: The connection's write-time check (``forward_from_stub(admitted=...)``).
    admitted: Optional[Callable[[], bool]]


class HeldCalls(call_gate.CallGate):
    """A server's call gate that first holds every call, until :attr:`waiting` ends."""

    def __init__(self, backend: "Backend") -> None:
        super().__init__(partial(scope._gated_write, backend))
        self.waiting = True
        #: By forward id, oldest first.
        self.held: dict[str, _Call] = {}
        #: The one reading of the list, kept so that one that takes long still ends.
        self.asked: Optional["asyncio.Task[None]"] = None

    def cancel(self, fid: str) -> str:
        return call_gate.DROPPED if self.held.pop(fid, None) else super().cancel(fid)

    def fail_all(self) -> list[tuple[str, dict[str, Any]]]:
        unsent = super().fail_all() + [(fid, call.origin) for fid, call in self.held.items()]
        self.held.clear()
        return unsent


def ready(
    self: "Backend",
    frame: dict[str, Any],
    origin: dict[str, Any],
    admitted: Optional[Callable[[], bool]],
) -> Optional[dict[str, Any]]:
    """*frame*, a ``tools/call``, as it is to be written now; ``None`` when it is held.

    *origin* is the frame as the chat sent it, which a replacement is given. Never awaits,
    so the chat's next frame (a cancel) is read at once.
    """
    pending = self._pending_requests.get(frame.get("id", ""))
    if pending is None:
        return frame  # no request: nothing could be answered or cancelled while it waits
    st = scope.state(self)
    gate: Optional[HeldCalls] = self.__dict__.get(_STATE_ATTR)
    if gate is None and st.tool_scopes is None and _can_be_asked(self):
        gate = HeldCalls(self)
        self.__dict__[_STATE_ATTR] = st.call_gate = gate
        scope._schedule(self, _let_out(self, gate))
    if gate is not None and gate.waiting:
        gate.held[frame["id"]] = _Call(pending, frame, origin, admitted)
        return None
    if gate is not None and st.tool_scopes is None:
        return _adjusted(self, pending, frame)
    return frame


def _can_be_asked(self: "Backend") -> bool:
    """Whether the gateway adjusts this process's calls and may ask it for its list now.

    A chat's own copy runs in the chat's folder, and the front asks it (``http_per_chat``).
    """
    return (
        self._init_state == "ready"
        and scope._adjustable(self)
        and per_chat_copy.launch_of(self) is None
    )


async def _let_out(self: "Backend", gate: HeldCalls) -> None:
    """Write the held calls in the order they came, once the list is known or the wait is over."""
    st = scope.state(self)
    gate.asked = asyncio.create_task(_ask(self))
    await asyncio.wait({gate.asked}, timeout=WAIT_SECS)
    if st.tool_scopes is None and self.is_alive:
        logger.warning(
            "backend pid=%s: server %r gave no tool list in time; until it does, the folder "
            "arguments of its calls are told by their names",
            self.pid,
            self.pool_key.server_name,
        )
    while gate.held and self.is_alive:
        fid = next(iter(gate.held))
        call = gate.held.pop(fid)
        frame = _adjusted(self, call.pending, call.frame)
        try:
            if scope.gates_call(self, call.pending.tool_name):
                if call.admitted is not None and not call.admitted():
                    raise ForwardWithdrawn("the sender is no longer admitted")
                gate.submit(fid, frame, call.origin)
                await asyncio.sleep(0)  # the gate's write starts before the next call's
            else:
                await _write_json_line(self.stdin, frame, call.admitted)
        except ForwardWithdrawn:
            self._pending_requests.pop(fid, None)
            await _cut_off(self, gate, call.pending.stub_uuid)
        except OSError as exc:
            self._dead_reason = self._dead_reason or f"stdin closed: {exc}"
    gate.waiting = False
    if self._gone_broadcast or not self.is_alive:
        # What is still held goes to the replacement; each connection hears of it by this gate.
        await self._broadcast_backend_gone(self._dead_reason or "backend is not alive")
    elif not st.gated_tools:
        st.call_gate = None


async def _ask(self: "Backend") -> None:
    """Read the process's whole tool list. A server that gives none is not asked again."""
    from kiro_crew.mcp_discovery_probe_state import list_every_page  # noqa: PLC0415 -- seldom

    async def page(request: dict[str, Any]) -> dict[str, Any]:
        fid = self._next_forward_id()
        answer: "asyncio.Future[dict[str, Any]]" = asyncio.get_running_loop().create_future()
        self._pending_requests[fid] = _PendingRequest(
            stub_uuid=_APPS_STUB_SENTINEL,
            original_id=None,
            method="tools/list",
            t_start_ms=time.monotonic() * 1000.0,
            list_paginated=True,  # a page: the whole list is noted below
            apps_future=answer,
        )
        try:
            await _write_json_line(self.stdin, {**request, "id": fid})
            return await answer
        finally:
            self._pending_requests.pop(fid, None)
            if answer.done() and not answer.cancelled():
                # The server can go while the request is being written; read that failure,
                # or asyncio logs it as never retrieved.
                answer.exception()

    try:
        reply = await list_every_page(page, scope._INTERNAL_CALL_TIMEOUT_SECS)
    except (BackendGone, OSError):  # it went, or never answered (``TimeoutError``)
        return
    scope.note_tools_list(self, _PendingRequest(_APPS_STUB_SENTINEL, None, "tools/list"), reply)


def _adjusted(self: "Backend", pending: _PendingRequest, frame: dict[str, Any]) -> dict[str, Any]:
    """*frame* with its folder arguments the caller's: by the list, or without one by their names.

    Without one the list's rule (``folder_scope.scan_tool``) reads the names at the top level of
    the call, so a call that gives a command or a URL there stays as it was sent. One further
    down does not count: with no list to say what it is, it can be a key of plain data.
    """
    if scope.state(self).tool_scopes is not None:
        caller = CallerContext(session_key=pending.session_key)
        frame = scope.scope_forward(self, pending.stub_uuid, frame, caller)
    elif pending.tool_arguments:
        properties: dict[str, Any] = {name: {} for name in pending.tool_arguments}
        arguments = folder_scope.scope_arguments(
            pending.tool_arguments,
            folder_scope.scan_tool({"inputSchema": {"properties": properties}}),
            folder_scope.session_folder(pending.session_key),
            folder_user=False,
        )
        frame = scope._with_arguments(frame, arguments)
    params = frame.get("params")
    if isinstance(params, dict) and isinstance(params.get("arguments"), dict):
        pending.tool_arguments = params["arguments"]
    if pending.retry_frame is not None:
        pending.retry_frame = frame
    return frame


async def _cut_off(self: "Backend", gate: HeldCalls, stub_uuid: str) -> None:
    """Close *stub_uuid*'s connection with none of its held calls written: its chat was confined.

    What the connection does itself when a write of its own is withdrawn
    (``daemon.connection._drop_if_confined``).
    """
    from kiro_crew.mcp_gateway import gatewayd as facade  # noqa: PLC0415 -- it imports us

    for fid, call in list(gate.held.items()):
        if call.pending.stub_uuid == stub_uuid:
            scope.cancel_gated(self, fid)
    logger.warning("stub %s is inside a confined runtime; dropping conn", stub_uuid)
    facade._audit_peer_denied(f"stub {stub_uuid}: inside a confined runtime")
    inbox = self._stub_inboxes.get(stub_uuid)
    if inbox is not None:
        # An empty payload closes the connection (``daemon.wire._drain_inbox_to_stub``).
        await self._enqueue_to_stub(stub_uuid, inbox, b"")
