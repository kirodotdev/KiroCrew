"""One CDP connection to the browser, shared by the Harness daemon and the gateway.

The gateway holds the ONLY websocket to the browser. Harness's daemon connects to
this relay as if the relay were the browser: it resolves ``BU_CDP_URL`` with an HTTP
``GET /json/version`` (served here) and opens the ``webSocketDebuggerUrl`` the answer
names (served here too). Everything the daemon sends is forwarded unchanged except
its request ids, which are renumbered so several clients never collide and so the
relay's own requests -- ids from :data:`RELAY_ID_BASE` up -- stay disjoint.

Why one connection: on the user's own Chrome (144+), every CDP connection raises an
"Allow remote debugging?" sheet. One connection is one click, which lasts until
Chrome or the gateway restarts.

Why private sessions: the relay attaches its own flat sessions (:meth:`CdpRelay.attach`)
for the screencast and for takeover input. Every reply and event on such a session is
delivered to the attacher's callback and NEVER to a daemon client, so frames do not
enter Harness's shared event buffer (``drain_events`` empties it on every read).

Why the gateway opens every agent tab: chats browse at the same time, each in a
window of its own (``browser_harness.windows``), and the daemon sends every
``Target.createTarget`` on this one connection, where nothing says which chat it is
for. So the relay answers a daemon client's create with a CDP error
(:data:`CREATE_REFUSED_TEXT`) and sends nothing upstream, and an agent tab is opened
by :meth:`CdpRelay.open_agent_tab` alone, which names the chat's browser context
and a new window on the create itself. Under ``browser.isolation: per_session`` each
chat browses in its own context (``browser_harness.session_contexts``); the ledger
remembers which context each tab opened in (:meth:`CdpRelay.context_of`), so a chat
whose isolation setting flipped is never shown, or kept on, a tab from the other
side. The contexts live on the connection: Chrome disposes them when it closes
(``disposeOnDetach``), and a new relay starts with none.

Why a tab ledger: the relay records a tab the moment it opens it, whether or not the
page then loads, so session end can close exactly the tabs the agent opened and never
the person's. Each such target also gets a relay-owned session with focus emulation
on: without it a tab behind another tab paints no frames and Harness's input calls on
it hang. The ``set_appearance`` and ``resize`` ops send their overrides on that same
session (:meth:`CdpRelay.emulate`), so a reset reaches the session that set them. The
sign-in guard (``browser_harness.sign_in_guard``) intercepts on it too, through
:attr:`CdpRelay.on_tab_adopted` and :attr:`CdpRelay.on_tab_event`;
:meth:`CdpRelay.open_agent_tab` returns only once that session holds the
interception, so the tab's first navigation is covered.

Why popups join the ledger: a page the agent's tab opens itself (``window.open``,
``target=_blank``, a "Sign in with ..." window) is created by the page, not by the
daemon, so no create reply names it. The relay turns target discovery on for its
own connection and records any page whose ``openerId`` is already ledgered, and
remembers that opener so the op route can return to it when the popup closes. The
discovery events are the relay's alone: a daemon client that never asked for
discovery never sees them, so its event buffer is what it was before.

Loopback only, and a secret on every path: the listener binds ``127.0.0.1:0`` and
every route it serves carries a per-start capability (:attr:`CdpRelay.url` is
``http://127.0.0.1:<port>/<secret>``). The sandbox does not fence loopback, so a
process the agent runs can find the port by probing; without the secret it gets a
404 from ``/json/version`` and from the websocket path alike, and the secret is
given to the daemon alone: on Linux and macOS on its stdin (``daemon_launch``), never in an
exec environment, which a process of the same user can read. Harness resolves
``BU_CDP_URL`` with ``GET <base>/json/version``, so the prefix rides along unchanged.

Two upstreams: a websocket URL (the user's own Chrome, its ``DevToolsActivePort``
file; Kiro's Chromium where its Windows pipe launch failed) or a :class:`PipeUpstream`
over Chromium's ``--remote-debugging-pipe`` (``\\0``-terminated JSON; fds 3 and 4 on
POSIX, two inherited handles on Windows), which opens no port at all.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hmac
import itertools
import json
import logging
import os
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Coroutine
from typing import Any, Protocol

import aiohttp
from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.browser_harness import host_vet, url_gate
from kiro_crew.browser_harness.frames import Source, enable_auto_attach

logger = logging.getLogger(__name__)

#: First id the relay uses for its own CDP requests. Daemon requests are renumbered
#: from 1, so the two ranges cannot meet in any realistic session.
RELAY_ID_BASE = 1_000_000_000

#: How long one relay-owned CDP request may wait for its reply.
SEND_TIMEOUT_SECS = 15.0
#: Most documents kept for one tab, of those from an inward address and of those from elsewhere.
#: The oldest go first. Once one from an inward address went, a page of that tab is read only
#: where the relay saw it come from elsewhere.
DOCUMENTS_MAX = 1024
#: Most of a tab's last responses whose route (direct or through a proxy) is remembered.
ROUTES_MAX = 1024
#: How long a document waits for Chrome to say whether a proxy fetched it.
ROUTE_WAIT_SECS = 1.0
#: How long a popup that is loaded once more (:meth:`CdpRelay._reload_unseen`) may take.
POPUP_RELOAD_SECS = 10.0
#: The adoption whose callback is running: a check it makes does not wait for it.
_ADOPTION: contextvars.ContextVar[asyncio.Task[Any] | None] = contextvars.ContextVar(
    "browser_adoption", default=None
)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


#: A host and the remote address and port its document came from.
_Source = tuple[str, str, int]
_BLANK = ("about:blank", "about:srcdoc")
#: What has the address of the page around it, as the worker reads it (``_NO_ADDRESS`` there).
_NO_ADDRESS = ("about:", "chrome-extension://mhjfbmdgcfjbbpaeojofohoefgiehjai/")


def _no_address(at: dict[str, Any]) -> bool:
    url = str(at.get("url") or "")
    return not url or url.startswith(_NO_ADDRESS)


def _page_of(url: Any) -> str:
    """*url* as a grant reads it: a page may change its query while it is open."""
    return str(url or "").partition("#")[0].partition("?")[0]


def _named(by_id: dict[Any, dict[str, Any]], at: dict[str, Any]) -> dict[str, Any] | None:
    """The frame whose address *at* has: itself, or the nearest one around it with an address, else
    the outermost. ``None`` when one around it is not in *by_id*."""
    seen: set[str] = set()
    while _no_address(at) and (parent := at.get("parentId")):
        if parent in seen or parent not in by_id:
            return None
        seen.add(parent)
        at = by_id[parent]
    return at


def _frames_in(tree: Any, top: str = "") -> list[dict[str, Any]]:
    """The frame *top* of a ``Page.getFrameTree`` answer (else its root), then all those in it."""
    nodes, left = [], [tree]
    while left:
        node = left.pop()
        if not isinstance(node, dict) or not isinstance(node.get("frame"), dict):
            continue
        if top and node["frame"].get("id") == top:
            return _frames_in(node)
        nodes.append(node["frame"])
        left += node.get("childFrames") or []
    return [] if top else nodes


#: What :meth:`CdpRelay.media_playing` runs in each document: reads, writes nothing.
_MEDIA_PLAYING_JS = """function () {
  const plays = root => [...root.querySelectorAll("*")].some(el =>
    el.localName === "video" || el.localName === "audio"
      ? !el.paused && !el.ended && !el.muted && el.volume > 0
      : !!el.shadowRoot && plays(el.shadowRoot));
  return plays(this);
}"""

#: What :meth:`CdpRelay.holds_unsent` runs in each document: reads, writes nothing.
_UNSENT_JS = """function () {
  const text = ["text", "search", "url", "tel", "email", "password", "number",
    "date", "time", "datetime-local", "month", "week"];
  // The browser's own mark of a control somebody changed and left.
  const changed = el => el.matches(":user-valid, :user-invalid") ||
    el.getRootNode().activeElement === el;
  const holds = root => [...root.querySelectorAll("*")].some(el => {
    const tag = el.localName, type = tag === "input" ? el.type : "";
    if (el.shadowRoot && holds(el.shadowRoot)) return true;
    if (type === "file") return el.files.length > 0;
    if (type === "checkbox" || type === "radio") return el.checked !== el.defaultChecked;
    if (type === "range" || type === "color") {
      // These two always have a value, and no mark. What they came with, as the browser reads it:
      // the type last, since a limit that comes after it moves the value already there.
      const came = el.ownerDocument.createElement("input");
      for (const name of ["min", "max", "step", "value", "type"])
        if (el.hasAttribute(name)) came.setAttribute(name, el.getAttribute(name));
      return el.value !== came.value;
    }
    if (tag === "textarea" || text.includes(type))
      // A page that writes the value back as its default (most frameworks do) leaves only the
      // mark to tell.
      return el.value !== el.defaultValue || el.validity.badInput ||
        (changed(el) && el.value.trim() !== "");
    if (tag === "select") {
      const given = [...el.options].filter(o => o.defaultSelected);
      const came = given.length || el.multiple || el.size > 1 ? given
        : [...el.options].filter(o => !o.matches(":disabled")).slice(0, 1);
      const now = [...el.selectedOptions];
      return now.length !== came.length || now.some(o => !came.includes(o));
    }
    // An editor has no value it came with: anything in one counts.
    return el.isContentEditable && !(el.parentElement || {}).isContentEditable &&
      (el.textContent.trim() !== "" ||
        !!el.querySelector("img[src], svg, video, audio, canvas, object, embed, iframe, " +
          "table, hr, li"));
  });
  return holds(this);
}"""

#: The commands :meth:`CdpRelay.emulate` sends: the ``set_appearance`` and ``resize`` ops.
EMULATE_METHODS = frozenset(
    {
        "Emulation.setEmulatedMedia",
        "Emulation.setDeviceMetricsOverride",
        "Emulation.clearDeviceMetricsOverride",
    }
)

#: The websocket path prefix the relay serves to the daemon, followed by the per-start
#: secret. Chrome's own path shape, so a client that pattern-matches on
#: ``/devtools/browser/`` keeps working.
RELAY_WS_PREFIX = "/devtools/browser/"

#: Bytes of entropy in the per-start secret (URL-safe base64, 32 characters).
_SECRET_BYTES = 24

#: Longest ``\0``-terminated message the pipe upstream reads: a screencast frame or
#: a DOM snapshot can be several MiB; Chrome has no documented ceiling.
PIPE_MESSAGE_LIMIT = 256 * 1024 * 1024
_PIPE_TERMINATOR = b"\0"

#: The loopback address every relay socket binds and every relay URL names.
LOOPBACK_HOST = "127.0.0.1"

#: ``/json/version`` fields the daemon reads. Harness takes only
#: ``webSocketDebuggerUrl``; the rest keep the shape Chrome answers.
_VERSION_BROWSER = "KiroCrew/cdp-relay"
_VERSION_PROTOCOL = "1.3"

#: No cap on a websocket message: a screencast frame or a DOM snapshot can exceed
#: aiohttp's 4 MiB default, and both ends are loopback.
_UNLIMITED_MESSAGE = 0

#: Grace for the websocket close handshake when the relay shuts down.
_CLOSE_TIMEOUT_SECS = 5.0

#: What ``receive()`` answers once a daemon client's connection is over without a
#: close frame of its own: the transport ended, or an error closed it.
_CLIENT_GONE = frozenset({aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED})

#: The events ``Target.setDiscoverTargets`` turns on. The relay enables discovery
#: for itself, so these reach a daemon client only if that client asked too.
_DISCOVERY_EVENTS = frozenset(
    {"Target.targetCreated", "Target.targetInfoChanged", "Target.targetDestroyed"}
)

#: Most popup -> opener links kept. A link outlives its popup (the route walks it
#: back when the popup closes), so the map is bounded rather than pruned on close.
_OPENER_CAP = 1024

EventCallback = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


async def _unheard(_event: dict[str, Any]) -> None:
    """The events of a session that only asks."""


class CdpError(RuntimeError):
    """The browser answered a relay-owned request with a CDP ``error``."""

    def __init__(self, method: str, error: dict[str, Any]) -> None:
        super().__init__(f"{method}: {error.get('message', error)}")
        self.method = method
        self.error = error


class UpstreamRefused(RuntimeError):
    """The program at the other end of the connection is not the browser it was made for."""


class RelayClosed(RuntimeError):
    """The upstream connection is gone; no request can be answered."""


class Upstream(Protocol):
    """The browser end of the relay: text messages in both directions, then close."""

    async def send(self, raw: str) -> None: ...

    def messages(self) -> AsyncIterator[str]: ...

    async def close(self) -> None: ...


class _WsUpstream:
    """A CDP websocket (the user's Chrome; Kiro's Chromium after a Windows pipe failure)."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse, session: aiohttp.ClientSession):
        self._ws = ws
        self._session = session

    async def send(self, raw: str) -> None:
        await self._ws.send_str(raw)

    async def messages(self) -> AsyncIterator[str]:
        async for msg in self._ws:
            if msg.type is aiohttp.WSMsgType.TEXT:
                yield msg.data

    async def close(self) -> None:
        await _close_quietly(self._ws)
        await self._session.close()


