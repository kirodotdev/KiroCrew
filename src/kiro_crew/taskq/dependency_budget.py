"""A dependency scope's retry budget: its backoff schedule and its give-up bounds.

The defaults :class:`~kiro_crew.taskq.dependency.DependencyCoordinator` is built
with, the backoff a scope follows when no server ``retry_at`` is stated, and the
infrastructure scopes whose budget is the wall-clock deadline alone.

``kiro_crew.taskq.dependency`` stays the import path of every name here.
"""

from __future__ import annotations

from kiro_crew.recovery.policy import LayerPolicy, RecoveryPolicy

# Defaults mirror ``agent.dependency_*`` in ``config/sections_agent.py``.
DEFAULT_MAX_ATTEMPTS = 20


def dependency_backoff(policy: RecoveryPolicy | None = None) -> LayerPolicy:
    """The retry schedule a scope without a server ``retry_at`` follows.

    The shared recovery schedule (``agent.recovery_backoff_*``: capped
    exponential backoff with equal jitter) with no layer specialisation -- a
    dependency probe retries on the ladder's clock, never on a schedule of its
    own. ``None`` takes the ladder's defaults.
    """
    base = policy if policy is not None else RecoveryPolicy()
    return LayerPolicy(
        layer="dependency",
        trigger="dependency scope retry with no server retry_at",
        max_attempts=1,
        base_secs=base.base_secs,
        max_secs=base.max_secs,
        jitter=base.jitter,
    )


#: Scopes whose retry budget is the WALL-CLOCK deadline alone, never the probe
#: count: an outage of our own infrastructure (the MCP gateway daemon, its
#: spawn gate) is survived for ``dependency_wait_deadline_secs``, one probe per
#: backoff step for the whole scope. Twenty probes at a 2 s cadence would fail
#: every waiter a minute into a twenty-minute outage the deadline was sized
#: for; a remote provider's budget stays probe-counted because its failures
#: are the provider's answer, not our own outage.
INFRA_SCOPE_PREFIXES: tuple[str, ...] = ("mcp_gateway:",)


def is_infra_scope(scope: str) -> bool:
    """Whether *scope* is one of our own infrastructure scopes (deadline-bounded)."""
    return str(scope or "").startswith(INFRA_SCOPE_PREFIXES)


DEFAULT_WAIT_DEADLINE_SECS = 3600.0
DEFAULT_WAKE_PER_TICK = 0  # 0 = the current effective admission capacity
DEFAULT_WAKE_SPACING_SECS = 1.0
