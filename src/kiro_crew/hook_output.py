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

#: KAS's skill tool: the id a skill load's permission request states.
KAS_SKILL_TOOL = "disclose_context"
_SKILL_RESOURCE_PREFIX = "skill::"


def bounded_hook_output(text: str, cut: bool = False, notice: str = "") -> dict[str, object]:
    """``text`` cut to the cap, with ``truncated`` and the uncut ``output_length``.

    *cut* says *text* already holds only part of the result, or none of it, as does
    *notice*: a dropped result's notice, kept whole after the cut earlier output.
    """
    output = join_dropped_output(text, notice, HOOK_OUTPUT_CHAR_CAP) if notice else text
    return {
        "output": output[:HOOK_OUTPUT_CHAR_CAP],
        "truncated": cut or bool(notice) or len(text) > HOOK_OUTPUT_CHAR_CAP,
        "output_length": len(text),
    }


def join_dropped_output(earlier: str, notice: str, cap: int | None = None) -> str:
    """What a call shows once its result was dropped as oversize: the output it printed
    before, then *notice* (once), or *notice* alone when it printed nothing. Within
    *cap* characters, the earlier output is cut so the whole notice still fits."""
    if not notice:
        return earlier
    if earlier.endswith(notice):
        earlier = earlier.removesuffix(notice).removesuffix("\n\n")
    if cap is not None:
        earlier = earlier[: max(0, cap - len(notice) - 2)]
    return f"{earlier}\n\n{notice}" if earlier else notice


def spec_hook_output(text: str, cut: bool) -> dict[str, object]:
    """``text`` as given, for a hook Kiro Crew runs in kiro-cli's place: kiro-cli hands it all.

    *cut* says *text* holds only part of the redacted result.
    """
    return {"output": text, "truncated": cut, "output_length": len(text)}


def skill_load_response(tool: str | None, tool_input: object, response: dict) -> object:
    """*response* (:func:`spec_hook_output`) as a hook Kiro Crew runs gets it for a call
    of the KAS tool *tool* (None: the call's frame named none) whose kept input is
    *tool_input*.

    ``kiro-cli chat --agent-engine v3`` hands a ``disclose_context`` PostToolUse hook
    its ``tool_response`` as the load's text, its ``Skill directory: <dir>`` line
    first, and a skill-usage counter credits the load by that line (AIM's Kiro hook
    reads only a string). So a KAS skill load gets the text. The call is a skill load
    when its input names a plain ``skill::<name>`` id and no other tool is named: a
    load the agent ran without asking names no tool, and a ``steering::`` or ``tool::``
    disclosure uses the same tool. Every other call keeps the object.
    """
    if tool not in (None, KAS_SKILL_TOOL) or not _plain_skill_name(tool_input):
        return response
    if isinstance(response.get("output"), str):
        return response["output"]
    return response


def _plain_skill_name(tool_input: object) -> str:
    """The ``<name>`` of *tool_input*'s plain ``skill::<name>`` id, else ``""``."""
    if not isinstance(tool_input, dict):
        return ""
    resource = tool_input.get("id")
    if not isinstance(resource, str) or not resource.startswith(_SKILL_RESOURCE_PREFIX):
        return ""
    name = resource[len(_SKILL_RESOURCE_PREFIX) :]
    return "" if not name or "::" in name else name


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
    # A folder round's input is the folder, not its call's (``AcpEvent.folder_round``).
    if permission_request and getattr(event, "folder_round", False) is True:
        return
    # deferred: kiro_crew.hooks loads the ACP layer, which imports this module.
    from kiro_crew.hooks import hook_tool_input

    server = tool = ""
    if permission_request:
        server = str(getattr(event, "mcp_server_name", "") or "")
        tool = str(getattr(event, "tool_name", "") or "")
    tool_input = hook_tool_input(
        getattr(event, "raw_tool_params", None),
        getattr(event, "tool_input", None),
        mcp_server=server,
        tool_identity=tool,
    )
    if permission_request and getattr(event, "harness_tool_id", "") == KAS_SKILL_TOOL:
        tool_input = skill_load_input(tool_input)
    inputs[call_id] = tool_input


def skill_load_input(tool_input: dict | None) -> dict | None:
    """A KAS skill load's *tool_input*, plus the ``name`` the engine's own hooks get.

    The model asks for a skill as ``{"id": "skill::<name>"}``, which is what the call
    carries, while the engine hands its hooks ``{"name": "<name>"}``. So a skill-usage
    hook written for ``kiro-cli chat --agent-engine v3`` finds the key it reads. The
    name is read from the already-masked input, so the hook is shown nothing new. Only a
    plain ``skill::<name>`` id maps; any other id (``tool::``, ``steering::``, a
    plugin's qualified handle) keeps its input as it is. The call's own keys stay, and a
    ``name`` the input already has is never overwritten.
    """
    if not isinstance(tool_input, dict) or "name" in tool_input:
        return tool_input
    name = _plain_skill_name(tool_input)
    if not name:
        return tool_input
    return {**tool_input, "name": name}
