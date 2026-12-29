"""Which ``toolsSettings`` limits of an agent file a session runs without.

Backend knowledge the sub-agent guard reader (``subagent_backend_guards``) needs: which
keys only grant, and which limits a KAS session's translation does not carry.
"""

from __future__ import annotations

import json
from typing import Any

#: ``toolsSettings`` keys that only grant: each adds work that runs unprompted and
#: refuses nothing (``acp/kas_grant_only_settings.py``, ``agent-spec-fields.md``).
_READ_TOOLS = ("read", "fs_read", "grep", "glob")
_GRANT_KEYS = {"web_fetch": ("trusted",), "subagent": ("trustedAgents",)}


def without_grants(tools_settings: dict) -> dict:
    """Folded *tools_settings* without the keys that only grant.

    ``allowedCommands`` is a limit only beside ``denyByDefault``, and a write's
    ``allowedPaths`` and ``fallbackAction`` only with ``fallbackAction: "deny"``; a
    boolean ``autoAllowReadonly`` lets more through; a key set to ``false``, ``[]``
    or ``{}`` switches nothing on. Every other key, and any malformed value, is kept.
    """
    from kiro_crew.acp.kas_permissions import (
        _SHELL_SETTINGS_KEYS,
        _WRITE_SETTINGS_KEYS,
        shell_denies_by_default,
        write_denies_by_default,
    )

    shell_deny = shell_denies_by_default(tools_settings)
    write_deny = write_denies_by_default(tools_settings)

    def grants_only(tool: str, key: str, value: Any) -> bool:
        if value is False or (isinstance(value, (list, dict)) and not value):
            return True  # a switch that is off, or an empty list, limits nothing
        if tool in _SHELL_SETTINGS_KEYS:
            return (key == "allowedCommands" and not shell_deny) or (
                key == "autoAllowReadonly" and isinstance(value, bool)
            )
        if tool in _WRITE_SETTINGS_KEYS:
            return key in ("allowedPaths", "fallbackAction") and not write_deny
        if tool in _READ_TOOLS:
            return key == "allowedPaths" or (key == "allowReadOnly" and isinstance(value, bool))
        if tool == "use_aws":
            return (key == "allowedServices" and isinstance(value, list)) or (
                key == "autoAllowReadonly" and isinstance(value, bool)
            )
        return key in _GRANT_KEYS.get(tool, ())

    out: dict = {}
    for tool, entry in tools_settings.items():
        if not isinstance(entry, dict):
            out[tool] = entry
            continue
        kept = {k: v for k, v in entry.items() if not grants_only(tool, k, v)}
        if kept:
            out[tool] = kept
    return out


def kas_lost_names(limits: dict) -> list[str]:
    """The ``toolsSettings.<tool>...`` limits a KAS session runs without.

    The entries KAS's translation does not carry (``spec_keys_without_carrier``,
    the reading its session notice uses), less those Kiro Crew's gate reads there,
    less uncarried grants (a grant KAS drops asks more, it lifts no limit), and
    less an uncarried ``web_fetch.blocked`` while KAS fails closed on one
    (``fails_closed_on_uncarried_blocked``): it then refuses every fetch.
    """
    from kiro_crew.acp.kas_agents import spec_keys_without_carrier
    from kiro_crew.acp.kas_unread_commands import (
        fails_closed_on_uncarried_blocked,
        is_denies_over_limit_item,
    )
    from kiro_crew.agent_sdk.tools_settings_reach import GATE_READ_MARK

    names = []
    for name in spec_keys_without_carrier(
        {"toolsSettings": limits}, translates_tools_settings=True
    ):
        if name.startswith("{"):
            # A ``deniedCommand`` notice record names its key inside.
            name = str(json.loads(name).get("deniedCommand", {}).get("key", ""))
        if not name.startswith("toolsSettings") or name.endswith(GATE_READ_MARK):
            continue
        if is_denies_over_limit_item(name):
            # A deny list too long to check loses its grants, never its limit.
            continue
        tool, _, rest = name.removeprefix("toolsSettings.").partition(".")
        key = rest.split(":", 1)[0].split(" ", 1)[0]
        if key in ("allowedCommands", "allowedPaths", "trusted", "trustedAgents"):
            continue
        if tool == "web_fetch" and key == "blocked" and fails_closed_on_uncarried_blocked():
            continue
        names.append(name)
    return names
