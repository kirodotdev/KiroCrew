"""The recommendations side of a Heartbeat wake: open the wake's ask.

Recommendations have no trigger of their own. The Heartbeat's recommendation hook
(``heartbeat_hooks.after_gate``) calls :func:`after_gate` once per fire whose wake
gate passed, before the wake's prompt is built; this opens the ask that admits the
Bot's ``recommendation_propose`` call for that wake
(:func:`kiro_crew.member_recommendations.open_ask`, which also spaces asks and
holds the daily and open caps). It adds nothing to the wake's prompt: the tool's
own description says when to call it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew import member_goals
from kiro_crew import member_recommendations as store

logger = logging.getLogger(__name__)


async def after_gate(
    state: Any,
    *,
    slug: str,
    member: str,
    slot_key: str,
    rec: dict[str, Any],
    changes: tuple[str, ...],
) -> None:
    """Open this wake's ask while the preview and the Bot's Heartbeat are on. Total.

    A Bot whose agent does not mount the Bot MCP could not answer, so it is never asked.
    """
    del state, slot_key, changes  # The ask needs only the Bot; the hook passes the rest.
    from kiro_crew.edition_locks import preview_on
    from kiro_crew.member_mate_tools import member_has_mate_tools

    try:
        if not preview_on(store.PREVIEW):
            return
        if not (rec.get("schedules") or {}).get(member_goals.CADENCE_HEARTBEAT):
            return
        if not await asyncio.to_thread(member_has_mate_tools, member):
            return
        await asyncio.to_thread(store.open_ask, slug, member)
    except Exception:
        logger.warning("recommendation ask for %r could not be opened", slug, exc_info=True)
