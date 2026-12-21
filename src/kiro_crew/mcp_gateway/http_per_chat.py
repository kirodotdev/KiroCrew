"""Serve a per-chat server on the loopback front: no process until the chat's first call.

A server gatewayd keeps one copy per chat (``per_chat_copy``) reaches a KAS chat as a
front entry, as a shared server does. Unlike a shared one, nothing runs for it while
the chat does not call it:

* ``initialize`` and the list requests (``tools/list``, ``prompts/list``,
  ``resources/list``, ``resources/templates/list``) are answered from the record
  (``per_chat_record``, the lazy launcher's own); ``ping`` and ``logging/setLevel``
  are answered here; ``notifications/initialized`` is kept for the start;
* any other request, or a request the record cannot answer, starts the chat's copy:
  one virtual connection on the daemon's own stub handler, so admission, the
  launch-approval check, the caller block and the MCP Apps path are the stub path's,
  with its backend started from the chat engine's launch;
* the recorded handshake is replayed to the copy, every list answered from the
  record is asked again, and one that now differs is announced with its
  ``list_changed`` notification on every MCP session of that chat, and no other;
* a list answer is recorded while the copy has served no request that can hold
  state ("method not found" always), and a copy that served only the handshake
  and lists ends once idle, by the lazy launcher's rule for a ``session`` server
  (:meth:`PerChatCopy.idle_stop_due`).

One :class:`PerChatCopy` per chat, server and launch (``per_chat_copy.copy_key``):
an MCP session KAS opens again after a 404, an expiry or a re-grant joins the same
copy, so a browser server keeps its page. Request ids are rewritten per MCP session,
because several sessions share the copy's one connection. A start that fails answers
that call with a JSON-RPC error naming the failure; the server stays listed, and the
next start is tried only after a delay that doubles per failure (bounded).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from typing import Any, Callable, Optional

from kiro_crew import kas_mcp_lazy
from kiro_crew.mcp_gateway import per_chat_record

logger = logging.getLogger(__name__)

_LIST_METHODS = ("tools/list", "prompts/list", "resources/list", "resources/templates/list")
_LIST_CHANGED = {
    "tools/list": "notifications/tools/list_changed",
    "prompts/list": "notifications/prompts/list_changed",
    "resources/list": "notifications/resources/list_changed",
    "resources/templates/list": "notifications/resources/list_changed",
}
_MAX_QUEUED_EVENTS = 256
#: The longest a failed start waits before the next one is tried.
_MAX_RETRY_DELAY_SECS = 60.0
_INTERNAL_ERROR = -32603

#: copy key -> the chat's copy.
_COPIES: dict[str, "PerChatCopy"] = {}
#: copy key -> the digests of the live grants that may use it. A chat and the
#: sub-agents on its process hold one copy; it ends with the last of them.
_HOLDERS: dict[str, set[str]] = {}


def hold(key: str, grant_digest: str) -> None:
    """Record that the grant *grant_digest* may use the copy *key*."""
    _HOLDERS.setdefault(key, set()).add(grant_digest)


def release(key: str, grant_digest: str) -> None:
    """The grant *grant_digest* ended: end the copy *key* when no live grant holds it.

    Closing the copy's daemon connection ends its backend through the daemon's own
    path for a connection-private one (``connection._teardown_connection``: the
    pool's tracked reap). A copy not started yet just loses its record of sessions.
    """
    holders = _HOLDERS.get(key)
    if holders is not None:
        holders.discard(grant_digest)
        if holders:
            return
        _HOLDERS.pop(key, None)
    copy = _COPIES.get(key)
    if copy is not None:
        copy.close()


#: The capabilities whose ``list_changed`` gatewayd announces itself (:meth:`PerChatCopy._recheck_lists`).
_ANNOUNCED_KINDS = ("tools", "prompts", "resources")


def announced_handshake(result: Any) -> Any:
    """The ``initialize`` answer the engine gets: ``listChanged`` on what gatewayd announces.

    gatewayd sends ``list_changed`` when a chat's copy answers differently than the
    record it was answered from (:meth:`PerChatCopy._recheck_lists`), and KAS acts on
    one only when the handshake says ``listChanged`` for that kind (``@kiro/agent``
    0.66.117, ``_setupListChangedHandlers``). So each of ``tools``, ``prompts`` and
    ``resources`` the server declared says ``listChanged: true`` in the answer sent
    out; no other key or field is added or changed, and the record keeps the
    server's own answer.
    """
    if not isinstance(result, dict) or not isinstance(result.get("capabilities"), dict):
        return result
    capabilities = dict(result["capabilities"])
    for kind in _ANNOUNCED_KINDS:
        declared = capabilities.get(kind)
        if isinstance(declared, dict):
            capabilities[kind] = {**declared, "listChanged": True}
    return {**result, "capabilities": capabilities}


def _is_unsupported(reply: dict[str, Any]) -> bool:
    error = reply.get("error")
    return isinstance(error, dict) and error.get("code") == per_chat_record.METHOD_NOT_FOUND


def _error(req_id: Any, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": _INTERNAL_ERROR, "message": message}}


class PerChatCopy:
    """One chat's copy of one per-chat server, and the MCP sessions it serves."""

    def __init__(
        self,
        key: str,
        server: str,
        record_key: str,
        open_virtual: Callable[[], Any],
    ) -> None:
        self.key = key
        self.server = server
        self.record_key = record_key
        #: Makes the copy's one daemon connection: ``(virtual session, serve)``
        #: (``http_front._VirtualSession`` and the daemon's stub handler).
        self._open_virtual = open_virtual
        self.virtual: Any = None
        #: The connection a start is opening, so :meth:`close` reaches it mid-start.
        self._starting: Any = None
        self.sessions: dict[str, "PerChatSession"] = {}
        self.init_request: Optional[dict[str, Any]] = None
        #: This copy's own handshake answer, for one too large for the record.
        self.handshake: Any = None
        self.initialized_seen = False
        self.log_level: Any = None
        #: Lists this chat was answered from the record, with the answer it was given
        #: (``None`` for "method not found"): asked again after a start.
        self.from_record: dict[tuple[str, str], Any] = {}
        self._start_lock = asyncio.Lock()
        self._failures = 0
        self._retry_at = 0.0
        self._last_failure = ""
        self._ids = 0
        #: Server-to-client request id -> the session that owns it.
        self._owner_of: dict[str, "PerChatSession"] = {}
        #: Calls of closed sessions still awaiting the server's answer (``_owner_for``).
        self.orphaned: set[str] = set()
        self._pump: Optional[asyncio.Task[None]] = None
        self.closed = False
        #: Whether the running copy served a request that can hold state: a copy
        #: that did not ends once idle (:meth:`stop_if_idle`), as the launcher's.
        self.pinned = False
        self.last_activity = time.monotonic()
        #: Starts in progress, their recheck included: the idle sweep ends no copy
        #: while one runs (:meth:`idle_stop_due`).
        self._ensuring = 0

    # -- the copy ---------------------------------------------------------
    @property
    def running(self) -> bool:
        return self.virtual is not None and not self.virtual.closed

    async def _ensure(self, open_virtual: Optional[Callable[[], Any]] = None) -> Optional[str]:
        """Start the copy when none runs. ``None`` when it runs, else why it does not.

        *open_virtual* is the connection maker of the session whose request starts
        it: that session's grant is live (a grant's end closes its sessions), so a
        copy that outlived its first grant restarts on a live one of its chat.
        """
        self._ensuring += 1
        self.last_activity = time.monotonic()
        try:
            return await self._ensure_started(open_virtual or self._open_virtual)
        finally:
            self._ensuring -= 1
            self.last_activity = time.monotonic()

    async def _ensure_started(self, open_virtual: Callable[[], Any]) -> Optional[str]:
        async with self._start_lock:
            if self.running:
                return None
            if self.closed:
                return "the chat's session ended"
            now = time.monotonic()
            if now < self._retry_at:
                return self._last_failure
            virtual, serve = open_virtual()
            self._starting = virtual
            try:
                await virtual.open(serve)
                if self.closed:
                    return self._abandon(virtual)
                if self.init_request is not None:
                    reply = await virtual.request(dict(self.init_request, id=self._next_id()))
                    if self.closed:
                        return self._abandon(virtual)
                    if "result" not in reply:
                        raise ConnectionError(
                            str((reply.get("error") or {}).get("message") or "no handshake")
                        )
                    self.handshake = reply["result"]
                    await asyncio.to_thread(
                        per_chat_record.note_handshake,
                        self.record_key,
                        str(self.init_request.get("method")),
                        self.init_request.get("params"),
                        reply["result"],
                    )
                    if self.closed:
                        return self._abandon(virtual)
                    if self.initialized_seen:
                        await virtual.send(
                            {"jsonrpc": "2.0", "method": "notifications/initialized"}
                        )
                        if self.closed:
                            return self._abandon(virtual)
                if self.log_level is not None:
                    await virtual.request(
                        {
                            "jsonrpc": "2.0",
                            "id": self._next_id(),
                            "method": "logging/setLevel",
                            "params": {"level": self.log_level},
                        }
                    )
                    if self.closed:
                        return self._abandon(virtual)
            except asyncio.CancelledError:
                # The caller hung up mid-start (KAS gives up on a request after
                # 60 s): the connection this start opened ends with it, so its
                # backend, still queued at the spawn gate, never joins the next
                # start's as a second copy of this chat.
                virtual.close()
                raise
            except (ConnectionError, OSError, ValueError) as exc:
                virtual.close()
                if self.closed:
                    return "the chat's session ended"
                self._failures += 1
                # The exponent stops at 16: 2**16 s is far past the cap, and an
                # unbounded one overflows ``float`` after 1,024 failures in a row.
                delay = min(_MAX_RETRY_DELAY_SECS, float(2 ** min(self._failures - 1, 16)))
                self._retry_at = time.monotonic() + delay
                self._last_failure = f"the MCP server {self.server!r} did not start: {exc}"
                logger.warning("%s; next start in %.0f s", self._last_failure, delay)
                return self._last_failure
            finally:
                self._starting = None
            self.virtual = virtual
            self._failures = 0
            self._pump = asyncio.ensure_future(self._relay(virtual))
        await self._recheck_lists()
        return None

    def _abandon(self, virtual: Any) -> str:
        """A start the copy's close overtook: close what it opened and keep nothing."""
        virtual.close()
        return "the chat's session ended"

    async def _recheck_lists(self) -> None:
        """Ask the copy every list this chat was answered from the record.

        An answer that differs from the one this chat was given is announced to this
        copy's own sessions only: another chat's copy answers for itself. Stops at
        the first await after which the copy was closed.
        """
        asked, self.from_record = self.from_record, {}
        for (method, params_json), given in sorted(asked.items(), key=lambda kv: kv[0]):
            virtual = self.virtual
            if self.closed or virtual is None or virtual.closed:
                return
            params = json.loads(params_json)
            msg: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id(), "method": method}
            if params is not None:
                msg["params"] = params
            try:
                reply = await virtual.request(msg)
            except ConnectionError:
                return
            if self.closed:
                return
            await self._note_list(method, params, reply)
            if self.closed:
                return
            now = reply["result"] if "result" in reply else None
            if ("result" in reply or _is_unsupported(reply)) and now != given:
                await self.broadcast({"jsonrpc": "2.0", "method": _LIST_CHANGED[method]})

    async def _note_list(self, method: str, params: Any, reply: dict[str, Any]) -> None:
        """Record the copy's answer to a list request in the record other chats read.

        A list answer is recorded only while the copy has served no request that
        can hold state (:attr:`pinned`): after that its lists can carry this chat's
        state (a browser server's ``resources/list`` names its screenshots), and
        they go to the asker only. A "method not found" is a fact of the server's
        code and is recorded either way.
        """
        if "result" in reply:
            if not self.pinned:
                await asyncio.to_thread(
                    per_chat_record.note_list, self.record_key, method, params, reply["result"]
                )
        elif _is_unsupported(reply):
            await asyncio.to_thread(
                per_chat_record.note_unsupported, self.record_key, method, params
            )

    async def _relay(self, virtual: Any) -> None:
        """Hand the copy's notifications and requests to the chat's MCP sessions."""
        while not virtual.closed:
            # Ended by :meth:`close`, which cancels this task.
            msg = await virtual.events.get()
            if "method" in msg and "id" in msg:
                owner = self._owner_for(msg, virtual)
                if owner is None:
                    await self._refuse(virtual, msg)
                    continue
                self._owner_of[json.dumps(msg["id"], sort_keys=True)] = owner
                await _deliver(owner, msg)
                continue
            await self.broadcast(msg)

    def _owner_for(self, msg: dict[str, Any], virtual: Any) -> Optional["PerChatSession"]:
        """The session a server request belongs to, or ``None`` when that cannot be told.

        The only live session, unless the request names a call while a closed
        session's call is in flight; else, for a request naming a call
        (``relatedRequestId``), the one live session whose calls are every request in
        flight on the copy's connection. That id is the backend's own (``gw-<pid>-<n>``), never this copy's,
        so it can only say a call is meant, not which one.
        """
        live = [s for s in self.sessions.values() if not s.closed]
        params = msg.get("params")
        meta = params.get("_meta") if isinstance(params, dict) else None
        related = meta.get("relatedRequestId") if isinstance(meta, dict) else None
        if len(live) == 1:
            return None if related is not None and self.orphaned else live[0]
        if related is None:
            return None
        waiters = getattr(virtual, "waiters", None)
        if not isinstance(waiters, dict) or not waiters:
            return None
        in_flight = set(waiters)
        owners = [
            s for s in live if in_flight <= {json.dumps(k, sort_keys=True) for k in s.outstanding}
        ]
        return owners[0] if len(owners) == 1 else None

    async def _refuse(self, virtual: Any, msg: dict[str, Any]) -> None:
        """Answer a server request no session can be told to own, as a client without it would."""
        reason = "no session of this per-chat copy can be told to own it"
        logger.warning("http_per_chat: %r sent %r; %s; refused", self.server, msg["method"], reason)
        error = {"code": -32601, "message": f"not delivered: {reason}"}
        frame = {"jsonrpc": "2.0", "id": msg["id"], "error": error}
        try:
            await virtual.send(frame)
        except (ConnectionError, OSError):
            logger.debug("http_per_chat: %r closed before the refusal", self.server)

    async def broadcast(self, msg: dict[str, Any]) -> None:
        for session in list(self.sessions.values()):
            await _deliver(session, msg)

    def _next_id(self) -> str:
        self._ids += 1
        return f"kirocrew-per-chat-{self._ids}"

    async def forward(self, session: "PerChatSession", msg: dict[str, Any]) -> dict[str, Any]:
        """Send *session*'s request to the copy, starting it first; the answer in its own id."""
        failure = await self._ensure(session.open_virtual)
        if failure is not None:
            return _error(msg.get("id"), failure)
        if self.closed:
            return _error(msg.get("id"), "the chat's session ended")
        virtual = self.virtual
        if virtual is None or virtual.closed:
            return _error(msg.get("id"), f"the MCP server {self.server!r} ended mid-call")
        method = str(msg.get("method"))
        if method not in kas_mcp_lazy.STATELESS_REQUESTS:
            self.pinned = True
        inner = self._next_id()
        session.outstanding[inner] = msg.get("id")
        callers = getattr(virtual, "request_callers", None)
        if callers is not None and session.caller is not None:
            callers[inner] = session.caller
        self.last_activity = time.monotonic()
        try:
            reply = await virtual.request(dict(msg, id=inner))
        except ConnectionError:
            return _error(msg.get("id"), f"the MCP server {self.server!r} ended mid-call")
        finally:
            if callers is not None:
                callers.pop(inner, None)
            session.outstanding.pop(inner, None)
            self.orphaned.discard(inner)
            self.last_activity = time.monotonic()
        if method in _LIST_METHODS:
            await self._note_list(method, msg.get("params"), reply)
        return dict(reply, id=msg.get("id"))

    def idle_stop_due(self, now: float) -> bool:
        """The launcher's rule (``kas_mcp_lazy.LazyServer.idle_stop_due``) for a copy."""
        return (
            self.running
            and not self.pinned
            and self._starting is None
            and not self._ensuring
            and not self._start_lock.locked()
            and not self._owner_of
            and not any(s.outstanding for s in self.sessions.values())
            and now - self.last_activity >= kas_mcp_lazy.SESSION_IDLE_SECS
        )

    def stop_if_idle(self, now: float) -> bool:
        """End a copy started only for the handshake and lists once it is idle.

        The copy's sessions stay: they are answered from the record, and the next
        request that needs the server starts it again.
        """
        if not self.idle_stop_due(now):
            return False
        virtual, self.virtual = self.virtual, None
        if self._pump is not None:
            self._pump.cancel()
            self._pump = None
        virtual.close()
        logger.info("http_per_chat: the MCP server %r was idle; its copy ended", self.server)
        return True

    async def answer_from_record(self, msg: dict[str, Any]) -> Optional[dict[str, Any]]:
        """The record's answer to a handshake or list request, when no copy runs."""
        method = str(msg.get("method"))
        params = msg.get("params")
        if method == "initialize":
            if self.init_request is None:
                self.init_request = {k: v for k, v in msg.items() if k != "id"}
            result = await asyncio.to_thread(
                per_chat_record.recorded_handshake, self.record_key, method, params
            )
            if result is None and params == self.init_request.get("params"):
                result = self.handshake
        elif method in _LIST_METHODS:
            result = await asyncio.to_thread(
                per_chat_record.recorded_list, self.record_key, method, params
            )
            unsupported = result is None and await asyncio.to_thread(
                per_chat_record.recorded_unsupported, self.record_key, method, params
            )
            if result is not None or unsupported:
                stripped = (
                    {k: v for k, v in params.items() if k != "_meta"}
                    if isinstance(params, dict)
                    else params
                )
                self.from_record[(method, json.dumps(stripped, sort_keys=True))] = result
            if unsupported:
                return {
                    "jsonrpc": "2.0",
                    "id": msg.get("id"),
                    "error": {
                        "code": per_chat_record.METHOD_NOT_FOUND,
                        "message": "Method not found",
                    },
                }
        else:
            return None
        if result is None:
            return None
        if method == "initialize":
            result = announced_handshake(result)
        return {"jsonrpc": "2.0", "id": msg.get("id"), "result": result}

    async def send_to_copy(self, msg: dict[str, Any]) -> None:
        """A notification, or the chat's answer to a request the copy asked."""
        if "method" not in msg:
            self._owner_of.pop(json.dumps(msg.get("id"), sort_keys=True), None)
        self.last_activity = time.monotonic()
        if self.running:
            await self.virtual.send(msg)
        elif msg.get("method") == "notifications/initialized":
            self.initialized_seen = True

    def close(self) -> None:
        self.closed = True
        for session in list(self.sessions.values()):
            session.close()
        if self.virtual is not None:
            self.virtual.close()
        if self._starting is not None:
            # A start still in flight: its connection ends now, and the start
            # keeps nothing once it resumes (:meth:`_abandon`).
            self._starting.close()
        if self._pump is not None:
            self._pump.cancel()
        if _COPIES.get(self.key) is self:
            # A copy made for the same key after this one is not this one's to drop.
            del _COPIES[self.key]


