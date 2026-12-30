"""The approval mode the owner's fork of a chat opens on.

``POST /api/chat/slots/{slot}/fork`` asks :func:`fork_start_mode` before it forks. When
that answers Trust, :func:`fork_mode_stamp` gives the child Trust inside ``fork_slot``'s
birth window, and :func:`fork_mode_saved` writes the kept-chats record inside the fork,
before its last deleted-source check. A record the disk refused takes the Trust back
and fails the fork (:class:`ForkModeNotSaved`), so no fork is answered ok holding a
Trust a restart would drop.

Only one mode is carried: a Trust the machine owner set on the source themselves
(``_trust_owner_set``), not a card-scoped one, on the owner's own browser fork. Every
other fork opens on Normal: Reads (no record says who turned it on), Approve for me,
YOLO, a posture the source inherited from the agent that created it, a Shared Crew
teammate's fork, a relayed pane's, a crewmate's chat, and the New chat default
(``dashboard.default_approval_mode``). The ``approval_modes`` policy still applies.
The seed is ``slot_approval_seed.seed_slot_approval`` under the SEL caller
``chat_fork_mode``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)


class ForkModeNotSaved(Exception):
    """The kept-chats record for a fork's carried Trust could not be written."""


def carries_trust(source: Any) -> bool:
    """Whether *source* holds a Trust the owner set themselves, which a fork takes."""
    return (
        getattr(source, "_trust", False) is True
        and getattr(source, "_trust_owner_set", False) is True
        and getattr(source, "_trust_card_scoped", False) is not True
        and getattr(source, "_posture_inherited", False) is not True
    )


async def fork_start_mode(request: Any, source: Any, cfg: Any, execution: Any) -> str:
    """``"trust"`` when the owner's fork of *source* opens on Trust, else ``""``.

    *execution* is the source's selection. Never raises: a failed read leaves the
    fork on Normal.
    """
    from kiro_crew.dashboard import chat_default_mode as start
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    try:
        # The machine owner's own browser only; a relayed pane gives no standing grant.
        if not start._owner_browser_request(request) or relayed_by_pane(request):
            return ""
        from kiro_crew.dashboard.crewmate_approval import crewmate_name_for

        # A crewmate's chat takes its mode from its Profile.
        if crewmate_name_for(cfg, execution):
            return ""
        from kiro_crew.approval_mode_policy import (
            clamp_session_mode,
            ensure_resolved,
            verdict_pending,
        )

        if verdict_pending():
            # A ceiling is being installed: its passing deny is not the answer.
            await asyncio.to_thread(ensure_resolved)
        if not carries_trust(source) or clamp_session_mode("trust") != "trust":
            return ""
        return "trust"
    except Exception:
        logger.warning("Could not read the approval mode to fork %s on", source.key, exc_info=True)
        return ""


def fork_mode_stamp(state: Any, source: Any) -> Callable[[Any], None]:
    """A ``fork_slot`` stamp that gives the child Trust before it is published.

    Every check runs again here, at the act: *source* must still carry the owner's
    Trust, and a child that already holds a mode the owner picked on it is left alone.
    """

    def _stamp(child: Any) -> None:
        if not carries_trust(source):
            return
        if getattr(child, "_mode_own_pick", False) is True:
            return
        from kiro_crew.dashboard.slot_approval_seed import seed_slot_approval

        # Carried only from the owner's own Trust (carries_trust). Its own caller, so
        # the security event log tells a fork carry from a New chat default.
        seed_slot_approval(state, child, "trust", caller="chat_fork_mode", owner_set=True)

    return _stamp


def fork_mode_saved(state: Any) -> Callable[[Any], Awaitable[None]]:
    """A ``fork_slot`` save step: write the kept-chats record for the child's Trust.

    Raises :class:`ForkModeNotSaved` after taking the Trust back when the disk
    refused the record, so the fork fails instead of being answered ok.
    """

    async def _saved(child: Any) -> None:
        if getattr(child, "_trust", False) is not True:
            return
        from kiro_crew.dashboard.chat_trust_restart import record_acknowledged

        if await asyncio.to_thread(record_acknowledged, state):
            return
        from kiro_crew.dashboard.slot_approval_seed import tighten_slot_approval

        tighten_slot_approval(state, child, "normal", caller="chat_fork_mode")
        raise ForkModeNotSaved(child.key)

    return _saved


def chain_stamps(
    first: Callable[[Any], None] | None, second: Callable[[Any], None]
) -> Callable[[Any], None]:
    """One ``fork_slot`` stamp that runs *first* (when given), then *second*."""

    def _stamp(child: Any) -> None:
        if first is not None:
            first(child)
        second(child)

    return _stamp
