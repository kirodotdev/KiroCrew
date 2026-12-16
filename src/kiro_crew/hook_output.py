"""What a ``PostToolUse`` hook is handed: the bound on its ``tool_response.output``,
and the call's ``tool_input``, kept from the call's PreToolUse side.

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


def keep_post_tool_input(
    inputs: dict[str, dict | None], event: object, *, permission_request: bool = False
) -> None:
    """Keep in *inputs*, by its call id, the ``tool_input`` *event*'s PreToolUse gets.

    *event* is a call's ``tool_call`` frame or, with *permission_request*, its
    permission request, and the turn loop hands what is kept to that call's
    ``PostToolUse``. It is built as the PreToolUse payload's is
    (:func:`kiro_crew.hooks.hook_tool_input`, from the same event, given the call's
    MCP server and tool name only on a permission request, as those fires are), so a
    PostToolUse hook is never shown more of a call than its PreToolUse, and a call
    that raised no PreToolUse gets what one would have. A later event of the call
    (its permission request after its frame) replaces it.
    """
    call_id = getattr(event, "tool_call_id", "") or ""
    if not call_id:
        return
    # deferred: kiro_crew.hooks loads the ACP layer, which imports this module.
    from kiro_crew.hooks import hook_tool_input

    server = tool = ""
    if permission_request:
        server = str(getattr(event, "mcp_server_name", "") or "")
        tool = str(getattr(event, "tool_name", "") or "")
    inputs[call_id] = hook_tool_input(
        getattr(event, "raw_tool_params", None),
        getattr(event, "tool_input", None),
        mcp_server=server,
        tool_identity=tool,
    )
