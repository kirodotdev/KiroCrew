"""Shutdown timing budgets shared by the gateway daemon and its supervisor.

These constants exist in a dependency-free leaf module for one reason: the
supervisor's SIGTERM→SIGKILL grace period MUST cover the daemon's own graceful
shutdown budget. As independent literals in two files they can drift into an
*inverted* pair (grace < drain) — the supervisor then SIGKILLs the daemon while
it is still inside its own drain window, so ``pool.shutdown_all()`` never runs
and every restart with attached stubs ends in a hard kill.

Deriving the grace period from the daemon's budget here makes that inversion
unrepresentable: raising the drain window automatically raises the grace.

``gatewayd`` cannot own these values because ``manager`` must not import it
(``gatewayd`` already imports ``manager``, so the dependency only runs one way).
"""

from __future__ import annotations

#: How long ``gatewayd`` lets IN-FLIGHT tool calls finish after ``stop_event``
#: fires, before cancelling whatever is left. Bounded because a wedged backend
#: must never block a restart indefinitely.
DRAIN_SECS = 10.0

#: Deadline handed to ``BackendPool.shutdown_all()`` — the per-backend
#: SIGTERM→SIGKILL budget, applied to every pooled backend concurrently.
POOL_SHUTDOWN_SECS = 5.0

#: How long a clean stop then waits, in all, for its per-chat copies' scope stops
#: (``per_chat_copy.finish_scope_stops``). Normally nothing is pending: a copy whose
#: last process ended has its scope collected by systemd and the stop returns at
#: once. A browser in a scope gets SIGTERM from the stop and exits well inside this;
#: a unit still live after it is written to the record, so the next gatewayd's boot
#: reap stops it and nothing is lost by keeping the wait short.
COPY_SCOPE_STOPS_SECS = 5.0

#: Headroom on top of the two phases above: signal delivery, event-loop
#: wakeups, the hot-key flush, socket unlink and flock release.
SIGNAL_MARGIN_SECS = 5.0

#: Total wall-clock a clean ``gatewayd`` shutdown may take. The supervisor
#: (:mod:`kiro_crew.mcp_gateway.manager`) waits at least this long after
#: SIGTERM before escalating to SIGKILL, so a daemon that is shutting down
#: correctly is never killed mid-drain.
TOTAL_SHUTDOWN_BUDGET_SECS = DRAIN_SECS + POOL_SHUTDOWN_SECS + SIGNAL_MARGIN_SECS


def copy_scope_stops_secs() -> float:
    """What the supervisor adds to its SIGTERM->SIGKILL wait, read per call.

    ``0.0``; with the runtime fabric on, :data:`COPY_SCOPE_STOPS_SECS`, the
    per-chat copies' scope stops, a phase only the fabric's clean stop has.
    """
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415

    return COPY_SCOPE_STOPS_SECS if runtime_fabric_on() else 0.0
