"""Read-only, deployment-scoped route evidence; never certifies a transport.

Drawer claims are not measurements of task quality, current quota usage, or a
provider-specific billing contract. Keep those distinctions explicit when
explaining routing to a user; no extra network requests or runtime state.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..resource_contracts import ModelSpec
    from ..cardinal.mode_router import RoutingSignals

# ACP's current native input path accepts text and pictures. A prompt saying
# "generate a video" is not a native video output Adapter implementation.
_NATIVE_UNAVAILABLE = frozenset({
    "image_generation", "video_generation", "video_understanding",
    "audio_generation", "music_generation", "image_edit", "video_edit", "world_generation", "transcription", "speech_synthesis",
})


def declared_image_input(model: "ModelSpec") -> bool:
    """A positive, deployment-scoped declaration, not a model-name guess.

    Unknown/empty input modalities may be usable by a user-selected concrete
    model but are not safe choices for *automatic Mode* image routing.
    """
    return "image" in {
        str(value).strip().lower() for value in (model.input_modalities or ())
    }


def transcript_has_image(messages: Any) -> bool:
    """Actual retained provider content may include images on follow-up turns."""
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") in {"image_url", "input_image", "image"}
            for part in content
        ):
            return True
        if message.get("_kiro_inline_mcp_images"):
            return True
    return False


def task_transport_evidence(signals: "RoutingSignals") -> dict[str, Any]:
    """Report intent vs actually delivered media without inspecting content."""
    missing = sorted(set(signals.task_intents) & _NATIVE_UNAVAILABLE)
    return {
        "native_input": "image+text" if signals.has_image else "text",
        "native_output": "text",
        "unavailable_native_intents": missing,
        "note": (
            "Intent alone does not provide an audio/video/media-generation adapter; "
            "the text agent may only explain or use separately authorized tools."
            if missing else "No unsupported native media transfer inferred from the request."
        ),
    }


def profile_route_evidence(model: "ModelSpec", signals: "RoutingSignals",
                           *, today: date | None = None) -> dict[str, Any]:
    """Summarize *active* per-deployment declarations without granting ability.

    This never computes a common economy score from different price regions,
    currencies, plans, discounts, or token-accounting rules. Estimated input
    cost excludes output/cache/thinking and is not a predicted invoice.
    """
    p = dict(model.active_profile)
    result: dict[str, Any] = {"scope": "bound_user_declaration_unverified"}
    billing = {key: p[key] for key in (
        "price_currency", "input_price_per_million", "output_price_per_million") if key in p}
    if billing:
        billing["comparison"] = "not_comparable_without_matching_plan_region_and_token_accounting"
        amount, currency = p.get("input_price_per_million"), p.get("price_currency")
        if amount is not None and currency and signals.estimated_input_tokens > 0:
            try:
                estimate = (Decimal(str(amount)) * Decimal(signals.estimated_input_tokens)) / 1_000_000
                billing["estimated_uncached_input_only"] = format(estimate.quantize(Decimal("0.00000001")), "f")
                billing["estimate_note"] = "approximate input tokens; excludes output, thinking, cache and plan rules"
            except (InvalidOperation, ArithmeticError, ValueError):
                pass
        result["billing"] = billing
    limits = {key: p[key] for key in ("requests_per_minute", "tokens_per_minute") if key in p}
    if limits:
        limits["basis"] = "declared_plan_limit_not_live_remaining_quota"
        if p.get("tokens_per_minute") and signals.estimated_input_tokens > 0:
            ratio = signals.estimated_input_tokens / int(p["tokens_per_minute"])
            limits["estimated_input_to_tpm_ratio"] = round(ratio, 3)
            if ratio >= 0.9:
                limits["caution"] = "estimated input near/exceeds declared TPM; not an API rejection"
        result["rate_limits"] = limits
    lifecycle = {key: p[key] for key in (
        "version_status", "release_date", "deprecation_date", "replacement_model") if key in p}
    if lifecycle:
        expiry = p.get("deprecation_date")
        if isinstance(expiry, str) and expiry <= (today or date.today()).isoformat():
            lifecycle["caution"] = "declared deprecation date reached; recheck deployment availability"
        result["lifecycle"] = lifecycle
    return result
