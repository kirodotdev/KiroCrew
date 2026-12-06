"""Plain-text rendering for ``kirocrew policy``: a governed control, and why a profile failed.

``policy show`` and ``policy profile`` print each control through :func:`control_text`
rather than its dataclass repr, and ``policy profile`` and ``policy validate`` name a
broken profile's cause through :func:`profile_load_error`, so a user reads the field to
fix without a traceback.
"""

from __future__ import annotations

from kiro_crew.platform.governance import parse_profile
from kiro_crew.platform.governance_parts.archetypes import (
    MODE_ALLOW,
    CapabilityGate,
    OrdinalControl,
    ScopedMap,
    ScopedRuleset,
)
from kiro_crew.platform.governance_profiles import _profiles_dir
from kiro_crew.user_json import loads_user_json


def _items(names: tuple[str, ...]) -> str:
    return ", ".join(names)


def control_text(control: object) -> str:
    """One governed control in words, e.g. ``allow only: web_search`` or ``disabled``."""
    if isinstance(control, ScopedRuleset):
        if control.mode == MODE_ALLOW:
            return f"allow only: {_items(control.allow)}" if control.allow else "allow nothing"
        return f"allow all except: {_items(control.deny)}" if control.deny else "allow all"
    if isinstance(control, OrdinalControl):
        return control.value
    if isinstance(control, CapabilityGate):
        text = "enabled" if control.enabled else "disabled"
        for scope in sorted(control.scopes):
            text += f"; {scope}: {control_text(control.scopes[scope])}"
        return text
    if isinstance(control, ScopedMap):
        text = control_text(control.members)
        for member in sorted(control.posture):
            for leaf, rule in sorted(control.posture[member].items()):
                text += f"; {member}.{leaf}: {control_text(rule)}"
        return text
    outer, inner = getattr(control, "outer", None), getattr(control, "inner", None)
    if outer is not None and inner is not None:
        return f"{control_text(outer)}, and {control_text(inner)}"
    return str(control)


def profile_load_error(name: str) -> str | None:
    """Why profile file ``<name>.json`` does not load on its own, or None when it parses.

    A file that parses can still run as the fallback through a broken ``extends``
    parent; the caller's generic text covers that case.
    """
    path = _profiles_dir() / f"{name}.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"the file cannot be read ({exc.strerror or exc})"
    except UnicodeError:
        return "the file is not UTF-8 text"
    try:
        data = loads_user_json(raw)
    except ValueError as exc:
        return f"the file is not valid JSON ({exc})"
    if not isinstance(data, dict):
        return "the file is not a JSON object"
    try:
        parse_profile(data)
    except Exception as exc:
        return str(exc) or type(exc).__name__
    return None