class PerChatSession:
    """One MCP session KAS holds on a per-chat server: the shape ``http_front`` serves."""

    def __init__(
        self,
        copy: PerChatCopy,
        on_close: Callable[[str], None],
        open_virtual: Optional[Callable[[], Any]] = None,
        session_id: Optional[str] = None,
    ) -> None:
        self.copy = copy
        #: The connection maker of this session's own grant (``http_front``).
        self.open_virtual = open_virtual
        self.server = copy.server
        #: Given for a session rebuilt under the id the engine keeps (``http_front._rejoin``).
        self.session_id = session_id or secrets.token_hex(16)
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_MAX_QUEUED_EVENTS)
        #: The copy-side ids of this session's requests in flight -> its own ids.
        self.outstanding: dict[str, Any] = {}
        self.closed = False
        #: Set by :meth:`close`: wakes this session's GET streams (``http_front._next_event``).
        self.ended = asyncio.Event()
        self._on_close = on_close
        #: The grant's caller (``http_front._per_chat_session``): this session's calls
        #: are audited as sent by it, though forwarded as the copy's caller.
        self.caller: Any = None
        #: What :meth:`close` sends the copy, held until done: the refusals of the server
        #: requests left queued, and the cancels of this session's calls in flight.
        self._refusals: set[asyncio.Future[None]] = set()
        copy.sessions[self.session_id] = self

    def push(self, msg: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Queue *msg*; the server request a full queue dropped for it, for the caller to refuse."""
        if self.closed:
            return None
        dropped = self.events.get_nowait() if self.events.full() else None
        self.events.put_nowait(msg)
        return dropped if dropped is not None and "method" in dropped and "id" in dropped else None

    def _refuse_dropped(self, dropped: dict[str, Any], why: str) -> None:
        """Answer *dropped* when it is a server request, which this session's client never saw."""
        if "method" not in dropped or "id" not in dropped:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # shortcut: no loop runs, so no copy can be written to from here.
            return
        task = loop.create_task(self._refuse_evicted(dropped, why))
        self._refusals.add(task)
        task.add_done_callback(self._refusals.discard)

    def _refuse_queued(self) -> None:
        """Answer each server request left queued on a closed session: no stream reads it."""
        while not self.events.empty():
            self._refuse_dropped(self.events.get_nowait(), "the MCP session closed")

    async def _refuse_evicted(self, evicted: dict[str, Any], why: str) -> None:
        """Answer a server request dropped unread, as :meth:`PerChatCopy._refuse`.

        Sent through :meth:`PerChatCopy.send_to_copy`, which also forgets the request's
        owner; a copy that is not running has no server left to answer.
        """
        logger.warning(
            "http_per_chat: %r sent %r; %s; refused", self.server, evicted["method"], why
        )
        error = {"code": _INTERNAL_ERROR, "message": f"not delivered: {why}"}
        try:
            await self.copy.send_to_copy({"jsonrpc": "2.0", "id": evicted["id"], "error": error})
        except (ConnectionError, OSError):
            logger.debug("http_per_chat: %r closed before the refusal", self.server)

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        method = msg.get("method")
        if method == "initialize":
            return await self._initialize(msg)
        if not self.copy.running:
            answered = await self.copy.answer_from_record(msg)
            if answered is not None:
                return answered
            if method == "ping":
                return {"jsonrpc": "2.0", "id": msg.get("id"), "result": {}}
            if method == "logging/setLevel":
                params = msg.get("params")
                self.copy.log_level = params.get("level") if isinstance(params, dict) else None
                return {"jsonrpc": "2.0", "id": msg.get("id"), "result": {}}
        return await self.copy.forward(self, msg)

    async def _initialize(self, msg: dict[str, Any]) -> dict[str, Any]:
        """The handshake: from the record, else from a copy started for it (first ever)."""
        answered = await self.copy.answer_from_record(msg)
        if answered is not None:
            return answered
        failure = await self.copy._ensure(self.open_virtual)
        if failure is not None and self.copy._failures == 1:
            # A first start lost (a config save between its sandbox pass and pin):
            # the engine drops a server whose handshake fails, so wait for the
            # copy's own next start, already scheduled, before answering.
            due = self.copy._retry_at  # another session's later failure does not move it
            while (left := due - time.monotonic()) > 0:
                await asyncio.sleep(left)  # a timer may fire up to the clock's grain early
            if self.closed:
                return _error(msg.get("id"), "the chat's session ended")
            failure = await self.copy._ensure(self.open_virtual)
        if failure is not None:
            return _error(msg.get("id"), failure)
        answered = await self.copy.answer_from_record(msg)
        if answered is not None:
            return answered
        return _error(msg.get("id"), f"the MCP server {self.server!r} gave no handshake answer")

    async def send(self, msg: dict[str, Any]) -> None:
        params = msg.get("params")
        if (
            msg.get("method") == "notifications/cancelled"
            and isinstance(params, dict)
            and "requestId" in params
        ):
            # The copy runs this session's calls under its own ids (forward), so
            # a cancel names that id; one naming no call in flight is owed nothing.
            wanted = json.dumps(params["requestId"], sort_keys=True)
            inner = next(
                (k for k, v in self.outstanding.items() if json.dumps(v, sort_keys=True) == wanted),
                None,
            )
            if inner is None:
                return
            msg = dict(msg, params=dict(params, requestId=inner))
        await self.copy.send_to_copy(msg)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.ended.set()
        try:
            # One loop turn later: a GET stream woken in the same tick takes its event first.
            asyncio.get_running_loop().call_soon(self._refuse_queued)
        except RuntimeError:
            self._refuse_queued()
        self._cancel_outstanding()
        self.copy.orphaned.update(self.outstanding)
        self.copy.sessions.pop(self.session_id, None)
        self._on_close(self.session_id)

    def _cancel_outstanding(self) -> None:
        """Cancel this closed session's calls in flight on a copy that goes on running.

        Another grant of the chat (a sub-agent's on its process) can hold the copy past
        this session, so its calls would run to their end. A shared or private session's
        close ends its own connection, whose teardown cancels its calls
        (``connection._teardown_connection``); a copy that closes ends its connection
        the same way, so it is sent nothing here.
        """
        inner_ids = list(self.outstanding)
        if not inner_ids or self.copy.closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # shortcut: no loop runs, so no copy can be written to from here.
            return
        task = loop.create_task(self._send_cancels(inner_ids))
        self._refusals.add(task)
        task.add_done_callback(self._refusals.discard)

    async def _send_cancels(self, inner_ids: list[str]) -> None:
        """Send the copy ``notifications/cancelled`` for each of *inner_ids*, under its ids."""
        for inner in inner_ids:
            if self.copy.closed or not self.copy.running:
                return
            params = {"requestId": inner, "reason": "the MCP session closed"}
            cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}
            try:
                await self.copy.send_to_copy(cancel)
            except (ConnectionError, OSError):
                logger.debug("http_per_chat: %r closed before the cancel", self.server)
                return


async def _deliver(session: PerChatSession, msg: dict[str, Any]) -> None:
    """Queue *msg* on *session*, then answer the server request it pushed out, if any.

    Awaited by the copy's relay, never left to a task: one refusal is in flight per
    copy, and a daemon end that stops reading stops the relay, then the copy's pump.
    """
    evicted = session.push(msg)
    if evicted is not None:
        await session._refuse_evicted(evicted, "the client's event queue was full")


def stop_idle_copies(now: Optional[float] = None) -> int:
    """End every copy that only answered a handshake and lists and is idle now.

    Run on the daemon's idle sweep (``daemon.sweepers._idle_sweeper``), so a copy
    ends at the launcher's idle time or the first sweep after it.
    """
    at = time.monotonic() if now is None else now
    return sum(1 for copy in list(_COPIES.values()) if copy.stop_if_idle(at))


def copy_for(
    key: str, server: str, record_key: str, open_virtual: Callable[[], Any]
) -> PerChatCopy:
    """The chat's copy for *key*, made on first use."""
    copy = _COPIES.get(key)
    if copy is None or copy.closed:
        copy = PerChatCopy(key, server, record_key, open_virtual)
        _COPIES[key] = copy
    return copy
