"""Decision Engine stage; pure calculations, no ACP or session ownership."""
from __future__ import annotations

import math
from ..resource_contracts import ModelSpec, ProviderSpec
from .routing_signals import RoutingSignals
from .cardinal_context import effective_context_window
from .context_budget import context_input_budget
from .reasoning_control import effort_is_active, resolve_thinking_mode
from .cardinal_capability import chat_admission
from ..providers.wire_contracts import reasoning_off_contract, reasoning_on_encodable
from ..models.model_route_evidence import declared_image_input
from .routing_types import CandidateScore

def _routing_fact_meta(model: ModelSpec, field: str) -> tuple[str, str]:
    for name, source, confidence in getattr(model, "routing_provenance", ()) or ():
        if str(name) == field:
            return str(source or "unknown"), str(confidence or "unknown")
    return (
        str(getattr(model, "routing_source", "unknown") or "unknown"),
        str(getattr(model, "routing_confidence", "unknown") or "unknown"),
    )


def _finite_hint(value: object) -> bool:
    """Exclude invalid legacy scores before either ranking or tier curation."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _hint(model: ModelSpec, name: str, default: float) -> float:
    value = getattr(model, name, None)
    if _finite_hint(value):
        bounded = max(0.0, min(1.0, float(value)))
        field = name.removeprefix("routing_")
        _source, confidence = _routing_fact_meta(model, field)
        # Static catalogue grades are estimates, NOT task outcome measurements.
        # Damp ALL low/medium metadata consistently across provider instances;
        # otherwise an official endpoint's guesses can dominate a relay model
        # that has the same valid capability declarations but no curated grade.
        if confidence in {"low", "medium"}:
            weight = 0.25 if confidence == "low" else 0.35
            return default + (bounded - default) * weight
        return bounded
    return default


_PRIOR_BASE = 0.58
# Hard cap on how far a derived soft prior may move from the 0.58 base. Kept
# small and bounded so ANY hand-filled routing_quality/speed/economy score
# (0.0..1.0) can still dominate it: this is a tie-break hint between otherwise
# indistinguishable models, never a measured-quality claim.
_PRIOR_SPAN = 0.12


def _bounded_prior(base: float, offset: float) -> float:
    """Clamp a derived prior to base +/- _PRIOR_SPAN, then to [0,1]."""
    moved = base + max(-_PRIOR_SPAN, min(_PRIOR_SPAN, offset))
    return max(0.0, min(1.0, moved))


def _derived_priors(model: ModelSpec) -> tuple[float, float, float, list[str]]:
    """Bounded static priors from explicitly declared routing tiers only.

    Functional declarations describe eligibility and task fit, not general
    intelligence, throughput or price. The same prior is used by lead,
    worker and specialist ranking; no extra I/O or provider calls.
    """
    q_off = s_off = e_off = 0.0
    reasons: list[str] = []
    signals: list[str] = []

    # DECLARED tier is the strongest (still bounded) signal. Only manual ``tier``
    # and explicit ``routing_tiers`` count here; learned/speed tiers do not.
    declared_tiers: set[str] = set()
    manual = str(getattr(model, "tier", "") or "").strip().lower()
    if manual in {"fast", "balanced", "strong"}:
        declared_tiers.add(manual)
    for raw in getattr(model, "routing_tiers", ()) or ():
        tier = str(raw or "").strip().lower()
        if tier in {"fast", "balanced", "strong"}:
            declared_tiers.add(tier)
    if "strong" in declared_tiers:
        q_off += 0.10
        signals.append("declared strong")
    if "fast" in declared_tiers:
        s_off += 0.10
        signals.append("declared fast")
    if "balanced" in declared_tiers and not (declared_tiers & {"strong", "fast"}):
        q_off += 0.02
        s_off += 0.02
        signals.append("declared balanced")

    if signals:
        reasons.append("declared routing-tier prior (unverified): " + ", ".join(signals))
    return (
        _bounded_prior(_PRIOR_BASE, q_off),
        _bounded_prior(_PRIOR_BASE, s_off),
        _bounded_prior(_PRIOR_BASE, e_off),
        reasons,
    )


def _model_priors(model: ModelSpec) -> tuple[float, float, float, list[str]]:
    # Missing grades use neutral or explicit tier priors. Functional drawer
    # fields affect eligibility and task-specific fit, not global quality.
    derived_q, derived_s, derived_e, derived_reasons = _derived_priors(model)
    reasons: list[str] = []
    # Window length is a capacity constraint, not evidence of reasoning quality.
    # Long-context suitability is scored separately against the actual task.
    routing_source = str(getattr(model, "routing_source", "unknown") or "unknown")
    routing_confidence = str(getattr(model, "routing_confidence", "unknown") or "unknown")
    if any(_finite_hint(value) for value in (model.routing_quality, model.routing_speed, model.routing_economy)):
        # A hand-filled score is present; _hint below returns it (damped by its
        # own confidence) and overrides the derived default for that field.
        reasons.append(f"routing metadata {routing_source}/{routing_confidence}")
    else:
        reasons.extend(derived_reasons)
    return (
        _hint(model, "routing_quality", derived_q),
        _hint(model, "routing_speed", derived_s),
        _hint(model, "routing_economy", derived_e),
        reasons,
    )


def _modalities(values: Sequence[str]) -> frozenset[str]:
    """One normalization rule for eligibility, preference and cold-start."""
    return frozenset(str(value).strip().lower() for value in values)


# All 39 drawer fields have one explicit responsibility in runtime or audit.
# A field being visible in the drawer never means it is safe to rank model quality
# or to send unsupported wire parameters. Expose this taxonomy in diagnostics.
_DRAWER_GATE_FIELDS = frozenset({"task_types", "input_modalities", "output_modalities",
    "tool_use", "context_window", "max_output_tokens", "api_mode", "speech_protocol", "transcription_protocol", "video_protocol", "media_protocol", "version_status"})
_DRAWER_EXECUTION_FIELDS = frozenset({"reasoning_supported", "reasoning_can_disable",
    "effort_supported_levels", "effort_requires_thinking", "parallel_tool_calls", "structured_outputs",
    "json_mode", "streaming", "reasoning_budget_max", "temperature_adjustable",
    "top_p_adjustable", "seed_supported", "logprobs_supported", "computer_use"})
_DRAWER_COST_FIELDS = frozenset({"price_currency", "input_price_per_million",
    "output_price_per_million", "batch_api", "prompt_cache", "requests_per_minute",
    "tokens_per_minute"})
_DRAWER_AUDIT_FIELDS = frozenset({"release_date", "deprecation_date",
    "replacement_model", "open_weights", "license", "benchmark_note"})


def drawer_field_use(model: ModelSpec) -> dict[str, list[str]]:
    """Content-free audit of user statements active for this exact deployment.

    The execution list says a field is *relevant* to execution; it does not
    claim a caller supports every advertised transport parameter. Price and
    region/plan caveats cannot safely become global economy scores.
    """
    active = set(model.manual_capability_fields) | {name for name, _ in model.active_profile}
    return {
        "eligibility": sorted(active & _DRAWER_GATE_FIELDS),
        "execution_constraints": sorted(active & _DRAWER_EXECUTION_FIELDS),
        "billing_and_limits": sorted(active & _DRAWER_COST_FIELDS),
        "lifecycle_and_audit": sorted(active & _DRAWER_AUDIT_FIELDS),
    }


def _declared_task_alignment(model: ModelSpec, signals: RoutingSignals) -> set[str]:
    """Task hints usable in the current transport, not verified expertise."""
    supported = {str(value).lower() for value in model.task_types}
    # ACP currently transports text and image input, NOT native audio/video
    # payloads or image/video generation. Such requests must not receive a
    # fictitious modality bonus from mere imported model declarations.
    executable_hints = {"code_generation", "translation_summarization", "information_extraction",
                        "workflow", "ocr_document_understanding", "multimodal_understanding"}
    aligned = set(signals.task_intents) & supported & executable_hints
    if "multimodal_understanding" in aligned and not signals.has_image:
        aligned.discard("multimodal_understanding")
    if "ocr_document_understanding" in aligned and not signals.has_image:
        aligned.discard("ocr_document_understanding")
    # The input modality is a necessary but not sufficient condition.
    if signals.has_image and "image" not in _modalities(model.input_modalities):
        aligned -= {"multimodal_understanding", "ocr_document_understanding"}
    return aligned


def _declared_task_fit(model: ModelSpec, signals: RoutingSignals, fit_profile: object = None) -> tuple[float, list[str]]:
    """Small task-fit tie-break, not performance measurement or model lock-in."""
    aligned = _declared_task_alignment(model, signals)
    if not aligned:
        return 0.0, []
    # Shape the preference in the *policy pack*, not a vendor-specific lookup.
    # An imported claim is weaker than a verified outcome and cannot act as a
    # hard gate or a proxy for model intelligence.
    strength = _task_fit_bonus(model, fit_profile)
    return strength, ["declared task fit (unverified): " + ", ".join(sorted(aligned)) +
                      f" (bounded +{strength:.3f})"]


def _task_fit_bonus(model: ModelSpec, fit_profile: object = None) -> float:
    """Existing bounded declaration preference shared by all model roles."""
    strength = max(0.0, min(0.08, float(getattr(fit_profile, "task_match_bonus", 0.015))))
    return strength * (0.75 if "task_types" in model.manual_capability_fields else 1.0)


def _supplemental_fit(model: ModelSpec, signals: RoutingSignals) -> tuple[float, list[str]]:
    """Bounded preferences only when current ACP can plausibly benefit."""
    values = dict(model.active_profile)
    bonus = 0.0
    reasons: list[str] = []
    if (signals.tools_required and signals.tools_available and model.tool_use is True
            and signals.parallelizability >= 0.65 and values.get("parallel_tool_calls") is True):
        bonus += 0.004
        reasons.append("declared parallel tool preference (unverified)")
    if ("information_extraction" in signals.task_intents
            and values.get("structured_outputs") is True):
        bonus += 0.005
        reasons.append("declared structured-output preference (unverified)")
    if signals.latency_sensitivity >= 0.65 and values.get("streaming") is True:
        bonus += 0.003
        reasons.append("declared streaming preference (unverified)")
    # Do not rank on user-provided pricing without normalized product, currency,
    # pricing region and caching conditions; or assume batch/computer-use APIs
    # work in an ACP chat session simply because research says they exist.
    return bonus, reasons


def _eligible(provider: ProviderSpec, model: ModelSpec, signals: RoutingSignals, *,
              context_limit: int | None = None) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    chat_exclusion, bound_transport = chat_admission(provider, model)
    if chat_exclusion:
        return False, [chat_exclusion]
    # The shared ACP selection gate above handles task/API/output eligibility.
    # Mode routing adds live task- and policy-dependent constraints below.
    profile = dict(model.active_profile)
    status = str(profile.get("version_status") or "").strip().lower()
    if status in {"preview", "legacy", "deprecated"}:
        reasons.append(f"declared lifecycle {status} (unverified)")
    if model.manual_capability_fields:
        reasons.append("user-declared (unverified): " + ", ".join(model.manual_capability_fields))
    modalities = _modalities(model.input_modalities)
    # Non-text outputs were excluded by the shared ACP eligibility gate.
    if signals.has_image and not declared_image_input(model):
        return False, [("image input unsupported" if modalities and "unknown" not in modalities else "image input unverified") +
                       (" (user-declared, unverified)" if "input_modalities" in model.manual_capability_fields else "")]
    if signals.tools_required and signals.tools_available and model.tool_use is False:
        return False, ["tool use unsupported" +
                       (" (user-declared, unverified)" if "tool_use" in model.manual_capability_fields else "")]
    window = effective_context_window(model.context_window, context_limit)
    active = (signals.estimated_active_tokens if signals.estimated_active_tokens is not None
              else signals.estimated_input_tokens)
    if window and active > context_input_budget(window, model.max_output_tokens):
        return False, ["active input exceeds context budget after output reservation"]
    # Preserve the existing preference for a model that can carry the whole
    # transcript. The common user ceiling alone must not exclude every model
    # merely because older history may need the existing wire projection.
    if model.context_window and signals.estimated_input_tokens > context_input_budget(
            model.context_window, model.max_output_tokens):
        return False, ["context window too small" +
                       (" (user-declared, unverified)" if "context_window" in model.manual_capability_fields else "")]
    if window and signals.estimated_input_tokens > context_input_budget(window, model.max_output_tokens):
        reasons.append("historical context may need wire projection under user ceiling")
    # Low-level callers may still supply an explicit effort as a hard capability
    # constraint. Since 0.1.5 the normal Tiga Type UI never does this: Types own
    # effort internally and choose it only after routing to a concrete model.
    # Keeping this gate makes the router safe for diagnostics/custom callers.
    if signals.reasoning_effort:
        requested = str(signals.reasoning_effort).lower()
        supported = {str(x).lower() for x in model.effort_supported_levels}
        fixed = str(model.reasoning_fixed_level or "").lower()
        if requested not in supported and requested != fixed:
            return False, ["requested effort unsupported"]
        if (model.thinking_preference == "off" or model.reasoning_supported is False):
            effective = resolve_thinking_mode(model, model.thinking_preference)
            if not effort_is_active(model, effective):
                return False, ["requested effort conflicts with locked or unsupported thinking"]
        reasons.append("requested effort supported")
    if signals.has_image and "image" in modalities:
        reasons.append("image capable")
    if signals.tools_required and signals.tools_available and model.tool_use is True:
        reasons.append("deployment-verified tools" if model.capability_source == "deployment-probe"
                       else "user-declared tools (unverified)" if "tool_use" in model.manual_capability_fields
                       else "tool capable")
    # Explicit Off needs a wire mapping. AUTO is negotiated after selection.
    if (model.thinking_preference == "off" and model.reasoning_can_disable is True
            and resolve_thinking_mode(model, model.thinking_preference) == "off"
            and reasoning_off_contract(bound_transport, model, provider=provider).state == "unmapped"):
        return False, ["thinking=off has no installed transport mapping"]
    if (model.thinking_preference == "on" and resolve_thinking_mode(model, "on") == "on"
            and not reasoning_on_encodable(bound_transport, model,
                next(iter(model.selectable_effort_levels), ""), provider=provider)):
        return False, ["thinking=on has no installed transport mapping"]
    return True, reasons


def _prefer_declared_capabilities(rows: list[CandidateScore], signals: RoutingSignals) -> list[CandidateScore]:
    """Prefer declared input/tool capabilities; only guess if none are declared."""
    if not signals.has_image and not (signals.tools_required and signals.tools_available):
        return rows
    confirmed = [r for r in rows if
        (not signals.has_image or "image" in _modalities(r.model.input_modalities))
        and (not (signals.tools_required and signals.tools_available) or r.model.tool_use is True)]
    return confirmed or rows
