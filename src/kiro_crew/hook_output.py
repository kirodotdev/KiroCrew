"""The bound on ``tool_response.output`` handed to a ``PostToolUse`` hook.

Callers pass the redacted full output; the hook is told whether it was cut.
"""

from __future__ import annotations

#: The longest ``tool_response.output`` a Hooks-page hook is handed.
HOOK_OUTPUT_CHAR_CAP = 2000

#: The longest ``tool_response.output`` a hook Kiro Crew runs in kiro-cli's place is
#: handed, the figure kiro-cli is reported to hand such a hook of an MCP result.
SPEC_HOOK_OUTPUT_CHAR_CAP = 30000


def bounded_hook_output(text: str) -> dict[str, object]:
    """``text`` cut to the cap, with ``truncated`` and the uncut ``output_length``."""
    return {
        "output": text[:HOOK_OUTPUT_CHAR_CAP],
        "truncated": len(text) > HOOK_OUTPUT_CHAR_CAP,
        "output_length": len(text),
    }


def spec_hook_output(text: str, cut: bool) -> dict[str, object]:
    """``text`` as given, for a hook Kiro Crew runs in kiro-cli's place: kiro-cli hands it all.

    *cut* says *text* holds only part of the redacted result.
    """
    return {"output": text, "truncated": cut, "output_length": len(text)}
