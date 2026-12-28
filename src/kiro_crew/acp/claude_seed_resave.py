"""Whether a seed Claude Code saved again is still the seed Crew wrote.

Claude Code writes ``settings.local.json`` back when it saves a choice there: it adds
the choice and puts the keys in its own order. :func:`_holds_crew_seed_claude_code_resaved`
drops those choices, puts Crew's key order back, and checks the text against the
durable record :mod:`kiro_crew.acp.seed_provenance` keeps for the file.

:mod:`kiro_crew.acp.client_claude_session` re-exports every name here, so a reader or a
patch of ``client_claude_session.<name>`` reaches the same object it reached before
these moved.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from kiro_crew.acp import seed_provenance
from kiro_crew.acp.claude_settings_sources import read_claude_settings_bytes

#: The keys of a seed in the order :func:`_render_claude_settings_payload` writes them.
_CLAUDE_SEED_KEY_ORDER = ("permissions", "availableModels", "model")
_CLAUDE_SEED_PERMISSIONS_KEY_ORDER = ("defaultMode", "deny", "ask")
#: What Claude Code adds to ``settings.local.json`` when it saves a choice there: a
#: project MCP server choice, or a tool allowed for good. Crew carries none of them.
_CLAUDE_CODE_SAVED_KEYS = frozenset(
    {"disabledMcpjsonServers", "enabledMcpjsonServers", "enableAllProjectMcpServers"}
)
_CLAUDE_CODE_SAVED_PERMISSION_KEYS = frozenset({"allow"})


def _claude_seed_text(data: dict[str, Any]) -> str:
    """The bytes Crew writes for a seed holding *data*."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _crew_seed_before_claude_code_resave(data: object) -> str | None:
    """The seed text Crew wrote, rebuilt from *data*, a seed Claude Code saved again.

    Claude Code adds the choices it saves and writes the keys back in its own order.
    Dropping those choices and putting Crew's order back gives Crew's text again.
    ``None`` when *data* holds any other key.
    """
    if not isinstance(data, dict):
        return None
    kept = {key: value for key, value in data.items() if key not in _CLAUDE_CODE_SAVED_KEYS}
    perms = kept.get("permissions")
    if not isinstance(perms, dict):
        return None
    perms = {k: v for k, v in perms.items() if k not in _CLAUDE_CODE_SAVED_PERMISSION_KEYS}
    if not set(kept) <= set(_CLAUDE_SEED_KEY_ORDER) or not set(perms) <= set(
        _CLAUDE_SEED_PERMISSIONS_KEY_ORDER
    ):
        return None
    kept["permissions"] = {k: perms[k] for k in _CLAUDE_SEED_PERMISSIONS_KEY_ORDER if k in perms}
    return _claude_seed_text({key: kept[key] for key in _CLAUDE_SEED_KEY_ORDER if key in kept})


def _holds_crew_seed_claude_code_resaved(path: Path) -> bool:
    """Whether *path* holds the seed Crew's durable record names, saved again by
    Claude Code with only the choices it saves added (:data:`_CLAUDE_CODE_SAVED_KEYS`).

    The proof is the file's own content: the rebuilt text must be the recorded bytes,
    so any rule an owner added, removed or changed fails it.
    """
    recorded = seed_provenance.recorded_durable(path)
    if recorded is None:
        return False
    try:
        raw = read_claude_settings_bytes(path, follow_links=False)
        text = None if raw is None else _crew_seed_before_claude_code_resave(json.loads(raw))
        # A lone surrogate json.loads let through cannot encode: no Crew seed holds one.
        return (
            text is not None
            and (len(text.encode("utf-8")), seed_provenance.digest(text)) == recorded
        )
    except (OSError, ValueError, RecursionError):
        return False
