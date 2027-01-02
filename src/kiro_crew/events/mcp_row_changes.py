"""Cancel and update of one row of :class:`~kiro_crew.events.mcp_source.McpSource`, the
calls that change a row someone holds, each through ``bot_rows.may_change``.

An owner of that module, which stays the import path: it reads the module's own names at
call time (``_facade()``).
"""

from __future__ import annotations

import asyncio
import functools
import sys
from collections.abc import Callable
from types import ModuleType
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.events import bot_rows
from kiro_crew.events.api import Refused

if TYPE_CHECKING:
    from kiro_crew.events.local import LocalEvents


def _facade() -> ModuleType:
    """The facade, read from ``sys.modules`` when called; it imports this module first."""
    return sys.modules["kiro_crew.events.mcp_source"]


class RowChanges:
    """The calls of a row's holder that end or change it."""

    _events: "LocalEvents"

    if TYPE_CHECKING:

        def _lock(self, row_id: str) -> Any: ...

        async def _end(
            self, row: dict[str, Any], check: Optional[Callable[[], None]] = None
        ) -> None: ...

        async def _allowed(self, session_key: str, server: str, binding: Any) -> None: ...

    async def cancel(
        self,
        session_key: str,
        to: str,
        row_id: str,
        owner: str = "",
        owner_turn: bot_rows.OwnerTurn = bot_rows.never_owners_turn,
    ) -> bool:
        """Whether *row_id* was this session's row for *to* (with *owner*, or the row of
        that ``bot_id``), and is gone now, with everything its outbox still held: nothing
        more from it wakes the chat. ``Refused`` for an owned row outside *owner_turn*."""
        row = await self._controlled(session_key, to, row_id, owner)
        if row is None:
            return False
        owner_of = bot_rows.owner_of(row)
        bot_rows.may_change(owner_of, owner_turn)
        # Asked again under the row lock: a send may hold it, and the turn may stop being
        # the owner's while this waits for it.
        await self._end(row, check=lambda: bot_rows.may_change(owner_of, owner_turn))
        return True

    async def _controlled(
        self, session_key: str, to: str, row_id: str, owner: str
    ) -> Optional[dict[str, Any]]:
        row = await asyncio.to_thread(self._events.get, row_id)
        if (
            row is None
            or not bot_rows.controls(row, session_key, owner)
            or row["to"] != to
            or _facade().source_kind(row) not in _facade().POLLED_KINDS
        ):
            return None
        return row

    async def _update(
        self,
        session_key: str,
        to: str,
        row_id: str,
        revision: str,
        instruction: str,
        *,
        named: tuple[Optional[str], Optional[str]],
        binding: Any = None,
        arguments: Optional[dict[str, Any]] = None,
        owner: str = "",
        owner_turn: bot_rows.OwnerTurn = bot_rows.never_owners_turn,
    ) -> Optional[dict[str, Any]]:
        """Replace the text of *row_id* with *instruction*, already redacted
        (``McpSource.update``), this caller's live row for *to* of *named*
        ``(server, event)``, only while its revision is still *revision* (compare-and-swap
        in the store's write): ``{id, revision}``, None when there is no such row.
        ``Refused`` as ``revision_conflict`` when it changed since, as
        ``unsupported_filter`` for other *arguments* (they name the row and its poll), as
        ``denied`` when the policy does not let *binding* use its server, or outside
        *owner_turn* for an owned row."""
        row = await self._controlled(session_key, to, row_id, owner)
        if (
            row is None
            or _facade()._terminal(row)
            or _facade().source_kind(row) != _facade().SOURCE_MCP
            or (row["source"].get("server"), row["source"].get("event")) != named
        ):
            return None
        if arguments is not None and _facade()._digest(arguments) != row["source"].get("digest"):
            raise Refused(
                "unsupported_filter",
                "arguments cannot change in place; subscribe with the new arguments, then "
                "cancel this one",
            )
        bot_rows.may_change(bot_rows.owner_of(row), owner_turn)
        # The same policy question a subscribe of the same row asks.
        await self._allowed(session_key, row["source"]["server"], binding)
        async with self._lock(row_id):
            bot_rows.may_change(bot_rows.owner_of(row), owner_turn)
            done = await asyncio.to_thread(
                functools.partial(
                    self._events.revise,
                    row_id,
                    revision=revision,
                    instruction=instruction,
                )
            )
        if done is None:
            raise Refused(
                "revision_conflict",
                "the subscription changed since that revision, or ended: list it again",
            )
        return {"id": row_id, "revision": _facade().revision_of(done)}
