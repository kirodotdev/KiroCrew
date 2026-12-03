"""What a fork carries of its parent's pinned memory.

A pin names a record of one store, so a forked chat keeps the parent's pins only when
both chats are bound to the same store; any other child starts with none. Called by
:func:`kiro_crew.dashboard.chat_fork.fork_slot` (the one copy both the Fork route and
``session_fork`` run) once the child's birth save has written its transcript.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew import pinned_memory as pm

logger = logging.getLogger(__name__)


def carry_pins(log: Any, parent_key: str, child_key: str) -> bool:
    """Copy the parent's pins into the child's metadata line when both are bound to one store.

    Both chats go through :func:`kiro_crew.pinned_memory.chat_binding`, so a child the
    pin code may not serve (another store, a channel chat, a temporary chat) starts
    with none. A child whose metadata line cannot keep them all gets the most recently
    pinned that fit. Returns whether pins were copied. Never raises: the fork stands
    without them, and the parent keeps its own.
    """
    try:
        parent = pm.chat_binding(parent_key, log)
        child = pm.chat_binding(child_key, log)
        pins = pm.load(parent_key, log)
        if not pins.pins or pins.store != parent.store or child.store != parent.store:
            return False
        metadata, readable = log.get_metadata_status(child_key)
        if not readable or not isinstance(metadata, dict):
            return False
        pins = pm.newest_that_fit_header(metadata, pins)
        if pins.pins and pm.save(child_key, pm.Pins(), pins, log, binding=child, check_room=True):
            return True
        logger.warning("chat_fork: pinned memory not carried to %s", child_key)
    except (pm.Refused, pm.HeaderFull):
        return False
    except Exception:
        logger.warning("chat_fork: pinned memory not carried to %s", child_key, exc_info=True)
    return False
