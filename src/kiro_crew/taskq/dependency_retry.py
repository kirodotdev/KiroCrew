"""The retry schedule a dependency scope follows when the server names no ``retry_at``.

Split out of ``dependency.py`` to keep that module under the file-line cap; callers
still import it from there (``kiro_crew.taskq.dependency.dependency_backoff``).
"""

from __future__ import annotations

from kiro_crew.recovery.policy import LayerPolicy, RecoveryPolicy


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
