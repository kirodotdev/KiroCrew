"""Whether a session's reasoning effort is pinned at spawn, which keeps it off the warm pool.

``_get_or_create_impl`` asks ``_crew_pins_effort`` before it claims a warm-pool provider:
a crew's pinned effort and the owner's per-task-kind effort are applied once, at spawn,
through the factory, and a warm claim never re-pushes them, so a pinned session
cold-starts instead.

The ``self``-first function here is a ``SessionAllocationService`` member, bound by name
on the class. This module never imports :mod:`kiro_crew.session_allocation` at run time.

Instance fields read: ``_deps``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.session_allocation import SessionAllocationService


async def _crew_pins_effort(
    self: SessionAllocationService,
    agent: str | None,
    crew_agent: object,
    task_kind: object = None,
) -> bool:
    """True when the crew this session runs as, or the task kind the caller
    named, pins a reasoning effort.

    Read off the event loop: ``load_config`` parses (and deep-copies, even on
    a cache hit) the whole config, which is not work to do inline. Only the
    warm-pool decision calls this, so the cost lands once per cold start
    rather than once per turn, and never on a session that was already
    skipping the pool for a cheaper reason.

    Failure answers False: the session may still take a pooled process. An
    unreadable config must not stop a session from starting, and pooling it is
    only wrong for a crew that pins an effort, which is exactly what could not
    be read.
    """
    try:
        config = await asyncio.to_thread(self._deps.load_config)
        crew = crew_agent if isinstance(crew_agent, str) else None
        kind = task_kind if isinstance(task_kind, str) else None
        # An owner's per-kind effort is applied the same way a crew's pin is:
        # at spawn, through the factory. A warm claim never re-pushes it.
        return bool(config.crew_pinned_effort(agent, crew) or config.agent.task_kind_effort(kind))
    except Exception:
        self._deps.logger.warning(
            "Could not read the crew effort pin for agent=%r; pooling as before",
            agent,
            exc_info=True,
        )
        return False
