"""The ``permissions.bots`` scopes and the grant family they are stored under.

Kept apart from :mod:`kiro_crew.apps.manifest_sections`, which serves every name here
too, so the grant registry (``point_grants``, ``owner_approved_families``) can name the
family without loading the manifest blocks: each MCP helper loads the registry at start
and parses no manifest in a home without apps.
"""

from __future__ import annotations

from typing import Any


def _granted_list(value: Any) -> list[str]:
    """The entries of a list-valued GRANT, or nothing if it is not a list.

    A JSON scalar must NOT be coerced. `[str(x) for x in value]` over a STRING
    iterates its characters, so `"exposeToApps": "*"` would yield `["*"]` -- the
    wildcard -- and any string containing `*` or `/` produces that token too:
    `"api": "/api/chat"` gives the prefix `"/"`, which `app_token_path_allowed`
    matches against every path. A malformed grant has to deny, the same direction
    the boolean grants below fail in.
    """
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if v]


#: The entries ``permissions.bots`` may hold; ``apps.bot_grants`` grants only these.
#: ``"tools"`` is read only behind the ``bot_chat_app_tools`` preview
#: (``kiro_crew.bot_chat_app_tools``).
BOT_SCOPE_NAMES = ("read", "wake", "tools")


def _bot_scopes(value: Any) -> list[str]:
    """The known ``permissions.bots`` entries, each once, in manifest order."""
    out: list[str] = []
    for entry in _granted_list(value):
        if entry in BOT_SCOPE_NAMES and entry not in out:
            out.append(entry)
    return out


#: The staged grant family the Bot scopes are stored under (``point_grants``).
BOT_GRANT_FAMILY = "bots"
BOT_GRANT_FAMILIES = (BOT_GRANT_FAMILY,)


def bot_grant_entries(permissions: Any) -> dict[str, list[str]]:
    """The ``bots`` family a manifest's ``permissions`` (parsed or a raw dict) declares."""
    raw = (
        permissions.get("bots")
        if isinstance(permissions, dict)
        else getattr(permissions, "bots", None)
    )
    return {BOT_GRANT_FAMILY: _bot_scopes(raw)}
