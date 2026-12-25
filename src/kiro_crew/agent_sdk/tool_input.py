"""What application code reads of a tool call's cached input.

The agent-SDK boundary in front of ``acp.liveness`` and the ACP parser: the tool-stall
continue-nudge reads a stalled call's shell text the way the liveness oracle reads it, and
an approval kept for a call skips the purpose argument the parser reads as its label. Each
function looks the ACP module up when called, so a patch on it reaches every caller.
"""

from __future__ import annotations

import re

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


__all__ = ["is_tool_purpose_key", "shell_text"]
