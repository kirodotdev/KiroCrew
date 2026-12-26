"""Resource subscriptions on a remote Streamable HTTP MCP server.

``rfc-mcp-resource-subscriptions.md`` §4.11. The stdio holder
(:mod:`kiro_crew.mcp_gateway.resource_holder`) is a stub on the gateway daemon,
and a ``url`` entry has no daemon backend, so this module speaks MCP Streamable
HTTP itself (:data:`PROTOCOL_VERSION`), from the Kiro Crew server process.

- :class:`RemoteResourceHolder` is one session's holder on one server, with the
  surface the service drives a stdio holder through and the same
  :class:`~kiro_crew.mcp_gateway.resource_holder.HolderListener`.
- Underneath, every holder on one (url, sign-in) borrows ONE :class:`_RemoteLink`,
  so one upstream MCP session and one listen stream serve every Crew session
  that subscribes there (a hosted server may cap sessions per person, §4.11.3).
  A URI is subscribed upstream once and unsubscribed when its last holder lets go.
- The bearer is one an edition mints for the url's exact endpoint through the
  ``PlatformContext.remote_sign_in`` seam (:mod:`kiro_crew.mcp_gateway.remote_sign_in`),
  else the one the url entry's own ``headersHelper`` prints. The holder never
  borrows the session engine's OAuth grant. Events are read by
  :mod:`kiro_crew.mcp_gateway.resource_holder_sse`.

What reaches the listener is a tracked URI only; nothing else a server sends is
acted on. No token or header value is logged, stored or put in a reason.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, Optional

from kiro_crew.mcp_gateway.backend_wire import _log_safe_identifier
from kiro_crew.mcp_gateway.resource_events_http import (
    EventStreams,
    _gap_resources,
    parse_event_uri,
)
from kiro_crew.mcp_gateway.resource_holder import (
    CAPACITY_RETRY_MAX_SECS,
    PAUSED_NOT_SUBSCRIBABLE,
    PING_INTERVAL_SECS,
    RECONNECT_DELAY_MAX_SECS,
    RECONNECT_DELAY_SECS,
    REQUEST_TIMEOUT_SECS,
    HolderListener,
    HolderNotLive,
    HolderPaused,
    bound_reason,
)
from kiro_crew.mcp_gateway.resource_holder_entry import (  # noqa: F401 -- re-exported
    EDITION_SIGN_IN_PREFIX,
    HELPER_SIGN_IN_PREFIX,
    RemoteEntry,
    _is_loopback_ip,
    classify_entry,
    entry_sign_in,
    sign_in_key,
)
from kiro_crew.mcp_gateway.resource_holder_net import (  # noqa: F401 -- re-exported
    _TRANSIENT_LOOKUP_ERRNOS,
    LISTEN_KEEPALIVE_IDLE_SECS,
    MAX_COOKIE_BYTES,
    MAX_COOKIES,
    AddressLookupUnavailable,
    _bounded_cookie_jar,
    _keep_alive,
    _resolve_or_unavailable,
    _timeout,
    note_retry_after,
    retry_after_left,
    vetted_connector,
)
from kiro_crew.mcp_gateway.resource_holder_sse import (  # noqa: F401 -- re-exported
    MAX_EVENT_BYTES,
    _is_event_stream,
    _sse_event,
    _sse_events,
    _sse_messages,
)

logger = logging.getLogger(__name__)

#: The protocol version the holder's own ``initialize`` asks for (§4.11.4).
PROTOCOL_VERSION = "2025-03-26"
#: Versions a server may answer with that speak Streamable HTTP with the
#: ``MCP-Protocol-Version`` header; any other answer pauses the holder.
SUPPORTED_PROTOCOL_VERSIONS = frozenset({"2025-03-26", "2025-06-18", "2025-11-25"})
#: ``clientInfo.name`` of the holder's ``initialize``.
CLIENT_NAME = "kirocrew-resource-holder"
#: Every method the holder may send (rfc-mcp-events §11.1): it never calls a tool.
#: ``events/stream`` goes out on its own POST in ``resource_events_http``.
ALLOWED_METHODS = frozenset(
    {
        "initialize",
        "notifications/initialized",
        "ping",
        "resources/subscribe",
        "resources/unsubscribe",
        "events/list",
        "notifications/cancelled",
    }
)
#: :attr:`HolderPaused.code` when there is no sign-in to present, or it was refused.
PAUSED_SIGN_IN_REQUIRED = "sign_in_required"
#: The pause codes of a cut holder whose session switched the server's tools off
#: (RFC mcp-events s7) or lacks its url entry now. Each equals the subscribe
#: refusal it maps to (``denied``, ``server_not_attached``).
PAUSED_TOOLS_DENIED = "denied"
PAUSED_ENTRY_GONE = "server_not_attached"
#: A stored access token this close to its ``expires_at`` is treated as expired.
TOKEN_EXPIRY_SKEW_SECS = 30.0


@dataclass(frozen=True)
class RemoteToken:
    """One bearer a token reader handed out. ``repr`` hides the token."""

    access_token: str
    #: Milliseconds since the epoch, 0 when the entry carries none.
    expires_at_ms: int
    #: Which bearer this is, so a re-read can tell a newer one apart.
    revision: str

    def __repr__(self) -> str:  # never print the bearer
        return f"RemoteToken(revision={self.revision!r}, expires_at_ms={self.expires_at_ms})"

    def expired(self, now: float, skew: float = TOKEN_EXPIRY_SKEW_SECS) -> bool:
        """Whether it expires within *skew* seconds of *now*: the early-refresh
        window for a cached bearer; ``skew=0`` asks whether it has expired."""
        return bool(self.expires_at_ms) and self.expires_at_ms / 1000.0 <= now + skew


#: Reads the current sign-in for one url; ``None`` when none is stored.
TokenReader = Callable[[], Awaitable[Optional[RemoteToken]]]
#: Vets the url once and answers a maker of aiohttp connectors pinned to the
#: vetted address, one per client session of a connect (§4.11.4).
ConnectorFactory = Callable[[str], Awaitable[Callable[[], Any]]]


@dataclass(frozen=True)
class RemoteTarget:
    """What a remote holder needs: whose holder, which server, which url."""

    session_key: str
    server: str
    url: str


def link_key(url: str, sign_in: str) -> str:
    """The registry key of the link a holder on *url* with sign-in *sign_in* shares.

    Only the scheme and host are case-folded: a path or query differing in case
    names another endpoint, so it gets another link.
    """
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url.strip())
    normalized = urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, parts.fragment)
    )
    return hashlib.sha256(f"{normalized}\x00{sign_in}".encode("utf-8")).hexdigest()


class SignInInProgress(ConnectionError):
    """The sign-in cannot be had right now (a mint failed for a moment).

    Raised by a token reader instead of answering ``None``: the sign-in is not
    gone, so a holder withholds the bearer, backs off and reads again rather
    than pausing.
    """


class _SessionEnded(Exception):
    """The server answered 404 for the session id: start a new session."""


class _Throttled(Exception):
    """429/503 with a wait the server named."""

    def __init__(self, status: int, wait: float) -> None:
        super().__init__(f"the server answered {status}")
        self.wait = wait


class _Unauthorized(Exception):
    """401: the bearer was not accepted. *revision* is the one the request sent."""

    def __init__(self, revision: str = "") -> None:
        super().__init__(revision)
        self.revision = revision


class SessionNotLive(LookupError):
    """An entry lookup for a chat that is open but has no live runtime (idle or
    evicted). Not "the entry is gone": a holder keeps what it holds."""


class _Withdrawn(Exception):
    """A request not sent again: whoever asked for it left the link meanwhile."""


def _retry_after(value: Optional[str]) -> float:
    """``Retry-After`` as seconds from now: delay-seconds or an HTTP date, capped."""
    try:
        wait = float(value or "")
    except ValueError:
        from email.utils import parsedate_to_datetime

        try:
            when = parsedate_to_datetime(value or "")
        except (TypeError, ValueError, IndexError):
            return 0.0
        if when is None or when.tzinfo is None:
            return 0.0
        wait = when.timestamp() - time.time()
    if not math.isfinite(wait) or wait <= 0:
        return 0.0
    return min(wait, CAPACITY_RETRY_MAX_SECS)


class _RemoteLink:
    """One upstream MCP session on one url, shared by every holder on it."""

    def __init__(
        self,
        key: str,
        url: str,
        server: str,
        tokens: TokenReader,
        connector: ConnectorFactory,
        *,
        ping_interval_secs: float,
        reconnect_delay_secs: float,
        on_empty: Callable[["_RemoteLink"], None],
    ) -> None:
        self.key = key
        self.url = url
        self.server = server
        self._tokens = tokens
        on_drop = getattr(tokens, "on_drop", None)
        if callable(on_drop):
            on_drop(self._cut_owner)
        self._connector = connector
        self._ping_interval = ping_interval_secs
        self._reconnect_delay = reconnect_delay_secs
        self._on_empty = on_empty
        #: URI -> the holders tracking it; subscribed upstream while non-empty.
        self._refs: dict[str, set[RemoteResourceHolder]] = {}
        self._holders: set[RemoteResourceHolder] = set()
        self._session_id = ""
        #: The version the server chose in ``initialize``; sent on every later request.
        self._protocol_version = ""
        #: Events skipped as over :data:`MAX_EVENT_BYTES` on this link.
        self.dropped_oversize = 0
        #: Set by the listen stream once its status and content type are good.
        self._listening = asyncio.Event()
        #: The least wait before the next connect a server asked for (``Retry-After``).
        self._retry_floor = 0.0
        self._token: Optional[RemoteToken] = None
        #: Whether this refusal streak already used its one fresh bearer.
        self._fresh_retry_spent = False
        self._posts: Any = None
        #: The current connect's maker of pinned connectors.
        self._make_connector: Optional[Callable[[], Any]] = None
        #: The current connect's cookie jar, shared by all of its clients.
        self._cookies: Any = None
        self._next_id = 0
        self._live = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._joins: set["asyncio.Future[None]"] = set()
        #: Held across each refcount change and its upstream call, so a subscribe
        #: and an unsubscribe of one URI never cross on the wire.
        self._ops = asyncio.Lock()
        #: Set to end the live session at once, so the run loop reconnects,
        #: re-subscribes every ref and reports a gap.
        self._kick = asyncio.Event()
        #: Whether the current connect reached live, for the backoff.
        self._went_live = False
        #: URIs the current upstream session has accepted a subscribe for.
        self._upstream: set[str] = set()
        #: Per URI, the holders whose subscribe is unanswered, and what arrived for
        #: it meanwhile: ``""`` nothing, ``"updated"``, or ``"gap"`` (an event
        #: skipped unread, which outranks an update).
        self._pending: dict[str, dict[RemoteResourceHolder, str]] = {}
        self._gap_pending = False
        #: Holders taken off the link whose pause is not saved yet, each with the
        #: pause (reason, code) its cut saves.
        self._leaving: dict[RemoteResourceHolder, tuple[str, str]] = {}
        #: Holders taken off the link whose URIs are not released upstream yet.
        self._to_release: set[RemoteResourceHolder] = set()
        self._finishing: Optional["asyncio.Future[None]"] = None
        #: The request client's one send at a time (:meth:`_post`).
        self._send_slot = asyncio.Lock()
        #: Set when a live request's fresh bearer was refused too: the run loop
        #: pauses the link sign_in_required instead of connecting again.
        self._auth_exhausted = ""
        #: The SEP-3415 event keys among the refs, each on its own stream.
        self._events = EventStreams(self)
        #: Set at ``initialize``: whether the server declared ``resources.subscribe``.
        self._resources_subscribable = False
        self.paused_reason = ""
        self.paused_code = ""
        self.last_failure = ""

    # -- membership ----------------------------------------------------------

    def attach(self, holder: "RemoteResourceHolder") -> None:
        new = [uri for uri in holder._uris if not self._refs.get(uri)]
        self._holders.add(holder)
        for uri in holder._uris:
            self._refs.setdefault(uri, set()).add(holder)
        if self._task is None or self._task.done():
            if holder._resumed:
                self._gap_pending = True
            self.paused_reason = self.paused_code = ""
            self._task = asyncio.create_task(self._run(), name=f"mcp-remote-link-{self.server}")
        elif self._live.is_set():
            # Joining a live session: subscribe what nobody held yet, and tell a
            # restored holder what it may have missed. Not live: the next
            # connect subscribes every ref and reports the gap.
            join = asyncio.ensure_future(self._join(holder, new))
            self._joins.add(join)
            join.add_done_callback(self._joins.discard)
        elif holder._resumed:
            self._gap_pending = True

    async def detach(self, holder: "RemoteResourceHolder", *, quiet: bool = False) -> None:
        """Take *holder* off the link. *quiet* (every holder is going, as when the
        service closes) drops its refs with nothing sent."""
        self._holders.discard(holder)
        self._leaving.pop(holder, None)
        self._unwatch(holder)
        if quiet and self._holders:
            for uri in list(holder._uris):
                if self._drop_ref(holder, uri):
                    self._events.stop(uri)  # its stream ends with the session
            return
        if not self._holders:
            # The last holder: ending the session drops every subscription at once,
            # so no unsubscribe goes out per URI (a shutdown with many waits on none).
            for uri in list(holder._uris):
                if self._drop_ref(holder, uri):
                    self._events.stop(uri)  # its stream ends with the session
            self._on_empty(self)
            await self.close()
            return
        for uri in list(holder._uris):
            await self.release(holder, uri)

    @property
    def is_live(self) -> bool:
        return self._live.is_set()

    async def wait_live(self, timeout: float) -> None:
        live = asyncio.ensure_future(self._live.wait())
        task = self._task
        waiters: set[Any] = {live}
        if task is not None:
            waiters.add(task)
        try:
            await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            live.cancel()

    # -- requests ------------------------------------------------------------

    def _headers(self, *, accept: str) -> dict[str, str]:
        headers = {"Accept": accept, "Content-Type": "application/json"}
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token.access_token}"
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        return headers

    def _throttled_for(self, wait: float) -> None:
        """The server asked for *wait* seconds without requests: this link reconnects
        no sooner, and neither does one a later subscribe opens on the same key."""
        self._retry_floor = max(self._retry_floor, wait)
        note_retry_after(self.key, wait)

    def _may_send(self) -> None:
        """Nothing goes out during a wait the server asked for on this key, nor with
        no bearer (its renewal failed): the session unwinds to the run loop instead."""
        if left := retry_after_left(self.key):
            raise _Throttled(429, left)
        if self._token is None:
            raise ConnectionError("the session has no bearer to present")

    def _sent_revision(self) -> str:
        """The revision of the bearer a request built now presents."""
        return self._token.revision if self._token is not None else ""

    def _check_status(self, status: int, headers: Any, sent: str = "") -> None:
        if status == 404 and self._session_id:
            raise _SessionEnded()
        if status == 401:
            raise _Unauthorized(sent)
        if status in (429, 503):
            wait = _retry_after(headers.get("Retry-After"))
            note_retry_after(self.key, wait)  # as it arrives: the teardown honours it
            raise _Throttled(status, wait)
        if 300 <= status < 400:
            raise HolderPaused(
                bound_reason(
                    f"{self.server!r} answered a redirect (HTTP {status}); redirects are not followed"
                )
            )
        if status >= 400:
            raise ConnectionError(f"the server answered HTTP {status}")

    async def _post(self, frame: dict[str, Any]) -> Optional[dict[str, Any]]:
        """POST one message; the JSON-RPC answer for a request, ``None`` for a notification.

        One at a time on the session's request client (its one pinned connection),
        and the server's wait is checked once this one holds the send slot: a
        request queued behind one that heard a ``Retry-After`` is not sent.
        """
        method = frame.get("method")
        if method is not None and method not in ALLOWED_METHODS:
            raise ValueError("the remote holder does not send this method")
        async with self._send_slot:
            return await self._post_now(frame)

    async def _post_now(self, frame: dict[str, Any]) -> Optional[dict[str, Any]]:
        session = self._posts
        if session is None:
            raise ConnectionError("the link has no open session")
        self._may_send()
        sent = self._sent_revision()
        async with session.post(
            self.url,
            data=json.dumps(frame),
            headers=self._headers(accept="application/json, text/event-stream"),
            allow_redirects=False,
            timeout=_timeout(REQUEST_TIMEOUT_SECS),
        ) as resp:
            self._check_status(resp.status, resp.headers, sent)
            sid = resp.headers.get("Mcp-Session-Id")
            if sid and not self._session_id:
                self._session_id = sid
            if "id" not in frame or "method" not in frame:
                return None
            if _is_event_stream(resp.headers):
                async for event in _sse_events(resp.content, self._lost_oversize):
                    # Every message of the event the answer is in is dispatched
                    # first: a batch may carry an update after the answer.
                    answer: Optional[dict[str, Any]] = None
                    for msg in event:
                        if answer is None and msg.get("id") == frame["id"] and "method" not in msg:
                            answer = msg
                        else:
                            await self._dispatch(msg)
                    if answer is not None:
                        return answer
                raise ConnectionError(f"{frame['method']} stream ended without an answer")
            body = bytearray()
            async for chunk in resp.content.iter_any():
                body += chunk
                if len(body) > MAX_EVENT_BYTES:
                    raise ConnectionError(f"{frame['method']} answer is too large")
            try:
                msg = json.loads(bytes(body).decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError) as exc:
                raise ConnectionError(f"{frame['method']} answer is not JSON") from exc
            if not isinstance(msg, dict):
                raise ConnectionError(f"{frame['method']} answer is not an object")
            if msg.get("id") != frame["id"] or "method" in msg:
                # Not this request's answer: nothing it says confirms the request.
                raise ConnectionError(f"{frame['method']} answer does not match its request")
            return msg

    async def request(self, method: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        self._next_id += 1
        frame: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": f"kc-remote-{self._next_id}",
            "method": method,
        }
        if params is not None:
            frame["params"] = params
        reply = await self._post(frame)
        assert reply is not None
        return reply

    # -- subscriptions -------------------------------------------------------

    async def _request_fresh_on_401(
        self,
        method: str,
        params: Optional[dict[str, Any]] = None,
        *,
        still_wanted: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """:meth:`request`, and once more with a fresh bearer when the server refuses
        this one (``401``): a bearer that expired between pings is renewed in place.

        Reading the fresh bearer may drop the session that asked (its entry changed):
        when *still_wanted* then answers False, nothing is sent again (:class:`_Withdrawn`).
        """
        return await self._fresh_on_401(lambda: self.request(method, params), still_wanted)

    async def _fresh_on_401(
        self,
        send: Callable[[], Awaitable[dict[str, Any]]],
        still_wanted: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """*send*, and once more with a fresh bearer when the server refuses this one."""
        try:
            return await send()
        except _Unauthorized as exc:
            used = exc.revision  # the one sent: a newer cached bearer is kept
            refused = getattr(self._tokens, "refused", None)
            if callable(refused):
                refused(used)
            self._token = await self._read_token()
            if still_wanted is not None and not still_wanted():
                raise _Withdrawn() from None
            if self._token.revision != used:
                try:
                    return await send()
                except _Unauthorized:
                    pass
            self._auth_exhausted = (
                f"{self.server!r} did not accept its sign-in, and a fresh one was refused "
                "too; subscribe again once it is signed in"
            )
            self._kick.set()
            raise HolderPaused(self._auth_exhausted, PAUSED_SIGN_IN_REQUIRED) from None

    def _held(self) -> set[str]:
        """The URIs some holder on the link still refs (a cut can leave a ref set empty)."""
        return {uri for uri, holders in self._refs.items() if holders}

    def _left(self, holder: "RemoteResourceHolder") -> bool:
        """Whether *holder* is off this link now (it left for another sign-in)."""
        return holder not in self._holders

    async def subscribe(self, holder: "RemoteResourceHolder", uri: str) -> dict[str, Any]:
        async with self._ops:
            if not self._live.is_set():
                raise HolderNotLive("the remote holder has no live session")
            if self._left(holder):
                raise HolderNotLive("this session's sign-in for the server changed")
            if uri in self._upstream and (
                parse_event_uri(uri) is None or self._events.running(uri)
            ):
                # The current upstream session already confirmed this URI.
                self._refs.setdefault(uri, set()).add(holder)
                return {"jsonrpc": "2.0", "result": {}}
            # A server may send the first update before the subscribe's answer: it
            # is held for the pending holder and reported once the answer accepts.
            held = self._pending.setdefault(uri, {})
            held[holder] = ""
            try:
                reply = await self._hold_uri(
                    uri,
                    fresh_on_401=True,
                    still_wanted=lambda: not self._left(holder),
                )
            except _Withdrawn:
                raise HolderNotLive("this session's sign-in for the server changed") from None
            except BaseException as exc:
                # The server may have applied it: a new session starts from the
                # refs, no sooner than a wait the server named.
                if isinstance(exc, _Throttled):
                    self._throttled_for(exc.wait)
                self._kick.set()
                raise
            finally:
                arrived = held.pop(holder, "")
                if not held:
                    self._pending.pop(uri, None)
            if "result" in reply and self._left(holder):
                # It left while the answer was on its way: no ref, and nothing held
                # upstream for it (a new session starts from the refs alone).
                if not self._refs.get(uri):
                    self._kick.set()
                raise HolderNotLive("this session's sign-in for the server changed")
            ended = self._events.ended.pop(uri, None)
            if ended is not None and "result" in reply:
                # The stream was ended between its first answer and this ref.
                reply = {"jsonrpc": "2.0", "error": {"code": -32602, "message": ended}}
            if "result" in reply:
                self._upstream.add(uri)
                self._refs.setdefault(uri, set()).add(holder)
                owed = uri in self._events.gap_owed
                self._events.gap_owed.discard(uri)
                if owed or arrived == "gap":
                    holder._listener.on_gap([uri])
                elif arrived:
                    holder._listener.on_update(uri)
            elif "error" not in reply:
                self._kick.set()
                raise ConnectionError("resource subscribe reply did not contain a result")
            return reply

    async def release(self, holder: "RemoteResourceHolder", uri: str) -> None:
        try:
            await self._ops.acquire()
        except asyncio.CancelledError:
            # Cancelled before the upstream call: drop the ref anyway, and start
            # over from the refs if that leaves the URI held upstream by no one.
            if self._drop_ref(holder, uri):
                if parse_event_uri(uri) is not None:
                    req_id = self._events.stop(uri)
                    if req_id is not None:
                        # Not awaited (the caller is cancelled): the server frees the slot.
                        self._events.cancel_upstream_soon(req_id, "unsubscribed")
                else:
                    self._kick.set()
            raise
        try:
            if not self._drop_ref(holder, uri):
                return
            if parse_event_uri(uri) is not None:
                await self._end_event_stream(uri)
                return
            if not self._live.is_set():
                return
            try:
                reply = await self._request_fresh_on_401("resources/unsubscribe", {"uri": uri})
            except BaseException as exc:
                # Unconfirmed (a timeout, the caller's cancel): start over from the
                # refs, no sooner than a wait the server named.
                if isinstance(exc, _Throttled):
                    self._throttled_for(exc.wait)
                self._kick.set()
                if not isinstance(exc, Exception):
                    raise
                logger.info("remote holder: unsubscribe was not answered: %s", type(exc).__name__)
                return
            if "result" not in reply:
                # The server may still hold it: start over from the refs alone.
                self._kick.set()
        finally:
            self._ops.release()

    def _drop_ref(self, holder: "RemoteResourceHolder", uri: str) -> bool:
        """Drop *holder*'s ref on *uri*; whether that was the URI's last one."""
        holders = self._refs.get(uri)
        if holders is None:
            return False
        holders.discard(holder)
        if holders:
            return False
        del self._refs[uri]
        self._upstream.discard(uri)
        return True

    async def _hold_uri(
        self,
        uri: str,
        *,
        fresh_on_401: bool = False,
        still_wanted: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        """Subscribe *uri* upstream: an event key opens its stream, any other URI subscribes
        (with *fresh_on_401*, once more on a fresh bearer the server refused)."""
        if parse_event_uri(uri) is not None:
            if fresh_on_401:
                # Its listing and its first stream request renew a refused bearer too.
                return await self._fresh_on_401(lambda: self._events.start(uri), still_wanted)
            return await self._events.start(uri)
        if not self._resources_subscribable:
            message = f"{self.server!r} does not declare resources.subscribe"
            return {"jsonrpc": "2.0", "error": {"code": -32601, "message": message}}
        if fresh_on_401:
            return await self._request_fresh_on_401(
                "resources/subscribe", {"uri": uri}, still_wanted=still_wanted
            )
        return await self.request("resources/subscribe", {"uri": uri})

    async def _end_event_stream(self, uri: str) -> None:
        """Stop *uri*'s stream and tell the server, so it frees the stream's slot."""
        req_id = self._events.stop(uri)
        if req_id is not None:
            await self._events._cancel_upstream(req_id, "unsubscribed")

    async def _join(self, holder: "RemoteResourceHolder", uris: list[str]) -> None:
        try:
            async with self._ops:
                for uri in uris:
                    if not self._live.is_set():
                        return  # the next connect subscribes it and reports the gap
                    if not self._refs.get(uri):
                        continue  # whoever held it left the link: nothing to subscribe
                    try:
                        reply = await self._hold_uri(
                            uri,
                            fresh_on_401=True,
                            # Awaited within this iteration, so it reads this uri.
                            still_wanted=lambda: bool(self._refs.get(uri)),  # noqa: B023
                        )
                    except _Withdrawn:
                        continue
                    if "error" in reply:
                        await self._refuse_uri(uri, reply)
                    elif "result" in reply:
                        self._upstream.add(uri)
                    else:
                        raise ConnectionError("resource subscribe reply did not contain a result")
            # A holder whose every URI the server refused keeps no pin.
            if await self._retire_empty():
                return
            if holder._resumed and holder in self._holders:
                _gap_resources(holder)
        except Exception as exc:  # noqa: BLE001 - reconnect: it re-subscribes and reports the gap
            logger.info("remote holder: a joining subscribe failed: %s", type(exc).__name__)
            if isinstance(exc, _Throttled):
                self._throttled_for(exc.wait)
            if holder._resumed:
                self._gap_pending = True
            self._kick.set()

    # -- the session ---------------------------------------------------------

    async def _read_token(self) -> RemoteToken:
        try:
            return self._usable(await self._tokens())
        except BaseException:
            # Nothing cached outlives a read that cannot present one (the
            # session's DELETE included).
            self._token = None
            raise

    def _usable(self, token: Optional[RemoteToken]) -> RemoteToken:
        if token is None:
            raise HolderPaused(
                f"{self.server!r} has no sign-in this build can present",
                PAUSED_SIGN_IN_REQUIRED,
            )
        # The reader already renewed inside its early-refresh window; a bearer it
        # hands over is refused only once it has actually expired.
        if token.expired(time.time(), skew=0.0):
            raise HolderPaused(
                f"the sign-in for {self.server!r} has expired and could not be renewed",
                PAUSED_SIGN_IN_REQUIRED,
            )
        return token

    async def _run(self) -> None:
        import aiohttp

        from kiro_crew.link_unfurl import UnfurlRejected

        delay = self._reconnect_delay
        try:
            while self._holders:
                # A wait a server asked on this key (of this link, an earlier one, or
                # a teardown's DELETE) holds before every connect, a quick one too.
                if left := retry_after_left(self.key):
                    await asyncio.sleep(left)
                    continue
                retry_token = False
                self._went_live = False
                if self._auth_exhausted:
                    reason, self._auth_exhausted = self._auth_exhausted, ""
                    if await self._pause_all(reason, PAUSED_SIGN_IN_REQUIRED):
                        return
                try:
                    await self._session_once(aiohttp)
                except HolderPaused as paused:
                    self._auth_exhausted = ""  # this pause is that refusal's, read once
                    if await self._pause_all(str(paused), paused.code):
                        return
                    # A pause that could not be saved is tried again on the next connect.
                    self.last_failure = "a pause could not be saved"
                except _SessionEnded:
                    self.last_failure = "the server ended the MCP session"
                    if self._went_live:
                        # A session that ran was ended (idle, lifetime): start again
                        # at once. One that never went live backs off below.
                        self._gap_pending = True
                        delay = self._reconnect_delay
                        continue
                except _Unauthorized as exc:
                    used = exc.revision  # the one sent, not one refreshed since
                    # One fresh bearer per refusal: a fresh one refused again pauses.
                    retried, self._fresh_retry_spent = self._fresh_retry_spent, True
                    refused = getattr(self._tokens, "refused", None)
                    if callable(refused) and not retried:
                        refused(used)
                    try:
                        fresh = None if retried else await self._tokens()
                    except SignInInProgress:
                        # The sign-in cannot be had right now: back off and read again.
                        self.last_failure = "the sign-in cannot be read right now"
                        self._fresh_retry_spent = retried
                        fresh = None
                        signing_in = True
                    else:
                        signing_in = False
                    if signing_in:
                        pass
                    elif fresh is None or fresh.revision == used:
                        if await self._pause_all(
                            f"{self.server!r} did not accept its sign-in, and a fresh one "
                            "was refused too; subscribe again once it is signed in",
                            PAUSED_SIGN_IN_REQUIRED,
                        ):
                            return
                    else:
                        retry_token = True
                except _Throttled as exc:
                    self.last_failure = str(exc)
                    self._throttled_for(exc.wait)
                except (
                    OSError,
                    ConnectionError,
                    asyncio.TimeoutError,
                    ValueError,
                    # A dropped connection or a cut response body (aiohttp's own
                    # error types are none of the above).
                    aiohttp.ClientError,
                    # A lookup that failed for a moment (no network after a wake)
                    # must not pause: the subscribe already vetted this url.
                    UnfurlRejected,
                    AddressLookupUnavailable,
                ) as exc:
                    self.last_failure = bound_reason(str(exc) or type(exc).__name__)
                    logger.info(
                        "remote holder on %r lost its session: %s",
                        _log_safe_identifier(self.server),
                        type(exc).__name__,
                    )
                except Exception as exc:  # noqa: BLE001 - a fault pauses, never ends silently
                    if await self._pause_all(
                        bound_reason(f"the remote holder failed: {type(exc).__name__}")
                    ):
                        return
                self._gap_pending = True
                if self._went_live:
                    delay = self._reconnect_delay
                # A server's Retry-After is a floor the ordinary backoff never undercuts.
                wait, self._retry_floor = max(delay, self._retry_floor), 0.0
                if not retry_token:
                    await asyncio.sleep(wait)
                    delay = min(delay * 2, RECONNECT_DELAY_MAX_SECS)
        finally:
            self._live.clear()

    async def _session_once(self, aiohttp: Any) -> None:
        self._session_id = ""
        self._protocol_version = ""
        self._upstream.clear()
        self._kick.clear()
        self._listening.clear()
        self._token = await self._read_token()
        await self._leave_dropped()
        # One vet per connect; each client session gets its own pinned connector.
        make_connector = await self._connector(self.url)
        self._make_connector = make_connector
        # One cookie jar per upstream session, shared by its clients: a server's
        # replica-affinity cookie set at initialize then rides the listen GET and
        # every answer too. Each client keeps its own pinned connector.
        self._cookies = _bounded_cookie_jar(aiohttp)
        posts = aiohttp.ClientSession(connector=make_connector(), cookie_jar=self._cookies)
        stream: Any = None
        self._posts = posts
        listen: Optional[asyncio.Task[None]] = None
        pinger: Optional[asyncio.Task[None]] = None
        kicked: Optional[asyncio.Task[bool]] = None
        try:
            stream = aiohttp.ClientSession(connector=make_connector(), cookie_jar=self._cookies)
            await self._initialize()
            listen = asyncio.create_task(self._listen(stream))
            # Live only once the listen stream is open: notifications arrive there alone.
            ready = asyncio.create_task(self._listening.wait())
            try:
                await asyncio.wait(
                    {listen, ready},
                    timeout=REQUEST_TIMEOUT_SECS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                ready.cancel()
            if listen.done():
                await listen
                raise ConnectionError("the listen stream ended before it opened")
            if not self._listening.is_set():
                raise asyncio.TimeoutError("the listen stream did not open")
            # Until every ref is confirmed: a holder may attach while these await.
            #: What this session's server holds. Refs may be added (a holder
            #: attaching) or dropped (a release, which sends nothing while not
            #: live) during any await below, so the two are reconciled until they
            #: match, and the link goes live with no await after the last check.
            confirmed: set[str] = set()
            while True:
                # In ref order, so restores go out in the order URIs were taken.
                for uri in [u for u, held in self._refs.items() if held and u not in confirmed]:
                    if not self._refs.get(uri):
                        continue  # released while an earlier POST was answered
                    reply = await self._hold_uri(uri)
                    if "error" in reply:
                        await self._refuse_uri(uri, reply)
                    elif "result" not in reply:
                        raise ConnectionError("resource subscribe reply did not contain a result")
                    else:
                        confirmed.add(uri)
                for uri in [u for u in confirmed if not self._refs.get(u)]:
                    if parse_event_uri(uri) is not None:
                        await self._end_event_stream(uri)
                    else:
                        reply = await self.request("resources/unsubscribe", {"uri": uri})
                        if "result" not in reply:
                            # The server may still hold it: a new session starts
                            # from the remaining refs alone.
                            raise ConnectionError("a cleanup unsubscribe was not confirmed")
                    confirmed.discard(uri)
                if await self._retire_empty():
                    return
                if confirmed == self._held():
                    break
            self._upstream = set(confirmed)
            self.last_failure = ""
            self._went_live = True
            self._fresh_retry_spent = False  # an accepted bearer earns the next retry
            self._live.set()
            if self._gap_pending:
                self._gap_pending = False
                for holder in list(self._holders):
                    _gap_resources(holder)
            pinger = asyncio.create_task(self._ping_loop())
            kicked = asyncio.create_task(self._kick.wait())
            done, _ = await asyncio.wait(
                {listen, pinger, kicked}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                if task is not kicked:
                    await task
            if kicked in done:
                raise ConnectionError("the session was restarted to re-subscribe")
            raise ConnectionError("the listen stream ended")
        finally:
            self._live.clear()
            # The session's DELETE below ends the streams server-side.
            await self._events.stop_all()
            self._posts = None
            self._make_connector = None
            children = [t for t in (listen, pinger, kicked) if t is not None]
            for child in children:
                if not child.done():
                    child.cancel()
            try:
                await asyncio.gather(*children, return_exceptions=True)
                if self._session_id and self._token is not None:
                    await self._end_upstream(posts)
            finally:
                # Closed even when this teardown is cancelled (the last holder left).
                try:
                    await posts.close()
                finally:
                    if stream is not None:
                        await stream.close()

    async def _end_upstream(self, posts: Any) -> None:
        """DELETE the session so the server frees its slot at once; best effort,
        and never during a wait the server asked for (its own answer's wait kept)."""
        if retry_after_left(self.key):
            return  # the server asked for no requests now; it ends the session itself
        try:
            async with posts.delete(
                self.url,
                headers=self._headers(accept="application/json"),
                allow_redirects=False,
                timeout=_timeout(5.0),
            ) as resp:
                if resp.status in (429, 503):
                    note_retry_after(self.key, _retry_after(resp.headers.get("Retry-After")))
        except Exception:  # noqa: BLE001 - the server ends an idle session itself
            pass

    async def _initialize(self) -> None:
        reply = await self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": "1"},
            },
        )
        if "error" in reply:
            raise HolderPaused(bound_reason(f"{self.server!r} refused initialize"))
        result = reply.get("result")
        version = result.get("protocolVersion") if isinstance(result, dict) else None
        if version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise HolderPaused(
                bound_reason(
                    f"{self.server!r} chose an MCP protocol version the holder does not speak"
                ),
                PAUSED_NOT_SUBSCRIBABLE,
            )
        self._protocol_version = str(version)
        capabilities = result.get("capabilities") if isinstance(result, dict) else None
        self._events.new_session(capabilities)
        resources = capabilities.get("resources") if isinstance(capabilities, dict) else None
        self._resources_subscribable = isinstance(resources, dict) and bool(
            resources.get("subscribe")
        )
        # A server with events and no resource subscriptions holds event keys only.
        if not self._resources_subscribable and not self._events.declared:
            raise HolderPaused(
                f"{self.server!r} does not declare resources.subscribe", PAUSED_NOT_SUBSCRIBABLE
            )
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def _listen(self, stream: Any) -> None:
        self._may_send()
        sent = self._sent_revision()
        async with stream.get(
            self.url,
            headers=self._headers(accept="text/event-stream"),
            allow_redirects=False,
            timeout=_timeout(None),
        ) as resp:
            listen_less = resp.status == 405 and self._events.declared
            if listen_less and self._resources_subscribable:
                # Resource updates arrive only on the listen stream, so with none a
                # resource URI is refused locally; event keys hold their own POSTs.
                self._resources_subscribable = False
            if resp.status == 405 and not listen_less:
                raise HolderPaused(
                    f"{self.server!r} offers no listen stream (GET answered 405)",
                    PAUSED_NOT_SUBSCRIBABLE,
                )
            if not listen_less:
                self._check_status(resp.status, resp.headers, sent)
                if not _is_event_stream(resp.headers):
                    raise HolderPaused(
                        f"{self.server!r} answered the listen request without an event stream",
                        PAUSED_NOT_SUBSCRIBABLE,
                    )
                # A quiet listen stream has no read deadline, so a half-open one (a
                # NAT or proxy idle kill, a sleep) is found by TCP keepalive instead,
                # which also keeps such a NAT mapping from idling out.
                _keep_alive(resp)
                self._listening.set()
                async for msg in _sse_messages(resp.content, self._lost_oversize):
                    await self._dispatch(msg)
                return
        # An events-only server: each event stream is its own POST, so the session
        # needs no listen stream. This task stands in for it until the session ends.
        self._listening.set()
        await asyncio.Event().wait()

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(self._ping_interval)
            # Re-read first: a renewed bearer rides this ping.
            self._token = await self._read_token()
            await self._leave_dropped()
            # A refused bearer is renewed in place: session and listener stay, no gap.
            await self._request_fresh_on_401("ping")

    def _unwatch(self, holder: "RemoteResourceHolder") -> None:
        unwatch = getattr(self._tokens, "unwatch", None)
        if unwatch is not None:
            unwatch(holder.owner)

    def _cut_owner(self, owner: str, code: str = PAUSED_SIGN_IN_REQUIRED) -> None:
        """The reader found *owner*'s entry gone, its tools switched off or under
        another sign-in (*code*, a :func:`cut_cause` code): take its holders off
        delivery now, and save their pauses with that cause and release their URIs
        as soon as the link's lock is free."""
        why = (self._cut_reason(code), code)
        cut = False
        for holder in list(self._holders):
            if holder.owner != owner:
                continue
            self._holders.discard(holder)
            # Off delivery at once, before its pause is saved: a wake queued for it
            # is not delivered meanwhile (the service reads this through paused()).
            holder.cut_reason = why[0]
            for uri in list(holder._uris):
                refs = self._refs.get(uri)
                if refs is not None:
                    refs.discard(holder)
            for held in self._pending.values():
                held.pop(holder, None)
            self._leaving[holder] = why
            self._to_release.add(holder)
            self._unwatch(holder)  # its pending save is tracked by _leaving
            cut = True
        if cut and not self._holders:
            # Nobody left: the link serves no one from now, and its session ends.
            self._on_empty(self)
            self._kick.set()
        if cut and (self._finishing is None or self._finishing.done()):
            try:
                self._finishing = asyncio.ensure_future(self._finish_leaving())
            except RuntimeError:  # no loop: the next read finishes it
                self._finishing = None

    async def _finish_leaving(self) -> None:
        """Save the cut holders' pauses (a failed save is tried again later) and
        release upstream the URIs nobody else on the link holds."""
        for holder, (reason, code) in list(self._leaving.items()):
            if holder.paused_reason or await holder._paused(reason, code):
                self._leaving.pop(holder, None)
        for holder in list(self._to_release):
            self._to_release.discard(holder)
            for uri in list(holder._uris):
                await self.release(holder, uri)  # upstream only for a URI no one holds now
        if not self._holders:
            # Nobody left: the link serves no one, and its session ends.
            self._on_empty(self)
            self._kick.set()

    async def _leave_dropped(self) -> None:
        """Take off the link every holder whose session's entry names another sign-in
        now or lacks the server (:meth:`_cut_owner`), then finish their leaving."""
        dropped = getattr(self._tokens, "dropped", None)
        if dropped is None:
            return
        for owner in {holder.owner for holder in self._holders if dropped(holder.owner)}:
            self._cut_owner(owner, dropped(owner))
        finishing = self._finishing
        if finishing is not None and not finishing.done():
            await asyncio.shield(finishing)  # one finisher at a time
        elif self._leaving or self._to_release:
            await self._finish_leaving()
        if not self._holders:
            raise HolderPaused(self._left_reason(), PAUSED_SIGN_IN_REQUIRED)

    def _left_reason(self) -> str:
        return (
            f"the sign-in for {self.server!r} changed; subscribe again once the entry presents "
            "the earlier one again, or unsubscribe these and subscribe again under the new one"
        )

    def _cut_reason(self, code: str) -> str:
        """The saved pause reason for a cut with :func:`cut_cause` *code*."""
        if code == PAUSED_TOOLS_DENIED:
            return (
                f"{self.server!r} has tools switched off for this session, and a rule "
                "that denies a server's tools denies its subscriptions"
            )
        if code == PAUSED_ENTRY_GONE:
            return (
                f"this session no longer has the remote server {self.server!r} at that url; "
                "subscribe again once it does"
            )
        return self._left_reason()

    def _lost_oversize(self) -> None:
        """An event over :data:`MAX_EVENT_BYTES` was skipped: count it, say so, and
        tell every holder its URIs may have changed, since which one it was for is
        not known. The payload is never logged."""
        self.dropped_oversize += 1
        logger.warning(
            "remote holder: skipped an event over %d bytes from %r (%d skipped on this link)",
            MAX_EVENT_BYTES,
            self.server,
            self.dropped_oversize,
        )
        for holder in list(self._holders):
            _gap_resources(holder)
        # A URI whose subscribe is unanswered gets the same gap once the answer
        # accepts: the skipped event may have been its own.
        for held in self._pending.values():
            for holder in held:
                held[holder] = "gap"

    async def _dispatch(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        msg_id = msg.get("id")
        if method == "notifications/resources/updated":
            params = msg.get("params")
            uri = params.get("uri") if isinstance(params, dict) else None
            if isinstance(uri, str):
                for holder in list(self._refs.get(uri, ())):
                    holder._listener.on_update(uri)
                pending = self._pending.get(uri)
                if pending:
                    for holder in pending:
                        pending[holder] = pending[holder] or "updated"  # a gap stays
            return
        if method is None or msg_id is None:
            return
        answer: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id}
        if method == "ping":
            answer["result"] = {}
        else:
            # Roots, sampling, elicitation: no person to ask, so decline.
            answer["error"] = {"code": -32601, "message": "not supported"}
        try:
            try:
                await self._answer_server(answer)
            except _Unauthorized as refusal:
                # The bearer expired since the last ping: renew it and answer once
                # more; a fresh one refused too pauses the link as a request does.
                used = refusal.revision  # the one sent: a newer cached bearer is kept
                refused = getattr(self._tokens, "refused", None)
                if callable(refused):
                    refused(used)
                self._token = await self._read_token()
                if self._token.revision == used:
                    raise
                await self._answer_server(answer)
        except _Unauthorized:
            # Refused twice: the session stops here, its stream read no further,
            # and the run loop pauses the link (it reads the reason once, whichever
            # caller, a listen stream or a request's streamed answer, saw it).
            self._auth_exhausted = (
                f"{self.server!r} did not accept its sign-in, and a fresh one was refused "
                "too; subscribe again once it is signed in"
            )
            self._live.clear()
            self._kick.set()
            raise HolderPaused(self._auth_exhausted, PAUSED_SIGN_IN_REQUIRED) from None
        except _Throttled as throttled:
            # The server's own wait: the link stops and connects no sooner.
            self._throttled_for(throttled.wait)
            self._kick.set()
        except _SessionEnded:
            # The server ended the session: nothing it confirmed holds now. The link
            # is not live from here, its stream is read no further, and the run loop
            # starts again with a gap.
            self._live.clear()
            self._upstream.clear()
            self._kick.set()
            raise
        except (SignInInProgress, HolderPaused):
            # The bearer could not be renewed: this session ends here, its stream
            # read no further, and the next connect reads the sign-in again
            # (backing off, or pausing when it cannot be had).
            self._live.clear()
            self._kick.set()
            raise
        except Exception as exc:  # noqa: BLE001 - an unanswered server request is the server's wait
            logger.info("remote holder: could not answer a server request: %s", type(exc).__name__)

    async def _answer_server(self, answer: dict[str, Any]) -> None:
        """POST *answer* on a connection of its own.

        The request may have arrived on the response stream of a POST that holds
        the request session's only pinned connection, and the server may hold that
        response until it is answered.
        """
        import aiohttp

        make_connector = self._make_connector
        if make_connector is None:
            return
        self._may_send()
        async with aiohttp.ClientSession(
            connector=make_connector(), cookie_jar=self._cookies
        ) as session:
            sent = self._sent_revision()
            async with session.post(
                self.url,
                data=json.dumps(answer),
                headers=self._headers(accept="application/json, text/event-stream"),
                allow_redirects=False,
                timeout=_timeout(REQUEST_TIMEOUT_SECS),
            ) as resp:
                self._check_status(resp.status, resp.headers, sent)

    async def _refuse_uri(self, uri: str, reply: dict[str, Any], reason: str = "") -> None:
        """Record that the server will not hold *uri*; a ref goes only once its refusal is saved.

        *reason* is the holder's own bounded wording (an event stream's ending);
        the server's reply text is never stored.
        """
        reason = reason or bound_reason(f"{self.server!r} refused the subscribe")
        # A later subscribe of *uri* on this session asks the server again.
        self._upstream.discard(uri)
        holders = self._refs.get(uri, set())
        for holder in list(holders):
            if not await holder._refused(uri, reason):
                raise ConnectionError("could not persist a refused resource subscription")
            holders.discard(holder)
        if not holders:
            self._refs.pop(uri, None)

    async def _retire_empty(self) -> bool:
        """Pause every holder whose every URI was refused, so it keeps no pin.

        Whether the link is left serving no one; it then ends its session.
        """
        for holder in list(self._holders):
            if not holder._uris and not holder._awaiting:
                if await holder._paused(f"{self.server!r} refused every subscription", ""):
                    self._holders.discard(holder)
                    self._unwatch(holder)
        if self._holders:
            return False
        self._on_empty(self)
        self._kick.set()  # a live session ends; a starting one returns on this answer
        return True

    async def _pause_all(self, reason: str, code: str = "") -> bool:
        """Pause every holder on the link; whether all of them saved it.

        A holder whose pause was saved leaves the link. One that could not save
        it stays, and the run loop connects again, which tries the pause again.
        """
        self.paused_reason = bound_reason(reason)
        self.paused_code = code
        for holder in list(self._leaving):
            # A holder that left keeps its own cause (a tool switched off, its entry
            # gone): the link's reason is for the holders still on it.
            pending = self._leaving.get(holder)
            if pending is None:
                continue  # detached or finished while an earlier save was awaited
            if await holder._paused(*pending):
                self._leaving.pop(holder, None)
        for holder in list(self._holders):
            if await holder._paused(self.paused_reason, code):
                self._holders.discard(holder)
                self._unwatch(holder)
                for uri in holder._uris:
                    refs = self._refs.get(uri)
                    if refs is not None:
                        refs.discard(holder)
                        if not refs:
                            del self._refs[uri]
        logger.warning(
            "remote holder on %r paused: %s", _log_safe_identifier(self.server), code or "fault"
        )
        if self._holders:
            return False
        # A paused link serves no one: the next subscribe on this url starts a new one.
        self._on_empty(self)
        return True

    def _settle_leaving(self) -> None:
        """Keep saving the pauses of holders cut from the link after this link stops
        serving, until each is saved or its subscription is removed.

        One writer per pause: an in-flight finisher completes first, and only the
        holders it did not save are tried again.
        """
        if not self._leaving:
            return
        leavers, self._leaving = dict(self._leaving), {}
        finishing = self._finishing

        def unsaved(holder: "RemoteResourceHolder") -> bool:
            return holder._link is not None and not holder.paused_reason

        async def settle() -> None:
            if finishing is not None and not finishing.done():
                await asyncio.gather(finishing, return_exceptions=True)
            pending, delay = {h for h in leavers if unsaved(h)}, self._reconnect_delay
            while pending:
                await asyncio.sleep(delay)
                pending = {
                    holder
                    for holder in pending
                    if unsaved(holder) and not await holder._paused(*leavers[holder])
                }
                delay = min(max(delay, 0.05) * 2, MAX_LEAVE_RETRY_SECS)

        task = asyncio.ensure_future(settle())
        _SETTLING.add(task)
        task.add_done_callback(_SETTLING.discard)

    async def close(self) -> None:
        self._settle_leaving()
        joins = list(self._joins)
        for join in joins:
            join.cancel()
        await asyncio.gather(*joins, return_exceptions=True)
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._live.clear()


