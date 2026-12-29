"""The Settings checks ``kirocrew config set`` applies before it writes a value."""

from __future__ import annotations

import math
import re

_JEV_ROUTE_MODEL = "auto:jev"

#: The two keys that hold a slug of the profile block a session starts with; neither
#: declares an enum.
_PROFILE_SLUG_KEYS = ("dashboard.user_role", "dashboard.user_technical_level")


def settings_value_error(key: str, value: object) -> str | None:
    """Why Settings would refuse this write of *key*, or None.

    Settings holds an integer or number key to the range of its PATCH rule
    (``_editable_config_spec``: the curated one, else the schema-derived one), and
    ``timezone`` to its reader's own check, and ``agents.<name>.approval_mode`` to
    the Bot routes' ``MEMBER_APPROVAL_MODES``, and an effort pin
    (:func:`_is_effort_pin`) to a level the loader keeps, and a name in a role map
    to the roles its loader reads (:func:`_unread_role_error`), and a name in
    ``decisions.model_route`` to its loader's tiers (:func:`_unread_tier_error`), and a
    name in ``agent.child_env_defaults`` to its loader's names
    (:func:`_unread_env_name_error`), and
    ``decisions.nudge_wake.provider`` to the names its reader keeps, and the two
    profile slugs (``_PROFILE_SLUG_KEYS``) to the slugs the profile block matches. The loader
    clamps or replaces a number outside the range, falls back to UTC for a zone it
    cannot load, reads an effort level it does not know as unset, reads no pin under a
    role it does not know, drops a route tier or a child env name it does not know and
    reads a judge provider
    it does not know as ``auto``, so a
    write that stores one reads back as a different setting than the one the command
    printed (kirodotdev/KiroCrew#48647). A profile slug the block does not match is kept
    as text, and the profile block a session starts with names nothing for it. A rule
    with a clamp function stays as it was: Settings stores the clamped value there, and
    so does the loader. The two ``memory.history_*`` numbers have no PATCH rule and are
    held to the lowest value the loader keeps, and a number Settings shows read-only is
    held to the range the loader clamps it to (:func:`_loader_range_error`). An object value is checked leaf by leaf, and a refusal names the leaf.
    ``agent.model``, ``agent.role_models.<role>`` and ``agents.<name>.model`` refuse the
    chat picker's Auto (decision model) entry, which no backend serves as a model id,
    and a value that is neither text nor null, which is no model id either.
    """
    return _value_error(key.split("."), value)


_NOT_WRITTEN = "   Not writing config — the setting would have no effect."


def policy_refusal(turned_on: set[str], *, opens_tailnet: bool) -> str | None:
    """What to print when the installed security policy refuses this write, or None.

    Three settings can be pinned off by the administrator's policy: the anonymous
    beacon, tailnet dashboard access and account memory sync. Only the enable
    direction is refused (tightest-wins), matching each one's dashboard PATCH 403 and
    its other chokepoints: storing ``true`` on a pinned host would be a promise the
    control does not keep. *turned_on* is every dotted key the write stores ``true``
    at: the key itself, or the leaves of an object written at a key above it, which
    is the same write. The caller asks before the local/base split, so ``--local``
    (whose overlay outranks the base file) is covered too. Each refusal is audited
    under this command's own tool name, so the trail says which control refused.
    *opens_tailnet* is the caller's answer to whether any of those keys is one of the
    settings that open the dashboard to the tailnet (``TAILNET_OPENING_PATHS``).
    """
    if "telemetry.beacon_enabled" in turned_on:
        from kiro_crew import beacon

        if beacon.is_governance_pinned_off(audit_tool="config_set_cli"):
            return (
                "❌ The anonymous beacon is pinned OFF by your "
                f"administrator's security policy (capabilities.telemetry).\n{_NOT_WRITTEN}"
            )
    if opens_tailnet:
        from kiro_crew.dashboard import tailnet

        if tailnet.is_governance_pinned_off(audit_tool="config_set_cli_tailnet"):
            return (
                "❌ Tailnet dashboard access is pinned OFF by your "
                f"administrator's security policy (capabilities.tailnet_origin).\n{_NOT_WRITTEN}"
            )
    from kiro_crew.memory_cloud_sync import control

    # The sync round refuses on its own.
    if control.SETTING in turned_on and control.policy_forbids(
        audit_tool="config_set_cli_memory_cloud_sync"
    ):
        return (
            "❌ Memory sync with the Kiro account is turned OFF by your "
            f"administrator's security policy ({control.SCOPE}).\n{_NOT_WRITTEN}"
        )
    return None


