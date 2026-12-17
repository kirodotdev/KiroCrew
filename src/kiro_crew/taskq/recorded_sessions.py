"""What the durable task store keeps about a run after its run folder is pruned.

A subagent's run folder is pruned soon after it ends, while its task row stays; a
reader placing such a run reads the row through the subagent manager's registered
coordinator (:func:`kiro_crew.taskq.dependency.current_coordinator`).
"""

from __future__ import annotations

import logging

from .dependency import current_coordinator
from .model import KIND_SUBAGENT

logger = logging.getLogger(__name__)


def recorded_session_key(task_id: str) -> str | None:
    """The session key the registered coordinator's store accepted *task_id* under.

    For a subagent run that is the key of the session that spawned it, and the
    store keeps the row after the run's folder is pruned. None when no coordinator
    or store is registered, no row exists (an incognito run keeps none), or the
    read fails. Blocking.
    """
    coordinator = current_coordinator()
    store = None if coordinator is None else coordinator._store
    if store is None:
        return None
    try:
        record = store.get(task_id)
    except Exception:  # noqa: BLE001 - an unreadable row places nothing
        logger.debug("taskq: could not read task %s's session key", task_id, exc_info=True)
        return None
    return (
        (record.session_key or None)
        if record is not None and record.kind == KIND_SUBAGENT
        else None
    )


def task_store_open() -> bool:
    """Whether a registered coordinator holds a task store :func:`recorded_session_key` reads."""
    coordinator = current_coordinator()
    return coordinator is not None and coordinator._store is not None
