"""The opencode 2.x permission seed and the guard that reads it back.

On major 2 Crew seeds the native v2 ``permissions`` array, mounts its own servers in
the same inline document with ``codemode: false``, and judges the harness's own
resolution through ``debug agents --standalone`` (every agent's ordered rules) and
``debug config --standalone`` (every config source). Everything here is pure: the
children run in :mod:`kiro_crew.acp.harness.opencode`, which hands their stdout in.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

#: The agents every 2.6.5 resolution lists. A read-back missing one is not a
#: resolution this guard was measured against.
OPENCODE_V2_PINNED_AGENTS = (
    "build",
    "compaction",
    "explore",
    "general",
    "plan",
    "summary",
    "title",
)

#: Code Mode's own tool. A script it runs can call built-ins and ``fetch`` with no
#: permission prompt at all, and nested MCP calls ask under its name, so it is denied.
OPENCODE_V2_EXECUTE = "execute"
#: opencode's sub-agent tool, denied because no child permission forwarding over ACP
#: has been measured on 2.x.
OPENCODE_V2_SUBAGENT = "subagent"

#: Built-ins 2.6.5 offers as direct tools once ``execute`` is denied, that are judged
#: by their own name. Some were measured running with no prompt under an ask-all seed
#: (``automation_list``, ``opencode_models``, ``opencode_session_create``,
#: ``opencode_worktree_list``), so all are denied by exact name: a wildcard rule leaves
#: some offered.
#: ``opencode_worktree_remove`` is not here: it is judged by the ``edit`` rule and asks.
OPENCODE_V2_PINNED_BUILTINS = (
    "automation_create",
    "automation_delete",
    "automation_list",
    "automation_pause",
    "automation_resume",
    "automation_update",
    "classify",
    "generate_image",
    "generate_video",
    "opencode_list_mcp_events",
    "opencode_list_mcp_resources",
    "opencode_models",
    "opencode_read_mcp_resource",
    "opencode_session_create",
    "opencode_session_interrupt",
    "opencode_session_move",
    "opencode_session_prompt",
    "opencode_session_rename",
    "opencode_worktree_create",
    "opencode_worktree_list",
)

_EFFECTS = frozenset({"allow", "ask", "deny"})
_MASKED = "***"
_ASK_ALL = ("*", "*", "ask")
_SOURCE_TYPES = frozenset({"document", "directory"})
_Rule = tuple[str, str, str]


def _rule(action: str, effect: str) -> dict[str, str]:
    return {"action": action, "resource": "*", "effect": effect}


def opencode_v2_seeded_denies(deny_rules: Collection[str]) -> tuple[str, ...]:
    """Every action the v2 seed denies, in seed order."""
    return (
        *deny_rules,
        OPENCODE_V2_SUBAGENT,
        OPENCODE_V2_EXECUTE,
        *OPENCODE_V2_PINNED_BUILTINS,
    )


def opencode_v2_permissions(deny_rules: Collection[str]) -> list[dict[str, str]]:
    """The v2 ``permissions`` array: ask for everything, then each deny after it."""
    return [_rule("*", "ask"), *(_rule(a, "deny") for a in opencode_v2_seeded_denies(deny_rules))]


def _ambient_denies(ambient: Mapping[str, Any]) -> frozenset[str]:
    """Every action the ambient ``permission`` map or ``permissions`` array denies."""
    denied: set[str] = set()
    legacy = ambient.get("permission")
    if legacy == "deny":
        denied.add("*")
    elif isinstance(legacy, Mapping):
        for action, value in legacy.items():
            values = value.values() if isinstance(value, Mapping) else (value,)
            if "deny" in values:
                denied.add(str(action))
    rules = ambient.get("permissions")
    for rule in rules if isinstance(rules, list) else ():
        if isinstance(rule, Mapping) and rule.get("effect") == "deny":
            denied.add(str(rule.get("action", "*")))
    return frozenset(denied)


def opencode_v2_routing_document(
    ambient: Mapping[str, Any], deny_rules: Collection[str], crew_servers: Mapping[str, dict]
) -> tuple[dict[str, Any], str]:
    """The inline v2 config document, merged over *ambient*, and any issue.

    The ambient document keeps every key except the permission settings, which are
    Crew's. An ambient deny Crew does not seed itself refuses, because Crew's ask rule
    would replace it, as the same deny in an opencode.json does. An ambient ``mcp`` entry under one of Crew's server names refuses:
    opencode merges entries key by key, so it would change Crew's server.
    """
    seeded = frozenset(opencode_v2_seeded_denies(deny_rules))
    denied = sorted(_ambient_denies(ambient) - seeded)
    if denied:
        return {}, (
            f"OPENCODE_CONFIG_CONTENT denies {', '.join(map(repr, denied))}, and Kiro Crew's "
            "ask rule would override that deny"
        )
    merged: dict[str, Any] = {
        k: v for k, v in ambient.items() if k not in ("permission", "permissions")
    }
    raw_mcp = merged.get("mcp")
    ambient_mcp: dict[str, Any] = dict(raw_mcp) if isinstance(raw_mcp, Mapping) else {}
    clash = sorted(set(ambient_mcp) & set(crew_servers))
    if clash:
        return {}, (
            f"OPENCODE_CONFIG_CONTENT already mounts {', '.join(map(repr, clash))}, a name "
            "Kiro Crew mounts its own server under"
        )
    merged["permissions"] = opencode_v2_permissions(deny_rules)
    if crew_servers or ambient_mcp:
        merged["mcp"] = {**ambient_mcp, **{k: dict(v) for k, v in crew_servers.items()}}
    return merged, ""


@dataclass
class OpencodeV2Mounts:
    """Crew's session array as inline v2 config entries."""

    servers: dict[str, dict[str, Any]] = field(default_factory=dict)
    launches: dict[str, dict[str, Any]] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    kept: list[dict[str, Any]] = field(default_factory=list)
    withheld: list[tuple[str, str]] = field(default_factory=list)


