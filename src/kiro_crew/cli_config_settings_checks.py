"""The Settings checks ``kirocrew config set`` applies before it writes a value."""

from __future__ import annotations

import math

_JEV_ROUTE_MODEL = "auto:jev"


def settings_value_error(key: str, value: object) -> str | None:
    """Why Settings would refuse this write of *key*, or None.

    Settings holds an integer or number key to the range of its PATCH rule
    (``_editable_config_spec``: the curated one, else the schema-derived one), and
    ``timezone`` to its reader's own check, and ``agents.<name>.approval_mode`` to
    the Bot routes' ``MEMBER_APPROVAL_MODES``. The loader clamps or replaces a number
    outside the range and falls back to UTC for a zone it cannot load, so a write
    that stores one reads back as a different setting than the one the command printed
    (kirodotdev/KiroCrew#48647). A rule with a clamp function stays as it was:
    Settings stores the clamped value there, and so does the loader. An object
    value is checked leaf by leaf, and a refusal names the leaf. ``agent.model``,
    ``agent.role_models.<role>`` and ``agents.<name>.model`` refuse the chat picker's
    Auto (decision model) entry, which no backend serves as a model id.
    """
    parts = key.split(".")
    if len(parts) == 3 and parts[0] == "agents" and parts[2] == "approval_mode":
        # The loader reads a mode it does not know as unset, which opens the Bot
        # in Trust (kirodotdev/KiroCrew#53340). Same wording as the dashboard's
        # invalid_approval_mode refusal. Checked before the object walk, so an
        # object written at this key is refused too. Unset (null, "") stays
        # writable: it is the field's default and what `config get` prints.
        from kiro_crew.config.sections import MEMBER_APPROVAL_MODES

        if value in MEMBER_APPROVAL_MODES or value in (None, ""):
            return None
        return "approval_mode must be one of " + ", ".join(MEMBER_APPROVAL_MODES)
    if isinstance(value, dict):
        for name, leaf in value.items():
            path = f"{key}.{name}"
            error = settings_value_error(path, leaf)
            if error:
                return error if error.startswith(f"{path}.") else f"{path}: {error}"
        return None
    if isinstance(value, str) and _is_model_pin(parts):
        if value.strip().lower() == _JEV_ROUTE_MODEL:
            return (
                f"{_JEV_ROUTE_MODEL} is the chat picker's Auto (decision model) entry, not a "
                "model id. Pick Auto (decision model) in a chat's model picker instead."
            )
        return None
    # Deferred: they load the whole dashboard handlers package, which only a time zone or
    # a number pays for.
    if key == "timezone":
        from kiro_crew.dashboard.handlers.config_all_settings import _timezone_error

        return _timezone_error(value) if isinstance(value, str) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None  # kept on its own path: saved with a warning (_non_finite_paths)
    from kiro_crew.dashboard.handlers.core import _editable_config_spec

    spec = _editable_config_spec(key)
    if spec is None or spec["type"] not in ("int", "float") or spec.get("clamp_fn"):
        return None
    low, high = spec.get("min", 0), spec.get("max", 999999)
    if "exclusive_min" in spec and not spec["exclusive_min"] < value <= high:
        return f"must be more than {spec['exclusive_min']} and at most {high}"
    if "off_value" in spec and value == spec["off_value"]:
        return None
    if value < low or value > high:
        off = f", or {spec['off_value']}" if "off_value" in spec else ""
        return f"must be between {low} and {high}{off}"
    return None


def _is_model_pin(parts: list[str]) -> bool:
    if parts == ["agent", "model"]:
        return True
    if len(parts) == 3 and parts[:2] == ["agent", "role_models"]:
        return True
    return len(parts) == 3 and parts[0] == "agents" and parts[2] == "model"
