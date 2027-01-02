"""A crewmate worker's spec policy: the ``hooks``, ``permissions`` and ``toolsSettings`` it runs under.

A template copied into the crewmate's file (``mate_worker_kit``) brings these three
fields along, and the crewmate's worker runs under them: the worker spec layers
them over the worker base (:func:`layer_policy`, called by
``mate_worker.merge_worker_spec``). Nothing from the file reaches the conductor
(the crewmate's own chat), which runs the stock spec (owner decision,
``docs/decisions``).

Carrying is exact or refused. A hook is added beside the base's (an array-form hook
document as the object-form entry Crew fires alike, :func:`object_form_hooks`),
a permission rule beside the base's rules, and a ``toolsSettings`` entry is copied whole for a
tool the base sets nothing for, when it sets only the keys of
:data:`CARRIED_TOOLS_SETTINGS`. A ``deniedCommands`` entry nobody can judge is
carried too and named by :func:`unjudged_denies`: the worker's gate then runs only
read-only shell commands (``gate_spec_tiers._tier_spec_unjudged_denies``). An ``mcp`` allow the worker's ``allowedTools``
would otherwise drop also lands as that list's matching ``@server[/tool]`` refs,
whether or not the base declares the server, and an unscoped built-in allow
(``subagent``, ``skill``) as the one tool name KAS derives it from. A field
that cannot land exactly (an entry for a tool the base already sets
differently, a ``permissions`` block KAS would refuse whole, an ``allow`` beside a
``policies`` bundle) raises :class:`SpecPolicyUncarried` naming it. The governance ceiling still
applies to the merged spec, so a grant the template declares is never wider than
the ceiling allows; KAS's projection relays a ``deny``/``ask`` rule as written and
an ``allow`` only where the ceiling permits it (``kas_permissions.merge_user_permissions``).

Only KAS applies the three fields on a worker session (:func:`applies_spec_policy`),
so a crewmate on any other backend is refused a template that sets them
(:func:`backend_refusal`). Stateless.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any

from kiro_crew.agent_sdk.kas_tool_view import (
    allow_granted_by_spec,
    allows_beside_bundle,
    builtin_allow_tool,
    bundle_ids,
    is_allow_rule,
    permission_allow_derivable,
    permissions_block_readable,
    permissions_block_refusal,
    spec_unjudged_denies,
    tools_settings_family,
    tools_settings_unenforced,
    without_policy_bundle,
)
from kiro_crew.mate_worker import WorkerKitUnreadable
from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings
from kiro_crew.user_json import copy_json_document

logger = logging.getLogger(__name__)

#: The spec fields a crewmate's file carries for its worker.
POLICY_KEYS = ("hooks", "permissions", "toolsSettings")


def applies_spec_policy(backend: str) -> bool:
    """Whether a crewmate's worker on *backend* runs its ``hooks``, ``permissions``
    and ``toolsSettings``.

    KAS only: it takes the merged spec over the wire, translates ``toolsSettings``
    and merges ``permissions`` (``kas_agents``), and Crew fires the hooks from the
    session's merged spec (``agent_sdk.spec_hooks``). claude runs none of the
    three, and kiro-cli reads its spec by name off disk, so a per-crewmate layer
    never reaches it.
    """
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    return backend == ACP_BACKEND_KAS


class SpecPolicyUncarried(WorkerKitUnreadable):
    """A crewmate's policy cannot be carried exactly; ``fields`` names what.

    A :class:`~kiro_crew.mate_worker.WorkerKitUnreadable`, so every caller that
    fails a session closed on an unreadable kit refuses this one the same way.
    """

    def __init__(self, fields: list[str], why: str = "") -> None:
        self.fields = list(dict.fromkeys(fields))
        detail = why or "they cannot be applied exactly"
        super().__init__(f"the Bot's {', '.join(self.fields)} cannot be carried: {detail}")


def uncarried(fields: list[str], why: str = "") -> SpecPolicyUncarried:
    """The refusal for *fields*, which could not be carried exactly."""
    return SpecPolicyUncarried(fields, why)


def _dicts(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def policy_of(spec: dict[str, Any]) -> dict[str, Any]:
    """The policy fields *spec* sets, each a copy; a field set to nothing is left out."""
    out: dict[str, Any] = {}
    for key in POLICY_KEYS:
        value = spec.get(key)
        if value is None or value == {} or value == []:
            continue
        out[key] = copy_json_document(value)
    return out


def unheld_policy(
    spec: dict[str, Any], base: dict[str, Any] | None, backend: str
) -> dict[str, Any]:
    """:func:`policy_of` *spec* less what the worker base *base* holds and *backend* runs.

    A hook, rule or tool setting the file repeats from the base asks *backend* for
    nothing the base does not, but only where *backend* runs that entry: the
    rest is the file's own policy, for *backend* to apply or refuse. On KAS that
    is every held entry; elsewhere it is only a held hook on an event Crew fires
    there (:func:`held_where_run`), so a repeated check, rule or tool setting
    that would go unenforced still counts. *base* ``None`` (unread) judges the
    whole policy.
    """
    policy = policy_of(spec)
    if base is None:
        return policy
    return without_held(policy, held_where_run(base, backend))


def held_where_run(base: dict[str, Any], backend: str) -> dict[str, Any]:
    """The part of *base*'s policy a crewmate's worker on *backend* runs.

    All of it on KAS. Elsewhere hooks only: all of *base*'s hook events where
    Crew fires every spec hook, the ones that cannot refuse a call where it fires
    only those, and nothing elsewhere. No backend but KAS applies ``permissions``
    or ``toolsSettings``.
    """
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.spec_hooks import _OBJECT_EVENT_TO_HOOK_EVENT, OBSERVER_HOOK_EVENTS

    if applies_spec_policy(backend):
        return base
    hooks = _dicts(base.get("hooks"))
    if capabilities_for(backend).crew_fires_spec_hooks:
        return {"hooks": hooks}
    if capabilities_for(backend).crew_fires_spec_observer_hooks:
        return {
            "hooks": {
                event: entries
                for event, entries in hooks.items()
                if _OBJECT_EVENT_TO_HOOK_EVENT.get(event) in OBSERVER_HOOK_EVENTS
            }
        }
    return {}


def without_held(policy: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """*policy* less every hook, permission rule and tool setting *base* already holds.

    What the worker base carries reaches the worker without the crewmate's file, so
    only what the template adds is written and judged. Compared as the layering
    dedupes: a hook per event, a rule, a tool's entry, each whole.
    """
    out: dict[str, Any] = {}
    hooks = policy.get("hooks")
    if isinstance(hooks, dict):
        held = _dicts(base.get("hooks"))
        kept_hooks: dict[str, Any] = {}
        for event, entries in hooks.items():
            have = held.get(event)
            if isinstance(have, list):
                held_entries = have
            elif have:
                held_entries = [have]
            else:
                held_entries = []
            seen = {_canon(e) for e in held_entries}
            listed = entries if isinstance(entries, list) else [entries]
            rest = [e for e in listed if _canon(e) not in seen]
            if rest:
                kept_hooks[event] = rest
        if kept_hooks:
            out["hooks"] = kept_hooks
    elif "hooks" in policy:
        out["hooks"] = hooks
    perms = policy.get("permissions")
    if (
        isinstance(perms, dict)
        and set(perms) <= {"rules"}
        and isinstance(perms.get("rules", []), list)
    ):
        held_rules = _dicts(base.get("permissions")).get("rules")
        seen = {_canon(r) for r in held_rules} if isinstance(held_rules, list) else set()
        rules = [r for r in perms.get("rules") or [] if _canon(r) not in seen]
        if rules:
            out["permissions"] = {"rules": rules}
    elif "permissions" in policy:
        out["permissions"] = perms
    settings = policy.get("toolsSettings")
    if isinstance(settings, dict):
        held_settings = _dicts(base.get("toolsSettings"))
        kept = {
            tool: entry
            for tool, entry in settings.items()
            if tool not in held_settings or _canon(held_settings[tool]) != _canon(entry)
        }
        if kept:
            out["toolsSettings"] = kept
    elif "toolsSettings" in policy:
        out["toolsSettings"] = settings
    return out


def hook_names(agent: str, hooks: Any) -> dict[str, str]:
    """The name each array-form hook document of agent *agent* has in its ``hooks`` ruleset.

    ``<agent>/<Event>/<name>`` by the document as written (:func:`_canon`), for
    :func:`object_form_hooks` to carry. Names are taken over the documents *agent*'s
    own reader reads, as it takes them (``agent_sdk.spec_hooks``), so one past its
    document cap has none, a name two documents share names neither, and such a
    document stays held.
    """
    if not isinstance(hooks, list):
        return {}
    from kiro_crew.agent import (
        _MAX_SPEC_HOOK_DOCUMENTS,
        _event_for_hook_trigger,
        normalize_spec_hooks,
    )
    from kiro_crew.agent_sdk.spec_hooks import (
        _OBJECT_EVENT_TO_HOOK_EVENT,
        UNFIRED_DOCUMENT_TRIGGERS,
        _matcher_ok,
    )
    from kiro_crew.hook_event_governance import with_stable_names

    found = [
        (entry, doc)
        for entry in hooks[:_MAX_SPEC_HOOK_DOCUMENTS]
        for doc in normalize_spec_hooks([entry], matcher_ok=_matcher_ok)
        if doc.get("trigger") not in UNFIRED_DOCUMENT_TRIGGERS
    ]
    out: dict[str, str] = {}
    for (entry, _), (doc, name) in zip(found, with_stable_names([d for _, d in found])):
        event = _OBJECT_EVENT_TO_HOOK_EVENT.get(_event_for_hook_trigger(doc["trigger"]) or "")
        if name and event:
            out[_canon(entry)] = f"{agent}/{event}/{name}"
    return out


def object_form_hooks(
    hooks: list[Any], names: dict[str, str] | None = None
) -> dict[str, list[dict[str, Any]]] | None:
    """Array-form *hooks* as the object form a KAS worker fires exactly alike, else ``None``.

    The worker spec holds ``hooks`` in kiro-cli's object form, and Crew fires the
    worker's hooks from it (``agent_sdk.spec_hooks``). A document Crew's reader
    accepts becomes the entry it fires the same way: a ``command`` action on one of
    the five object-form events, its ``matcher``, and ``timeout`` (seconds) as
    ``timeout_ms``. Whether a document is left out is
    ``hook_document_unsent_reason``'s call, through the ``kiro_crew.agent`` facade:
    one switched off (``enabled: false``) runs nowhere and is skipped. ``None`` when
    it leaves another out for any other reason, or the reader refuses a document.
    A document with a name of its own keeps the name the ``hooks`` ruleset knew it by,
    its entry in *names* (:func:`hook_names`, given only by a Bot's move or its repair,
    which record it in the Bot-move ledger), in ``hook_event_governance.CARRIED_NAME_KEY``;
    ``None`` for one *names* lacks.
    """
    from kiro_crew.agent import (
        UNSENT_DISABLED,
        _event_for_hook_trigger,
        hook_document_unsent_reason,
        normalize_spec_hooks,
    )
    from kiro_crew.agent_sdk.spec_hooks import _matcher_ok
    from kiro_crew.hook_event_governance import CARRIED_NAME_KEY, with_stable_names

    out: dict[str, list[dict[str, Any]]] = {}
    for entry in hooks:
        docs = normalize_spec_hooks([entry], matcher_ok=_matcher_ok)
        if not docs:
            return None
        doc = docs[0]
        reason = hook_document_unsent_reason(doc)
        if reason == UNSENT_DISABLED:
            continue
        if reason is not None:
            return None
        event = _event_for_hook_trigger(doc.get("trigger"))
        hook: dict[str, Any] = {"command": doc["action"]["command"]}
        if "matcher" in doc:
            hook["matcher"] = doc["matcher"]
        if "timeout" in doc:
            hook["timeout_ms"] = doc["timeout"] * 1000
        if with_stable_names([doc])[0][1]:
            name = (names or {}).get(_canon(entry))
            if name is None:
                return None
            hook[CARRIED_NAME_KEY] = name
        out.setdefault(str(event), []).append(hook)
    return out


def _layer_hooks(
    target: dict[str, Any], hooks: Any, lost: list[str], names: dict[str, str] | None
) -> None:
    if isinstance(hooks, list):
        hooks = object_form_hooks(hooks, names)
        if hooks == {}:
            return
    if not isinstance(hooks, dict):
        lost.append("hooks")
        return
    have = _dicts(target.get("hooks"))
    merged = {event: list(v) if isinstance(v, list) else [v] for event, v in have.items()}
    for event, entries in hooks.items():
        listed = merged.setdefault(str(event), [])
        seen = {_canon(e) for e in listed}
        for entry in entries if isinstance(entries, list) else [entries]:
            if _canon(entry) not in seen:
                listed.append(copy_json_document(entry))
                seen.add(_canon(entry))
    # Crew fires at most this many spec hooks and drops the rest, so a hook
    # layered past the cap would be written but never run.
    from kiro_crew.agent_sdk.spec_hooks import _MAX_SPEC_HOOKS

    if sum(len(v) for v in merged.values()) > _MAX_SPEC_HOOKS:
        lost.append("hooks")
        return
    target["hooks"] = merged


def _named_permissions(*blocks: Any) -> str:
    """``permissions`` with why KAS refuses the first of *blocks* it refuses whole."""
    for block in blocks:
        why = permissions_block_refusal(block)
        if why:
            return f"permissions ({why})"
    return "permissions"


def _layer_permissions(
    target: dict[str, Any], perms: Any, lost: list[str], *, worker: bool = False
) -> None:
    beside_bundle = (
        "permissions (allow rules beside a policies bundle; write them out "
        "without the bundle, or use allowedTools)"
    )
    if allows_beside_bundle(perms):
        # KAS's projection leaves out an allow beside a bundle, so the worker
        # could not keep it exactly.
        lost.append(beside_bundle)
        return
    # A bundle alone beside deny and ask rules is left out: they travel without it.
    perms = without_policy_bundle(perms)
    if not (
        isinstance(perms, dict)
        and set(perms) <= {"rules"}
        and isinstance(perms.get("rules", []), list)
    ):
        # A block KAS would refuse whole (a named bundle, an unknown key, a rule
        # it cannot parse) carries none of its denies either.
        lost.append(_named_permissions(perms))
        return
    have = _dicts(target.get("permissions"))
    rules = list(have.get("rules") or []) if isinstance(have.get("rules"), list) else []
    seen = {_canon(r) for r in rules}
    for rule in perms.get("rules") or []:
        if _canon(rule) not in seen:
            rules.append(copy_json_document(rule))
            seen.add(_canon(rule))
    merged = {**copy_json_document(have), "rules": rules}
    held_rules = have.get("rules")
    held = {_canon(r) for r in held_rules} if isinstance(held_rules, list) else set()
    if bundle_ids(merged) and any(
        is_allow_rule(r) and _canon(r) not in held for r in perms.get("rules") or []
    ):
        # The file's own bundle sits beside the merged rules, so KAS's projection
        # would leave a new allow out just the same.
        lost.append(beside_bundle)
        return
    if not permissions_block_readable(merged):
        # The template's own block first, so a rule index in the reason is the
        # template's numbering; the merged block only when the template reads alone.
        lost.append(_named_permissions(perms, merged))
        return
    allowed_tools = target.get("allowedTools")
    if worker and isinstance(allowed_tools, list):
        # With an ``allowedTools`` list present, KAS's projection drops an allow
        # that list could express itself. One the list already grants is no
        # loss; one it does not is carried as the list's own entries (``mcp``
        # refs, or a built-in tool name); any other would be written while the
        # worker still asks.
        lost.extend(
            f"permissions rule {i} (allow {rule.get('capability')})"
            for i, rule in enumerate(perms.get("rules") or [])
            if isinstance(rule, dict)
            and _canon(rule) not in held
            and permission_allow_derivable(rule)
            and not allow_granted_by_spec(rule, target)
            and not _carry_mcp_allow(rule, target)
            and not _carry_builtin_allow(rule, target)
        )
    target["permissions"] = merged


def mcp_allow_refs(rule: Any) -> list[str] | None:
    """The ``allowedTools`` refs that express ``mcp`` *rule*'s ``match``, deduplicated.

    ``server/*`` becomes ``@server`` and any other pattern ``@<pattern>``, the
    refs KAS's projection derives back into the same rule. ``None`` for a rule
    that is not ``mcp``, or whose ``match`` is not a list of strings. The worker
    merge (:func:`_carry_mcp_allow`) and the Add-abilities preview
    (``mate_worker_kit``) both read a carried allow through this one mapping.
    """
    if not isinstance(rule, dict) or rule.get("capability") != "mcp":
        return None
    match = rule.get("match") or []
    if not isinstance(match, list):
        return None
    refs = []
    for pattern in match:
        if not isinstance(pattern, str):
            return None
        server, _, tool = pattern.partition("/")
        refs.append(f"@{server}" if tool == "*" else f"@{pattern}")
    return list(dict.fromkeys(refs))


def _carry_builtin_allow(rule: dict[str, Any], target: dict[str, Any]) -> bool:
    """Add the ``allowedTools`` name that grants built-in allow *rule*, exactly.

    The name is :func:`builtin_allow_tool`'s, the one entry KAS's projection
    derives back into the same rule (``use_subagent`` for ``subagent``,
    ``disclose_context`` for ``skill``), so nothing wider than the rule is
    written; the governance ceiling still runs over the merged spec afterwards.
    An excluded tool is proved but not written, as :func:`_carry_mcp_allow`
    treats one. Returns whether the rule is granted.
    """
    name = builtin_allow_tool(rule)
    if not name:
        return False
    have = list(target.get("allowedTools") or [])
    new = [] if name in have else [name]
    if not allow_granted_by_spec(rule, {**target, "allowedTools": [*have, *new]}):
        return False
    excluded = set(target.get("excludedTools") or [])
    target["allowedTools"] = [*have, *(n for n in new if n not in excluded)]
    return True


def _carry_mcp_allow(rule: dict[str, Any], target: dict[str, Any]) -> bool:
    """Add the ``allowedTools`` refs that grant ``mcp`` allow *rule*, exactly.

    The refs are :func:`mcp_allow_refs`. They are added only when
    :func:`allow_granted_by_spec` then proves the rule granted, so nothing
    wider than the rule is written; the governance ceiling still runs over the
    merged spec afterwards. A ref for an excluded tool or a muted server is
    proved but not written: the merge already took those grants away, and the
    tool they name never reaches the worker. Returns whether the rule is granted.
    """
    refs = mcp_allow_refs(rule)
    if refs is None:
        return False
    have = list(target.get("allowedTools") or [])
    new = [r for r in refs if r not in have]
    if not allow_granted_by_spec(rule, {**target, "allowedTools": [*have, *new]}):
        return False
    excluded = set(target.get("excludedTools") or [])
    servers = _dicts(target.get("mcpServers"))
    target["allowedTools"] = [
        *have,
        *(
            r
            for r in new
            if r not in excluded
            and _dicts(servers.get(r[1:].partition("/")[0])).get("disabled") is not True
        ),
    ]
    return True


#: The one spelling a Bot's old shell ``toolsSettings`` entries are carried under.
_SHELL_KEY = "execute_bash"


def fold_shell_settings(settings: Any) -> Any:
    """*settings* with two or more shell-family entries (``shell``, ``execute_bash``) as one ``execute_bash``.

    kiro-cli files the spellings under one tool and reads only the first one in
    its alias group (``canonical_tools_settings``): that entry is what its
    worker ran under, so the fold keeps every key of it and no key of the
    others, whose grants never applied. Only ``deniedCommands`` is the union of
    all of them, so no deny is dropped. A fold that cannot be exact is not made:
    an entry that is not an object, or a ``deniedCommands`` that is not a list.
    """
    if not isinstance(settings, dict):
        return settings
    keys = [k for k in settings if tools_settings_family(k) == "shell"]
    if len(keys) < 2 or not all(isinstance(settings[k], dict) for k in keys):
        return settings
    _, dropped = canonical_tools_settings({k: settings[k] for k in keys})
    winner = next(k for k in keys if k not in dropped)
    merged = copy_json_document(settings[winner])
    denies: list[Any] = []
    for key in [winner, *dropped]:
        value = settings[key].get("deniedCommands", [])
        if not isinstance(value, list):
            return settings
        denies.extend(v for v in value if v not in denies)
    if denies:
        merged["deniedCommands"] = denies
    return {
        (_SHELL_KEY if k == keys[0] else k): (merged if k == keys[0] else v)
        for k, v in settings.items()
        if k not in keys or k == keys[0]
    }


def _layer_tools_settings(target: dict[str, Any], settings: Any, lost: list[str]) -> None:
    if not isinstance(settings, dict):
        lost.append("toolsSettings")
        return
    have = copy_json_document(_dicts(target.get("toolsSettings")))
    held_families = {tools_settings_family(t): t for t in have}
    for tool, entry in settings.items():
        alias = held_families.get(tools_settings_family(tool))
        if alias is not None and alias != tool and _canon(have[alias]) != _canon(entry):
            # Another spelling of the same tool (``shell`` for ``execute_bash``):
            # only the spelling kiro-cli reads first takes effect, so this one
            # could silently replace the other's limits.
            lost.append(f"toolsSettings.{tool}")
        elif tool not in have:
            have[tool] = copy_json_document(entry)
        elif _canon(have[tool]) != _canon(entry):
            # Two settings for one tool have no exact union: either one alone
            # would loosen or tighten the other.
            lost.append(f"toolsSettings.{tool}")
    lost.extend(_outside_allowlist(settings))
    # A listed key whose value KAS's translation drops would be copied but never
    # take effect, except a list that fails toward a prompt or a refusal
    # (:data:`_CARRIED_WHOLE`).
    lost.extend(
        f"toolsSettings.{path}"
        for path in tools_settings_unenforced(settings)
        if not _carried_whole(path)
    )
    if have:
        target["toolsSettings"] = have


#: The lists carried as written even when an entry of them is not enforced, by tool
#: family. A grant entry Crew cannot read grants nothing, so the call still asks
#: (``kas_unread_commands.name_unreadable_entries``, ``kas_permissions._paths_not_all_carried``);
#: a ``deniedCommands`` entry nobody can judge holds the worker's shell at the gate
#: (:func:`unjudged_denies`).
_CARRIED_WHOLE: dict[str, frozenset[str]] = {
    "shell": frozenset({"deniedCommands", "allowedCommands"}),
    "read": frozenset({"allowedPaths"}),
    "write": frozenset({"allowedPaths"}),
}


def _carried_whole(path: str) -> bool:
    """Whether the ``<tool>.<key>`` *path* names a list of :data:`_CARRIED_WHOLE`."""
    tool, sep, key = path.rpartition(".")
    family = tools_settings_family(tool)
    return bool(sep) and (
        key in _CARRIED_WHOLE.get(family, frozenset())
        or key in _CARRIED_INERT.get(family, frozenset())
    )


def unjudged_denies(spec: dict[str, Any]) -> list[str]:
    """The ``deniedCommands`` entries of *spec* that neither KAS nor Crew's gate can
    judge, as written.

    Read as the worker's projection reads them
    (``kas_spec_denies.unjudged_denied_commands``): an entry counts as judged when
    the gate reads it, or when its glob reaches KAS in the spec's own
    ``permissions`` or in the translation of its ``toolsSettings``. For the Add
    abilities notice; the worker's gate refuses its shell calls that are not
    read-only while any is left.
    """
    return spec_unjudged_denies(spec)


def conditional_denies(spec: dict[str, Any]) -> list[str]:
    """The ``deniedCommands`` entries of *spec* that only Crew's gate checks, as
    written, for the Add abilities notice.

    The gate refuses a command line they match whole and a command of a plain
    chain they name, and clears a command only when it splits into plain ones
    (``spec_denied_gate.shell_denies_match``), so the worker's gate refuses any
    other command that is not read-only while one is left. Kept apart from
    :func:`unjudged_denies`, which hold every such command.
    """
    return spec_unjudged_denies(spec, conditional=True)


#: The ``toolsSettings`` keys carried onto a worker, by tool family: the ones KAS
#: or Crew's gate is shown to apply on a worker session, exactly as on an ordinary
#: KAS session of the same agent. Crew's gate answers ``denyByDefault``,
#: ``autoAllowReadonly``, the ``allowedPaths`` and the write tool's
#: ``fallbackAction: "deny"``; KAS turns ``trustedAgents`` into a ``subagent``
#: allow. ``use_aws.allowedServices`` and ``use_aws.autoAllowReadonly`` only let
#: kiro-cli's AWS tool run unasked, a tool KAS does not have, so they are carried
#: as written (:data:`_CARRIED_INERT`). A write ``fallbackAction`` value KAS's
#: translation does not apply is still refused by name (:func:`_layer_tools_settings`),
#: and so is every other key (``fallbackAction`` on another tool, ``web_fetch.trusted``,
#: ``use_aws.deniedServices``, a key Crew does not know), in any form (owner
#: decision, ``docs/decisions``).
CARRIED_TOOLS_SETTINGS: dict[str, frozenset[str]] = {
    "shell": frozenset({"deniedCommands", "allowedCommands", "denyByDefault", "autoAllowReadonly"}),
    "read": frozenset({"deniedPaths", "allowedPaths"}),
    "write": frozenset({"deniedPaths", "allowedPaths", "fallbackAction"}),
    "web_fetch": frozenset({"blocked"}),
    # KAS turns ``availableAgents`` into a ``subagent`` deny, and Crew's spawn gate
    # reads the worker's merged spec for it (``agent_policy.parent_template_allowlists``).
    # ``autoAllow`` and ``defaultAgent`` are carried as written (:data:`_CARRIED_INERT`).
    "subagent": frozenset({"availableAgents", "trustedAgents", "autoAllow", "defaultAgent"}),
    "use_aws": frozenset({"allowedServices", "autoAllowReadonly"}),
}

#: Keys carried as written although no engine applies them, so an ordinary KAS
#: session of the agent ignores them too, and the worker behaves exactly as that
#: session does. The session-start notice still names them as not applied.
#: Neither KAS nor kiro-cli's documented sub-agent settings read the two
#: ``subagent`` keys. kiro-cli reads the two ``use_aws`` keys, but no engine on a
#: Bot's worker does: its policy runs on KAS only, which has no AWS tool and no
#: ``toolsSettings`` slot, and Crew's ``autoAllowReadonly`` readers are shell-only.
_CARRIED_INERT: dict[str, frozenset[str]] = {
    "subagent": frozenset({"autoAllow", "defaultAgent"}),
    "use_aws": frozenset({"allowedServices", "autoAllowReadonly"}),
}

#: Families carried under one spelling only. The spawn gate reads
#: ``availableAgents`` from the ``subagent`` key alone, so a ``use_subagent``
#: copy would reach KAS but not ``spawn_run``; ``trustedAgents`` follows the same
#: spelling.
_CARRIED_SPELLINGS: dict[str, frozenset[str]] = {"subagent": frozenset({"subagent"})}


def _outside_allowlist(settings: dict[str, Any]) -> list[str]:
    """The ``toolsSettings`` paths in *settings* outside :data:`CARRIED_TOOLS_SETTINGS`."""
    out: list[str] = []
    for tool, entry in settings.items():
        family = tools_settings_family(tool)
        spellings = _CARRIED_SPELLINGS.get(family)
        allowed = (
            CARRIED_TOOLS_SETTINGS.get(family)
            if spellings is None or tool in spellings
            else frozenset()
        )
        if not isinstance(entry, dict) or (allowed is None and not entry):
            out.append(f"toolsSettings.{tool}")
            continue
        out.extend(f"toolsSettings.{tool}.{key}" for key in entry if key not in (allowed or ()))
    return out


#: A sub-agent name with no pattern in it: the only kind a ``subagent`` allow's
#: ``match`` is proved to cover by listing it.
_LITERAL_AGENT_NAME = re.compile(r"[A-Za-z0-9_.\-]+")


def _web_fetch_trust_held(value: Any, merged: dict[str, Any]) -> bool:
    """``web_fetch.trusted``: the merged worker already fetches every URL unasked.

    Proved by :func:`allow_granted_by_spec`: the worker's own ``allowedTools``
    derive a bare ``web_fetch`` allow, which covers any URL the list trusts.
    """
    return (
        isinstance(value, list)
        and all(isinstance(v, str) for v in value)
        and allow_granted_by_spec({"capability": "web_fetch", "effect": "allow"}, merged)
    )


def _trusted_agents_held(value: Any, merged: dict[str, Any]) -> bool:
    """``subagent.trustedAgents``: a ``subagent`` allow the merged worker carries
    names every trusted agent.

    KAS turns the key into that same allow, so it adds nothing. Only literal
    names are proved: a pattern, in the list or in the allow's ``match``, is not
    read as covering anything, and an allow with an ``exclude`` does not count.
    """
    if not isinstance(value, list) or not value:
        return False
    if not all(isinstance(v, str) and _LITERAL_AGENT_NAME.fullmatch(v) for v in value):
        return False
    rules = _dicts(merged.get("permissions")).get("rules")
    named: set[str] = set()
    for rule in rules if isinstance(rules, list) else []:
        if (
            isinstance(rule, dict)
            and rule.get("capability") == "subagent"
            and rule.get("effect") == "allow"
            and not rule.get("exclude")
            and isinstance(rule.get("match"), list)
        ):
            named.update(m for m in rule["match"] if isinstance(m, str))
    return all(v in named for v in value)


#: The grant-only ``toolsSettings`` keys Add abilities leaves out of a template's
#: copy when the merged worker already grants what they grant, by tool family,
#: each with its proof. Kit time only. The worker merge still refuses
#: ``web_fetch.trusted`` in a file, so a hand-edited one fails closed (owner
#: decision, ``docs/decisions``); a ``subagent.trustedAgents`` is carried, so
#: leaving a covered one out only avoids a second allow.
HELD_GRANT_SETTINGS: dict[str, dict[str, Callable[[Any, dict[str, Any]], bool]]] = {
    "web_fetch": {"trusted": _web_fetch_trust_held},
    "subagent": {"trustedAgents": _trusted_agents_held},
}


def grant_settings_in(spec: dict[str, Any]) -> list[tuple[str, str]]:
    """The ``(tool, key)`` pairs of :data:`HELD_GRANT_SETTINGS` *spec*'s ``toolsSettings`` sets.

    Empty when one of those tool families is written under two spellings: kiro-cli
    drops one (``canonical_tools_settings``), and leaving a key out could change
    which one is kept, so the gates name the dropped spelling instead.
    """
    settings = spec.get("toolsSettings")
    if not isinstance(settings, dict):
        return []
    _folded, dropped = canonical_tools_settings(settings)
    if any(tools_settings_family(tool) in HELD_GRANT_SETTINGS for tool in dropped):
        return []
    out: list[tuple[str, str]] = []
    for tool, entry in settings.items():
        keys = HELD_GRANT_SETTINGS.get(tools_settings_family(tool), {})
        if isinstance(entry, dict):
            out.extend((str(tool), key) for key in entry if key in keys)
    return out


def held_grant_settings(spec: dict[str, Any], merged: dict[str, Any]) -> list[tuple[str, str]]:
    """The pairs of :func:`grant_settings_in` that merged worker spec *merged* already grants."""
    settings = _dicts(spec.get("toolsSettings"))
    return [
        (tool, key)
        for tool, key in grant_settings_in(spec)
        if HELD_GRANT_SETTINGS[tools_settings_family(tool)][key](settings[tool][key], merged)
    ]


def without_settings(spec: dict[str, Any], pairs: list[tuple[str, str]]) -> dict[str, Any]:
    """A copy of *spec* less each ``(tool, key)`` of *pairs* in its ``toolsSettings``.

    A tool entry left empty is dropped, and so is a ``toolsSettings`` left empty.
    """
    out = copy_json_document(spec)
    settings = out.get("toolsSettings")
    if not isinstance(settings, dict):
        return out
    for tool, key in pairs:
        entry = settings.get(tool)
        if isinstance(entry, dict):
            entry.pop(key, None)
            if not entry:
                settings.pop(tool)
    if not settings:
        out.pop("toolsSettings")
    return out


def layer_policy(
    target: dict[str, Any],
    policy: dict[str, Any],
    *,
    worker: bool = False,
    hook_names: dict[str, str] | None = None,
) -> None:
    """Layer *policy* (:func:`policy_of`) onto *target*, in place, exactly.

    Raises :func:`uncarried` naming every field that could not land as written;
    *target* is then partly layered and must be discarded. *worker* says *target*
    is the merged worker spec, whose ``allowedTools`` KAS's projection reads: an
    allow that list neither grants nor lets travel is then refused too.
    *hook_names* are the move's :func:`hook_names` for *policy*'s hook documents.
    """
    lost: list[str] = []
    if "hooks" in policy:
        _layer_hooks(target, policy["hooks"], lost, hook_names)
    if "permissions" in policy:
        _layer_permissions(target, policy["permissions"], lost, worker=worker)
    if "toolsSettings" in policy:
        _layer_tools_settings(target, policy["toolsSettings"], lost)
    if lost:
        raise uncarried(lost)


def backend_refusal(policy: dict[str, Any], backend: str) -> str | None:
    """Why a crewmate on *backend* cannot run a file carrying *policy*, else ``None``."""
    if not policy or applies_spec_policy(backend):
        return None
    from kiro_crew.acp_backends import backend_to_stored

    return (
        f"the Bot's {', '.join(sorted(policy))} cannot be applied on "
        f"{backend_to_stored(backend)}; run the Bot on kas"
    )
