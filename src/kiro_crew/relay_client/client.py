"""The relay client: keeps one live host connection to the relay, and moves it when asked.

:class:`RelayClient` dials with the token source's host token, serves the connection
until it ends, classifies the end (:func:`~kiro_crew.relay_client.backoff.classify`)
and either redials, backs off, renews the host token, or stops with a reason a
person can read in ``/api/tunnel/status``. When the relay sends ``reconnect`` it opens
the next connection before it lets go of the current one (make before break): the
old connection finishes its open HTTP requests and then closes with 1000: once the
relay's ``move-done`` says nothing more comes there, when the relay agreed it.

The client reports through the two callbacks the tunnel wrapper registers:
``on_connect(url)`` once the Crew's relay URL is live, so the wrapper adds it to the
allowed origins, and ``on_disconnect()`` when the client stops or gives up.
"""

from __future__ import annotations

import asyncio
import enum
import logging
import random
import time
from collections import deque
from typing import Any, Awaitable, Callable, Dict, Optional, Set, Tuple

import aiohttp

from kiro_crew.log_gate import info_past_default_gate
from kiro_crew.relay_client.backoff import Backoff, CloseAction, ConnectionEnd, classify
from kiro_crew.relay_client.connection import HostConnection, RelayTimings
from kiro_crew.relay_client.ingress import CrewIngress
from kiro_crew.relay_client.protocol import (
    BACKOFF_HISTORY_MAX_ENTRIES,
    BACKOFF_RESET_AFTER_SECONDS,
    CLOSE_DRAIN,
    CLOSE_GOING_AWAY,
    crew_origin,
)
from kiro_crew.relay_client.token_source import (
    HOST_TOKEN_NOT_ISSUED_YET,
    HostCredential,
    HostTokenRetryLater,
    HostTokenSource,
    HostTokenUnavailable,
    host_binding,
)

logger = logging.getLogger(__name__)

# Edition-neutral state strings: the values of ``kiro_crew.tunnel.TunnelState``.
# Spelled here because the platform layer composes this client and must not import
# the tunnel package.
STATE_STARTING = "starting"
STATE_CONNECTED = "connected"
STATE_RECONNECTING = "reconnecting"
STATE_ERROR = "error"
STATE_STOPPED = "stopped"

#: The longest :meth:`RelayClient.stop` waits for close handshakes and the loop.
#: Under the gateway's 5-second tunnel stop, so the provider's closes after it run.
STOP_BUDGET_SECONDS = 3.0

OnConnect = Callable[[str], Awaitable[None]]
OnDisconnect = Callable[[], Awaitable[None]]
Sleep = Callable[[float], Awaitable[None]]


class _Renewal(enum.Enum):
    """How one ask for a fresh host token went."""

    RENEWED = "renewed"
    #: The source cannot renew right now; keep the current token and back off.
    LATER = "later"
    #: The source cannot renew at all; the client stops.
    STOP = "stop"


_STOP_MESSAGES = {
    CloseAction.STOP_UPGRADE: "the relay needs a newer protocol version: update Kiro Crew",
    CloseAction.STOP_PROTOCOL: "the relay refused this client's hello",
}

#: What status says while the client waits out another instance holding the Crew.
_REPLACED_MESSAGE = "another instance of this Crew holds its relay connection"


