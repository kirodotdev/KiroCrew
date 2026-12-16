"""Build the dependency coordinator from an ``AgentConfig``.

Split out of ``dependency.py`` to keep that module under the file-line target; it is
still imported from there (``kiro_crew.taskq.dependency.coordinator_from_config``).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from kiro_crew.recovery.policy import RecoveryPolicy

from .dependency import (
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_WAIT_DEADLINE_SECS,
    DEFAULT_WAKE_PER_TICK,
    DEFAULT_WAKE_SPACING_SECS,
    DependencyCoordinator,
    dependency_backoff,
)
from .store import TaskStore


def coordinator_from_config(
    store: TaskStore | None,
    agent_config: Any,
    *,
    capacity: Callable[[], int] | None = None,
    on_wake: Callable[[str], None] | None = None,
    wake_through: Callable[[str, int | None], bool] | None = None,
    on_fail: Callable[[str, str], None] | None = None,
    clock: Callable[[], float] = time.time,
) -> DependencyCoordinator:
    """Build a coordinator from an ``AgentConfig``: the ``dependency_*`` keys and
    the shared ``recovery_backoff_*`` schedule."""

    def _get(name: str, default: Any) -> Any:
        return getattr(agent_config, name, default)

    schedule = RecoveryPolicy.from_config(SimpleNamespace(agent=agent_config))
    return DependencyCoordinator(
        store,
        clock=clock,
        backoff=dependency_backoff(schedule),
        max_attempts=_get("dependency_max_attempts", DEFAULT_MAX_ATTEMPTS),
        wait_deadline_secs=_get("dependency_wait_deadline_secs", DEFAULT_WAIT_DEADLINE_SECS),
        wake_per_tick=_get("dependency_wake_per_tick", DEFAULT_WAKE_PER_TICK),
        wake_spacing_secs=_get("dependency_wake_spacing_secs", DEFAULT_WAKE_SPACING_SECS),
        capacity=capacity,
        on_wake=on_wake,
        wake_through=wake_through,
        on_fail=on_fail,
    )


__all__ = ["coordinator_from_config"]
