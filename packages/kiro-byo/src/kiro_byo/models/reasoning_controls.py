"""Concrete model reasoning capability constraints, independent of Type strategy."""
from __future__ import annotations

from typing import Any

THINKING_PREFERENCES = ("auto", "on", "off")


def normalize_thinking_preference(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in THINKING_PREFERENCES else "auto"


def thinking_control(model: Any) -> str:
    """Return the user-facing control class for one model."""
    supported = getattr(model, "reasoning_supported", None)
    can_disable = getattr(model, "reasoning_can_disable", None)
    if supported is False:
        return "unsupported"
    if supported is True and can_disable is True:
        return "switchable"
    if supported is True and can_disable is False:
        return "fixed_on"
    return "unknown"


def concrete_thinking_preference(model: Any, session: Any) -> str:
    """Explicit concrete-session selection wins over the stored model default.

    Routed Types keep their per-model preferences; a session choice must not
    leak into workers, reviewers, or a later Type selection.
    """
    if (getattr(session, "selection_kind", "") != "type"
            and getattr(session, "thinking_user_set", False)):
        return normalize_thinking_preference(getattr(session, "thinking_mode", ""))
    return normalize_thinking_preference(getattr(model, "thinking_preference", "auto"))


def resolve_thinking_mode(model: Any, preference: str, suggested: str = "") -> str:
    """Resolve a per-model BYO preference into an effective on/off state.

    ``suggested`` is the Type's recommendation and is consulted only when the
    user's stored preference is ``auto``. Hard ``on`` / ``off`` user choices
    always win. Fixed-on models stay on, unsupported models stay off, and an
    unknown capability remains unknown rather than being guessed.
    """
    control = thinking_control(model)
    if control == "unsupported":
        return "off"
    if control == "unknown":
        return ""
    if control == "fixed_on":
        return "on"

    pref = normalize_thinking_preference(preference)
    if pref in {"on", "off"}:
        return pref

    hint = str(suggested or "").strip().lower()
    if hint in {"on", "off"}:
        return hint

    # No Type recommendation: preserve the verified model/provider default.
    default_enabled = getattr(model, "reasoning_default_enabled", None)
    if default_enabled is True:
        return "on"
    if default_enabled is False:
        return "off"
    return ""


def _ordered_effort_levels(model: Any) -> tuple[str, ...]:
    """Return the concrete model's enabled effort levels in provider order."""
    values: list[str] = []
    for raw in getattr(model, "effort_supported_levels", ()) or ():
        value = str(raw or "").strip().lower()
        if value and value not in values:
            values.append(value)
    return tuple(values)


def effort_allowed_when_thinking_off(model: Any) -> bool:
    """Independent effort is not automatically an on/off reasoning switch.

    Historical profiles are conservative for switchable/fixed-on models. A
    model with explicitly absent Thinking but real effort levels is independent
    unless its contract explicitly says otherwise. No provider wire is inferred.
    """
    required = getattr(model, "effort_requires_thinking", None)
    if required is not None:
        return required is False
    return getattr(model, "reasoning_supported", None) is False


def effort_is_active(model: Any, effective_thinking: str) -> bool:
    return effective_thinking != "off" or effort_allowed_when_thinking_off(model)


def transport_effort_level(model: Any, thinking_mode: str, effort: str = "") -> str:
    """Return only a genuine effort level; adapters own thinking wire values.

    The caller must never turn a binary enable/disable token (e.g. `enabled`
    or `none`) into `reasoning_effort`. Provider-specific serializers translate
    ON/OFF independently into their verified request format.
    """
    if model is None or not effort_is_active(model, thinking_mode):
        return ""
    levels = _ordered_effort_levels(model)
    requested = str(effort or "").strip().lower()
    if requested and requested in levels:
        return requested
    default = str(getattr(model, "effort_default_level", "") or "").strip().lower()
    return default if default in levels else ""


def selectable_effort_levels(model: Any) -> tuple[str, ...]:
    """Public helper used by tests/UI logic without depending on ModelSpec."""
    return _ordered_effort_levels(model)
