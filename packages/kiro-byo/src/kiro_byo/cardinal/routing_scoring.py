"""Decision Engine stage; pure calculations, no ACP or session ownership."""
from __future__ import annotations

import hashlib
import math
from dataclasses import replace
from typing import Sequence
from ..resource_contracts import ModelSpec, ProviderSpec
from ..policy_packs import RoutingProfile, ScoreWeights
from ..adaptive_routing import AdaptiveRoutingSnapshot, invocation_latency_key
from ..models.deployment_binding import execution_binding
from .reasoning_control import ReasoningInvocation, resolve_thinking_mode, thinking_auto_suggestion
from .routing_signals import RoutingSignals
from .routing_types import CandidateScore
from .routing_eligibility import _declared_task_fit, _modalities

def _reasoning_alignment(
    policy: ExecutionPolicy | ExecutionIntent, model: ModelSpec, signals: RoutingSignals,
    *, role: str = "lead", stage: str = "planning", routing: RoutingProfile | None = None,
    preview: tuple[str, str] | None = None,
) -> tuple[float, list[str]]:
    """Small score adjustment for the user's per-model Thinking preference.

    The preference itself remains a hard per-model lock. This only stops a Type
    whose character clearly wants thinking ON/OFF from needlessly preferring a
    peer model that the user has locked in the opposite state. It is deliberately
    a small tie-breaker: capabilities and the Type's quality/speed/economy goal
    still dominate routing.
    """
    profile = getattr(policy, "auto_reasoning", None)
    strategy = str(getattr(profile, "thinking", "inherit") or "inherit")
    context = ReasoningInvocation(
        complexity=float(getattr(signals, "complexity", 0.0) or 0.0),
        code_task=bool(getattr(signals, "code_task", False)),
        tools_expected=bool(getattr(signals, "tools_required", False)),
        has_image=bool(getattr(signals, "has_image", False)),
        role=role,
        stage=stage,
    )
    suggested = thinking_auto_suggestion(strategy, context)
    if suggested not in {"on", "off"}:
        return 0.0, []
    effective = (preview[0] if preview is not None else resolve_thinking_mode(
        model, getattr(model, "thinking_preference", "auto"), suggested
    ))
    if not effective:
        return 0.0, []
    fit = getattr(routing or getattr(policy, "routing", None), "fit", None)
    if effective == suggested:
        bonus = (
            float(getattr(fit, "thinking_on_align_bonus", 0.035))
            if suggested == "on" else float(getattr(fit, "thinking_off_align_bonus", 0.025))
        )
        return bonus, [f"thinking preference aligns with {suggested}"]
    penalty = (
        float(getattr(fit, "thinking_on_conflict_penalty", 0.050))
        if suggested == "on" else float(getattr(fit, "thinking_off_conflict_penalty", 0.035))
    )
    return -penalty, [f"thinking preference locked {effective}"]


def _invocation_speed_fit(rows: list[CandidateScore], signals: RoutingSignals,
                          adaptive: AdaptiveRoutingSnapshot, speed_weight: float,
                          alpha_cap: float) -> list[CandidateScore]:
    """Use matched request-plan latency only when comparable peers exist.

    Preserve old scores with insufficient evidence, preserve quality/economy,
    and never interpret a relative effort name as intelligence.
    """
    if not adaptive.invocation_latency and not adaptive.invocation_usage:
        return rows
    matched = {}
    usage_rows = []
    for row in rows:
        key = invocation_latency_key(execution_binding(row.provider, row.model),
            signals.task_profile, signals.estimated_input_tokens,
            row.planned_thinking or "default", row.planned_effort or "default")
        if key in adaptive.invocation_latency:
            matched[(row.provider.id, row.model.model_id)] = adaptive.invocation_latency[key]
        usage_rows.append(replace(row, matched_usage=adaptive.invocation_usage[key])
                          if key in adaptive.invocation_usage else row)
    rows = usage_rows
    if len(matched) < 2:
        return rows
    lo = min(v[0] for v in matched.values())
    hi = max(v[0] for v in matched.values())
    # Avoid magnifying negligible measurement noise into extreme rankings.
    span = max(math.log(1.5), hi - lo)
    out = []
    for row in rows:
        sample = matched.get((row.provider.id, row.model.model_id))
        if sample is None:
            out.append(row)
            continue
        latency, n = sample
        runtime = 0.5 + 0.6 * ((lo + hi) / 2 - latency) / span
        alpha = min(adaptive.profile.speed_blend_ceiling, max(0.0, alpha_cap)) * min(1.0, n / max(1, adaptive.profile.sample_full))
        # Use the original speed prior, not a second blend of mixed-mode latency.
        speed = (1 - alpha) * row.static_speed + alpha * runtime
        out.append(replace(row, speed=speed, score=row.score + speed_weight * (speed - row.speed),
            runtime_speed=runtime, reasons=row.reasons + (f"matched invocation latency ({n:.1f} effective samples)",)))
    return out


