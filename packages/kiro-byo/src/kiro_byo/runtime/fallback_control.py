"""Runtime fallback transition, independent of the ACP host.

Decision supplies already eligible candidates. This driver cannot authorize a
retry, widen the candidate pool, or invoke a provider. The caller retains the
pristine/side-effect fence, interruption gate, and event projection.
"""
from __future__ import annotations
import math
from typing import Any, Callable


def refresh_fallback_candidates(session: Any, candidates: list[tuple[Any, Any]], *,
                                routing_decision: Any, cooling_seconds: float,
                                options: Callable[..., Any], health_for: Callable[..., Any]) -> list[tuple[Any, Any]]:
    # A first failure need not cool the failed connection. Even
    # then, a frozen alternative may have cooled since routing.
    # The existing cooling branch already observes its candidates.
    # Refresh only an authorized pristine handoff, not recovery
    # eligibility itself, and never wait for advisory store I/O.
    candidates = list(candidates)
    if not cooling_seconds and not getattr(session, "host_options_pending", False):
        shared = (getattr(routing_decision, "use_runtime_evidence", True)
                  and options(session).allows_runtime_evidence)
        observed_health = health_for(session) if shared else session.private_connection_health
        try:
            remaining = observed_health.remaining_many(
                tuple(p for p, _ in candidates), lock_timeout=0.0)
            if (len(remaining) == len(candidates)
                    and all(type(value) in (int, float) and math.isfinite(value) and value >= 0
                            for value in remaining)
                    and not getattr(session, "host_options_pending", False)
                    and (not shared or options(session).allows_runtime_evidence)):
                candidates = [pair for pair, seconds in zip(candidates, remaining, strict=True)
                              if seconds == 0]
        except (OSError, ValueError, TypeError, TimeoutError, OverflowError):
            pass  # Unknown availability preserves the original handoff.
    return candidates


def commit_fallback(state: Any, *, error: BaseException, error_category: str) -> dict[str, Any]:
    """Commit one selected lead transition; no execution or evidence I/O."""
    if not state.mode_fallbacks:
        raise ValueError("fallback candidate required")
    failed_provider, failed_model = state.provider, state.model
    state.failed_review_deployments.add((failed_provider.id, failed_model.model_id))
    state.provider, state.model = state.mode_fallbacks.pop(0)
    state.fallbacks_total += 1
    state.served_provider_id = state.provider.id
    state.served_model_id = state.model.model_id
    fallback_data = {
        "from_provider": failed_provider.id,
        "from_model": failed_model.model_id,
        "to_provider": state.provider.id,
        "to_model": state.model.model_id,
        "error": type(error).__name__,
        "error_category": error_category,
    }
    return fallback_data
