"""The rows of :class:`~kiro_crew.events.mcp_source.McpSource` a Bot made under its
owner's pin (``events.bot_bindings``): the pin a subscribe reads, the check before each of
their polls, and the pause.

An owner of that module, which stays the import path: it reads the module's own names at
call time (``_facade()``).
"""

from __future__ import annotations

import asyncio
import functools
import sys
from types import ModuleType
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.events import bot_bindings, bot_rows
from kiro_crew.events.api import HEALTH_RETRYING, SOURCE_MCP, Refused

if TYPE_CHECKING:
    from kiro_crew.events.local import LocalEvents
    from kiro_crew.events.mcp_source import Holders, Permitted


def _facade() -> ModuleType:
    """The facade, read from ``sys.modules`` when called; it imports this module first."""
    return sys.modules["kiro_crew.events.mcp_source"]


class _Denied(Exception):
    """The policy said no while a schema was read."""


class BoundRows:
    """The checks and the pause of a Bot's rows made under its owner's pin."""

    _bindings: Optional[bot_bindings.BotBindings]
    _permitted: "Permitted"
    _events: "LocalEvents"
    _checked: dict[str, tuple[float, Optional[bool]]]
    #: ``(holder key, server) -> session`` of each subscribe in flight through a binding.
    #: ``(holder key, server) -> [(call, session, via_user)]`` of each call in flight
    #: through a binding: a subscribe, or an owner-proved read of a server the chat lacks.
    #: Each call adds and removes only its own entry.
    _approving: dict[tuple[str, str], list[tuple[object, str, bool]]]
    holders: Optional["Holders"]

    if TYPE_CHECKING:

        def _lock(self, row_id: str) -> Any: ...

        async def _say_retrying(self, rows: list[dict[str, Any]], reason: str) -> None: ...

    def _binds(self) -> bool:
        return self._bindings is not None and self._bindings.on()

    def reaches_users(self) -> bool:
        """Whether a Bot may reach a user-level server its chat does not have now: both
        switches on (``bot_bindings`` and ``bot_user_servers``)."""
        return self._binds() and bool(self._bindings and self._bindings.users_on())

    async def may_bind_unmounted(self, server: str) -> str:
        """``"yes"`` when a Bot may bind *server* although its chat does not have it (both
        switches are on and it is its owner's user-level source now), ``"unserved"`` when
        it is one whose env holds a secret, else ``""``. Unreadable is a no."""
        if not self.reaches_users():
            return ""
        assert self._bindings is not None
        user = await self._bindings.user_source(server)
        if not isinstance(user, dict) or user.get("settling"):
            return ""
        return "unserved" if user.get("unserved") else "yes"

    def _home(self, row: dict[str, Any]) -> str:
        """The session key *row*'s holder is keyed by: its binding's own while the switch
        is on (``bot_bindings.holder_of``), else the session that made it. A switch change
        moves a row at its next start."""
        if self._binds() or bot_bindings.via_user(row):
            # A row on a server its Bot's chat lacks could never poll through that chat:
            # it stays on its binding, waiting while a switch is off (``_pin_gate``).
            return bot_bindings.holder_of(row)
        return str(row["made_by"])

    async def _registers_needed(self, row: dict[str, Any]) -> set[str]:
        """The session keys whose saved Register *row* may still need: its holder's, and,
        for a Bot's row that moved to its binding's holder, the session that made it, whose
        saved Register the binding registers with (``binding_sources.BindingSpecs``) until
        the binding has saved one of its own. A failed read keeps it."""
        home, made_by = self._home(row), str(row["made_by"])
        if home == made_by:
            return {home}
        assert self._bindings is not None
        try:
            saved = await self._bindings.register_saved(home, row["source"]["server"])
        except Exception:  # noqa: BLE001 - unknown: the approver's Register stays
            saved = False
        return {home} if saved else {home, made_by}

    def _held_as(self, session_key: str, owner: str) -> str:
        """The holder a subscribe for *owner* (a ``bot_id``, or ``""``) from *session_key*
        lists and polls through."""
        return bot_bindings.holder_key(owner) if owner and self._binds() else session_key

    def _approve(self, key: str, server: str, session: str, via: bool) -> object:
        """Note one call in flight through binding *key* on *server*; its token."""
        call = object()
        self._approving.setdefault((key, server), []).append((call, session, via))
        return call

    def _unapprove(self, key: str, server: str, call: object) -> None:
        """Remove exactly *call*'s entry (:meth:`_approve`), never another call's."""
        calls = [c for c in self._approving.get((key, server), []) if c[0] is not call]
        if calls:
            self._approving[(key, server)] = calls
        else:
            self._approving.pop((key, server), None)

    def via_user_of(self, key: str, server: str) -> bool:
        """Whether the binding *key* holds on *server* was bound to a server its Bot's chat
        does not have: the subscribe in flight says so, else the Bot's newest live pinned
        row there. Blocking."""
        calls = self._approving.get((key, server))
        if calls:
            return any(via for _call, _session, via in calls)
        row = self._newest_pinned(key, server)
        return row is not None and bot_bindings.via_user(row)

    def _newest_pinned(self, key: str, server: str) -> Optional[dict[str, Any]]:
        bot = bot_bindings.bot_of_key(key)
        if not bot:
            return None
        rows = [
            row
            for row in self._events.rows_of_kind(SOURCE_MCP)
            if row["source"].get("owner") == bot
            and row["source"].get("server") == server
            and bot_bindings.pin_of(row) is not None
            and not _facade()._terminal(row)
        ]
        return rows[-1] if rows else None

    def approver_of(self, key: str, server: str) -> Optional[str]:
        """The session a binding holder's overlay reads are made as: the caller of a
        subscribe in flight, else the maker of the Bot's newest live pinned row on
        *server*; None for a key that is no binding's. Blocking."""
        calls = self._approving.get((key, server))
        if calls:
            return calls[-1][1]
        row = self._newest_pinned(key, server)
        return str(row["made_by"]) if row is not None else None

    async def _pin_now(
        self, session_key: str, server: str, entry: dict[str, Any]
    ) -> dict[str, str]:
        """The pin of *server* as the holder of *session_key* serves it now, with *entry*
        (its ``events/list`` entry, read on that holder). Read only: it saves nothing."""
        assert self._bindings is not None
        if await self._remote(session_key, server):
            raise Refused("source_unproven", bot_bindings.REMOTE.format(server=server))
        launch = await self._bindings.launch_of(session_key, server)
        if launch is not None and launch.get("unserved"):
            raise Refused("source_unproven", bot_bindings.UNSERVED.format(server=server))
        if launch is not None and launch.get("unproven"):
            raise Refused("source_unproven", bot_bindings.UNPROVEN.format(server=server))
        if launch is None or launch.get("stale"):
            raise Refused(
                "unavailable",
                f"the launch of {server!r} cannot be told now, or the one that runs is not the "
                "one configured; try again once it restarts",
            )
        return {
            "command": launch["command"],
            "env": launch["env"],
            "schema": bot_bindings.schema_pin(entry),
        }

    async def _pause(self, row: dict[str, Any], part: str) -> None:
        """Keep *row* paused for *part* in its own state, with its reason, in one write.
        The caller holds the row lock."""
        current = await asyncio.to_thread(self._events.get, row["id"])
        if current is None or current["state"].get(bot_bindings.PAUSED):
            return
        state = {**current["state"], bot_bindings.PAUSED: part}
        await asyncio.to_thread(
            functools.partial(
                self._events.take,
                row["id"],
                state=state,
                health=HEALTH_RETRYING,
                reason=bot_bindings.pause_text(part, row["source"]["server"]),
            )
        )

    async def _pin_gate(self, row: dict[str, Any], *, fresh: bool) -> bool:
        """Whether *row* may poll as far as its owner's pin says: True for a row with no
        pin, or while the switch is off. Asked before every poll, never cached."""
        pin = bot_bindings.pin_of(row)
        if pin is None:
            if not self._binds():
                return True
            # shortcut: a remote server cannot be pinned, so a Bot's remote row made with
            # the switch off waits while it is on; pinning a url server is a later PR.
            if await self._waits_remote(row):
                server = row["source"]["server"]
                await self._say_retrying(
                    [row], "it waits: " + bot_bindings.REMOTE.format(server=server)
                )
                return False
            return True
        if bot_bindings.via_user(row) and not self.reaches_users():
            # Its Bot's chat does not have the server and either switch is off: a wait
            # with zero wakes, from its cursor, never a pause; it goes on once both are
            # on again. Asked before the switch-off return, as a live holder outlasts it.
            await self._say_retrying([row], bot_bindings.REACH_OFF)
            return False
        if not self._binds():
            return True
        return await self._pin_holds(row, pin, fresh=fresh)

    async def _waits_remote(self, row: dict[str, Any]) -> bool:
        """Whether *row* is a Bot's unpinned row on a remote server while the switch is on."""
        if not self._binds() or bot_bindings.pin_of(row) or not bot_rows.owner_of(row):
            return False
        return await self._remote(row["made_by"], row["source"]["server"])

    async def _refuse_remote(self, row: dict[str, Any]) -> None:
        """Refuse a subscribe of a Bot's live remote *row* while the switch is on."""
        if await self._waits_remote(row):
            server = row["source"]["server"]
            raise Refused("source_unproven", bot_bindings.REMOTE.format(server=server))

    async def _remote_unsent(self, row: dict[str, Any]) -> str:
        """Before the sender sends an event of *row*: why it is dropped ("" to send it). An
        event stored just before the switch went on, or owed since, wakes nobody either."""
        if await self._waits_remote(row):
            return "a wake was dropped: " + bot_bindings.REMOTE.format(
                server=row["source"]["server"]
            )
        return ""

    async def _remote(self, session_key: str, server: str) -> bool:
        """Whether *server* is a remote (url) server of *session_key*'s rows."""
        remote = getattr(self.holders, "remote", None)
        holds = getattr(remote, "holds", None)
        return bool(callable(holds) and await holds(session_key, server))

    async def _pin_holds(self, row: dict[str, Any], pin: dict[str, Any], *, fresh: bool) -> bool:
        """Whether *row*'s server is still the one its owner approved. A difference pauses
        the row, said with the part; a launch or a listing that cannot be told now is a
        wait. With no live holder only a start (*fresh*) may go on: its first poll then
        reads the schema."""
        assert self._bindings is not None
        source = row["source"]
        server = source["server"]
        part = str(row["state"].get(bot_bindings.PAUSED) or "")
        if part:
            await self._say_retrying([row], bot_bindings.pause_text(part, server))
            return False
        launch = await self._bindings.launch_of(self._home(row), server)
        if launch is not None:
            part = bot_bindings.differs(pin, launch)
        if not part and bot_bindings.via_user(row):
            # Its Bot's chat does not have the server: the owner's user-level launch now
            # must still be the pinned one, which the holder's was compared with above. A
            # name gone from that configuration, or another launch under it, pauses.
            # Unreadable waits.
            user = await self._bindings.user_source(server)
            if user is None:
                await self._say_retrying([row], "its user-level source cannot be read now")
                return False
            if isinstance(user, dict) and user.get("settling"):
                # The owner's edit has not reached the overlays yet: a wait, no pause; the
                # next check names the part that differs once it settles.
                await self._say_retrying(
                    [row], "it waits: a change to its server's settings is being applied"
                )
                return False
            if isinstance(user, dict) and user.get("unserved"):
                # A secret in its env now: the same wait, with the same reason, as for a
                # server the chat has (below), never a pause.
                await self._say_retrying(
                    [row], "it waits: the gateway does not run its server for this Bot now"
                )
                return False
            part = bot_bindings.differs(pin, user) if isinstance(user, dict) else ""
            part = part or ("" if isinstance(user, dict) else bot_bindings.USER_PART)
        if not part:
            if launch is not None and launch.get("unserved"):
                # Fail closed, and no pause: the stub may be missing only for a moment.
                await self._say_retrying(
                    [row], "it waits: the gateway does not run its server for this Bot now"
                )
                return False
            if launch is None or launch.get("stale") or launch.get("unproven"):
                # Fail closed: a backend that may have loaded another env wakes nobody.
                await self._say_retrying([row], "the launch of its server cannot be told now")
                return False
            try:
                checked = await self._schema_part(row, pin)
            except _Denied:
                # No cached yes outlives a no: the next ask reads the policy afresh.
                self._checked.pop(row["id"], None)
                await self._say_retrying(
                    [row], "it waits: the policy said no while its event list was read"
                )
                return False
            if checked is None:
                if fresh and not self._is_live(row):
                    return True  # A start: its first poll reads the schema.
                # Fail closed and say so; not a pause: it clears once a listing works.
                await self._say_retrying(
                    [row], "it waits: its server's event list could not be read now"
                )
                return False
            part = checked
        async with self._lock(row["id"]):
            if not part:
                # Read again after the listing's wait: a subscribe may have paused it or
                # changed its pin meanwhile, and only the row as it is now is admitted.
                now = await asyncio.to_thread(self._events.get, row["id"])
                return bool(
                    now is not None
                    and not now["state"].get(bot_bindings.PAUSED)
                    and bot_bindings.pin_of(now) == pin
                )
            await self._pause(row, part)
        return False

    def _is_live(self, row: dict[str, Any]) -> bool:
        peek = getattr(self.holders, "holder", None)
        holder = peek(self._home(row), row["source"]["server"]) if callable(peek) else None
        return bool(holder is not None and holder.is_live)

    async def _schema_part(self, row: dict[str, Any], pin: dict[str, Any]) -> Optional[str]:
        """``""`` when the live holder lists the row's event as pinned, the part when it
        lists it otherwise or, in a whole listing that lists others, not at all; None when
        it cannot be told now (no live holder, a failed, cut or empty listing). Raises
        :class:`_Denied` when the policy said no between pages."""
        if not self._is_live(row):
            return None
        source = row["source"]
        server, event = source["server"], source["event"]
        holder = self.holders.holder(self._home(row), server)  # type: ignore[union-attr]

        async def still_allowed() -> None:
            # Asked again before each later page, as a listing for the agent is.
            allowed = await self._permitted(
                bot_bindings.subject(row),
                server,
                _facade()._binding_of(row),
                to=row["to"],
                **_facade()._tool_of(row),
            )
            if allowed is not True:
                raise _Denied()

        try:
            listed, whole = await holder.list_events(find=event, before_page=still_allowed)
        except _Denied:
            raise
        except Exception:  # noqa: BLE001 - not told now: the next poll asks again
            return None
        found = next((e for e in listed if _facade().listed_name(e) == event), None)
        if found is None:
            # An empty page may be a malformed one: only other names say it is gone.
            return bot_bindings.GONE_PART if whole and listed else None
        return bot_bindings.differs(pin, {"schema": bot_bindings.schema_pin(found)})