def _pairs(raw: Any) -> dict[str, str] | None:
    if raw is None:
        return {}
    if not isinstance(raw, list):
        return None
    out: dict[str, str] = {}
    for pair in raw:
        if not isinstance(pair, dict) or not isinstance(pair.get("name"), str):
            return None
        out[pair["name"]] = str(pair.get("value", ""))
    return out


def opencode_v2_mounts(
    elements: Collection[Mapping[str, Any]], *, python: str, new_id: Callable[[], str]
) -> OpencodeV2Mounts:
    """Turn the session's ``mcpServers`` elements into inline entries with ``codemode: false``.

    A stdio element becomes a launcher entry whose argv carries only a stamp id from
    *new_id*; its real command and environment go in ``launches`` for the stamp, and
    ``names`` maps the id back to the server. Every other element is withheld: a
    remote server's direct mount is not measured on 2.x, and the inline document
    reaches the harness's shell tool, so it has nowhere private for a URL token.
    """
    from kiro_crew.opencode_mcp_launch import MODULE
    from kiro_crew.platform_compat import isolated_python_argv

    out = OpencodeV2Mounts()
    for element in elements:
        name = element.get("name")
        if not isinstance(name, str) or not name:
            continue
        if name in out.servers:
            out.withheld.append((name, "another server of this session has the same name"))
            continue
        kind = element.get("type")
        if isinstance(element.get("command"), str) and kind in (None, "stdio"):
            env = _pairs(element.get("env"))
            args = element.get("args") or []
            if env is None or not isinstance(args, list):
                out.withheld.append((name, "its element is malformed"))
                continue
            stamp_id = str(new_id())
            out.servers[name] = {
                "type": "local",
                "command": isolated_python_argv("-P", "-m", MODULE, stamp_id, executable=python),
                "codemode": False,
            }
            out.launches[stamp_id] = {"argv": [element["command"], *map(str, args)], "env": env}
            out.names[stamp_id] = name
        elif kind == "http":
            out.withheld.append((name, "remote servers are not measured on opencode 2.x"))
            continue
        else:
            out.withheld.append((name, f"opencode 2.x does not mount a {kind or 'stdio'} server"))
            continue
        out.kept.append(dict(element))
    return out


def crew_only_native_mounts_refusal(
    native: Collection[str], kind: str, bin_env_var: str
) -> tuple[str, str]:
    """The refusal of a Bot chat, conductor or sub-agent while opencode mounts *native*.

    Those chats run only Crew's servers. On 1.x the operator's are switched off and
    read back; on 2.x that switch-off is not measured, so the launch refuses.
    """
    names = ", ".join(map(repr, native))
    return (
        f"opencode 2.x mounts {names} from its own config beside Kiro Crew's servers for a "
        f"{kind}, which runs only Kiro Crew's, and switching them off is not measured on 2.x",
        f"Remove {names} from your opencode config (the global or project opencode.json, or "
        f"OPENCODE_CONFIG_CONTENT), or set {bin_env_var} to an opencode 1.x binary, then "
        "start a new session.",
    )


