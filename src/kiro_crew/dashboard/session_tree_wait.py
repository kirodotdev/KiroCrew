"""Waiting, off the loop, for the crew log's session tree after a gateway restart.

The restore lists chats before whole logs are read
(:mod:`kiro_crew.crew_log.session_tree_projection_seed`). Work that needs the whole tree,
and must not be dropped or answered from half of it, waits here.
"""

from __future__ import annotations

import asyncio
from typing import Any

_waits: "dict[asyncio.AbstractEventLoop, asyncio.Task[None]]" = {}


async def wait_for_session_tree() -> None:
    """Return once the session tree's seed is over. Off the loop; a seeded tree costs nothing.

    ONE worker thread however many callers wait: the seed can take half a minute, and a
    blocked thread per caller would use up the pool other requests' disk reads run on.
    """
    from kiro_crew.crew_log import emit as crew_log_emit

    if not crew_log_emit.enabled():
        return
    from kiro_crew.crew_log.session_tree_projection import projection

    tree = projection()
    if tree.seeded_for_current_store and not tree.seed_retry_due:
        return
    loop = asyncio.get_running_loop()
    held = _waits.get(loop)
    if held is not None and not held.done():
        task = held
    else:
        task = loop.create_task(asyncio.to_thread(tree.ensure_seeded))
        _waits[loop] = task
        task.add_done_callback(
            lambda done: _waits.pop(loop, None) if _waits.get(loop) is done else None
        )
    # Shielded: a cancelled caller must not cancel the wait of the others.
    await asyncio.shield(task)


async def wait_for_creators(state: Any) -> None:
    """:func:`wait_for_session_tree`, then confirm every creator a restore left open.

    The tree's own announcement confirms them too, but can come after this caller resumes.
    """
    from kiro_crew.dashboard.session_control_parts.session_revive import (
        reconfirm_restored_creators,
    )

    await wait_for_session_tree()
    reconfirm_restored_creators(state)
