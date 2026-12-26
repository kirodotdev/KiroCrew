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
  ``PlatformContext.remote_sign_in`` seam (:mod:`kiro_crew.mcp_gateway.remote_sign_in`).
  The holder never borrows the session engine's OAuth grant, so with no provider
  (the public default) a remote server cannot be subscribed to.

What reaches the listener is a tracked URI only; nothing else a server sends is
acted on. No token or header value is logged, stored or put in a reason.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import math
import socket
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from kiro_crew.mcp_gateway.backend_wire import _log_safe_identifier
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

logger = logging.getLogger(__name__)

#: The protocol version the holder's own ``initialize`` asks for (§4.11.4).
PROTOCOL_VERSION = "2025-03-26"
#: Versions a server may answer with that speak Streamable HTTP with the
#: ``MCP-Protocol-Version`` header; any other answer pauses the holder.
SUPPORTED_PROTOCOL_VERSIONS = frozenset({"2025-03-26", "2025-06-18", "2025-11-25"})
#: ``clientInfo.name`` of the holder's ``initialize``.
CLIENT_NAME = "kirocrew-resource-holder"
#: :attr:`HolderPaused.code` when there is no sign-in to present, or it was refused.
PAUSED_SIGN_IN_REQUIRED = "sign_in_required"
#: The pause codes of a cut holder whose session switched the server's tools off
#: (RFC mcp-events s7) or lacks its url entry now. Each equals the subscribe
#: refusal it maps to (``denied``, ``server_not_attached``).
PAUSED_TOOLS_DENIED = "denied"
PAUSED_ENTRY_GONE = "server_not_attached"
#: A stored access token this close to its ``expires_at`` is treated as expired.
TOKEN_EXPIRY_SKEW_SECS = 30.0
#: Largest single SSE event or JSON answer accepted; a bigger event is skipped. A
#: ``resources/updated`` notification is a few hundred bytes.
MAX_EVENT_BYTES = 1024 * 1024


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
    """401: the bearer was not accepted."""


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


