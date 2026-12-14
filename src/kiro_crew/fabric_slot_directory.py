"""The runtime fabric's slot caps (:mod:`kiro_crew.dashboard.state_parts.slot_directory`).

Loaded only with the switch on; each function is reached through the seam of the
slot_directory function it stands in for.
"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from kiro_crew import limits_off
from kiro_crew.config.sections_defaults import FABRIC_MAX_PER_CREATOR
from kiro_crew.config.sections_limits import MAX_PER_CREATOR_MAX, MAX_PER_CREATOR_MIN
from kiro_crew.dashboard.state import (
    MAX_PER_CREATOR_SETTING,
    MAX_SLOTS_PER_CREATOR,
)

logger = logging.getLogger("kiro_crew.dashboard.state")

#: Set by :func:`fresh_creator`'s callable for the ``get_or_create_slot`` call it makes.
_FRESH: contextvars.ContextVar[bool] = contextvars.ContextVar("crew_log_fresh", default=False)


def fresh_creator(state: Any) -> Callable[..., Any]:
    """``state.get_or_create_slot`` for a new-chat or session-create path: a key that
    call mints is marked ``_crew_log_fresh``, so its first predecessor read answers
    from the store's empty answer instead of listing it."""

    def create(*args: Any, **kwargs: Any) -> Any:
        token = _FRESH.set(True)
        try:
            return state.get_or_create_slot(*args, **kwargs)
        finally:
            _FRESH.reset(token)

    return create


def fresh_minter(state: Any) -> Any:
    """*state* for a new-chat path's ``get_or_create_slot`` call: that attribute is
    :func:`fresh_creator`'s callable, so the handler keeps main's call."""
    return SimpleNamespace(get_or_create_slot=fresh_creator(state))


def fresh_requested() -> bool:
    """Whether the running ``get_or_create_slot`` came from :func:`fresh_creator`."""
    return _FRESH.get()


def lifted_live_slot_cap(ceiling: int) -> int:
    """*ceiling*, or ``limits_off.UNLIMITED`` while the count is lifted, which it is by
    default where chats share (``limits_off.LIVE_SLOTS``). An idle slot costs megabytes
    and a running turn is admitted by the agent budget, so the count only guards memory.
    """
    return limits_off.UNLIMITED if limits_off.lifted(limits_off.LIVE_SLOTS) else ceiling


def fabric_max_slots_per_creator() -> int:
    """Main's per-creator cap, or the fabric's raised default where chats share and the
    owner stored no number. An unreadable or non-integer value reads as the default."""
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        snap = live.snapshot()
        cap = (snap if snap is not None else KiroCrewConfig.load()).session.max_per_creator
    except Exception:  # noqa: BLE001 -- a cap is not worth failing a create over
        logger.warning(
            "could not read %s; using the default of %d",
            MAX_PER_CREATOR_SETTING,
            MAX_SLOTS_PER_CREATOR,
            exc_info=True,
        )
        cap = MAX_SLOTS_PER_CREATOR
    if isinstance(cap, bool) or not isinstance(cap, int):
        cap = MAX_SLOTS_PER_CREATOR
    cap = limits_off.unless_unshared(MAX_PER_CREATOR_SETTING, FABRIC_MAX_PER_CREATOR, cap)
    return max(MAX_PER_CREATOR_MIN, min(MAX_PER_CREATOR_MAX, cap))


def creator_cap_lifted() -> bool:
    """Whether the per-creator cap is lifted; an owner's own number holds even then."""
    return limits_off.lifted_unless_set(limits_off.SESSIONS_PER_CREATOR, MAX_PER_CREATOR_SETTING)
