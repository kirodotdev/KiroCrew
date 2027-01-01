"""One upstream MCP session per remote server, shared by every agent runtime of the gateway.

A KAS engine runs one MCP pool per process, so each agent runtime opened its own
session on a remote (``url``) server through its own header bridge
(:mod:`kiro_crew.kas_http_bridge`). A hosted server that caps sessions per person
(the same cap the remote resource holder names, RFC remote-resource-subscriptions
§4.11.3) then refuses the runtimes past its cap with 429. For a url entry whose
endpoint an edition sign-in provider serves (``remote_sign_in.provider_for``: the
gateway person's own sign-in, so one session is the right number), each runtime's
bridge talks to this gateway instead (:mod:`kiro_crew.kas_share_bridge`), and this
module relays every message over ONE upstream Streamable HTTP session:

* ``initialize`` goes upstream once, with the first caller's params; its result is
  kept and every later caller's ``initialize`` is answered from it. Each caller gets
  a downstream session id of its own; ``notifications/initialized`` is not sent again.
* A caller's request goes upstream under an id unique to the shared session, and
  every answer on that request's own POST (JSON or an event stream) comes back on
  the caller's POST with the caller's id. ``notifications/cancelled`` and a request's
  ``progressToken`` are mapped the same way. A server request on that stream (an
  elicitation) reaches that caller unchanged; its answer is forwarded unchanged.
* The bearer is the provider's (the remote holder's :class:`ProviderTokenReader`),
  added here and never returned. A 401 mints once more and resends once; a 404 on
  the shared session (the server forgot it) starts a new one with the kept
  ``initialize`` and resends once. Any other refusal (a 429 limit, a 5xx) is
  relayed with its status, ``Retry-After`` and body, and never retried here.

A share is for one provider account (the registry key is endpoint, sign-in and account)
and never changes it. Each call reads the provider's account once and runs, whole, on
that account's share: its POST, retries, re-mints and slot wait. When the account
changes, the other account's share is closed (its upstream session ended, its queued
and in-flight calls failed) and the new account gets a share; a closed share's
downstream sessions are answered as ended, so the bridge starts a new session without
sending the call again. Nothing is ever resent across accounts.

No GET listen stream is opened, as the bridge opens none: resource subscriptions
stay on the holder's own link. No bearer, header value or message body is logged.
"""

from __future__ import annotations

import asyncio
import email.utils
import hashlib
import hmac
import itertools
import json
import logging
import math
import random
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import timezone
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

#: The route a share bridge posts to (a strict internal path, Unix socket only).
SHARE_PATH = "/api/remote-mcp-share"
SHARE_HEADER = "X-Crew-Share"
SHARE_TOKEN_HEADER = "X-Crew-Share-Token"
#: Marks an answer as the gateway's own refusal, not the remote server's.
REFUSAL_HEADER = "X-Crew-Share-Refusal"
#: The ``code`` of the refusal for a session an account change ended (not replayable).
ACCOUNT_CHANGED_CODE = "account_changed"
_SESSION_HEADER = "Mcp-Session-Id"
_PROTOCOL_HEADER = "MCP-Protocol-Version"
#: Most of a refusal's body relayed to the caller.
_MAX_REFUSAL_BYTES = 16 * 1024
#: Largest single message relayed, either way: a tool result (a file read) or a call's
#: arguments (a file written) can be large.
MAX_MESSAGE_BYTES = 64 * 1024 * 1024
#: How long one read from the server may block: a tool call can run for minutes.
READ_TIMEOUT_SECS = 600.0
#: How often an open tool stream sends the runtime a comment line, well inside the
#: bridge's own 600 s read timeout.
KEEPALIVE_SECS = 30.0
#: Downstream sessions kept per share; the oldest is forgotten first. A forgotten
#: caller is answered 404 and initializes again, which the kept result answers.
MAX_CALLERS = 4096
#: Unanswered server requests kept per caller; the oldest is withdrawn first.
MAX_ASKED = 64
#: The ids server requests are delivered to callers under.
_ASK_IDS = itertools.count(1)
#: A message at most this large is never counted against :data:`MAX_HELD_BYTES`.
_FREE_BYTES = 64 * 1024
#: Bytes the large messages waiting in a share (read, not yet sent) may hold together.
MAX_HELD_BYTES = 256 * 1024 * 1024
#: How long a request waits for a request slot before it is answered busy and not
#: sent: well inside the bridge's 600 s read, so a runtime never sees a failure for a
#: call that is sent later.
SLOT_WAIT_SECS = 120.0
#: After the server answers 429, no new request is sent upstream for its full
#: ``Retry-After``, and for at least this many seconds doubled per 429 in a row (that
#: backoff, not the server's wait, capped at :data:`LIMIT_BACKOFF_MAX_SECS`), plus up to
#: a quarter more of random jitter. A new request is answered 429 locally meanwhile, so
#: runtimes that retry at once do not reach the server; answers to server requests,
#: cancellations and other notifications still go through. A 2xx starts the count over.
LIMIT_BACKOFF_FIRST_SECS = 5.0
LIMIT_BACKOFF_MAX_SECS = 900.0
#: How long ending one upstream session may take (gateway shutdown waits on it).
_CLOSE_TIMEOUT_SECS = 5.0
#: How long reading the provider's account may take before the call is refused.
_ACCOUNT_READ_SECS = 10.0
#: Connections the share may hold open to its one vetted url: a tool's event stream
#: stays open while it runs, and its elicitation answer and every other runtime's
#: requests need connections of their own beside it.
_CONNECTIONS = 32
#: Of those, how many requests (calls that may hold a stream open) may use at once;
#: the rest stay free for answers to server requests and cancellations, which a
#: call waiting on its prompt needs to finish.
_REQUEST_SLOTS = _CONNECTIONS - 4
_JSONRPC_SERVER_ERROR = -32000
#: What a caller is told when the server's answer was larger than the share relays.
_TOO_BIG = (
    f"its answer is larger than the {MAX_MESSAGE_BYTES // (1024 * 1024)} MiB" " Kiro Crew relays"
)


class _Withdrawn(Exception):
    """A request its caller cancelled before it was sent: it never goes upstream."""


class _Busy(Exception):
    """A request that found no free request slot in time: it was not sent."""


class _Refused(Exception):
    """The remote server refused a message: relayed to the caller as it answered."""

    def __init__(
        self, status: int, headers: dict[str, str], body: bytes, *, local: bool = False
    ) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.headers = headers
        self.body = body
        #: The share refused before sending anything (no live handshake, or the session
        #: a bound frame belongs to has ended), not the remote server.
        self.local = local


class _Closed(_Refused):
    """The share was closed whole (the provider's account changed): nothing more runs on it."""

    def __init__(self) -> None:
        super().__init__(404, {}, b'{"error":"account_changed"}', local=True)


