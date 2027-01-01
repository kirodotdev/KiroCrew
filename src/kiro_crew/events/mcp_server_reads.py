"""The calls of :class:`~kiro_crew.events.mcp_source.McpSource` that read a server for
the agent: its policy question, a server's ``events/list``, the sources page and one
event's description. None of them writes a row.

An owner of that module, which stays the import path: it reads the module's own names at
call time (``_facade()``), so a test that patches one there reaches these calls too.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import sys
from collections.abc import Awaitable, Callable, Iterable
from types import ModuleType
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.events.api import Refused

if TYPE_CHECKING:
    from kiro_crew.events.mcp_source import Binding, Holders, Permitted

logger = logging.getLogger("kiro_crew.events.mcp_source")


def _facade() -> ModuleType:
    """The facade, read from ``sys.modules`` when called; it imports this module first."""
    return sys.modules["kiro_crew.events.mcp_source"]


class SourceReads:
    """The reads of a server the agent asks for, each after the policy said yes."""

    _permitted: "Permitted"

    if TYPE_CHECKING:

        def _held(self) -> "Holders": ...

        async def _allowed(
            self, session_key: str, server: str, binding: "Binding", *, tool: Optional[str] = None
        ) -> None: ...

        def _hold_check(
            self, session_key: str, server: str, binding: "Binding", *, tool: Optional[str] = None
        ) -> Callable[[], Awaitable[Optional[bool]]]: ...

        def _let_finish(self, tasks: Iterable["asyncio.Future[Any]"]) -> None: ...

        def _approve(self, key: str, server: str, session: str, via: bool) -> object: ...

        def _unapprove(self, key: str, server: str, call: object) -> None: ...

    async def _listing(
        self,
        session_key: str,
        server: str,
        binding: Binding,
        *,
        keep: Optional[Callable[[], Awaitable[Optional[bool]]]] = None,
        find: Optional[str] = None,
        until: Optional[Callable[[list[dict[str, Any]]], bool]] = None,
        checked: bool = False,
        tool: Optional[str] = None,
        held_as: str = "",
    ) -> tuple[list[dict[str, Any]], bool]:
        """*server*'s ``events/list`` and whether it was read to its end, read on this
        session's own holder after the policy said yes (*checked*: the caller just asked
        it), and asked again before each page. *find* reads on until that event, *until*
        until it says what was read is enough.
        With *keep* (the caller's own hold check) the holder stays held for the caller,
        which releases it with that check. *held_as* names the holder when it is not this
        session's own (a Bot's binding, ``bot_bindings.holder_key``); the policy is asked
        as this session all the same."""
        held = held_as or session_key
        if not checked:
            await self._allowed(session_key, server, binding, tool=tool)
        holders = self._held()
        check = keep or self._hold_check(session_key, server, binding, tool=tool)
        # The call's own question is asked again before the holder registers or
        # reconnects for it: a hold is no grant of its own.
        holder = await holders.ensure(held, server, fresh=True, hold=True, check=check)
        kept = False
        try:
            await holder.wait_live(_facade().LIVE_WAIT_SECS if keep else _facade().LIST_WAIT_SECS)
            # A live holder may be another call's or a row's: this caller is asked again.
            await self._allowed(session_key, server, binding, tool=tool)
            listed = await holder.list_events(
                find=find,
                until=until,
                before_page=functools.partial(self._allowed, session_key, server, binding),
            )
            kept = keep is not None
            return listed
        finally:
            if not kept:
                await holders.release(held, server, held=True, check=check)

    async def sources(
        self,
        session_key: str,
        servers: Iterable[str],
        after: Optional[str] = None,
        *,
        events_after: Optional[str] = None,
        binding: Binding = None,
        held_as: Optional[dict[str, str]] = None,
    ) -> dict[str, Any]:
        """A page of this session's servers past *after*, each with its health and event
        names past *events_after* (a continuation of one server's names).

        A server enters the page only when both its checks in this call came back yes:
        the policy, and being one of this session's servers. :func:`sources_page` is the
        only writer of names, so a no, an error or a timeout never names one. Each
        server's checks run at once, so one that is slow to answer never holds up
        another's. *held_as* maps a server to the holder it is read on when that is not
        this session's own (``_listing``)."""
        held = held_as or {}
        # A server read on a binding's holder is the owner's user-level source, proved by
        # the caller: each is noted for this call alone, so its Register can be built.
        calls = [
            (key, server, self._approve(key, server, session_key, True))
            for server, key in held.items()
        ]
        try:
            return await self._sources(session_key, servers, after, events_after, binding, held)
        finally:
            for key, server, call in calls:
                self._unapprove(key, server, call)

    async def _sources(
        self,
        session_key: str,
        servers: Iterable[str],
        after: Optional[str],
        events_after: Optional[str],
        binding: Binding,
        held: dict[str, str],
    ) -> dict[str, Any]:
        names = sorted(s for s in set(servers) if after is None or s > after)
        if not names:
            return {"servers": [], "next": None}

        async def visible(server: str) -> Optional[bool]:
            try:
                allowed = await self._permitted(session_key, server, binding, audit=True)
                if allowed is not True:
                    return allowed  # A no, or no answer (the chat cannot be read).
                return await self._held().attached(held.get(server, session_key), server) is True
            except Exception:  # noqa: BLE001 - no answer, never a yes
                logger.warning("events: a server could not be checked for a listing")
                return None

        tasks = {name: asyncio.ensure_future(visible(name)) for name in names}
        try:
            await asyncio.wait(tasks.values(), timeout=_facade().LOOK_DEADLINE_SECS)
        finally:
            # Also when this call is cancelled: nothing it started outlives it unowned.
            self._let_finish(tasks.values())
        checks: dict[str, Optional[bool]] = {}
        for name, task in tasks.items():
            done = task.done() and not task.cancelled()
            checks[name] = task.result() if done else None
        waiting = iter([name for name in names if checks[name] is True])
        asked: list[str] = []
        results: dict[str, Any] = {}
        taken = 0  # Entries written or still being listed: a page holds at most its size.

        async def lister() -> None:
            nonlocal taken
            while taken < _facade().SERVERS_PER_PAGE:
                server = next(waiting, None)
                if server is None:
                    return
                taken += 1
                asked.append(server)
                results[server] = await self._source_entry(
                    session_key, server, events_after, binding, held.get(server, "")
                )
                if results[server] is None:
                    taken -= 1  # Not named: the next server takes its place.

        listers = [asyncio.ensure_future(lister()) for _ in range(_facade().LIST_AT_ONCE)]
        try:
            await asyncio.wait(listers, timeout=_facade().LIST_DEADLINE_SECS)
        finally:
            self._let_finish(listers)
        for server in asked:
            results.setdefault(server, _facade().ASKED)
        return _facade().sources_page(names, checks, results, after)

    async def _source_entry(
        self,
        session_key: str,
        server: str,
        after: Optional[str],
        binding: Binding,
        held_as: str = "",
    ) -> Optional[dict[str, Any]]:
        """*server*'s entry on a sources page, read past *after*: None when it turned out
        not to be this chat's to see, when it offers no events, or when its listing failed
        in a way that is not the server's own trouble."""
        from kiro_crew.mcp_gateway.event_holder import NoEvents, NotAttached
        from kiro_crew.mcp_gateway.resource_holder import HolderPaused

        try:
            listed, whole = await self._listing(
                session_key,
                server,
                binding,
                until=_facade().enough_names(after),
                checked=True,
                held_as=held_as,
            )
        except NoEvents:
            return None  # A healthy server that offers no events is not a source.
        except (NotAttached, Refused) as exc:
            if isinstance(exc, NotAttached) or exc.code == "denied":
                return None  # Not this chat's to see (it left, or a no).
            return _facade()._unreachable(server, exc.reason)
        except (HolderPaused, ConnectionError, asyncio.TimeoutError) as exc:
            return _facade()._unreachable(server, str(exc))
        except Exception:  # noqa: BLE001 - a check that failed names nothing
            logger.warning("events: a server's listing failed", exc_info=True)
            return None
        return _facade().server_entry(server, listed, whole, after)

    async def describe(
        self,
        session_key: str,
        server: str,
        event: str,
        *,
        binding: Binding = None,
        held_as: str = "",
    ) -> dict[str, Any]:
        """One event's description, delivery and ``inputSchema``, bounded. *held_as*, the
        holder of a Bot's binding, marks the owner's user-level source for this call."""
        call = self._approve(held_as, server, session_key, True) if held_as else None
        try:
            entry = await self._entry(session_key, server, event, binding, held_as=held_as)
        finally:
            if call is not None:
                self._unapprove(held_as, server, call)
        return {
            "server": server,
            "event": event,
            "description": _facade()._cut(
                entry.get("description"), _facade().DESCRIPTION_MAX_CHARS
            ),
            "delivery": (
                entry.get("delivery") if isinstance(entry.get("delivery"), list) else ["poll"]
            ),
            "inputSchema": _facade()._bounded_schema(
                entry.get("inputSchema") or {"type": "object"}
            ),
        }

    async def _entry(
        self,
        session_key: str,
        server: str,
        event: str,
        binding: Binding,
        *,
        keep: Optional[Callable[[], Awaitable[Optional[bool]]]] = None,
        tool: Optional[str] = None,
        held_as: str = "",
    ) -> dict[str, Any]:
        from kiro_crew.mcp_gateway.event_holder import NotAttached

        try:
            listed, whole = await self._listing(
                session_key, server, binding, keep=keep, find=event, tool=tool, held_as=held_as
            )
        except NotAttached as exc:
            raise Refused(
                "server_not_attached", _facade()._cut(str(exc), _facade().REASON_MAX_CHARS)
            ) from None
        except Refused:
            raise
        except Exception as exc:  # noqa: BLE001 - said in words
            raise Refused(
                "unavailable", _facade()._cut(str(exc), _facade().REASON_MAX_CHARS)
            ) from None
        for entry in listed:
            if _facade().listed_name(entry) == event:
                return entry
        if keep is not None:
            # The caller's hold ends with this refusal; it never reaches its release.
            await self._held().release(held_as or session_key, server, held=True, check=keep)
        if not whole:
            raise Refused(
                "unavailable",
                f"{server!r} lists more events than this gateway reads, and "
                f"{_facade()._cut(event, 128)!r} was not among those read",
            )
        raise Refused("bad_name", f"{server!r} lists no event named {_facade()._cut(event, 128)!r}")
