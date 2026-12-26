"""Which of the user's steering files a Claude Code session loads itself at its start.

Claude Code reads ``~/.claude/rules`` when a session starts and after a compaction, not
when a file changes. So the files are read here just
before the session starts, and Crew leaves out its own copy only of one that has not
changed since (:func:`kiro_crew.steering_plan.claude_user_memory_stamps`).
"""

from __future__ import annotations

import asyncio
import logging
import os

logger = logging.getLogger(__name__)


async def user_memory_at_start(work_dir: str | os.PathLike[str] | None) -> frozenset[str]:
    """The stamps of the user memory files a session about to start in *work_dir* loads.

    Read off the loop. Empty when they cannot be read in time: Crew then sends its copies.
    The session keeps them while it lives, so only as many as fit in
    ``LEFT_OUT_MAX_BYTES``: Crew sends its copy of the rest.
    """
    from kiro_crew.essential_delivery import LEFT_OUT_MAX_BYTES
    from kiro_crew.steering_plan import claude_user_memory_stamps

    project = os.fspath(work_dir) if work_dir else None
    try:
        stamps = await asyncio.to_thread(claude_user_memory_stamps, project)
    except (OSError, RuntimeError) as exc:
        logger.debug("claude user memory not read before the start: %s", type(exc).__name__)
        return frozenset()
    kept: list[str] = []
    room = LEFT_OUT_MAX_BYTES
    # By path, so the next start of an unchanged folder keeps the same ones.
    for stamp in sorted(stamps, key=lambda stamp: str(stamps[stamp])):
        room -= len(stamp.encode("utf-8", "surrogatepass")) + 1
        if room < 0:
            logger.info("claude user rules: %d more are sent by Crew", len(stamps) - len(kept))
            break
        kept.append(stamp)
    return frozenset(kept)
