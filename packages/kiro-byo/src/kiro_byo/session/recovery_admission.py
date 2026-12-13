"""Durable recovery admission: one Session-owned ledger decision for execution and diagnostics."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from .durable_runs import DurableRunStore


@dataclass(frozen=True)
class RecoveryDecision:
    action: str
    reason: str
    safe: bool = False
    delay_seconds: float = 0.0


def durable_recovery_decision(record: dict[str, Any] | None, *, strategy: str = "resume") -> RecoveryDecision:
    if not isinstance(record, dict):
        return RecoveryDecision("reject", "run record is unavailable", False)
    reason = DurableRunStore.recovery_rejection(record, strategy=strategy)
    if reason:
        return RecoveryDecision("reject", reason, False)
    strategy = str(strategy or "resume").lower()
    return RecoveryDecision(
        "replan" if strategy == "replan" else "resume",
        f"durable {strategy} allowed after ledger admission checks",
        True,
    )
