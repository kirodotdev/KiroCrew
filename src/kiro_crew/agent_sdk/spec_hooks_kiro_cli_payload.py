"""The stdin kiro-cli gives an agent spec hook, and its names for hook events and tools.

Split out of :mod:`kiro_crew.agent_sdk.spec_hooks` to keep that module under its line
cap. That module re-exports the names other modules read and stays their import path.
"""

from __future__ import annotations

from collections.abc import Sequence

from kiro_crew.hooks import (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_STOP,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
)

#: kiro-cli's object-form event names, onto the events the hook store fires.
_OBJECT_EVENT_TO_HOOK_EVENT = {
    "agentSpawn": HOOK_EVENT_AGENT_SPAWN,
    "userPromptSubmit": HOOK_EVENT_USER_PROMPT_SUBMIT,
    "preToolUse": HOOK_EVENT_PRE_TOOL_USE,
    "postToolUse": HOOK_EVENT_POST_TOOL_USE,
    "stop": HOOK_EVENT_STOP,
}


#: The hook store's event names, as kiro-cli writes them in ``hook_event_name``.
_HOOK_EVENT_TO_OBJECT_EVENT = {v: k for k, v in _OBJECT_EVENT_TO_HOOK_EVENT.items()}

#: Every kiro-cli built-in a call can be named by: the row keys of
#: ``KAS_TOOL_IDS_BY_KIRO_TOOL`` and ``harness_tool_names.HARNESS_TOOL_TABLES``, and
#: every tool a kiro-cli tag selects (``SPEC_HOOK_TOOL_TAGS``; ``code`` reaches a
#: call as KAS's own id, outside every row), as
#: kiro-cli's V2 engine names it on a hook's stdin: ``(tool_name, tool_tags)`` from
#: ``BuiltInToolName``'s display name and ``category_tags`` plus ``@builtin``
#: (``agent/src/agent/tools/mod.rs``, ``agent_config/parse.rs`` ``tags``).
KIRO_CLI_BUILTIN_HOOK_NAMES: dict[str, tuple[str, tuple[str, ...]]] = {
    "execute_bash": ("shell", ("shell", "@builtin")),
    "fs_read": ("read", ("read", "@builtin")),
    "fs_write": ("write", ("write", "@builtin")),
    "grep": ("grep", ("read", "@builtin")),
    "glob": ("glob", ("read", "@builtin")),
    "web_fetch": ("web_fetch", ("web", "@builtin")),
    "web_search": ("web_search", ("web", "@builtin")),
    "use_subagent": ("subagent", ("subagent", "@builtin")),
    "code": ("code", ("read", "write", "@builtin")),
}


def _explicit_mcp_name(name: str) -> str | None:
    """*name* when it is an ``@server/tool`` form; else ``None``.

    Only the ``@builtin/<name>`` kind names are not MCP: a server whose own name
    starts with ``builtin`` (``@builtin__docs/delete_file``) is one.
    """
    if name.startswith("@") and not name.startswith("@builtin/"):
        server, sep, tool = name[1:].partition("/")
        return name if sep and server and tool else None
    return None


def _fused_mcp_name(name: str) -> str | None:
    """A ``mcp__server__tool`` *name* split at its first ``__``; else ``None``.

    A guess: a server whose own name holds ``__`` splits wrongly, so this is read
    only when no ``@server/tool`` form names the call.
    """
    if name.lower().startswith("mcp__"):
        server, sep, tool = name[5:].partition("__")
        return f"@{server}/{tool}" if sep and server and tool else None
    return None


def _kas_write_id(tool_names: Sequence[str]) -> str:
    """The KAS id of a call whose kiro-cli name is ``fs_write``.

    The first name is the kiro-cli row; a KAS id other than ``fs_write`` in that row
    (``str_replace``, ``fs_append``, ``delete_file``) follows it. A call none
    follows is ``fs_write`` itself, or a harness's own write tool.
    """
    # circular import: see spec_hook_tool_names.
    from kiro_crew.acp.kas_permissions import KAS_TOOL_IDS_BY_KIRO_TOOL

    row = KAS_TOOL_IDS_BY_KIRO_TOOL.get("fs_write") or ()
    return next((n for n in tool_names[1:] if n in row and n != "fs_write"), "fs_write")