#: The model pins ``config set`` holds to their Settings PATCH spec's type, length
#: bound and pattern, with the ids each takes. The installer copies
#: ``knowledge.extraction_model`` into the knowledge agent's spec as written
#: (kirodotdev/KiroCrew#30336), and the decision gate scrubs a wake judge pin
#: outside the bare-id grammar from every judge decision. The other model pins keep
#: taking any id: one no catalog claims, such as a regional Bedrock profile,
#: reaches the wire unchanged.
_CHECKED_MODEL_PINS = {
    "knowledge.extraction_model": "a bare id, or provider/model",
    "decisions.nudge_wake.llm_model": "a bare id the decision gate accepts",
}


def _model_pin_error(key: str, value: object) -> str | None:
    """Why Settings would refuse this write of a pin in ``_CHECKED_MODEL_PINS``, or None.

    The pin is checked whether it is set by its dotted key or inside an object
    written at a key above it (``knowledge``, ``decisions.nudge_wake``). Its type is
    checked before this, in both forms (``_checked_leaves`` in ``cli_config`` for a
    leaf); a ``null`` inside an object passes, as it does on a stored leaf.
    """
    for pin, takes in _CHECKED_MODEL_PINS.items():
        if pin != key and not pin.startswith(key + "."):
            continue
        leaf = value
        if pin != key:
            for name in pin[len(key) + 1 :].split("."):
                leaf = leaf.get(name) if isinstance(leaf, dict) else None
        if not isinstance(leaf, str):
            continue
        # Deferred: the Settings rule table loads more than other keys need. It sits
        # outside the dashboard handlers package, so this does not load that package.
        from kiro_crew.dashboard.core_config_schema import _EDITABLE_CONFIG

        spec = _EDITABLE_CONFIG[pin]
        if len(leaf) > spec["max_len"]:
            return f"must be at most {spec['max_len']} characters"
        if not re.fullmatch(spec["pattern"], leaf):
            return f"{leaf!r} is not a model id Settings accepts ({takes})"
    return None


