"""What application code reads of a tool call's cached input.

The agent-SDK boundary in front of ``acp.liveness`` and the ACP parser: the tool-stall
continue-nudge reads a stalled call's shell text the way the liveness oracle reads it, an
approval kept for a call skips the purpose argument the parser reads as its label, and an
approval says why the agent asks. A function that needs the ACP module looks it up when
called, so a patch on it reaches every caller.
"""

from __future__ import annotations

import re
from typing import Any

# A cached JSON object input opens with ``{"``. Raw shell text, a shell brace group
# (``{ cmd; }``) included, does not, so it is never read as JSON.
_JSON_OBJECT_START_RE = re.compile(r'\s*\{\s*"')


def shell_text(tool_input: str) -> str:
    """The shell text of a cached tool input: a JSON object's ``command`` field.

    Any other input comes back as it is: raw shell text (JSON-looking words inside
    it included), a brace group, or a JSON object with no string ``command`` (a
    codex argv list). A brace group that opens ``{ "`` falls through unchanged
    unless it holds a ``"command": "`` literal.
    """
    if not _JSON_OBJECT_START_RE.match(tool_input):
        return tool_input
    from kiro_crew.acp import liveness

    return liveness._command_text(tool_input)


def is_tool_purpose_key(name: object) -> bool:
    """Whether argument *name* is the reserved one that only says why the call is made."""
    from kiro_crew.acp._dispatch_parts import surfaced_text

    return surfaced_text.is_tool_purpose_key(name)


def stated_reason(event: Any) -> str:
    """Why the agent says it makes *event*'s call, as an approval shows it.

    The reserved purpose argument, else a shell call's ``description``: a harness without
    that argument (KAS) has the agent say it there. Of a shell alone, since another
    tool's ``description`` can be what the call acts on, such as an issue's text.
    Redacted whole, by the host's policy too: a caller caps it, and a secret a cap cuts
    is one no redactor knows.
    """
    from kiro_crew.platform.context import redact_via_context

    reason = getattr(event, "tool_purpose", "") or ""
    params = getattr(event, "raw_tool_params", None)
    if not reason and getattr(event, "is_shell", False) and isinstance(params, dict):
        described = params.get("description")
        reason = described.strip() if isinstance(described, str) else ""
    return redact_via_context(reason) if reason else ""


__all__ = ["is_tool_purpose_key", "shell_text", "stated_reason"]