@dataclass
class _Caller:
    #: The caller's own ids of its requests in flight, by the upstream id they went as.
    inflight: dict[Any, str] = field(default_factory=dict)
    #: Upstream ids of its requests not on the wire right now: waiting for a request
    #: slot, or between a refused attempt and its resend (a re-mint, a renewal).
    unsent: set[str] = field(default_factory=set)
    #: Its requests it cancelled (whether or not an attempt was on the wire then): no
    #: further attempt of one is sent.
    cancelled: set[str] = field(default_factory=set)
    #: Its downstream session ended (DELETE, or forgotten for room): no request of it
    #: is sent from now on.
    closed: bool = False
    #: Server requests (elicitations) delivered to this caller and not yet answered,
    #: by the share-unique id they were delivered under (:func:`_id_key`), each with
    #: the server's own id, the upstream session that asked it and the call whose
    #: stream carried it: only this caller may answer each, once, only on that session,
    #: and only while that call is open. At most :data:`MAX_ASKED`.
    asked: "OrderedDict[str, tuple[Any, str, object]]" = field(default_factory=OrderedDict)


class _Pending:
    """One request's send state on its caller, so a cancellation that races its sends
    stops every attempt still to come instead of reaching a session that never saw it."""

    def __init__(self, caller: _Caller, upstream_id: str) -> None:
        self._caller, self._id = caller, upstream_id
        caller.unsent.add(upstream_id)

    def cancelled(self) -> bool:
        return self._caller.closed or self._id in self._caller.cancelled

    def sending(self, now: bool) -> None:
        if now:
            self._caller.unsent.discard(self._id)
        else:
            self._caller.unsent.add(self._id)


def _http_date(value: Optional[str]) -> Optional[float]:
    """An HTTP-date as a POSIX time; ``-0000`` (no zone named) is UTC. Junk is None."""
    try:
        when = email.utils.parsedate_to_datetime((value or "").strip())
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


def _retry_after_secs(value: Optional[str], date: Optional[str] = None) -> float:
    """A ``Retry-After`` in seconds: delta-seconds, or an HTTP-date (RFC 9110 section
    10.2.3) as the seconds from the response's own ``Date`` to it, so a gateway clock
    that runs ahead of the server's does not shorten the wait. With no usable ``Date``
    the local clock is the reference. A past date or junk is 0."""
    text = (value or "").strip()
    try:
        secs = float(text)
    except ValueError:
        until = _http_date(text)
        if until is None:
            return 0.0
        sent = _http_date(date)
        secs = until - (time.time() if sent is None else sent)
    return secs if math.isfinite(secs) and secs > 0 else 0.0


def _id_key(value: Any) -> str:
    """A JSON-RPC id as a set key that keeps ``1`` and ``"1"`` apart."""
    return json.dumps(value, sort_keys=True)


#: Reads the current bearer: ``.access_token`` and ``.revision``, or ``None``.
TokenReader = Callable[[], Awaitable[Any]]
#: Makes the aiohttp client session the share posts with.
ClientFactory = Callable[[], Awaitable[Any]]


