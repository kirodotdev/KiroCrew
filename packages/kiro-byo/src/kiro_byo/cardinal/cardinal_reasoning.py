"""Cardinal request-scoped reasoning planning, independent of provider codecs.

Reuse model capability/policy primitives; no new preferences, storage, or
vendor-specific parameters. The selected concrete model owns the vocabulary.
"""
from __future__ import annotations

from typing import Any

from .reasoning_control import (
    ReasoningInvocation, effort_is_active, resolve_effort_level,
    resolve_thinking_mode, thinking_auto_suggestion,
)


def invocation_context(signals: Any = None, *, role: str = 'lead', stage: str = 'turn') -> ReasoningInvocation:
    return ReasoningInvocation(
        complexity=float(getattr(signals, 'complexity', 0.0) or 0.0),
        code_task=bool(getattr(signals, 'code_task', False)),
        tools_expected=bool(getattr(signals, 'tools_expected', False)),
        has_image=bool(getattr(signals, 'has_image', False)),
        role=role, stage=stage,
    )


def resolve_invocation(model: Any, session: Any, profile: Any, context: ReasoningInvocation) -> tuple[str, str]:
    """Type policy with model-scoped hard thinking preferences."""
    thinking = resolve_thinking_mode(
        model, getattr(model, 'thinking_preference', 'auto'),
        thinking_auto_suggestion(str(getattr(profile, 'thinking', 'inherit') or 'inherit'), context),
    )
    effort = resolve_effort_level(
        model, user_level=str(getattr(session, 'effort', '') or ''),
        user_locked=bool(getattr(session, 'effort_user_set', False)),
        strategy=str(getattr(profile, 'effort', 'inherit') or 'inherit'),
        context=context, effective_thinking=thinking,
    )
    return thinking, effort


def concrete_round_effort(model: Any, session: Any, thinking: str, primary_effort: str) -> str:
    """Keep the pre-resolved concrete effort only while its axis is active.

    Off does not necessarily disable effort: some deployments expose effort
    without a thinking toggle, or declare that the axes are independent.
    Final wire normalization still belongs to the existing adapter boundary.
    """
    if not effort_is_active(model, thinking):
        return ''
    session_effort = str(getattr(session, 'effort', '') or '')
    if getattr(session, 'effort_user_set', False):
        return session_effort
    if primary_effort:
        return primary_effort
    from .reasoning_options import ReasoningOptionsMixin
    if getattr(session, 'selection_source', '') == 'background_type':
        return ReasoningOptionsMixin._background_type_effort_default(model)
    return ReasoningOptionsMixin._effort_default(model)


def specialist_controls(model: Any) -> dict[str, str]:
    """Honor the concrete model's hard switch in one-shot specialist calls.

    Auto preserves the existing provider defaults; no Lead session settings
    or new Type-level thinking controls are inherited.
    """
    from .reasoning_control import transport_effort_level
    preference = getattr(model, "thinking_preference", "auto")
    if preference not in {"on", "off"}:
        return {}
    thinking = resolve_thinking_mode(model, preference)
    return {"thinking_mode": thinking,
            "reasoning_effort": transport_effort_level(model, thinking)}


def preview_invocation(provider: Any, model: Any, profile: Any, signals: Any, *,
                       role: str = "lead", stage: str = "planning") -> tuple[str, str]:
    """Predict AUTO controls with the same resolver and soft wire negotiation.

    A preview is not a lock or upstream attestation. Crew utility overrides,
    explicit session controls and later stages remain execution-time concerns.
    """
    from types import SimpleNamespace
    from ..providers.transport_binding import _effective_provider
    from ..providers.base import ProviderError
    from ..providers.wire_contracts import negotiate_soft_thinking
    from .reasoning_control import transport_effort_level
    explicit = str(getattr(signals, "reasoning_effort", "") or "")
    session = SimpleNamespace(effort=explicit, effort_user_set=bool(explicit))
    thinking, effort = resolve_invocation(model, session, profile,
        invocation_context(signals, role=role, stage=stage))
    try:
        transport = _effective_provider(provider, model).type
    except ProviderError:
        return "", ""
    thinking, outcome = negotiate_soft_thinking(transport, model, thinking, effort=effort, provider=provider)
    if outcome:
        effort = ""
    return thinking, transport_effort_level(model, thinking, effort)
