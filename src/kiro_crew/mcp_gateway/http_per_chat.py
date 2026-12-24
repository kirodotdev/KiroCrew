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

A copy that ends by itself (it crashed, or was killed) after a request that can hold state
loses that state. The next such call of each session that made one is answered that it is
gone, and is not run; the call after it runs on the new copy. A call the end cut says so in
its own answer.

A request the copy's server sends (an elicitation, a sampling request) reaches one
session, under an id of the copy's own, and is kept under the server's generation and
its own id (:meth:`PerChatCopy._ask`). The generation moves on each time the server
behind the copy changes: a start, or the daemon's answer that the backend under the
copy's connection was lost. Then every request still open is void, and an answer to one
reaches no server; an answer from any session but the one asked reaches none either.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from kiro_crew import kas_mcp_lazy
from kiro_crew.mcp_gateway import per_chat_record, resource_holder
from kiro_crew.mcp_gateway.backend_leases import (
    _RESOURCE_SUBSCRIPTIONS_MAX_PER_STUB,
    RESOURCE_URI_MAX_LEN,
)
from kiro_crew.mcp_gateway.http_front_events import (
    CANCELLED,
    ID_IN_FLIGHT,
    EventQueue,
    ask_refusal,
    asks_changed,
    frame_bytes,
    is_ask,
    sized,
)
from kiro_crew.mcp_gateway.http_front_stop import leaves_to_next_daemon, stopping
from kiro_crew.mcp_gateway.http_front_stream import OUTCOME_UNKNOWN
from kiro_crew.mcp_gateway.resource_holder import (
    _DAEMON_ERROR_CODE,
    _GONE_PREFIX,
    _REPLACED_PREFIX,
)

logger = logging.getLogger(__name__)

_LIST_METHODS = ("tools/list", "prompts/list", "resources/list", "resources/templates/list")
#: The result field each of them lists under.
_LISTED = ("tools", "prompts", "resources", "resourceTemplates")
_LIST_CHANGED = {
    "tools/list": "notifications/tools/list_changed",
    "prompts/list": "notifications/prompts/list_changed",
    "resources/list": "notifications/resources/list_changed",
    "resources/templates/list": "notifications/resources/list_changed",
}
#: Lists a copy keeps the digest of its chat's answer to, the oldest dropped first: as
#: many as one record keeps answers.
_MAX_GIVEN_LISTS = per_chat_record.MAX_LISTS
#: What a call reads once after its chat's copy ended with state in it.
STATE_GONE = (
    "Anything it held for this chat (an open page, a login, variables) is gone: "
    "check its state before you go on."
)
#: The longest a failed start waits before the next one is tried.
_MAX_RETRY_DELAY_SECS = 60.0
#: How long a start waits in all for the server's answers to what it asks for itself.
_START_ANSWER_SECS = 4.0
#: The longest each list that start left unanswered is waited for after it, behind the
#: chat's calls (:meth:`PerChatCopy._restore`).
_LATE_ANSWER_SECS = 60.0
_SUBSCRIBE, _UNSUBSCRIBE = "resources/subscribe", "resources/unsubscribe"
_INTERNAL_ERROR = -32603
#: The daemon's answers that end the backend under a connection before anything
#: replaced it (``backend_liveness``, ``daemon.connection``): what the copy's server
#: asked before one is void. A "restarted mid-call" answer is written after the
#: replacement runs, so it may follow that server's own first requests.
_SERVER_LOST_PREFIXES = (_GONE_PREFIX, _REPLACED_PREFIX)

#: The daemon's answer to a request it did not send on, because the copy's process had ended
#: before it and was replaced (``daemon.connection``). Words for a reader only: that the
#: daemon wrote it is told by ``http_front_events.CopyCalls``.
NOT_RUN_PREFIX = "backend replaced before this call, which was not run: "
#: The daemon's answer to a call whose backend ended under it, once the next one runs.
_RESTARTED_PREFIX = resource_holder._RESTARTED_PREFIX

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
        opener = _opener(copy)
        if opener:  # kept for this copy past its own end (:func:`openers`)
            from kiro_crew.mcp_gateway import identity_fabric

            identity_fabric.release_session("", [opener])


def _opener(copy: "PerChatCopy") -> str:
    """The key of the session *copy*'s connection carries its calls as, or ``""``."""
    caller = getattr(getattr(copy.virtual, "grant", None), "caller", None)
    return str(getattr(caller, "session_key", "") or "")


def openers() -> set[str]:
    """:func:`_opener` of every copy that runs."""
    return {_opener(copy) for copy in _COPIES.values() if copy.running}


#: The capabilities whose ``list_changed`` gatewayd announces itself (:meth:`PerChatCopy._restore`).
_ANNOUNCED_KINDS = ("tools", "prompts", "resources")


def announced_handshake(result: Any) -> Any:
    """The ``initialize`` answer the engine gets: ``listChanged`` on what gatewayd announces.

    gatewayd sends ``list_changed`` when a chat's copy answers differently than the
    record it was answered from (:meth:`PerChatCopy._restore`), and KAS acts on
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


def _unserved(msg: dict[str, Any], why: str) -> dict[str, Any]:
    """The error for *msg*, which its server did not answer.

    Raises ``ConnectionError`` instead for a request of the engine's connect while the
    daemon stops: the front then closes the connection unanswered, and the engine
    connects again to the next daemon (``http_front._answer``, as for a shared server).
    """
    if leaves_to_next_daemon(msg.get("method")):
        raise ConnectionError(why)
    return _error(msg.get("id"), why)


def server_lost(reply: dict[str, Any]) -> bool:
    """Whether *reply* is the daemon's answer that the backend under the connection ended."""
    return "method" not in reply and _daemon_says(reply, *_SERVER_LOST_PREFIXES)


def _not_run(virtual: Any, reply: dict[str, Any]) -> bool:
    """Whether *reply* is the daemon's own, to a frame it did not send to the server."""
    calls = getattr(virtual, "request_callers", None)
    return calls is not None and calls.take_not_run(reply.get("id"))