class RelayClient:
    """Hold the host connection for as long as the client runs."""

    def __init__(
        self,
        *,
        host_url: str,
        crew_url_for: Callable[[str], str],
        token_source: HostTokenSource,
        ingress: CrewIngress,
        client_version: str,
        timings: RelayTimings = RelayTimings(),
        rng: Optional[random.Random] = None,
        sleep: Sleep = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        backoff_reset_after: float = BACKOFF_RESET_AFTER_SECONDS,
        services: Tuple[str, ...] = (),
    ) -> None:
        self._host_url = host_url
        #: Service sources every connection offers (``relay_client.services``).
        self._services = services
        self._crew_url_for = crew_url_for
        self._tokens = token_source
        self._ingress = ingress
        self._client_version = client_version
        self._timings = timings
        self._sleep = sleep
        self._monotonic = monotonic
        self._backoff = Backoff(rng=rng)
        self._backoff_reset_after = backoff_reset_after
        self._on_connect: Optional[OnConnect] = None
        self._on_disconnect: Optional[OnDisconnect] = None
        self._session: Optional[aiohttp.ClientSession] = None
        self._task: Optional[asyncio.Task[None]] = None
        self._stopping = asyncio.Event()
        self._live: Set[HostConnection] = set()
        self._draining: Optional[HostConnection] = None
        #: Moves whose old connection waited for ``move-done`` in vain and closed
        #: on the quiet grace instead, since the client started. Not in tunnel
        #: status: each fallback shows as its own warning in the log.
        self.move_done_fallbacks = 0
        #: Moves that handed the endpoint to a ready replacement, since the client
        #: started. Each one writes one line past the default log level.
        self.moves = 0
        self._background: Set[asyncio.Task[Any]] = set()
        self._credential: Optional[HostCredential] = None
        self._state = STATE_STOPPED
        self._error = ""
        #: The error text that was an eligibility hold, so the snapshot can tell it apart.
        self._cannot_host_yet_error = ""
        self._url = ""
        #: The relay's id for this Crew's endpoint, from the live connection's ``ready``.
        self._endpoint_id = ""
        self._started_at = 0.0
        self._connected_at = 0.0
        self._delays: deque[float] = deque(maxlen=BACKOFF_HISTORY_MAX_ENTRIES)

    @property
    def delays(self) -> list[float]:
        """A snapshot of the bounded recent backoff history, oldest first."""
        return list(self._delays)

    # ── the provider-facing surface ──

    def register_callbacks(
        self, *, on_connect: Optional[OnConnect], on_disconnect: Optional[OnDisconnect]
    ) -> None:
        self._on_connect = on_connect
        self._on_disconnect = on_disconnect

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def state(self) -> str:
        return self._state

    @property
    def public_url(self) -> str:
        return self._url if self._state == STATE_CONNECTED else ""

    def relay_connected(self) -> bool:
        """Whether a host connection is up: past ``ready`` and not yet closing.

        A lease renewal reports this as ``relay.connectionStatus``, which the
        contract (section 4.2) makes ``CONNECTED`` only from ``ready`` until that
        connection ends.
        During a move the old and the new connection overlap, and either counts.
        """
        return any(conn.serving for conn in self._live)

    def connected_people(self) -> int:
        """How many people are connected through the relay now.

        A lease renewal reports this as ``connectedCount``. One person is one
        relayed caller with a WebSocket open, however many tabs they have open,
        and during a move a caller on both connections counts once.
        """
        people: Set[str] = set()
        for conn in list(self._live):
            if conn.serving:
                people |= conn.viewers()
        return len(people)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "state": self._state,
            "url": self.public_url,
            # The relay admin maps a Slack channel to this id. The URL's host is not
            # always it: a lease may name its own ``crewUrl``.
            "endpoint_id": self._endpoint_id if self._state == STATE_CONNECTED else "",
            "error": self._error,
            "started_at": self._started_at,
            "connected_at": self._connected_at,
            "reconnect_attempt": self._backoff.attempt,
            # The error is an eligibility hold (a sign-in, or remote access refused
            # for the account), not a fault on the way: paired with its own text, so
            # any later error clears it.
            "cannot_host_yet": bool(self._error) and self._error == self._cannot_host_yet_error,
        }

    async def start(self) -> None:
        if self.running:
            return
        self._stopping = asyncio.Event()
        self._state = STATE_STARTING
        self._error = ""
        self._started_at = time.time()
        self._tokens.on_new_token(self._forward_token)
        self._tokens.track_relay(self.relay_connected, self.connected_people)
        self._task = asyncio.create_task(self._run(), name="relay-client")

    async def stop(self, code: int = CLOSE_GOING_AWAY) -> None:
        """Close every connection with *code* and stop redialling.

        The close handshakes and the loop get ``STOP_BUDGET_SECONDS`` together,
        then whatever is left is cancelled, so the stop ends inside the gateway's
        own tunnel stop budget and the provider still closes what comes after it.
        """
        self._stopping.set()
        self._tokens.on_new_token(None)
        self._tokens.track_relay(None)
        closes = [asyncio.ensure_future(conn.close(code)) for conn in list(self._live)]
        pending: "set[asyncio.Future[Any]]" = set(closes)
        if self._task is not None:
            pending.add(self._task)
        if pending:
            await asyncio.wait(pending, timeout=STOP_BUDGET_SECONDS)
            for future in pending:
                future.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        for task in list(self._background):
            task.cancel()
        await asyncio.gather(*self._background, return_exceptions=True)
        # A drain cancelled before it ran never reached its own discard; every
        # connection is closed by now, so none of them is live.
        self._live.clear()
        self._unbind()
        await self._lose_url()
        if self._session is not None:
            await self._session.close()
            self._session = None
        self._state = STATE_STOPPED

    # ── the loop ──

    def _client_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            # trust_env=False: the dial carries the host token, so the session never
            # reads netrc or any other credential from the environment, which could
            # swap the token for an unrelated service's password. A proxy set in the
            # environment is still used: each dial resolves it and passes it itself.
            self._session = aiohttp.ClientSession(trust_env=False)
        return self._session

    def _connection(self, credential: HostCredential) -> HostConnection:
        conn = HostConnection(
            session=self._client_session(),
            url=credential.host_url or self._host_url,
            credential=credential,
            ingress=self._ingress,
            binding=host_binding(credential) or ("", ""),
            client_version=self._client_version,
            timings=self._timings,
            monotonic=self._monotonic,
            services=self._services,
        )
        self._live.add(conn)
        return conn

    async def _wait(self, delay: float) -> None:
        """Sleep for *delay*, waking early when the client stops."""
        self._delays.append(delay)
        sleeper = asyncio.ensure_future(self._sleep(delay))
        stopper = asyncio.ensure_future(self._stopping.wait())
        try:
            await asyncio.wait({sleeper, stopper}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            sleeper.cancel()
            stopper.cancel()

    def _never_connected(self) -> bool:
        """True until a connection reaches ready after the latest :meth:`start`."""
        return not self._connected_at or self._connected_at < self._started_at

    def _fail(self, message: str) -> None:
        logger.warning("relay client stopped: %s", message)
        self._state = STATE_ERROR
        self._error = message

    async def _run(self) -> None:
        renewed_after_refusal = False
        try:
            while not self._stopping.is_set():
                try:
                    # Every dial asks the source, which alone knows whether the
                    # token it issued is still inside its lifetime. A cached one
                    # can be spent, and the relay would refuse it on every redial.
                    credential = await self._tokens.current()
                except HostTokenUnavailable as exc:
                    self._fail(str(exc))
                    # An earlier connection may have published the relay URL.
                    await self._lose_url()
                    return
                except HostTokenRetryLater as exc:
                    # Waiting for the first token after a start is still starting:
                    # nothing was connected, so nothing is reconnecting yet. Any other
                    # reason needs the owner, so it keeps reading as a reconnect.
                    first_wait = str(exc).startswith(HOST_TOKEN_NOT_ISSUED_YET)
                    starting = first_wait and self._never_connected()
                    self._state = STATE_STARTING if starting else STATE_RECONNECTING
                    self._error = str(exc)
                    self._cannot_host_yet_error = self._error if exc.cannot_host_yet else ""
                    await self._wait(self._backoff.next_delay())
                    continue
                if self._stopping.is_set():
                    # A stop that landed during the fetch: never dial with it.
                    return
                if host_binding(credential) is None:
                    self._fail("the host token names no Crew kind, or a personal Crew no owner")
                    await self._lose_url()
                    return
                self._credential = credential
                try:
                    end, served = await self._serve(credential)
                finally:
                    # A connection a move left draining still answers requests the
                    # relay wrote to it, so the binding stays until it closes too.
                    self._unbind_unless_serving()
                if self._stopping.is_set():
                    return
                if end.reached_ready:
                    renewed_after_refusal = False
                if served >= self._backoff_reset_after:
                    self._backoff.reset()
                action = classify(end)
                logger.info("relay connection ended (%s); next: %s", _describe(end), action.value)
                if action is CloseAction.STOP_LOCAL:
                    self._fail(end.stop_reason)
                    await self._lose_url()
                    return
                if action in _STOP_MESSAGES:
                    self._fail(_STOP_MESSAGES[action])
                    await self._lose_url()
                    return
                if action is CloseAction.WAIT_REPLACED:
                    await self._lose_url()
                    if not await self._renewed_for_this_instance():
                        return
                    continue
                # Status says why it is reconnecting; the next ready clears it.
                self._state = STATE_RECONNECTING
                self._error = f"the last relay connection ended: {_describe(end)}"
                if action is CloseAction.RECONNECT_NOW:
                    continue
                if action is CloseAction.RENEW_ONCE:
                    if renewed_after_refusal:
                        self._fail("the relay refused the host token twice")
                        await self._lose_url()
                        return
                    renewal = await self._renew()
                    if renewal is _Renewal.STOP:
                        return
                    if renewal is _Renewal.RENEWED:
                        renewed_after_refusal = True
                        continue
                    # The source could not renew yet: the one renewal is not
                    # spent, so the next refusal asks again after the backoff.
                    await self._wait(self._backoff.next_delay())
                    continue
                if action is CloseAction.RENEW_THEN_BACKOFF:
                    if await self._renew() is _Renewal.STOP:
                        return
                await self._wait(self._backoff.next_delay())
        except Exception as exc:
            logger.exception("relay client loop failed")
            # Nothing will call stop() for a client that failed itself, so no
            # connection may keep serving, or keep the ingress bound, behind it.
            await self._close_live()
            self._fail(f"relay client failed: {type(exc).__name__}")
            await self._lose_url()
        finally:
            if self._state == STATE_ERROR and not self._stopping.is_set():
                # The client stopped itself, so nothing will call stop(): end the
                # lease renewals here, or the lease stays held until the gateway exits.
                try:
                    await self._tokens.aclose()
                except Exception:
                    logger.warning("closing the host token source failed", exc_info=True)

    async def _close_live(self) -> None:
        """Close every live connection, active or draining, and retire the binding."""
        conns = list(self._live)
        await asyncio.gather(
            *(conn.close(CLOSE_GOING_AWAY) for conn in conns), return_exceptions=True
        )
        self._live.difference_update(conns)
        self._unbind()

    def _unbind(self) -> None:
        """Stop the dashboard honouring hand-offs once no connection serves them."""
        try:
            self._ingress.unbind_host()
        except Exception:
            logger.warning("the relay ingress refused the unbind", exc_info=True)

    def _unbind_unless_serving(self) -> None:
        """Unbind only when no connection, active or draining, still serves.

        Unbinding retires the handover credential, so doing it while a drained
        connection still serves would refuse that connection's late requests.
        Whichever of the loop and the drain finishes last does the unbind.
        """
        if not any(conn.serving for conn in self._live):
            self._unbind()

    async def _renew(self) -> "_Renewal":
        """Ask the source for a fresh host token."""
        try:
            self._credential = await self._tokens.renew(host_token_requested=True)
        except HostTokenUnavailable as exc:
            self._fail(str(exc))
            await self._lose_url()
            return _Renewal.STOP
        except HostTokenRetryLater:
            # The token the relay just refused or let expire is no use: drop it.
            # The next dial asks the source again after the backoff.
            self._credential = None
            return _Renewal.LATER
        return _Renewal.RENEWED

    async def _renewed_for_this_instance(self) -> bool:
        """Renew the lease on the backoff steps until a renewal succeeds for this instance.

        Close 4409 says another instance holds a host token at least as new, so a
        dial now would only take the Crew back from it. The lease source keeps
        renewing, and waits out ``takeoverAfter`` while the service says the
        identity is in use; the client dials again once a renewal issues this
        instance a host token. ``False`` when the client stopped or the source
        cannot renew at all.
        """
        while not self._stopping.is_set():
            self._state, self._error = STATE_RECONNECTING, _REPLACED_MESSAGE
            await self._wait(self._backoff.next_delay())
            if self._stopping.is_set():
                break
            renewal = await self._renew()
            if renewal is not _Renewal.LATER:
                return renewal is _Renewal.RENEWED
        return False

    async def _serve(self, credential: HostCredential) -> tuple[ConnectionEnd, float]:
        """Serve connections until the current one ends; return how, and for how long."""
        conn = self._connection(credential)
        run: "asyncio.Future[ConnectionEnd]" = asyncio.ensure_future(conn.run())
        if not await self._until(run, conn.ready):
            return await self._finish(conn, run), 0.0
        ready_at = self._monotonic()
        await self._now_connected(conn)
        while True:
            if not await self._until(run, conn.move_requested):
                return await self._finish(conn, run), self._monotonic() - ready_at
            moved = await self._move(conn, run)
            if moved is None:
                conn.move_requested.clear()
                continue
            conn, run = moved
            if self._monotonic() - ready_at >= self._backoff_reset_after:
                # The connection the move retired was held ready long enough.
                self._backoff.reset()
            ready_at = self._monotonic()

    async def _until(self, run: "asyncio.Future[ConnectionEnd]", event: asyncio.Event) -> bool:
        """Wait for *event*; ``False`` when the connection ended or the client stopped first."""
        waiter = asyncio.ensure_future(event.wait())
        stopper = asyncio.ensure_future(self._stopping.wait())
        pending: "set[asyncio.Future[Any]]" = {run, waiter, stopper}
        try:
            await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
            stopper.cancel()
        return event.is_set() and not run.done() and not self._stopping.is_set()

    async def _finish(
        self, conn: HostConnection, run: "asyncio.Future[ConnectionEnd]"
    ) -> ConnectionEnd:
        if not run.done():
            # Only a stop gets here with the connection still open.
            await conn.close(CLOSE_GOING_AWAY)
        try:
            return await run
        finally:
            self._live.discard(conn)

    async def _move(
        self, old: HostConnection, old_run: "asyncio.Future[ConnectionEnd]"
    ) -> Optional[tuple[HostConnection, "asyncio.Future[ConnectionEnd]"]]:
        """Open the next connection before the old one closes (make before break).

        Returns the new connection once it is ready, after handing the old one to
        a background drain. Returns ``None`` when the new one did not get ready
        within the relay's window, or when the source has no usable host token to
        dial it with. The old one then serves on until the relay's 1012 ends it,
        and the loop asks the source again before any redial. The old one ending
        first does not cut the wait short: a replacement that gets ready inside
        the window still takes over.

        The window (``closeInSeconds``) bounds only the wait for the new connection.
        The old one keeps its HTTP requests until they finish, then closes with
        1000, or until the relay closes it with 1012, which ends the drain without a
        redial: the new connection already serves the endpoint.
        """
        window = old.move_close_in
        try:
            credential = await self._tokens.current()
        except (HostTokenRetryLater, HostTokenUnavailable) as exc:
            # Never dial with the old connection's token: it can be spent.
            logger.warning("relay move: nothing to dial the new connection with yet (%s)", exc)
            return None
        if self._stopping.is_set():
            return None
        self._credential = credential
        new = self._connection(credential)
        new_run: "asyncio.Future[ConnectionEnd]" = asyncio.ensure_future(new.run())
        ready = asyncio.ensure_future(new.ready.wait())
        pending: "set[asyncio.Future[Any]]" = {ready, new_run}
        try:
            await asyncio.wait(pending, timeout=window, return_when=asyncio.FIRST_COMPLETED)
        finally:
            ready.cancel()
        if not new.ready.is_set() or new_run.done():
            await new.close(1000)
            # A dial still in flight has no socket for the close to reach, and
            # waiting it out would hold the loop past the old one's end.
            new_run.cancel()
            await asyncio.gather(new_run, return_exceptions=True)
            self._live.discard(new)
            return None
        # Only a ready replacement may cut the earlier move's drain short.
        # Otherwise a failed dial would discard work with no hand-off to replace it.
        if self._draining is not None:
            await self._draining.close(1000)
        # Only a hand-off while the old one still serves leaves no gap; one that
        # ended first was an outage, and the uptime starts again.
        gapless = old.serving
        self._draining = old
        self._spawn(self._drain(old, old_run))
        if await self._now_connected(new, moved=gapless):
            self.moves += 1
            # The default log gate drops INFO, so a move would otherwise show only
            # as an uptime reset. One line per move needs no rate limit: each move
            # first waits for a new connection to reach ``ready``.
            info_past_default_gate(
                logger,
                "relay connection moved (%s); %d moves since the relay client started",
                old.move_reason or "no reason given",
                self.moves,
            )
        return new, new_run

    async def _drain(self, old: HostConnection, old_run: "asyncio.Future[ConnectionEnd]") -> None:
        try:
            await old.drain_and_close(quiet=self._timings.move_grace)
            (end,) = await asyncio.gather(old_run, return_exceptions=True)
            if isinstance(end, ConnectionEnd) and end.code == CLOSE_DRAIN and old.cut_http_requests:
                logger.warning(
                    "relay move: the relay ended the old connection (1012) with %d relayed "
                    "HTTP requests still open; they were cut",
                    old.cut_http_requests,
                )
        finally:
            if old.move_done_fell_back:
                self.move_done_fallbacks += 1
            self._live.discard(old)
            if self._draining is old:
                self._draining = None
            self._unbind_unless_serving()

    def _spawn(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _now_connected(self, conn: HostConnection, *, moved: bool = False) -> bool:
        """Report *conn* as the live connection; ``False`` when it closed before that."""
        url = (self._credential.crew_url if self._credential else None) or self._crew_url_for(
            conn.endpoint_id
        )
        # The URL joins the allowed origins, which an Origin header matches
        # exactly; a lease answer names the URL with a trailing slash.
        url = crew_origin(url)
        if self._credential is not None and conn.credential is not self._credential:
            # A new host token arrived while this connection was opening.
            try:
                await conn.send_token(self._credential)
            except ConnectionError:
                return False
        self._state = STATE_CONNECTED
        self._error = ""
        if not (moved and self._connected_at):
            # A move hands the endpoint over with no gap, so the uptime goes on.
            self._connected_at = time.time()
        # The lease call before the dial reported no connection; teammates' lists
        # read the control plane's copy, so it learns of this one now.
        self._tokens.relay_ready()
        self._endpoint_id = conn.endpoint_id
        if url != self._url:
            await self._lose_url()
            self._url = url
            await self._call(self._on_connect, url)
        return True

    async def _lose_url(self) -> None:
        if self._url:
            self._url = ""
            await self._call(self._on_disconnect)

    async def _call(self, callback: Optional[Callable[..., Awaitable[None]]], *args: Any) -> None:
        if callback is None:
            return
        try:
            await callback(*args)
        except Exception:
            logger.warning("relay connect/disconnect callback failed", exc_info=True)

    async def _forward_token(self, credential: HostCredential) -> None:
        """Send a new host token down every live connection, as the relay expects."""
        self._credential = credential
        for conn in list(self._live):
            if conn.ready.is_set():
                try:
                    await conn.send_token(credential)
                except ConnectionError:
                    logger.debug("a relay connection closed before its new token went out")


def _describe(end: ConnectionEnd) -> str:
    if end.http_status is not None:
        return f"upgrade answered {end.http_status}"
    if end.code is not None:
        return f"close {end.code} {end.reason}".strip()
    return end.detail or "socket ended"
