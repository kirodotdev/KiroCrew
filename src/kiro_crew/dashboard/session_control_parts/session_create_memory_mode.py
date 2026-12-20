"""The memory mode an agent-created session is born with, and who may seed it.

``session_create`` and ``work_dispatch`` take an optional ``memory_mode``. Absent,
the child keeps the caller's mode, as it always has; present, it names one of
``execution_context.MEMORY_MODES`` and the child's execution record takes it
through ``ExecutionContext.with_mode``, which only ever tightens. A caller that
creates sessions is persistent (an ephemeral caller is refused
``ephemeral_caller``), so every value narrows or keeps its mode.

An incognito or temporary session is not addressable (``ephemeral_target``): no
other session reads, steers or stops it. One delivery is admitted, so a dispatched
worker can start at all: its creator's first message, while the child has no
message and no running turn. That carries text INTO the private session; nothing
flows back out except what the worker itself reports.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError
from kiro_crew.execution_context import MEMORY_MODES


def requested_memory_mode(raw: object) -> str | None:
    """The mode a create asked for, ``None`` to keep the caller's, or a refusal."""
    if raw is None:
        return None
    if not isinstance(raw, str) or raw not in MEMORY_MODES:
        raise SessionControlError(
            f"memory_mode must be one of {list(MEMORY_MODES)}", code="invalid_memory_mode"
        )
    return raw


def is_creator_first_message(slot: Any, caller_key: str) -> bool:
    """Whether *caller_key* may seed its own ephemeral *slot* despite ``ephemeral_target``."""
    return (
        bool(caller_key)
        and getattr(slot, "_created_by", "") == caller_key
        and not getattr(slot, "messages", None)
        and not getattr(slot, "running", False)
    )