#: Pause saves of holders that left a link that stopped serving, still being retried.
_SETTLING: set["asyncio.Future[None]"] = set()
#: The longest wait between two tries of such a save.
MAX_LEAVE_RETRY_SECS = 60.0


#: Live links by :func:`link_key`. One per (url, sign-in) in this process.
_LINKS: dict[str, _RemoteLink] = {}


def _forget(link: _RemoteLink) -> None:
    if _LINKS.get(link.key) is link:
        del _LINKS[link.key]
    link._settle_leaving()
    # The link's bearer goes with it: nothing minted outlives the link that used it.
    for key, reader in list(_READERS.items()):
        if reader is link._tokens:
            reader.drop()
            del _READERS[key]


class RemoteResourceHolder:
    """One session's subscriptions on one remote server (§4.11.2)."""

    def __init__(
        self,
        target: RemoteTarget,
        listener: HolderListener,
        *,
        sign_in: str,
        tokens: TokenReader,
        connector: ConnectorFactory,
        uris: tuple[str, ...] = (),
        resumed: bool = False,
        awaiting_subscribe: bool = False,
        ping_interval_secs: float = PING_INTERVAL_SECS,
        reconnect_delay_secs: float = RECONNECT_DELAY_SECS,
        event_state: Optional[dict[str, Any]] = None,
    ) -> None:
        self.target = target
        self._listener = listener
        self._uris: list[str] = list(uris)
        #: Restored cursor and seen ids per event key, seeded into the link at start.
        self._event_state = dict(event_state or {})
        self._resumed = resumed
        #: Started for a subscribe that lands once it is live: holding nothing
        #: until then is expected, so it is not paused for an empty URI list.
        self._awaiting = awaiting_subscribe
        self._sign_in = sign_in
        self._tokens = tokens
        self._connector = connector
        self._ping_interval = ping_interval_secs
        self._reconnect_delay = reconnect_delay_secs
        self._link: Optional[_RemoteLink] = None
        self._link_server = target.server
        #: Set when its link cut it (entry gone, tools off, another sign-in): no
        #: update is delivered for it from then, whether or not its pause is saved.
        self.cut_reason = ""
        self.paused_reason = ""
        self.paused_code = ""

    @property
    def uris(self) -> list[str]:
        return list(self._uris)

    @property
    def owner(self) -> str:
        """This holder's name on its link's reader (:func:`reader_owner`)."""
        return reader_owner(self.target.session_key, self.target.server)

    @property
    def is_live(self) -> bool:
        return self._link is not None and self._link.is_live and not self.paused_reason

    def event_state(self, uri: str) -> Optional[dict[str, Any]]:
        """The link's current cursor and seen ids for event key *uri*, if it holds any."""
        state = self._link._events.state.get(uri) if self._link is not None else None
        return state.to_json() if state is not None else None

    def start(self) -> None:
        key = link_key(self.target.url, self._sign_in)
        link = _LINKS.get(key)
        if link is None:
            link = _RemoteLink(
                key,
                self.target.url,
                self.target.server,
                self._tokens,
                self._connector,
                ping_interval_secs=self._ping_interval,
                reconnect_delay_secs=self._reconnect_delay,
                on_empty=_forget,
            )
            _LINKS[key] = link
        self._link = link
        #: The name the link's own reasons use (its first holder's): a pause or
        #: refusal names this session's own server instead.
        self._link_server = link.server
        owed = link._events.adopt({u: s for u, s in self._event_state.items() if u in self._uris})
        link.attach(self)
        if owed:
            self._listener.on_gap(owed)  # the shared stream cannot replay these for it

    async def wait_ready(self, timeout: float) -> None:
        link = self._link
        if link is None:
            raise HolderPaused("the remote holder was not started")
        if not link.is_live and not self.paused_reason:
            await link.wait_live(timeout)
        if self.paused_reason:
            raise HolderPaused(self.paused_reason, self.paused_code)
        if not link.is_live:
            waited = f"the remote holder did not connect within {timeout:g}s"
            raise HolderPaused(
                bound_reason(f"{waited}: {link.last_failure}" if link.last_failure else waited)
            )

    async def subscribe(self, uri: str) -> dict[str, Any]:
        link = self._link
        if link is None or not self.is_live:
            raise HolderNotLive("the remote holder has no live session")
        import aiohttp

        try:
            reply = await link.subscribe(self, uri)
        except HolderPaused as exc:
            if exc.code == PAUSED_SIGN_IN_REQUIRED:
                raise  # a sign-in the server refused twice: the caller hears why
            raise ConnectionError(str(exc) or type(exc).__name__) from exc
        except (
            _SessionEnded,
            _Throttled,
            _Unauthorized,
            aiohttp.ClientError,
            # A redirect on a live link: the caller gets a connection failure, which
            # the service settles like any other; the next connect pauses the link.
            HolderPaused,
        ) as exc:
            raise ConnectionError(str(exc) or type(exc).__name__) from exc
        if "result" in reply:
            self._awaiting = False
            if uri not in self._uris:
                self._uris.append(uri)
        return reply

    async def unsubscribe(self, uri: str) -> None:
        if uri not in self._uris:
            return
        self._uris.remove(uri)
        if self._link is not None:
            await self._link.release(self, uri)

    async def close(self) -> None:
        link, self._link = self._link, None
        if link is not None:
            await link.detach(self)

    async def close_with_service(self) -> None:
        """:meth:`close` as part of the service closing every holder: nothing is
        sent per URI, and the link's last holder ends its session once."""
        link, self._link = self._link, None
        if link is not None:
            await link.detach(self, quiet=True)

    def _own(self, reason: str) -> str:
        """*reason* as this session reads it: a link shared with another session's
        alias for the same endpoint names this session's own server."""
        if self._link_server == self.target.server:
            return reason
        return reason.replace(repr(self._link_server), repr(self.target.server))

    async def _paused(self, reason: str, code: str) -> bool:
        """Save a whole-holder pause; whether it was saved."""
        reason = self._own(reason)
        if not await self._listener.on_paused(reason, list(self._uris)):
            return False
        self.paused_reason = reason
        self.paused_code = code
        return True

    async def _refused(self, uri: str, reason: str) -> bool:
        """Save a refused URI and stop tracking it; whether it was saved."""
        reason = self._own(reason)
        if not await self._listener.on_refused(uri, reason):
            return False
        if uri in self._uris:
            self._uris.remove(uri)
        return True


