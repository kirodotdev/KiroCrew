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

An event the server offers by poll only (or with no ``delivery``, which is poll) is read
by one ``events/poll`` loop per row instead (:mod:`kiro_crew.mcp_gateway.remote_event_poll`),
from the row's own cursor; a polled row that owes :data:`OUTBOX_MAX` stops asking, and
one answer with more new events than the room left keeps what fits and drops the rest,
said on the row and as a gap in its next wake. Which one a row uses is read from the listing at each start, so a row whose
server stopped streaming goes on by poll from its cursor.

The chat inbox file is readable inside the sandbox, so a remote row's wake text never goes
there: its sender keeps it hidden until the chat took it, and the inbox gets a fixed line
and a reference (:mod:`kiro_crew.mcp_gateway.remote_held_texts`,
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
    POLL_MIN_SECS,
    REFUSED,
    STOP,
    HolderSpecStore,
    NotAttached,
    event_key,
    valid_cursor,
)
from kiro_crew.mcp_gateway.remote_held_texts import HELD_FLAG, head_event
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
#: Entries one remote row may owe, outbox and held texts: past it a streamed row drops
#: each new event; a polled row stops asking, and drops what one answer brings past it.
OUTBOX_MAX = 50
#: The longest wait before a paused holder connects again, doubling from the first.
REVIVE_FIRST_SECS = 30.0
REVIVE_MAX_SECS = 300.0
#: The longest refusal reason kept (``McpSource.REASON_MAX_CHARS``).
REASON_MAX_CHARS = 300
#: The most schema bytes checked here; a larger schema is left to the server.
SCHEMA_CHECK_MAX_CHARS = 16 * 1024
#: How long the names of a session's remote servers are reused, and for how many sessions.
NAMES_SECS = 30.0
NAMES_MAX = 256
#: What a refusal says while remote events are off.
REMOTE_OFF = (
    "{server!r} is a remote MCP server; turn on mcp_gateway.resource_subscriptions.enabled "
    "and mcp_gateway.resource_subscriptions.remote_enabled in Settings to subscribe to its "
    "events"
)


def _cut(text: object, limit: int = REASON_MAX_CHARS) -> str:
    value = str(text)
    return value if len(value) <= limit else value[: limit - 1] + "…"


#: Keywords that run a regex the server wrote. Wherever one appears, nested under any
#: keyword, a ``$ref`` or a ``dependencies``, the check is left to the server.
_REGEX_KEYS = frozenset({"pattern", "patternProperties"})


def _runs_a_regex(schema: Any) -> bool:
    """Whether *schema* holds a regex keyword anywhere. Every dict is read, schema node
    or literal alike: a literal named ``pattern`` only costs the local check."""
    stack = [schema]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if _REGEX_KEYS & node.keys():
                return True
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return False