def _kiro_cli_write_input(tool_input: dict, kas_id: str) -> dict:
    """*tool_input* of a write call, plus the keys kiro-cli's ``write`` states.

    kiro-cli V2's ``write`` input is tagged by ``command``
    (``agent/src/agent/tools/fs_write.rs``): ``create`` with ``path`` and
    ``content``, ``strReplace`` with ``path``, ``oldStr``, ``newStr`` and
    ``replaceAll``. KAS's ``fs_write`` states ``path`` and ``text``, and its
    ``str_replace`` ``path``, ``oldStr``, ``newStr`` and ``replace_all``
    (``tools/default/fs-write.ts``, ``str-replace.ts``). So a content or path guard
    written for kiro-cli finds its keys. Only those two map: KAS's ``fs_append``
    also states ``path`` and ``text``, and calling it ``create`` would tell a hook
    the fragment is the whole file, so it, like ``delete_file``, keeps its input
    as it is. KAS's own keys stay, and a key the input already has is never
    overwritten.
    """
    out = dict(tool_input)
    if kas_id == "str_replace" and "oldStr" in tool_input and "newStr" in tool_input:
        out.setdefault("command", "strReplace")
        if "replace_all" in tool_input:
            out.setdefault("replaceAll", tool_input["replace_all"])
    elif kas_id == "fs_write" and "text" in tool_input:
        out.setdefault("command", "create")
        out.setdefault("content", tool_input["text"])
    return out


def kiro_cli_hook_payload(payload: dict, event: str, tool_names: Sequence[str] | None) -> dict:
    """*payload* as kiro-cli writes an agent spec hook's stdin.

    Crew runs on kiro-cli's V2 engine (its ACP client allowlist pins ``kirocrew``
    there), and V2 sends every spec hook, object or array form, the same shape
    (``agent/src/agent/task_executor/mod.rs`` ``run_command_hook``): a camelCase
    ``hook_event_name``, the tool's full name (``shell``, ``read``, ``write``, or
    ``@server/tool``) with its ``tool_tags``, and a Stop's ``assistant_response``.
    A spec hook reads those here too, so a script that branches on them takes the
    branch it takes on kiro-cli. Crew's own keys stay, so a script reading them
    still works.

    *tool_names* are the names the hook's matcher met (``extra_hooks_tool_names``);
    without them the tool fields are left as they are. The FIRST name decides what
    the call is, because every table puts the call's own reading first: a native
    tool's kiro-cli row name (``fs_write`` for opencode's ``apply_patch`` and for
    goose's ``developer`` write alike), an MCP split's ``@server/tool``, or KAS's
    bare id. A first name in :data:`KIRO_CLI_BUILTIN_HOOK_NAMES` is that built-in.
    Any other call is an MCP tool when any name is one: an ``@server/tool`` form
    (built from the trusted server, so it is exact) wins over a fused
    ``mcp__server__tool`` name, which is split only when no such form exists. With
    neither, the call keeps its first name with no tags. The kind names a matcher
    meets (``@builtin``, ``@server``) never decide it.
    """
    out = dict(payload)
    out["hook_event_name"] = _HOOK_EVENT_TO_OBJECT_EVENT.get(event, event)
    if event == HOOK_EVENT_STOP:
        out["assistant_response"] = payload.get("assistant_text", "")
    if not tool_names:
        return out
    first = tool_names[0]
    builtin = KIRO_CLI_BUILTIN_HOOK_NAMES.get(first)
    if builtin is not None:
        out["tool_name"], tags = builtin
        out["tool_tags"] = list(tags)
        if first == "fs_write" and isinstance(payload.get("tool_input"), dict):
            out["tool_input"] = _kiro_cli_write_input(
                payload["tool_input"], _kas_write_id(tool_names)
            )
        return out
    mcp = next((full for n in tool_names if (full := _explicit_mcp_name(n))), None) or next(
        (full for n in tool_names if (full := _fused_mcp_name(n))), None
    )
    if mcp is not None:
        out["tool_name"] = mcp
        out["tool_tags"] = [mcp, f"@{mcp[1:].split('/', 1)[0]}", "@mcp"]
        return out
    out["tool_name"] = first
    out["tool_tags"] = []
    return out