# -- production adapters --------------------------------------------------------


def cut_cause(entry: Optional["RemoteEntry"], url: str, sign_in: str) -> str:
    """Why a session holding *url* under *sign_in* is cut now, ``""`` when it is not.

    :data:`PAUSED_ENTRY_GONE` when its *entry* is gone, unsupported or on another
    url, :data:`PAUSED_TOOLS_DENIED` when the server's tools are switched off, and
    :data:`PAUSED_SIGN_IN_REQUIRED` when it names another sign-in.
    """
    from kiro_crew.mcp_gateway.remote_sign_in import same_endpoint

    if entry is not None and entry.tools_denied:
        return PAUSED_TOOLS_DENIED
    if entry is None or entry.unsupported or not same_endpoint(entry.url, url):
        return PAUSED_ENTRY_GONE
    if entry_sign_in(entry) != sign_in:
        return PAUSED_SIGN_IN_REQUIRED
    return ""


#: Reads the session's current url entry for the server a reader serves (the
#: holder's live lookup), ``None`` when the session lacks it now.
EntryLookup = Callable[[], Awaitable[Optional["RemoteEntry"]]]


def reader_owner(session_key: str, server: str) -> str:
    """The name a session's holder on *server* watches a reader under."""
    return f"{session_key}\x00{server}"


