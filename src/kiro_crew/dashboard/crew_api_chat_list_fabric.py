"""The Crew API's chat list and its events at a fleet's size: Runtime Fabric behaviour.

Loaded only with the Runtime Fabric switch on, by the chat list
(``crew_api_chats``) and its events (``crew_api_chat_list_events``).

A chat's row names its agent only while the owner can run a turn on that agent. A read of
the list and each line of the events ask for those names, and main answers by building
``GET /v1/models``: every agent's description is searched for secrets, and then only the
ids are used. :func:`ids_alone` keeps the ids for as long as what they are made of stands.

The lines of every chat's turns wait on one chain, and main lets 64 wait together. A busy
loop comes to them late, so a burst of turns in some dozens of chats loses starts and ends.
:class:`ChatLines` has more places the more chats are open.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Final

from kiro_crew.config import load_memo
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_models
from kiro_crew.platform import context

_Rows = list[dict[str, Any]]

#: So many open chats share ``QUEUE_MAX`` places, which makes eight for each. A turn has
#: three lines, so these are two turns of every chat and some more. A line that waits holds
#: its chat's sidebar row, about 14 KB in all.
SHARED_BY: Final = 8

#: The last rows of :func:`ids_alone`, after what they were made of (:func:`_made_of`).
_IDS: tuple[tuple[Any, ...], _Rows] | None = None


def ids_alone(listed: Callable[[], _Rows]) -> Callable[[], _Rows]:
    """*listed* (``crew_api_models.usable_models``) for a reader of the rows' ids: what it
    returns now with nothing but each row's ``id``, made again only when a name it is made
    of has changed. The call reads disk, as *listed* does: off the loop.

    The names are read on each call, as the signatures of the config files and of the agents
    folder allow, so a Bot or an agent added, renamed or removed is in the next answer. What
    *listed* raises is raised, and nothing is kept then."""
    return partial(_ids, listed)


def _ids(listed: Callable[[], _Rows]) -> _Rows:
    global _IDS
    made_of = _made_of(listed)
    kept = _IDS
    if kept is not None and kept[0] == made_of:
        return kept[1]
    degrades = context._redact_degrades()
    rows = [{"id": row["id"]} for row in listed()]
    # Not kept when a name moved meanwhile, or when the baseline judged one in the place of
    # the installed context (``platform.context._scan_verdict``).
    if context._redact_degrades() == degrades and _made_of(listed) == made_of:
        _IDS = (made_of, rows)
    return rows


def _made_of(listed: Callable[[], _Rows]) -> tuple[Any, ...]:
    """Everything the ids depend on: the Bots' names, each roster row's name and filename,
    and the installed context, whose rules say which of these is a secret. The owner's
    redaction setting is no part of it: a check that leaves a name out runs in full."""
    return (
        listed,
        load_memo.memoized(
            "crew_api.bot_names",
            crew_api_models.KiroCrewConfig.load,
            lambda config: tuple(config.agents),
        ),
        tuple((info.name, info.filename) for info in crew_api_models.list_agents()),
        context.governance_generation(),
    )


@dataclass
class ChatLines(list_events.Lines):
    """Lines with main's ``QUEUE_MAX`` places for every :data:`SHARED_BY` open chats, so what
    fills them is a writer that stands still and not the number of chats. A chat that closes
    takes no place away: its own last lines may still wait."""

    #: The most chats open at once since none of these lines waited.
    chats: int = 0

    def full(self, state: Any) -> bool:
        self.chats = max(len(state._slots), self.chats if self.queued else 0)
        if not self.dropped and self.queued * SHARED_BY < list_events.QUEUE_MAX * self.chats:
            return False
        return super().full(state)  # a few chats have ``QUEUE_MAX`` all the same


__all__ = ["SHARED_BY", "ChatLines", "ids_alone"]
