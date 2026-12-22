"""Which of the user's own memory files a Claude Code session starts with.

Claude Code reads ``CLAUDE.md`` and ``rules/`` of its config directory when a session
starts and after a compaction, not when a file changes. So the files are read here just
before the session starts, and Crew leaves out its own copy only of one that has not
changed since (:func:`kiro_crew.steering_plan.claude_user_memory_stamps`).
"""

from __future__ import annotations

import asyncio
import logging
import os

logger = logging.getLogger(__name__)

#: A stalled disk must not hold a session start: past this, Crew sends its own copies.
_READ_TIMEOUT_S = 5.0


async def user_memory_at_start(work_dir: str | os.PathLike[str] | None) -> frozenset[str]:
    """The stamps of the user memory files a session about to start in *work_dir* loads.

    Read off the loop. Empty when they cannot be read in time.
    """
    from kiro_crew.steering_plan import claude_user_memory_stamps

    project = os.fspath(work_dir) if work_dir else None
    try:
        return frozenset(
            await asyncio.wait_for(
                asyncio.to_thread(claude_user_memory_stamps, project), timeout=_READ_TIMEOUT_S
            )
        )
    except (OSError, RuntimeError, asyncio.TimeoutError) as exc:
        logger.debug("claude user memory not read before the start: %s", type(exc).__name__)
        return frozenset()