async def _reread_idle(owner: str, last: "RemoteEntry") -> Optional["RemoteEntry"]:
    """*owner*'s entry read again from the agent, checkout and engine *last* was
    resolved for, for a session whose runtime is not running. *last* itself when it
    names no agent (nothing to read it again from)."""
    session_key, _, server = owner.partition("\x00")
    if not server or not last.agent:
        return last
    return await asyncio.to_thread(
        stored_entry, last.agent, server, last.work_dir, session_key, last.backend
    )


@dataclass
class _Watcher:
    """One session's live entry lookup on a reader, and the entry it last vouched with."""

    lookup: EntryLookup
    entry: Optional["RemoteEntry"] = None


class ProviderTokenReader:
    """The bearer for one endpoint and one sign-in (:func:`sign_in_key`), as a
    :data:`TokenReader`.

    For an edition provider's sign-in, that provider mints it, while it still
    serves the endpoint under that name. For a ``headersHelper`` sign-in, the
    helper of an owner whose live entry still names that very sign-in runs it
    (:func:`~kiro_crew.mcp_gateway.remote_sign_in.run_helper`); an owner whose
    entry now names another sign-in is dropped (:meth:`dropped`), and none left
    means no bearer.

    A minted bearer is kept and handed out again until it expires (renewed then,
    which does not spend the retry) or until the link reports it refused
    (:meth:`refused`), when the next read mints one fresh. A mint that raises is a
    sign-in that cannot be had right now (:class:`SignInInProgress`: back off and
    read again), never a missing one. No vault is read.
    """

    def __init__(
        self, url: str, lookup: Optional[EntryLookup] = None, *, sign_in: str = ""
    ) -> None:
        self._url = url
        self._sign_in = sign_in
        #: Each watching session's live entry lookup and the entry it last vouched
        #: with, newest last; the entry goes with its watcher.
        self._lookups: dict[str, _Watcher] = {}
        #: Owners whose entry is gone, denied or names another sign-in, each with
        #: the :func:`cut_cause` code: their holders leave.
        self._dropped: dict[str, str] = {}
        #: The links on this reader, told at once which owner was dropped and why.
        self._cutters: list[Callable[[str, str], None]] = []
        if lookup is not None:
            self._lookups[""] = _Watcher(lookup)
        self._token: Optional[RemoteToken] = None
        self._mints = 0
        self._lock = asyncio.Lock()

    @property
    def helper_sign_in(self) -> bool:
        return self._sign_in.startswith(HELPER_SIGN_IN_PREFIX)

    async def _provider(self) -> Any:
        """The provider this reader's sign-in names, ``None`` when none stands behind it."""
        from kiro_crew.mcp_gateway.remote_sign_in import helper_provider, provider_for

        provider = None
        if not self.helper_sign_in:
            provider = provider_for(self._url)
            if (
                provider is not None
                and self._sign_in
                and EDITION_SIGN_IN_PREFIX + provider.name != self._sign_in
            ):
                provider = None
        # Every watching owner, every read: one whose entry is gone or names another
        # sign-in is dropped (its holder leaves the link), whichever owner serves.
        helper: Any = None
        for owner, watcher in reversed(list(self._lookups.items())):
            try:
                entry = await watcher.lookup()
            except SessionNotLive:
                # The chat is open but its runtime is not (idle, evicted): its entry
                # is read again from the identity it was admitted with, so a
                # switch-off made meanwhile still cuts and an unchanged one stands.
                last = watcher.entry
                if last is None:
                    continue
                entry = await _reread_idle(owner, last)
            if self._lookups.get(owner) is not watcher:
                continue  # it left while its lookup ran: nothing to keep or cut
            code = cut_cause(entry, self._url, self._sign_in)
            if code or entry is None:
                self._lookups.pop(owner, None)
                self._dropped[owner] = code
                for cut in list(self._cutters):
                    cut(owner, code)
                continue
            watcher.entry = entry
            if helper is None and self.helper_sign_in:
                helper = helper_provider(self._url, entry.helper, cwd=entry.work_dir)
        return provider if not self.helper_sign_in else helper

    def on_drop(self, cut: Callable[[str, str], None]) -> None:
        """Call *cut* with each owner this reader drops and its :func:`cut_cause`
        code, the moment it drops it."""
        self._cutters.append(cut)

    def watch(self, owner: str, lookup: EntryLookup, entry: Optional["RemoteEntry"] = None) -> None:
        """Read *owner*'s entry (a session's live lookup) at each read from now on,
        starting from *entry*, the one its subscribe was admitted with."""
        self._lookups.pop(owner, None)
        self._dropped.pop(owner, None)
        self._lookups[owner] = _Watcher(lookup, entry)

    def unwatch(self, owner: str) -> None:
        """*owner*'s holder left the link: its entry stops vouching for the sign-in."""
        self._lookups.pop(owner, None)
        self._dropped.pop(owner, None)

    def dropped(self, owner: str) -> str:
        """The :func:`cut_cause` code *owner* was dropped for, ``""`` when it was not."""
        return self._dropped.get(owner, "")

    @property
    def revision(self) -> str:
        """The revision of the bearer held now, ``""`` when none."""
        return self._token.revision if self._token is not None else ""

    def refused(self, revision: str) -> None:
        """The server refused the bearer at *revision*: the next read mints afresh."""
        if self._token is not None and self._token.revision == revision:
            self._token = None

    async def __call__(self) -> Optional[RemoteToken]:
        from kiro_crew.platform.context import PlatformCompositionError

        async with self._lock:
            # Asked every read: a sign-in nobody stands behind now keeps no bearer.
            try:
                provider = await self._provider()
            except PlatformCompositionError:
                raise
            except Exception as exc:  # noqa: BLE001 - a failed lookup is not "no provider"
                logger.info("remote holder: sign-in lookup failed: %s", type(exc).__name__)
                raise SignInInProgress("the sign-in provider cannot be read right now") from None
            if provider is None:
                self._token = None
                return None
            held = self._token
            if held is not None and not held.expired(time.time()):
                return held
            try:
                minted = await asyncio.wait_for(provider.mint(), REQUEST_TIMEOUT_SECS)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - never a missing sign-in
                logger.info(
                    "remote holder: sign-in %r could not mint: %s",
                    _log_safe_identifier(provider.name),
                    type(exc).__name__,
                )
                raise SignInInProgress("the sign-in cannot be minted right now") from None
            access = getattr(minted, "access_token", None)
            if not isinstance(access, str) or not access:
                self._token = None
                return None
            self._mints += 1
            expires = getattr(minted, "expires_at_ms", 0)
            self._token = RemoteToken(
                access_token=access,
                expires_at_ms=int(expires) if isinstance(expires, int) else 0,
                revision=f"mint-{self._mints}",
            )
            return self._token

    def claim(self) -> None:
        """Forget every watcher (an admission's), keeping the bearer for the holder."""
        self._lookups.clear()
        self._dropped.clear()

    def drop(self) -> None:
        """Forget the held bearer and every watcher."""
        self._token = None
        self._lookups.clear()
        self._dropped.clear()