def _value_error(parts: list[str], value: object) -> str | None:
    """:func:`settings_value_error` for a key given one name per part.

    An object's names are carried as parts, never split out of a dotted string, so
    a name that holds a dot (a Bot called ``a.b``) stays one part. Below the object
    walk the number range is looked up by the joined key, which can spell another
    setting when a part holds a dot, so a number under such a name is not range-checked.
    """
    key = ".".join(parts)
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
    unread = _unread_role_error(parts) or _unread_tier_error(parts) or _unread_env_name_error(parts)
    if unread:
        return unread
    if _is_effort_pin(parts):
        # The loader reads a level it does not know as unset, so the Bot, the role
        # or the channel runs at the level it inherits. ``coerce_effort`` is the
        # loader's reading of a Bot pin; the role map and the channel default keep
        # a level by the same rule. The message lists the values as the Bot routes
        # do. Checked before the object walk, so an object written at this key is
        # refused too. Unset (null or a blank string) stays writable.
        from kiro_crew.config.sections import coerce_effort
        from kiro_crew.effort import EFFORT_LEVELS

        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if coerce_effort(value):
            return None
        return "must be one of: " + ", ".join(("(empty)", *EFFORT_LEVELS))
    if _is_model_pin(parts):
        # The loader reads a role or Bot pin that is not text as unset, so the role or
        # the Bot runs on the model it inherits. Checked before the object walk, so an
        # object written at this key is refused too. Any text stays writable except the
        # picker's entry, and so does null (unset).
        if value is None:
            return None
        if not isinstance(value, str):
            return "must be a model id (text), or null for unset"
        if value.strip().lower() == _JEV_ROUTE_MODEL:
            return (
                f"{_JEV_ROUTE_MODEL} is the chat picker's Auto (decision model) entry, not a "
                "model id. Pick Auto (decision model) in a chat's model picker instead."
            )
        return None
    if parts == ["decisions", "nudge_wake", "provider"]:
        # The reader takes a name it does not know as ``auto``, so the wake judge
        # runs on the lane ``auto`` picks, whatever name the command printed. A name
        # passes as the reader keeps it (outer spaces and case folded), and the list
        # is the one Settings offers for this key. Checked before the object walk, so
        # an object written at this key is refused too. Unset (null or a blank
        # string) stays writable: it reads as the default.
        from kiro_crew.config.sections import JUDGE_PROVIDERS

        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if isinstance(value, str) and value.strip().lower() in JUDGE_PROVIDERS:
            return None
        return "must be one of: " + ", ".join(JUDGE_PROVIDERS)
    if key in _PROFILE_SLUG_KEYS:
        # The loader keeps any text here, and the profile block a session starts with
        # names nothing for a slug it does not know, so the agent is told nothing of
        # the role or level the command printed. A slug passes as the block matches it:
        # as written, one its table holds a phrase for, or ``other``, which the block
        # answers with the person's own words. The tables are read from the block's
        # own module, so the list is the reader's. Checked before the object walk, so
        # an object written at this key is refused too. Unset (null or a blank string)
        # stays writable: the block names nothing for it.
        from kiro_crew.context_assembly.sections import (
            _TECHNICAL_LEVEL_DESCRIPTIONS,
            _USER_ROLE_DESCRIPTIONS,
        )

        slugs = ("", *_TECHNICAL_LEVEL_DESCRIPTIONS)
        if key == "dashboard.user_role":
            slugs = ("", *_USER_ROLE_DESCRIPTIONS, "other")
        if value is None or (isinstance(value, str) and (value in slugs or not value.strip())):
            return None
        return "must be one of: " + ", ".join(slug or "(empty)" for slug in slugs)
    if isinstance(value, dict):
        for name, leaf in value.items():
            path = f"{key}.{name}"
            error = _value_error([*parts, name], leaf)
            if error:
                return error if error.startswith(f"{path}.") else f"{path}: {error}"
        return None
    if any("." in part for part in parts):
        return None
    if key == "timezone":
        from kiro_crew.cron_service.schedule import timezone_setting_error

        return timezone_setting_error(value) if isinstance(value, str) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None  # kept on its own path: saved with a warning (_non_finite_paths)
    if key in ("memory.history_max_days", "memory.history_idle_hours"):
        # The Memory page writes these through its own route, so they have no PATCH
        # rule. The loader replaces a number below the floor (days: by the default;
        # hours: by the default or the floor) and keeps any above it, which the page
        # leaves alone too, so only the floor is held here.
        from kiro_crew.config.memory_sections import HISTORY_IDLE_HOURS_MIN

        floor = 0 if key == "memory.history_max_days" else HISTORY_IDLE_HOURS_MIN
        return f"must be {floor} or more" if value < floor else None
    # Deferred: the Settings rule table loads more than a text write needs. It sits
    # outside the dashboard handlers package, so this does not load that package.
    from kiro_crew.dashboard.core_config_schema import _editable_config_spec

    spec = _editable_config_spec(key)
    if spec is None:
        return _loader_range_error(key, value)
    if spec["type"] not in ("int", "float") or spec.get("clamp_fn"):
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