class PipeUpstream:
    """Chromium's ``--remote-debugging-pipe``: one pipe into the browser, one out of it.

    Each message is JSON followed by one ``\\0``. *reader* and *writer* are the
    gateway's ends of the two pipes; the browser holds the other two. *read_transport*,
    when given, is closed with the writer: the Windows proactor loop keeps a read pipe
    open after its end of file, where the POSIX loops close it themselves.
    """

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        read_transport: asyncio.BaseTransport | None = None,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._read_transport = read_transport

    async def send(self, raw: str) -> None:
        self._writer.write(raw.encode("utf-8") + _PIPE_TERMINATOR)
        await self._writer.drain()

    async def messages(self) -> AsyncIterator[str]:
        while True:
            try:
                chunk = await self._reader.readuntil(_PIPE_TERMINATOR)
            except asyncio.IncompleteReadError:
                return
            except asyncio.LimitOverrunError:
                logger.warning(
                    "relay: pipe message over %d bytes; dropping upstream", PIPE_MESSAGE_LIMIT
                )
                return
            yield chunk[:-1].decode("utf-8", errors="replace")

    async def close(self) -> None:
        self._writer.close()
        if self._read_transport is not None:
            self._read_transport.close()
        try:
            await asyncio.wait_for(self._writer.wait_closed(), _CLOSE_TIMEOUT_SECS)
        except Exception:  # noqa: BLE001 - the browser end may already be gone
            pass


def fd_at_or_above(fd: int, floor: int) -> int:
    """Return an fd for the same file at or above *floor*; *fd* itself is closed.

    ``F_DUPFD`` picks the lowest free fd at or above *floor* in one call. A loop of
    ``os.dup`` cannot: with two free slots below *floor* it bounces between them.
    POSIX only; the pipe launcher is its one caller.
    """
    if fd >= floor:
        os.set_inheritable(fd, True)
        return fd
    higher = platform_compat.dup_fd_at_or_above(fd, floor)
    os.close(fd)
    os.set_inheritable(higher, True)
    return higher


async def pipe_upstream_from_fds(read_fd: int, write_fd: int) -> PipeUpstream:
    """Wrap the gateway's ends of the two debugging pipes (POSIX only).

    *read_fd* is where the browser's fd 4 writes; *write_fd* feeds the browser's
    fd 3. Both are owned by the returned upstream from here on.
    """
    # Wrapped before the first await, so each fd has exactly one owner from here:
    # its file object, then the transport that adopts that same object. Closing the
    # objects on failure is idempotent and never closes a reused fd number.
    files: list[Any] = []
    try:
        files.append(os.fdopen(read_fd, "rb", buffering=0))
        files.append(os.fdopen(write_fd, "wb", buffering=0))
    except BaseException:
        for owned in files:
            with contextlib.suppress(Exception):
                owned.close()
        # fdopen itself failed: close the raw fds nothing wrapped yet.
        for fd in (read_fd, write_fd)[len(files) :]:
            with contextlib.suppress(OSError):
                os.close(fd)
        raise
    return await pipe_upstream_from_pipes(files[0], files[1])


async def pipe_upstream_from_pipes(
    read_pipe: Any, write_pipe: Any, *, close_read_end: bool = False
) -> PipeUpstream:
    """Wrap the gateway's ends of the two debugging pipes as the event loop adopts them.

    File objects on POSIX; on Windows ``asyncio.windows_utils.PipeHandle`` of two
    overlapped handles, which the proactor loop reads and writes, with
    *close_read_end* (see :class:`PipeUpstream`). Both are owned by the returned
    upstream from here on, and closed when this raises.
    """
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=PIPE_MESSAGE_LIMIT)
    owned: list[Any] = [read_pipe, write_pipe]
    try:
        read_transport, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), read_pipe
        )
        owned.append(read_transport)
        write_transport, write_protocol = await loop.connect_write_pipe(
            asyncio.streams.FlowControlMixin, write_pipe
        )
    except BaseException:
        for item in reversed(owned):
            with contextlib.suppress(Exception):
                item.close()
        raise
    writer = asyncio.StreamWriter(write_transport, write_protocol, None, loop)
    return PipeUpstream(reader, writer, read_transport if close_read_end else None)


