"""The memory mode an agent-created session is born with, and who may seed it.

``session_create`` and ``work_dispatch`` take an optional ``memory_mode``. Absent,
the child keeps the caller's mode, as it always has; present, it names one of
``execution_context.CONDUCTOR_MEMORY_MODES`` (only ``temporary``; incognito does not
fit conductor mode) and the child's execution record takes it through ``ExecutionContext.with_mode``, which only ever tightens. A caller that
creates sessions is persistent (an ephemeral caller is refused
``ephemeral_caller``), so the value narrows its mode.

A temporary session is not addressable (``ephemeral_target``): no
other session reads or steers it, and the session cannot close itself. Two things
are admitted to its creator alone. One delivery, so a dispatched worker can start
at all: the creator's first message, while the child has no message, no running
turn and no seed already claimed. That carries text INTO the private session;
nothing flows back out except what the worker itself reports. And a close
(``may_close_own_child``), so the creator can end what it opened and a failed
dispatch can undo the slot it just made.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.dashboard.session_control_parts.caller_access import SessionControlError
from kiro_crew.execution_context import CONDUCTOR_MEMORY_MODES


def requested_memory_mode(raw: object) -> str | None:
    """The mode a create asked for, ``None`` to keep the caller's, or a refusal."""
    if raw is None:
        return None
    if not isinstance(raw, str) or raw not in CONDUCTOR_MEMORY_MODES:
        raise SessionControlError(
            f"memory_mode must be {CONDUCTOR_MEMORY_MODES[0]!r} (omit it to keep your own mode)",
            code="invalid_memory_mode",
        )
    return raw


def is_creator_first_message(slot: Any, caller_key: str) -> bool:
    """Whether *caller_key* may seed its own ephemeral *slot* despite ``ephemeral_target``."""
    return (
        bool(caller_key)
        and getattr(slot, "memory_mode", "persistent") == "temporary"
        and getattr(slot, "_created_by", "") == caller_key
        and not getattr(slot, "messages", None)
        and not getattr(slot, "running", False)
        # A held delivery survives a restart in the queue; the claim does not.
        and not getattr(slot, "_queue", None)
        and not getattr(slot, "_creator_seed_claim", False)
    )


def claim_creator_seed(slot: Any) -> None:
    """Take the one seed *slot* admits, before the next suspension.

    Run right after ``authorize_target`` admitted the seed and with no ``await``
    between, so a second send finds the claim even while the first only queued (a
    paused crew holds the delivery with no message and no turn yet). The claim is
    not given back: a delivery that fails after it leaves a child its creator
    closes and dispatches again, never one a second text can enter.
    """
    slot._creator_seed_claim = True


def may_close_own_child(slot: Any, caller_key: str, operation: str) -> bool:
    """Whether *caller_key* closes its own private child *slot*.

    The creator only, and never the child itself: ``authorize_target`` still refuses
    a session closing itself as ``ephemeral_caller``, and every other caller stays
    refused ``ephemeral_target``.
    """
    return (
        operation == "close"
        and bool(caller_key)
        and getattr(slot, "memory_mode", "persistent") == "temporary"
        and getattr(slot, "key", "") != caller_key
        and getattr(slot, "_created_by", "") == caller_key
    )
