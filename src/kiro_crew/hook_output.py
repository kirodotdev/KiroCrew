"""The bound on ``tool_response.output`` handed to a ``PostToolUse`` hook.

Callers pass the redacted full output; the hook is told whether it was cut.
"""

from __future__ import annotations

#: The longest ``tool_response.output`` a Hooks-page hook is handed.
HOOK_OUTPUT_CHAR_CAP = 2000


def bounded_hook_output(text: str) -> dict[str, object]:
    """``text`` cut to the cap, with ``truncated`` and the uncut ``output_length``."""
    return {
        "output": text[:HOOK_OUTPUT_CHAR_CAP],
        "truncated": len(text) > HOOK_OUTPUT_CHAR_CAP,
        "output_length": len(text),
    }


def spec_hook_output(text: str, cut: bool) -> dict[str, object]:
    """``text`` uncut, for a hook Kiro Crew runs in kiro-cli's place: kiro-cli hands it all.

    *cut* is ``AcpEvent.tool_output_cut``: the ACP layer kept only part of the result.
    """
    return {"output": text, "truncated": cut, "output_length": len(text)}
