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
from kiro_crew.platform.tool_names import _ALL_BUILTINS_REFS, expand_kiro_cli_tool_names

__all__ = [
    "SPEC_NOT_BOUNDED_RULES",
    "SUBAGENT_TOOL_NAMES",
    "TOOL_SEARCH_TOOL_NAMES",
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

#: The tool-search tool. Refused under ``TOOLS_ALLOWLIST`` (the RFC's open
#: question 1, decided for Phase 1): a search tool that loads tools is refused
#: until more captures show it finds nothing outside the bound.
TOOL_SEARCH_TOOL_NAMES: frozenset[str] = frozenset({"tool_search"})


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


def tools_wildcard(spec: Mapping[str, Any]) -> bool:
    """``tools`` is ``"*"``, holds ``"*"``, or holds a blanket built-in grant (``@builtin``)."""
    if spec.get("tools") == "*":
        return True
    rows = _rows(spec)
    return "*" in rows or any(row in _ALL_BUILTINS_REFS for row in rows)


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


def grants_subagent(spec: Mapping[str, Any]) -> bool:
    """``tools`` grants a sub-agent tool, under any harness's name for it."""
    return bool(_names(spec) & SUBAGENT_TOOL_NAMES)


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


def spec_not_bounded_rules(spec: Any) -> tuple[str, ...]:
    """The ids of every rule *spec* breaks; empty when it is bounded.

    A spec that is not a mapping breaks ``tools_not_a_list``: there is no list to bound.
    """
    if not isinstance(spec, Mapping):
        return ("tools_not_a_list",)
    return tuple(rule_id for rule_id, broken in SPEC_NOT_BOUNDED_RULES if broken(spec))
