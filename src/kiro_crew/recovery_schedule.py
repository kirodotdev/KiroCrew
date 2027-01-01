"""The process recovery ladder follows ``agent.recovery_backoff_*`` live.

:mod:`kiro_crew.recovery` imports no config (the MCP stub depends on it), so the
two keys are pushed into it from outside: the gateway calls
``recovery.ladder.configure_default_ladder`` at boot, and
:func:`follow_recovery_schedule` subscribes the same call to a saved change of
either key. Each call swaps the new schedule onto the one process ladder and
keeps the failure counts already recorded, so the next retry of every layer
waits on it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.config.live import ConfigChange, Subscription

#: The two keys the process ladder's schedule is derived from.
RECOVERY_SCHEDULE_PATHS: tuple[str, ...] = (
    "agent.recovery_backoff_base_secs",
    "agent.recovery_backoff_max_secs",
)


def _apply_recovery_schedule(change: ConfigChange) -> None:
    from kiro_crew.recovery.ladder import configure_default_ladder

    configure_default_ladder(change.new)


def follow_recovery_schedule() -> Subscription:
    """Subscribe the process ladder to :data:`RECOVERY_SCHEDULE_PATHS` on the process watcher."""
    from kiro_crew.config import live

    return live.subscribe(
        *RECOVERY_SCHEDULE_PATHS, callback=_apply_recovery_schedule, name="recovery.ladder"
    )