def argument_problem(schema: Any, arguments: dict[str, Any]) -> str:
    """Why *arguments* do not match the event's *schema*, ``""`` when they do or when the
    schema cannot be checked here: not an object, too large, holding a ``pattern`` or
    ``patternProperties`` anywhere, or any keyword the in-house checker does not check
    exactly (``kiro_crew.config.schema_check``: a ``$ref`` among them, so nothing is
    ever fetched). A top-level ``required`` is checked here; a nested one is left to the
    server like the rest."""
    import json

    from kiro_crew.config import schema_check

    if not isinstance(schema, dict):
        return ""
    try:
        if len(json.dumps(schema)) > SCHEMA_CHECK_MAX_CHARS or _runs_a_regex(schema):
            return ""
        required = schema.get("required", [])
        if not isinstance(required, list) or not all(isinstance(n, str) for n in required):
            return ""
        # ``$schema`` names the dialect only: the keywords checked mean the same in each.
        checked = {k: v for k, v in schema.items() if k not in ("required", "$schema")}
        schema_check.check_schema(checked)  # ValueError: a keyword it does not check
        if any(name not in arguments for name in required):
            where, rule = "(the arguments)", "required"
        else:
            error = next(schema_check.SchemaChecker(checked).iter_errors(arguments), None)
            if error is None:
                return ""
            where = "/".join(str(p) for p in error.absolute_path) or "(the arguments)"
            rule = str(error.validator)
    except Exception:  # noqa: BLE001 - a schema this cannot check is the server's to check
        return ""
    # Named by the argument's path and the rule's keyword only: the message would quote the
    # server's schema, which is outside text, into the row.
    return _cut(
        f"arguments do not match the event's inputSchema at {where}: they fail its {rule} rule"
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
    #: Added by a subscribe call (not a restore): its start binds the row to the server
    #: it is admitted for now, replacing a binding an earlier subscription left.
    fresh: bool = False
    #: Its poll, while the server offers its event by poll only (``remote_event_poll``).
    poll: Any = None
    poll_task: Optional["asyncio.Task[None]"] = None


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
        failed = bool(
            task is not None and task.done() and (task.cancelled() or task.exception() is not None)
        )
        # A member its link paused (signed out, its entry gone) serves nobody again: the
        # next caller admits and opens a new one, rows or none.
        paused = task is not None and task.done() and self._paused()
        if task is None or failed or paused:
            task = self._opening = asyncio.ensure_future(self._reopen())
        await asyncio.shield(task)

    def _paused(self) -> bool:
        return self._res is not None and bool(getattr(self._res, "paused_reason", ""))

    async def _reopen(self) -> None:
        """Admit afresh and open a new member of the link, the old one closed first."""
        admitted = await self._owner._admit(self.session_key, self.server)
        old, self._res = self._res, None
        if old is not None:
            await old.close()
        await self.open(admitted)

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
        if self._fresh_listing() is not None and self._res is not None and not self._paused():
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
        if self._paused():
            return None  # its admission is withdrawn: nothing read under it is shown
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
        from kiro_crew.mcp_gateway.event_holder import NoEvents

        link = self._link()
        member = self._res
        if link is None or not link.is_live:
            raise HolderPaused("the remote holder has no live session")
        if not link._events.declared:
            # A healthy server that serves resources only: not an event source.
            raise NoEvents(f"{self.server!r} does not offer MCP events")
        found: list[dict[str, Any]] = []
        cursor: Optional[str] = None
        for page in range(pages):
            if page and before_page is not None:
                await before_page()
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            try:
                reply = await link._request_fresh_on_401(
                    "events/list",
                    params,
                    # A renewed bearer that took this holder off the link sends nothing more.
                    still_wanted=lambda: member is not None and not link._left(member),
                )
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
            found.extend(_readable_delivery(e) for e in listed or [] if isinstance(e, dict))
            cursor = result.get("nextCursor") if isinstance(result, dict) else None
            if not valid_cursor(cursor):
                return self._keep_listing(found, True, member)
        return self._keep_listing(found, False, member)

    def _keep_listing(
        self, found: list[dict[str, Any]], whole: bool, member: Any
    ) -> tuple[list[dict[str, Any]], bool]:
        """Keep a listing read under *member* only while it still serves this holder."""
        if member is not None and member is self._res and not self._paused():
            self._listed = (time.monotonic(), found, whole)
        return found, whole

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
        # ``McpSource`` names the delivery on a subscribe only, never on a restore.
        row.fresh = push is not None
        self._rows[row_id] = row
        row.task = self._spawn(self._start_row(row_id, row), f"mcp-remote-row-{row_id}")
        return row.first

    def remove(self, row_id: str) -> None:
        row = self._rows.pop(row_id, None)
        if row is None:
            return
        if row.task is not None and row.task is not asyncio.current_task():
            row.task.cancel()
        polled = self._stop_poll(row)
        row.first.set()
        link = self._link()
        if link is not None and not self._owner.holds_event(link, row.name):
            link._events.known.pop(row.name, None)
        if polled:
            return  # never subscribed on the link: nothing to let go of there
        if self._res is not None and not any(r.uri == row.uri for r in self._rows.values()):
            self._spawn(self._res.unsubscribe(row.uri), "mcp-remote-row-unsubscribe")

    def _stop_poll(self, row: _Row) -> bool:
        """Stop *row*'s poll, if it has one; whether it had."""
        poll, task = row.poll, row.poll_task
        row.poll, row.poll_task = None, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        return poll is not None

    def polls(self, row_id: str, poll: Any) -> bool:
        """Whether *poll* is still *row_id*'s running poll."""
        row = self._rows.get(row_id)
        return not self._closed and row is not None and row.poll is poll

    def poll_ended(self, row_id: str, poll: Any) -> None:
        """*poll* stopped for good (the row ended, or its store said stop)."""
        if self.polls(row_id, poll):
            self.remove(row_id)

    async def full(self, row_id: str) -> bool:
        """Whether *row_id* owes :data:`OUTBOX_MAX` events: then a polled row waits."""
        return await asyncio.to_thread(self._owed, row_id) >= OUTBOX_MAX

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

    async def _marked(self, row_id: str, made: float, *, rebind: bool = False) -> None:
        """Record that *row_id* (the subscription made at *made*) is remote before it
        stores any event (a fault raises: the event is not stored, and the stream sends
        it again). *rebind* replaces a binding an earlier subscription left."""
        texts = self._owner.texts
        admitted = self.admitted
        if texts is None or admitted is None:
            raise HolderPaused("the held texts of remote rows cannot be kept here")
        await asyncio.to_thread(
            texts.mark, row_id, admitted.url, admitted.sign_in, made, replace=rebind
        )

    async def _start_once(self, row_id: str, row: _Row) -> bool:
        await self._opened()
        if self._res is None or self.admitted is None:
            return False
        # Bound to the url and sign-in it was first admitted with: a server that moved
        # (another url, another account) gets none of its arguments or cursor.
        current = await asyncio.to_thread(self._source._events.get, row_id)
        if current is None or current["health"] in ("gone", "denied"):
            self.remove(row_id)
            return True
        # A subscribe call binds the row now; a restored row must find the binding of this
        # very subscription (its row's ``created``): one left by an earlier subscription of
        # the same row id, or none (the gateway stopped before this one was bound), gets
        # nothing.
        texts = self._owner.texts
        bound = await asyncio.to_thread(texts.binding, row_id) if texts is not None else None
        made = float(current["created"])
        here = (self.admitted.url, self.admitted.sign_in, made)
        if not row.fresh and (bound is None or bound[2] != made):
            await self._source.on_trouble(
                [row_id],
                f"which server {self.server!r} this subscription was made for was not "
                "recorded before the gateway stopped; it waits: cancel it and subscribe again",
            )
            return False
        if not row.fresh and bound != here:
            await self._source.on_trouble(
                [row_id],
                f"{self.server!r} now names another url or sign-in than this subscription "
                "was made for; it waits, and resumes if the entry names them again "
                "(or cancel it and subscribe again)",
            )
            return False
        await self._marked(row_id, made, rebind=row.fresh and bound != here)
        row.fresh = False  # bound now: a retry of this start is held to it
        await self._res.wait_ready(LISTING_WAIT_SECS * 3)
        if not await self._source.may_stream(row_id):
            return self._rows.get(row_id) is not row  # stopped by the policy: done
        # The position the row committed last, not the one it was added with: a revive
        # after events were stored resumes from there.
        current = await asyncio.to_thread(self._source._events.get, row_id)
        if current is None or current["health"] in ("gone", "denied"):
            self.remove(row_id)
            return True
        row.cursor = current["state"].get("cursor")
        row.opened = bool(current["state"].get("accepted"))
        listed, _whole = await self.list_events(find=row.name)
        entry = next((e for e in listed if e.get("name") == row.name), None)
        problem = (
            await asyncio.to_thread(argument_problem, entry.get("inputSchema"), row.arguments)
            if isinstance(entry, dict)
            else ""
        )
        offers = (entry.get("delivery") or []) if isinstance(entry, dict) else ["push"]
        if not problem and "push" not in offers and "poll" not in offers:
            problem = (
                f"unsupported_delivery: {row.name!r} on {self.server!r} is offered neither "
                "by push nor by poll"
            )
        if problem:
            # A row that ran before (the server's schema changed since) ends; a new
            # one is refused, which is its subscribe's answer.
            return await self._refuse(row_id, problem, ENDING if row.opened else REFUSED)
        if "push" not in offers:
            # Read by poll (the server changed from a stream too): from the row's own cursor.
            self._start_poll(row_id, row)
            return True
        link = self._link()
        if link is not None and isinstance(entry, dict):
            # The entry found in the whole listing admits its stream, past page one too.
            link._events.known[row.name] = entry
        skipped = False
        if link is not None and (row.cursor is not None or row.opened):
            # A row that read before resumes from its own position; a new one starts
            # from now, with nothing owed (seeding it would read as a blind reopen).
            skipped = link._events.adopt_rows(row.uri, row.cursor, self._res) and row.opened
        reply = await self._res.subscribe(row.uri)
        if "error" in reply:
            # Its code only: the server's message is outside text, kept out of the row.
            error = reply.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            said = (
                f" (error {code})" if isinstance(code, int) and not isinstance(code, bool) else ""
            )
            reason = f"{self.server!r} refused the subscription{said}"
            # A row that did not end (one that ran before) is tried again.
            return await self._refuse(row_id, reason, REFUSED)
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

    async def _refuse(self, row_id: str, reason: str, kind: str) -> bool:
        """Tell the source; whether the row ended (else it is tried again)."""
        ended = await self._source.on_error(row_id, reason, kind)
        row = self._rows.get(row_id)
        if row is not None:
            row.first.set()
        if ended:
            self.remove(row_id)
        return ended

    # -- what the link hands over (``HolderListener`` plus ``on_event``) ---------

    async def on_event(self, uri: str, event: dict[str, Any], cursor: Optional[str]) -> bool:
        """Store *event* and *cursor* in each row on *uri*; whether no store fault kept
        any of them from it. A row that is gone, ended, stopped by the policy or full is
        handled here and never fails the shared stream."""
        event_id = event.get("eventId")
        if not isinstance(event_id, str) or not event_id:
            return True  # no id to keep it by: as the local stream, it is not taken
        # The entry carries its own hold: sent held even when the held-text store and its
        # row marks are gone (a partial restore).
        taken = {**event, "eventId": event_key(event_id), HELD_FLAG: True}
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
        stored = await asyncio.to_thread(source._events.get, row_id)
        if stored is not None and event["eventId"] in (stored["state"].get("seen") or []):
            return True  # a replay of one it has: dropped by the row, never counted
        if await asyncio.to_thread(self._owed, row_id) >= OUTBOX_MAX:
            return await self._drop_one(row_id, cursor)
        if stored is None:
            return True  # gone: nothing more for it
        # Held whatever the switches say when it is sent (its own flag holds it too).
        await self._marked(row_id, float(stored["created"]))
        answer = await source.on_page(row_id, [event], cursor, False)
        if answer == STOP:
            self.remove(row_id)
            return True
        return answer != AGAIN

    def _owed(self, row_id: str) -> int:
        """The distinct occurrences *row_id* still owes: its outbox, and the texts the
        inbox holds references to, the one in flight between the two counted once (the
        sender sends the head alone, so only it can be in both). Blocking."""
        events = self._source._events
        owed = events.outbox_size(row_id)
        texts = self._owner.texts
        if texts is None:
            return owed
        owed += texts.count(row_id)
        ref, _event = head_event(events, row_id)
        if ref and texts.has(ref):
            owed -= 1
        return owed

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

    def _start_poll(self, row_id: str, row: _Row) -> None:
        """Poll *row* from its stored cursor; its answer event is set by the first page."""
        from kiro_crew.mcp_gateway.remote_event_poll import RowPoll

        self._stop_poll(row)
        # A row that read before with no cursor to resume from owes a gap (as a stream's).
        gap = row.opened and row.cursor is None
        row.poll = RowPoll(self, row_id, row.name, row.arguments, row.cursor, row.first, gap=gap)
        row.poll_task = self._spawn(row.poll.run(), f"mcp-remote-poll-{row_id}")

    async def on_paused(self, reason: str, uris: list[str]) -> bool:
        """The link paused this holder (signed out, its entry gone, its tools off): only
        its rows say so, and it connects again on its own."""
        self._listed = None  # nothing read under the withdrawn admission is shown again
        for row in self._rows.values():
            self._stop_poll(row)  # a revive polls again from each row's stored cursor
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
                await self._opened()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - any fault: the rows wait and it tries again
                reason = exc.reason if isinstance(exc, Refused) else str(exc) or type(exc).__name__
                logger.warning("events: a remote holder could not connect again", exc_info=True)
                try:
                    await self._source.on_trouble(self.rows, _cut(bound_reason(reason)))
                except Exception:  # noqa: BLE001 - only what the rows say is late
                    logger.warning("events: remote rows could not say they wait")
                continue
            for row_id, row in list(self._rows.items()):
                if row.task is None or row.task.done():
                    row.task = self._spawn(self._start_row(row_id, row), f"mcp-remote-row-{row_id}")
            return


def _readable_delivery(entry: dict[str, Any]) -> dict[str, Any]:
    """*entry* with the delivery modes this gateway reads from a remote server: push, then
    poll. No ``delivery`` is poll (the events extension's default); an event that names
    neither lists none, so ``McpSource`` refuses it ``unsupported_delivery``."""
    delivery = entry.get("delivery")
    if delivery is None:
        return {**entry, "delivery": ["poll"]}
    named = delivery if isinstance(delivery, list) else []
    return {**entry, "delivery": [mode for mode in ("push", "poll") if mode in named]}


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
        poll_min_secs: float = POLL_MIN_SECS,
        poll_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._source = source
        self._specs = specs
        #: A polled row's floor between two polls, and how it waits (tests cut it short).
        self.poll_min = poll_min_secs
        self.poll_sleep = poll_sleep
        #: The rows' held wake texts (``remote_held_texts.EventHeldTexts``), which the
        #: outbox cap counts too, and where each row is marked remote.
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

    def on(self) -> bool:
        """Whether remote events are served now (both remote switches, read live)."""
        return bool(self._enabled())

    def holds_event(self, link: Any, name: str) -> bool:
        """Whether a live row of any holder on *link* holds event *name*."""
        return any(
            holder._link() is link and any(r.name == name for r in holder._rows.values())
            for holder in self._holders.values()
        )

    async def refresh(self) -> None:
        """Bring the running holders to the switches in force: turned off, every remote
        stream stops now and its rows say why (what they already stored keeps its hidden
        handling: the send holds a marked row's event whatever the switches say);
        turned on again, every live remote row streams again."""
        if not self.on():
            async with self._lock:
                holders, self._holders = list(self._holders.values()), {}
                for task in self._lingering.values():
                    task.cancel()
                self._lingering.clear()
            rows = [row_id for holder in holders for row_id in holder.rows]
            await asyncio.gather(*(h.close() for h in holders), return_exceptions=True)
            if rows:
                await self._source.on_trouble(rows, "remote MCP events are turned off here")
            return
        texts = self.texts
        if texts is None:
            return
        for row in await asyncio.to_thread(self._source._events.rows_of_kind, "mcp"):
            if row["health"] in ("gone", "denied"):
                continue
            key = (str(row["made_by"]), str(row["source"].get("server")))
            if key in self._holders and row["id"] in self._holders[key].rows:
                continue
            if not await asyncio.to_thread(texts.is_marked, row["id"]):
                continue  # a local row: the local holders keep it
            holder = await self.ensure(*key)
            state, source = row["state"], row["source"]
            holder.add(
                row["id"],
                source["event"],
                source.get("arguments") or {},
                state.get("cursor"),
                opened=bool(state.get("accepted")),
            )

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
        now = time.monotonic()
        # Bounded: expired answers go, and past the cap the oldest one.
        for key in [k for k, (at, _n) in self._names.items() if now - at >= NAMES_SECS]:
            del self._names[key]
        while len(self._names) >= NAMES_MAX:
            del self._names[next(iter(self._names))]
        self._names[session_key] = (now, names)
        return names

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
