"""The approval mode a person's fork of a chat opens on.

``POST /api/chat/slots/{slot}/fork`` asks :func:`fork_start_mode` before it forks and
gives the child that mode through :func:`fork_mode_stamp`, inside ``fork_slot``'s
birth window: the child is published and saved already holding it, so no pick made
on the child afterwards can be overtaken by the seed.

A fork never holds more than its source. It takes only a mode the owner picked on the
source chat themselves:

* Trust the owner set (``_trust_owner_set``), not a card-scoped one;
* Reads the owner picked (``_mode_own_pick``, which only an owner's own pick marks).

Anything else forks to Normal: a posture the source inherited from the agent that
created it, a Reads an app, a cron or a code channel set, Approve for me, YOLO, and the
New chat default (``dashboard.default_approval_mode``). The gate is
``chat_default_mode``'s: the machine owner's own browser request or an admitted Shared
Crew teammate's, never through a relayed instance pane, never a crewmate's chat, and
within the ``approval_modes`` policy. The seed itself is
``slot_approval_seed.seed_slot_approval`` under the SEL caller
``chat_default_mode.SEED_CALLER``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


def carried_mode(source: Any) -> str:
    """The mode the owner picked on *source* that a fork of it takes, else ``""``."""
    if getattr(source, "_posture_inherited", False) is True:
        return ""
    if getattr(source, "_trust", False) is True:
        owner_set = getattr(source, "_trust_owner_set", False) is True
        return "trust" if owner_set and not getattr(source, "_trust_card_scoped", False) else ""
    if getattr(source, "_trust_reads", False) is True:
        return "trust_reads" if getattr(source, "_mode_own_pick", False) is True else ""
    return ""


async def fork_start_mode(request: Any, source: Any, cfg: Any, execution: Any) -> tuple[str, str]:
    """The mode a person's fork of *source* opens on, and the teammate forking it.

    Returns ``("", "")`` when the fork stays on Normal. *execution* is the source's
    selection. Never raises: a failed read leaves the fork on Normal.
    """
    from kiro_crew.dashboard import chat_default_mode as start
    from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane

    try:
        owner = start._owner_browser_request(request)
        teammate = "" if owner else start._teammate_seeder(request, source)
        # A relayed pane gives no standing grant (instance_pane_marker).
        if not (owner or teammate) or relayed_by_pane(request):
            return "", ""
        from kiro_crew.dashboard.crewmate_approval import crewmate_name_for

        # A crewmate's chat takes its mode from its Profile.
        if crewmate_name_for(cfg, execution):
            return "", ""
        from kiro_crew.approval_mode_policy import (
            clamp_session_mode,
            ensure_resolved,
            verdict_pending,
        )

        if verdict_pending():
            # A ceiling is being installed: the source's flags read its passing deny.
            await asyncio.to_thread(ensure_resolved)
        mode = carried_mode(source)
        if not mode or clamp_session_mode(mode) != mode:
            return "", ""
        return mode, teammate
    except Exception:
        logger.warning("Could not read the approval mode to fork %s on", source.key, exc_info=True)
        return "", ""


def fork_mode_stamp(
    state: Any, request: Any, source: Any, mode: str, teammate: str
) -> Callable[[Any], None]:
    """A ``fork_slot`` stamp that seeds the child with *mode* before it is published.

    *source* is read again at the stamp: a source lowered while the fork ran gives the
    child nothing, so the child never holds more than the source does by then.
    """
    from kiro_crew.dashboard import chat_default_mode as start

    def _stamp(child: Any) -> None:
        if carried_mode(source) != mode:
            return
        if teammate and not start._still_acting(request, child):
            return
        from kiro_crew.dashboard.slot_approval_seed import seed_slot_approval

        seed_slot_approval(
            state,
            child,
            mode,
            caller=f"{start.SEED_CALLER}:{teammate}" if teammate else start.SEED_CALLER,
            # Carried only from the owner's own Trust (carried_mode).
            owner_set=mode == "trust",
        )

    return _stamp


def chain_stamps(
    first: Callable[[Any], None] | None, second: Callable[[Any], None]
) -> Callable[[Any], None]:
    """One ``fork_slot`` stamp that runs *first* (when given), then *second*."""

    def _stamp(child: Any) -> None:
        if first is not None:
            first(child)
        second(child)

    return _stamp
