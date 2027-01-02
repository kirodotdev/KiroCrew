"""What a Bot's chat loses and keeps when its conversation is dropped for an empty one.

Two callers drop it: Fresh start on the dashboard (``members_thread_turns``) and a restart
on the Crew API that asks for a new conversation (``crew_api_owner_bot_new_conversation``).
The transcript stays in both, so the owner still reads the earlier messages.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any


class PauseNotSaved(Exception):
    """The pause file could not be saved, so nothing was cleared."""


async def without_resume(name: str, clear: Callable[[], Awaitable[bool]]) -> bool:
    """Run *clear* for the chat *name*; a paused Bot stays paused.

    Resume must not continue the Bot's own stopped turn on the conversation *clear* drops;
    its workers keep theirs. That turn is let go before the clear, and put back when the
    clear did not land. Raises :class:`PauseNotSaved` before anything is cleared.
    """
    from kiro_crew import crew_pause

    if not crew_pause.root_paused(name):
        return await clear()
    with crew_pause.continuing(name):
        released: dict[str, dict[str, Any]]
        try:
            released = await asyncio.to_thread(crew_pause.release, name)
        except OSError as exc:
            raise PauseNotSaved(name) from exc
        cleared = False
        try:
            cleared = await clear()
        finally:
            if released and not cleared:
                await asyncio.to_thread(crew_pause.rehold, name, released)
        return cleared


def reset_time() -> str:
    """Now, as :func:`record_reset` takes it: read it before the clear."""
    return datetime.now(timezone.utc).isoformat()


async def record_reset(slug: str, member: str | None, reset_at: str) -> bool:
    """Write the "earlier conversation" line to the Bot's log; whether it was saved.

    The roster serves it back, so the dashboard folds the earlier messages after a reload too.
    """

    def emit() -> bool:
        from kiro_crew import eventlog_hooks
        from kiro_crew.eventlog.types import MEMBER_RESET

        return eventlog_hooks.emit(slug, member, MEMBER_RESET, {"reset_at": reset_at})

    return await asyncio.to_thread(emit)
