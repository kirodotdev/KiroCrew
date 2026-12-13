"""Provider-neutral retry/resume/replan policy.

The policy is deliberately conservative: automatic retries are allowed only
before visible/model/tool state exists, while durable resume is allowed only
when the previous attempt has no unresolved side-effect boundary.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from ..session.recovery_admission import RecoveryDecision, durable_recovery_decision


class RecoveryPolicy:
    """Small deterministic recovery policy shared by live turns and durable runs."""

    _RETRYABLE_CATEGORIES = frozenset({"transport", "rate_limit", "timeout", "overloaded"})
    _NON_RESUMABLE_STATES = frozenset({"unknown_side_effect", "manual_verification_required", "unsafe"})

    @classmethod
    def live_provider_failure(
        cls,
        exc: BaseException,
        *,
        pristine: bool,
        side_effect_risk: bool,
        same_model_retries: int,
        has_fallback: bool,
        can_replan: bool,
    ) -> RecoveryDecision:
        if getattr(exc, "outcome_unknown", False):
            return RecoveryDecision("fail_closed", "upstream execution outcome unknown; verify before resubmission", False)
        if side_effect_risk:
            return RecoveryDecision("fail_closed", "possible tool side effects already exist", False)
        category = str(getattr(exc, "category", "provider") or "provider")
        retryable = bool(getattr(exc, "retryable", False))
        if (pristine and has_fallback and category == "auth"
                and getattr(exc, "credential_failover_allowed", False)):
            return RecoveryDecision("fallback", "upstream credential rejected; use another eligible connection", True)
        if getattr(exc, "failover_allowed", True) is False:
            return RecoveryDecision("fail", f"non-recoverable {category} request rejection", False)
        # A locally detected, unsent wire mismatch can safely skip to the next
        # Type candidate. This is NOT an upstream 4xx or an authorization
        # refusal; no guessing vendor-specific parameters and no retrying the
        # same incompatible deployment. Side effects and output are guarded
        # above. Concrete model selection has no Type fallback list.
        if pristine and has_fallback and getattr(exc, "safe_candidate_fallback", False):
            return RecoveryDecision("fallback", "local model/transport wire mapping unavailable", True)
        if pristine and has_fallback and retryable:
            return RecoveryDecision("fallback", f"retryable {category} failure; switch eligible route immediately", True)
        if pristine and retryable and same_model_retries < 1:
            requested = float(getattr(exc, "retry_after_seconds", None) or 0.0)
            delay = max(0.25 * 2 ** same_model_retries, requested)
            if delay <= 5.0:
                return RecoveryDecision("retry_same_model", f"retryable {category} failure before visible state", True, delay)
            return RecoveryDecision("pause_resume", "upstream retry delay exceeds the automatic wait budget", True)
        if pristine and can_replan and (retryable or category in cls._RETRYABLE_CATEGORIES):
            return RecoveryDecision("replan", "clean turn can be freshly re-routed", True)
        if retryable or category in cls._RETRYABLE_CATEGORIES:
            return RecoveryDecision("pause_resume", f"{category} failure is safe for explicit durable resume", True)
        return RecoveryDecision("fail", f"{category} failure exhausted safe recovery", False)

    @staticmethod
    def wait_to_retry(delay: float, interrupt: Callable[[], bool], wait: Callable[[float], Any]) -> bool:
        deadline = time.monotonic() + delay
        while not interrupt():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            wait(min(remaining, 0.05))
        return False

    @classmethod
    def durable_run(cls, record: dict[str, Any] | None, *, strategy: str = "resume") -> RecoveryDecision:
        """Compatibility entry point; Session owns durable ledger admission."""
        return durable_recovery_decision(record, strategy=strategy)