def _weights_from_routing(routing: RoutingProfile, complexity: float, task_profile: str = "") -> tuple[float, float, float]:
    q = float(routing.quality)
    s = float(routing.speed)
    e = float(routing.economy)
    shift = routing.complexity_shift
    if shift.mode == "adaptive":
        delta = (complexity - float(getattr(shift, "center", 0.5))) * shift.strength
        q += delta
        s -= delta * float(getattr(shift, "speed_share", 0.55))
        e -= delta * float(getattr(shift, "economy_share", 0.45))
    elif shift.mode == "threshold" and complexity > shift.threshold:
        q += shift.quality_add
        # Keep the original speed/economy ratio while buying more quality.
        rest = max(1e-9, s + e)
        s -= shift.quality_add * (s / rest)
        e -= shift.quality_add * (e / rest)
    # Policy-only task preference; never a model-name qualification gate.
    offsets = next((bias for task, bias in routing.task_biases if task == task_profile), (0.0, 0.0, 0.0))
    q, s, e = q + offsets[0], s + offsets[1], e + offsets[2]
    q, s, e = max(0.0, q), max(0.0, s), max(0.0, e)
    total = q + s + e
    if total <= 0:
        return (1.0, 0.0, 0.0)
    return q / total, s / total, e / total


def _adaptive_strengths(routing: RoutingProfile, q_w: float, s_w: float) -> tuple[float, float, int]:
    profile = routing.adaptive
    if not profile.enabled:
        return 0.0, 0.0, int(profile.history_limit)
    speed_alpha = profile.speed_alpha_base + profile.speed_alpha_speed_weight * s_w
    speed_alpha = max(profile.speed_alpha_min, min(profile.speed_alpha_max, speed_alpha))
    reliability = profile.reliability_base + profile.reliability_quality_weight * q_w
    reliability = max(profile.reliability_min, min(profile.reliability_max, reliability))
    return float(speed_alpha), float(reliability), int(profile.history_limit)


def _score_with_weights(row: CandidateScore, weights: ScoreWeights) -> float:
    return (
        float(weights.quality) * row.quality
        + float(weights.speed) * row.speed
        + float(weights.economy) * row.economy
        + float(weights.reliability) * row.reliability
    )

def _cold_start_choice(
    rows: Sequence[CandidateScore], signals: RoutingSignals, *,
    policy_key: str, request: str, routing: RoutingProfile,
    fallback_weights: ScoreWeights | None = None,
) -> CandidateScore | None:
    """Bounded, deterministic cold-start among already-executable peers.

    Never replaces known-required capabilities with unknown ones.
    """
    adaptive = routing.adaptive
    if (not adaptive.enabled or adaptive.cold_start_margin <= 0
            or signals.risk > adaptive.cold_start_risk_max
            or signals.write_intensity > adaptive.cold_start_risk_max
            or len(rows) < 2):
        return None
    leader = rows[0]
    score = (lambda row: _score_with_weights(row, fallback_weights)) if fallback_weights else (lambda row: row.score)
    leader_score = score(leader)
    # A close-score exploration must not throw away a known task-specialism
    # match merely to accumulate usage for a less suitable candidate.
    lead_fit, _ = _declared_task_fit(leader.model, signals, routing.fit)
    if leader.runtime_samples >= adaptive.cold_start_samples and all(
        row.runtime_samples >= adaptive.cold_start_samples for row in rows
    ):
        return None
    peers = [row for row in rows if
             leader_score - score(row) <= adaptive.cold_start_margin
             and row.runtime_samples < adaptive.cold_start_samples
             and (lead_fit <= 0 or _declared_task_fit(row.model, signals, routing.fit)[0] > 0)
             # Never experimentally substitute an unverified capability.
             and (not signals.tools_required or not signals.tools_available or row.model.tool_use is True)
             and (not signals.has_image or "image" in _modalities(row.model.input_modalities))]
    if not peers or (len(peers) == 1 and peers[0] is leader):
        return None
    fewest = min(row.runtime_samples for row in peers)
    peers = [row for row in peers if row.runtime_samples == fewest]
    # Rendezvous hashing spreads *different* low-risk requests across tied
    # peers, without mutable state, global random numbers or extra disk I/O.
    def rank(row: CandidateScore) -> bytes:
        payload = "\0".join((policy_key, request, row.provider.id, row.model.model_id))
        return hashlib.sha256(payload.encode("utf-8", errors="replace")).digest()
    return max(peers, key=rank)
