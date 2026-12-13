"""Per-turn model routing for Kiro BYO modes.

Kiro BYO exposes a backend-owned virtual mode selection, separate from concrete
provider models. This module keeps the decision deterministic and inspectable:
hard capability gates
run first, then a policy-specific score ranks the remaining configured models.
No provider is hard-coded; optional model routing hints can override the neutral
heuristics used when a provider does not publish price/performance metadata.
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, replace
from typing import Callable, Sequence

from ..resource_contracts import ModelSpec, ProviderSpec
from ..config import KiroByoConfig
from .cardinal_context import effective_context_window
from .context_budget import _token_estimate, context_input_budget
from ..host.crew_context_probe import _routing_user_text
from ..models.connection_health import connection_health
from .plan_contracts import AgentSpec, ExecutionPlan, TaskProfile
from ..adaptive_routing import AdaptiveRoutingSnapshot, current_snapshot, blend_speed, reliability_adjustment, invocation_latency_key
from .cardinal_reasoning import preview_invocation
from ..models.deployment_binding import execution_binding
from .execution_intent import ExecutionIntent, compile_execution_intent
from ..policy_packs import (
    ExecutionPolicy, PolicyDefinition, PolicyPackError, RoutingProfile, ScoreWeights,
    default_pack, get_policy_pack,
)
from .reasoning_control import ReasoningInvocation, resolve_thinking_mode, thinking_auto_suggestion, effort_is_active
from .cardinal_capability import chat_admission
from ..models.model_route_evidence import profile_route_evidence, task_transport_evidence, transcript_has_image
from ..providers.wire_contracts import reasoning_off_contract

from .routing_signals import (
    _CODE,
    _COMPLEX,
    _SIMPLE,
    _CLAUSE_JOIN,
    _SENTENCE_BREAK,
    _LIST_ITEM,
    _STRUCTURED_MARK,
    _DENSE_SCRIPT,
    _WORD,
    _TOOL_INTRINSIC,
    _TOOL_ACTION,
    _TOOL_TARGET,
    _TOOL_EXPLICIT,
    _CONTINUE_CUE,
    _PATH_OR_URL,
    _WRITE_ACTION,
    _RISK_ACTION,
    _LATENCY_CUE,
    _BREADTH_CUE,
    RoutingSignals,
    task_profile_for_signals,
    _message_text,
    _information_units,
    _request_shape_bonus,
    _execution_dimensions,
    _tool_schema_name,
    _MEDIA_INFORMATION_ONLY,
    _BROAD_AUDIO_OUTPUT,
    broad_audio_output_request,
    _SPECIALIST_ACTION_TO_TOOL,
    requested_specialist_tools,
    requested_media_tools,
    infer_tools_required,
    _TASK_INTENT_RULES,
    _task_intents,
    build_signals,
)
from .routing_types import (
    CandidateScore,
    RouteDecision,
    ReviewTarget,
)
from .routing_eligibility import (
    _routing_fact_meta,
    _finite_hint,
    _hint,
    _PRIOR_BASE,
    _PRIOR_SPAN,
    _bounded_prior,
    _derived_priors,
    _model_priors,
    _modalities,
    _DRAWER_GATE_FIELDS,
    _DRAWER_EXECUTION_FIELDS,
    _DRAWER_COST_FIELDS,
    _DRAWER_AUDIT_FIELDS,
    drawer_field_use,
    _declared_task_alignment,
    _declared_task_fit,
    _task_fit_bonus,
    _supplemental_fit,
    _eligible,
    _prefer_declared_capabilities,
)
from .routing_scoring import (
    _reasoning_alignment,
    _invocation_speed_fit,
    _weights_from_routing,
    _adaptive_strengths,
    _score_with_weights,
    _cold_start_choice,
)



def _resolved_policy(pack_id: str, policy_id: str) -> tuple[str, str, PolicyDefinition]:
    """Resolve a pack/policy without teaching the router any pack-specific names."""
    pack_key = str(pack_id or "").strip().lower()
    policy_key = str(policy_id or "").strip().lower()
    if pack_key:
        pack = get_policy_pack(pack_key)
        if pack is None:
            raise PolicyPackError(f"policy pack {pack_key!r} is not installed")
    else:
        pack = default_pack()
    if not pack.enabled:
        raise PolicyPackError(f"policy pack {pack.id!r} is not available yet")
    policy = pack.policy(policy_key) if policy_key else pack.policy(pack.default_policy)
    if policy is None:
        policy = pack.policy(pack.default_policy)
    if policy is None:
        raise PolicyPackError(f"policy pack {pack.id!r} has no usable default policy")
    return pack.id, pack.display_name, policy


def normalize_policy(value: str, pack_id: str = "") -> str:
    return _resolved_policy(pack_id, value)[2].id


def policy_label(value: str, pack_id: str = "") -> str:
    return _resolved_policy(pack_id, value)[2].display_name


def pack_label(pack_id: str) -> str:
    return _resolved_policy(pack_id, "")[1]


def pack_short_label(pack_id: str) -> str:
    key = str(pack_id or "").strip().lower()
    if key:
        pack = get_policy_pack(key)
        if pack is None:
            raise PolicyPackError(f"policy pack {key!r} is not installed")
    else:
        pack = default_pack()
    if not pack.enabled:
        raise PolicyPackError(f"policy pack {pack.id!r} is not available yet")
    return pack.short_name






def _default_learned_tier(provider_id: str, model_id: str) -> str:
    """Look up a runtime-learned tier; never raise into routing."""
    try:
        from ..learned_tiers import LearnedTierStore
        return LearnedTierStore().learned_tier(provider_id, model_id)
    except Exception:
        return ""


def _route_tier_snapshot() -> tuple[Callable[[str, str], str], Callable[[str, str, str], None]]:
    """Load learned roles at most once per route, including large relay catalogs.

    Curated roles never trigger a read. Keep changes learned during this route in
    the same snapshot so selection and fallback use a consistent effective tier.
    This is request-local: no stale global cache or cross-provider identity mix.
    """
    tiers: dict[tuple[str, str], str] | None = None

    def lookup(provider_id: str, model_id: str) -> str:
        nonlocal tiers
        if tiers is None:
            try:
                from ..learned_tiers import LearnedTierStore
                tiers = {key: row.tier for key, row in LearnedTierStore().all_learned().items()}
            except Exception:
                tiers = {}
        return tiers.get((provider_id, model_id), "")

    def update(provider_id: str, model_id: str, tier: str) -> None:
        if tiers is not None:
            tiers[(provider_id, model_id)] = tier

    return lookup, update


def _no_learned_tier(_provider_id: str, _model_id: str) -> str:
    return ""


def _model_has_curated_tier(model: ModelSpec) -> bool:
    """True when a model's tier is an authoritative fact, not learnable.

    A manual ``tier``, explicit ``routing_tiers``, or any curated routing metric
    (quality/speed/economy) is authoritative. Such a model is never moved by the
    runtime learner. Everything else (a bare relay model id) is learnable.
    """
    if str(getattr(model, "tier", "") or "").strip().lower() in {"fast", "balanced", "strong"}:
        return True
    for raw in getattr(model, "routing_tiers", ()) or ():
        if str(raw or "").strip().lower() in {"fast", "balanced", "strong"}:
            return True
    return any(_finite_hint(value) for value in (model.routing_quality, model.routing_speed, model.routing_economy))


def _maybe_learn_tier(provider: ProviderSpec, model: ModelSpec, evidence, *,
                      learned_lookup: Callable[[str, str], str] = _default_learned_tier) -> str:
    """Hot-path-safe hook: let Dyna evidence move a learned tier one step.

    Delegates every gate (high confidence, one step, throttle, audit) to
    learned_tiers.observe_and_maybe_learn. Never raises into routing.
    """
    # The learner already rejects curated and non-high-confidence rows.
    # Reject them before touching Gaia, filesystem paths or the tier ledger.
    if _model_has_curated_tier(model) or getattr(evidence, "confidence", "none") != "high":
        return ""
    try:
        from ..learned_tiers import observe_and_maybe_learn
        change = observe_and_maybe_learn(
            provider_id=provider.id,
            model_id=model.model_id,
            effective_tier=model_tiers(model, learned_lookup=learned_lookup)[0],
            has_curated_tier=_model_has_curated_tier(model),
            runtime_speed=getattr(evidence, "runtime_speed", None),
            reliability=float(getattr(evidence, "reliability", 0.0) or 0.0),
            confidence=str(getattr(evidence, "confidence", "none") or "none"),
            samples=int(getattr(evidence, "samples", 0) or 0),
        )
        return str(change.get("to") or "") if change else ""
    except Exception:
        return ""


def model_tiers(model: ModelSpec, *, learned_lookup=_default_learned_tier) -> tuple[str, ...]:
    """Many-to-many roles; prefer manual/curated facts, then learned evidence.

    Never infer a model's quality tier from its ID. ``learned_lookup`` is injectable.
    """
    manual = str(getattr(model, "tier", "") or "").strip().lower()
    if manual in {"fast", "balanced", "strong"}:
        return (manual,)

    explicit: list[str] = []
    for raw in getattr(model, "routing_tiers", ()) or ():
        tier = str(raw or "").strip().lower()
        if tier in {"fast", "balanced", "strong"} and tier not in explicit:
            explicit.append(tier)
    if explicit:
        return tuple(explicit)

    q, s, e = model.routing_quality, model.routing_speed, model.routing_economy
    hints = [value for value in (q, s, e) if isinstance(value, (int, float))]
    inferred: list[str] = []
    if hints:
        quality = float(q) if isinstance(q, (int, float)) else 0.58
        speed = float(s) if isinstance(s, (int, float)) else 0.58
        economy = float(e) if isinstance(e, (int, float)) else 0.58
        fast_score = (speed + economy) / 2
        if quality >= 0.80:
            inferred.append("strong")
        if fast_score >= 0.78:
            inferred.append("fast")
        # Balanced means a useful quality/latency/cost compromise, not merely
        # "we could not classify it". A near-flagship value model may therefore
        # be both strong and balanced.
        if (quality >= 0.68 and fast_score >= 0.60) or not inferred:
            inferred.append("balanced")
        return tuple(dict.fromkeys(inferred))

    # No curated tier or metadata. Only a high-confidence speed observation
    # can infer a fast role. Speed/reliability never certifies strong quality.
    learned = ""
    try:
        learned = str(learned_lookup(model.provider_id, model.model_id) or "").strip().lower()
    except Exception:
        learned = ""
    if learned in {"fast", "balanced"}:
        return (learned,)

    # Legacy learned "strong" from speed-only evidence cannot certify quality.
    # Treat it as unclassified rather than quietly preserving a false claim.
    if learned == "strong":
        return ("balanced",)

    # Missing evidence defaults to balanced; names are not quality proofs.
    return ("balanced",)


def model_tier(model: ModelSpec) -> str:
    """Primary routing role for backwards-compatible labels/debug output."""
    return model_tiers(model)[0]


def model_in_tier(model: ModelSpec, pool: str) -> bool:
    pool = str(pool or "any").strip().lower()
    return pool == "any" or pool in model_tiers(model)


def _in_pool(model: ModelSpec, pool: str, *,
             learned_lookup: Callable[[str, str], str] = _default_learned_tier) -> bool:
    return pool == "any" or pool in model_tiers(model, learned_lookup=learned_lookup)


def _tier_affinity(model: ModelSpec, pool: str, fallback: str, *,
                   learned_lookup: Callable[[str, str], str] = _default_learned_tier) -> float:
    """Soft role preference, not an eligibility proof."""
    return 0.035 if fallback == "prefer" and pool != "any" and _in_pool(
        model, pool, learned_lookup=learned_lookup
    ) else 0.0





def _rare_unprofiled_probe(
    rows: Sequence[CandidateScore], signals: RoutingSignals, *,
    policy_key: str, request: str, routing: RoutingProfile,
) -> CandidateScore | None:
    """Occasionally evaluate an untested model on a safe text-only turn.

    Missing Q/S/E metadata is uncertainty, not low measured quality. Models
    with a static prior but no runtime samples may also be tried if their
    policy score is close enough; estimates are not measured outcomes.
    This path is intentionally separate from close-score cold-start, disabled
    by default and configured by each Type. Never runs on tool/media/write or
    complex turns, and never promises an unknown model will succeed.
    """
    interval = routing.adaptive.discovery_interval
    # Low-risk translation/extraction is also useful evidence for a new model.
    # Media, tool, workflow and coding intents remain outside this probe path.
    safe_intents = {"translation_summarization", "information_extraction"}
    if (not routing.adaptive.enabled or interval < 2 or len(rows) < 2
            or signals.task_profile != "casual" or signals.complexity > 0.24
            or signals.risk > min(routing.adaptive.cold_start_risk_max, 0.15)
            or signals.write_intensity > 0 or signals.tools_required
            or signals.has_image or signals.code_task or signals.reasoning_effort
            or signals.estimated_input_tokens > 32000
            or signals.history_messages > 8
            or not set(signals.task_intents) <= safe_intents):
        return None
    # Stable per request, no global sampling counter, no extra I/O.
    seed = hashlib.sha256((policy_key + "\0" + request).encode(
        "utf-8", errors="replace")).digest()
    if int.from_bytes(seed[:4], "big") % interval:
        return None
    # Cold-start's narrow margin cannot by itself give a profiled new model
    # any evidence when an older model has accumulated a small static lead.
    # Reuse the Type's existing margin/rate instead of a global model rotation:
    # only safe, explicit text-agent peers within 3x the Type's near-peer gap
    # may challenge a leader with a curated but *unmeasured* score.
    profiled_margin = min(0.10, 3.0 * routing.adaptive.cold_start_margin)
    leader_score = rows[0].score
    unprofiled = []
    profiled = []
    for row in rows:
        if row.runtime_samples != 0 or (signals.task_intents and
                _declared_task_fit(row.model, signals, routing.fit)[0] <= 0):
            continue
        has_prior = any(_finite_hint(getattr(row.model, key)) for key in
                        ("routing_quality", "routing_speed", "routing_economy"))
        if has_prior:
            # Profiled challengers must be plausibly competitive and explicitly
            # declare executable text Agent capabilities; catalog scores alone
            # cannot authorize an unknown transport.
            if (profiled_margin <= 0 or leader_score - row.score > profiled_margin
                    or not _modalities(row.model.task_types) & {"agent_chat", "text_generation"}
                    or "text" not in _modalities(row.model.output_modalities)):
                continue
        elif (row.model.task_types and not _modalities(row.model.task_types)
              & {"agent_chat", "text_generation", "unknown"}) or (
                row.model.output_modalities and "text" not in
                _modalities(row.model.output_modalities)):
            continue
        (profiled if has_prior else unprofiled).append(row)
    # An entirely unprofiled, executable model has the larger evidence gap.
    # Probe that group first; static-prior challengers are the fallback pool.
    candidates = unprofiled or profiled
    if not candidates:
        return None
    return max(candidates, key=lambda row: hashlib.sha256(
        seed + row.provider.id.encode(errors="replace") + b"\0"
        + row.model.model_id.encode(errors="replace")
    ).digest())


def _verified_tools_for_route(config: KiroByoConfig) -> frozenset[tuple[str, str]]:
    """Opt-in, read-only deployment evidence; never performs an API request."""
    if not config.verified_tool_routing:
        return frozenset()
    try:
        from ..models.model_deployment_probe import verified_tool_models
        return verified_tool_models(config)
    except (OSError, ValueError):
        # Bad/missing evidence cannot stop normal ACP routing.
        return frozenset()


def _with_verified_tools(model: ModelSpec, provider_id: str,
                         verified: frozenset[tuple[str, str]]) -> ModelSpec:
    # Only fill an unknown field. Manual declarations are not consulted and
    # explicitly unsupported capabilities retain the original safety gate.
    if model.tool_use is None and (provider_id, model.model_id) in verified:
        return replace(model, tool_use=True, capability_source="deployment-probe")
    return model

def route_model(
    config: KiroByoConfig,
    *,
    policy: str | None = None,
    pack: str | None = None,
    prompt: str,
    history: Sequence[dict],
    has_image: bool,
    tools_required: bool | None = None,
    tools_available: bool | None = None,
    tools_expected: bool | None = None,
    reasoning_effort: str = "",
    route_key: str = "",
    use_runtime_evidence: bool = True,
    tool_schemas: Sequence[dict] = (),
) -> RouteDecision | None:
    signals = build_signals(prompt, history, has_image=has_image or transcript_has_image(history), tools_required=tools_required,
                            tools_available=tools_available, tools_expected=tools_expected,
                            reasoning_effort=reasoning_effort, tool_schemas=tool_schemas)
    pack_id, pack_name, policy_definition = _resolved_policy(pack or config.mode_pack, policy or config.mode_type)
    policy_id = policy_definition.id
    policy_label = policy_definition.display_name
    policy_def = policy_definition.execution
    intent = compile_execution_intent(policy_definition)
    q_w, s_w, e_w = _weights_from_routing(intent.routing, signals.complexity, signals.task_profile)
    speed_alpha_cap, reliability_strength, history_limit = _adaptive_strengths(intent.routing, q_w, s_w)
    adaptive_profile = intent.routing.adaptive
    adaptive = current_snapshot(
        task_profile=signals.task_profile,
        limit=history_limit,
        profile=adaptive_profile,
    ) if use_runtime_evidence else AdaptiveRoutingSnapshot({}, 0, signals.task_profile, 0, adaptive_profile)
    # Runtime blending intensity belongs to policy data. The Router Core only
    # applies the generic blend/clamp algorithm.
    ranked: list[CandidateScore] = []
    exclusions: list[tuple[str, str, str]] = []
    selection_pool = str(intent.routing.primary_tier_pool or intent.routing.tier_pool or "any")
    tier_fallback = str(intent.routing.tier_fallback or "capability")
    verified_tools = _verified_tools_for_route(config) if use_runtime_evidence else frozenset()
    learned_lookup, update_learned = (
        _route_tier_snapshot() if use_runtime_evidence else (_no_learned_tier, None)
    )
    # Read one route-local snapshot, not a separate disk transaction per
    # provider. Private turns never consult the shared evidence store.
    cooldowns = (connection_health.remaining_many(config.providers) if use_runtime_evidence
                 else (0.0,) * len(config.providers))
    for provider, cooling in zip(config.providers, cooldowns, strict=True):
        for model in (_with_verified_tools(m, provider.id, verified_tools) for m in provider.models):
            if cooling:
                exclusions.append((provider.id, model.model_id, f"connection cooling after transient failures ({math.ceil(cooling)}s remaining)"))
                continue
            ok, reasons = _eligible(provider, model, signals, context_limit=config.context_limit)
            if not ok:
                exclusions.append((provider.id, model.model_id, "; ".join(reasons)))
                continue
            quality, static_speed, economy, prior_reasons = _model_priors(model)
            reasons.extend(prior_reasons)
            evidence = adaptive.for_model(provider.id, model.model_id, binding=execution_binding(provider, model))
            # Dyna evidence may move a non-curated model's LEARNED tier one step
            # (throttled, high-confidence only). Curated models are skipped.
            if update_learned is not None:
                learned_change = _maybe_learn_tier(provider, model, evidence, learned_lookup=learned_lookup)
                if learned_change:
                    update_learned(provider.id, model.model_id, learned_change)
            speed = blend_speed(
                static_speed, evidence, max_alpha=speed_alpha_cap, profile=adaptive_profile
            )
            fit = reliability_adjustment(
                evidence, strength=reliability_strength, profile=adaptive_profile
            )
            if evidence.samples:
                reasons.append(f"runtime evidence {evidence.samples} turns/{evidence.confidence}")
                if evidence.runtime_speed is not None:
                    reasons.append("recent latency blended")
                if evidence.task_samples:
                    reasons.append(f"{signals.task_profile} history {evidence.task_samples}")
            fit_profile = intent.routing.fit
            if signals.reasoning_effort in {"high", "xhigh", "max"}:
                if model.reasoning_supported is True:
                    fit += fit_profile.deep_reasoning_bonus
                    reasons.append("requested deep reasoning")
                elif model.reasoning_supported is False:
                    fit -= fit_profile.reasoning_unsupported_penalty
            if signals.reasoning_effort:
                # Eligibility above already guarantees exact vocabulary support.
                fit += fit_profile.effort_match_bonus
            if signals.code_task and signals.tools_required and signals.tools_available and model.tool_use is True:
                fit += fit_profile.code_tool_bonus
            task_bonus, task_reasons = _declared_task_fit(model, signals, fit_profile)
            supplement_bonus, supplement_reasons = _supplemental_fit(model, signals)
            fit += task_bonus + supplement_bonus
            reasons.extend(task_reasons + supplement_reasons)
            # Form-specific capability preferences (data-driven, no model names).
            # Long work needs room: favour large windows in proportion to how
            # much of the conversation is already history.
            context_bias = float(getattr(intent.routing, "context_bias", 0.0) or 0.0)
            if context_bias and model.context_window:
                window = effective_context_window(model.context_window, config.context_limit)
                budget = context_input_budget(window, model.max_output_tokens)
                window_score = min(1.0, math.log10(max(budget, 1)) / 6.0)
                fit += context_bias * window_score * min(1.0, signals.context_demand * 2.0)
                if window_score >= 0.9 and signals.context_demand >= 0.25:
                    reasons.append("long-context fit")
            tool_bias = float(getattr(intent.routing, "tool_bias", 0.0) or 0.0)
            if tool_bias and signals.tools_required and signals.tools_available:
                if model.tool_use is True:
                    fit += tool_bias
                    reasons.append("reliable tool use")
                elif model.tool_use is None:
                    fit -= tool_bias * 0.5
            # Unknown capability is allowed but never preferred over a verified fit.
            if signals.has_image and not model.input_modalities:
                fit -= fit_profile.image_unknown_penalty
                reasons.append("image capability unknown")
            if signals.tools_required and signals.tools_available and model.tool_use is None:
                fit -= fit_profile.tool_unknown_penalty
                reasons.append("tool capability unknown")
            preview = preview_invocation(provider, model, intent.auto_reasoning, signals)
            alignment, alignment_reasons = _reasoning_alignment(
                intent, model, signals, role="lead", stage="planning", preview=preview
            )
            fit += alignment
            reasons.extend(alignment_reasons)
            fit += _tier_affinity(model, selection_pool, tier_fallback, learned_lookup=learned_lookup)
            if pack_id == "gaia":
                from ..modes.gaia_strategy import integration_fit
                integration, integration_reasons = integration_fit(policy_id, model, signals, evidence)
                fit += integration
                reasons.extend(integration_reasons)
            score = q_w * quality + s_w * speed + e_w * economy + fit
            ranked.append(CandidateScore(
                provider, model, score, quality, speed, economy, tuple(reasons),
                reliability=evidence.reliability, runtime_samples=round(evidence.effective_samples),
                runtime_confidence=evidence.confidence, static_speed=static_speed,
                runtime_speed=evidence.runtime_speed, planned_thinking=preview[0], planned_effort=preview[1],
            ))
    if not ranked:
        return None
    preferred = _prefer_declared_capabilities(ranked, signals)
    if preferred is not ranked:
        exclusions.extend((r.provider.id, r.model.model_id, "required capability unverified")
                          for r in ranked if r not in preferred)
        ranked = preferred
    # Empty-prompt representative resolution also serves Crew compaction and
    # background selection; do not use foreground first-round timing there.
    if prompt.strip():
        ranked = _invocation_speed_fit(ranked, signals, adaptive, s_w, speed_alpha_cap)
    # Freeze actual tier membership before completion diagnostics.
    ranked = [replace(row, tier_match=selection_pool == "any" or
                      _in_pool(row.model, selection_pool, learned_lookup=learned_lookup)) for row in ranked]
    ranked.sort(key=lambda row: (-row.score, row.provider.id, row.model.model_id))
    outside_pool = False
    execution_ranked = list(ranked)
    if selection_pool != "any" and tier_fallback != "prefer":
        in_pool = [row for row in ranked if row.tier_match]
        out_pool = [row for row in ranked if not row.tier_match]
        if in_pool:
            # Keep out-of-tier rows in ``candidates`` for independent review and
            # Glitter teammate discovery, but never use them for a transient
            # ProviderError fallback.
            ranked = in_pool + out_pool
            execution_ranked = list(in_pool)
        else:
            if tier_fallback == "strict":
                return None
            outside_pool = True
            fallback_weights = intent.routing.fallback_scoring
            if fallback_weights is not None:
                ranked = sorted(
                    out_pool,
                    key=lambda r: (-_score_with_weights(r, fallback_weights), r.provider.id, r.model.model_id),
                )
            elif selection_pool == "fast":
                # Compatibility behaviour for older packs that do not declare
                # fallback scoring in data. Built-in Tiga v3 does declare it.
                ranked = sorted(out_pool, key=lambda r: (-(0.55 * r.speed + 0.45 * r.economy), r.provider.id, r.model.model_id))
            else:
                ranked = sorted(out_pool, key=lambda r: (-r.quality, -r.score, r.provider.id, r.model.model_id))
            execution_ranked = list(ranked)
    winner = ranked[0]
    sampled = _cold_start_choice(
        execution_ranked, signals, policy_key=f"{pack_id}:{policy_id}",
        request=f"{route_key}\0{prompt}" if route_key else prompt,
        routing=intent.routing,
        fallback_weights=intent.routing.fallback_scoring if outside_pool else None,
    ) if config.exploration_enabled and (not outside_pool or intent.routing.fallback_scoring) else None
    discovery = _rare_unprofiled_probe(
        execution_ranked, signals, policy_key=f"{pack_id}:{policy_id}",
        request=f"{route_key}\0{prompt}" if route_key else prompt, routing=intent.routing,
    ) if config.exploration_enabled and sampled is None and not outside_pool else None
    if discovery is not None:
        sampled = discovery
    if sampled is not None and sampled is not winner:
        winner = sampled
        # The chosen primary must lead provider-error fallbacks even when its
        # policy rank is lower. Do not change the diagnostic score order.
        execution_ranked = [winner] + [row for row in execution_ranked if row is not winner]
    reason = [
        f"{pack_name} / {policy_label} policy",
        f"task complexity {signals.complexity:.2f} ({signals.task_profile})",
        f"weights quality={q_w:.2f} speed={s_w:.2f} economy={e_w:.2f}",
        f"adaptive runtime evidence {adaptive.turns} recent observations / {adaptive.observed_models} models",
    ]
    # A relay may supply many model IDs but no useful ranking metadata.
    # The deterministic ID tie-break is safe; expose it instead of implying
    # that one of these equally scored models was measured to be better.
    if (len(execution_ranked) > 1
            and math.isclose(execution_ranked[0].score, execution_ranked[1].score, abs_tol=1e-9)):
        reason.append("equal top model scores; stable ID tie-break (check routing metadata)")
    if selection_pool != "any":
        reason.append(f"{selection_pool}-tier preference (all capable models eligible)"
                      if tier_fallback == "prefer" else
                      (f"no {selection_pool}-tier model can run this turn; outside-tier fallback"
                       if outside_pool else f"{selection_pool}-tier pool"))
    if signals.tools_required:
        reason.append(
            "external tool required and available"
            if signals.tools_available else "external tool required but unavailable"
        )
    if discovery is not None:
        had_prior = any(_finite_hint(getattr(winner.model, key)) for key in
                        ("routing_quality", "routing_speed", "routing_economy"))
        reason.append(
            "rare read-only discovery: untested near-peer static estimate; not a quality endorsement"
            if had_prior else
            "rare read-only discovery: no performance prior or runtime samples; not a quality endorsement"
        )
    elif sampled is not None:
        reason.append(
            f"bounded cold-start: {winner.runtime_samples} runtime samples; "
            f"within {intent.routing.adaptive.cold_start_margin:.3f} of best eligible score"
            + ("; outside-tier fallback, role unverified" if outside_pool else "")
        )
    reason.extend(winner.reasons[:4])
    return RouteDecision(
        pack_id, pack_name, policy_id, policy_label, policy_def, intent,
        winner.provider, winner.model, signals, tuple(ranked), tuple(reason),
        tuple(execution_ranked), tuple(exclusions),
        selection_source=("bounded_discovery" if discovery is not None else
                          "bounded_cold_start" if sampled is not None else "policy_ranked"),
        overlay_sha256="",
        use_runtime_evidence=use_runtime_evidence,
    )


def _score_prior_evidence(model: ModelSpec) -> dict:
    """Show when a static estimate exists; never imply it was measured."""
    return {
        "source": model.routing_source,
        "confidence": model.routing_confidence,
        "present_fields": [key for key, value in (
            ("quality", model.routing_quality), ("speed", model.routing_speed),
            ("economy", model.routing_economy)) if _finite_hint(value)],
        "note": "static prior is not measured task success",
    }


def route_diagnostics(decision: RouteDecision, *, served_provider: str = "", served_model: str = "") -> dict:
    """Compact, content-free explanation attached to a *completed* turn.

    Mode/Type is the user-selected strategy. Provider/model identifies the
    actual resource consumed. Retain both; never imply varied model usage is
    desirable in its own right. No prompt text, tokens or tool payloads here.
    """
    routing = decision.execution_intent.routing
    tier = str(routing.primary_tier_pool or routing.tier_pool or "any")
    def tier_matches(row):
        return row.tier_match if row.tier_match is not None else tier == "any" or _in_pool(row.model, tier, learned_lookup=_no_learned_tier)
    pool_rows = [r for r in decision.candidates if tier_matches(r)]
    selected_id = (decision.provider.id, decision.model.model_id)
    served_id = (served_provider or selected_id[0], served_model or selected_id[1])
    # Decision.candidates is ranked by policy. Session continuity may prefer a
    # lower-ranked eligible candidate; provider failover may serve another.
    source = ("provider_fallback" if served_id != selected_id else decision.selection_source)
    # Keep the explanation bounded, but always include what was actually
    # selected/served. With large relay catalogues a sticky or failover model
    # can rank below the first 24 and otherwise disappear from diagnostics.
    diagnostic_rows = list(decision.candidates[:24])
    required_keys = {selected_id, served_id}
    for model_key in (selected_id, served_id):
        if any((row.provider.id, row.model.model_id) == model_key for row in diagnostic_rows):
            continue
        match = next((row for row in decision.candidates
                      if (row.provider.id, row.model.model_id) == model_key), None)
        if match is None:
            continue
        replacement_index = next(
            (i for i in range(len(diagnostic_rows) - 1, -1, -1)
             if (diagnostic_rows[i].provider.id, diagnostic_rows[i].model.model_id) not in required_keys),
            None,
        )
        if replacement_index is not None:
            diagnostic_rows[replacement_index] = match
    # An upstream relay may report an internal model alias (or a post-stage
    # reviewer may become the last served model). Keep that truthful ID without
    # pretending it was part of the original eligible candidate pool.
    served_in_candidates = any(
        (row.provider.id, row.model.model_id) == served_id
        for row in decision.candidates
    )
    selected_row = next((row for row in decision.candidates
                         if (row.provider.id, row.model.model_id) == selected_id), None)
    leader = max(decision.candidates, key=lambda row: row.score, default=None)
    selected_rank = next((i for i, row in enumerate(decision.candidates, 1)
                          if (row.provider.id, row.model.model_id) == selected_id), None)
    # The difference describes base policy scores only: sticky pins, cold-start,
    # tier fallback and provider failover may override that ordering.
    score_gap = (round(max(0.0, leader.score - selected_row.score), 5)
                 if leader is not None and selected_row is not None else None)
    candidates = [
        {"provider_id": row.provider.id, "model": row.model.model_id,
         "name": row.model.name, "score": round(row.score, 5),
         "quality": round(row.quality, 4),
         "speed": round(row.speed, 4),
         "economy": round(row.economy, 4),
         "runtime_samples": row.runtime_samples,
         "runtime_confidence": row.runtime_confidence,
         "score_prior_evidence": _score_prior_evidence(row.model),
         "reasons": list(row.reasons[:4]),
         "drawer_field_use": drawer_field_use(row.model),
         "tier_match": tier_matches(row),
         **({"matched_usage": {"mean_input_tokens": round(row.matched_usage[0]),
                                "mean_output_tokens": round(row.matched_usage[1]),
                                "effective_samples": round(row.matched_usage[2], 2),
                                "basis": "historical_first_lead_round_not_invoice"}}
            if row.matched_usage is not None else {}),
         "selected": (row.provider.id, row.model.model_id) == selected_id,
         "served": (row.provider.id, row.model.model_id) == served_id}
        for row in diagnostic_rows
    ]
    from ..diagnostics.routing_events import selected_reasoning_plan
    return {
        "pack": decision.pack, "policy": decision.policy,
        "policy_label": decision.policy_label,
        **selected_reasoning_plan(decision, decision.provider, decision.model),
        "selection_source": source,
        **({"form_decision": decision.form_decision_audit} if decision.form_decision_audit else {}),
        "task_intents": list(decision.signals.task_intents),
        "selected_drawer_field_use": (drawer_field_use(selected_row.model) if selected_row else {}),
        "selected_profile_evidence": (profile_route_evidence(selected_row.model, decision.signals)
                                      if selected_row else {}),
        "task_transport_evidence": task_transport_evidence(decision.signals),
        "candidate_rows_reported": len(diagnostic_rows),
        "candidate_rows_omitted": max(0, len(decision.candidates) - len(diagnostic_rows)),
        "selected_rank": selected_rank,
        "score_gap_to_best": score_gap,
        "best_scored_model": ({"provider_id": leader.provider.id, "model": leader.model.model_id}
                              if leader is not None else None),
        "primary_tier": tier, "eligible_models": len(decision.candidates),
        "in_tier_models": len(pool_rows),
        "excluded_models_count": len(decision.exclusions),
        "excluded_rows_omitted": max(0, len(decision.exclusions) - 24),
        "excluded_models": [
            {"provider_id": provider_id, "model": model_id, "reason": reason}
            for provider_id, model_id, reason in decision.exclusions[:24]
        ],
        "selected_model": {"provider_id": selected_id[0], "model": selected_id[1]},
        "served_model": {"provider_id": served_id[0], "model": served_id[1]},
        "served_in_candidates": served_in_candidates,
        "reasons": list(decision.reason[:8]) + (
            ["served model outside original candidate pool (upstream alias or post-stage model)"]
            if not served_in_candidates else []
        ),
        "candidates": candidates,
    }


def _worker_discovery_choice(
    rows: Sequence[CandidateScore], signals: RoutingSignals, *,
    leader_provider: ProviderSpec, leader_model: ModelSpec,
    excluded: set[tuple[str, str]], routing: RoutingProfile | None,
) -> CandidateScore | None:
    """Bounded breadth-first *read-only worker* evaluation, never lead routing.

    A new provider/model is not assumed worse merely because its measurements
    are missing. Only policy packs that explicitly opt in can try unfamiliar
    eligible workers; safety and model/adapter gates already ran for all rows.
    """
    adaptive = routing.adaptive if routing is not None else None
    interval = adaptive.discovery_interval if adaptive is not None else 0
    if (interval < 2 or len(rows) < 2 or signals.risk > 0.45
            or signals.write_intensity > 0.1 or signals.estimated_input_tokens > 64000
            or signals.reasoning_effort in {"high", "xhigh", "max"}):
        return None
    unseen = [row for row in rows if row.runtime_samples == 0 and
              (not signals.tools_required or row.model.tool_use is True)]
    if not unseen:
        return None
    seed_text = (f"{leader_provider.id}/{leader_model.model_id}|{signals.task_profile}|"
                 f"{signals.complexity:.3f}|{signals.breadth:.3f}|"
                 f"{sorted(excluded)}|{len(rows)}")
    digest = hashlib.sha256(seed_text.encode("utf-8", errors="replace")).digest()
    if int.from_bytes(digest[:4], "big") % interval:
        return None
    # Prefer independent providers, not a particular brand. The hash breaks
    # otherwise identical zero-sample choices without static ID bias.
    return max(unseen, key=lambda row: (
        row.provider.id != leader_provider.id,
        hashlib.sha256(digest + row.provider.id.encode("utf-8")
                       + b"/" + row.model.model_id.encode("utf-8")).digest(),
    ))


def route_collaboration_group(
    config: KiroByoConfig,
    policy: ExecutionPolicy | ExecutionIntent,
    signals: RoutingSignals,
    *,
    leader_provider: ProviderSpec,
    leader_model: ModelSpec,
    count: int,
    excluded_models: set[tuple[str, str]] | None = None,
    use_runtime_evidence: bool = True,
    cooling_provider_ids: frozenset[str] = frozenset(),
    prefer_complementary: bool = False,
) -> tuple[CandidateScore, ...]:
    """Score once; optionally allocate the existing task-fit bonus to uncovered hints."""
    orchestration = getattr(policy, "orchestration", None)
    tier_pool = str(
        getattr(orchestration, "worker_tier_pool", "")
        or getattr(policy, "collaboration_tier_pool", "fast") or "fast"
    )
    complexity = max(0.0, min(1.0, float(getattr(signals, "complexity", 0.0) or 0.0)))
    worker_routing = getattr(policy, "collaboration_routing", None)
    worker_tier_fallback = str(getattr(worker_routing or policy.routing, "tier_fallback", "capability") or "capability")
    if worker_routing is not None:
        q_w, s_w, e_w = _weights_from_routing(worker_routing, complexity, signals.task_profile)
        tier_pool = str(worker_routing.primary_tier_pool or worker_routing.tier_pool or tier_pool)
        speed_alpha_cap, reliability_strength, history_limit = _adaptive_strengths(worker_routing, q_w, s_w)
        worker_fit = worker_routing.fit
    else:
        # Orchestration v4 can route workers without a second full RoutingProfile.
        # Older relay packs retain the historical fast-worker formula.
        objective = str(getattr(orchestration, "objective", "") or "").lower()
        if objective == "latency":
            q_w, s_w, e_w = 0.18, 0.52, 0.30
            speed_alpha_cap, reliability_strength = 0.72, 0.16
        elif objective == "quality":
            q_w, s_w, e_w = 0.76, 0.14, 0.10
            speed_alpha_cap, reliability_strength = 0.38, 0.30
        elif objective == "capability":
            q_w, s_w, e_w = 0.68, 0.18, 0.14
            speed_alpha_cap, reliability_strength = 0.42, 0.28
        elif objective == "value":
            q_w, s_w, e_w = 0.48, 0.28, 0.24
            speed_alpha_cap, reliability_strength = 0.54, 0.24
        else:
            q_w = 0.22 + 0.30 * complexity
            s_w = 0.46 - 0.14 * complexity
            e_w = max(0.0, 1.0 - q_w - s_w)
            speed_alpha_cap = 0.66
            reliability_strength = 0.18 + 0.14 * q_w
        history_limit = 500
        worker_fit = getattr(getattr(policy, "routing", None), "fit", None)
    worker_adaptive = worker_routing.adaptive if worker_routing is not None else policy.routing.adaptive
    adaptive = current_snapshot(
        task_profile=getattr(signals, "task_profile", "") or task_profile_for_signals(signals),
        limit=history_limit,
        profile=worker_adaptive,
    ) if use_runtime_evidence else AdaptiveRoutingSnapshot({}, 0, signals.task_profile, 0, worker_adaptive)
    ranked: list[CandidateScore] = []
    excluded = set(excluded_models or ())
    from ..provider_products import commercial_execution_rejection
    if commercial_execution_rejection(leader_provider, "unspecified"):
        return ()
    verified_tools = _verified_tools_for_route(config) if use_runtime_evidence else frozenset()
    learned_lookup = _route_tier_snapshot()[0] if use_runtime_evidence else _no_learned_tier
    for provider in config.providers:
        if commercial_execution_rejection(provider, "unspecified"):
            continue
        for model in provider.models:
            model = _with_verified_tools(model, provider.id, verified_tools)
            if (provider.id, model.model_id) == (leader_provider.id, leader_model.model_id):
                continue
            if (provider.id, model.model_id) in excluded:
                continue
            if worker_tier_fallback != "prefer" and tier_pool != "any" and not _in_pool(model, tier_pool, learned_lookup=learned_lookup):
                continue
            ok, reasons = _eligible(provider, model, signals, context_limit=config.context_limit)
            if not ok:
                continue
            quality, static_speed, economy, prior_reasons = _model_priors(model)
            reasons.extend(prior_reasons)
            evidence = adaptive.for_model(provider.id, model.model_id, binding=execution_binding(provider, model))
            speed = blend_speed(
                static_speed, evidence, max_alpha=speed_alpha_cap, profile=worker_adaptive
            )
            fit = reliability_adjustment(
                evidence, strength=reliability_strength, profile=worker_adaptive
            )
            if evidence.samples:
                reasons.append(f"worker runtime evidence {evidence.samples} turns/{evidence.confidence}")
            worker_tool_bias = float(getattr(worker_routing, "tool_bias", 0.08) if worker_routing is not None else 0.08)
            if signals.tools_required and signals.tools_available:
                if model.tool_use is True:
                    fit += worker_tool_bias
                    reasons.append("worker tool capability verified")
                elif model.tool_use is None:
                    fit -= float(getattr(worker_fit, "tool_unknown_penalty", 0.06))
                    reasons.append("worker tool capability unknown")
            if signals.code_task:
                fit += float(getattr(worker_fit, "code_quality_bonus", 0.04)) * quality
            if model.context_window:
                needed = max(1, int(getattr(signals, "estimated_input_tokens", 1) or 1))
                window = effective_context_window(model.context_window, config.context_limit)
                budget = context_input_budget(window, model.max_output_tokens)
                headroom = min(1.0, float(budget) / float(max(needed * 2, 1)))
                fit += float(getattr(worker_fit, "context_headroom_bonus", 0.025)) * headroom
            task_bonus, task_reasons = _declared_task_fit(model, signals, worker_fit)
            supplement_bonus, supplement_reasons = _supplemental_fit(model, signals)
            fit += task_bonus + supplement_bonus
            reasons.extend(task_reasons + supplement_reasons)
            if provider.id == leader_provider.id:
                # Continuity/cache/message-shape locality is useful, but a much
                # better worker from another provider is allowed to win.
                fit += float(getattr(policy, "collaboration_provider_affinity", 0.025))
                reasons.append("leader-provider affinity")
            preview = preview_invocation(provider, model, getattr(policy, "auto_reasoning", None), signals, role="worker", stage="gathering")
            alignment, alignment_reasons = _reasoning_alignment(
                policy, model, signals, role="worker", stage="gathering", routing=worker_routing, preview=preview
            )
            fit += alignment
            reasons.extend(alignment_reasons)
            fit += _tier_affinity(model, tier_pool, worker_tier_fallback, learned_lookup=learned_lookup)
            score = q_w * quality + s_w * speed + e_w * economy + fit
            ranked.append(CandidateScore(
                provider, model, score, quality, speed, economy, tuple(reasons),
                reliability=evidence.reliability, runtime_samples=round(evidence.effective_samples),
                runtime_confidence=evidence.confidence, static_speed=static_speed,
                runtime_speed=evidence.runtime_speed, planned_thinking=preview[0], planned_effort=preview[1],
            ))
    ranked.sort(key=lambda row: (-row.score, row.provider.id, row.model.model_id))

    # Only a placement preference. Declarations are not evidence of work done.
    # Do not add a new scoring weight, force diversity, or rescore runtime evidence.
    alignment = ({(row.provider.id, row.model.model_id): _declared_task_alignment(row.model, signals)
                  for row in ranked} if prefer_complementary and len(signals.task_intents) > 1 else {})
    covered = _declared_task_alignment(leader_model, signals) if alignment else set()

    def choose(exclusions: set[tuple[str, str]]) -> CandidateScore | None:
        pool = _prefer_declared_capabilities([
            row for row in ranked if (row.provider.id, row.model.model_id) not in exclusions
        ], signals)
        if not pool:
            return None
        # Reallocate only inside the existing capability-preferred pool.
        # If all preferred candidates are cooling, preserve the old route
        # (the final live Worker gate still decides whether to dispatch).
        if use_runtime_evidence and cooling_provider_ids:
            pool = [row for row in pool if row.provider.id not in cooling_provider_ids] or pool
        discovery = _worker_discovery_choice(
            pool, signals, leader_provider=leader_provider, leader_model=leader_model,
            excluded=exclusions, routing=worker_routing,
        ) if config.exploration_enabled else None
        if discovery is not None:
            if discovery is pool[0]:
                return discovery
            return replace(discovery, reasons=discovery.reasons + (
                "bounded read-only worker discovery; low runtime evidence",))
        if alignment:
            # Only redistribute the existing task-fit bonus when the current
            # eligible/available pool can cover something not yet represented.
            def uncovered(row: CandidateScore) -> set[str]:
                return alignment[(row.provider.id, row.model.model_id)] - covered

            if any(uncovered(row) for row in pool):
                def adjusted(row: CandidateScore) -> float:
                    matched = alignment[(row.provider.id, row.model.model_id)]
                    return row.score - (_task_fit_bonus(row.model, worker_fit)
                                        if matched and not uncovered(row) else 0.0)

                best = max(pool, key=adjusted)  # stable original order on ties
                missing = uncovered(best)
                if missing:
                    return replace(best, reasons=best.reasons + (
                        "uncovered declared task fit (unverified): " + ", ".join(sorted(missing)),))
                effective = adjusted(best)
                if effective != best.score:
                    return replace(best, score=effective, reasons=best.reasons + (
                        "covered task-fit bonus withheld for complementary placement",))
                return best
        return pool[0]

    selected = []
    for _ in range(count):
        row = choose(excluded)
        if row is None:
            # Capacity is a ceiling, not an instruction to duplicate calls.
            # Leave unfillable automatic worker slots unassigned.
            break
        selected.append(row)
        key = (row.provider.id, row.model.model_id)
        excluded.add(key)
        if alignment:
            covered.update(alignment[key])
    return tuple(selected)


def route_collaboration_model(
    config: KiroByoConfig,
    policy: ExecutionPolicy | ExecutionIntent,
    signals: RoutingSignals,
    *,
    leader_provider: ProviderSpec,
    leader_model: ModelSpec,
    excluded_models: set[tuple[str, str]] | None = None,
    use_runtime_evidence: bool = True,
) -> CandidateScore | None:
    """Route one relay/worker invocation from the current subtask signals."""
    group = route_collaboration_group(
        config, policy, signals, leader_provider=leader_provider, leader_model=leader_model,
        count=1, excluded_models=excluded_models, use_runtime_evidence=use_runtime_evidence,
    )
    return group[0] if group else None


def _independent_candidate(
    decision: RouteDecision, *, objective: str, reviewer: str = "any",
    scoring: ScoreWeights | None = None, prefer_different_provider: bool = True,
) -> CandidateScore | None:
    learned_lookup = _route_tier_snapshot()[0] if decision.use_runtime_evidence else _no_learned_tier
    alternatives = [
        row for row in decision.candidates
        if row.provider.id != decision.provider.id or row.model.model_id != decision.model.model_id
    ]
    primary = next(
        (
            row for row in decision.candidates
            if row.provider.id == decision.provider.id and row.model.model_id == decision.model.model_id
        ),
        decision.candidates[0] if decision.candidates else None,
    )
    if reviewer == "not_weaker" and primary is not None:
        # A weaker model must never check (and possibly rewrite) a stronger
        # model's answer. Without a peer, the primary reviews its own draft.
        alternatives = [row for row in alternatives if row.quality >= primary.quality]
        if not alternatives:
            return primary
    pool_name = str(getattr(decision.execution_intent.routing, "tier_pool", "any") or "any")
    if pool_name != "any" and decision.execution_intent.routing.tier_fallback != "prefer":
        in_pool = [row for row in alternatives if _in_pool(row.model, pool_name, learned_lookup=learned_lookup)]
        if in_pool:
            alternatives = in_pool
        elif primary is not None:
            # Tier-locked review never borrows another out-of-tier model. If a
            # Sky/Power primary itself is a capability fallback, self-review is
            # the only allowed outside-tier verification.
            return primary
    if primary is not None and prefer_different_provider:
        # Prefer a reviewer from a different provider: independent training
        # and serving stacks catch errors a sibling model would share.
        foreign = [row for row in alternatives if row.provider.id != primary.provider.id]
        if foreign:
            alternatives = foreign
    pool = alternatives or list(decision.candidates[:1])
    if not pool:
        return None
    if scoring is not None:
        return max(pool, key=lambda x: (_score_with_weights(x, scoring), x.score, x.model.context_window or 0))
    # Compatibility presets for schema-v1/v2 custom packs. Built-in Tiga v3
    # supplies explicit scoring and therefore never relies on these constants.
    if objective == "economy":
        return max(pool, key=lambda x: (0.40*x.speed + 0.34*x.economy + 0.16*x.quality + 0.10*x.reliability, x.score))
    if objective == "value":
        return max(pool, key=lambda x: (0.47*x.quality + 0.21*x.speed + 0.20*x.economy + 0.12*x.reliability, x.score))
    return max(pool, key=lambda x: (0.82*x.quality + 0.18*x.reliability, x.score, x.model.context_window or 0))


def _secondary_candidate(decision: RouteDecision) -> CandidateScore | None:
    """Use one policy selector for the planned and the actual lead."""
    secondary = decision.execution_intent.secondary
    from ..provider_products import commercial_execution_rejection
    if secondary is None or commercial_execution_rejection(decision.provider, "unspecified"):
        return None
    allowed = tuple(row for row in decision.candidates
                    if not commercial_execution_rejection(row.provider, "unspecified"))
    if not allowed:
        return None
    return _independent_candidate(
        replace(decision, candidates=allowed),
        objective=secondary.objective,
        reviewer=getattr(secondary, "reviewer", "any"),
        scoring=getattr(secondary, "scoring", None),
        prefer_different_provider=bool(getattr(secondary, "prefer_different_provider", True)),
    )


def rebind_review_after_fallback(
    decision: RouteDecision, target: ReviewTarget, *,
    primary_provider: ProviderSpec, primary_model: ModelSpec,
    failed_deployments: set[tuple[str, str]], failed_connections: set[tuple[str, str]],
) -> ReviewTarget | None:
    """Reapply the same secondary policy to the actual lead, not a failed plan.

    Only the already admitted candidate snapshot is used. Do not reroute the
    primary, learn new evidence, or expand the original collaboration budget.
    A successfully served connection remains eligible for bounded self-review.
    """
    primary_key = (primary_provider.id, primary_model.model_id)
    primary_connection = (primary_provider.id, primary_provider.base_url)
    def eligible(row: CandidateScore) -> bool:
        key = (row.provider.id, row.model.model_id)
        connection = (row.provider.id, row.provider.base_url)
        return key == primary_key or (key not in failed_deployments and (
            connection == primary_connection or connection not in failed_connections
        ))
    candidates = tuple(row for row in decision.candidates if eligible(row))
    if not any((row.provider.id, row.model.model_id) == primary_key for row in candidates):
        return None
    rebound = replace(decision, provider=primary_provider, model=primary_model, candidates=candidates)
    row = _secondary_candidate(rebound)
    if row is None:
        return None
    secondary = rebound.execution_intent.secondary
    same = (row.provider.id, row.model.model_id) == primary_key
    return replace(target, provider=row.provider, model=row.model,
                   reason=secondary.self_reason if same else secondary.reason)


# Retain existing import paths and replaceable selector while planning uses a
# standalone deterministic compiler (no dependency back to the router).
from .routing_plan import (
    compile_plan, _secondary_triggered, _worker_enabled, _lightweight_single_pass,
)


def build_execution_plan(decision: RouteDecision) -> ExecutionPlan:
    return compile_plan(decision, select_secondary=_secondary_candidate)


def glitter_review_target(decision: RouteDecision) -> ReviewTarget | None:
    """Legacy helper: return the secondary target only when its generic role is review."""
    target = build_execution_plan(decision).post_stage
    return target if target is not None and target.role == "review" else None