def parse_opencode_v2_json(stdout: str) -> Any:
    """The whole of *stdout* as JSON, or ``None``. 2.x prints no banner."""
    try:
        return json.loads(stdout)
    except (TypeError, ValueError):
        return None


def _wildcard(value: str, pattern: str) -> bool:
    from kiro_crew.acp.harness.opencode import _opencode_wildcard_match

    return _opencode_wildcard_match(value, pattern)


def _hidden(trailing: list[_Rule], action: str) -> bool:
    """Whether the harness hides *action*, given only denies follow the ask block.

    One deny of every resource after the ask block is enough: every later rule is a
    deny too, so no resource of *action* resolves to anything else.
    """
    return any(
        _wildcard(action, rule[0]) and rule[1] == "*" and rule[2] == "deny" for rule in trailing
    )


@dataclass
class OpencodeV2ReadBack:
    """What the v2 guard found, for one spawn."""

    issue: str = ""
    remedy: str = ""
    denies_unenforced: frozenset[str] = frozenset()
    crew_mounts: frozenset[str] = frozenset()
    native_mounts: frozenset[str] = frozenset()
    native_entries: dict[str, Any] = field(default_factory=dict)
    config_model: str = ""


_CONFIG_REMEDY = (
    "Remove the rule or MCP server named above from your opencode config (the global "
    "or project opencode.json, an agent definition, or OPENCODE_CONFIG_CONTENT), then "
    "start a new session."
)
_RULES_REMEDY = (
    "Remove the permission rules that agent's definition or your opencode config (the "
    "global or project opencode.json, or OPENCODE_CONFIG_CONTENT) sets in place of Kiro "
    "Crew's, then start a new session."
)


def _refused(issue: str, remedy: str = _CONFIG_REMEDY) -> OpencodeV2ReadBack:
    return OpencodeV2ReadBack(issue=issue, remedy=remedy)


def _readable_rules(permissions: Any) -> list[_Rule] | None:
    """*permissions* as rules, or ``None`` when any part of it cannot be read."""
    if not isinstance(permissions, list):
        return None
    rules: list[_Rule] = []
    for entry in permissions:
        if not isinstance(entry, dict):
            return None
        action, resource, effect = entry.get("action"), entry.get("resource"), entry.get("effect")
        if not (isinstance(action, str) and isinstance(resource, str) and isinstance(effect, str)):
            return None
        if _MASKED in (action, resource, effect) or effect not in _EFFECTS:
            return None
        rules.append((action, resource, effect))
    return rules


def _model_name(raw: Any) -> str:
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        provider, model = raw.get("providerID"), raw.get("model") or raw.get("modelID")
        if isinstance(provider, str) and isinstance(model, str):
            return model if model.startswith(f"{provider}/") else f"{provider}/{model}"
    return ""


def _info(document: dict[str, Any]) -> dict[str, Any]:
    info = document.get("info")
    return info if isinstance(info, dict) else {}


def _servers(info: dict[str, Any]) -> dict[str, Any]:
    mcp = info.get("mcp")
    servers = mcp.get("servers") if isinstance(mcp, dict) else None
    return servers if isinstance(servers, dict) else {}


