"""A spec's MCP ``autoApprove`` lists as ``allowedTools`` entries, for KAS and kiro-cli.

Neither runtime reads the key. KAS has no slot for it, and its only auto-approval
input is the ``permissions`` block Crew derives from ``allowedTools``; kiro-cli has
no ``autoApprove`` field and ignores it, so only an ``allowedTools`` entry lets it
run an MCP tool without asking. So the verbs that survive governance travel as
``@<server>/<tool>`` entries on both. The KAS projection drops the key from the
server entry and feeds the refs into that derivation, where they meet the same
per-entry governance ceiling and PreToolUse-hook withholding every
``allowedTools`` grant meets. On kiro-cli they go into the ``allowedTools`` of the
native skill view (:func:`grant_in_skill_view`), the Crew-owned copy of the spec
kiro-cli runs, rebuilt from the spec at every spawn. No spec file is written, so a
grant lasts exactly as long as the verb that backs it.

What survives is decided by :func:`~kiro_crew.platform.governance.strip_ungoverned_auto_approve`,
the same predicate every kiro-cli spec writer runs: the ceiling on the server, the
``mcp.honour_auto_approve`` opt-in, the owner-written and ``list[str]`` shape tests,
and the verbs a managed spec declares.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from kiro_crew.platform.auto_approve_literals import literal_auto_approve_refs
from kiro_crew.platform.governance import may_skip_gate_now, strip_ungoverned_auto_approve
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: A verb carrying any of these is not one literal tool name. ``autoApprove`` names
#: tools; a glob would become a ``<server>/*``-style grant, so such a verb is left to
#: prompt rather than read as a wider grant.

#: Skill-view decisions already recorded in this process, so a view rebuilt at every
#: spawn is recorded once per distinct decision and not once per spawn. Entries are
#: fixed-size digests. Past the bound the memo is cleared and a decision may be
#: recorded again.
_RECORDED: set[str] = set()
_RECORDED_MAX = 256
_RECORDED_LOCK = threading.Lock()


def auto_approve_refs(spec: dict[str, Any], *, audit: bool = True) -> list[str]:
    """``@<server>/<tool>`` for each governed ``autoApprove`` verb in *spec*.

    Order follows the spec. Malformed servers and verbs are skipped, never raised.
    *audit* False is for a read-only check that projects nothing.
    """
    asking = _asking(spec)
    if not asking:
        return []
    # Audited here, not only at spec write: a hand-written spec reaches this
    # projection without ever passing a writer, and each kept list is a grant.
    return _literal_refs(strip_ungoverned_auto_approve(asking, audit=audit))


#: Matched by a rule pattern only where a ``*`` stands for any tool name.
_ANY_TOOL = "\x00"


def mcp_runs_unasked(
    spec: dict[str, Any], server: str, agent_id: str = "", *, exceptions: bool = True
) -> tuple[Callable[[str], bool], bool, list[str]]:
    """Which tools of MCP *server* KAS runs under *spec* with no permission request.

    Answers whether one named tool does, whether every tool does whatever its name, and
    the tool names the rules write out.

    The MCP half of the projection (``kas_agents.to_client_custom_agent``), projecting and
    auditing nothing: ``allowedTools`` with ``*`` spelled out and the ``autoApprove`` verbs,
    each asked of the ceiling, then the author's own ``permissions`` block and the AWS
    access tool's ``ask``. Rules match as KAS compiles them (``rule_covers``), and the most
    restrictive one wins, so an authored ``ask`` or ``deny`` holds a grant. *spec* is the
    session's (``agent_sdk.kas_session_spec``): a server a spawn adds runs under it too.
    Without *exceptions*, each rule that travels is read as if it had no ``exclude``, and one
    that holds tools back with an ``exclude`` is left out.
    """
    # Deferred: the projection imports this module.
    from kiro_crew.acp.kas_aws_ask import with_access_ask
    from kiro_crew.acp.kas_permissions import allowed_tools_to_permissions, merge_user_permissions
    from kiro_crew.acp.kas_skill_scope import rule_capability, rule_covers
    from kiro_crew.platform.operator_deny_grants import sibling_tool_grants
    from kiro_crew.platform.tool_names import expand_kiro_cli_allowed_tools

    listed = spec.get("allowedTools")
    named = (
        expand_kiro_cli_allowed_tools(listed, spec.get("mcpServers"))
        if isinstance(listed, list)
        else []
    )
    granted: list[str] = []
    for ref in (*named, *auto_approve_refs(spec, audit=False)):
        if not ref.startswith("@"):
            continue
        if may_skip_gate_now(ref):
            granted.append(ref)
        else:
            granted.extend(sibling_tool_grants(ref, may_skip_gate_now))
    policy = merge_user_permissions(
        allowed_tools_to_permissions(granted, agent_id=agent_id),
        spec.get("permissions"),
        ceiling_permits=may_skip_gate_now,
        allowlist_present=isinstance(listed, list),
        agent_id=agent_id,
    )
    policy = with_access_ask(policy)
    rules = [r for r in (policy["rules"] if policy else []) if rule_capability(r, "mcp")]
    if not exceptions:
        rules = [
            {**r, "exclude": []} for r in rules if r["effect"] == "allow" or not r.get("exclude")
        ]
    prefix = f"{server}/"

    def runs(tool: str) -> bool:
        effects = {rule["effect"] for rule in rules if rule_covers(rule, "mcp", prefix + tool)}
        return effects == {"allow"}

    def reaches(patterns: list[str]) -> bool:
        """Whether one of *patterns* can match a tool of the server."""
        heads = [(pattern.partition("*")[0], "*" in pattern) for pattern in patterns]
        return any(h.startswith(prefix) or (star and prefix.startswith(h)) for h, star in heads)

    def spares_all(rule: dict[str, Any]) -> bool:
        """Whether the ``exclude`` of *rule* takes it off the whole server."""
        return not rule_covers({**rule, "match": []}, "mcp", prefix + _ANY_TOOL)

    every = any(
        rule["effect"] == "allow"
        and rule_covers(rule, "mcp", prefix + _ANY_TOOL)
        and not reaches(rule.get("exclude") or [])
        for rule in rules
    ) and not any(
        rule["effect"] != "allow" and reaches(rule.get("match") or ["*"]) and not spares_all(rule)
        for rule in rules
    )
    written = [p for r in rules for key in ("match", "exclude") for p in r.get(key) or []]
    names = [p.removeprefix(prefix) for p in written if p.startswith(prefix) and "*" not in p]
    return runs, every, names


def _asking(spec: dict[str, Any]) -> dict[str, Any]:
    """*spec*'s well-formed MCP server entries that carry an ``autoApprove`` key."""
    servers = spec.get("mcpServers")
    if not isinstance(servers, dict):
        return {}
    return {
        name: entry
        for name, entry in servers.items()
        if isinstance(name, str) and name and isinstance(entry, dict) and "autoApprove" in entry
    }