def _loader_range_error(key: str, value: int | float) -> str | None:
    """Why the loader would clamp *value* at *key*, a number with no Settings rule.

    Settings shows a few numbers read-only (the approval wait, the sub-agent caps and
    time limit), so they have no PATCH range. The loader clamps them all the same, and
    warns of a tampered file about a value this command saved. For the two keys where 0
    means automatic or no limit, a smaller positive number than the floor is raised too.
    """
    from kiro_crew.config import loader_builders as loader

    floors = {
        "agent.max_subagents": loader.MAX_SUBAGENTS_FIXED_FLOOR,
        "agent.subagent_timeout_secs": loader.SUBAGENT_TIMEOUT_MIN,
    }
    ranges = {f"{s}.{k}": (low, high) for s, k, low, high in loader._SECURITY_BOUNDED_FIELDS}
    if key not in floors and key not in ranges:
        return None
    low, high = ranges.get(key, (0, None))
    off = ""
    if key in floors:
        if value == 0:
            return None
        low, off = floors[key], ", or 0"
    if value >= low and (high is None or value <= high):
        return None
    return (
        f"must be {low} or more{off}" if high is None else f"must be between {low} and {high}{off}"
    )


def _is_model_pin(parts: list[str]) -> bool:
    if parts == ["agent", "model"]:
        return True
    if len(parts) == 3 and parts[:2] == ["agent", "role_models"]:
        return True
    return len(parts) == 3 and parts[0] == "agents" and parts[2] == "model"


def _is_effort_pin(parts: list[str]) -> bool:
    """A key that holds one reasoning-effort level and declares no enum.

    ``agent.reasoning_effort`` and ``knowledge.extraction_effort`` declare an enum
    and are left to the command's declared-enum check.
    """
    if len(parts) == 3 and parts[0] == "agents":
        return parts[2] in ("reasoning_effort", "worker_reasoning_effort")
    if len(parts) == 3 and parts[:2] == ["agent", "role_efforts"]:
        return True
    return parts == ["slack", "code_channel_defaults", "reasoning_effort"]


def _unread_role_error(parts: list[str]) -> str | None:
    """Why the loader reads no pin for the role *parts* names, or None.

    ``agent.role_models`` and ``agent.role_efforts`` are read role by role, each from
    its own list, so a pin under another name is stored and the role it was meant for
    runs at what it inherits.
    """
    if len(parts) != 3 or parts[0] != "agent" or parts[1] not in ("role_models", "role_efforts"):
        return None
    from kiro_crew.config.sections import BOT_BACKGROUND_ROLE, ROLE_MODEL_KEYS

    roles = ROLE_MODEL_KEYS
    if parts[1] == "role_efforts":
        roles = (*ROLE_MODEL_KEYS, BOT_BACKGROUND_ROLE)
    if parts[2] in roles:
        return None
    return "not a role the loader reads; roles: " + ", ".join(roles)


def _unread_tier_error(parts: list[str]) -> str | None:
    """Why the loader reads no pin for the tier *parts* names, or None.

    ``decisions.model_route`` is read tier by tier from the loader's own list and a
    name outside it is dropped, so a pin under another name is stored and routes
    nothing.
    """
    if len(parts) != 3 or parts[:2] != ["decisions", "model_route"]:
        return None
    from kiro_crew.config.sections import DECISION_MODEL_ROUTE_TIERS

    if parts[2] in DECISION_MODEL_ROUTE_TIERS:
        return None
    return "not a tier the loader reads; tiers: " + ", ".join(DECISION_MODEL_ROUTE_TIERS)


def _unread_env_name_error(parts: list[str]) -> str | None:
    """Why the loader sets no variable for the name *parts* names, or None.

    ``agent.child_env_defaults`` is read name by name from the loader's own list and
    any other name is dropped, so a default under another name is stored and reaches
    no child.
    """
    if len(parts) != 3 or parts[:2] != ["agent", "child_env_defaults"]:
        return None
    from kiro_crew.config.sections import CHILD_ENV_DEFAULT_NAMES

    if parts[2] in CHILD_ENV_DEFAULT_NAMES:
        return None
    return "not a name the loader reads; names: " + ", ".join(sorted(CHILD_ENV_DEFAULT_NAMES))
