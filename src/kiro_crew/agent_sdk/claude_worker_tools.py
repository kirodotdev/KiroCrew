"""The claude built-ins a crewmate worker or a named agent keeps.

A worker whose crewmate file excludes a kiro-cli built-in (``shell``, ``fs_write``,
``@builtin/<tool>``, a tag such as ``write``) runs on claude with the session's
``tools`` option listing only the built-ins of the native tools it keeps, so a
built-in this table does not list is withheld, never let in: the claude a session
runs is the user's own Claude Code, whose built-ins change between releases.
:func:`excluded_builtin_rows` is also what decides, before spawn, whether such an
entry is carried at all (``mate_worker.uncarried_tool_limits_of``).

A named agent whose spec ``tools`` lists kiro-cli tools runs the same way from the
other side: the session's ``tools`` option lists only the built-ins of the tools
that list grants (:func:`claude_agent_builtin_tools`). One built-in a spec's
``excludedTools`` names as ``@builtin/<Name>`` is turned off by a bare
``permissions.deny`` rule instead (:func:`claude_builtin_deny_rules`).

Importing it loads no ACP module; each ACP-layer read (KAS's tool tags, an MCP
server's rule, the spawn asks) happens only when the function that needs it is called.
"""

from __future__ import annotations

from collections.abc import Iterable

from kiro_crew.platform.tool_names import (
    _ALL_BUILTINS_REFS,
    _BUILTIN_REF_PREFIX,
    canonical_kiro_cli_tool_name,
)

__all__ = [
    "CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL",
    "CLAUDE_WORKER_KEPT_BUILTINS",
    "claude_agent_builtin_tools",
    "claude_builtin_deny_rules",
    "claude_mcp_server_rule",
    "claude_side_builtin_tools",
    "claude_spawn_ask_rules",
    "claude_worker_builtin_tools",
    "excluded_builtin_rows",
]


def claude_mcp_server_rule(server: str) -> str:
    """The claude permission rule naming every tool of MCP *server* (``mcp__<server>``)."""
    from kiro_crew.acp.claude_mcp_names import claude_mcp_server_rule as _rule

    return _rule(server)


def claude_spawn_ask_rules(session_key: str, agent: str, app: str = "") -> tuple[str, ...]:
    """The sub-agent ask rules a claude session envelope built for *session_key*'s *agent*
    under *app* carries (``acp.claude_spawn_asks.claude_spawn_ask_rules``, profile included)."""
    from kiro_crew.acp.claude_spawn_asks import claude_spawn_ask_rules as _rules

    return _rules(session_key, agent, with_profile=True, app=app)


#: kiro-cli built-in -> every claude built-in that does its job. Kept apart from
#: ``acp.harness_tool_names.CLAUDE_TOOL_IDS_BY_KIRO_TOOL`` (hook naming) because this
#: one is pinned by the capture below, and its shell row lists every built-in that
#: runs or stops a command. Captured on Claude Code
#: 2.1.333: ``test/fixtures/acp_frames/claude/worker-native-tool-limits-live.jsonl``.
CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL: dict[str, tuple[str, ...]] = {
    "fs_read": ("Read",),
    "grep": ("Grep",),
    "glob": ("Glob",),
    "web_fetch": ("WebFetch",),
    "web_search": ("WebSearch",),
    "use_subagent": ("Task", "Agent"),
    "fs_write": ("Write", "Edit", "MultiEdit", "NotebookEdit"),
    "execute_bash": ("Bash", "Monitor", "PowerShell", "TaskStop"),
}

#: Built-ins such a worker keeps whatever it excludes: ``ToolSearch`` loads the
#: MCP tools claude defers.
CLAUDE_WORKER_KEPT_BUILTINS: tuple[str, ...] = ("ToolSearch",)


def excluded_builtin_rows(ref: str) -> tuple[str, ...]:
    """The :data:`CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL` rows an ``excludedTools`` *ref* takes out,
    or a ``tools`` *ref* grants.

    A tag KAS reads (``read``, ``write``, ``shell``, ``web``, ``subagent``) takes
    out every tool it selects; any other entry is read under Crew's name for it
    (``@builtin/shell`` and ``executeCmd`` are ``execute_bash``). Empty for an
    entry no row covers (``use_aws``, ``@builtin``, a glob), which no ``tools``
    list can carry.
    """
    from kiro_crew.acp.kas_permissions import SPEC_HOOK_TOOL_TAGS

    ref = ref.strip()
    names = SPEC_HOOK_TOOL_TAGS.get(ref) or (canonical_kiro_cli_tool_name(ref),)
    return tuple(name for name in names if name in CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL)