def _daemon_says(reply: dict[str, Any], *prefixes: str) -> bool:
    """Whether *reply* is an error the daemon wrote that starts with one of *prefixes*."""
    error = reply.get("error")
    message = error.get("message") if isinstance(error, dict) else None
    return (
        isinstance(error, dict)
        and error.get("code") == _DAEMON_ERROR_CODE
        and isinstance(message, str)
        and message.startswith(prefixes)
    )


def _digest(answer: Any) -> str:
    """A list answer by its content; ``None``, "method not found", has one too."""
    return hashlib.sha256(json.dumps(answer, sort_keys=True).encode()).hexdigest()


def _list_digest(reply: dict[str, Any]) -> Optional[str]:
    """The digest of what *reply* says of a list, or ``None`` for an error that says nothing."""
    if "result" in reply:
        return _digest(reply["result"])
    return _digest(None) if _is_unsupported(reply) else None


def _list_params(params: Any) -> str:
    """A list request's params as its key: without ``_meta``, which names no other list."""
    if isinstance(params, dict):
        params = {k: v for k, v in params.items() if k != "_meta"}
    return json.dumps(params, sort_keys=True)


def _progress_token(msg: dict[str, Any]) -> Any:
    """The token *msg* asks progress under, or ``None``."""
    params = msg.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    token = meta.get("progressToken") if isinstance(meta, dict) else None
    return token if isinstance(token, (str, int)) and not isinstance(token, bool) else None


def _subscription(method: str, uri: str) -> dict[str, Any]:
    return {"method": method, "params": {"uri": uri}}


def _uri(msg: dict[str, Any]) -> Optional[str]:
    """The resource *msg* names, or ``None`` when it names none that is kept."""
    params = msg.get("params")
    uri = params.get("uri") if isinstance(params, dict) else None
    return uri if isinstance(uri, str) and 0 < len(uri) <= RESOURCE_URI_MAX_LEN else None


def _calls_named(msg: dict[str, Any]) -> dict[str, str]:
    """``_meta`` key -> the request id under it, for each way *msg* names a request."""
    from kiro_crew.mcp_gateway.backend_routing import _SUBSCRIPTION_ID_META_KEY

    params = msg.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    if not isinstance(meta, dict):
        return {}
    keys = (_SUBSCRIPTION_ID_META_KEY, "relatedRequestId")
    return {key: str(meta[key]) for key in keys if meta.get(key) is not None}


def _names_a_listen(msg: dict[str, Any]) -> bool:
    from kiro_crew.mcp_gateway.backend_routing import _SUBSCRIPTION_ID_META_KEY

    return _SUBSCRIPTION_ID_META_KEY in _calls_named(msg)


def _key(req_id: Any) -> str:
    return json.dumps(req_id, sort_keys=True)