#: The reader of each live link, by (endpoint, sign-in); removed with the link.
_READERS: dict[tuple[str, str], ProviderTokenReader] = {}
#: A subscribe's admission reader, kept until the holder it admits takes it over
#: (one mint serves both) or :data:`ADMISSION_READER_SECS` pass, so a refused
#: subscribe never leaves a bearer behind for long.
_ADMITTED: dict[tuple[str, str], tuple[ProviderTokenReader, float]] = {}
ADMISSION_READER_SECS = 60.0
#: The most admission readers held at once; the oldest goes first.
MAX_ADMISSION_READERS = 16


def _sweep_admitted(now: float) -> None:
    """Drop the admission readers past their window."""
    for key, (reader, deadline) in list(_ADMITTED.items()):
        if deadline <= now:
            reader.drop()
            del _ADMITTED[key]


def _expire_admitted(key: tuple[str, str], reader: ProviderTokenReader) -> None:
    """Drop *reader* at its deadline if it is still that key's unclaimed admission reader.

    Its window is never renewed, so its own timer firing is its deadline: no second
    clock is compared, whose coarser tick (Windows) could keep it held for good.
    """
    held = _ADMITTED.get(key)
    if held is not None and held[0] is reader:
        reader.drop()
        del _ADMITTED[key]