def claude_worker_builtin_tools(excluded: Iterable[str]) -> tuple[str, ...] | None:
    """The claude built-ins a worker whose spec excludes *excluded* keeps, or ``None``.

    ``None`` when no entry takes out a row, so the session keeps claude's whole
    preset. Otherwise every listed built-in of the rows left, then
    :data:`CLAUDE_WORKER_KEPT_BUILTINS`, in table order.
    """
    out = {row for ref in excluded for row in excluded_builtin_rows(ref)}
    if not out:
        return None
    kept = (
        tool
        for row, tools in CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL.items()
        if row not in out
        for tool in tools
    )
    return tuple(dict.fromkeys((*kept, *CLAUDE_WORKER_KEPT_BUILTINS)))


#: Built-ins a named agent's granted row keeps beyond its worker row: kiro-cli's
#: ``fs_read`` also lists a directory, which claude's ``Read`` cannot.
_AGENT_GRANT_EXTRAS: dict[str, tuple[str, ...]] = {"fs_read": ("Glob",)}


def claude_agent_builtin_tools(tools: object) -> tuple[str, ...] | None:
    """The claude built-ins a named agent whose spec ``tools`` is *tools* keeps, or ``None``.

    ``None`` when the value limits no built-in: a missing or non-list value, ``[]``
    (the zero-tool session, which keeps none), a list with no string entry, one
    with an entry that grants every built-in (``*``, ``@builtin``, ``@builtin/``,
    ``@builtin/*``), or one that grants every row. Otherwise every listed built-in
    of the rows the list grants, then :data:`CLAUDE_WORKER_KEPT_BUILTINS`. An entry
    no row covers (``@server``, ``use_aws``) grants no built-in.
    """
    entries = [t.strip() for t in tools if isinstance(t, str)] if isinstance(tools, list) else []
    if not entries or any(t == "*" or t in _ALL_BUILTINS_REFS for t in entries):
        return None
    granted = {row for entry in entries for row in excluded_builtin_rows(entry)}
    if granted >= CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL.keys():
        return None
    kept = (
        tool
        for row, row_tools in CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL.items()
        if row in granted
        for tool in (*row_tools, *_AGENT_GRANT_EXTRAS.get(row, ()))
    )
    return tuple(dict.fromkeys((*kept, *CLAUDE_WORKER_KEPT_BUILTINS)))


def claude_builtin_deny_rules(spec: object) -> tuple[str, ...]:
    """The claude built-ins *spec*'s ``excludedTools`` turns off, as bare deny rules.

    An entry ``@builtin/<Name>`` whose name starts with a capital letter, as Claude
    Code spells its built-ins and no kiro-cli tool is spelled, names a Claude Code
    built-in: ``@builtin/Workflow`` gives the rule ``Workflow``, ``@builtin/shell``
    none. Only an ASCII identifier is written, so ``@builtin/*``, a glob or a
    ``Bash(...)`` form stays as it is today.
    """
    excluded = spec.get("excludedTools") if isinstance(spec, dict) else None
    refs = [r.strip() for r in excluded if isinstance(r, str)] if isinstance(excluded, list) else []
    names = (ref[len(_BUILTIN_REF_PREFIX) :] for ref in refs if ref.startswith(_BUILTIN_REF_PREFIX))
    return tuple(
        dict.fromkeys(n for n in names if n[:1].isupper() and n.isascii() and n.isidentifier())
    )


def claude_side_builtin_tools(kept: tuple[str, ...] | None) -> tuple[str, ...]:
    """The read built-ins a claude Side Chat has when its agent keeps *kept* (``None``: all)."""
    from kiro_crew.acp.harness_tool_names import CLAUDE_READ_ONLY_BUILTINS

    return tuple(t for t in CLAUDE_READ_ONLY_BUILTINS if kept is None or t in kept)


def side_session_builtin_tools(
    agent: str | None, session_key: str, work_dir: str | None
) -> tuple[str, ...] | None:
    """The built-ins a Bot worker's claude Side Chat on *session_key* would start with now.

    Read from the projection that session's start reads (a confined side turn on
    claude's mirror), so a limit the start would refuse refuses here the same way.
    ``None`` for any agent but the worker.
    ``AcpProvider.worker_builtin_tools`` is what a live session did start with.
    Blocking.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT
    from kiro_crew.providers.mirrors.claude_code import ClaudeCodeMirror

    if agent != MATE_WORKER_AGENT:
        return None
    projection = ClaudeCodeMirror().session_projection(
        agent,
        permission_surface_owned=True,
        work_dir=work_dir,
        session_key=session_key,
        side_read_only=True,
    )
    return claude_side_builtin_tools(projection.builtin_tools)
