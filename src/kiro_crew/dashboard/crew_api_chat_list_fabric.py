"""The Crew API's chat list and its events at a fleet's size: Runtime Fabric behaviour.

Loaded only with the Runtime Fabric switch on, by the chat list
(``crew_api_chats``) and its events (``crew_api_chat_list_events``).

A chat's row names its agent only while the owner can run a turn on that agent. A read of
the list and each line of the events ask for those names, and main answers by building
``GET /v1/models``: every agent's description is searched for secrets, and then only the
ids are used. :func:`ids_alone` makes the ids from the names, and keeps them for as long
as the names stand.

The lines of every chat's turns wait on one chain, and main lets 64 wait together. A busy
loop comes to them late, so a burst of turns in some dozens of chats loses starts and ends.
:class:`ChatLines` has more places the more chats are open.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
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

#: The last rows of :func:`_ids`, after the names they were made of.
_IDS: tuple[tuple[Any, ...], _Rows] | None = None


def ids_alone(listed: Callable[[], _Rows]) -> Callable[[], _Rows]:
    """What a reader of nothing but the rows' ``id`` calls in the place of *listed*:
    :func:`_ids` for ``crew_api_models.usable_models``. Any other list, such as a test's,
    is called as it is."""
    return _ids if listed.__module__ == crew_api_models.__name__ else listed


def _ids() -> _Rows:
    """The rows of ``crew_api_models.usable_models`` with nothing but each one's ``id``.
    Reads disk, as that list does: off the loop.

    The names are read on each call, as the signatures of the config files and of the agents
    folder allow, and judged only when one of them has changed, so a Bot or an agent added,
    renamed or removed is in the next answer. The rows are made of the names this call read
    and of nothing else: a file read half written is wrong in one answer, and the next is
    right. What the reading raises is raised, and nothing is kept then."""
    global _IDS
    bots = load_memo.memoized(
        "crew_api.bot_names",
        crew_api_models.KiroCrewConfig.load,
        lambda config: tuple(config.agents),
    )
    agents = crew_api_models.list_agents()
    # The installed context's rules say which name is a secret. The owner's redaction setting
    # is no part of it: a check that leaves a name out runs in full.
    made_of = (
        bots,
        tuple((info.name, info.filename) for info in agents),
        context.governance_generation(),
    )
    kept = _IDS
    if kept is not None and kept[0] == made_of:
        return kept[1]
    degrades = context._redact_degrades()
    ids = {name for name in bots if crew_api_models.members_mod.is_dispatchable_member_name(name)}
    mask = crew_api_models._roster_mask
    ids.update(info.name for info in agents if crew_api_models._masked_row(info, mask) is not None)
    rows = [{"id": name} for name in ids]
    # Not kept when the baseline judged one in the place of the installed context
    # (``platform.context._scan_verdict``). A check that runs out of memory or stack answers
    # "a secret", so its name stays out until the names change, as in main's kept verdicts.
    if context._redact_degrades() == degrades:
        _IDS = (made_of, rows)
    return rows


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
