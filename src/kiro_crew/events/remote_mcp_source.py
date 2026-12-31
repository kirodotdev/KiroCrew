"""A remote (Streamable HTTP) MCP server's events (SEP-3415) as rows of the MCP source.

:class:`~kiro_crew.events.mcp_source.McpSource` drives a local server's events through
its ``Holders`` / ``Holder`` surface (``event_holder.EventHolders``). This module gives
it the same surface for a remote (``url``) server, so ``subscribe``, ``list`` and
``cancel`` take a remote server as they take a local one, and each occurrence is one
inbox event with its data, framed as untrusted by the source's own wake text.

The connection is Kiro Crew's own, never the harness's: each (session, server) holder
is one :class:`~kiro_crew.mcp_gateway.resource_holder_http.RemoteResourceHolder` on the
shared link of its (url, sign-in), admitted and signed in as a ``resource_subscribe``
of that server is (``resource_remote_admission``). One ``events/stream`` serves every
holder on a key (``mcp-event:`` URI), the old resource path's included.

Received means stored (``rfc-mcp-events.md`` §12): the link hands each event and the
cursor after it to :meth:`RemoteEventHolder.on_event`, which stores both with the row's
seen ids in one write (:meth:`McpSource.on_page`) before the link moves its position. A
row's cursor lives in its row; a restart seeds the link from it
(:meth:`EventStreams.adopt_rows`). A paused, ended or missing row never fails the
shared stream; only a store fault does, and the resend is dropped by each row that
stored it.

The chat inbox file is readable inside the sandbox, so a remote row's wake text never goes
there: its sender keeps it hidden until the chat took it, and the inbox gets a fixed line
and a reference (:mod:`kiro_crew.events.remote_held_texts`,
:mod:`kiro_crew.channel_host.held_text`).

A row's outbox and its held texts hold at most :data:`OUTBOX_MAX` entries: past that an
event is dropped for that row alone and is lost for it, its cursor still moves past it,
and the row and its next wake say so. The other rows on the key are not touched.

Arguments are checked against the event's ``inputSchema`` before any stream opens.
shortcut: ``pattern`` and ``patternProperties`` are not checked here, because a
server's regular expression would run in this process; the server checks them. Check
them once a bounded regex engine is a dependency.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from kiro_crew.events.api import Refused
from kiro_crew.mcp_gateway.event_holder import (
    AGAIN,
    ENDING,
    FIND_PAGES_MAX,
    LIST_PAGES_MAX,
    REFUSED,
    STOP,
    HolderSpecStore,
    NotAttached,
    event_key,
    valid_cursor,
)
from kiro_crew.mcp_gateway.resource_events_http import event_uri
from kiro_crew.mcp_gateway.resource_holder import HolderPaused, bound_reason

logger = logging.getLogger(__name__)

#: The file beside ``events.db`` that keeps what a remote holder needs after a restart.
SPECS_FILENAME = "remote-event-holders.json"
#: One remote server's whole budget in one ``list`` call, connect and listing included.
REMOTE_LIST_SECS = 3.0
#: A listing waited at most this long is a ``list`` call's (``McpSource.LIST_WAIT_SECS``).
LISTING_WAIT_SECS = 10.0
#: How long a server's ``events/list`` answer is reused.
LIST_CACHE_SECS = 60.0
#: How long a holder a ``list`` call started stays up with no row, for the next call.
LIST_LINGER_SECS = 60.0
#: Entries one remote row's outbox may hold before an event is dropped for it.
OUTBOX_MAX = 50
#: The longest wait before a paused holder connects again, doubling from the first.
REVIVE_FIRST_SECS = 30.0
REVIVE_MAX_SECS = 300.0
#: The longest refusal reason kept (``McpSource.REASON_MAX_CHARS``).
REASON_MAX_CHARS = 300
#: The most schema bytes checked here; a larger schema is left to the server.
SCHEMA_CHECK_MAX_CHARS = 16 * 1024
#: How long the names of a session's remote servers are reused.
NAMES_SECS = 30.0
#: What a refusal says while remote events are off.
REMOTE_OFF = (
    "{server!r} is a remote MCP server; turn on mcp_gateway.resource_subscriptions.enabled "
    "and mcp_gateway.resource_subscriptions.remote_enabled in Settings to subscribe to its "
    "events"
)


def _cut(text: object, limit: int = REASON_MAX_CHARS) -> str:
    value = str(text)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _without_patterns(schema: Any) -> Any:
    """*schema* with every ``pattern`` and ``patternProperties`` left out (and the
    ``additionalProperties`` beside a ``patternProperties``, which reads its regexes)."""
    if isinstance(schema, list):
        return [_without_patterns(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in ("pattern", "patternProperties"):
            continue
        if key == "additionalProperties" and "patternProperties" in schema:
            continue
        out[key] = _without_patterns(value)
    return out


def argument_problem(schema: Any, arguments: dict[str, Any]) -> str:
    """Why *arguments* do not match the event's *schema*, ``""`` when they do or when the
    schema cannot be checked here (not an object, too large, or itself invalid)."""
    import json

    from jsonschema import exceptions, validators

    if not isinstance(schema, dict):
        return ""
    try:
        if len(json.dumps(schema)) > SCHEMA_CHECK_MAX_CHARS:
            return ""
    except (TypeError, ValueError):
        return ""
    checked = _without_patterns(schema)
    try:
        cls = validators.validator_for(checked)
        cls.check_schema(checked)
        error = exceptions.best_match(cls(checked).iter_errors(arguments))
    except Exception:  # noqa: BLE001 - a schema this cannot read is the server's to check
        return ""
    if error is None:
        return ""
    # Named by the argument's path and the rule's keyword only: the message would quote the
    # server's schema, which is outside text, into the row.
    where = "/".join(str(p) for p in error.absolute_path) or "(the arguments)"
    return _cut(
        f"arguments do not match the event's inputSchema at {where}: "
        f"they fail its {error.validator!s} rule"
    )


@dataclass
class _Row:
    name: str
    arguments: dict[str, Any]
    uri: str
    cursor: Optional[str]
    opened: bool
    first: asyncio.Event = field(default_factory=asyncio.Event)
    task: Optional["asyncio.Task[None]"] = None
    dropped: int = 0


@dataclass
class _Admitted:
    """What one (session, server) holder connects with."""

    url: str
    sign_in: str
    agent: str
    work_dir: str
    backend: str
    entry: Any = None


class RemoteEventHolder:
    """One session's event rows on one remote server, on that server's shared link."""

    def __init__(self, owner: "RemoteEventHolders", session_key: str, server: str) -> None:
        self._owner = owner
        self.session_key = session_key
        self.server = server
        self._source = owner._source
        self._rows: dict[str, _Row] = {}
        self._res: Any = None
        self.admitted: Optional[_Admitted] = None
        #: The last ``events/list`` answer: (when, entries, whole).
        self._listed: Optional[tuple[float, list[dict[str, Any]], bool]] = None
        self._listing: Optional["asyncio.Task[tuple[list[dict[str, Any]], bool]]"] = None
        #: Each budgeted call's deadline, by its task.
        self._deadlines: dict[Any, float] = {}
        self._reviving: Optional["asyncio.Task[None]"] = None
        #: The admission and start of its link member (:meth:`_opened`).
        self._opening: Optional["asyncio.Task[None]"] = None
        self._tasks: set["asyncio.Task[Any]"] = set()
        self._closed = False

    # -- life -------------------------------------------------------------

    @property
    def rows(self) -> list[str]:
        return list(self._rows)

    async def _opened(self) -> None:
        """Admit and open this holder, once; a failed try is made again by the next
        caller. Run apart from its callers, so a ``list`` call's short wait never
        cancels a sign-in a later call needs."""
        task = self._opening
        if task is None or (task.done() and (task.cancelled() or task.exception() is not None)):
            task = self._opening = asyncio.ensure_future(self._admit_and_open())
        await asyncio.shield(task)

    async def _admit_and_open(self) -> None:
        await self.open(await self._owner._admit(self.session_key, self.server))

    async def open(self, admitted: _Admitted) -> None:
        """Start this holder's member of the link for *admitted*."""
        from kiro_crew.mcp_gateway.resource_holder_http import RemoteResourceHolder, RemoteTarget

        self.admitted = admitted
        tokens, connector, ping, reconnect = self._owner._link_parts(
            self.session_key, self.server, admitted
        )
        self._res = RemoteResourceHolder(
            RemoteTarget(session_key=self.session_key, server=self.server, url=admitted.url),
            self,
            sign_in=admitted.sign_in,
            tokens=tokens,
            connector=connector,
            awaiting_subscribe=True,
            ping_interval_secs=ping,
            reconnect_delay_secs=reconnect,
        )
        self._res.start()

    async def close(self) -> None:
        self._closed = True
        tasks = [
            t for t in (*self._tasks, self._reviving, self._listing, self._opening) if t is not None
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        res, self._res = self._res, None
        if res is not None:
            await res.close()

    def _spawn(self, coro: Awaitable[Any], name: str) -> "asyncio.Task[Any]":
        task = asyncio.ensure_future(coro)
        task.set_name(name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _link(self) -> Any:
        return getattr(self._res, "_link", None)

    # -- what McpSource asks (``Holder``) --------------------------------------

    def _budget(self, timeout: float) -> float:
        """*timeout*, or the remote budget for a ``list`` call's wait."""
        if timeout > LISTING_WAIT_SECS:
            return timeout
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        # Set anew at each call's wait; its listing (the same task) reads and ends it.
        if task is not None and task not in self._deadlines:
            task.add_done_callback(lambda t: self._deadlines.pop(t, None))
        self._deadlines[task] = loop.time() + REMOTE_LIST_SECS
        return REMOTE_LIST_SECS

    async def wait_live(self, timeout: float) -> None:
        """Return once live; the admission's refusal, or :class:`HolderPaused` with the
        reason when not in time. A ``list`` call's wait is the remote budget, and
        what it started goes on for the next call."""
        loop = asyncio.get_running_loop()
        until = loop.time() + self._budget(timeout)
        if self._fresh_listing() is not None and self._res is not None:
            return  # a listing answered from what was read moments ago needs no link
        try:
            await asyncio.wait_for(self._opened(), max(until - loop.time(), 0.0))
        except asyncio.TimeoutError:
            raise HolderPaused(
                f"{self.server!r} is still connecting; list again in a few seconds"
            ) from None
        if self._res is None:
            raise HolderPaused("the remote holder is not running")
        await self._res.wait_ready(max(until - loop.time(), 0.0))

    def _fresh_listing(self) -> Optional[tuple[list[dict[str, Any]], bool]]:
        listed = self._listed
        if listed is not None and time.monotonic() - listed[0] < LIST_CACHE_SECS:
            return listed[1], listed[2]
        return None

    async def list_events(
        self,
        *,
        find: Optional[str] = None,
        before_page: Optional[Callable[[], Awaitable[None]]] = None,
        until: Optional[Callable[[list[dict[str, Any]]], bool]] = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        """The server's ``events/list``, read whole (up to a page bound) once and reused
        for :data:`LIST_CACHE_SECS`. A budgeted call that runs out says so; its read goes
        on and fills the answer for the next call."""
        fresh = self._fresh_listing()
        if fresh is not None and (find is None or fresh[1] or _names(fresh[0], find)):
            return fresh
        if self._listing is None or self._listing.done():
            pages = FIND_PAGES_MAX if (find is not None or until is not None) else LIST_PAGES_MAX
            self._listing = asyncio.ensure_future(self._read_listing(pages, before_page))
        task = asyncio.current_task()
        deadline = self._deadlines.pop(task, None)
        try:
            if deadline is None:
                return await asyncio.shield(self._listing)
            left = deadline - asyncio.get_running_loop().time()
            return await asyncio.wait_for(asyncio.shield(self._listing), max(left, 0.0))
        except asyncio.TimeoutError:
            raise HolderPaused(
                f"{self.server!r} did not list its events within {REMOTE_LIST_SECS:g} s; "
                "list again shortly"
            ) from None

    async def _read_listing(
        self, pages: int, before_page: Optional[Callable[[], Awaitable[None]]]
    ) -> tuple[list[dict[str, Any]], bool]:
        link = self._link()
        if link is None or not link.is_live:
            raise HolderPaused("the remote holder has no live session")
        found: list[dict[str, Any]] = []
        cursor: Optional[str] = None
        for page in range(pages):
            if page and before_page is not None:
                await before_page()
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            try:
                reply = await link._request_fresh_on_401("events/list", params)
            except HolderPaused:
                raise
            except Exception as exc:  # noqa: BLE001 - said as the server's trouble
                raise HolderPaused(
                    bound_reason(f"events/list failed: {type(exc).__name__}")
                ) from None
            if "error" in reply:
                raise HolderPaused(bound_reason(f"{self.server!r} refused events/list"))
            result = reply.get("result")
            listed = result.get("events") if isinstance(result, dict) else None
            found.extend(e for e in listed or [] if isinstance(e, dict))
            cursor = result.get("nextCursor") if isinstance(result, dict) else None
            if not valid_cursor(cursor):
                self._listed = (time.monotonic(), found, True)
                return found, True
        self._listed = (time.monotonic(), found, False)
        return found, False

    def add(
        self,
        row_id: str,
        name: str,
        arguments: dict[str, Any],
        cursor: Optional[str],
        *,
        push: Optional[bool] = None,
        opened: bool = False,
    ) -> asyncio.Event:
        """Hold *name* with *arguments* for *row_id* from its stored *cursor*; the answer is
        set once the row stored the stream's first position (or its refusal)."""
        kept = self._rows.get(row_id)
        if kept is not None and (kept.name, kept.arguments) == (name, dict(arguments)):
            return kept.first
        if kept is not None:
            self.remove(row_id)
        row = _Row(name, dict(arguments), event_uri(name, arguments), cursor, opened)
        self._rows[row_id] = row
        row.task = self._spawn(self._start_row(row_id, row), f"mcp-remote-row-{row_id}")
        return row.first

    def remove(self, row_id: str) -> None:
        row = self._rows.pop(row_id, None)
        if row is None:
            return
        if row.task is not None and row.task is not asyncio.current_task():
            row.task.cancel()
        row.first.set()
        if self._res is not None and not any(r.uri == row.uri for r in self._rows.values()):
            self._spawn(self._res.unsubscribe(row.uri), "mcp-remote-row-unsubscribe")

    def _rows_on(self, uri: str) -> list[str]:
        return [row_id for row_id, row in self._rows.items() if row.uri == uri]

    async def _start_row(self, row_id: str, row: _Row) -> None:
        """Check the row's arguments, then subscribe its key on the link and store its
        first position. A refusal ends the row with the reason; trouble is retried."""
        delay = REVIVE_FIRST_SECS
        while self._rows.get(row_id) is row and not self._closed:
            try:
                if await self._start_once(row_id, row):
                    return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - this row only, tried again
                await self._source.on_trouble([row_id], _cut(bound_reason(str(exc) or repr(exc))))
            await asyncio.sleep(delay)
            delay = min(delay * 2, REVIVE_MAX_SECS)

    async def _start_once(self, row_id: str, row: _Row) -> bool:
        await self._opened()
        if self._res is None:
            return False
        await self._res.wait_ready(LISTING_WAIT_SECS * 3)
        if not await self._source.may_stream(row_id):
            return self._rows.get(row_id) is not row  # stopped by the policy: done
        listed, _whole = await self.list_events(find=row.name)
        entry = next((e for e in listed if e.get("name") == row.name), None)
        problem = (
            argument_problem(entry.get("inputSchema"), row.arguments)
            if isinstance(entry, dict)
            else ""
        )
        if isinstance(entry, dict) and "push" not in (entry.get("delivery") or []):
            problem = (
                f"unsupported_delivery: {row.name!r} on {self.server!r} offers no push "
                "stream, and a remote server's events are read by push only"
            )
        if problem:
            # A row that ran before (the server's schema changed since) ends; a new
            # one is refused, which is its subscribe's answer.
            await self._refuse(row_id, problem, ENDING if row.opened else REFUSED)
            return True
        link = self._link()
        skipped = False
        if link is not None and (row.cursor is not None or row.opened):
            # A row that read before resumes from its own position; a new one starts
            # from now, with nothing owed (seeding it would read as a blind reopen).
            skipped = link._events.adopt_rows(row.uri, row.cursor) and row.opened
        reply = await self._res.subscribe(row.uri)
        if "error" in reply:
            # Its code only: the server's message is outside text, kept out of the row.
            error = reply.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            said = (
                f" (error {code})" if isinstance(code, int) and not isinstance(code, bool) else ""
            )
            reason = f"{self.server!r} refused the subscription{said}"
            await self._refuse(row_id, reason, REFUSED)
            return True
        link = self._link()
        state = link._events.state.get(row.uri) if link is not None else None
        cursor = state.cursor if state is not None else None
        answer = await self._source.on_page(row_id, [], cursor, skipped)
        if answer == STOP:
            self.remove(row_id)
            return True
        if answer == AGAIN:
            return False
        row.first.set()
        return True

    async def _refuse(self, row_id: str, reason: str, kind: str) -> None:
        ended = await self._source.on_error(row_id, reason, kind)
        row = self._rows.get(row_id)
        if row is not None:
            row.first.set()
        if ended:
            self.remove(row_id)

    # -- what the link hands over (``HolderListener`` plus ``on_event``) ---------

    async def on_event(self, uri: str, event: dict[str, Any], cursor: Optional[str]) -> bool:
        """Store *event* and *cursor* in each row on *uri*; whether no store fault kept
        any of them from it. A row that is gone, ended, stopped by the policy or full is
        handled here and never fails the shared stream."""
        event_id = event.get("eventId")
        if not isinstance(event_id, str) or not event_id:
            return True  # no id to keep it by: as the local stream, it is not taken
        taken = {**event, "eventId": event_key(event_id)}
        stored = True
        for row_id in self._rows_on(uri):
            try:
                if not await self._take_one(row_id, taken, cursor):
                    stored = False
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a store fault: the stream sends it again
                logger.warning("events: %s could not store a remote event", row_id, exc_info=True)
                stored = False
        return stored

    async def _take_one(self, row_id: str, event: dict[str, Any], cursor: Optional[str]) -> bool:
        source = self._source
        if not await source.may_stream(row_id):
            return True  # stopped or ended: nothing more for it
        owed = await asyncio.to_thread(source._events.outbox_size, row_id)
        texts = self._owner.texts
        if texts is not None:
            # A text the inbox still holds a reference to counts as well.
            owed += await asyncio.to_thread(texts.count, row_id)
        if owed >= OUTBOX_MAX:
            return await self._drop_one(row_id, cursor)
        answer = await source.on_page(row_id, [event], cursor, False)
        if answer == STOP:
            self.remove(row_id)
            return True
        return answer != AGAIN

    async def _drop_one(self, row_id: str, cursor: Optional[str]) -> bool:
        """The row's outbox is full: this event is lost for it. Its cursor moves past the
        event with the gap flag set, so its next wake says events were skipped."""
        row = self._rows.get(row_id)
        answer = await self._source.on_page(row_id, [], cursor, True)
        if answer == STOP:
            self.remove(row_id)
            return True
        if answer == AGAIN:
            return False
        if row is not None:
            row.dropped += 1
            await self._source.on_trouble(
                [row_id],
                f"{row.dropped} events were dropped: the chat has not taken the "
                f"{OUTBOX_MAX} before them yet",
            )
        return True

    async def on_event_state(self, uri: str, state: dict[str, Any]) -> bool:
        """A new position with no event (``active``, a heartbeat): stored in each row."""
        cursor = state.get("cursor") if isinstance(state, dict) else None
        stored = True
        for row_id in self._rows_on(uri):
            row = self._rows.get(row_id)
            if row is None or not row.first.is_set():
                continue  # its start stores the first position itself
            try:
                answer = await self._source.on_page(row_id, [], cursor, False)
            except Exception:  # noqa: BLE001 - kept on the next write
                logger.warning("events: %s could not store a position", row_id, exc_info=True)
                stored = False
                continue
            if answer == STOP:
                self.remove(row_id)
            elif answer == AGAIN:
                stored = False
        return stored

    def on_update(self, uri: str, text: str = "") -> None:
        # Only for an event that came before this holder's ref landed: it is not
        # stored for the row, so the row is told it may have missed one.
        self.on_gap([uri])

    def on_gap(self, uris: list[str]) -> None:
        for uri in uris:
            for row_id in self._rows_on(uri):
                self._spawn(self._gap(row_id, uri), "mcp-remote-row-gap")

    async def _gap(self, row_id: str, uri: str) -> None:
        link = self._link()
        state = link._events.state.get(uri) if link is not None else None
        cursor = state.cursor if state is not None else None
        try:
            if await self._source.on_page(row_id, [], cursor, True) == STOP:
                self.remove(row_id)
        except Exception:  # noqa: BLE001 - the next stored page carries the cursor
            logger.warning("events: %s could not store a gap", row_id, exc_info=True)

    async def on_paused(self, reason: str, uris: list[str]) -> bool:
        """The link paused this holder (signed out, its entry gone, its tools off): only
        its rows say so, and it connects again on its own."""
        await self._source.on_trouble(self.rows, _cut(reason))
        self._revive_later()
        return True

    async def on_refused(self, uri: str, reason: str) -> bool:
        """The server ended *uri*'s stream for good: its rows end with the reason."""
        for row_id in self._rows_on(uri):
            if await self._source.on_error(row_id, _cut(reason), ENDING):
                self.remove(row_id)
        return True

    def _revive_later(self) -> None:
        if self._closed or (self._reviving is not None and not self._reviving.done()):
            return
        self._reviving = asyncio.ensure_future(self._revive())

    async def _revive(self) -> None:
        """Connect again after a pause, admitted afresh; until then the rows wait."""
        delay = REVIVE_FIRST_SECS
        while not self._closed and self._rows:
            await asyncio.sleep(delay)
            delay = min(delay * 2, REVIVE_MAX_SECS)
            try:
                admitted = await self._owner._admit(self.session_key, self.server)
            except (Refused, NotAttached, HolderPaused, ConnectionError) as exc:
                reason = exc.reason if isinstance(exc, Refused) else str(exc)
                await self._source.on_trouble(self.rows, _cut(reason))
                continue
            old, self._res = self._res, None
            if old is not None:
                await old.close()
            await self.open(admitted)
            for row_id, row in list(self._rows.items()):
                if row.task is None or row.task.done():
                    row.task = self._spawn(self._start_row(row_id, row), f"mcp-remote-row-{row_id}")
            return


def _names(listed: list[dict[str, Any]], name: str) -> bool:
    return any(entry.get("name") == name for entry in listed)


class RemoteEventHolders:
    """The remote event holders of one gateway, one per (session, server), with the
    ``Holders`` surface :class:`~kiro_crew.events.mcp_source.McpSource` drives."""

    def __init__(
        self,
        source: Any,
        specs: HolderSpecStore,
        *,
        service: Callable[[], Any],
        provider_of: Callable[[str], Any],
        enabled: Callable[[], bool],
        texts: Any = None,
    ) -> None:
        self._source = source
        self._specs = specs
        #: The rows' held wake texts (``remote_held_texts.EventHeldTexts``), which the
        #: outbox cap counts too.
        self.texts = texts
        #: The running resource subscription service, whose admission and sign-in serve.
        self._service = service
        #: The live session's provider, None when its runtime is not running.
        self._provider_of = provider_of
        #: Whether remote events are on now (``remote_enabled``).
        self._enabled = enabled
        self._holders: dict[tuple[str, str], RemoteEventHolder] = {}
        self._users: dict[tuple[str, str], int] = {}
        self._lingering: dict[tuple[str, str], "asyncio.Task[None]"] = {}
        self._names: dict[str, tuple[float, frozenset[str]]] = {}
        self._lock = asyncio.Lock()

    # -- which servers are remote ---------------------------------------------

    async def names(self, session_key: str) -> frozenset[str]:
        """The remote servers of *session_key*'s live runtime (cached briefly); none while
        remote events are off or the runtime is not running."""
        if not self._enabled():
            return frozenset()
        cached = self._names.get(session_key)
        if cached is not None and time.monotonic() - cached[0] < NAMES_SECS:
            return cached[1]
        from kiro_crew.mcp_gateway.resource_holder_http import remote_names_for_provider

        provider = self._provider_of(session_key)
        if provider is None:
            return frozenset()
        names = await asyncio.to_thread(remote_names_for_provider, provider, session_key)
        self._names[session_key] = (time.monotonic(), names)
        return names

    def is_remote_row(self, row: dict[str, Any]) -> bool:
        """Whether *row* is one of these holders' (its remote spec is kept). Blocking."""
        key = (str(row.get("made_by")), str(row["source"].get("server")))
        if key in self._holders:
            return True
        return self._specs.load(key[0], key[1], _CONDITIONS) is not None

    async def holds(self, session_key: str, server: str) -> bool:
        """Whether (*session_key*, *server*) is this side's: a holder, a stored spec, or
        a remote server of the session's live runtime."""
        key = (session_key, server)
        if key in self._holders or key in self._users:
            return True
        if not self._enabled():
            return False
        if await asyncio.to_thread(self._specs.load, session_key, server, _CONDITIONS):
            return True
        return server in await self.names(session_key)

    # -- admission and the link's parts ----------------------------------------

    async def _admit(self, session_key: str, server: str) -> _Admitted:
        service = self._service()
        if service is None or not self._enabled():
            raise NotAttached(REMOTE_OFF.format(server=server))
        if self._provider_of(session_key) is not None:
            return await self._admit_live(service, session_key, server)
        return await self._admit_stored(session_key, server)

    async def _admit_live(self, service: Any, session_key: str, server: str) -> _Admitted:
        from kiro_crew.mcp_gateway.resource_remote_admission import _describe_remote_record
        from kiro_crew.mcp_gateway.resource_subscriptions import SubscribeRefused

        try:
            record = await _describe_remote_record(service, session_key, server)
        except SubscribeRefused as exc:
            raise Refused(exc.code, _cut(str(exc))) from None
        if record is None:
            raise NotAttached(f"{server!r} is not a remote server of this session")
        return _Admitted(
            record.url,
            record.sign_in,
            record.agent,
            record.work_dir,
            record.backend,
            record.admitted_entry,
        )

    async def _admit_stored(self, session_key: str, server: str) -> _Admitted:
        """After a restart, for a session whose runtime is not running: its entry read
        again from the identity it was admitted with."""
        from kiro_crew.mcp_gateway.resource_holder_http import entry_sign_in, stored_entry

        spec = await asyncio.to_thread(self._specs.load, session_key, server, _CONDITIONS)
        if spec is None:
            raise NotAttached(f"{server!r} is not a remote server of this session")
        kept = spec.register
        entry = await asyncio.to_thread(
            stored_entry,
            str(kept.get("agent") or ""),
            server,
            str(kept.get("work_dir") or ""),
            session_key,
            str(kept.get("backend") or ""),
        )
        if entry is None or entry.unsupported:
            raise Refused(
                "server_not_attached",
                f"this session no longer has the remote server {server!r}; subscribe again "
                "once it does",
            )
        if entry.tools_denied:
            raise Refused("denied", f"{server!r} has tools switched off for this session")
        return _Admitted(
            entry.url, entry_sign_in(entry), entry.agent, entry.work_dir, entry.backend, entry
        )

    def _link_parts(
        self, session_key: str, server: str, admitted: _Admitted
    ) -> tuple[Any, Any, float, float]:
        """The token reader, connector and timings of a holder, as the resource service
        builds them (``resource_remote_admission._start_remote_holder``)."""
        from kiro_crew.mcp_gateway.resource_holder import PING_INTERVAL_SECS, RECONNECT_DELAY_SECS
        from kiro_crew.mcp_gateway.resource_holder_http import (
            SessionNotLive,
            provider_token_reader,
            reader_owner,
            vetted_connector,
        )

        service = self._service()
        factory: Any = getattr(service, "_remote_tokens", None) or provider_token_reader
        remote_entry = getattr(service, "_remote_entry", None)

        async def lookup() -> Any:
            if remote_entry is None:
                raise SessionNotLive(session_key)
            return await remote_entry(session_key, server)

        if getattr(factory, "entry_aware", False):
            tokens = factory(
                admitted.url,
                lookup=lookup,
                sign_in=admitted.sign_in,
                owner=reader_owner(session_key, server),
                entry=admitted.entry,
            )
        else:
            tokens = factory(admitted.url)
        connector = getattr(service, "_remote_connector", None) or vetted_connector
        ping = float(getattr(service, "_ping_interval", PING_INTERVAL_SECS))
        reconnect = float(getattr(service, "_reconnect_delay", RECONNECT_DELAY_SECS))
        return tokens, connector, ping, reconnect

    # -- ``Holders`` -------------------------------------------------------------

    async def ensure(
        self,
        session_key: str,
        server: str,
        *,
        fresh: bool = False,
        hold: bool = False,
        check: Optional[Callable[[], Awaitable[Optional[bool]]]] = None,
    ) -> RemoteEventHolder:
        """The started holder of (*session_key*, *server*); *hold* keeps it up until
        :meth:`release`. *fresh* and *check* are the local holders' questions: here the
        admission runs each time a holder is made, and the policy before each row."""
        key = (session_key, server)
        async with self._lock:
            lingering = self._lingering.pop(key, None)
            if lingering is not None:
                lingering.cancel()
            holder = self._holders.get(key)
            if holder is None:
                # Admitted and opened by its first wait (:meth:`RemoteEventHolder.wait_live`
                # or a row's start), so a slow sign-in never holds this lock or a
                # ``list`` call past its budget.
                holder = RemoteEventHolder(self, session_key, server)
                self._holders[key] = holder
            if hold:
                self._users[key] = self._users.get(key, 0) + 1
            return holder

    async def release(
        self,
        session_key: str,
        server: str,
        *,
        held: bool = False,
        check: Optional[Callable[[], Awaitable[Optional[bool]]]] = None,
    ) -> None:
        key = (session_key, server)
        async with self._lock:
            if held and self._users.get(key):
                self._users[key] -= 1
                if not self._users[key]:
                    del self._users[key]
            holder = self._holders.get(key)
            if (holder is not None and holder.rows) or self._users.get(key):
                return
            try:
                if not await self._source.keeps(session_key, server):
                    await asyncio.to_thread(self._specs.drop, session_key, server)
            except Exception:  # noqa: BLE001 - the next start's reconcile drops it
                logger.warning("events: the remote spec of %s on %s stays", session_key, server)
            if holder is None or key in self._lingering:
                return
            # Kept a while for the next call (a list then a subscribe), then closed.
            self._lingering[key] = asyncio.ensure_future(self._close_later(key, holder))

    async def _close_later(self, key: tuple[str, str], holder: RemoteEventHolder) -> None:
        await asyncio.sleep(LIST_LINGER_SECS)
        async with self._lock:
            if self._lingering.get(key) is not asyncio.current_task():
                return
            del self._lingering[key]
            if holder.rows or self._users.get(key) or self._holders.get(key) is not holder:
                return
            del self._holders[key]
        await holder.close()

    def remove(self, row_id: str) -> None:
        for holder in self._holders.values():
            holder.remove(row_id)

    async def attached(self, session_key: str, server: str) -> bool:
        return await self.holds(session_key, server)

    async def keep(self, session_key: str, server: str) -> None:
        """Save what the holder of (*session_key*, *server*) needs after a restart."""
        from kiro_crew.mcp_gateway.resource_holder import HolderSpec

        holder = self._holders.get((session_key, server))
        admitted = holder.admitted if holder is not None else None
        if admitted is None:
            return
        spec = HolderSpec(
            session_key,
            "",
            server,
            {
                "url": admitted.url,
                "sign_in": admitted.sign_in,
                "agent": admitted.agent,
                "work_dir": admitted.work_dir,
                "backend": admitted.backend,
            },
            {},
        )
        await asyncio.to_thread(self._specs.save, spec, _CONDITIONS)

    async def reconcile(self, live: set[tuple[str, str]]) -> None:
        await asyncio.to_thread(self._specs.retain, lambda pair: pair in live)

    async def close(self) -> None:
        for task in self._lingering.values():
            task.cancel()
        self._lingering.clear()
        holders, self._holders = list(self._holders.values()), {}
        await asyncio.gather(*(h.close() for h in holders), return_exceptions=True)


#: The conditions a remote spec is saved under, apart from a local Register's.
_CONDITIONS: dict[str, Any] = {"transport": "http"}


class RoutedHolders:
    """Local servers to the gateway's ``EventHolders``, remote ones to
    :class:`RemoteEventHolders`: the one ``Holders`` the MCP source is bound to."""

    def __init__(self, local: Any, remote: RemoteEventHolders) -> None:
        self.local = local
        self.remote = remote

    def __getattr__(self, name: str) -> Any:
        # ``kick``, ``holder`` and the rest of the local holders' own surface.
        return getattr(self.local, name)

    async def _side(self, session_key: str, server: str) -> Any:
        return self.remote if await self.remote.holds(session_key, server) else self.local

    async def ensure(self, session_key: str, server: str, **kw: Any) -> Any:
        side = await self._side(session_key, server)
        return await side.ensure(session_key, server, **kw)

    async def release(self, session_key: str, server: str, **kw: Any) -> None:
        side = await self._side(session_key, server)
        await side.release(session_key, server, **kw)

    def remove(self, row_id: str) -> None:
        self.local.remove(row_id)
        self.remote.remove(row_id)

    async def attached(self, session_key: str, server: str) -> bool:
        if await self.remote.holds(session_key, server):
            return True
        return bool(await self.local.attached(session_key, server))

    async def keep(self, session_key: str, server: str) -> None:
        side = await self._side(session_key, server)
        await side.keep(session_key, server)

    async def reconcile(self, live: set[tuple[str, str]]) -> None:
        await self.local.reconcile(live)
        await self.remote.reconcile(live)

    async def close(self) -> None:
        await self.remote.close()
        await self.local.close()


def remote_specs(store_dir: Path) -> HolderSpecStore:
    """The owner-only store of remote holders' specs beside ``events.db``."""
    return HolderSpecStore(store_dir / SPECS_FILENAME)


__all__ = [
    "OUTBOX_MAX",
    "RemoteEventHolder",
    "RemoteEventHolders",
    "RoutedHolders",
    "argument_problem",
    "remote_specs",
]
