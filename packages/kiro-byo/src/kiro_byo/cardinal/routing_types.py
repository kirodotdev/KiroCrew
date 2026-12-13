"""Decision Engine stage; pure calculations, no ACP or session ownership."""
from __future__ import annotations

from dataclasses import dataclass
from ..resource_contracts import ModelSpec, ProviderSpec
from ..policy_packs import ExecutionPolicy
from .execution_intent import ExecutionIntent
from .routing_signals import RoutingSignals


@dataclass(frozen=True)
class CandidateScore:
    provider: ProviderSpec
    model: ModelSpec
    score: float
    quality: float
    speed: float
    economy: float
    reasons: tuple[str, ...]
    reliability: float = 0.94
    runtime_samples: int = 0
    runtime_confidence: str = "none"
    static_speed: float = 0.0
    runtime_speed: float | None = None
    planned_thinking: str = ""
    planned_effort: str = ""
    matched_usage: tuple[float, float, float] | None = None
    tier_match: bool | None = None


@dataclass(frozen=True)
class RouteDecision:
    pack: str
    pack_label: str
    policy: str
    policy_label: str
    policy_definition: ExecutionPolicy
    execution_intent: ExecutionIntent
    provider: ProviderSpec
    model: ModelSpec
    signals: RoutingSignals
    candidates: tuple[CandidateScore, ...]
    reason: tuple[str, ...]
    # Executable provider-error fallbacks, after current capability/tier gates.
    execution_fallbacks: tuple[CandidateScore, ...] = ()
    # Content-free exclusions help explain why another configured model was not eligible.
    exclusions: tuple[tuple[str, str, str], ...] = ()
    selection_source: str = "policy_ranked"
    overlay_sha256: str = ""
    use_runtime_evidence: bool = True
    # Validated, optional first lead invocation only; never reused for a fallback model.
    decision_controls: tuple[str, str] | None = None
    form_decision_audit: dict | None = None


@dataclass(frozen=True)
class ReviewTarget:
    provider: ProviderSpec
    model: ModelSpec
    reason: str
    role: str = "review"
    reasoning_intent: str = "inherit"
    pack: str = ""
    pack_label: str = ""
    policy: str = ""
    policy_label: str = ""
    requires_substantive_work: bool = False
