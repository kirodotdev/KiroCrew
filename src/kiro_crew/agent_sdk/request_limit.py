"""Kiro's per-user request limit gate, as application code reaches it.

The gate itself is ACP-layer state (``kiro_crew.acp.request_limit_gate``): the
session handle and the direct client admit each Kiro prompt to it, and the error
frame reader reports each throttle. What the rest of the gateway does with it, which
is install it, read its state, set a turn's priority and its hold row, and pace the
chat ladder, is re-exported here so no consumer names ``kiro_crew.acp``
(``scripts/check_agent_sdk_boundary.py``).

Not imported by the package ``__init__``; each consumer imports it where it needs it.
"""

from __future__ import annotations

from kiro_crew.acp.request_limit_gate import (
    PRIORITY_BACKGROUND,
    PRIORITY_INTERACTIVE,
    PRIORITY_NORMAL,
    active,
    bind,
    cool_remaining,
    cool_until_wall,
    install,
    paces,
    recovery_left,
    recovery_open,
    retry_delay,
    set_task_priority,
    set_task_wait_watch,
    snapshot,
    unbind,
    uninstall,
)

__all__ = [
    "PRIORITY_BACKGROUND",
    "PRIORITY_INTERACTIVE",
    "PRIORITY_NORMAL",
    "active",
    "bind",
    "cool_remaining",
    "cool_until_wall",
    "install",
    "paces",
    "recovery_left",
    "recovery_open",
    "retry_delay",
    "set_task_priority",
    "set_task_wait_watch",
    "snapshot",
    "unbind",
    "uninstall",
]