class SharedRemoteSession:
    """One upstream MCP session on one url, for ONE provider account, relayed for every
    caller of that account. It never changes account: a switch closes it whole and the
    next call gets a share of its own (:func:`_session_for`)."""

    def __init__(
        self,
        url: str,
        server: str,
        tokens: TokenReader,
        client: ClientFactory,
        account: str = "",
    ) -> None:
        self.url = url
        self.server = server
        self.account = account
        self._tokens = tokens
        self._client_factory = client
        self._client: Any = None
        self._token: Any = None
        self._session_id = ""
        self._protocol = ""
        self._init_params: Optional[dict[str, Any]] = None
        self._init_result: Optional[dict[str, Any]] = None
        self._lock = asyncio.Lock()
        self._ids = itertools.count(1)
        self._callers: "OrderedDict[str, _Caller]" = OrderedDict()
        #: The client each open response came from, by ``id(response)``.
        self._leases: dict[int, Any] = {}
        #: Clients no new send uses, each closed with its last use.
        self._retired: list[Any] = []
        #: Sends in progress or responses open, by ``id(client)``.
        self._users: dict[int, int] = {}
        self._client_lock = asyncio.Lock()
        self._request_slots = asyncio.Semaphore(_REQUEST_SLOTS)
        #: Bytes the large messages waiting to be sent hold (:class:`_BodyHold`).
        self.held_bytes = 0
        #: Responses holding a request slot, by ``id(response)``.
        self._slotted: set[int] = set()
        #: Upstream sessions this share started (for tests and the E2E).
        self.sessions_started = 0
        #: Monotonic clock; a test replaces it.
        self._clock: Callable[[], float] = time.monotonic
        #: Nothing is sent upstream before this time (:meth:`_limited`), the 429s in a
        #: row that set it, and when the last of them was counted.
        self._not_before = 0.0
        self._limit_streak = 0
        self._limit_counted_at = float("-inf")
        #: Closed whole: nothing more is admitted, sent or published.
        self._closed = False

    def shut(self) -> None:
        """Refuse every further use, before anything awaits: queued and in-flight calls
        fail, no handshake publishes, no request is sent."""
        self._closed = True

    def _refuse_if_closed(self) -> None:
        if self._closed:
            raise _Closed()

    # -- callers -------------------------------------------------------------

    def _new_caller(self) -> str:
        sid = secrets.token_urlsafe(24)
        self._callers[sid] = _Caller()
        while len(self._callers) > MAX_CALLERS:
            self._callers.popitem(last=False)[1].closed = True
        return sid

    def caller(self, sid: str) -> Optional[_Caller]:
        found = self._callers.get(sid)
        if found is not None:
            self._callers.move_to_end(sid)
        return found

    def forget(self, sid: str) -> None:
        """End a caller's downstream session: none of its requests is sent from now on
        (one already on the wire finishes)."""
        gone = self._callers.pop(sid, None)
        if gone is not None:
            gone.closed = True

    # -- upstream ------------------------------------------------------------

    async def _bearer(self, refused: Any = None) -> tuple[str, Any]:
        """``(bearer, token)`` for one send. The reader is asked every time: it keeps the
        token until expiry itself, and checks each time that the provider still serves
        this endpoint under this sign-in. *refused* is the token a 401 answered, reported
        by its own revision, so a late 401 never drops a newer token."""
        if refused is not None:
            report = getattr(self._tokens, "refused", None)
            if callable(report):
                report(getattr(refused, "revision", ""))
        token = await self._tokens()
        access = getattr(token, "access_token", None)
        if not isinstance(access, str) or not access:
            raise _Refused(401, {}, b'{"error":"not_signed_in"}')
        self._token = token
        return access, token

    def _headers(
        self, bearer: str, session_id: str, protocol: Optional[str] = None
    ) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {bearer}",
        }
        if session_id:
            headers[_SESSION_HEADER] = session_id
        version = self._protocol if protocol is None else protocol
        if version:
            headers[_PROTOCOL_HEADER] = version
        return headers

    async def _client_session(self) -> Any:
        if self._client is None or getattr(self._client, "closed", False):
            # One maker at a time: two sends that both found no client would each make
            # one, and the one overwritten would never be closed.
            async with self._client_lock:
                if self._client is None or getattr(self._client, "closed", False):
                    self._client = await self._client_factory()
        return self._client

    def _use(self, client: Any) -> None:
        """Count a send on *client*, from before its POST until its response is released."""
        self._users[id(client)] = self._users.get(id(client), 0) + 1

    def _unuse(self, client: Any) -> None:
        """End one use of *client*; a retired client closes with its last use."""
        left = self._users.get(id(client), 1) - 1
        if left > 0:
            self._users[id(client)] = left
            return
        self._users.pop(id(client), None)
        if client in self._retired:
            self._retired.remove(client)
            asyncio.ensure_future(_close_client(client))

    async def _drop_client(self, client: Any) -> None:
        """Retire *client*: no new send uses it. It is closed with its last use, so a
        call another runtime already sent on it (waiting for headers, or reading a
        stream) ends as it would have."""
        if self._client is client:
            self._client = None
        if self._users.get(id(client), 0) > 0:
            if client not in self._retired:
                self._retired.append(client)
        else:
            await _close_client(client)

    def release(self, resp: Any) -> None:
        """Release a response :meth:`post` returned, ending its use of the client and
        giving back the request slot it held."""
        resp.release()
        client = self._leases.pop(id(resp), None)
        if client is not None:
            self._unuse(client)
        if id(resp) in self._slotted:
            self._slotted.discard(id(resp))
            self._request_slots.release()

    async def _send(
        self, frame: dict[str, Any], session_id: str, bearer: str, protocol: Optional[str] = None
    ) -> Any:
        """POST *frame*; the open aiohttp response, or :class:`_Refused` for a non-2xx."""
        import aiohttp

        client = await self._client_session()
        # After the last wait before the POST: a request that queued for a slot or a
        # client across an account switch is refused here, never sent.
        self._refuse_if_closed()
        if "method" in frame and "id" in frame:
            self._refuse_if_limited()
        self._use(client)
        sent_at = self._clock()
        try:
            resp = await client.post(
                self.url,
                data=json.dumps(frame, separators=(",", ":")),
                headers=self._headers(bearer, session_id, protocol),
                allow_redirects=False,
            )
        except aiohttp.ClientConnectorError:
            # Nothing was sent. The client is pinned to the addresses vetted when it was
            # made; a fresh one vets the url again, so a host that moved is reached at
            # its new address on the next send. This send is not replayed.
            self._unuse(client)
            await self._drop_client(client)
            raise
        except BaseException:
            self._unuse(client)
            raise
        if 200 <= resp.status < 300:
            self._limit_streak = 0
            self._leases[id(resp)] = client
            return resp
        relayed = {k: resp.headers[k] for k in ("Retry-After", "Content-Type") if k in resp.headers}
        if resp.status == 429:
            # From the status line and headers: a slow or cut body must not delay the hold.
            self._limited(relayed.get("Retry-After"), resp.headers.get("Date"), sent_at)
        try:
            body = await _read_all(resp.content, _MAX_REFUSAL_BYTES, cut=True) or b""
        finally:
            resp.release()
            self._unuse(client)
        raise _Refused(resp.status, relayed, body)

    def _limited(
        self,
        retry_after: Optional[str],
        date: Optional[str] = None,
        sent_at: Optional[float] = None,
    ) -> None:
        """Record a 429: hold every upstream send until its ``Retry-After`` and the
        backoff for this many 429s in a row have both passed (with jitter).

        A 429 to a request sent (*sent_at*) before the last counted 429 arrived is the
        same limit episode: it is not another 429 in a row and adds no backoff, so
        requests in flight together set one backoff step; it can still lengthen the hold
        by its own ``Retry-After``. After a success (a streak of 0) any 429 counts."""
        counted = sent_at is None or self._limit_streak == 0 or sent_at >= self._limit_counted_at
        backoff = 0.0
        if counted:
            self._limit_streak += 1
            self._limit_counted_at = self._clock()
            backoff = min(
                LIMIT_BACKOFF_FIRST_SECS * 2 ** min(self._limit_streak - 1, 20),
                LIMIT_BACKOFF_MAX_SECS,
            )
        # The server's own wait is never shortened; only the local backoff is capped.
        wait = max(_retry_after_secs(retry_after, date), backoff)
        if wait <= 0:
            return
        wait += random.uniform(0, wait / 4)
        self._not_before = max(self._not_before, self._clock() + wait)
        logger.info(
            "remote share %r: the server is limiting this sign-in (429 #%d); holding sends"
            " for %.0f s",
            self.server,
            self._limit_streak,
            wait,
        )

    def _refuse_if_limited(self) -> None:
        """Answer a new request 429 locally, without sending, while a server limit is
        being waited out."""
        left = self._not_before - self._clock()
        if left > 0:
            raise _Refused(
                429,
                {"Retry-After": str(math.ceil(left)), "Content-Type": "application/json"},
                b'{"error":"rate_limited","reason":"waiting out the server\'s Retry-After"}',
                local=True,
            )

    async def _start(self, params: dict[str, Any]) -> dict[str, Any]:
        """Initialize a new upstream session with *params* and publish it; its ``result``.

        Under the lock. The session id, protocol and result are published together, only
        once ``notifications/initialized`` was accepted; until then nothing changes, and a
        session the server granted for a handshake that did not finish is ended.
        """
        frame = {
            "jsonrpc": "2.0",
            "id": f"kc-share-init-{next(self._ids)}",
            "method": "initialize",
            "params": params,
        }
        bearer, token = await self._bearer()
        try:
            resp = await self._send(frame, "", bearer, "")
        except _Refused as exc:
            if exc.status != 401:
                raise
            bearer, token = await self._bearer(refused=token)
            resp = await self._send(frame, "", bearer, "")
        session_id = resp.headers.get(_SESSION_HEADER, "")
        protocol = ""
        try:
            too_big: list[bool] = []
            try:
                answer = None
                async for msg in _messages(resp, lambda: too_big.append(True)):
                    if msg.get("id") == frame["id"] and "method" not in msg:
                        answer = msg
                        break
            finally:
                self.release(resp)
            if answer is None or not isinstance(answer.get("result"), dict):
                error = answer.get("error") if isinstance(answer, dict) else None
                if answer is None and too_big:
                    error = _TOO_BIG
                raise _Refused(
                    502, {"Content-Type": "application/json"}, json.dumps(error).encode()
                )
            result = answer["result"]
            version = result.get("protocolVersion")
            protocol = version if isinstance(version, str) else ""
            done = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            bearer, token = await self._bearer()
            try:
                resp = await self._send(done, session_id, bearer, protocol)
            except _Refused as exc:
                if exc.status != 401:
                    raise
                # The bearer expired between the two messages: once more, fresh, on the
                # session the server just granted.
                bearer, token = await self._bearer(refused=token)
                resp = await self._send(done, session_id, bearer, protocol)
            self.release(resp)
            if self._closed:
                raise _Refused(503, {}, b'{"error":"account_changed"}')
        except BaseException:
            # The server granted a session the handshake did not finish (its answer was
            # cut off, malformed, or the handshake refused): end it, so a retry does not
            # hold a second slot against the cap.
            await self._end(session_id, protocol)
            raise
        self._session_id, self._protocol, self._init_result = session_id, protocol, result
        self.sessions_started += 1
        logger.info(
            "remote share %r: started upstream session %d", self.server, self.sessions_started
        )
        return result

    async def _end(self, session_id: str, protocol: Optional[str] = None) -> None:
        """DELETE *session_id* upstream so the server frees its slot; best effort, bounded.

        With a bearer read for this request (the last one may have expired while idle),
        and once more with a fresh one when that is refused."""
        if not session_id:
            return
        try:
            # A retired client is no obstacle: _delete gets a freshly vetted one.
            await asyncio.wait_for(self._delete(session_id, protocol), _CLOSE_TIMEOUT_SECS)
        except Exception:  # noqa: BLE001 - the server ends an idle session itself
            pass

    async def _delete(self, session_id: str, protocol: Optional[str]) -> None:
        bearer, token = await self._bearer()
        for attempt in range(2):
            client = await self._client_session()
            resp = await client.delete(
                self.url, headers=self._headers(bearer, session_id, protocol), allow_redirects=False
            )
            status = resp.status
            resp.release()
            if status != 401 or attempt:
                return
            bearer, token = await self._bearer(refused=token)

    async def initialize(self, params: Any) -> tuple[dict[str, Any], str]:
        """``(result, caller session id)`` for one caller's ``initialize``."""
        async with self._lock:
            if self._closed:
                raise _Refused(503, {}, b'{"error":"account_changed"}')
            result = self._init_result
            if result is None:
                self._init_params = dict(params) if isinstance(params, dict) else {}
                result = await self._start(self._init_params)
            return result, self._new_caller()

    async def _renew(self, stale: str) -> None:
        """Start a new upstream session in place of *stale*, once for concurrent callers.

        The stale handshake is withdrawn first: if the new one fails, the next caller's
        ``initialize`` starts afresh instead of being answered from a dead session.
        """
        async with self._lock:
            if self._session_id != stale or self._init_params is None or self._closed:
                return
            logger.info(
                "remote share %r: the server forgot its session; starting a new one", self.server
            )
            self._session_id, self._init_result = "", None
            # A server request of the old session cannot be answered on the new one.
            for caller in self._callers.values():
                caller.asked.clear()
            await self._start(self._init_params)

    @property
    def session_id(self) -> str:
        return self._session_id

    def _live(self, bound: Optional[str]) -> str:
        """The session to send on now: the live one, which must be *bound* when given.

        A server may run without sessions (no ``Mcp-Session-Id`` on its ``initialize``
        answer): its session id is ``""``, and a finished handshake is still live."""
        self._refuse_if_closed()
        if self._init_result is None:
            raise _Refused(404, {}, b'{"error":"session_not_found"}', local=True)
        if bound is not None and bound != self._session_id:
            raise _Refused(404, {}, b'{"error":"session_not_found"}', local=True)
        return self._session_id

    async def post(
        self,
        frame: dict[str, Any],
        *,
        session: Optional[str] = None,
        pending: Optional[_Pending] = None,
    ) -> tuple[Any, str]:
        """POST *frame* on the shared session: ``(open response, session it went on)``,
        the response released with :meth:`release`. A 401 mints once more and a 404 on
        the live session starts a new one, each at most once per frame and in either
        order (an idle spell expires both), each followed by one resend.

        *session* binds *frame* to the upstream session it belongs to (the answer to a
        server request, a cancellation): it is sent on that session only, and never
        resent on a new one, which never asked for it. The live session is read again
        after every wait, since another caller may have renewed it meanwhile.

        A request's *pending* state is checked before every attempt: one its caller
        cancelled meanwhile is not sent again (:class:`_Withdrawn`). A request that
        finds no slot within :data:`SLOT_WAIT_SECS` is not sent (:class:`_Busy`)."""
        self._live(session)
        if "method" in frame and "id" in frame:
            self._refuse_if_limited()
            # A request may hold its stream open until it is answered: it takes a slot,
            # held until its response is released, so answers and cancellations always
            # find a connection.
            try:
                await asyncio.wait_for(self._request_slots.acquire(), SLOT_WAIT_SECS)
            except asyncio.TimeoutError:
                raise _Busy() from None
            try:
                resp, sent_on = await self._post(frame, session, pending)
            except BaseException:
                self._request_slots.release()
                raise
            self._slotted.add(id(resp))
            return resp, sent_on
        return await self._post(frame, session, pending)

    async def _post(
        self, frame: dict[str, Any], session: Optional[str], pending: Optional[_Pending]
    ) -> tuple[Any, str]:
        bearer, token = await self._bearer()
        minted = renewed = False
        while True:
            if pending is not None:
                # Make (and vet) the client while the request is still unsent: from the
                # check below to the POST nothing waits, so a cancel or a closed caller
                # recorded during that wait stops this attempt.
                await self._client_session()
            session_id = self._live(session)
            if pending is not None:
                if pending.cancelled():
                    raise _Withdrawn()
                pending.sending(True)
            try:
                return await self._send(frame, session_id, bearer), session_id
            except _Refused as exc:
                if pending is not None:
                    pending.sending(False)
                if exc.status == 401 and not minted:
                    minted = True
                    bearer, token = await self._bearer(refused=token)
                    continue
                if exc.status == 404 and session is None and session_id and not renewed:
                    renewed = True
                    await self._renew(session_id)
                    bearer, token = await self._bearer()
                    continue
                raise

    def upstream_id(self, caller: _Caller, own_id: Any) -> str:
        upstream = f"kc-share-{next(self._ids)}"
        caller.inflight[upstream] = own_id
        return upstream

    async def close(self) -> None:
        """Close this share whole: refuse every further use, end the upstream session
        (best effort, with the bearer already held, never a new mint) and close every client."""
        self.shut()
        end = getattr(self._tokens, "end", None)
        if callable(end):
            end()
        try:
            await self._end(self._session_id)
        finally:
            clients = [c for c in (self._client, *self._retired) if c is not None]
            self._client, self._session_id = None, ""
            self._retired.clear()
            for client in clients:
                await _close_client(client)