def _sse_event(data: list[bytes]) -> list[dict[str, Any]]:
    """The JSON-RPC messages one event carries: one object, or each object of a batch."""
    try:
        msg = json.loads(b"\n".join(data).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return []
    if isinstance(msg, dict):
        return [msg]
    if isinstance(msg, list):
        return [item for item in msg if isinstance(item, dict)]
    return []


_UTF8_BOM = b"\xef\xbb\xbf"


def _is_event_stream(headers: Any) -> bool:
    """Whether a response's media type is ``text/event-stream`` (case-insensitive)."""
    return headers.get("Content-Type", "").split(";", 1)[0].strip().lower() == "text/event-stream"


async def _sse_messages(
    content: Any, on_oversize: Callable[[], None] = lambda: None, *, limit: int = MAX_EVENT_BYTES
) -> Any:
    """Each JSON object an event stream carries, one at a time (see :func:`_sse_events`)."""
    async for event in _sse_events(content, on_oversize, limit=limit):
        for msg in event:
            yield msg


async def _sse_events(
    content: Any, on_oversize: Callable[[], None] = lambda: None, *, limit: int = MAX_EVENT_BYTES
) -> Any:
    """The JSON objects of each event of a stream; oversize and malformed events are skipped.

    Lines are split here rather than by aiohttp's line reader, whose own line
    limit would end the stream on a long event instead of skipping it. At most
    :data:`MAX_EVENT_BYTES` (or *limit*) of one event is buffered. *on_oversize* is called once
    for each event skipped as oversize, so its loss is reported.
    """
    pending = bytearray()
    data: list[bytes] = []
    size = 0
    oversize = False
    in_long_line = False
    # Where the next scan starts: only new bytes are scanned, so a long line is
    # never rescanned from its start.
    scan = 0
    skip_lf = False
    first = True
    async for chunk in content.iter_any():
        pending += chunk
        if first and len(pending) >= len(_UTF8_BOM):
            # A stream may open with one UTF-8 byte order mark, which is not data.
            first = False
            if pending.startswith(_UTF8_BOM):
                del pending[: len(_UTF8_BOM)]
                scan = 0
        while True:
            # SSE ends a line with CRLF, LF or CR alone.
            ends = [i for i in (pending.find(b"\r", scan), pending.find(b"\n", scan)) if i >= 0]
            if not ends:
                scan = len(pending)
                if len(pending) > limit:
                    # Inside one overlong line: keep nothing of it, and its rest
                    # up to the terminator is discarded with it.
                    if not oversize:
                        on_oversize()
                    oversize, data = True, []
                    in_long_line = True
                    pending.clear()
                    scan = 0
                break
            cut = min(ends)
            step = 1
            if cut == 0 and skip_lf and pending[0] == 0x0A:
                # The LF of a CRLF whose CR ended the previous chunk.
                del pending[:1]
                skip_lf = False
                continue
            skip_lf = False
            if pending[cut] == 0x0D:
                if cut + 1 == len(pending):
                    # A CR last in the chunk ends its line now; a LF that
                    # follows in the next chunk is the rest of a CRLF.
                    skip_lf = True
                elif pending[cut + 1] == 0x0A:
                    step = 2
            line = bytes(pending[:cut])
            del pending[: cut + step]
            scan = 0
            if in_long_line:
                # The end of the overlong line cleared above, not a blank line: the
                # event it belongs to stays dropped until a real blank line.
                in_long_line = False
                continue
            if not line:
                if data and not oversize:
                    event = _sse_event(data)
                    if event:
                        yield event
                data, size, oversize = [], 0, False
            elif line.startswith(b"data:") and not oversize:
                chunk_data = line[5:].lstrip(b" ")
                # The separator counts too, so empty fields cannot grow the list unbounded.
                size += len(chunk_data) + 1
                if size > limit:
                    on_oversize()
                    oversize, data = True, []
                else:
                    data.append(chunk_data)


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
        #: Per URI, the holders whose subscribe is unanswered, and whether an
        #: update arrived for it meanwhile.
        self._pending: dict[str, dict[RemoteResourceHolder, bool]] = {}
        self._gap_pending = False
        #: Holders taken off the link whose pause is not saved yet, each with the
        #: pause (reason, code) its cut saves.
        self._leaving: dict[RemoteResourceHolder, tuple[str, str]] = {}
        #: Holders taken off the link whose URIs are not released upstream yet.
        self._to_release: set[RemoteResourceHolder] = set()
        self._finishing: Optional["asyncio.Future[None]"] = None
        #: Set when a live request's fresh bearer was refused too: the run loop
        #: pauses the link sign_in_required instead of connecting again.
        self._auth_exhausted = ""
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

    async def detach(self, holder: "RemoteResourceHolder") -> None:
        self._holders.discard(holder)
        self._leaving.pop(holder, None)
        self._unwatch(holder)
        for uri in list(holder._uris):
            await self.release(holder, uri)
        if not self._holders:
            self._on_empty(self)
            await self.close()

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

    def _check_status(self, status: int, headers: Any) -> None:
        if status == 404 and self._session_id:
            raise _SessionEnded()
        if status == 401:
            raise _Unauthorized()
        if status in (429, 503):
            raise _Throttled(status, _retry_after(headers.get("Retry-After")))
        if 300 <= status < 400:
            raise HolderPaused(
                bound_reason(
                    f"{self.server!r} answered a redirect (HTTP {status}); redirects are not followed"
                )
            )
        if status >= 400:
            raise ConnectionError(f"the server answered HTTP {status}")

    async def _post(self, frame: dict[str, Any]) -> Optional[dict[str, Any]]:
        """POST one message; the JSON-RPC answer for a request, ``None`` for a notification."""
        session = self._posts
        if session is None:
            raise ConnectionError("the link has no open session")
        async with session.post(
            self.url,
            data=json.dumps(frame),
            headers=self._headers(accept="application/json, text/event-stream"),
            allow_redirects=False,
            timeout=_timeout(REQUEST_TIMEOUT_SECS),
        ) as resp:
            self._check_status(resp.status, resp.headers)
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
            except (UnicodeDecodeError, ValueError) as exc:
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
        try:
            return await self.request(method, params)
        except _Unauthorized:
            used = self._token.revision if self._token is not None else ""
            refused = getattr(self._tokens, "refused", None)
            if callable(refused):
                refused(used)
            self._token = await self._read_token()
            if still_wanted is not None and not still_wanted():
                raise _Withdrawn() from None
            if self._token.revision != used:
                try:
                    return await self.request(method, params)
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
            if uri in self._upstream:
                # The current upstream session already confirmed this URI.
                self._refs.setdefault(uri, set()).add(holder)
                return {"jsonrpc": "2.0", "result": {}}
            # A server may send the first update before the subscribe's answer: it
            # is held for the pending holder and reported once the answer accepts.
            held = self._pending.setdefault(uri, {})
            held[holder] = False
            try:
                reply = await self._request_fresh_on_401(
                    "resources/subscribe",
                    {"uri": uri},
                    still_wanted=lambda: not self._left(holder),
                )
            except _Withdrawn:
                raise HolderNotLive("this session's sign-in for the server changed") from None
            except BaseException as exc:
                # The server may have applied it: a new session starts from the
                # refs, no sooner than a wait the server named.
                if isinstance(exc, _Throttled):
                    self._retry_floor = max(self._retry_floor, exc.wait)
                self._kick.set()
                raise
            finally:
                updated = held.pop(holder, False)
                if not held:
                    self._pending.pop(uri, None)
            if "result" in reply and self._left(holder):
                # It left while the answer was on its way: no ref, and nothing held
                # upstream for it (a new session starts from the refs alone).
                if not self._refs.get(uri):
                    self._kick.set()
                raise HolderNotLive("this session's sign-in for the server changed")
            if "result" in reply:
                self._upstream.add(uri)
                self._refs.setdefault(uri, set()).add(holder)
                if updated:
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
                self._kick.set()
            raise
        try:
            if not self._drop_ref(holder, uri) or not self._live.is_set():
                return
            try:
                reply = await self._request_fresh_on_401("resources/unsubscribe", {"uri": uri})
            except BaseException as exc:
                # Unconfirmed (a timeout, the caller's cancel): start over from the
                # refs, no sooner than a wait the server named.
                if isinstance(exc, _Throttled):
                    self._retry_floor = max(self._retry_floor, exc.wait)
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

    async def _join(self, holder: "RemoteResourceHolder", uris: list[str]) -> None:
        try:
            async with self._ops:
                for uri in uris:
                    if not self._live.is_set():
                        return  # the next connect subscribes it and reports the gap
                    if not self._refs.get(uri):
                        continue  # whoever held it left the link: nothing to subscribe
                    try:
                        reply = await self._request_fresh_on_401(
                            "resources/subscribe",
                            {"uri": uri},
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
            if holder._resumed and holder._uris and holder in self._holders:
                holder._listener.on_gap(list(holder._uris))
        except Exception as exc:  # noqa: BLE001 - reconnect: it re-subscribes and reports the gap
            logger.info("remote holder: a joining subscribe failed: %s", type(exc).__name__)
            if isinstance(exc, _Throttled):
                self._retry_floor = max(self._retry_floor, exc.wait)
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
                retry_token = False
                self._went_live = False
                if self._auth_exhausted:
                    reason, self._auth_exhausted = self._auth_exhausted, ""
                    if await self._pause_all(reason, PAUSED_SIGN_IN_REQUIRED):
                        return
                try:
                    await self._session_once(aiohttp)
                except HolderPaused as paused:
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
                except _Unauthorized:
                    used = self._token.revision if self._token is not None else ""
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
                    self._retry_floor = max(self._retry_floor, exc.wait)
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
                    reply = await self.request("resources/subscribe", {"uri": uri})
                    if "error" in reply:
                        await self._refuse_uri(uri, reply)
                    elif "result" not in reply:
                        raise ConnectionError("resource subscribe reply did not contain a result")
                    else:
                        confirmed.add(uri)
                for uri in [u for u in confirmed if not self._refs.get(u)]:
                    reply = await self.request("resources/unsubscribe", {"uri": uri})
                    if "result" not in reply:
                        # The server may still hold it: a new session starts from
                        # the remaining refs alone.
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
                    if holder._uris:
                        holder._listener.on_gap(list(holder._uris))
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
        """DELETE the session so the server frees its slot at once; best effort."""
        try:
            async with posts.delete(
                self.url,
                headers=self._headers(accept="application/json"),
                allow_redirects=False,
                timeout=_timeout(5.0),
            ):
                pass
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
        resources = capabilities.get("resources") if isinstance(capabilities, dict) else None
        if not (isinstance(resources, dict) and resources.get("subscribe")):
            raise HolderPaused(
                f"{self.server!r} does not declare resources.subscribe", PAUSED_NOT_SUBSCRIBABLE
            )
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def _listen(self, stream: Any) -> None:
        async with stream.get(
            self.url,
            headers=self._headers(accept="text/event-stream"),
            allow_redirects=False,
            timeout=_timeout(None),
        ) as resp:
            if resp.status == 405:
                raise HolderPaused(
                    f"{self.server!r} offers no listen stream (GET answered 405)",
                    PAUSED_NOT_SUBSCRIBABLE,
                )
            self._check_status(resp.status, resp.headers)
            if not _is_event_stream(resp.headers):
                raise HolderPaused(
                    f"{self.server!r} answered the listen request without an event stream",
                    PAUSED_NOT_SUBSCRIBABLE,
                )
            # A quiet listen stream has no read deadline, so a half-open one (a NAT
            # or proxy idle kill, a sleep) is found by TCP keepalive instead, which
            # also keeps such a NAT mapping from idling out.
            _keep_alive(resp)
            self._listening.set()
            async for msg in _sse_messages(resp.content, self._lost_oversize):
                await self._dispatch(msg)

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(self._ping_interval)
            # Re-read first: a renewed bearer rides this ping.
            self._token = await self._read_token()
            await self._leave_dropped()
            await self.request("ping")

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
        return f"the sign-in for {self.server!r} changed; subscribe again to use the new one"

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
            if holder._uris:
                holder._listener.on_gap(list(holder._uris))
        # A URI whose subscribe is unanswered is woken once the answer accepts, as
        # for an update that arrives before it.
        for held in self._pending.values():
            for holder in held:
                held[holder] = True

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
                        pending[holder] = True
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
            await self._answer_server(answer)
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
        async with aiohttp.ClientSession(
            connector=make_connector(), cookie_jar=self._cookies
        ) as session:
            async with session.post(
                self.url,
                data=json.dumps(answer),
                headers=self._headers(accept="application/json, text/event-stream"),
                allow_redirects=False,
                timeout=_timeout(REQUEST_TIMEOUT_SECS),
            ) as resp:
                self._check_status(resp.status, resp.headers)

    async def _refuse_uri(self, uri: str, reply: dict[str, Any]) -> None:
        """Record that the server will not hold *uri*; a ref goes only once its refusal is saved."""
        reason = bound_reason(f"{self.server!r} refused the subscribe")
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
            if await holder._paused(self.paused_reason, code):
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


#: Most cookies one upstream session keeps, and their total name and value bytes.
MAX_COOKIES = 16
MAX_COOKIE_BYTES = 8 * 1024


def _cookie_id(morsel: Any) -> tuple[str, str, str]:
    return (str(morsel.get("domain", "")), str(morsel.get("path", "")), morsel.key)


def _bounded_cookie_jar(aiohttp: Any) -> Any:
    """A cookie jar for one upstream session that keeps at most :data:`MAX_COOKIES`.

    Each cookie is admitted on its own: one that would pass the count or the
    :data:`MAX_COOKIE_BYTES` budget is dropped, the ones already kept (such as a
    replica-affinity cookie set first) stay, and the overflow is logged as a count
    only, never a cookie name or value.
    """

    class _BoundedCookieJar(aiohttp.CookieJar):  # type: ignore[misc, name-defined]
        def _apply(self, cookies: Any, response_url: Any) -> None:
            if response_url is None:
                super().update_cookies(cookies)
            else:
                super().update_cookies(cookies, response_url)

        def update_cookies(self, cookies: Any, response_url: Any = None) -> None:
            items = list(cookies.items()) if hasattr(cookies, "items") else list(cookies)
            dropped = 0
            for name, value in items:
                # The jar's own identity of each kept cookie (domain, path, name):
                # what one update adds or replaces is judged against all the rest.
                before = {_cookie_id(m): m.value for m in self}
                # The kept cookies of this name, whole (path, domain, expiry), so a
                # refused replacement puts back exactly what was accepted.
                prior = [copy.copy(m) for m in self if m.key == name]
                self._apply({name: value}, response_url)
                kept = list(self)
                size = sum(len(m.key) + len(m.value) for m in kept)
                if len(kept) > MAX_COOKIES or size > MAX_COOKIE_BYTES:
                    # Cookies already kept (an affinity cookie) stay; only what this
                    # update added or changed goes, and a replaced one comes back.
                    self.clear(lambda m: before.get(_cookie_id(m)) != m.value)
                    for old in prior:
                        if _cookie_id(old) not in {_cookie_id(m) for m in self}:
                            self._apply({name: old}, response_url)
                    dropped += 1
            if dropped:
                logger.warning(
                    "remote holder: a server set more cookies than kept; %d dropped", dropped
                )

    return _BoundedCookieJar(unsafe=True)


#: TCP keepalive on the listen stream: first probe after this long idle, then
#: every interval, dead after the count of unanswered probes (about 2 minutes).
LISTEN_KEEPALIVE_IDLE_SECS = 60
LISTEN_KEEPALIVE_INTERVAL_SECS = 15
LISTEN_KEEPALIVE_PROBES = 4


def _keep_alive(resp: Any) -> bool:
    """Turn on TCP keepalive for *resp*'s socket; whether it was set."""
    import socket

    connection = getattr(resp, "connection", None)
    transport = getattr(connection, "transport", None)
    sock = transport.get_extra_info("socket") if transport is not None else None
    if sock is None:
        return False
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for name, value in (
            # Linux names TCP_KEEPIDLE; macOS calls the same option TCP_KEEPALIVE.
            ("TCP_KEEPIDLE", LISTEN_KEEPALIVE_IDLE_SECS),
            ("TCP_KEEPALIVE", LISTEN_KEEPALIVE_IDLE_SECS),
            ("TCP_KEEPINTVL", LISTEN_KEEPALIVE_INTERVAL_SECS),
            ("TCP_KEEPCNT", LISTEN_KEEPALIVE_PROBES),
        ):
            option = getattr(socket, name, None)
            if option is not None:
                sock.setsockopt(socket.IPPROTO_TCP, option, value)
    except OSError:
        return False
    return True


def _timeout(total: Optional[float]) -> Any:
    import aiohttp

    return aiohttp.ClientTimeout(total=total, sock_read=None if total is None else total)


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
    ) -> None:
        self.target = target
        self._listener = listener
        self._uris: list[str] = list(uris)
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
        link.attach(self)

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

    async def _paused(self, reason: str, code: str) -> bool:
        """Save a whole-holder pause; whether it was saved."""
        if not await self._listener.on_paused(reason, list(self._uris)):
            return False
        self.paused_reason = reason
        self.paused_code = code
        return True

    async def _refused(self, uri: str, reason: str) -> bool:
        """Save a refused URI and stop tracking it; whether it was saved."""
        if not await self._listener.on_refused(uri, reason):
            return False
        if uri in self._uris:
            self._uris.remove(uri)
        return True


# -- production adapters --------------------------------------------------------


@dataclass(frozen=True)
class RemoteEntry:
    """A session's ``url`` entry for one server, as its agent spec declares it."""

    url: str
    #: Empty when the holder can serve it; else why not (``transport_unsupported``).
    unsupported: str = ""
    #: The agent and work directory the entry was resolved for, so a restore can
    #: check that the session still has it before dialing out.
    agent: str = ""
    work_dir: str = ""
    #: The entry's ``headersHelper`` argv, ``()`` when it names none.
    helper: tuple[str, ...] = ()
    #: Some of the server's tools are switched off for the session, so its
    #: subscriptions are refused ``denied`` whichever sign-in serves it (RFC §7).
    tools_denied: bool = False


def classify_entry(spec: Any) -> Optional[RemoteEntry]:
    """The :class:`RemoteEntry` for an ``mcpServers`` value, ``None`` when it is not a url entry."""
    if not isinstance(spec, dict):
        return None
    url = spec.get("url")
    if not isinstance(url, str) or not url:
        return None
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:  # e.g. an IPv6 host with no closing bracket
        return RemoteEntry(url=url, unsupported="its url cannot be parsed")
    loopback = host in ("localhost", "127.0.0.1", "::1")
    if spec.get("type") == "sse":
        why = "it is an SSE server; only Streamable HTTP servers can be subscribed"
    elif parts.scheme not in ("http", "https") or not host:
        why = "its url is not an http(s) url"
    elif parts.scheme == "http" and not loopback:
        why = "its url is plain http to a host that is not loopback"
    elif spec.get("headers"):
        why = "its entry sets headers, which the holder never sends"
    elif not url.isascii():
        why = "its url is not ASCII"
    else:
        why = ""
    from kiro_crew.mcp_gateway.remote_sign_in import helper_argv

    helper = helper_argv(spec.get("headersHelper")) or ()
    return RemoteEntry(url=url, unsupported=why, helper=helper)


#: The prefix of a sign-in key for an edition provider's bearer.
EDITION_SIGN_IN_PREFIX = "edition:"
#: The prefix of a sign-in key for an entry's own ``headersHelper``.
HELPER_SIGN_IN_PREFIX = "helper:"


def sign_in_key(url: str, agent: str = "", work_dir: str = "", helper: tuple[str, ...] = ()) -> str:
    """What identifies the sign-in a holder presents on *url*: links, readers and
    pins are keyed by it, so two sign-ins never share a link.

    ``edition:<name>`` when an edition provider serves *url*. Else, for an entry with a
    ``headersHelper``, a digest of the helper's argv with the agent and checkout it
    runs for (``helper:<digest>``): entries with different helpers, or one helper
    for different owners, never share. Empty when neither: nothing to present.
    """
    from kiro_crew.mcp_gateway.remote_sign_in import provider_for

    # A lookup that fails raises: the caller retries, never falls back to the helper.
    provider = provider_for(url)
    if provider is not None:
        # Tagged by source: no provider name can make the helper mint instead.
        return EDITION_SIGN_IN_PREFIX + provider.name
    if not helper:
        return ""
    parts = "\x00".join((agent, work_dir, *helper))
    return HELPER_SIGN_IN_PREFIX + hashlib.sha256(parts.encode("utf-8")).hexdigest()[:16]


def entry_sign_in(entry: "RemoteEntry") -> str:
    """:func:`sign_in_key` for a session's resolved url *entry*."""
    return sign_in_key(entry.url, entry.agent, entry.work_dir, entry.helper)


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
                # The chat is open but its runtime is not (idle, evicted): its last
                # entry still stands; nothing changed, so nothing is cut.
                entry = watcher.entry
                if entry is None:
                    continue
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
    """Drop *reader* at its deadline if it is still that key's unclaimed admission reader."""
    held = _ADMITTED.get(key)
    if held is not None and held[0] is reader and held[1] <= time.monotonic():
        reader.drop()
        del _ADMITTED[key]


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
        # A live link's reader: its holders' own lookups vouch for it.
        if lookup is not None and not admission:
            reader.watch(owner, lookup, entry)
        return reader
    held = _ADMITTED.pop(key, None)
    reader = held[0] if held is not None else ProviderTokenReader(url, sign_in=sign_in)
    if held is not None and not admission:
        # A holder takes the admission reader over: its bearer, not its owners.
        reader.claim()
    if lookup is not None:
        reader.watch(owner, lookup, entry)
    if admission:
        _ADMITTED[key] = (reader, time.monotonic() + ADMISSION_READER_SECS)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a sync caller): the next call sweeps it
            pass
        else:
            loop.call_later(ADMISSION_READER_SECS, _expire_admitted, key, reader)
        while len(_ADMITTED) > MAX_ADMISSION_READERS:
            oldest = next(iter(_ADMITTED))
            _ADMITTED.pop(oldest)[0].drop()
    else:
        _READERS[key] = reader
    return reader


