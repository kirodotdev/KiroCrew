"""One bell note while ``agent.json`` cannot be used, so agents keep their last settings.

The rebuild keeps every spec it would build from the file (``CrewConfigUnreadable``), and
nothing else in the dashboard would say so. The heartbeat's config sync settles the note: it
rings once per problem and process, not again after the owner deletes it, and is removed once
the file is usable. It carries no ``key``: an agent can replace or dismiss any keyed note of
the ``system`` source.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from kiro_crew.notifications.bus import NotificationPayload
from kiro_crew.notifications.config_syntax_note import CHANNEL, SOURCE, _code_paths

logger = logging.getLogger(__name__)

#: The field that marks this note in the log. No agent or app can set it on its own note.
MARK = "agent_overrides_unusable"
#: The body this process last rang, so a note the owner deleted does not ring again.
_TOLD_ATTR = "_agent_overrides_told"


async def publish(state: Any) -> None:
    """Ring or remove the note. Called from the heartbeat's config sync. Never raises."""
    try:
        await _settle(state)
    except Exception:  # noqa: BLE001 -- the next sync tries again
        logger.debug("agent overrides note: not settled", exc_info=True)


async def _settle(state: Any) -> None:
    from kiro_crew.unusable_agent_settings import unusable_agent_overrides

    problem = await asyncio.to_thread(unusable_agent_overrides)
    body = None
    if problem is not None:
        body = _code_paths(
            f"{problem}.\n\nUntil then the worker, conductor and other agents keep the settings "
            "they were last built with. After you fix the file, restart Kiro Crew.",
            (Path(problem.path),),
        )
    current = False
    for note in list(getattr(state, "_notification_log", ())):
        if note.get("source") != SOURCE or note.get(MARK) is not True:
            continue
        if body is not None and note.get("body") == body:
            current = True
        elif not await state.delete_notification(note["ts"]):
            return  # Not written: the next sync tries again.
    if getattr(state, _TOLD_ATTR, None) == body:
        return
    stored: bool | None = True
    if current:
        # Held in memory, but this process has not seen it stored: a restart reads the file.
        stored = await state._rewrite_notifications_async()
    elif body is not None:
        state.notification_bus.push(
            NotificationPayload(
                source=SOURCE,
                channel=CHANNEL,
                priority="critical",
                title="agent.json cannot be used, so some agents are not updated",
                body=body,
                meta={MARK: True},
            )
        )
        persisted = state.last_notification_persist
        stored = await persisted if persisted is not None else True
    if stored is not False:
        # Told only once it is stored: until then the next sync writes it again.
        setattr(state, _TOLD_ATTR, body)
