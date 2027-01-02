"""The rows a Bot owns by its ``bot_id``, apart from the session that subscribed them.

A row sent to a Bot's address and made from the Bot's own thread carries ``source.owner``,
the Bot's ``bot_id`` (``channel_host.bot_id``) and nothing else. Its owner, not
``made_by``, controls it: the same Bot lists and cancels it under any session key, another
Bot or one that adopted the deleted Bot's memory never does, and the row wakes nobody once
its owner is gone. ``made_by`` stays the session that made it, which it polls through and
is checked as; the same call from another of the Bot's sessions changes only its text. A
row with no owner (a chat's, or one made before owners) is the session's, as before. The
field lives in the row's ``source`` JSON, so the store's version does not change and a
build that does not read it treats the row as its session's.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import Any, Optional

from kiro_crew.events.api import HEALTHS_ENDED, Refused

#: The ``bot_id`` of the Bot at an address now; ``""`` for none, None when that cannot be
#: read now.
OwnerNow = Callable[[str], Awaitable[Optional[str]]]


class OwnerUnknown(Exception):
    """The Bot a row's owner must match cannot be read now: what the row owes waits."""


async def unknown_owner(address: str) -> Optional[str]:
    return None


def owner_of(row: dict[str, Any]) -> str:
    owner = row["source"].get("owner")
    return owner if isinstance(owner, str) else ""


def maker(session_key: str, owner: str) -> str:
    """Who a row is one subscription of: its owner when it has one, else its session. One
    namespace each, so no session key names a Bot's row."""
    return f"bot_id:{owner}" if owner else session_key


def made_before_owners(events: Any, row_id: str) -> bool:
    """Whether *row_id* (the id a call names as its session) is a live row with no owner:
    the same call from that session then names it, as before owners. Blocking."""
    row = events.get(row_id)
    return row is not None and row["health"] not in HEALTHS_ENDED and not owner_of(row)


async def made_again(
    events: Any, kept: dict[str, Any], instruction: str, grant: str, push: bool
) -> dict[str, Any]:
    """The subscribe answer for *kept*, a Bot's live row made again from another of its
    sessions: its text and grant are replaced, and it goes on as it was."""
    source = {**kept["source"], "instruction": instruction}
    subscription = {"id": kept["id"], "made_by": kept["made_by"], "to": kept["to"]}
    await asyncio.to_thread(
        functools.partial(
            events.put, subscription={**subscription, "grant": grant, "source": source}
        )
    )
    return {
        "id": kept["id"],
        "server": source["server"],
        "event": source["event"],
        "mode": "push" if push else "poll",
        "started": bool(kept["state"].get("accepted")),
    }


def controls(row: dict[str, Any], session_key: str, owner: str) -> bool:
    """Whether the caller (*session_key*, and *owner* from a Bot's own thread) controls
    *row*: an owned row only its owner, any other row only its session."""
    held = owner_of(row)
    return held == owner if held else row["made_by"] == session_key


#: Whether the turn that calls now is its owner's own trusted turn (``dashboard.owner_turn``).
OwnerTurn = Callable[[], bool]


def never_owners_turn() -> bool:
    return False


def may_change(owner: str, owner_turn: OwnerTurn) -> None:
    """THE decision for every create, update and cancel of a row: one that *owner* (a
    ``bot_id``) owns, or would own once made, changes only in its owner's own trusted turn,
    asked at the moment of the change; a row with no owner keeps its session's rules.
    ``Refused`` otherwise, and nothing changes."""
    if owner and not owner_turn():
        raise Refused(
            "not_owner_turn",
            "only the owner's own message in this Bot's thread changes what this Bot "
            "subscribes to; a wake, another chat's message, a job or a teammate does not",
        )


def may_make(events: Any, legacy: str, owner: str, owner_turn: OwnerTurn) -> None:
    """:func:`may_change` for a subscribe that would make *owner*'s row, asked before its
    server is listed so a refused call waits on no server. *legacy* is the id the call
    names as its session: a live row that session made before owners stays its own, as in
    ``McpSource._subscribe``. Blocking."""
    if not made_before_owners(events, legacy):
        may_change(owner, owner_turn)


async def owner_lost(row: dict[str, Any], owner_now: OwnerNow) -> Optional[bool]:
    """True when *row*'s owner is not the Bot at its address now (deleted, or another
    Bot has its slug now), None when that cannot be read now, else False."""
    held = owner_of(row)
    if not held:
        return False
    now = await owner_now(row["to"])
    return None if now is None else now != held
