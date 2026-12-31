"""Where a new chat that named no workspace runs: its Bot's workspace.

A route that makes a chat for the owner and names a Bot does not resolve the Bot's
workspace itself: it mints the slot with ``workspace=None`` and the chat's first turn
takes it here, once, with the dispatch lock held and before the turn reads its bindings.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import logger
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn


def _bot_place(agent: str, agent_kind: str) -> tuple[str, str] | None:
    """The workspace and the directory of the Bot *agent* names, or ``None`` when it
    names a template. Reads files: off the loop."""
    from kiro_crew.config.loader import KiroCrewConfig, _resolve_agent_selection
    from kiro_crew.dashboard.handlers.members import _member_workspace_project

    cfg = KiroCrewConfig.load()
    record, alias, _, _ = _resolve_agent_selection(cfg, agent, selection_kind=agent_kind)
    return None if record is None else _member_workspace_project(cfg, alias)


async def take_bot_workspace(turn: _ChatTurn) -> None:
    """Put *turn*'s new chat in its Bot's workspace, when nothing chose one.

    A directory the chat already has stays (a conversation made with ``crew``). A chat
    whose first turn runs no Bot stays in the default workspace from then on.
    """
    slot = turn.slot
    if slot._workspace_from_bot is not True:
        return
    place = None
    if slot.agent and not slot._app:
        before = (slot.agent, slot.agent_kind)
        try:
            place = await asyncio.to_thread(_bot_place, *before)
        except Exception:  # noqa: BLE001 - the turn reads the same config next and answers it
            logger.warning("the workspace of slot %s's Bot was not read", slot.key, exc_info=True)
            return
        if slot._workspace_from_bot is not True or (slot.agent, slot.agent_kind) != before:
            return
    slot._workspace_from_bot = False
    if place is None:
        return
    slot.workspace, project = place
    slot.project = slot.project or project
    slot._dirty = True
    turn.state.push_slots_update()
