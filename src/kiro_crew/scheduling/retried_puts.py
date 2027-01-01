"""A ``put`` that names an id a schedule has already: the same write again, or ``conflict``.

A caller chooses the id (:mod:`.api`), so a retry after a lost answer is the same write. It
answers the first schedule only when that is the one asked for, rights included: a retry must
never quietly answer a schedule that holds more or fewer rights than its caller asked for.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from kiro_crew.scheduling import api

if TYPE_CHECKING:
    from kiro_crew.cron_service.model import CronJob


async def check(
    inbox: str,
    held: CronJob,
    asked: CronJob,
    *,
    follows: Any,
    rights_of: Callable[[CronJob], Any],
    pause_began: float | None,
) -> None:
    """Pass when *held*, the stored schedule with the id a retry names, is the one *asked*
    for (built, not stored): the same chat *inbox*, text, time rule, agents, kept pause and
    the rights *follows*. Else ``conflict``, which says nothing of *held*. *rights_of* reads
    the rights of a stored schedule from its grant, blocking and signing nothing, or None
    when they cannot be told (no key), which is ``conflict`` too."""
    from kiro_crew.scheduling.chat_wakes import PAUSE_PREFIX, time_rule  # it imports this

    conflict = api.Refused(api.CONFLICT, "That id names another schedule. Nothing was set.")
    if (
        held.target_session_key != inbox
        or held.message != asked.message
        or time_rule(held) != time_rule(asked)
        or list(held.creator_agents or ()) != list(asked.creator_agents or ())
        or held.name.startswith(PAUSE_PREFIX) != (pause_began is not None)
        or (pause_began is not None and held.created_ts != pause_began)
    ):
        raise conflict
    stored = await asyncio.to_thread(rights_of, held)
    if stored is None or stored != follows:
        raise conflict
