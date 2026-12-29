"""Hold a KAS call at ``ask`` when only Crew's gate enforces the spec's limit on it.

``write.fallbackAction: "deny"``, ``shell.denyByDefault``, the ``deniedCommands`` and
write ``deniedPaths`` the gate checks, a bot worker's unjudged denies and the limits
a sub-agent run carries from the agents above it have no KAS rule: Crew's gate
applies them on the call's ``session/request_permission``. A capability with no
rule is not always asked, though. An ``effect: allow`` rule in the user's own
``~/.kiro/settings/permissions.yaml`` decides the call inside KAS, and the gate
never sees it (live on kiro-cli 3.12.1: a write outside ``allowedPaths`` ran with no
request). An explicit ``ask`` in the agent's entry outranks that rule, as the hooks'
asks rely on (``kas_hook_coverage.withhold_hook_gated_auto_approval``), so each such
capability gets one. Nothing is granted or refused here: the gate answers the
request, and a call the spec pre-approves still runs with no prompt.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.acp.kas_permissions import CREW_SPEC_DENIES_KEY, UNPARSEABLE_SHELL_GUARD

#: The tool names a carried parent record lists as unreadable -> their capability.
_UNREAD_CAPABILITY = {"execute_bash": "shell", "fs_write": "fs_write", "web_fetch": "web_fetch"}
#: What a record Crew did not write is read as: every capability it could limit.
_ALL = frozenset(_UNREAD_CAPABILITY.values())
#: The unscoped shell ask, as KAS names it in a consent's ``matchedRule``; the same
#: rule the hooks add (``kas_spec_denies._HOOK_SHELL_ASK``).
_SHELL_ASK: dict[str, str] = {"capability": "shell", "effect": "ask"}
#: Where a relative path limit is anchored to tell whether it limits anything; only
#: whether a limit is there is read, never what it covers.
_ANCHOR = "/"


def _limited(limits: Any) -> set[str]:
    """The capabilities whose calls one entry's (or one parent record's) gate-only
    limits judge, read by the readers the session handle stamps the gate's limits
    with (``KasHarness.record_session_projection``, its mode-switch twin and
    ``kas_parent_limits.projected_parent_limits``), so an ask and the limit it
    brings to the gate cannot disagree. A record those readers cannot read holds
    every capability it could name."""
    from kiro_crew.acp.kas_parent_limits import _carried_unread
    from kiro_crew.acp.kas_permissions import _entry_shell_allowlist
    from kiro_crew.acp.kas_spec_denies import _entry_spec_denies, _entry_unjudged_denies
    from kiro_crew.acp.kas_spec_grants import _entry_shell_readonly
    from kiro_crew.acp.kas_write_allowlist import _entry_write_allowlist

    if not isinstance(limits, dict):
        return set()
    out: set[str] = set()
    if _entry_write_allowlist(limits, _ANCHOR) is not None:
        out.add("fs_write")
    if _entry_shell_allowlist(limits) is not None or _entry_shell_readonly(limits):
        out.add("shell")
    if _entry_unjudged_denies(limits):
        out.add("shell")
    if CREW_SPEC_DENIES_KEY in limits:
        record = _entry_spec_denies(limits, _ANCHOR)
        if record is None:
            out |= {"shell", "fs_write"}
        else:
            if record.denied_commands:
                out.add("shell")
            if record.denied_write_paths:
                out.add("fs_write")
    out |= {_UNREAD_CAPABILITY[t] for t in _carried_unread(limits) if t in _UNREAD_CAPABILITY}
    return out


def gate_limited_capabilities(entry: Any) -> set[str]:
    """Every capability *entry*'s own gate-only limits, and those of each agent above
    a sub-agent run (``kas_parent_limits.CREW_PARENT_LIMITS_KEY``), judge."""
    from kiro_crew.acp.kas_parent_limits import CREW_PARENT_LIMITS_KEY

    if not isinstance(entry, dict):
        return set()
    out = _limited(entry)
    if CREW_PARENT_LIMITS_KEY in entry:
        records = entry[CREW_PARENT_LIMITS_KEY]
        if not isinstance(records, list):
            return out | _ALL
        for record in records:
            out |= _limited(record.get("limits")) if isinstance(record, dict) else _ALL
    return out


def batch_limited_capabilities(custom_agents: Any) -> set[str]:
    """The capabilities any entry of a registered batch has a gate-only limit on.

    The gate judges a call by the limits of the entry the session runs now: the
    first entry, or any entry a KAS mode switch moves it to
    (``session_handle_kas``, the ``switched_*`` readers), and it stamps that entry's
    limits on its native sub-agents' requests too, whichever entry each runs. So any
    entry's limit may judge a call of any entry, and every entry asks for all of
    them."""
    out: set[str] = set()
    for entry in custom_agents if isinstance(custom_agents, list) else ():
        out |= gate_limited_capabilities(entry)
    return out


def crew_adds_shell_ask(custom_agents: Any, entry: Any) -> bool:
    """Whether the wire copy of *entry*, registered in *custom_agents*, gets the unscoped
    shell ``ask`` from :func:`with_gate_only_asks` rather than from its own rules.

    The gate reads a request that ask matched like the hook's own
    (``kas_spec_denies.with_kas_verdict``, ``hookShellAsk``): Crew's hold, not an
    author's restriction, so it withholds no grant. An entry whose own rules already
    hold that ask keeps it binding as written."""
    if not isinstance(entry, dict):
        return False
    if "shell" not in batch_limited_capabilities(custom_agents):
        return False
    own = entry.get("permissions")
    rules = own.get("rules") if isinstance(own, dict) else None
    return not (isinstance(rules, list) and _SHELL_ASK in rules)


def with_gate_only_asks(entry: dict[str, Any], capabilities: set[str]) -> dict[str, Any]:
    """*entry* with an unscoped ``ask`` per capability in *capabilities*, after its own
    rules, and for the shell the :data:`UNPARSEABLE_SHELL_GUARD` ``deny`` the hooks'
    shell ask comes with, so a command KAS cannot parse stays refused. Rules already
    there are not added twice. A copy; *entry* is not changed."""
    if not capabilities:
        return entry
    asks: list[dict[str, Any]] = [
        {"capability": capability, "effect": "ask"} for capability in sorted(capabilities)
    ]
    if "shell" in capabilities:
        asks.append({"capability": "shell", "match": [UNPARSEABLE_SHELL_GUARD], "effect": "deny"})
    own = entry.get("permissions")
    block = dict(own) if isinstance(own, dict) else {}
    rules = block.get("rules")
    kept: list[Any] = rules if isinstance(rules, list) else []
    block["rules"] = [*kept, *(rule for rule in asks if rule not in kept)]
    return {**entry, "permissions": block}
