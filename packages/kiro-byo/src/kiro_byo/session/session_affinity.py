"""Bounded per-session model continuity when switching BYO Types.

Inspired by sub2api's sticky-session preference, not its account scheduler.
A model pin is a preference only: every turn rechecks the executable pool and
current task requirements. No provider-private continuation data is reused.
"""
from __future__ import annotations

from dataclasses import replace
import math
from typing import Any

from .session_events import clear_route_pin, set_route_pin
from ..models.model_route_evidence import declared_image_input

SESSION_LEAD_KEY = "session:primary"


def _previous_scope(session: Any) -> str:
    """Find the last actual Type route in the persisted semantic event stream."""
    for event in reversed(getattr(session, "events", ())):
        kind = event.get("type")
        data = event.get("data") or {}
        if kind == "selection/changed" and data.get("kind") == "concrete":
            return "concrete"  # An explicit concrete choice supersedes stale Type pins.
        if kind == "model/selected":
            return (f"{data.get('pack')}:{data.get('policy')}"
                    if data.get("routing_applied") else "concrete")
    return ""


def restore_type_affinity(session: Any, decision: Any, provider: Any,
                          model: Any, pins: Any) -> tuple[Any, Any, Any]:
    """Use pinned model only when the *new* Type allows it and risk is low."""
    key = f"{decision.pack}:{decision.policy}"
    adaptive = getattr(getattr(decision.execution_intent, "routing", None), "adaptive", None)
    margin = max(0.0, float(getattr(adaptive, "continuity_margin", 0.0) or 0.0))
    risk_limit = max(0.0, float(getattr(adaptive, "cold_start_risk_max", 0.18) or 0.18))
    signals = getattr(decision, "signals", None)
    safe = (float(getattr(signals, "risk", 0.0) or 0.0) <= risk_limit and
            float(getattr(signals, "write_intensity", 0.0) or 0.0) <= risk_limit)
    rows = getattr(decision, "execution_fallbacks", ())
    scored = [float(row.score) for row in rows
              if isinstance(getattr(row, "score", None), (int, float))
              and math.isfinite(float(row.score))]
    top = max(scored, default=float("-inf"))
    scope = _previous_scope(session)
    scoped_pin = pins.get(key) if isinstance(pins, dict) else None
    shared_pin = pins.get(SESSION_LEAD_KEY) if isinstance(pins, dict) else None
    # A concrete-model selection explicitly ends automatic Type affinity.
    # The next Type turn must make a fresh route before pins can take effect.
    if scope == "concrete":
        attempts = ()
    elif scope and scope != key:
        attempts = ((SESSION_LEAD_KEY, shared_pin), (key, scoped_pin))
    else:
        attempts = ((key, scoped_pin), (SESSION_LEAD_KEY, shared_pin))
    reason = ""
    for pin_key, pin in attempts:
        if not safe or not pin:
            continue
        # Same-Type sticky is bounded too. The Type still owns its candidate
        # pool and current risk gate; a historical pin never overrides a
        # significant live score improvement or missing capability.
        sticky = pin_key == key and bool(decision.execution_intent.sticky)
        allowed_gap = max(margin, 0.035) if sticky else (margin if pin_key == key else max(0.02, margin))
        for row in rows:
            if (row.provider.id, row.model.model_id) != tuple(pin):
                continue
            # Session continuity must never override an image-capable lead
            # with an old text/unknown-only pin on the current image turn.
            if bool(getattr(signals, "has_image", False)) and not declared_image_input(row.model):
                continue
            score = getattr(row, "score", None)
            if (isinstance(score, (int, float)) and math.isfinite(float(score))
                    and top - float(score) <= allowed_gap + 1e-9):
                if sticky or margin > 0 or pin_key == SESSION_LEAD_KEY:
                    provider, model = row.provider, row.model
                    reason = ("sticky_pin" if sticky else
                              "session_affinity" if pin_key == SESSION_LEAD_KEY else "session_continuity")
            break
        if reason:
            break
    # Selection does not equal success. Never overwrite the last successfully
    # served model before the durable terminal commit. Failed, cancelled or
    # interrupted turns cannot become this session's new preferred lead.
    if reason or provider is not decision.provider or model is not decision.model:
        decision = replace(decision, provider=provider, model=model,
                           selection_source=reason or decision.selection_source)
    return decision, provider, model


def commit_served_affinity(session: Any, decision: Any, provider: Any, model: Any) -> None:
    """Update an existing Type preference after a successful fallback only.

    Reviewer/Worker calls never take ownership of the lead's continuity. No
    new global learning sample or network request is introduced here.
    """
    if decision is None:
        return
    key = f"{decision.pack}:{decision.policy}"
    is_fallback = (provider.id, model.model_id) != (decision.provider.id, decision.model.model_id)
    why = "successful_fallback" if is_fallback else "successful_turn"
    if decision.execution_intent.sticky or decision.execution_intent.routing.adaptive.continuity_margin > 0:
        set_route_pin(session, key, provider.id, model.model_id, reason=why)
    # Only actual successful lead turns establish continuity; this is never
    # recorded as a model quality score or shared across different sessions.
    set_route_pin(session, SESSION_LEAD_KEY, provider.id, model.model_id, reason=why)


def revoke_failed_affinity(session: Any, provider_id: str, model_id: str) -> None:
    """Avoid retrying a failed pinned provider on the next turn by default."""
    failed = (str(provider_id), str(model_id))
    for key, pinned in tuple(getattr(session, "route_pins", {}).items()):
        if pinned == failed:
            clear_route_pin(session, key, reason="provider_failure")


def settle_turn_affinity(session: Any, decision: Any, provider: Any, model: Any,
                         outcome: str, error_category: str) -> None:
    """Change model preference only after a terminal durable commit."""
    if outcome == "success":
        commit_served_affinity(session, decision, provider, model)
    elif outcome == "error" and error_category in {"provider", "transport", "timeout", "overloaded"}:
        revoke_failed_affinity(session, provider.id, model.model_id)