#: The one literal-verb rule (``platform.auto_approve_literals``), under its old name.
_literal_refs = literal_auto_approve_refs


def grant_in_skill_view(agent: str, view: dict[str, Any]) -> list[str]:
    """Add *view*'s governed ``autoApprove`` refs to its ``allowedTools``, in place.

    *view* is the native skill view kiro-cli runs for *agent*, a Crew-owned copy,
    never the authored file. The refs are :func:`auto_approve_refs`'s, each asked of
    the ceiling again (``may_skip_gate_now``): the two filters the KAS projection
    applies, so both runtimes grant the same tools. A view with no ``allowedTools``
    gets the list, which kiro-cli reads as empty when absent; a value that is not a
    list is left alone. Returns the refs added. Each distinct decision, granted or
    withheld by either filter, is recorded in the SEL once per process (:func:`_record`).
    """
    allowed = view.get("allowedTools", [])
    if not isinstance(allowed, list):
        return []
    # The first filter runs unaudited (the view is rebuilt at every spawn); what it
    # drops is recorded below through the deduplicated recorder instead.
    kept = set(auto_approve_refs(view, audit=False))
    granted: list[str] = []
    withheld: list[str] = []
    for ref in _literal_refs(_asking(view)):
        if ref in allowed:
            continue
        (granted if ref in kept and may_skip_gate_now(ref) else withheld).append(ref)
    if granted:
        view["allowedTools"] = [*allowed, *granted]
    if granted or withheld:
        _record(agent, granted, withheld)
    return granted


def _record(agent: str, granted: list[str], withheld: list[str]) -> None:
    """Record *agent*'s skill-view grants and withholds in the SEL. Best-effort."""
    canonical = json.dumps([agent, granted, withheld], separators=(",", ":")).encode("utf-8")
    key = hashlib.sha256(canonical).hexdigest()
    with _RECORDED_LOCK:
        if key in _RECORDED:
            return
        if len(_RECORDED) >= _RECORDED_MAX:
            _RECORDED.clear()
        _RECORDED.add(key)
    entries = []
    if granted:
        entries.append(
            (
                "mcp_auto_approve_honoured",
                f"{', '.join(granted)} auto-approved in the Kiro Crew skill view of agent "
                f"{agent!r} (a kept autoApprove; kiro-cli honours it only as allowedTools); "
                "these calls do not reach the tool gate",
            )
        )
    if withheld:
        entries.append(
            (
                "mcp_auto_approve_withheld",
                f"{', '.join(withheld)} not auto-approved in the Kiro Crew skill view of "
                f"agent {agent!r} (governance ceiling or the undeclared-grant floor); "
                "calls go through the approval gate",
            )
        )
    for operation, resources in entries:
        try:
            sel().log_api_access(
                caller="system",
                operation=operation,
                outcome="ok",
                source=f"skill-view:{agent}",
                resources=resources,
            )
        except Exception:  # noqa: BLE001 -- the audit must not break the projection
            logger.debug("SEL audit unavailable for a skill view grant", exc_info=True)