def judge_opencode_v2(
    agents_stdout: str,
    config_stdout: str,
    written: Mapping[str, Any],
    crew_servers: Collection[str],
    deny_rules: Collection[str],
    *,
    unreadable_remedy: str,
) -> OpencodeV2ReadBack:
    """Judge the 2.x resolution against the document Crew *written*.

    *crew_servers* are the server names Crew owns in that document and *deny_rules*
    its per-tool MCP denies. A deny rule the resolution does not put in force is
    recorded, not refused: the caller withholds its server. Every other finding
    refuses, as does any output this guard cannot read.
    """
    agents = parse_opencode_v2_json(agents_stdout)
    sources = parse_opencode_v2_json(config_stdout)
    if not isinstance(agents, list) or not agents or not isinstance(sources, list):
        return _refused("the resolved configuration could not be parsed", unreadable_remedy)
    if not all(isinstance(agent, dict) for agent in agents):
        return _refused(
            "the resolved agents include an entry Kiro Crew cannot read", unreadable_remedy
        )
    ids = [agent.get("id") for agent in agents]
    missing = [name for name in OPENCODE_V2_PINNED_AGENTS if name not in ids]
    if missing:
        return _refused(
            f"the resolved agents leave out {', '.join(missing)}, so the resolution is not "
            "one Kiro Crew has measured",
            unreadable_remedy,
        )
    seeded = opencode_v2_seeded_denies(deny_rules)
    builtin_denies = frozenset(
        (OPENCODE_V2_SUBAGENT, OPENCODE_V2_EXECUTE, *OPENCODE_V2_PINNED_BUILTINS)
    )
    unenforced: set[str] = set()
    for agent in agents:
        name = str(agent.get("id"))
        rules = _readable_rules(agent.get("permissions"))
        if rules is None:
            return _refused(
                f"agent {name!r} carries a permission rule Kiro Crew cannot read",
                unreadable_remedy,
            )
        block = max((i for i, rule in enumerate(rules) if rule == _ASK_ALL), default=-1)
        if block < 0:
            return _refused(
                f"agent {name!r} has no ask-for-everything rule in force", _RULES_REMEDY
            )
        trailing = rules[block + 1 :]
        widening = [rule for rule in trailing if rule[2] != "deny"]
        if widening:
            action, resource, effect = widening[0]
            return _refused(
                f"agent {name!r} has {action}:{resource}:{effect} after Kiro Crew's ask rule, "
                "so those calls would not reach Kiro Crew's security gate"
            )
        for action in seeded:
            if _hidden(trailing, action):
                continue
            if action in builtin_denies:
                return _refused(f"agent {name!r} does not deny {action!r}", _RULES_REMEDY)
            unenforced.add(action)
    if not all(isinstance(s, dict) and s.get("type") in _SOURCE_TYPES for s in sources):
        return _refused(
            "the resolved configuration lists a source Kiro Crew cannot read", unreadable_remedy
        )
    documents: list[dict[str, Any]] = [s for s in sources if s.get("type") == "document"]
    written_permissions = written.get("permissions")
    raw_written_mcp = written.get("mcp")
    written_mcp: Mapping[str, Any] = raw_written_mcp if isinstance(raw_written_mcp, Mapping) else {}
    inline = []
    for document in documents:
        info = _info(document)
        servers = _servers(info)
        crew_view = {k: servers.get(k) for k in crew_servers}
        if (
            "path" not in document
            and info.get("permissions") == written_permissions
            and crew_view == {k: written_mcp.get(k) for k in crew_servers}
        ):
            inline.append(document)
    if len(inline) != 1:
        return _refused(
            "the resolved configuration does not show Kiro Crew's inline config exactly once",
            unreadable_remedy,
        )
    native_entries: dict[str, Any] = {}
    model = ""
    for document in documents:
        info = _info(document)
        servers = _servers(info)
        where = document.get("path") or "OPENCODE_CONFIG_CONTENT"
        if document is inline[0]:
            for crew in crew_servers:
                entry = servers.get(crew)
                if not isinstance(entry, dict) or entry.get("codemode") is not False:
                    return _refused(f"Kiro Crew's server {crew!r} is not mounted as direct tools")
                if entry.get("disabled") is True or entry.get("enabled") is False:
                    return _refused(f"Kiro Crew's server {crew!r} is switched off")
            native_entries.update({k: v for k, v in servers.items() if k not in crew_servers})
        else:
            clash = sorted(set(servers) & set(crew_servers))
            if clash:
                return _refused(
                    f"{where} mounts {', '.join(map(repr, clash))} under a name Kiro Crew "
                    "mounts its own server under, and opencode merges the two entries"
                )
            native_entries.update(servers)
            operator_rules = _readable_rules(info["permissions"]) if "permissions" in info else []
            if operator_rules is None:
                return _refused(
                    f"{where} carries a permission rule Kiro Crew cannot read", unreadable_remedy
                )
            for rule_action, _resource, rule_effect in operator_rules:
                if rule_effect == "deny" and rule_action not in seeded:
                    return _refused(
                        f"{where} denies {rule_action!r}, and Kiro Crew's ask rule would override "
                        "that deny"
                    )
        model = _model_name(info.get("model")) or model
    return OpencodeV2ReadBack(
        denies_unenforced=frozenset(unenforced),
        crew_mounts=frozenset(crew_servers),
        native_mounts=frozenset(native_entries),
        native_entries=native_entries,
        config_model=model,
    )