async def _messages(
    resp: Any, on_oversize: Callable[[], None] = lambda: None
) -> AsyncIterator[dict[str, Any]]:
    """Each JSON-RPC object of an answer: a JSON body, or each event of a stream.
    A body or event over :data:`MAX_MESSAGE_BYTES` is skipped and *on_oversize* called."""
    from kiro_crew.mcp_gateway.resource_holder_http import _is_event_stream, _sse_messages

    if _is_event_stream(resp.headers):
        async for msg in _sse_messages(resp.content, on_oversize, limit=MAX_MESSAGE_BYTES):
            yield msg
        return
    body = await _read_all(resp.content, MAX_MESSAGE_BYTES)
    if body is None:
        on_oversize()
        return
    for msg in _objects(body):
        yield msg


async def _read_all(content: Any, limit: int, *, cut: bool = False) -> Optional[bytes]:
    """The whole body up to EOF (one ``read()`` returns only what has arrived so far);
    past *limit*, ``None``, or with *cut* its first *limit* bytes."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in content.iter_chunked(64 * 1024):
        size += len(chunk)
        chunks.append(chunk)
        if size > limit:
            return b"".join(chunks)[:limit] if cut else None
    return b"".join(chunks)


def _objects(data: bytes) -> list[dict[str, Any]]:
    """The JSON-RPC objects of one JSON body (the holder's event parser, on a whole body)."""
    from kiro_crew.mcp_gateway.resource_holder_http import _sse_event

    return _sse_event([data])


def _mapped_back(
    msg: dict[str, Any],
    caller: _Caller,
    progress: dict[str, Any],
    call: object,
    session: str,
) -> Optional[dict[str, Any]]:
    """*msg* as the caller sees it: an answer under its own id, its own progress token;
    ``None`` for a server request refused because the caller already holds
    :data:`MAX_ASKED` unanswered ones (see :func:`_over_capacity`).

    A server request is delivered under an id of the share's own, never the server's:
    a session started later may reuse the server's id, and an answer must reach the
    request it answers. It is recorded as the caller's to answer, with its session
    and the *call* that carried it, whose end withdraws it. The server's own
    ``notifications/cancelled`` for one names the delivered id and withdraws it."""
    if "method" not in msg and "id" in msg and msg["id"] in caller.inflight:
        msg = {**msg, "id": caller.inflight.pop(msg["id"])}
    elif "method" in msg and "id" in msg:
        if len(caller.asked) >= MAX_ASKED:
            return None
        delivered = f"kc-ask-{next(_ASK_IDS)}"
        caller.asked[_id_key(delivered)] = (msg["id"], session, call)
        msg = {**msg, "id": delivered}
    elif msg.get("method") == "notifications/cancelled" and isinstance(msg.get("params"), dict):
        own = msg["params"].get("requestId")
        for key, (asked, by_session, by_call) in list(caller.asked.items()):
            if by_call is call and by_session == session and _id_key(asked) == _id_key(own):
                del caller.asked[key]
                delivered = json.loads(key)
                msg = {**msg, "params": {**msg["params"], "requestId": delivered}}
                break
    elif msg.get("method") == "notifications/progress" and isinstance(msg.get("params"), dict):
        token = msg["params"].get("progressToken")
        if isinstance(token, str) and token in progress:
            msg = {**msg, "params": {**msg["params"], "progressToken": progress[token]}}
    return msg


def _rewritten(
    msg: dict[str, Any], share: SharedRemoteSession, caller: _Caller
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(frame, progress)``: a caller request under a share-unique id and progress token."""
    frame = {**msg, "id": share.upstream_id(caller, msg["id"])}
    progress: dict[str, Any] = {}
    params = msg.get("params")
    if not isinstance(params, dict):
        return frame, progress
    meta = params.get("_meta")
    if isinstance(meta, dict) and "progressToken" in meta:
        token = f"{frame['id']}-progress"
        progress[token] = meta["progressToken"]
        frame["params"] = {**params, "_meta": {**meta, "progressToken": token}}
    return frame, progress


def _cancel_rewritten(msg: dict[str, Any], caller: _Caller) -> Optional[dict[str, Any]]:
    """A caller's ``notifications/cancelled`` for its own request, or ``None`` when that
    request is not in flight on the share (nothing to cancel)."""
    params = msg.get("params")
    if not isinstance(params, dict):
        return None
    own = params.get("requestId")
    for upstream, mine in caller.inflight.items():
        if mine == own and type(mine) is type(own):
            return {**msg, "params": {**params, "requestId": upstream}}
    return None


# -- registry ----------------------------------------------------------------


@dataclass
class _Share:
    """What every share bridge of one (endpoint, sign-in) presents (an id and a token), and
    the shares behind it: one session per (endpoint, sign-in, account), only the provider's
    current account's at a time."""

    token_digest: bytes
    url: str
    sign_in: str
    #: Makes the share of one account, with a bearer reader of its own.
    make: Callable[[str], SharedRemoteSession]
    sessions: dict[str, SharedRemoteSession] = field(default_factory=dict)
    #: Downstream session ids of the shares an account change closed (the oldest are
    #: forgotten first), so their next call is answered as that and never replayed.
    ended: "OrderedDict[str, None]" = field(default_factory=OrderedDict)

    def owner(self, sid: str) -> Optional[SharedRemoteSession]:
        """The share *sid* was bound to at its ``initialize``, ``None`` once it is closed."""
        for session in self.sessions.values():
            if session.caller(sid) is not None:
                return session
        return None


#: Shares by id; one per (endpoint, sign-in) in this process.
_SHARES: dict[str, _Share] = {}
#: Share id and token by (endpoint, sign-in), so a shared launch snapshot stays stable.
_KEYS: dict[tuple[str, str], tuple[str, str]] = {}
#: Held while a share is looked up or made: projections run on several threads, and two
#: that missed the same key would each make a share, a session each against the cap.
_REGISTER_LOCK = threading.Lock()


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).digest()


def sign_in_for(url: str) -> str:
    """The edition sign-in that makes *url* shareable (``edition:<name>``), else ``""``."""
    from kiro_crew.mcp_gateway.remote_sign_in import provider_for
    from kiro_crew.mcp_gateway.resource_holder_http import EDITION_SIGN_IN_PREFIX

    try:
        provider = provider_for(url)
    except Exception:  # noqa: BLE001 - an unreadable provider shares nothing
        logger.info("remote share: sign-in lookup failed", exc_info=True)
        return ""
    if provider is None or not callable(getattr(provider, "account", None)):
        # A provider that cannot name the account its bearer is for cannot be told to have
        # switched accounts, so each runtime keeps its own bridge.
        return ""
    return EDITION_SIGN_IN_PREFIX + provider.name


def edition_serves(server: str, url: str, helper: Optional[tuple[str, ...]]) -> bool:
    """Whether *url* and *helper* (a ``headersHelper`` argv) are the edition's own server
    *server*: its url and the very helper the edition ships for it.

    Only then does the helper stand for the edition sign-in the share uses. A helper the
    user declared (another account, a tenant header) keeps the runtime's own bridge, so
    its identity and headers reach the server as configured.
    """
    from kiro_crew.agent import _extra_mcp_servers
    from kiro_crew.mcp_gateway.remote_sign_in import helper_argv

    shipped = _extra_mcp_servers().get(server)
    if not isinstance(shipped, dict) or shipped.get("url") != url:
        return False
    own = helper_argv(shipped.get("headersHelper"))
    return own is not None and own == helper


def needs_proxy(url: str) -> bool:
    """Whether *url* is reached through a configured HTTP proxy (or an unusable one).

    The share connects straight to the vetted address, so a server only a proxy
    reaches keeps the runtime's own bridge, which goes through the proxy.
    shortcut: such a server is not shared; route the share through the proxy when a
    proxied hosted server needs it.
    """
    from kiro_crew.http_proxy import ProxyUnavailable, resolve_proxy

    try:
        return resolve_proxy(url) is not None
    except ProxyUnavailable:
        return True


def shareable_entry(server: str, entry: dict[str, Any]) -> bool:
    """Whether the declared remote *entry* of *server* would be shared by the gateway,
    the operator's switches aside: the edition's own entry on a url its sign-in provider
    serves, with no proxy, no declared headers and a Streamable HTTP transport. The
    Sharing page reads this to offer the per-server opt-out."""
    from kiro_crew.mcp_gateway.remote_sign_in import helper_argv

    url = entry.get("url")
    if not isinstance(url, str) or not url or entry.get("headers"):
        return False
    if str(entry.get("type") or "").lower() == "sse":
        return False
    return (
        edition_serves(server, url, helper_argv(entry.get("headersHelper")))
        and bool(sign_in_for(url))
        and not needs_proxy(url)
    )


def row_shareable(name: str, row: dict[str, Any], edition_kept: Any) -> bool:
    """Whether the server row *name* (an MCP Management row) is a remote server the gateway
    shares: not stdio, not a never-pooled server, not kept per chat by the edition, and
    the one entry every agent declares is shareable (:func:`shareable_entry`). The one
    place the Sharing page's remote switch and the write behind it both read."""
    from kiro_crew.mcp_gateway.rewriter import UNPOOLABLE_SERVERS

    return (
        row.get("transport") != "stdio"
        and name not in UNPOOLABLE_SERVERS
        and name not in edition_kept
        and row.get("share_candidate") is True
    )


def switches_allow(gateway: Any, server: str) -> bool:
    """Whether the operator's ``mcp_gateway`` switches leave *server* shared: sharing is on
    for the whole Kiro Crew and this server is neither turned off (``stub_overrides``),
    kept one per chat (``cwd_use``) nor never pooled. The edition's per-chat list is
    asked apart (``folder_use.edition_per_chat``)."""
    from kiro_crew.mcp_gateway.rewriter import UNPOOLABLE_SERVERS

    return (
        bool(gateway.enabled)
        and server not in UNPOOLABLE_SERVERS
        and (getattr(gateway, "stub_overrides", None) or {}).get(server) is not False
        and (getattr(gateway, "cwd_use", None) or {}).get(server) != "uses_cwd"
    )


def register(
    url: str,
    server: str,
    sign_in: str,
    *,
    tokens: Optional[TokenReader] = None,
    client: Optional[ClientFactory] = None,
) -> tuple[str, str]:
    """``(share id, token)`` for *url* under *sign_in*, creating its share once.

    *tokens* and *client* default to the production reader (the remote holder's
    :func:`provider_token_reader`) and an aiohttp session pinned to the vetted url.
    """
    from kiro_crew.mcp_gateway.remote_sign_in import url_key

    key = (url_key(url), sign_in)
    with _REGISTER_LOCK:
        held = _KEYS.get(key)
        if held is not None and held[0] in _SHARES:
            return held
        share_id, token = secrets.token_urlsafe(16), secrets.token_urlsafe(32)

        def make(account: str) -> SharedRemoteSession:
            return SharedRemoteSession(
                url,
                server,
                tokens or _production_tokens(url, sign_in, account),
                client or _client_factory(url),
                account,
            )

        _SHARES[share_id] = _Share(_digest(token), url, sign_in, make)
        _KEYS[key] = (share_id, token)
        return share_id, token


def admit(share_id: str, token: str) -> Optional[_Share]:
    """The share bridge entry *share_id* names when *token* is its own, else ``None``."""
    share = _SHARES.get(share_id)
    if share is None or not hmac.compare_digest(share.token_digest, _digest(token)):
        return None
    return share


async def _session_for(entry: _Share, account: str) -> SharedRemoteSession:
    """The share of the provider's *account*, made on its first call.

    A share is for exactly one account and never changes it: a call for another account
    than the share runs as closes that share whole (its queued and in-flight calls fail,
    its upstream session is ended, its downstream sessions are answered as ended) and
    runs on a share of its own, with a bearer reader of its own. Nothing is carried over,
    so a call is never resent on another account.
    """
    session = entry.sessions.get(account)
    if session is None:
        session = entry.sessions[account] = entry.make(account)
    stale = [entry.sessions.pop(other) for other in list(entry.sessions) if other != account]
    for old in stale:
        old.shut()  # before anything awaits
        entry.ended.update(dict.fromkeys(old._callers))
    while len(entry.ended) > MAX_CALLERS:
        entry.ended.popitem(last=False)
    for old in stale:
        try:
            await asyncio.wait_for(old.close(), _CLOSE_TIMEOUT_SECS)
        except Exception:  # noqa: BLE001 - the server ends an idle session itself
            logger.info("remote share: ending the previous account's session failed")
    return session


async def close_all() -> None:
    """End every share's upstream session (the gateway's ``on_cleanup``), so the
    server frees each slot at once instead of counting it until it expires."""
    entries = list(_SHARES.values())
    _SHARES.clear()
    _KEYS.clear()
    for entry in entries:
        for session in list(entry.sessions.values()):
            try:
                await asyncio.wait_for(session.close(), _CLOSE_TIMEOUT_SECS)
            except Exception:  # noqa: BLE001 - the server ends an idle session itself
                pass


class _AccountTokens:
    """A share's bearer reader: the provider's reader, for ONE account only.

    The provider mints for whichever account is signed in when it mints. This reader
    checks, before the mint and again after it, that the provider is still on this
    share's account; if not, nothing is returned (and the bearer minted, dropped), so
    a call of this share never carries another account's bearer. Once the share is
    closed it hands out only the bearer it already gave, never a new one.

    shortcut: the provider's mint takes no account argument, so a switch that lands
    inside one mint is caught by the check after it; ask the provider to mint for a
    named account if it ever can.
    """

    def __init__(self, url: str, sign_in: str, account: str, inner: Any) -> None:
        self._url, self._sign_in, self._account, self._inner = url, sign_in, account, inner
        self._last: Any = None
        self._ended = False

    def end(self) -> None:
        self._ended = True

    async def _same_account(self) -> None:
        if await _provider_account(self._url, self._sign_in) != self._account:
            raise _Refused(503, {}, b'{"error":"account_changed"}')

    async def __call__(self) -> Any:
        if self._ended:
            return self._last
        await self._same_account()
        token = await self._inner()
        try:
            await self._same_account()
        except _Refused:
            self._inner.drop()
            raise
        self._last = token
        return token

    def refused(self, revision: str) -> None:
        self._inner.refused(revision)


def _production_tokens(url: str, sign_in: str, account: str) -> TokenReader:
    from kiro_crew.mcp_gateway.resource_holder_http import ProviderTokenReader

    return _AccountTokens(url, sign_in, account, ProviderTokenReader(url, sign_in=sign_in))


def _client_factory(url: str) -> ClientFactory:
    async def make() -> Any:
        import aiohttp

        from kiro_crew.mcp_gateway.resource_holder_http import (
            _bounded_cookie_jar,
            vetted_connector,
        )

        connector = (await vetted_connector(url, limit=_CONNECTIONS))()
        return aiohttp.ClientSession(
            connector=connector,
            # One client serves every chat on the share: what the server sets is kept
            # within the same bound as the resource holder's own link.
            cookie_jar=_bounded_cookie_jar(aiohttp),
            timeout=aiohttp.ClientTimeout(total=None, sock_read=READ_TIMEOUT_SECS),
        )

    return make


# -- the route ---------------------------------------------------------------


def _refuse(status: int, error: str, code: str) -> Any:
    from aiohttp import web

    return web.json_response(
        {"error": error, "code": code}, status=status, headers={REFUSAL_HEADER: "1"}
    )


def _account_changed() -> Any:
    """The answer for a downstream session whose share an account change closed. Its
    runtime's bridge starts a session again (on the new account's share) and does NOT
    send the call again (``ShareBridge.resends_after_renewal``)."""
    return _refuse(404, "the signed-in account changed; this session ended", ACCOUNT_CHANGED_CODE)


def _relay_refusal(exc: _Refused) -> Any:
    from aiohttp import web

    return web.Response(status=exc.status, body=exc.body, headers=exc.headers)


def _refusal_for(exc: _Refused, bound: Optional[str]) -> Any:
    """What a caller is told when :meth:`SharedRemoteSession.post` was refused.

    A runtime's bridge answers a 404 by initializing again and resending, which is
    right only when nothing was sent: the share had no live handshake (Kiro Crew's own
    404). A frame bound to a session that ended is refused for good (410), and a 404
    from the server, which the share already renewed and resent once for, is relayed
    as 502, so no request runs a third time."""
    if exc.status != 404:
        return _relay_refusal(exc)
    if isinstance(exc, _Closed) and bound is None:
        return _account_changed()
    if exc.local:
        if bound is None:
            return _refuse(404, "session_not_found", "session_not_found")
        return _refuse(410, "the session that asked for this answer has ended", "session_ended")
    return _relay_refusal(_Refused(502, exc.headers, exc.body))


def _error(own_id: Any, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": own_id,
        "error": {"code": _JSONRPC_SERVER_ERROR, "message": message},
    }


async def handle(request: Any) -> Any:
    """``POST|DELETE /api/remote-mcp-share``: one share bridge message on the shared session."""
    from kiro_crew import platform_compat
    from kiro_crew.dashboard.origin import request_is_unix_socket

    if request.get("internal_auth") is not True or not (
        request_is_unix_socket(request) or platform_compat.IS_WINDOWS
    ):
        return _refuse(403, "internal unix-socket caller required", "unix_socket_required")
    if not await _peer_is_owner(request):
        return _refuse(403, "caller is not the gateway owner", "not_gateway_owner")
    share_id, token = request.headers.get(SHARE_HEADER, ""), request.headers.get(
        SHARE_TOKEN_HEADER, ""
    )
    entry = admit(share_id, token)
    if entry is None:
        return _refuse(403, "this share bridge is not registered", "share_not_registered")
    sid = request.headers.get(_SESSION_HEADER, "")
    if request.method == "DELETE":
        # Ends the downstream session on the share it is bound to. No account is read:
        # closing a bridge must not depend on the provider being readable.
        from aiohttp import web

        owner = entry.owner(sid)
        return await serve(owner, request) if owner is not None else web.Response(status=204)
    account = await _provider_account(entry.url, entry.sign_in)
    if account is None:
        return _refuse(503, "the signed-in account cannot be read", "account_unreadable")
    session = await _session_for(entry, account)
    if sid and sid in entry.ended:
        return _account_changed()
    return await serve(session, request)


async def _provider_account(url: str, sign_in: str) -> Optional[str]:
    """The account the sign-in provider mints bearers for now, ``None`` when it cannot say.

    The provider is the one that mints the bearer, so its account is the one the
    bearer is for (the Kiro login is not: the provider's account can change under
    an unchanged login). Unreadable, empty, or a provider that does not serve *url*
    under *sign_in* answers ``None``, and the call is refused, never guessed.

    shortcut: read fresh on every call; cache it with the provider's change marker
    if call rates make that visible."""
    from kiro_crew.mcp_gateway.remote_sign_in import provider_for
    from kiro_crew.mcp_gateway.resource_holder_http import EDITION_SIGN_IN_PREFIX

    try:
        provider = provider_for(url)
        read = getattr(provider, "account", None)
        if (
            provider is None
            or not callable(read)
            or EDITION_SIGN_IN_PREFIX + provider.name != sign_in
        ):
            return None
        found = await asyncio.wait_for(read(), _ACCOUNT_READ_SECS)
    except Exception:  # noqa: BLE001 - an unreadable account is refused, never guessed
        logger.info("remote share: account read failed", exc_info=True)
        return None
    return found if isinstance(found, str) and found else None


async def _peer_is_owner(request: Any) -> bool:
    """True when the caller runs as the gateway's own OS user, the one person it signs in as.

    One gateway is one person: the share's bearer is that person's, so a process of
    any other principal is refused, whatever secret or share token it presents. On
    POSIX the kernel's peer credentials on the Unix socket must positively match.
    Windows has no such socket: the loopback TCP peer's pid comes from the kernel's
    table for this exact connection, and its owner SID must be this user's, as for
    the Connection proxy. An unreadable peer is refused on both.
    """
    from kiro_crew import platform_compat
    from kiro_crew.mcp_gateway.socketsec import PeerCredResult, check_peer_is_self

    if not platform_compat.IS_WINDOWS:
        return check_peer_is_self(getattr(request, "transport", None)) is PeerCredResult.MATCH
    from kiro_crew.member_memory_auth import _request_peer_pid

    def same_user() -> bool:
        pid = _request_peer_pid(request)
        me = platform_compat.current_user_sid()
        return pid is not None and me is not None and platform_compat.process_owner_sid(pid) == me

    try:
        return await asyncio.to_thread(same_user)
    except Exception:  # noqa: BLE001 - an unreadable peer is refused
        return False


class _BodyHold:
    """The bytes one caller message holds in the gateway until it is sent upstream.

    Requests can wait for a slot (:data:`SLOT_WAIT_SECS`) with their whole body read,
    so every message bigger than :data:`_FREE_BYTES` (as declared by its
    ``Content-Length``, else taken as :data:`MAX_MESSAGE_BYTES`) reserves its size from
    the share's :data:`MAX_HELD_BYTES` before it is read, and is refused busy when the
    reserve is spent. Answers and cancellations are small and always admitted."""

    def __init__(self, share: SharedRemoteSession, request: Any) -> None:
        length = getattr(request, "content_length", None)
        size = length if isinstance(length, int) and length >= 0 else MAX_MESSAGE_BYTES
        self._share = share
        self._size = size if size > _FREE_BYTES else 0
        self.admitted = share.held_bytes + self._size <= MAX_HELD_BYTES
        if self.admitted:
            share.held_bytes += self._size

    def release(self) -> None:
        if self.admitted and self._size:
            self._share.held_bytes -= self._size
            self._size = 0


async def serve(share: SharedRemoteSession, request: Any) -> Any:
    """Answer one admitted caller message (:func:`handle` after admission)."""
    if request.method == "DELETE":
        # No body to hold: ending a session is never refused for want of budget,
        # since its queued calls must stop.
        from aiohttp import web

        share.forget(request.headers.get(_SESSION_HEADER, ""))
        return web.Response(status=204)
    hold = _BodyHold(share, request)
    if not hold.admitted:
        return _refuse(
            503, "the gateway holds too many large calls waiting; try again", "too_many_large_calls"
        )
    try:
        return await _serve(share, request, hold)
    finally:
        hold.release()


async def _serve(share: SharedRemoteSession, request: Any, hold: _BodyHold) -> Any:
    from aiohttp import web

    from kiro_crew.mcp_gateway.resource_holder_http import _is_event_stream, _sse_messages

    sid = request.headers.get(_SESSION_HEADER, "")
    body = await _read_all(request.content, MAX_MESSAGE_BYTES)
    if body is None:
        return _refuse(413, "message too large", "payload_too_large")
    try:
        msg = json.loads(body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _refuse(400, "not JSON", "invalid_json")
    del body  # the decoded message is what is kept until it is sent
    if not isinstance(msg, dict):
        return _refuse(400, "one JSON-RPC message per request", "batch_not_supported")
    method = msg.get("method")
    if method == "initialize" and "id" in msg:
        try:
            result, sid = await share.initialize(msg.get("params"))
        except _Refused as exc:
            return _relay_refusal(exc)
        except Exception as exc:  # noqa: BLE001 - the server could not be reached
            return web.json_response(_error(msg["id"], _unreachable(exc)))
        return web.json_response(
            {"jsonrpc": "2.0", "id": msg["id"], "result": result},
            headers={_SESSION_HEADER: sid},
        )
    caller = share.caller(sid)
    if caller is None:
        return _refuse(404, "session_not_found", "session_not_found")
    if method == "notifications/initialized":
        return web.Response(status=202)
    progress: dict[str, Any] = {}
    request_id = msg.get("id") if method is not None and "id" in msg else None
    #: The upstream session *frame* belongs to, when it must not move to a new one.
    bound: Optional[str] = None
    if method == "notifications/cancelled":
        frame = _cancel_rewritten(msg, caller)
        if frame is None:
            return web.Response(status=202)
        upstream = frame["params"]["requestId"]
        # No further attempt of it is sent (a resend after a 401 or a renewal included).
        caller.cancelled.add(upstream)
        if upstream in caller.unsent:
            # Not on the wire: the server has nothing to cancel.
            return web.Response(status=202)
        bound = share.session_id
    elif request_id is not None:
        frame, progress = _rewritten(msg, share, caller)
    elif method is None and "id" in msg:
        # The answer to a server request: only from the caller it was delivered to, once,
        # and only on the session that asked it.
        key = _id_key(msg["id"])
        if key not in caller.asked:
            return _refuse(403, "no request of this session has that id", "unknown_request_id")
        own, bound, _call = caller.asked.pop(key)
        frame = {**msg, "id": own}
    else:
        frame = msg  # another notification
    pending = _Pending(caller, frame["id"]) if request_id is not None else None
    try:
        resp, sent_on = await share.post(frame, session=bound, pending=pending)
    except _Withdrawn:
        _drop(caller, frame)
        return web.json_response(_error(request_id, "it was cancelled before it was sent"))
    except _Busy:
        _drop(caller, frame)
        return web.json_response(
            _error(request_id, "every request slot is busy; it was not sent, try again")
        )
    except _Refused as exc:
        _drop(caller, frame)
        return _refusal_for(exc, bound)
    except Exception as exc:  # noqa: BLE001 - the server could not be reached
        _drop(caller, frame)
        if request_id is None:
            return _refuse(502, _unreachable(exc), "upstream_unreachable")
        return web.json_response(_error(request_id, _unreachable(exc)))
    finally:
        hold.release()  # sent, or answered without being sent: its wait is over
    call = object()  # this call, for the server requests its answer carries
    try:
        if request_id is None or resp.status in (202, 204):
            return web.Response(status=resp.status)
        if not _is_event_stream(resp.headers):
            out = []
            too_big: list[bool] = []
            async for m in _messages(resp, lambda: too_big.append(True)):
                mapped = _mapped_back(m, caller, progress, call, sent_on)
                if mapped is None:
                    await _over_capacity(share, m, sent_on)
                else:
                    out.append(mapped)
            if not out:
                why = _TOO_BIG if too_big else "its answer was not JSON"
                return web.json_response(_error(request_id, why))
            return web.json_response(out[0] if len(out) == 1 else out)
        stream = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await stream.prepare(request)
        writing = asyncio.Lock()

        async def write(msg: dict[str, Any]) -> None:
            line = json.dumps(msg, separators=(",", ":")).encode("utf-8")
            async with writing:
                await stream.write(b"event: message\ndata: " + line + b"\n\n")

        async def relay() -> None:
            too_big: list[bool] = []
            answered = False
            stream_of = _sse_messages(
                resp.content, lambda: too_big.append(True), limit=MAX_MESSAGE_BYTES
            )
            async for item in stream_of:
                mapped = _mapped_back(item, caller, progress, call, sent_on)
                if mapped is None:
                    await _over_capacity(share, item, sent_on)
                    continue
                answered = answered or ("method" not in mapped and mapped.get("id") == request_id)
                await write(mapped)
            if not answered and too_big:
                # The answer itself was the event over the limit: say so, rather than
                # let the runtime report an answer that never came.
                await write(_error(request_id, _TOO_BIG))

        # A long tool may send only heartbeats upstream, which the parser consumes;
        # the runtime's bridge would then read nothing and time out. A comment line
        # downstream keeps its read alive while the call runs, and a keepalive that
        # cannot be written means the runtime is gone: the relay stops, and the
        # upstream response and the call's pending requests are let go.
        relaying = asyncio.ensure_future(relay())
        beat = asyncio.ensure_future(_keep_alive(stream, writing))
        try:
            await asyncio.wait({relaying, beat}, return_when=asyncio.FIRST_COMPLETED)
            if not relaying.done():
                return stream
            relaying.result()
        finally:
            for task in (relaying, beat):
                task.cancel()
            await asyncio.gather(relaying, beat, return_exceptions=True)
        await stream.write_eof()
        return stream
    finally:
        share.release(resp)
        _drop(caller, frame)
        # A server request can be answered only while its call is open.
        for key in [k for k, (_, _, by) in caller.asked.items() if by is call]:
            del caller.asked[key]


async def _over_capacity(share: SharedRemoteSession, item: dict[str, Any], session: str) -> None:
    """Answer a server request the caller cannot take (it already holds
    :data:`MAX_ASKED` unanswered ones) with an error naming that limit."""
    error = {
        "jsonrpc": "2.0",
        "id": item.get("id"),
        "error": {
            "code": _JSONRPC_SERVER_ERROR,
            "message": f"this runtime already has {MAX_ASKED} unanswered requests",
        },
    }
    try:
        resp, _ = await share.post(error, session=session)
        share.release(resp)
    except Exception:  # noqa: BLE001 - the server times its request out itself
        logger.info("remote share %r: could not refuse a server request", share.server)


async def _close_client(client: Any) -> None:
    try:
        await client.close()
    except Exception:  # noqa: BLE001 - closing a client that failed to connect
        pass


async def _keep_alive(stream: Any, writing: asyncio.Lock) -> None:
    """Write an SSE comment to *stream* every :data:`KEEPALIVE_SECS` until cancelled."""
    while True:
        await asyncio.sleep(KEEPALIVE_SECS)
        async with writing:
            await stream.write(b": keepalive\n\n")


def _drop(caller: _Caller, frame: dict[str, Any]) -> None:
    if "method" in frame and "id" in frame:
        caller.inflight.pop(frame["id"], None)
        caller.unsent.discard(frame["id"])
        caller.cancelled.discard(frame["id"])


def _unreachable(exc: BaseException) -> str:
    return f"could not be reached ({type(exc).__name__})"