@dataclass
class _Asked:
    """A request the copy's server asked, handed to one session and not answered yet."""

    owner: "PerChatSession"
    #: The server's own id, which its answer carries back.
    server_id: Any
    #: The id the owner's client was given (:meth:`PerChatCopy._ask`).
    client_id: str
    method: str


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
        #: The running server's handshake answer; ``None`` for one too large to keep.
        self.handshake: Any = None
        self.initialized_seen = False
        self.log_level: Any = None
        #: Lists this chat was answered, from the record or by a copy since ended, with
        #: the digest of the answer it was given: asked again after a start.
        self.given_lists: dict[tuple[str, str], str] = {}
        #: The methods of answers past what ``given_lists`` keeps: nothing compares those
        #: after a start, so each kind is announced as changed (:meth:`_restore`).
        self.unkept_lists: set[str] = set()
        self._start_lock = asyncio.Lock()
        self._failures = 0
        self._retry_at = 0.0
        self._last_failure = ""
        self._ids = 0
        #: The server the copy talks to: one more each time it changes (:meth:`_new_server`).
        self.generation = 0
        self._asks = 0
        #: Makes this copy's ids for its server's requests its own (:meth:`_ask`).
        self._nonce = secrets.token_hex(4)
        #: (generation, the server's request id) -> the open request and its session.
        self._owner_of: dict[tuple[int, str], _Asked] = {}
        #: Calls of closed sessions the server may still run, cancelled at the close
        #: (:meth:`session_closed`): while one is, no session is handed a request.
        self.orphaned: set[str] = set()
        #: The copy-side id of each call that asked for progress -> the session it goes
        #: to and that session's own token (:meth:`_progress`).
        self._progress_to: dict[str, tuple["PerChatSession", Any]] = {}
        #: Calls whose client hung up, still running at the server -> their session: they
        #: stay its own until answered, so its stop or close still cancels them.
        self._left: dict[str, "PerChatSession"] = {}
        #: Resource URI -> the sessions subscribed to it, each with whether the server took a
        #: subscribe of it (:meth:`_shared_subscription`).
        self._subscribers: dict[str, dict["PerChatSession", bool]] = {}
        #: The id of each subscribe the server has not answered -> its URI and the session
        #: that waits for it, ``None`` once it cancelled: one taken after its sessions left
        #: is given back, one refused ends its session's hold (:meth:`_release_unheld`).
        self._subscribing: dict[str, tuple[str, Optional["PerChatSession"]]] = {}
        #: The id of a ping sent behind such cancels -> the calls its answer clears.
        self._barriers: dict[str, set[str]] = {}
        #: The cancels of closed sessions' calls still being written.
        self._closing: set[asyncio.Future[None]] = set()
        self._pump: Optional[asyncio.Task[None]] = None
        #: The lists a start did not see answered in time, asked again behind the calls.
        self._late: Optional[asyncio.Task[None]] = None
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

    async def _ensure(
        self,
        open_virtual: Optional[Callable[[], Any]] = None,
        admit: Optional[Callable[[], Awaitable[Optional[str]]]] = None,
    ) -> Optional[str]:
        """Start the copy when none runs. ``None`` when it runs, else why it does not.

        *open_virtual* is the connection maker of the session whose request starts
        it: that session's grant is live (a grant's end closes its sessions), so a
        copy that outlived its first grant restarts on a live one of its chat.
        *admit* is that session's gate under the organization's sandbox rule
        (``http_rule.held_back``): what it refuses starts nothing and reaches no copy.
        """
        if admit is not None:
            refusal = await admit()
            if refusal is not None:
                return refusal
        self._ensuring += 1
        self.last_activity = time.monotonic()
        try:
            return await self._ensure_started(open_virtual or self._open_virtual)
        finally:
            self._ensuring -= 1
            self.last_activity = time.monotonic()

    async def _ensure_started(self, open_virtual: Callable[[], Any]) -> Optional[str]:
        ask_by = 0.0
        async with self._start_lock:
            if self.running:
                return None
            if self.closed:
                return "the chat's session ended"
            now = time.monotonic()
            if now < self._retry_at:
                return self._last_failure
            self._note_state_lost()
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
                    small = len(json.dumps(reply["result"])) <= per_chat_record.MAX_ANSWER_BYTES
                    self.handshake = reply["result"] if small else None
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
                    level = {
                        "jsonrpc": "2.0",
                        "id": self._next_id(),
                        "method": "logging/setLevel",
                        "params": {"level": self.log_level},
                    }
                    ask_by = time.monotonic() + _START_ANSWER_SECS
                    if await self._asked_at_start(virtual, level, ask_by) is None:
                        logger.info("http_per_chat: %r did not answer its log level", self.server)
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
            if self._pump is not None:
                # The relay of a connection that ended by itself waits for a frame
                # that cannot come.
                self._pump.cancel()
            self._new_server("the MCP server started again")
            self._pump = asyncio.ensure_future(self._relay(virtual))
            if self._late is not None:
                self._late.cancel()
            if not (self.given_lists or self.unkept_lists or self._subscribers):
                return None  # nothing to bring back: the call goes first, as it came first
            # The copy's own task: a call that hangs up while it waits below ends no recheck.
            # The answers as they are now: a list asked meanwhile replaces its own.
            given = dict(self.given_lists)
            self._late = asyncio.ensure_future(self._restore(virtual, given))
        left = (ask_by or time.monotonic() + _START_ANSWER_SECS) - time.monotonic()
        await asyncio.wait({self._late}, timeout=max(0.0, left))
        return None

    def _abandon(self, virtual: Any) -> str:
        """A start the copy's close overtook: close what it opened and keep nothing."""
        virtual.close()
        return "the chat's session ended"

    async def _asked_at_start(
        self, virtual: Any, msg: dict[str, Any], ask_by: float
    ) -> Optional[dict[str, Any]]:
        """The answer to a request a start makes for itself, or ``None`` past its bound.

        The chat's call waits behind it, and a server that is up may never answer one.
        """
        try:
            left = max(0.0, ask_by - time.monotonic())
            return await asyncio.wait_for(virtual.request(msg), left)
        except asyncio.TimeoutError:
            return None

    async def _restore(self, virtual: Any, given: dict[tuple[str, str], str]) -> None:
        """Bring a copy just started to what this chat was told and asked for before.

        Every list it was answered (*given*) is asked again: one that differs, or that the
        server does not answer for, is announced to this copy's own sessions only, since
        another chat's copy answers for itself. Each
        resource its sessions subscribed to on the connection before is subscribed again,
        behind no list or other resource: what changes before the server has it is told nobody;
        one the server now refuses keeps no holder, one it does not answer in time keeps its
        holders. Each request has its own bound. The
        chat's call that started the copy waits for this a while and then goes ahead.
        """
        await asyncio.gather(
            *(self._resubscribe(virtual, uri) for uri in list(self._subscribers)),
            self._recheck_lists(virtual, given),
        )

    async def _recheck_lists(self, virtual: Any, given: dict[tuple[str, str], str]) -> None:
        for key in sorted(given):
            if self.closed or virtual.closed or self.virtual is not virtual:
                return
            by = time.monotonic() + _LATE_ANSWER_SECS
            if not await self._recheck_list(virtual, key, given[key], by):
                logger.info("http_per_chat: %r did not answer %s after its start", self.server, key)
        while self.unkept_lists and not self.closed:
            changed = _LIST_CHANGED[self.unkept_lists.pop()]
            await self.broadcast({"jsonrpc": "2.0", "method": changed})

    async def _resubscribe(self, virtual: Any, uri: str) -> None:
        if self.closed or virtual.closed or self.virtual is not virtual:
            return
        if uri not in self._subscribers:
            return  # its last holder left meanwhile
        inner = self._next_id()
        again = {"jsonrpc": "2.0", "id": inner, **_subscription(_SUBSCRIBE, uri)}
        self._subscribing[inner] = uri, None
        try:
            by = time.monotonic() + _LATE_ANSWER_SECS
            reply = await self._asked_at_start(virtual, again, by)
            if reply is not None:
                await self._release_unheld(virtual, reply)
        except ConnectionError:
            return  # the server ended: the next start subscribes again
        if reply is None:  # no refusal: the server may still take it, so it keeps its holders
            logger.info("http_per_chat: %r did not answer a subscription", self.server)
        elif "result" not in reply:
            logger.info("http_per_chat: %r takes a subscription no more", self.server)
            self._subscribers.pop(uri, None)

    async def _recheck_list(
        self, virtual: Any, key: tuple[str, str], given: str, ask_by: float
    ) -> bool:
        """Ask *virtual* the list *key*; False when *ask_by* passed first.

        Announced unless the server answers as *given*: with an error, or none in time, the
        chat's answer is not known to stand, and nothing asks again while the copy runs.
        Stops, True, at the first await after which the copy was closed.
        """
        method, params_json = key
        params = json.loads(params_json)
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id(), "method": method}
        if params is not None:
            msg["params"] = params
        try:
            reply = await self._asked_at_start(virtual, msg, ask_by)
        except ConnectionError:
            return True  # the server ended: the next start asks again
        if self.closed:
            return True
        now = None
        if reply is not None:
            await self._note_list(method, params, reply)
            if self.closed:
                return True
            now = _list_digest(reply)
        if now is not None and key in self.given_lists:
            self._note_given(method, params_json, now)
        if now != given:
            await self.broadcast({"jsonrpc": "2.0", "method": _LIST_CHANGED[method]})
        return reply is not None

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
        """Hand the copy's notifications and requests to the chat's MCP sessions.

        Frames come in the order the daemon wrote them, so a request is kept under
        the generation of the server that asked it (:meth:`_answered`).
        """
        while not virtual.closed:
            # Ended by :meth:`close`, which cancels this task.
            msg = await virtual.events.get()
            if "method" not in msg:
                self._answered(msg)
                try:
                    await self._release_unheld(virtual, msg)
                except (ConnectionError, OSError):
                    logger.debug("http_per_chat: %r closed before a release", self.server)
                continue
            if "id" in msg:
                owner = self._owner_for(msg)
                if owner is None:
                    await self._refuse(virtual, msg)
                    continue
                full = ask_refusal(len(self._owner_of), _key(msg["id"]))
                if full is not None:
                    # Each one open keeps its row: its client was handed it.
                    await self._refuse(virtual, msg, full, _INTERNAL_ERROR)
                    continue
                await _deliver(owner, self._ask(owner, msg))
                continue
            if msg.get("method") == "notifications/cancelled":
                self._server_cancelled(msg)
                continue
            if msg.get("method") == "notifications/progress":
                await self._progress(msg)
                continue
            if msg.get("method") == "notifications/resources/updated" and not _names_a_listen(msg):
                # By its URI alone, as the daemon routes it, whatever call it says it is of.
                await self._resource_updated(msg)
                continue
            named = self._names_a_call(msg)
            if named is not None:
                await _deliver(*named)
            elif _calls_named(msg) and msg.get("method") not in _LIST_CHANGED.values():
                logger.debug("http_per_chat: %r told of a call that ended", self.server)
            else:
                await self.broadcast(msg)

    def _answered(self, reply: dict[str, Any]) -> None:
        """An answer no request of the copy's waits for: the daemon's, or one its server owed.

        The daemon's answer that the backend ended starts a new generation. The answer
        to a ping sent behind a closed session's cancels clears those calls; any other
        answer names a request nothing waits for and reaches no session.
        """
        if _not_run(self.virtual, reply):
            self._note_state_lost()  # a notification found the copy's process ended
        elif server_lost(reply):
            self._note_state_lost()
            self._new_server("the MCP server ended")
            return
        self.settle_left(reply.get("id"))
        cleared = self._barriers.pop(_key(reply.get("id")), None)
        if cleared is not None:
            self.orphaned -= cleared
            return
        logger.debug("http_per_chat: %r answered a request no one waits for", self.server)

    def settle_left(self, inner: Any) -> None:
        """The call *inner*, left by its client, is over: its session holds it no more."""
        session = self._left.pop(inner, None) if isinstance(inner, str) else None
        if session is not None:
            session.outstanding.pop(inner, None)

    async def _progress(self, msg: dict[str, Any]) -> None:
        """A call's progress, to the session that made it alone, under its own token.

        Two sessions may pick the same token, so the second call goes to the server under
        its copy-side id. Progress naming no call in flight is late and reaches no session.
        """
        params = msg.get("params")
        token = params.get("progressToken") if isinstance(params, dict) else None
        to = self._progress_to.get(token) if isinstance(token, str) else None
        if to is not None and isinstance(params, dict):
            session, own = to
            await _deliver(session, dict(msg, params=dict(params, progressToken=own)))

    def _names_a_call(
        self, msg: dict[str, Any]
    ) -> Optional[tuple["PerChatSession", dict[str, Any]]]:
        """The session whose call or listen the notification *msg* names, and *msg* naming it
        by that session's own id. ``None`` when it names none in flight here."""
        for meta_key, inner in _calls_named(msg).items():
            for session in self.sessions.values():
                if inner in session.outstanding:
                    meta = {**msg["params"]["_meta"], meta_key: session.outstanding[inner]}
                    return session, dict(msg, params=dict(msg["params"], _meta=meta))
        return None

    async def _resource_updated(self, msg: dict[str, Any]) -> None:
        """An update that names no listen, to the sessions subscribed to its URI alone."""
        for session in list(self._subscribers.get(_uri(msg) or "", ())):
            await _deliver(session, msg)

    def _shared_subscription(self, session: "PerChatSession", msg: dict[str, Any]) -> bool:
        """Keep who holds *msg*'s subscription; whether the server need not be told.

        The daemon counts the copy's connection as one subscriber, so an unsubscribe
        goes to the server only when no other session of the copy holds the URI. The last
        holder stays one until the server answers (:meth:`_subscription_answered`).
        """
        uri = _uri(msg)
        if uri is None:
            return False
        held = self._subscribers.get(uri)
        if msg.get("method") == _SUBSCRIBE:
            # Past the count the daemon refuses the connection's next one, unheld here.
            if held is not None or len(self._subscribers) < _RESOURCE_SUBSCRIPTIONS_MAX_PER_STUB:
                self._subscribers.setdefault(uri, {}).setdefault(session, False)
            return False
        if held is None or not set(held) - {session}:
            return False
        held.pop(session, None)
        return True

    def _subscription_answered(
        self, session: "PerChatSession", msg: dict[str, Any], taken: bool
    ) -> None:
        """Drop *session*'s hold once its unsubscribe is taken, or its subscribe refused: a
        hold the server took before, or another subscribe still waits for, stays."""
        uri = _uri(msg)
        held = self._subscribers.get(uri) if uri is not None else None
        if uri is None or held is None or session not in held:
            return
        if msg.get("method") == _SUBSCRIBE:
            held[session] = held[session] or taken
            if held[session] or (uri, session) in self._subscribing.values():
                return
        elif not taken:
            return
        del held[session]
        if not held:
            del self._subscribers[uri]

    async def _release_unheld(self, virtual: Any, reply: dict[str, Any]) -> None:
        """*reply* settles a subscribe if it names one: refused, its session holds nothing by
        it; taken with no holder left, it is ended.

        Its sessions may leave (a cancel, a close) while the server has it, and the daemon
        lets a subscribe finish whatever its client does (``backend_stubs``).
        """
        inner = reply.get("id")
        asked = self._subscribing.pop(inner, None) if isinstance(inner, str) else None
        if asked is None:
            return
        uri, session = asked
        if session is not None:
            self._subscription_answered(session, _subscription(_SUBSCRIBE, uri), "result" in reply)
        if "result" in reply:
            await self._unsubscribe(virtual, uri)

    async def _unsubscribe(self, virtual: Any, uri: str) -> None:
        """End *uri* at the server unless a session holds it now, a new subscribe's included.

        Its answer names a request nothing waits for: :meth:`_answered` drops it.
        """
        if uri not in self._subscribers:
            release = _subscription(_UNSUBSCRIBE, uri)
            await virtual.send(dict(release, jsonrpc="2.0", id=self._next_id()))

    def _ask(self, owner: "PerChatSession", msg: dict[str, Any]) -> dict[str, Any]:
        """Keep the server's request *msg* as *owner*'s; the frame its client is given.

        The client sees an id of this copy's own, so its answer names the server that
        asked. A server that asks again under an id still open is not the one that
        asked first: its backend was replaced with no call in flight to say so.
        """
        key = (self.generation, _key(msg["id"]))
        earlier = self._owner_of.pop(key, None)
        if earlier is not None:
            self._void([earlier], "the MCP server asked again under its id")
        self._asks += 1
        client_id = f"kirocrew-per-chat-ask-{self._nonce}-{self.generation}-{self._asks}"
        self._owner_of[key] = _Asked(owner, msg["id"], client_id, str(msg.get("method"))[:128])
        asks_changed()
        out = dict(msg, id=client_id)
        params = msg.get("params")
        meta = params.get("_meta") if isinstance(params, dict) else None
        if isinstance(params, dict) and isinstance(meta, dict) and "relatedRequestId" in meta:
            # The call by the id its own client sent it under (:meth:`_owner_for`).
            call = owner.outstanding.get(str(meta["relatedRequestId"]))
            out["params"] = dict(params, _meta=dict(meta, relatedRequestId=call))
        return sized(out, frame_bytes(msg))

    def _new_server(self, why: str) -> None:
        """The server behind the copy changed: what the last one asked is void.

        Each request still open is cancelled to its session, so its client stops
        waiting on it; an answer that comes anyway names no open request
        (:meth:`answer`). The calls cleared from :attr:`orphaned` ran on that server.
        """
        self.generation += 1
        void = list(self._owner_of.values())
        self._owner_of.clear()
        self.orphaned.clear()
        self._barriers.clear()
        self._subscribing.clear()
        for inner in list(self._left):
            self.settle_left(inner)
        self._void(void, why)
        asks_changed()

    def _void(self, asked: list[_Asked], why: str) -> None:
        for each in asked:
            cancel = {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": each.client_id, "reason": why},
            }
            for dropped in each.owner.push(cancel):
                each.owner._refuse_dropped(dropped, "the client's event queue was full")

    def _server_cancelled(self, msg: dict[str, Any]) -> None:
        """The server cancelled a request it asked: to that request's session alone."""
        params = msg.get("params")
        if not isinstance(params, dict) or "requestId" not in params:
            return
        asked = self._owner_of.pop((self.generation, _key(params["requestId"])), None)
        if asked is None:
            return
        asks_changed()
        cancel = dict(msg, params=dict(params, requestId=asked.client_id))
        for dropped in asked.owner.push(cancel):
            asked.owner._refuse_dropped(dropped, "the client's event queue was full")

    def _take_asked(
        self, client_id: Any, owner: Optional["PerChatSession"] = None
    ) -> Optional[_Asked]:
        """Take the open request its client knows as *client_id* (asked of *owner*) off the table."""
        for key, asked in self._owner_of.items():
            if asked.client_id == client_id and owner in (None, asked.owner):
                del self._owner_of[key]
                asks_changed()
                return asked
        return None

    def _owner_for(self, msg: dict[str, Any]) -> Optional["PerChatSession"]:
        """The session a server request belongs to, or ``None`` when that cannot be told.

        One that names a call (``relatedRequestId``) goes to the session that made it: the
        daemon puts the id this copy sent the call under in place of the server's
        (``per_chat_copy.named_by_copy``), so any other name is a call that has ended. One
        that names none goes to the only live session, and to none while a closed
        session's call may still run at the server (:attr:`orphaned`), which may be its.
        """
        live = [s for s in self.sessions.values() if not s.closed]
        params = msg.get("params")
        meta = params.get("_meta") if isinstance(params, dict) else None
        related = meta.get("relatedRequestId") if isinstance(meta, dict) else None
        if related is not None:
            return next((s for s in live if str(related) in s.outstanding), None)
        return live[0] if len(live) == 1 and not self.orphaned else None

    async def _refuse(
        self,
        virtual: Any,
        msg: dict[str, Any],
        reason: str = "no session of this per-chat copy can be told to own it",
        code: int = -32601,
    ) -> None:
        """Answer a server request handed to no session, as a client without it would."""
        logger.warning("http_per_chat: %r sent %r; %s; refused", self.server, msg["method"], reason)
        error = {"code": code, "message": f"not delivered: {reason}"}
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
        """Send *session*'s request to the copy, starting it first; the answer in its own id.

        The call is the session's from here on, so a cancel or a close while the copy
        starts finds it (:attr:`PerChatSession.unsent`) and it is never sent.
        """
        own = _key(msg.get("id"))
        if any(_key(v) == own for k, v in session.outstanding.items() if k not in self._left):
            # As on a shared server (``http_front``): a call sent twice would run twice.
            return {"jsonrpc": "2.0", "id": msg.get("id"), "error": dict(ID_IN_FLIGHT)}
        inner = self._next_id()
        session.outstanding[inner] = msg.get("id")
        session.unsent.add(inner)
        try:
            return await self._forward(session, msg, inner)
        finally:
            session.unsent.discard(inner)
            if inner not in self._left:
                session.outstanding.pop(inner, None)

    async def _forward(
        self, session: "PerChatSession", msg: dict[str, Any], inner: str, resent: bool = False
    ) -> dict[str, Any]:
        if session.closed:  # its close found nothing of this call to take back
            return _unserved(msg, "the chat's session ended")
        failure = await self._ensure(session.open_virtual, session.admit)
        if inner not in session.unsent:
            return _unserved(msg, "request cancelled")
        session.unsent.discard(inner)
        if failure is not None:
            return _unserved(msg, failure)
        if self.closed:
            return _unserved(msg, "the chat's session ended")
        virtual = self.virtual
        if virtual is None or virtual.closed:
            return _unserved(msg, f"the MCP server {self.server!r} ended mid-call")
        method = str(msg.get("method"))
        stateful = method not in kas_mcp_lazy.STATELESS_REQUESTS
        if stateful:
            if session.state_lost:
                return self._state_lost_answer(session, msg)
            self.pinned = True
        if method in (_SUBSCRIBE, _UNSUBSCRIBE) and self._shared_subscription(session, msg):
            return {"jsonrpc": "2.0", "id": msg.get("id"), "result": {}}
        out = dict(msg, id=inner)
        token = _progress_token(msg)
        # A harness's token is the id of its tool call, which an approval is keyed by
        # (``backend_wire._carry_tool_call_id``): kept unless another call here holds it.
        named = token if isinstance(token, str) and token not in self._progress_to else inner
        if token is not None:
            self._progress_to[named] = (session, token)
            meta = dict(msg["params"]["_meta"], progressToken=named)
            out["params"] = dict(msg["params"], _meta=meta)
        callers = getattr(virtual, "request_callers", None)
        if callers is not None and session.caller is not None:
            callers[inner] = session.caller
        if method == _SUBSCRIBE and (uri := _uri(msg)) is not None:
            self._subscribing[inner] = uri, session
        self.last_activity = time.monotonic()
        try:
            asker = () if session.grant is None else (session.grant,)
            reply = await virtual.request(out, *asker)
        except ConnectionError:
            lost = f"the MCP server {self.server!r} ended mid-call, so {OUTCOME_UNKNOWN}"
            self._note_state_lost()
            if stateful and session.state_lost:
                session.told_state_lost()  # said here
                lost = f"{lost}. {STATE_GONE}"
            return _unserved(msg, lost)
        except asyncio.CancelledError:
            if not session.closed:
                self._left[inner] = session
                if stateful:
                    session.ran_stateful()  # nobody reads its answer, but it may have run
                if method == _UNSUBSCRIBE:
                    self._subscription_answered(session, msg, True)
            raise
        finally:
            if callers is not None:
                callers.pop(inner, None)
            self._progress_to.pop(named, None)
            self.last_activity = time.monotonic()
        if (asked := self._subscribing.pop(inner, None)) and reply.get("error") is CANCELLED:
            self._subscribing[inner] = asked[0], None  # the server's own answer is to come
        not_run = _not_run(virtual, reply)
        if not_run or _daemon_says(reply, _RESTARTED_PREFIX, *_SERVER_LOST_PREFIXES):
            self._note_state_lost()
            if not_run:
                if stateful and session.state_lost:
                    return self._state_lost_answer(session, msg)
                if self.running and not resent:
                    # Nothing of this session's is gone: the new process takes it.
                    session.unsent.add(inner)
                    return await self._forward(session, msg, inner, resent=True)
            elif stateful and session.state_lost:
                session.told_state_lost()  # said here
                said = f"{reply['error']['message']}. {STATE_GONE}"
                reply = dict(reply, error=dict(reply["error"], message=said))
        elif stateful:
            session.ran_stateful()
        if method in _LIST_METHODS:
            digest = _list_digest(reply)
            if digest is not None:
                self._note_given(method, _list_params(msg.get("params")), digest)
            await self._note_list(method, msg.get("params"), reply)
        elif method in (_SUBSCRIBE, _UNSUBSCRIBE):
            # The daemon finishes an unsubscribe its client cancelled (``backend_stubs``).
            ended = method == _UNSUBSCRIBE and reply.get("error") is CANCELLED
            self._subscription_answered(session, msg, ended or "result" in reply)
        elif method == "logging/setLevel" and "result" in reply:
            params = msg.get("params")
            self.log_level = params.get("level") if isinstance(params, dict) else None
        return dict(reply, id=msg.get("id"))

    def _note_state_lost(self) -> None:
        """The copy's process ended: each session with a call that ran on it is owed one notice.

        A session it only answered a handshake or lists had nothing there to lose.
        """
        for session in self.sessions.values():
            session.state_lost, session.stateful = session.state_lost or session.stateful, False

    def _state_lost_answer(self, session: "PerChatSession", msg: dict[str, Any]) -> dict[str, Any]:
        """The first call after the copy ended: not run, and why. The next one runs."""
        session.told_state_lost()
        logger.info("http_per_chat: %r restarted; its chat is told its state is gone", self.server)
        said = f"the MCP server {self.server!r} had stopped and was started again. {STATE_GONE}"
        return _error(msg.get("id"), f"{said} This call was not run.")

    def idle_stop_due(self, now: float) -> bool:
        """The launcher's rule (``kas_mcp_lazy.LazyServer.idle_stop_due``) for a copy."""
        return (
            self.running
            and not self.pinned
            and self._starting is None
            and not self._ensuring
            and (self._late is None or self._late.done())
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
        """The record's answer to a handshake or list request, when no copy runs.

        A running copy's server answers its own handshake: the record may hold what
        another chat's copy was told since, or nothing of one too large for it.
        """
        method = str(msg.get("method"))
        params = msg.get("params")
        if method == "initialize":
            if self.init_request is None:
                self.init_request = {k: v for k, v in msg.items() if k != "id"}
            result = None
            if self.running and params == self.init_request.get("params"):
                result = self.handshake or await self._running_handshake()
            if result is None:
                result = await asyncio.to_thread(
                    per_chat_record.recorded_handshake, self.record_key, method, params
                )
        elif method in _LIST_METHODS:
            result = await asyncio.to_thread(
                per_chat_record.recorded_list, self.record_key, method, params
            )
            if result is not None and not any(result.get(k) for k in _LISTED):
                # Nothing to call, so nothing would ever start the copy and ask again:
                # an empty list of a server with no tools is always its own answer.
                if method == "tools/list" or not await self._declares_tools():
                    return None
            unsupported = result is None and await asyncio.to_thread(
                per_chat_record.recorded_unsupported, self.record_key, method, params
            )
            if result is not None or unsupported:
                self._note_given(method, _list_params(params), _digest(result))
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

    async def _declares_tools(self) -> bool:
        """Whether the server's recorded handshake names tools, which a call may start."""
        params = (self.init_request or {}).get("params")
        told = await asyncio.to_thread(
            per_chat_record.recorded_handshake, self.record_key, "initialize", params
        )
        return "tools" in ((told or {}).get("capabilities") or {})

    async def _running_handshake(self) -> Any:
        """The running server's handshake answer, or ``None``. The daemon keeps it with the
        server and answers a repeat itself (``backend_handshake._handle_initialize``)."""
        try:
            again = dict(self.init_request or {}, id=self._next_id())
            return (await self.virtual.request(again)).get("result")
        except ConnectionError:
            return None

    def _note_given(self, method: str, params_json: str, digest: str) -> None:
        """Keep which answer this chat has to a list, or that it has one not kept."""
        if len(params_json) > per_chat_record.MAX_LIST_KEY_BYTES:
            self.unkept_lists.add(method)
            return
        self.given_lists.pop((method, params_json), None)
        self.given_lists[(method, params_json)] = digest
        while len(self.given_lists) > _MAX_GIVEN_LISTS:
            oldest = next(iter(self.given_lists))
            del self.given_lists[oldest]
            self.unkept_lists.add(oldest[0])

    async def send_to_copy(self, msg: dict[str, Any]) -> None:
        """A notification of the chat's, for the copy's server."""
        self.last_activity = time.monotonic()
        if msg.get("method") == "notifications/initialized":
            self.initialized_seen = True  # each later start tells its own server
        if self.running:
            await self.virtual.send(msg)

    async def answer(self, session: "PerChatSession", msg: dict[str, Any]) -> None:
        """*session*'s answer to a request the copy's server asked: to that server, in its id.

        One that names no open request (its server changed, or it was answered,
        refused or cancelled) or a request another session was asked reaches no
        server; the client is answered 202 either way.
        """
        asked = self._take_asked(msg.get("id"), session)
        if asked is None or not self.running:
            logger.info("http_per_chat: %r: an answer naming no open request; dropped", self.server)
            return
        self.last_activity = time.monotonic()
        await self.virtual.send(dict(msg, id=asked.server_id))

    async def refuse_asked(self, session: "PerChatSession", client_id: Any, why: str) -> None:
        """Answer the open request *session*'s client knows as *client_id*, as unread."""
        asked = self._take_asked(client_id, session)
        if asked is None:
            return
        logger.warning("http_per_chat: %r sent %r; %s; refused", self.server, asked.method, why)
        if not self.running:
            # A copy that is not running has no server left to answer.
            return
        self.last_activity = time.monotonic()
        error = {"code": _INTERNAL_ERROR, "message": f"not delivered: {why}"}
        await self.virtual.send({"jsonrpc": "2.0", "id": asked.server_id, "error": error})

    def session_closed(self, session: "PerChatSession") -> None:
        """*session* closed: each request it was asked is refused, each call it made cancelled.

        The calls stay :attr:`orphaned` until the server answers a ping sent after
        their cancels: a request it sent for one before it read the cancel comes
        before that answer, and no session is handed it.
        """
        for asked in [a for a in self._owner_of.values() if a.owner is session]:
            session._refuse_later(asked.client_id, "the MCP session closed")
        calls = set(session.outstanding) - session.unsent
        session.unsent.clear()  # none of these is sent (:meth:`forward`)
        virtual = self.virtual
        for inner in [inner for inner, left in self._left.items() if left is session]:
            del self._left[inner]  # cancelled below with the rest
        uris = []
        for uri in [uri for uri, held in self._subscribers.items() if session in held]:
            release = _subscription(_UNSUBSCRIBE, uri)
            if not self._shared_subscription(session, release):
                self._subscription_answered(session, release, True)
                uris.append(uri)
        if not (calls or uris) or not self.running:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # shortcut: no loop runs, so no copy can be written to from here.
            return
        self.orphaned |= calls
        task = loop.create_task(self._cancel_calls(virtual, self.generation, session, calls, uris))
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def _cancel_calls(
        self,
        virtual: Any,
        generation: int,
        session: "PerChatSession",
        calls: set[str],
        uris: list[str],
    ) -> None:
        """End at the server what *session* alone held: its subscriptions and its *calls*.

        The ping behind the cancels clears the calls (:attr:`orphaned`).
        """
        try:
            for uri in uris:
                await self._unsubscribe(virtual, uri)
            if not calls:
                return
            for inner in sorted(calls):
                if generation != self.generation or virtual.closed:
                    return
                if inner in session.outstanding:  # not answered since the close
                    cancel = {
                        "jsonrpc": "2.0",
                        "method": "notifications/cancelled",
                        "params": {"requestId": inner, "reason": "the MCP session closed"},
                    }
                    await virtual.send(cancel)
            if generation != self.generation or virtual.closed:
                return
            ping = self._next_id()
            self._barriers[_key(ping)] = calls
            await virtual.send({"jsonrpc": "2.0", "id": ping, "method": "ping"})
        except (ConnectionError, OSError):
            logger.debug("http_per_chat: %r closed before a closed session's cancels", self.server)

    def close(self) -> None:
        self.closed = True
        for session in list(self.sessions.values()):
            session.close()
        self._owner_of.clear()
        self.orphaned.clear()
        self._barriers.clear()
        if self.virtual is not None:
            self.virtual.close()
        if self._starting is not None:
            # A start still in flight: its connection ends now, and the start
            # keeps nothing once it resumes (:meth:`_abandon`).
            self._starting.close()
        if self._pump is not None:
            self._pump.cancel()
        if self._late is not None:
            self._late.cancel()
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
        self.events = EventQueue()
        #: The copy-side ids of this session's requests in flight -> its own ids.
        self.outstanding: dict[str, Any] = {}
        #: Those of them still waiting for the copy to start, not sent yet: a cancel or
        #: the close takes one off, and it never is (:meth:`PerChatCopy.forward`).
        self.unsent: set[str] = set()
        #: Whether a call of this session that can hold state ran on the copy now running,
        #: and whether that copy ended since with this session not told
        #: (:meth:`PerChatCopy._note_state_lost`).
        self.stateful = False
        self.state_lost = False
        #: Told when either changes what the next daemon should know (``http_front_carry``).
        self.on_state_changed: Callable[[], None] = lambda: None
        self.closed = False
        #: Set by :meth:`close`: wakes this session's GET streams (``http_front._next_event``).
        self.ended = asyncio.Event()
        self._on_close = on_close
        #: The grant's caller (``http_front._per_chat_session``): this session's calls
        #: are audited as sent by it, though forwarded as the copy's caller.
        self.caller: Any = None
        #: The grant whose rule each of this session's requests is sent under.
        self.grant: Any = None
        #: The grant's stub token: a hard stop of its session names it.
        self.stub_session_token = ""
        #: The grant's gate under the organization's sandbox rule, asked before the
        #: copy starts for this session (:meth:`PerChatCopy._ensure`).
        self.admit: Optional[Callable[[], Awaitable[Optional[str]]]] = None
        #: Refusals of the server requests queued at :meth:`close`, held until done.
        self._refusals: set[asyncio.Future[None]] = set()
        copy.sessions[self.session_id] = self

    def ran_stateful(self) -> None:
        """A call of this session that can hold state ran, or may have."""
        if not self.stateful:
            self.stateful = True
            self.on_state_changed()

    def told_state_lost(self) -> None:
        """The client reads now that its state is gone: no notice is owed."""
        self.state_lost = False
        self.on_state_changed()

    def push(self, msg: dict[str, Any]) -> list[dict[str, Any]]:
        """Queue *msg*; the server requests a full queue dropped for it, for the caller to refuse."""
        if self.closed:
            return []
        return [frame for frame in self.events.admit(msg) if is_ask(frame)]

    def _refuse_dropped(self, dropped: dict[str, Any], why: str) -> None:
        """Answer *dropped* when it is a server request, which this session's client never saw."""
        if is_ask(dropped):
            self._refuse_later(dropped["id"], why)

    def _refuse_later(self, client_id: Any, why: str) -> None:
        """Refuse the open request *client_id* from a task held until it is written."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # shortcut: no loop runs, so no copy can be written to from here.
            self.copy._take_asked(client_id, self)
            return
        task = loop.create_task(self._refuse_evicted({"id": client_id}, why))
        self._refusals.add(task)
        task.add_done_callback(self._refusals.discard)

    async def _refuse_evicted(self, evicted: dict[str, Any], why: str) -> None:
        """Answer a server request dropped unread, as :meth:`PerChatCopy._refuse`.

        Through :meth:`PerChatCopy.refuse_asked`, which answers only a request still
        open: one of a server since replaced is owed nothing.
        """
        try:
            await self.copy.refuse_asked(self, evicted["id"], why)
        except (ConnectionError, OSError):
            logger.debug("http_per_chat: %r closed before the refusal", self.server)

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if self.closed:
            return _unserved(msg, "the chat's session ended")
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
        failure = await self.copy._ensure(self.open_virtual, self.admit)
        if failure is not None and self.copy._failures == 1 and not stopping():
            # A first start lost (a config save between its sandbox pass and pin):
            # the engine drops a server whose handshake fails, so wait for the
            # copy's own next start, already scheduled, before answering.
            due = self.copy._retry_at  # another session's later failure does not move it
            while (left := due - time.monotonic()) > 0:
                await asyncio.sleep(left)  # a timer may fire up to the clock's grain early
            if self.closed:
                return _unserved(msg, "the chat's session ended")
            failure = await self.copy._ensure(self.open_virtual, self.admit)
        if failure is not None:
            return _unserved(msg, failure)
        answered = await self.copy.answer_from_record(msg)
        if answered is not None:
            return answered
        return _unserved(msg, f"the MCP server {self.server!r} gave no handshake answer")

    async def send(self, msg: dict[str, Any]) -> None:
        if self.closed:  # as ``http_front._VirtualSession`` answers
            raise ConnectionError("the MCP session is closed")
        if "method" not in msg:
            await self.copy.answer(self, msg)
            return
        params = msg.get("params")
        if (
            msg.get("method") == "notifications/cancelled"
            and isinstance(params, dict)
            and "requestId" in params
        ):
            # The copy runs this session's calls under its own ids (forward), so
            # a cancel names that id; one naming no call in flight is owed nothing.
            wanted = _key(params["requestId"])
            named = [k for k, v in self.outstanding.items() if _key(v) == wanted]
            # A call its client left may run under an id it used again: it means the later.
            inner = next((k for k in named if k not in self.copy._left), named[0] if named else "")
            if inner:
                await self._cancel(inner, msg)
            return
        await self.copy.send_to_copy(msg)

    async def _cancel(self, inner: str, msg: dict[str, Any]) -> None:
        """End the call *inner* by the client's cancel *msg*: not sent, or cancelled there."""
        if inner in self.unsent:
            self.unsent.discard(inner)
            return
        await self.copy.send_to_copy(dict(msg, params=dict(msg["params"], requestId=inner)))
        self.copy.settle_left(inner)  # a cancelled call gets no answer

    async def abort(self) -> int:
        """Cancel every call of this session still open; how many."""
        if self.closed:
            raise ConnectionError("the MCP session is closed")
        cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled"}
        calls = list(self.outstanding)
        for inner in calls:
            if inner in self.outstanding:  # not answered while the ones before were written
                await self._cancel(inner, dict(cancel, params={"reason": "session stopped"}))
        return len(calls)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.ended.set()
        self.copy.session_closed(self)
        self.copy.sessions.pop(self.session_id, None)
        self._on_close(self.session_id)


async def _deliver(session: PerChatSession, msg: dict[str, Any]) -> None:
    """Queue *msg* on *session*, then answer the server request it pushed out, if any.

    Awaited by the copy's relay, never left to a task: one refusal is in flight per
    copy, and a daemon end that stops reading stops the relay, then the copy's pump.
    """
    for evicted in session.push(msg):
        await session._refuse_evicted(evicted, "the client's event queue was full")


async def abort_session_calls(token: str, stubs: set[str]) -> int:
    """Cancel the calls the session of stub *token* has on any copy; how many.

    A copy's connection carries the token of the session that opened it and the calls of
    all, so each copy's is taken off *stubs*, whose every call the abort cancels.
    """
    cancelled = 0
    for copy in list(_COPIES.values()):
        for connection in (copy.virtual, copy._starting):  # a start may serve another session
            stubs.discard(getattr(connection, "stub_uuid", ""))
        for session in list(copy.sessions.values()):
            if session.stub_session_token == token:
                try:
                    cancelled += await session.abort()
                except (ConnectionError, OSError):
                    logger.debug("http_per_chat: %r ended before the abort", copy.server)
    return cancelled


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