#: Why an admission read refused its own session, by :func:`cut_cause` code.
_ADMISSION_REFUSALS = {
    PAUSED_TOOLS_DENIED: "this session has tools of the server switched off, and a rule "
    "that denies a server's tools denies its subscriptions",
    PAUSED_ENTRY_GONE: "this session no longer has this server at that url",
    PAUSED_SIGN_IN_REQUIRED: "this session's entry names another sign-in now",
}


@dataclass
class _AdmissionRead:
    """A subscribe's sign-in check: the bearer, only if *owner*'s own entry passes on
    this very read (a bearer another session vouches for admits no one else).

    On a live link's reader *owner*'s lookup vouches for this read and is kept as a
    watcher only if it already was one (its holder starts it,
    :func:`provider_token_reader` without admission).
    """

    reader: "ProviderTokenReader"
    owner: str
    lookup: EntryLookup
    entry: Optional["RemoteEntry"]

    async def __call__(self) -> Optional[RemoteToken]:
        had = self.owner in self.reader._lookups
        if not had:
            self.reader.watch(self.owner, self.lookup, self.entry)
        watcher = self.reader._lookups[self.owner]
        try:
            token = await self.reader()
            code = self.reader.dropped(self.owner)
            if code:  # its own entry failed on this read: refused, whoever else vouches
                raise HolderPaused(_ADMISSION_REFUSALS.get(code, code), code)
            return token
        finally:
            mine = self.reader._lookups.get(self.owner) is watcher
            if not had and (mine or self.reader.dropped(self.owner)):
                self.reader.unwatch(self.owner)


