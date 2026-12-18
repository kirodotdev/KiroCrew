"""The ``spec_not_bounded`` rules: when an agent spec widens its own ``tools`` list.

A run that requires :attr:`~kiro_crew.providers.mirrors.registry.HarnessGuarantee.TOOLS_ALLOWLIST`
is refused with ``spec_not_bounded`` when its materialized spec breaks any rule
here. Each rule is a pure function of the spec and returns ``True`` when the spec
breaks it, so one test can hold each rule on its own and the audit row can name
the rule by its id. Design: ``docs/request-for-change/rfc-app-run-tool-enforcement.md``,
section 2.

No caller yet: the spawn and session-start checks that read these arrive with
``require=`` (the RFC's Phase 2). The sent-entry check, which compares the final
``customAgents`` entry with the projected set, is Phase 2 too: it reads a batch,
not a spec.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from kiro_crew.agent_sdk.claude_worker_tools import CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL
from kiro_crew.platform.tool_names import canonical_kiro_cli_tool_name, expand_kiro_cli_tool_names
from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings

__all__ = [
    "CLAIM_ROW_LIMITS",
    "ENGINE_TAG_NAMES",
    "SPEC_NOT_BOUNDED_RULES",
    "SUBAGENT_PER_AGENT_PREFIXES",
    "SUBAGENT_TAGS",
    "SUBAGENT_TOOL_NAMES",
    "TOOL_SEARCH_TOOL_NAMES",
    "claim_row_limits",
    "mcp_tool_row",
    "spec_not_bounded_rules",
]

#: kiro-cli's sub-agent tool under every name a harness gives it: KAS's family
#: (``invoke_sub_agent``) and Claude Code's built-ins (``Task``, ``Agent``).
SUBAGENT_TOOL_NAMES: frozenset[str] = frozenset(
    {
        *expand_kiro_cli_tool_names(["use_subagent"]),
        *CLAUDE_WORKER_BUILTINS_BY_KIRO_TOOL["use_subagent"],
    }
)

#: The KAS engine's tags for its sub-agent tools, which a ``tools`` row selects as it
#: selects a tool id: every agent of the engine's registry gets one tool, tagged
#: ``subagent`` and ``@subagent`` (``acp.kas_subagent_targets``).
SUBAGENT_TAGS: frozenset[str] = frozenset({"subagent", "@subagent"})

#: How the engine names ONE agent's sub-agent tool: the tag ``subagent/<name>`` and
#: the tool id ``subagent_<name>``. A row that starts with either selects that agent.
SUBAGENT_PER_AGENT_PREFIXES: tuple[str, ...] = ("subagent/", "subagent_")

#: The characters that make a ``tools`` row a pattern, in any position: ``*`` and
#: ``?`` to the engine, ``[`` to an fnmatch reader. A required run takes literal
#: names only, so a row holding any of them is refused whatever it would match.
_PATTERN_CHARS = frozenset("*?[")

#: The tags the KAS engine gives its own tools: built-ins, sub-agent tools, MCP-served
#: and Powers tools. A ``@<name>`` row with one of these names selects the engine's
#: set, never an MCP server of that name.
ENGINE_TAG_NAMES: frozenset[str] = frozenset({"builtin", "subagent", "mcp", "powers"})

#: The tool-search tool, under kiro-cli's name and Claude Code's. Refused under
#: ``TOOLS_ALLOWLIST`` (the RFC's open question 1, decided for Phase 1): a spec that
#: grants a search tool is refused. A harness's own loader that every session is
#: offered with no row (KAS's ``load_resource``, Claude Code's ``ToolSearch``) is
#: judged by what it loads instead, in the claim's captures.
TOOL_SEARCH_TOOL_NAMES: frozenset[str] = frozenset({"tool_search", "ToolSearch"})


def _rows(spec: Mapping[str, Any]) -> list[str]:
    tools = spec.get("tools")
    if not isinstance(tools, list):
        return []
    return [t.strip() for t in tools if isinstance(t, str) and t.strip()]


def _names(spec: Mapping[str, Any]) -> set[str]:
    """Every tool id a ``tools`` row reaches: as written, and under Crew's name
    expanded into its KAS family, so an alias cannot slip a row past a rule."""
    rows = _rows(spec)
    return {*rows, *expand_kiro_cli_tool_names(rows)}


def _declared_servers(spec: Mapping[str, Any]) -> frozenset[str]:
    servers = spec.get("mcpServers")
    if not isinstance(servers, Mapping):
        return frozenset()
    return frozenset(k for k in servers if isinstance(k, str) and k not in ENGINE_TAG_NAMES)


def _tag_listed(row: str, servers: frozenset[str]) -> bool:
    """Whether the ``@`` *row* names a set Crew can list: one built-in
    (``@builtin/<name>``), the sub-agent tag (:func:`grants_subagent` refuses it), or
    a server the spec itself declares, whole or one of its tools."""
    if row in SUBAGENT_TAGS:
        return True
    name, _, tool = row[1:].partition("/")
    if name == "builtin":
        # ``@builtin`` and ``@builtin/`` grant every built-in; ``@builtin/*`` is a pattern.
        return bool(tool)
    return name in servers


def tools_wildcard(spec: Mapping[str, Any]) -> bool:
    """``tools`` grants a set Crew cannot list.

    ``tools`` is ``"*"``, or a row is a pattern (``*``, ``?`` or ``[`` anywhere,
    ``@builtin/...``, ``@server/...`` and tag forms included), a blanket built-in grant
    (``@builtin``), or a tag that names neither one built-in nor a server the spec's own
    ``mcpServers`` declares: an engine tag (``@mcp``, ``@powers``), or a tag the code
    cannot expand, refused closed. Only literal names pass.
    """
    if spec.get("tools") == "*":
        return True
    servers = _declared_servers(spec)
    for row in _rows(spec):
        if set(row) & _PATTERN_CHARS:
            return True
        if row.startswith("@") and not _tag_listed(row, servers):
            return True
    return False


def tools_not_a_list(spec: Mapping[str, Any]) -> bool:
    """``tools`` is absent or not a list (and not ``"*"``, which :func:`tools_wildcard` names).

    KAS would offer nothing: safe, but useless, so it is refused rather than run.
    """
    return spec.get("tools") != "*" and not isinstance(spec.get("tools"), list)


def include_mcp_json_not_false(spec: Mapping[str, Any]) -> bool:
    """``includeMcpJson`` is not exactly ``false``. Absent counts: the opt-in still
    decides which ``mcp.json`` servers KAS may start, so the template must say no."""
    return spec.get("includeMcpJson") is not False


def include_powers_true(spec: Mapping[str, Any]) -> bool:
    """``includePowers`` is ``true``. A user hand-edit can set it, and it is forwarded."""
    return spec.get("includePowers") is True


def _selects_subagent(row: str) -> bool:
    """Whether one literal ``tools`` *row* selects a sub-agent tool: by a harness's
    name for it, the engine's tags, or one agent's own tool. A pattern row is
    :func:`tools_wildcard`'s, whatever it would match."""
    if row in SUBAGENT_TOOL_NAMES or row in SUBAGENT_TAGS:
        return True
    return row.startswith(SUBAGENT_PER_AGENT_PREFIXES)


def _subagent_rows(spec: Mapping[str, Any]) -> set[str]:
    """Every name a ``tools`` row reaches (:func:`_names`), plus each ``@builtin/<x>``
    row's ``<x>`` under Crew's name and its KAS family, whatever ``<x>`` is."""
    rows = _rows(spec)
    inner = [
        canonical_kiro_cli_tool_name(row[len("@builtin/") :])
        for row in rows
        if row.startswith("@builtin/")
    ]
    return {*_names(spec), *inner, *expand_kiro_cli_tool_names(inner)}


def _lists_subagent_targets(spec: Mapping[str, Any]) -> bool:
    """``toolsSettings`` names agents its sub-agent tool may start, under any
    spelling of the sub-agent key: a non-empty ``availableAgents``.

    Every spelling is read, not only the one kiro-cli reads first, so a dropped
    duplicate cannot carry a list past the rule.
    """
    settings = spec.get("toolsSettings")
    if not isinstance(settings, Mapping):
        return False
    for key, value in settings.items():
        folded, _ = canonical_tools_settings({key: value})
        group = folded.get("subagent") if isinstance(folded, dict) else None
        if not isinstance(group, Mapping):
            continue
        listed = group.get("availableAgents")
        if isinstance(listed, (list, tuple)) and any(
            isinstance(name, str) and name.strip() for name in listed
        ):
            return True
        if isinstance(listed, str) and listed.strip():
            return True
    return False


def grants_subagent(spec: Mapping[str, Any]) -> bool:
    """The spec grants native delegation in any form.

    ``tools`` selects a sub-agent tool under any harness's name for it, the engine's
    ``subagent`` and ``@subagent`` tags, one agent's own ``subagent/<name>`` tag or
    ``subagent_<name>`` id (a pattern row is :func:`tools_wildcard`'s); or
    ``toolsSettings`` lists agents to start (``availableAgents``, under any spelling of
    the sub-agent key), which ``acp.kas_subagent_targets.project_subagent_targets``
    registers as helpers in the session's batch.
    """
    if any(_selects_subagent(row) for row in _subagent_rows(spec)):
        return True
    return _lists_subagent_targets(spec)


def grants_tool_search(spec: Mapping[str, Any]) -> bool:
    """``tools`` grants the tool-search tool."""
    return bool(_names(spec) & TOOL_SEARCH_TOOL_NAMES)


#: Every rule by the id an audit row names it by, in the RFC's order.
SPEC_NOT_BOUNDED_RULES: tuple[tuple[str, Callable[[Mapping[str, Any]], bool]], ...] = (
    ("tools_wildcard", tools_wildcard),
    ("tools_not_a_list", tools_not_a_list),
    ("include_mcp_json_not_false", include_mcp_json_not_false),
    ("include_powers_true", include_powers_true),
    ("grants_subagent", grants_subagent),
    ("grants_tool_search", grants_tool_search),
)


def mcp_tool_row(spec: Mapping[str, Any]) -> bool:
    """``tools`` holds an ``@server/<tool>`` row: one tool of an MCP server.

    Not a ``spec_not_bounded`` rule: KAS bounds such a row to the one tool. A claim
    whose harness mounts the whole server for it names this id in
    ``GuaranteeClaim.refuses_rows``, and that harness is left out of the run's
    candidates.
    """
    for row in _rows(spec):
        if not row.startswith("@"):
            continue
        name, _, tool = row[1:].partition("/")
        if tool and name not in ENGINE_TAG_NAMES:
            return True
    return False


#: The spec shapes a claim may refuse on its own harness, by id
#: (``GuaranteeClaim.refuses_rows``). A spec that shows one does not make the
#: run ``spec_not_bounded``; it only leaves that claim's harness out.
CLAIM_ROW_LIMITS: tuple[tuple[str, Callable[[Mapping[str, Any]], bool]], ...] = (
    ("mcp_tool_row", mcp_tool_row),
)


def claim_row_limits(spec: Any, rule_ids: tuple[str, ...]) -> tuple[str, ...]:
    """The ids among *rule_ids* (a claim's ``refuses_rows``) that *spec* shows.

    A spec that is not a mapping shows every one: there is no list to read.
    """
    if not isinstance(spec, Mapping):
        return tuple(rule_ids)
    return tuple(
        rule_id for rule_id, shows in CLAIM_ROW_LIMITS if rule_id in rule_ids and shows(spec)
    )


def spec_not_bounded_rules(spec: Any) -> tuple[str, ...]:
    """The ids of every rule *spec* breaks; empty when it is bounded.

    A spec that is not a mapping breaks ``tools_not_a_list``: there is no list to bound.
    """
    if not isinstance(spec, Mapping):
        return ("tools_not_a_list",)
    return tuple(rule_id for rule_id, broken in SPEC_NOT_BOUNDED_RULES if broken(spec))