#: The service passes the entry lookup, sign-in key and owner to this factory.
provider_token_reader.entry_aware = True  # type: ignore[attr-defined]


class AddressLookupUnavailable(Exception):
    """The url's host could not be resolved right now (a temporary resolver failure
    or a timeout): its addresses were not checked, so nothing connects, but the
    entry itself is not refused."""


#: ``getaddrinfo`` answers that mean "try again", not "no such host" (POSIX
#: ``EAI_AGAIN``, Windows ``WSATRY_AGAIN``).
_TRANSIENT_LOOKUP_ERRNOS = frozenset({getattr(socket, "EAI_AGAIN", -3), 11002})


def _resolve_or_unavailable(host: str, port: int) -> list[str]:
    from kiro_crew.link_unfurl import _default_resolve

    try:
        return _default_resolve(host, port)
    except socket.gaierror as exc:
        if exc.errno in _TRANSIENT_LOOKUP_ERRNOS:
            raise AddressLookupUnavailable(host) from None
        raise
    except TimeoutError:
        raise AddressLookupUnavailable(host) from None


async def vetted_connector(url: str, *, limit: int = 1) -> Callable[[], Any]:
    """Vet *url* as remote discovery vets it; a maker of connectors pinned to the result,
    each with at most *limit* connections.

    A resolver that cannot answer right now raises :class:`AddressLookupUnavailable`;
    any other failure of the vet is a refusal (``UnfurlRejected``).
    """
    from kiro_crew.link_unfurl import pinned_connector, vet_unfurl_url

    try:
        vetted = await asyncio.wait_for(
            asyncio.to_thread(
                vet_unfurl_url,
                url,
                allow_any_port=True,
                allow_private=True,
                resolve=_resolve_or_unavailable,
            ),
            REQUEST_TIMEOUT_SECS,
        )
    except asyncio.TimeoutError:
        raise AddressLookupUnavailable(url) from None
    return lambda: pinned_connector(vetted, limit=limit)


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
    return RemoteEntry(
        url=entry.url,
        unsupported=entry.unsupported,
        agent=agent,
        work_dir=work_dir,
        helper=entry.helper,
        tools_denied=tools_denied,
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