def provider_token_reader(
    url: str,
    *,
    lookup: Optional[EntryLookup] = None,
    sign_in: str = "",
    owner: str = "",
    admission: bool = False,
    entry: Optional["RemoteEntry"] = None,
) -> TokenReader:
    """The production :data:`TokenReader` for *url* and *sign_in*, watched by *owner*'s
    live *lookup*.

    With *admission*, the reader a subscribe checks its sign-in with: the live link's
    when one exists, else a short-lived one that the holder this subscribe starts
    takes over. Without, the reader of the link a holder joins.
    """
    from kiro_crew.mcp_gateway.remote_sign_in import url_key

    key = (url_key(url), sign_in)
    _sweep_admitted(time.monotonic())
    reader = _READERS.get(key)
    if reader is not None:
        # A live link's reader: its holders' own lookups vouch for it. An admission
        # read vouches with the subscriber's lookup for that one read only.
        if lookup is not None and admission:
            return _AdmissionRead(reader, owner, lookup, entry)
        if lookup is not None:
            reader.watch(owner, lookup, entry)
        return reader
    held = _ADMITTED.pop(key, None)
    reader = held[0] if held is not None else ProviderTokenReader(url, sign_in=sign_in)
    if held is not None and not admission:
        # A holder takes the admission reader over: its bearer, not its owners.
        reader.claim()
    if lookup is not None and not admission:
        reader.watch(owner, lookup, entry)
    if admission and held is not None:
        _ADMITTED[key] = held  # one window from its first admission; never renewed
    elif admission:
        _ADMITTED[key] = (reader, time.monotonic() + ADMISSION_READER_SECS)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a sync caller): the next call sweeps it
            pass
        else:
            loop.call_later(ADMISSION_READER_SECS, _expire_admitted, key, reader)
    if admission:
        while len(_ADMITTED) > MAX_ADMISSION_READERS:
            oldest = next(iter(_ADMITTED))
            _ADMITTED.pop(oldest)[0].drop()
        if lookup is not None:
            return _AdmissionRead(reader, owner, lookup, entry)
    else:
        _READERS[key] = reader
    return reader