class CdpRelay:
    """The gateway's one CDP connection, served to the daemon and tapped by the gateway.

    One instance per browser connection. :meth:`start` connects upstream and starts
    the loopback server; :meth:`close` tears both down. The ``agent_targets`` ledger
    and the relay-owned sessions live for the connection's lifetime.
    """

    def __init__(self) -> None:
        self.url = ""
        self.ws_url = ""
        self.upstream_url = ""
        #: Called with each agent tab the relay opens or ledgers as a popup, as soon
        #: as it is known. The stream lane hooks its screencast here.
        self.on_target_created: Callable[[str], Awaitable[None]] | None = None
        #: Called once when the upstream connection closes for any reason.
        self.on_upstream_closed: Callable[[], Awaitable[None]] | None = None
        #: Called each time the last daemon client leaves an open relay (a keepalive
        #: timeout closes the daemon's one link, and its CDP client does not reconnect),
        #: with that client's close code and reason; the code is ``None`` when the
        #: connection ended without a close frame.
        self.on_clients_gone: Callable[[int | None, str], Coroutine[Any, Any, None]] | None = None
        #: Called with ``(target_id, session_id)`` once the relay holds its own
        #: session on an agent tab, and with ``(target_id, session_id, msg)`` for each
        #: event on it: the sign-in guard (``browser_harness.sign_in_guard``).
        self.on_tab_adopted: Callable[[str, str], Awaitable[None]] | None = None
        self.on_tab_event: Callable[[str, str, dict[str, Any]], Awaitable[None]] | None = None
        #: Called with each ``Fetch.requestPaused`` on the browser target itself (no
        #: session): the guard answers those sign-in-host requests (each goes on,
        #: never signed). Never forwarded.
        self.on_browser_paused: EventCallback | None = None
        self._secret = secrets.token_urlsafe(_SECRET_BYTES)
        self._up: Upstream | None = None
        self._up_lock: asyncio.Lock | None = None
        self._runner: web.AppRunner | None = None
        self._reader: asyncio.Task[None] | None = None
        #: Callback tasks started off the reader, held until done (the loop keeps
        #: only a weak reference) and cancelled by :meth:`close`.
        self._callbacks: set[asyncio.Task[None]] = set()
        self._clients: set[web.WebSocketResponse] = set()
        self._down_ids = itertools.count(1)
        self._routes: dict[int, tuple[web.WebSocketResponse, Any]] = {}
        self._ids = itertools.count(RELAY_ID_BASE)
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        #: Requests whose wait timed out, with what to do should their reply still come.
        self._late: dict[int, Callable[[dict[str, Any]], None]] = {}
        #: Tab opens still naming their tab, held until done (the loop keeps weak refs).
        #: A close does not cancel one: its request then fails ``RelayClosed`` instead.
        self._naming: set[asyncio.Task[str]] = set()
        self._own_sessions: dict[str, EventCallback] = {}
        #: The helper call that each attach on its way (by id) and its session are for.
        self._attached_for: dict[int | str, int] = {}
        self._ended_calls: set[int] = set()
        #: Child sessions a relay-owned session auto-attached (out-of-process iframes).
        self._children: dict[str, set[str]] = {}
        #: Child sessions dropped with their parent: Chrome's late detach events for
        #: them are swallowed, never broadcast to a daemon client.
        self._closing: set[str] = set()
        self._adopted: dict[str, str] = {}
        #: The one adopting task per ledgered target, so two callers never attach two
        #: sessions (an override set on one could not be cleared from the other).
        self._adopting: dict[str, asyncio.Task[None]] = {}
        #: The documents Chrome itself fetched from an inward address
        #: (``host_vet.remote_is_inward``): agent tab -> loader id, which is the request id of
        #: a document too -> where it came from while its route is not known, else ``None``.
        self.inward_documents: dict[str, dict[str, tuple[_Source, bool] | None]] = {}
        #: Agent tab -> the loader ids of its other documents.
        self._other_documents: dict[str, dict[str, None]] = {}
        #: The loader of each tab's own last document, as opposed to those of its frames.
        self._top_loader: dict[str, str] = {}
        #: The agent tabs that :attr:`inward_documents` misses a document of.
        self._documents_lost: set[str] = set()
        #: Agent tab -> out-of-process frame -> the relay's own session on it.
        self._frame_sessions: dict[str, dict[str, str]] = {}
        #: Agent tab -> request id -> whether a proxy fetched that response.
        self._proxied: dict[str, dict[str, bool]] = {}
        #: Last route at each endpoint, for cache responses without route information.
        self._source_routes: dict[_Source, bool] = {}
        #: Agent tab -> the document that is being loaded once more, and until when it may.
        self._reloading: dict[str, tuple[str, float]] = {}
        self._agent_targets: list[str] = []
        #: Whether the browser is one of ours with no window on a screen. The supervisor says so.
        self.headless = False
        #: Agent tab -> whether a person was it, for one something went into since its page came
        #: (:meth:`note_input`).
        self._noted: dict[str, bool] = {}
        #: Agent tab -> its page's address (its hash: one can be long), and how the next page
        #: comes: loader id and type (:meth:`_observe_page`).
        self._address: dict[str, int] = {}
        self._coming: dict[str, tuple[str, str]] = {}
        #: Ledgered target -> the browser context it opened in ("" is the default).
        self._target_contexts: dict[str, str] = {}
        #: Agent tab -> the caller it was opened for (:meth:`open_tag`).
        self._open_tags: dict[str, str] = {}
        #: Session key -> the browser context its tabs open in (per-chat isolation).
        self._session_contexts: dict[str, str] = {}
        #: How many per-chat contexts Chrome has been asked for and not yet named.
        self._contexts_opening = 0
        #: Per-chat contexts of read-only apps (``apps.browser_sites``): never filled with
        #: credentials (``HarnessSupervisor``), and every page dialog in them is dismissed
        #: (:meth:`_dismiss_dialog`). Added before any await once the context is known,
        #: maps to its card turn until the context is successfully disposed.
        self.bare_contexts: dict[str, str] = {}

        #: Popup target -> the agent target that opened it (see the module doc).
        self._openers: dict[str, str] = {}
        #: A daemon client turned discovery on itself: discovery events reach clients.
        self._client_discovers = False
        self._closed = False
        self._torn_down = False
        self.forwarded_up = 0
        self.forwarded_down = 0

    # ── lifecycle ──

    async def start(
        self, upstream: str | Upstream, check: Callable[[Any], str] | None = None
    ) -> str:
        """Connect to the browser and serve the relay; return the daemon's HTTP URL.

        *upstream* is a CDP websocket URL or an already-open :class:`PipeUpstream`.
        A URL blocks for as long as the browser holds the handshake -- on the
        user's Chrome that is until the person clicks Allow, with no deadline on
        purpose: a deadline would drop the sheet and the retry would raise a
        second one. *check* is asked who is at the other end of that connection, and
        no command goes out on one it gives a reason to refuse (:class:`UpstreamRefused`).

        The returned URL carries the per-start secret; it goes to the daemon and
        nowhere else.
        """
        self._up_lock = asyncio.Lock()
        if isinstance(upstream, str):
            self.upstream_url = upstream
            self._up = await _connect_ws(upstream, check)
        else:
            self.upstream_url = "pipe"
            self._up = upstream
        app = web.Application(client_max_size=_UNLIMITED_MESSAGE)
        app.router.add_get("/{token}/json/version", self._serve_version)
        app.router.add_get("/{token}/json", self._serve_version)
        app.router.add_get(RELAY_WS_PREFIX + "{token}", self._serve_client)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, LOOPBACK_HOST, 0)
        await site.start()
        port = _site_port(site)
        self.url = f"http://{LOOPBACK_HOST}:{port}/{self._secret}"
        self.ws_url = f"ws://{LOOPBACK_HOST}:{port}{RELAY_WS_PREFIX}{self._secret}"
        self._reader = asyncio.create_task(self._read_upstream(), name="cdp-relay-upstream")
        await self._discover_popups()
        return self.url

    async def _discover_popups(self) -> None:
        """Turn target discovery on, so a popup an agent tab opens is seen.

        Best effort: a browser that refuses leaves popups unledgered, exactly as
        before, and every other op still works.
        """
        try:
            await self.send("Target.setDiscoverTargets", {"discover": True})
        except (CdpError, RelayClosed, asyncio.TimeoutError) as exc:
            logger.debug("relay: target discovery not enabled; popups stay unseen: %s", exc)

    def _authorized(self, request: web.Request) -> bool:
        token = request.match_info.get("token", "")
        return hmac.compare_digest(token.encode("utf-8"), self._secret.encode("utf-8"))

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def client_count(self) -> int:
        """Daemon websockets connected now."""
        return len(self._clients)

    async def close(self) -> None:
        """Stop serving, drop every client, close the upstream connection. Idempotent.

        ``closed`` alone does not short-circuit this: the upstream reader marks the
        relay closed when the browser hangs up, and the listener and client
        session still need releasing afterwards.
        """
        if self._torn_down:
            return
        self._torn_down = True
        self._closed = True
        self._fail_pending(RelayClosed("relay closed"))
        for ws in list(self._clients):
            await _close_quietly(ws)
        self._clients.clear()
        if self._reader is not None and self._reader is not asyncio.current_task():
            self._reader.cancel()
            try:
                await self._reader
            except (asyncio.CancelledError, Exception):  # noqa: BLE001 - teardown
                pass
        # Cancel every callback and in-flight adoption: callbacks log their own
        # outcome (``_callback_done``); a tab's adoption logs its own failures.
        tasks = [*self._callbacks, *self._adopting.values()]
        tasks = [t for t in tasks if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            # A close cut while it waits still releases the connection and listener:
            # the next close returns at ``_torn_down``.
            if self._up is not None:
                try:
                    await self._up.close()
                except Exception:  # noqa: BLE001 - teardown of a connection already failing
                    pass
            if self._runner is not None:
                await self._runner.cleanup()
            self._up = None
            self._runner = None

    # ── the relay's own requests ──

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session_id: str | None = None,
        *,
        quiet: bool = False,
        on_late: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """One relay-owned CDP request; the ``result`` of its reply.

        Raises :class:`CdpError` on a CDP error reply and :class:`RelayClosed` when
        the upstream is gone. With *quiet* a CDP error answers ``{}`` instead:
        for the late ``Page.screencastFrameAck`` a stopped screencast still
        emits, where the error is expected and carries nothing. *on_late* is handed
        the reply should it arrive after the wait timed out.
        """
        if self._closed or self._up is None:
            raise RelayClosed("relay is not connected")
        mid = next(self._ids)
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        body: dict[str, Any] = {"id": mid, "method": method, "params": params or {}}
        if session_id:
            body["sessionId"] = session_id
        if on_late is not None:
            # Before the wait: a reply that lands as the wait times out still reaches it.
            self._late[mid] = on_late
        timed_out = False
        try:
            await self._send_upstream(json.dumps(body))
            try:
                reply = await asyncio.wait_for(fut, SEND_TIMEOUT_SECS)
            except asyncio.TimeoutError:
                timed_out = True
                if on_late is not None and fut.done() and not fut.cancelled():
                    # The reply was set as the wait timed out, and the wait dropped it.
                    self._late.pop(mid, None)
                    on_late(fut.result())
                raise
        finally:
            self._pending.pop(mid, None)
            if not timed_out:
                self._late.pop(mid, None)
            if fut.done() and not fut.cancelled():
                # A hang-up or close() can fail the request while its send is still in
                # flight; read that failure, or asyncio logs it as never retrieved.
                fut.exception()
        if "error" in reply:
            if quiet:
                return {}
            raise CdpError(method, reply["error"])
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    async def attach(self, target_id: str, on_event: EventCallback) -> str:
        """Attach a relay-owned flat session to *target_id*; events go to *on_event*.

        The session id is returned. Nothing on it ever reaches a daemon client. A
        reply that names no session raises :class:`CdpError` and registers nothing.
        """
        res = await self.send("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        sid = res.get("sessionId")
        if not isinstance(sid, str) or not sid:
            raise CdpError("Target.attachToTarget", {"message": "the reply named no session"})
        self._own_sessions[sid] = on_event
        return sid

    async def detach(self, session_id: str) -> None:
        """Detach a relay-owned session. A session already gone is not an error."""
        self._own_sessions.pop(session_id, None)
        self._drop_children(session_id)
        await self.send("Target.detachFromTarget", {"sessionId": session_id}, quiet=True)

    def _track_child(self, parent: str, msg: dict[str, Any]) -> None:
        """A relay-owned session auto-attached a child (an out-of-process iframe).

        Registered BEFORE the event reaches the owner's callback, and synchronously,
        so the child's own replies and events are never forwarded to a daemon
        client: they belong to whoever owns the parent. Detach drops it again.
        """
        method = msg.get("method")
        if method not in ("Target.attachedToTarget", "Target.detachedFromTarget"):
            return
        child = (msg.get("params") or {}).get("sessionId")
        if not isinstance(child, str) or not child:
            return
        if method == "Target.attachedToTarget":
            self._own_sessions[child] = self._own_sessions[parent]
            self._children.setdefault(parent, set()).add(child)
        else:
            self._own_sessions.pop(child, None)
            self._children.get(parent, set()).discard(child)
            self._drop_children(child)

    def _drop_children(self, session_id: str) -> None:
        for child in self._children.pop(session_id, set()):
            self._own_sessions.pop(child, None)
            if len(self._closing) < 4096:
                self._closing.add(child)
            self._drop_children(child)

    def owns_session(self, session_id: str) -> bool:
        return session_id in self._own_sessions

    # ── the tab ledger ──

    def agent_targets(self) -> list[str]:
        """Agent tabs (opened or ledgered as popups), in creation order, still believed open."""
        return list(self._agent_targets)

    def context_of(self, target_id: str) -> str:
        """The browser context a ledgered tab opened in; ``""`` for the default context."""
        return self._target_contexts.get(target_id, "")

    def opener_of(self, target_id: str) -> str:
        """The agent target that opened popup *target_id*, or ``""`` if none did.

        Still answers after either tab closed, so a chat bound to a popup that
        closed itself can walk back to the tab it came from.
        """
        return self._openers.get(target_id, "")

    def open_tag(self, target_id: str) -> str:
        """The caller :meth:`open_agent_tab` opened *target_id* for, or ``""``."""
        return self._open_tags.get(target_id, "")

    def note_input(self, targets: Collection[str], person: bool = False) -> None:
        """Something went into the window of *targets*, by the agent or by a *person*. Each of
        its tabs gets the note, a popup of one too: nobody has to know which one it was."""
        window = set(targets)
        for target in self._agent_targets:  # an opener comes before its popup
            if target in window or self._openers.get(target) in window:
                window.add(target)
                self._noted[target] = person or self._noted.get(target, False)

    def noted(self, target_id: str, person: bool = False) -> bool:
        """Whether something went into an agent tab since its page came; by a *person*, if asked."""
        note = self._noted.get(target_id)
        return note is True if person else note is not None

    def forget_target(self, target_id: str) -> None:
        """Drop *target_id* from the ledger (the stream lane saw it destroyed)."""
        self._open_tags.pop(target_id, None)
        if target_id in self._agent_targets:
            self._agent_targets.remove(target_id)
        self._adopted.pop(target_id, None)
        self._adopting.pop(target_id, None)
        self._proxied.pop(target_id, None)
        self._frame_sessions.pop(target_id, None)
        self.inward_documents.pop(target_id, None)
        self._other_documents.pop(target_id, None)
        self._top_loader.pop(target_id, None)
        self._documents_lost.discard(target_id)
        self._reloading.pop(target_id, None)
        self._noted.pop(target_id, None)
        self._address.pop(target_id, None)
        self._coming.pop(target_id, None)
        self._target_contexts.pop(target_id, None)

    # ── per-chat browser contexts ──

    def session_context(self, key: str) -> str:
        """The browser context session *key*'s tabs open in, or ``""`` before it has one."""
        return self._session_contexts.get(key, "")

    def session_context_ids(self) -> list[str]:
        """Every open per-chat context on this connection."""
        return list(self._session_contexts.values())

    def opening(self) -> bool:
        """Whether a chat's context or tab is being made: neither is listed yet."""
        return bool(self._contexts_opening or self._naming)

    async def ensure_session_context(self, key: str) -> tuple[str, bool]:
        """The browser context *key*'s tabs open in; and whether it was created just now.

        ``disposeOnDetach`` asks Chrome to drop the context when this connection
        closes, so a chat's cookies never outlive the relay that made them.
        """
        existing = self._session_contexts.get(key)
        if existing:
            return existing, False
        self._contexts_opening += 1
        try:
            created = await self.send("Target.createBrowserContext", {"disposeOnDetach": True})
        finally:
            self._contexts_opening -= 1
        context = str(created.get("browserContextId") or "")
        if not context:
            raise RuntimeError("the browser created no context for this session")
        self._session_contexts[key] = context
        return context, True

    async def dispose_session_context(self, key: str, *, require_success: bool = False) -> None:
        """Dispose *key*'s context, closing every tab still in it. No context is a no-op."""
        context = self._session_contexts.get(key)
        if not context:
            return
        try:
            await self.send("Target.disposeBrowserContext", {"browserContextId": context})
        except Exception:  # noqa: BLE001 - a context already gone with its connection
            if require_success:
                # A lost reply can follow a successful disposal. Only a complete
                # list proving absence lets the next bind replace this context.
                ids = (await self.send("Target.getBrowserContexts")).get("browserContextIds")
                if (
                    not isinstance(ids, list)
                    or not all(isinstance(i, str) for i in ids)
                    or context in ids
                ):
                    raise
                self.bare_contexts.pop(context, None)
            else:
                logger.debug("relay: disposing a chat's context failed", exc_info=True)
        else:
            self.bare_contexts.pop(context, None)
        if self.session_context(key) == context:
            self._session_contexts.pop(key, None)

    async def open_agent_tab(
        self,
        context: str = "",
        tag: str = "",
        on_open: Callable[[str], bool | None] | None = None,
    ) -> str:
        """Open one blank agent tab in a window of its own, in *context*; its target id.

        The ONE way an agent tab is opened (``windows.open_tab``): the daemon's own
        creates are refused (see the module doc). The tab joins the ledger, in
        *context* (``""`` is the default one), and the relay's own session holds it
        before this returns, so the sign-in guard's interception covers its first
        navigation. *tag* names the caller the tab is for (:meth:`open_tag`), known
        before the tab is adopted, so a guard that runs on adoption gives it that
        caller's op and no other chat's. ``background`` keeps the new window from
        taking the person's focus. *on_open* is told the target id as soon as the browser
        names it, before the awaits that follow, so a cancel there leaves a tab its
        caller already owns. An *on_open* that answers ``False`` has no window left
        for it (closed meanwhile): the tab is closed and the open raises.
        """
        params: dict[str, Any] = {"url": "about:blank", "newWindow": True, "background": True}
        if context:
            params["browserContextId"] = context
        # Naming the tab runs to its end even if this open is cancelled: Chrome creates
        # the window once the request is sent, so its owner must still be told.
        naming = asyncio.create_task(
            self._name_agent_tab(params, context, tag, on_open), name="cdp-relay-open-tab"
        )
        self._naming.add(naming)
        naming.add_done_callback(self._naming_done)
        target_id = await asyncio.shield(naming)
        adopting = self._adopting.get(target_id)
        if adopting is not None:
            # Not ``shield``: a close cancels the adoption, and that is a closed relay.
            await asyncio.wait([adopting])
        return target_id

    async def _name_agent_tab(
        self,
        params: dict[str, Any],
        context: str,
        tag: str,
        on_open: Callable[[str], bool | None] | None,
    ) -> str:
        """Create the tab, tell its owner, and ledger it: :meth:`open_agent_tab`'s core."""
        created = await self.send("Target.createTarget", params, on_late=self._close_late_tab)
        target_id = created.get("targetId")
        if not isinstance(target_id, str) or not target_id:
            raise CdpError("Target.createTarget", {"message": "the reply named no target"})
        if tag:
            self._open_tags[target_id] = tag
        if on_open is not None and on_open(target_id) is False:
            self._open_tags.pop(target_id, None)
            self._spawn_callback(self._close_quietly(target_id), "cdp-relay-close-unowned-tab")
            raise CdpError("Target.createTarget", {"message": "its window closed while it opened"})
        await self._record_agent_target(target_id, context)
        return target_id

    def _naming_done(self, task: asyncio.Task[str]) -> None:
        # Its open reads the outcome; a cancelled open leaves it unread, so read it here.
        self._naming.discard(task)
        if not task.cancelled():
            task.exception()

    def _close_late_tab(self, reply: dict[str, Any]) -> None:
        """A create answered after its wait timed out: nobody owns that tab, so close it."""
        target_id = (reply.get("result") or {}).get("targetId")
        if isinstance(target_id, str) and target_id:
            self._spawn_callback(self._close_quietly(target_id), "cdp-relay-close-late-tab")

    async def _close_quietly(self, target_id: str) -> None:
        await self.send("Target.closeTarget", {"targetId": target_id}, quiet=True)

    async def close_agent_targets(self, targets: Collection[str] | None = None) -> None:
        """Close every ledgered tab, or only the ledgered ones in *targets* (one chat's).

        The person's own tabs are never in the ledger.
        """
        for target_id in self.agent_targets():
            if targets is not None and target_id not in targets:
                continue
            try:
                await self.send("Target.closeTarget", {"targetId": target_id}, quiet=True)
            except RelayClosed:
                break
            self.forget_target(target_id)

    async def _adopt(self, target_id: str) -> None:
        """Hold a focus-emulating session on an agent tab so it keeps rendering."""
        if target_id in self._adopted or self._closed:
            return
        try:
            sid = await self.attach(target_id, self._tab_events(target_id))
            self._adopted[target_id] = sid
            # The address each document came from, for the landing check
            # (``host_vet.remote_is_inward``). A tab without it is judged by URL alone.
            with contextlib.suppress(CdpError, asyncio.TimeoutError):
                await self.send("Network.enable", {}, sid)
                await enable_auto_attach(self, sid)
            await self.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, sid)
            if self.context_of(target_id) in self.bare_contexts:
                with contextlib.suppress(CdpError, asyncio.TimeoutError):
                    await self.watch_dialogs(sid)
            if self.on_tab_adopted is not None:
                token = _ADOPTION.set(asyncio.current_task())
                try:
                    await self.on_tab_adopted(target_id, sid)
                finally:
                    _ADOPTION.reset(token)
            if target_id in self._openers:
                await self._reload_unseen(target_id, sid)
        except (CdpError, RelayClosed, asyncio.TimeoutError) as exc:
            if target_id not in self._adopted:
                # Not attached: a later :meth:`emulate` tries again.
                self._adopting.pop(target_id, None)
            logger.debug("relay: focus emulation on %s not enabled: %s", target_id, exc)

    async def watch_dialogs(self, sid: str) -> None:
        """Have the relay's own session *sid* told of the page's dialogs (``Page.enable``)."""
        await self.send("Page.enable", {}, sid)

    async def _dismiss_dialog(self, sid: str, params: Any) -> None:
        """Answer a dialog in a read-only context: leave the page on ``beforeunload``,
        cancel every other (``alert``, ``confirm``, ``prompt``), so nothing is confirmed."""
        leave = isinstance(params, dict) and params.get("type") == "beforeunload"
        with contextlib.suppress(CdpError, RelayClosed, asyncio.TimeoutError):
            await self.send("Page.handleJavaScriptDialog", {"accept": leave}, sid)

    def _tab_events(self, target_id: str) -> EventCallback:
        async def deliver(msg: dict[str, Any]) -> None:
            own = self._adopted.get(target_id)
            if own is None:
                return  # the tab closed while this was on its way
            method, params = msg.get("method"), msg.get("params") or {}
            if method == "Network.responseReceived":
                self._note_document(target_id, params)
                return
            if method == "Network.responseReceivedExtraInfo":
                self._note_route(target_id, params)
            elif method in ("Target.attachedToTarget", "Target.detachedFromTarget"):
                self._note_frame(target_id, method, params)
                return
            if msg.get("sessionId") not in (None, own):
                return  # what a frame's own session says is for the record alone
            if (
                msg.get("method") == "Page.javascriptDialogOpening"
                and self.context_of(target_id) in self.bare_contexts
            ):
                self._spawn_callback(self._dismiss_dialog(own, msg.get("params")), "cdp-dialog")
            if self.on_tab_event is not None:
                await self.on_tab_event(target_id, own, msg)

        return deliver

    def _note_frame(self, target_id: str, method: str, params: dict[str, Any]) -> None:
        """Keep the relay's own session on an out-of-process frame, and listen on it."""
        sid, frame = params.get("sessionId"), (params.get("targetInfo") or {}).get("targetId")
        frames = self._frame_sessions.setdefault(target_id, {})
        if method == "Target.attachedToTarget" and isinstance(frame, str) and isinstance(sid, str):
            frames[frame] = sid
            self._spawn_callback(self._watch_frame(sid), "cdp-watch-frame")
        # A frame that went took the sessions of those in it along (:meth:`_drop_children`).
        for gone in [f for f, s in frames.items() if s not in self._own_sessions]:
            del frames[gone]

    async def _watch_frame(self, sid: str) -> None:
        """Have the relay told where the documents of the frame on session *sid* come from, and
        of the out-of-process frames in it."""
        with contextlib.suppress(CdpError, RelayClosed, asyncio.TimeoutError):
            # No body is ever asked for, so the browser keeps none.
            keep = {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0}
            await self.send("Network.enable", keep, sid)
            await enable_auto_attach(self, sid)

    def _note_document(self, target_id: str, params: dict[str, Any]) -> None:
        """Keep whether a document of *target_id*, of its page or of a frame, is one that Chrome
        itself fetched from an inward address. What a frame shows is asked when it is judged."""
        response, loader = params.get("response"), params.get("loaderId")
        if (
            params.get("type") != "Document"
            or not isinstance(response, dict)
            or not isinstance(loader, str)
        ):
            return
        if params.get("frameId") == target_id:
            self._top_loader[target_id] = loader
        url, port = str(response.get("url") or ""), response.get("remotePort")
        address = str(response.get("remoteIPAddress") or "")
        proxied, host = self._proxied.get(target_id, {}).get(loader), url_gate.public_dns_name(url)
        if (
            not isinstance(port, int)
            or host is None
            or not host_vet.remote_is_inward(url, (address, port), direct=True)
        ):
            self._note_other(target_id, loader)
            return
        source = (host, address, port)
        cached = response.get("fromDiskCache") is True
        if cached:
            proxied = self._source_routes.get(source)
        elif proxied is not None:
            self._remember_route(source, proxied)
        same_port = host_vet.remote_is_inward(url, (address, port))
        pending = not cached and proxied is None and params.get("hasExtraInfo") is True
        if proxied or (not pending and proxied is None and not same_port):
            self._note_other(target_id, loader)
            return
        kept = self.inward_documents.setdefault(target_id, {})
        if len(kept) >= DOCUMENTS_MAX:
            del kept[next(iter(kept))]
            self._documents_lost.add(target_id)
        kept[loader] = (source, same_port) if pending else None

    def _remember_route(self, source: _Source, proxied: bool) -> None:
        self._source_routes.pop(source, None)
        if len(self._source_routes) >= ROUTES_MAX:
            del self._source_routes[next(iter(self._source_routes))]
        self._source_routes[source] = proxied

    def _note_other(self, target_id: str, loader: str) -> None:
        others = self._other_documents.setdefault(target_id, {})
        if len(others) >= DOCUMENTS_MAX:  # the page on show is kept, however much its frames load
            top = self._top_loader.get(target_id)
            del others[next(at for at in others if at != top)]
        others[loader] = None

    def _note_route(self, target_id: str, params: dict[str, Any]) -> None:
        """Note whether a proxy fetched a response: then its remote address is the proxy's.

        Chrome names the address space of each connection it made itself, and ``Unknown`` for
        one through a proxy. A redirect's own answer is left out: the document after it has the
        same request id and a route of its own.
        """
        request = params.get("requestId")
        if not isinstance(request, str) or (
            params.get("statusCode") in _REDIRECT_STATUSES
            and any(str(name).lower() == "location" for name in params.get("headers") or ())
        ):
            return
        if not params.get("resourceIPAddressSpace"):
            return
        proxied = params["resourceIPAddressSpace"] == "Unknown"
        routes = self._proxied.setdefault(target_id, {})
        routes.pop(request, None)
        if len(routes) >= ROUTES_MAX:
            del routes[next(iter(routes))]
        routes[request] = proxied
        kept = self.inward_documents.get(target_id, {})
        source = kept.get(request)
        if source is None:
            return
        self._remember_route(source[0], proxied)
        if not proxied:
            kept[request] = None
            return
        del kept[request]
        self._note_other(target_id, request)
        if not kept and target_id not in self._documents_lost:
            del self.inward_documents[target_id]

    def _came_from(self, target_id: str, at: dict[str, Any]) -> bool | None:
        """True for inward, or for one not seen where records are missing; False for a pending
        route, None for a document that may be read."""
        loader = str(at.get("loaderId"))
        kept = self.inward_documents.get(target_id, {})
        if loader in kept:
            return kept[loader] is None
        if target_id not in self._documents_lost:
            return None
        return (
            True
            if loader not in self._other_documents.get(target_id, {})
            and url_gate.public_dns_name(str(at.get("url") or "")) is not None
            else None
        )

    async def _reload_unseen(self, target: str, sid: str) -> None:
        """Load a popup's page once more when it came before the relay listened, so its
        source is known. Never one that a form was sent to, or that holds text not sent."""
        tree = await self.send("Page.getFrameTree", {}, sid)
        frames = _frames_in(tree.get("frameTree"))
        if not frames or self._came_from(target, frames[0]) is not True:
            return
        at = frames[0]
        loader = at.get("loaderId")
        if not loader or loader in self.inward_documents.get(target, {}):
            return
        history = await self.send("Page.getNavigationHistory", {}, sid)
        entries, index = history.get("entries"), history.get("currentIndex")
        if (
            not isinstance(entries, list)
            or not isinstance(index, int)
            or not 0 <= index < len(entries)
        ):
            return
        entry = entries[index]
        if (
            not isinstance(entry, dict)
            or not entry.get("transitionType")
            or entry["transitionType"] == "form_submit"
        ):
            return
        if await self.holds_unsent(target):  # raises where a document gives no answer
            return
        self._reloading[target] = (loader, asyncio.get_running_loop().time() + POPUP_RELOAD_SECS)
        await self.send("Page.reload", {"ignoreCache": True, "loaderId": loader}, sid)

    async def _adoption_over(self, target_id: str) -> None:
        """Wait until a popup is heard, unless its own adoption is what asks."""
        adopting = self._adopting.get(target_id)
        if (
            target_id in self.inward_documents
            and adopting
            and not adopting.done()
            and adopting not in (asyncio.current_task(), _ADOPTION.get())
        ):
            await asyncio.wait([adopting])

    async def shown_document(self, target: str) -> str:
        """The visible loader id, empty for an unrestricted tab, unique if not available."""
        await self._adoption_over(target)
        if target not in self.inward_documents:
            return ""
        try:
            reply = await self.send("Page.getFrameTree", {}, self._adopted.get(target))
            frames = _frames_in(reply.get("frameTree"))
            if frames and frames[0].get("loaderId"):
                return str(frames[0]["loaderId"])
        except (CdpError, RelayClosed, asyncio.TimeoutError):
            pass
        return secrets.token_hex(16)

    async def _shown_trees(self, target: str, frame: str) -> list[Any]:
        """The trees that locate the frame and, for a blank document, its family."""
        primary, sessions = self._adopted.get(target), self._frame_sessions.get(target, {})
        # The frame's own session first: no other frame's has to answer once the page it is, or
        # the one around it that gives its address, is found.
        own = [sessions[frame]] if frame in sessions else []
        trees: list[Any] = []
        by_id: dict[Any, dict[str, Any]] = {}
        for sid in dict.fromkeys([*own, primary, *sessions.values()]):
            try:
                reply = await self.send("Page.getFrameTree", {}, sid)
            except CdpError:
                if sid == primary or sid in self._own_sessions:
                    raise
                continue
            tree = reply.get("frameTree")
            if not isinstance(tree, dict) or not tree.get("frame"):
                return []
            trees.append(tree)
            by_id.update((at.get("id"), at) for at in _frames_in(tree))
            at = by_id.get(frame or trees[0]["frame"].get("id"))
            if at and (named := _named(by_id, at)) and not _no_address(named):
                return trees
        return trees

    @staticmethod
    def _counted_frames(
        trees: list[Any], frame: str, loader: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
        frames = [at for tree in trees for at in _frames_in(tree)]
        by_id = {at.get("id"): at for at in frames}
        root = by_id.get(frame) if frame else (frames[0] if frames else None)
        if not root or (loader and root.get("loaderId") != loader):
            return None
        if (root := _named(by_id, root)) is None:
            return None
        if root.get("url") in _BLANK:
            return root, frames
        origin = root.get("securityOrigin")
        return root, [
            at
            for tree in trees
            for at in _frames_in(tree, root.get("id", ""))
            if at is root
            or (
                origin
                and origin != "null"
                and not origin.endswith("://")
                and at.get("securityOrigin") == origin
            )
        ]

    async def _effective_origin(self, target: str, frame: str) -> str | None:
        sid = self._adopted.get(target)
        world = await self.send(
            "Page.createIsolatedWorld", {"frameId": frame, "worldName": "kirocrew-origin"}, sid
        )
        if not isinstance(context := world.get("executionContextId"), int):
            return None
        reply = await self.send(
            "Runtime.evaluate",
            {"contextId": context, "expression": "self.origin", "returnByValue": True},
            sid,
        )
        value = (reply.get("result") or {}).get("value")
        return value if isinstance(value, str) and value else None

    async def _document_source(
        self,
        target: str,
        at: dict[str, Any],
        deadline: float,
        listed: Callable[[str], Awaitable[bool]] | None,
    ) -> Source | None:
        """The verdict on one document, or None while its route or reload is pending."""
        if self._came_from(target, at) is not None and listed:
            if await listed(str(at.get("url") or "")):
                return Source.OPEN
        if self._came_from(target, at) is None:  # read again: a route came meanwhile
            return Source.OPEN
        loader = str(at.get("loaderId"))
        stored = self.inward_documents.get(target, {})
        now = asyncio.get_running_loop().time()
        if loader not in stored:
            reload = self._reloading.get(target)
            return None if reload and loader == reload[0] and now < reload[1] else Source.UNKNOWN
        pending = stored[loader]
        if pending is None:
            return Source.INWARD
        if now < deadline:
            return None
        return Source.INWARD if pending[1] else Source.OPEN

    async def came_from_inward(
        self,
        target: str,
        frame: str = "",
        loader: str = "",
        listed: Callable[[str], Awaitable[bool]] | None = None,
        url: str = "",
    ) -> Source:
        """Judge the current frame and its readable documents against their recorded sources.
        *url* is the address the caller judged: a document at another origin or path by now is
        unknown.
        With no such record and no *loader* to compare, the tab is open and nothing is asked."""
        await self._adoption_over(target)
        deadline = asyncio.get_running_loop().time() + ROUTE_WAIT_SECS
        while target in self.inward_documents or loader:
            try:
                # A busy page may take this long for one look; then its source is unknown.
                trees = await asyncio.wait_for(self._shown_trees(target, frame), SEND_TIMEOUT_SECS)
                picked = self._counted_frames(trees, frame, loader)
                if not picked or (url and _page_of(picked[0].get("url")) != _page_of(url)):
                    return Source.UNKNOWN
                root, counted = picked
                blank = root.get("url") in _BLANK
                origin: str | None = None
                asked = waiting = False
                verdict = Source.OPEN
                for at in counted:
                    source = await self._document_source(target, at, deadline, listed)
                    if source is None:
                        waiting = True
                        continue
                    if source == Source.OPEN:
                        continue
                    if blank and at is not root:
                        if not asked:
                            origin = await self._effective_origin(target, str(root["id"]))
                            asked = True
                        if origin is None:
                            verdict = Source.UNKNOWN
                            continue
                        if origin == "null" or origin != at.get("securityOrigin"):
                            continue
                    if source == Source.INWARD:
                        return source
                    verdict = source
                if not waiting:
                    return verdict
            except (CdpError, RelayClosed, asyncio.TimeoutError):
                return Source.UNKNOWN if target in self.inward_documents or loader else Source.OPEN
            await asyncio.sleep(0.02)
        return Source.OPEN

    def adopted_sessions(self) -> dict[str, str]:
        """Agent tab -> the relay's own session on it."""
        return dict(self._adopted)

    def _adopt_once(self, target_id: str) -> asyncio.Task[None]:
        task = self._adopting.get(target_id)
        if task is None:
            task = asyncio.create_task(self._adopt(target_id))
            self._adopting[target_id] = task
        return task

    async def media_playing(self, target_id: str) -> bool:
        """Whether an agent tab plays media a person can hear: a fixed read, no input.

        Media muted, at volume 0, paused or ended does not count.
        """
        return await self._in_any_document(target_id, _MEDIA_PLAYING_JS)

    async def holds_unsent(self, target_id: str) -> bool:
        """Whether an agent tab shows something that was put in and not sent: a fixed read.

        Text, a choice, a chosen file. A form that was sent loads another page, or empties the
        field. What a page does not show (text drawn on a canvas) is not seen.
        """
        return await self._in_any_document(target_id, _UNSENT_JS)

    async def _in_any_document(self, target_id: str, function: str) -> bool:
        """Whether *function* answers yes for any document of an agent tab, those of other
        sites' frames and closed shadow roots included. ``False`` for a tab outside the ledger.

        On a session of its own, so the tab the chat's worker holds is not moved. Where no
        document says yes and one gives no answer, it raises.
        """
        if target_id not in self._agent_targets:
            return False
        return await self._documents_say(await self.attach(target_id, _unheard), function)

    async def _documents_say(self, sid: str, function: str) -> bool:
        """:meth:`_in_any_document` for the process on *sid*, a session this lets go, and for
        each frame below it that has a process of its own."""
        from kiro_crew.browser_harness import dom_census  # deferred: keeps list-time imports small

        roots: list[Any] = []
        frames: list[str] = []
        tops: set[int] = set()  # a document's own element names its own frame, not one in it
        silent = False
        try:
            # The browser's own tree: no script can enter a closed root or another site's frame.
            tree = await self.send("DOM.getDocument", {"depth": -1, "pierce": True}, sid)
            for node, _closed in dom_census.walk(tree.get("root")):
                if node.get("nodeType") == 9 or node.get("shadowRootType") == "closed":
                    roots.append(node.get("backendNodeId"))
                    if node.get("nodeType") == 9:
                        tops.update(map(id, node.get("children") or ()))
                elif (
                    node.get("frameId")
                    and node.get("contentDocument") is None
                    and id(node) not in tops
                ):
                    frames.append(str(node["frameId"]))
            for root in roots:
                at = await self.send("DOM.resolveNode", {"backendNodeId": root}, sid, quiet=True)
                held = (at.get("object") or {}).get("objectId")
                if held is None:
                    silent = True
                    continue
                call = {"objectId": held, "functionDeclaration": function, "returnByValue": True}
                said = await self.send("Runtime.callFunctionOn", call, sid, quiet=True)
                value = (said.get("result") or {}).get("value")
                if value is True:
                    return True
                silent = silent or value is not False
        finally:
            self._spawn_callback(self.detach(sid), "cdp-detach")

        async def inside(frame: str) -> bool:
            return await self._documents_say(await self.attach(frame, _unheard), function)

        answers = await asyncio.gather(*(inside(f) for f in frames), return_exceptions=True)
        if True in answers:
            return True
        # One that gives no answer says neither yes nor no.
        if silent or any(isinstance(answer, BaseException) for answer in answers):
            raise CdpError("Runtime.callFunctionOn", {"message": "a document gave no answer"})
        return False

    async def emulate(self, target_id: str, method: str, params: dict[str, Any]) -> None:
        """Send one :data:`EMULATE_METHODS` command on the relay's own session of an agent tab.

        Chrome keeps an Emulation override per session and a reset from another
        session leaves it, so every set and reset of a tab goes on this one session,
        which lives as long as the tab. A tab outside the ledger (one the person
        opened) is refused.
        """
        if method not in EMULATE_METHODS:
            raise ValueError(f"relay: {method} is not an emulation command")
        if target_id not in self._agent_targets:
            raise CdpError(method, {"message": "not a tab the agent opened"})
        adopting = self._adopt_once(target_id)
        # Not ``shield``: a close cancels the adoption, and that is a closed relay.
        await asyncio.wait([adopting])
        if adopting.cancelled():
            raise RelayClosed("relay closed")
        adopting.result()
        sid = self._adopted.get(target_id)
        if sid is None:
            raise CdpError(method, {"message": "the relay holds no session on that tab"})
        await self.send(method, params, sid)

    # ── the daemon side ──

    async def _serve_version(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            raise web.HTTPNotFound()
        return web.json_response(
            {
                "Browser": _VERSION_BROWSER,
                "Protocol-Version": _VERSION_PROTOCOL,
                "webSocketDebuggerUrl": self.ws_url,
            }
        )

    async def _serve_client(self, request: web.Request) -> web.StreamResponse:
        # ``autoping=True`` so aiohttp answers the daemon's websocket keepalive
        # pings with pongs itself (the daemon's ``cdp_use`` client drops the
        # connection on an unanswered ping); with ``autoping=False`` aiohttp hands
        # the ping to this read loop, which forwards only TEXT. ``heartbeat`` stays
        # unset: the relay sends no pings of its own.
        if not self._authorized(request):
            raise web.HTTPNotFound()
        ws = web.WebSocketResponse(max_msg_size=_UNLIMITED_MESSAGE, autoping=True)
        await ws.prepare(request)
        self._clients.add(ws)
        # ``receive()`` rather than ``async for``: the iterator ends on the client's
        # close frame without returning it, and the reason is only on that frame.
        code: int | None = None
        reason = ""
        try:
            while True:
                try:
                    msg = await ws.receive()
                except ConnectionError:
                    # The pong to a ping read after the client hung up; its close
                    # frame, when it sent one, is the next message.
                    continue
                if msg.type is aiohttp.WSMsgType.TEXT:
                    await self._forward_client_message(ws, msg.data)
                elif msg.type is aiohttp.WSMsgType.CLOSE:
                    code, reason = msg.data, str(msg.extra or "")
                    break
                elif msg.type in _CLIENT_GONE:
                    break
        finally:
            self._clients.discard(ws)
            self._routes = {gid: r for gid, r in self._routes.items() if r[0] is not ws}
            if not self._clients and not self._closed and self.on_clients_gone is not None:
                self._spawn_callback(self.on_clients_gone(code, reason), "relay-clients-gone")
        return ws

    async def _forward_client_message(self, ws: web.WebSocketResponse, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        if msg.get("method") == "Target.setDiscoverTargets":
            self._client_discovers = bool((msg.get("params") or {}).get("discover"))
        params = msg.get("params")
        call = params.pop("kcCall", None) if isinstance(params, dict) else None
        if "id" in msg:
            if msg.get("method") == "Target.createTarget":
                # Only the gateway opens an agent tab (:meth:`open_agent_tab`), in the
                # context and window of the chat that asked. A create the daemon sends
                # (a fresh owner's blank tab, a raw ``cdp``) cannot say which chat it
                # is for, so it would land in a context no chat asked for.
                await _reply_error(ws, msg["id"], CREATE_REFUSED_TEXT)
                return
            gid = next(self._down_ids)
            self._routes[gid] = (ws, msg["id"])
            if isinstance(call, int):
                self._attached_for[gid] = call
            msg["id"] = gid
            raw = json.dumps(msg)
        if self._up is None or self._closed:
            return
        try:
            await self._send_upstream(raw)
        except RelayClosed:
            # The browser hung up mid-send or the relay is closing; either way the reader
            # or close() closes every client.
            return
        self.forwarded_up += 1

    # ── the browser side ──

    async def _send_upstream(self, raw: str) -> None:
        if self._up is None or self._up_lock is None:
            raise RelayClosed("relay is not connected")
        async with self._up_lock:
            if self._closed or self._up is None:
                # A send queued on the lock can outlast the relay: close() marks it closed,
                # fails the waiting replies and only later clears the upstream, all without
                # the lock. A send that went out now would run in a browser its caller was
                # told never got it.
                raise RelayClosed("relay is not connected")
            try:
                await self._up.send(raw)
            except OSError as exc:
                # A browser that hung up mid-send, before the reader saw it go.
                raise RelayClosed("browser connection closed") from exc

    async def _read_upstream(self) -> None:
        assert self._up is not None
        try:
            async for raw in self._up.messages():
                await self._dispatch_upstream(raw)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the connection is reported, not re-raised
            logger.debug("relay: upstream reader ended", exc_info=True)
        finally:
            if not self._closed:
                self._closed = True
                self._fail_pending(RelayClosed("browser connection closed"))
                for ws in list(self._clients):
                    await _close_quietly(ws)
                if self.on_upstream_closed is not None:
                    try:
                        await self.on_upstream_closed()
                    except Exception:  # noqa: BLE001 - a listener must not kill the reader
                        logger.debug("relay: on_upstream_closed failed", exc_info=True)

    def _spawn_callback(self, coro: Coroutine[Any, Any, None], name: str) -> None:
        """Run *coro* off the reader task, held in ``_callbacks`` until it ends."""
        task = asyncio.create_task(coro, name=name)
        self._callbacks.add(task)
        task.add_done_callback(self._callback_done)

    def _callback_done(self, task: asyncio.Task[None]) -> None:
        self._callbacks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if isinstance(exc, RelayClosed):
            logger.debug("relay: %s ended with the relay closed", task.get_name())
        elif exc is not None:
            logger.warning("relay: %s failed", task.get_name(), exc_info=exc)

    async def _dispatch_upstream(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        mid = msg.get("id")
        if isinstance(mid, int) and mid >= RELAY_ID_BASE:
            fut = self._pending.get(mid)
            late = self._late.pop(mid, None)
            if fut is not None and not fut.done():
                fut.set_result(msg)
            elif late is not None:
                # Its wait timed out (the request gone, or its future cancelled): the
                # late handler takes the reply, once.
                late(msg)
            return
        sid = msg.get("sessionId")
        if isinstance(sid, str) and sid in self._own_sessions:
            if "method" in msg:
                self._track_child(sid, msg)
                self._spawn_callback(self._own_sessions[sid](msg), "cdp-relay-session-event")
            return
        if isinstance(mid, int):
            await self._route_reply(mid, msg)
            return
        if self._closing:
            params = msg.get("params") or {}
            if sid in self._closing or params.get("sessionId") in self._closing:
                closed = params.get("sessionId") or sid
                if msg.get("method") == "Target.detachedFromTarget" and isinstance(closed, str):
                    self._closing.discard(closed)
                return
        if not sid and msg.get("method") == "Fetch.requestPaused" and self.on_browser_paused:
            self._spawn_callback(self.on_browser_paused(msg), "cdp-relay-browser-paused")
            return
        if msg.get("method") == "Target.detachedFromTarget":
            self._attached_for.pop(str((msg.get("params") or {}).get("sessionId")), None)
        await self._observe_event(msg)
        if msg.get("method") in _DISCOVERY_EVENTS and not sid and not self._client_discovers:
            return
        for ws in list(self._clients):
            try:
                await ws.send_str(raw)
            except Exception:  # noqa: BLE001 - a gone client is dropped on its own loop
                pass
        self.forwarded_down += 1

    def end_call(self, call: int) -> None:
        """Detach what the helper call *call* attached, now or by a reply still on its way:
        its worker was stopped before it could."""
        self._ended_calls.add(call)
        for sid in [k for k, c in self._attached_for.items() if c == call and isinstance(k, str)]:
            del self._attached_for[sid]
            self._spawn_callback(self.detach(sid), "relay-ended-call")

    async def _route_reply(self, gid: int, msg: dict[str, Any]) -> None:
        call, sid = self._attached_for.pop(gid, None), (msg.get("result") or {}).get("sessionId")
        if call is not None and isinstance(sid, str):
            self._attached_for[sid] = call
            if call in self._ended_calls:
                self.end_call(call)
        await self._deliver_reply(self._routes.pop(gid, None), msg)

    async def _deliver_reply(
        self, route: tuple[web.WebSocketResponse, Any] | None, msg: dict[str, Any]
    ) -> None:
        if route is None:
            return
        ws, original = route
        msg["id"] = original
        try:
            await ws.send_str(json.dumps(msg))
        except Exception:  # noqa: BLE001 - a gone client is dropped on its own loop
            return
        self.forwarded_down += 1

    async def _record_agent_target(self, target_id: str, context: str = "") -> None:
        if target_id not in self._agent_targets:
            self._agent_targets.append(target_id)
        if context:
            self._target_contexts[target_id] = context
        self._adopt_once(target_id)
        if self.on_target_created is not None:
            try:
                await self.on_target_created(target_id)
            except Exception:  # noqa: BLE001 - a listener must not stall the reply
                logger.debug("relay: on_target_created failed", exc_info=True)

    async def _observe_event(self, msg: dict[str, Any]) -> None:
        """Keep the ledger honest: drop a tab the browser reports gone, add a popup."""
        method = msg.get("method")
        params = msg.get("params") or {}
        if method == "Target.targetDestroyed":
            tid = params.get("targetId")
            if isinstance(tid, str):
                self.forget_target(tid)
            return
        if method == "Target.detachedFromTarget":
            # The browser detaches a relay-owned session when its tab closes; the
            # session's callback and its children leave the table with it.
            sid = params.get("sessionId")
            if isinstance(sid, str) and sid in self._own_sessions:
                self._own_sessions.pop(sid, None)
                self._drop_children(sid)
            return
        if method in ("Target.targetCreated", "Target.targetInfoChanged"):
            await self._observe_popup(params.get("targetInfo") or {})
        elif str(method).startswith("Page."):
            self._observe_page(str(method), params)

    def _observe_page(self, method: str, params: dict[str, Any]) -> None:
        """Drop an agent tab's note (:meth:`note_input`) once the tab shows another page.

        Told by the sessions the workers hold. A tab's main frame has the tab's own id. A page
        loaded again, by a script at the same address too, keeps the note, and one gone back or
        forward to gets one: the browser puts back what was typed there. So does a page nobody
        saw come.
        """
        frame = params.get("frame") or {"id": params.get("frameId"), **params}
        tab = frame.get("id")
        if tab not in self._agent_targets:
            return
        loader, url = str(frame.get("loaderId")), hash(str(frame.get("url")).partition("#")[0])
        if method == "Page.frameStartedNavigating":
            self._coming[tab] = loader, str(params.get("navigationType"))
        elif method == "Page.navigatedWithinDocument":
            self._address[tab] = url
        elif method == "Page.frameNavigated":
            came, kind = self._coming.pop(tab, ("", ""))
            before, self._address[tab] = self._address.get(tab, url), url
            if kind.startswith(("history", "restore")):
                self._noted.setdefault(tab, False)
            elif came == loader and kind == "differentDocument" and before != url:
                self._noted.pop(tab, None)

    async def _observe_popup(self, info: dict[str, Any]) -> None:
        """Ledger a page an agent tab opened; the person's own popups stay out."""
        tid, opener = info.get("targetId"), info.get("openerId")
        if info.get("type") != "page" or not isinstance(tid, str) or not tid:
            return
        if not isinstance(opener, str) or opener not in self._agent_targets:
            return
        if tid in self._agent_targets:
            return
        if len(self._openers) >= _OPENER_CAP:
            self._openers.pop(next(iter(self._openers)))
        self._openers[tid] = opener
        self._documents_lost.add(tid)
        self.inward_documents.setdefault(tid, {})
        # A page's window.open stays in its opener's browser context (per-chat isolation).
        await self._record_agent_target(tid, self._target_contexts.get(opener, ""))

    def _fail_pending(self, exc: Exception) -> None:
        self._late.clear()
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()


#: The CDP error a daemon client's ``Target.createTarget`` is answered with.
CREATE_REFUSED_TEXT = "tabs are opened by the gateway, in the window of the chat that asks"


async def _reply_error(ws: web.WebSocketResponse, request_id: Any, message: str) -> None:
    """Answer one daemon request with a CDP error, sending nothing upstream."""
    with contextlib.suppress(Exception):  # a gone client is dropped on its own loop
        await ws.send_str(
            json.dumps({"id": request_id, "error": {"code": -32000, "message": message}})
        )


async def _connect_ws(
    upstream_ws_url: str, check: Callable[[Any], str] | None = None
) -> _WsUpstream:
    # No total or connect timeout: the Allow sheet has none either.
    timeout = aiohttp.ClientTimeout(total=None, connect=None, sock_connect=None)
    session = aiohttp.ClientSession(timeout=timeout)
    try:
        ws = await session.ws_connect(
            upstream_ws_url,
            max_msg_size=_UNLIMITED_MESSAGE,
            autoping=False,
            heartbeat=None,
        )
        # This connection's own holder: the port can have changed hands since it was looked at.
        why = await asyncio.to_thread(check, ws.get_extra_info("socket")) if check else ""
        if why:
            raise UpstreamRefused(f"the browser's debugging port was not attached: {why}")
    except BaseException:
        await session.close()
        raise
    return _WsUpstream(ws, session)


async def request_browser_close(upstream_ws_url: str) -> None:
    """Ask the browser behind *upstream_ws_url* to close, over a connection of its own.

    The relay's own link may already be closed or reserved for the daemon, so the
    request does not borrow it. The reply is not awaited: the browser exits.
    """
    upstream = await _connect_ws(upstream_ws_url)
    try:
        await upstream.send(json.dumps({"id": 1, "method": "Browser.close"}))
    finally:
        await upstream.close()


async def request_chromium_close(upstream_ws_url: str, sent: asyncio.Event | None = None) -> bool:
    """:func:`request_browser_close`, sent only to an endpoint that answers as Chromium.

    ``Browser.getVersion`` goes first, and ``Browser.close`` follows only when its
    reply carries the request's id and a ``Chrome/`` product. ``False`` means nothing
    was asked to close. A reply that is not JSON raises, as a refused handshake does.
    *sent* is set once ``Browser.close`` went out, before the close handshake.
    """
    upstream = await _connect_ws(upstream_ws_url)
    try:
        await upstream.send(json.dumps({"id": 1, "method": "Browser.getVersion"}))
        async for raw in upstream.messages():
            reply = json.loads(raw)
            if isinstance(reply, dict) and reply.get("id") == 1:
                result = reply.get("result")
                product = result.get("product") if isinstance(result, dict) else None
                if not (isinstance(product, str) and "Chrome/" in product):
                    return False
                await upstream.send(json.dumps({"id": 2, "method": "Browser.close"}))
                if sent is not None:
                    sent.set()
                return True
        return False
    finally:
        await upstream.close()


async def _close_quietly(ws: web.WebSocketResponse | aiohttp.ClientWebSocketResponse) -> None:
    try:
        await asyncio.wait_for(ws.close(), _CLOSE_TIMEOUT_SECS)
    except Exception:  # noqa: BLE001 - teardown of a connection already failing
        pass


def _site_port(site: web.TCPSite) -> int:
    server: Any = site._server  # aiohttp exposes the bound sockets only here
    assert server is not None and server.sockets
    return int(server.sockets[0].getsockname()[1])