#: The service passes the entry lookup, sign-in key and owner to this factory.
provider_token_reader.entry_aware = True  # type: ignore[attr-defined]


def _session_binding(provider: Any) -> tuple[str, str, str]:
    """(agent, work directory, backend) a live session runs with.

    A dashboard session's provider wraps the process that serves it: an
    ``AcpClient`` before start, an ``AcpSessionProvider`` once the runtime is up,
    whose agent and ``cwd`` are this session's own even on a shared runtime.
    """
    inner = getattr(provider, "client", provider)
    runtime = getattr(inner, "_runtime", None)
    agent = next(
        (
            name
            for name in (
                getattr(inner, "_session_agent", ""),
                getattr(inner, "_agent", ""),
                getattr(runtime, "_agent", ""),
            )
            if isinstance(name, str) and name
        ),
        "",
    )
    cwd = getattr(inner, "cwd", "")
    work_dir = cwd if isinstance(cwd, str) and cwd else str(getattr(inner, "_work_dir", "") or "")
    backend = getattr(inner, "backend", "")
    return agent, work_dir, backend if isinstance(backend, str) else ""


def stored_entry(
    agent: str, server: str, work_dir: str, session_key: str = "", backend: str = ""
) -> Optional[RemoteEntry]:
    """*server*'s url entry for a session running as *agent* in *work_dir*. Blocking.

    The effective element, as the session's engine (*backend*) is given it:
    project trust, the ``tools`` allowlist and switch-offs applied. ``None`` when
    there is none.
    """
    from kiro_crew.agent import DerivedSpecStale
    from kiro_crew.agent_sdk.agent_specs import session_mcp_server_is_disabled
    from kiro_crew.agent_sdk.remote_mcp_grant import TOOLS_SWITCHED_OFF, session_remote_element

    try:
        element = session_remote_element(
            agent, server, work_dir=work_dir or None, session_key=session_key, backend=backend
        )
        entry = classify_entry(element)
        if entry is None:
            return None
        if session_mcp_server_is_disabled(
            server, agent, work_dir=work_dir or None, session_key=session_key
        ):
            return None
        # Decided from the very spec the element was read from (RFC mcp-events s7).
        tools_denied = bool(isinstance(element, dict) and element.get(TOOLS_SWITCHED_OFF))
    except DerivedSpecStale:
        # A spec that fails verification grants no authority to connect remotely:
        # a first subscribe goes on to the daemon's attachment check, a live
        # remote holder answers server_not_attached.
        return None
    # The classified entry with the session's own facts added: nothing it holds is dropped.
    return replace(
        entry, agent=agent, work_dir=work_dir, tools_denied=tools_denied, backend=backend
    )


def entry_for_provider(provider: Any, server: str, session_key: str = "") -> Optional[RemoteEntry]:
    """*server*'s url entry for a live session, as its engine is given it. Blocking.

    ``None`` when the session runs no such entry: no agent, a stdio server, or a
    server switched off for the session. The caller then treats *server* as a
    gateway-fronted one. The holder presents an edition provider's bearer, never
    the engine's; the engine only picks the spec its array is built from.
    """
    agent, work_dir, backend = _session_binding(provider)
    if not agent:
        return None
    return stored_entry(agent, server, work_dir, session_key, backend)
