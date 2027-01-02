"""Register the agents a KAS session's sub-agent tool may name.

KAS's ``invoke_sub_agent`` (kiro-cli's ``use_subagent``) looks the name it is
given up in the session's agent registry: the ``customAgents`` batch plus the
on-disk profiles the engine keeps. The engine keeps no profile written for
kiro-cli (``allowedTools`` or ``toolsSettings`` and no ``permissions`` block), so
an agent the parent's ``toolsSettings.subagent.availableAgents`` names is found
only when the batch carries it. Each such agent is projected here through the
same translation as the session's own agent and appended to the batch, and the
session-start notice names every one that is not. The engine does keep a profile
that carries a ``permissions`` block, as the specs Kiro Crew writes do, so every
entry that mounts the tool also denies Kiro Crew's own agents
(:func:`deny_own_agents`).

A target whose limits Kiro Crew enforces only at its own gate is not registered.
The gate applies the shell ``denyByDefault`` allowlist, the write
``fallbackAction: "deny"`` allowlist, the ``deniedCommands`` and write
``deniedPaths`` lists a deny record (``CREW_SPEC_DENIES_KEY``) carries, and the
spec's own ``preToolUse`` hooks only to the agent the session runs: a native
sub-agent's request reaches the gate with that agent's limits, never its own, so
the target would run without its own limits. One target with hooks is registered:
the one whose every ``preToolUse`` hook the session agent's spec carries as the
same entry, which the turn fires on its calls too (:mod:`kiro_crew.acp.kas_target_hooks`).

With no ``availableAgents`` the engine's own roster answers. A parent that leaves
out built-in tools then gets the engine's wide bundled agents
(:data:`ENGINE_WIDE_AGENTS`) denied, as a refused target is
(:func:`deny_refused_targets`): those run with their own tool list, not the
parent's. That holds whether the parent mounts the generic tool or only per-agent
``subagent/<name>`` tools, which kiro-cli v3 lists instead of it: either starts a
sub-agent. Without the generic tool, a wide agent the parent's ``tools`` select
by name stays reachable, as a name it gives ``availableAgents`` does. The notice
then names only an agent the parent's ``tools`` list as
``subagent/<name>``, kiro-cli's own way to name a sub-agent: one whose file the
engine does not load, or one of those wide agents the parent was just denied.

Three more are not registered. A derived agent (``kirocrew-worker``,
``kirocrew-heartbeat``), because the check that its spec did not change while
the session started runs only on the snapshot of the agent the session runs. A
target that declares a Kiro Crew server the session's own agent does not,
because only the session's own agent's Crew servers are launched with this
session's identity (``kas_agents.hoist_servers_for_session``), so the target's
copy would refuse every call as ``identity_unattested``. And a target that
declares a pooled server (a name the session-level array carries as a broker
stub) other than as the session's own agent declares it: the stub launches the
session's own agent's declaration, and the projection drops the target's
declaration of that name, so the target's calls to its own server would reach
another one. A Crew server both declare, and a pooled server both declare
alike, are left out of the target's entry: the session-level array carries the
session's copy to every agent of the batch. That copy reaches the target whatever
its own declaration says, so a server the target's spec switches off
(``disabled``) is excluded whole from its entry (``@server`` in its
``excludedTools``) and is not counted as one it declares.

A registered target runs natively inside its session agent's turn, so the hooks
that turn fires meet its permission requests: the shared ones and the session
agent's own spec ``preToolUse`` hooks (``turn_spec_hooks._fire``). Its entry
withholds auto-approval for both, and the staleness check reads every entry of
the batch (:func:`registered_unprompted`), so a hook added later re-projects a
session whose target auto-approves what it covers. Its servers get the
session's ssh-agent verdict, as the session's own agent's do.
"""

from __future__ import annotations

import fnmatch
import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from kiro_crew.acp import kas_agents as kas_agents_mod
from kiro_crew.acp import kas_env_launch
from kiro_crew.acp.kas_permissions import (
    APPROVED_MCP_SERVER_PREFIX,
    CREW_ANSWERED_BUILTINS_KEY,
    CREW_ANSWERED_COMMANDS_KEY,
    CREW_ANSWERED_HOOK_HELD_KEY,
    CREW_ANSWERED_PATHS_KEY,
    CREW_ANSWERED_READ_PATHS_KEY,
    CREW_ANSWERED_WRITES_KEY,
    CREW_ONLY_ENTRY_KEYS,
    CREW_SETTINGS_MCP_KEY,
    CREW_SHELL_ALLOWLIST_KEY,
    CREW_SPEC_DENIES_KEY,
    CREW_WRITE_ALLOWLIST_KEY,
    _agent_glob,
    unprompted_capabilities,
    withhold_hook_gated_auto_approval,
)
from kiro_crew.acp.kas_prompt import prompt_unread_notice
from kiro_crew.acp.kas_spec_denies import gate_refused_blocked
from kiro_crew.acp.kas_target_hooks import (
    POLICY_REFUSED,
    OwnHooks,
    declared_hooks,
    hooks_left_out,
    one_profile_snapshot,
    session_cover,
    session_hooks,
    unfired_under,
)
from kiro_crew.acp.kas_tool_limits import with_switched_off_tools
from kiro_crew.agent_files import (
    OWNED_KIRO_AGENT_NAMES,
    is_mate_service_agent,
    is_owned_agent_name,
    kas_wire_agent_id,
)
from kiro_crew.agent_sdk.mcp_refs import entry_grants, entry_reaches
from kiro_crew.mcp_cleanup import NOT_LAUNCH_KEYS
from kiro_crew.mcp_provenance import (
    ASK_TOOLS_KEY,
    CHOSEN_TOOLS_KEY,
    COPIED_KEY,
    MOUNT_ONLY_KEY,
)
from kiro_crew.platform.tool_names import KAS_TOOL_FAMILY_BY_KIRO_CLI_NAME
from kiro_crew.sel import sel
from kiro_crew.validation_parts.input_bounds import is_registered_agent_name

logger = logging.getLogger(__name__)

#: The KAS id of the sub-agent tool, kiro-cli's ``use_subagent``.
KAS_SUBAGENT_TOOL = KAS_TOOL_FAMILY_BY_KIRO_CLI_NAME["use_subagent"][0]

#: What a KAS ``tools`` or ``excludedTools`` entry selects the sub-agent tool by:
#: its id and the two tags KAS 0.66.33 declares it under (``tags: [BUILTIN,
#: SUBAGENT_META]``). The engine's matcher takes an entry equal to one of these, or
#: a ``*`` or ``?`` pattern that matches one, so ``@builtin`` mounts it.
_SUBAGENT_TOOL_NAMES = (KAS_SUBAGENT_TOOL, "@builtin", "@subagent")

#: The server name whose ``@<name>/...`` refs built-in tools answer to as well.
_BUILTIN_TAG_NAME = "builtin"

#: What the tag of one agent's own sub-agent tool starts with: the engine tags the
#: tool that starts agent ``<name>`` ``subagent/<name>``.
_PER_AGENT_TAG = "subagent/"

#: How many agents found only through a ``*`` pattern one session registers. Each
#: is a whole projection at session start (a spec read, the governance checks, its
#: servers' launch files), so a ``*`` pattern over a large agents folder would slow
#: every session start. An agent named by an entry with no ``*`` never counts
#: toward it; the notice names the pattern matches past the cap.
MAX_SUBAGENT_TARGETS = 8

#: The rule KAS reads as "the sub-agent tool spawns nothing", as
#: ``kas_subagent_rules._available_agents_rules`` writes it (a list too long for one
#: rule among its cases) and as an author may write it in the spec's ``permissions``.
_SPAWNS_NOTHING = {"capability": "subagent", "effect": "deny"}

_NOT_FOUND = "no agent of that name was found"
_NO_MATCH = "it matches no agent"
#: A pattern's agents folders could not be read, so nothing was matched.
_FOLDER_UNREAD = "the agents folder could not be read"
#: Any error while setting a target up: its file, a fork's governance, a Bot's
#: held limits or an unexpected one; the log adds the cause.
_UNUSABLE = "it could not be set up for this chat"


class _Unusable(Exception):
    """A known reason a target's file cannot be used; the projection logs it once."""


_RESERVED = "the backend keeps that name for one of its own modes"
_SERVICE = "it is one of Kiro Crew's own agents"
_CLI_ONLY_FILE = (
    "its agent file has allowedTools or toolsSettings and no permissions block, so "
    "this backend does not load it"
)
#: For an entry a list would register a target for: one that mounts the sub-agent
#: tool and does not carry :data:`_SPAWNS_NOTHING`. Any other entry registers no
#: target, so the reason stops at :data:`_CLI_ONLY_FILE` there.
_CLI_ONLY = _CLI_ONLY_FILE + " unless toolsSettings.subagent.availableAgents names it"
_GATE_ONLY = (
    "Kiro Crew applies its shell or file-write limits and its blocked web addresses "
    "only to the agent a chat runs"
)
#: The hooks do not meet the parent's cover one by one, in order: a hook with no
#: entry, another order or count, another policy answer, or an empty cover (the
#: parent's spec unread, or no mount to read it for).
_OWN_HOOKS = "{parent}'s turn is not known to run all of its preToolUse hooks"
#: Left out for its hooks too, as :data:`_OWN_HOOKS` is, and kept with it in the
#: notice and the deny: the policy refused a copy of one, the check failed, or a
#: hook file could not be read.
_HOOKS_REFUSED = (
    "the hook policy did not allow one of its preToolUse hooks, or whether one may run "
    "could not be checked"
)
#: The session-start line for the agents left out for their hooks (:func:`_notice`).
#: ``{names}`` is one agent or several, ``{why}`` the reason as a person reads it
#: and ``{one}`` that agent's name, or ``each``. The other ways to use such an agent
#: are in the user docs (``docs/subagents.md``, "An agent that can't be used from
#: this chat").
_HOOKS_NOTICE = (
    "ℹ {names} can't be used from this chat: {why}. Open a new chat session with {one} instead."
)
#: ``{why}`` for :data:`_OWN_HOOKS`; ``{its}`` is ``its`` or ``their``.
_OWN_HOOKS_WHY = "this chat isn't known to run all of {its} preToolUse hooks"
#: The line for the agents left out for :data:`_HOOKS_REFUSED`, with no step.
_HOOKS_REFUSED_NOTICE = (
    "ℹ {names} can't be used from this chat: the hook policy did not allow one of {its} "
    "preToolUse hooks, or whether one may run could not be checked."
)
#: The line for registered targets whose hooks on other events no turn fires for
#: them (``kas_target_hooks.declared_hooks``), one line per set of events, and the
#: step, given only where the policy lets those hooks run in a chat of their own.
#: ``{one}`` is that agent's name, or ``each``.
_SKIPPED_HOOKS_NOTICE = "ℹ {names} {start} here without {its} {events} hooks."
_RUN_SKIPPED_HOOKS = " To run those hooks, open a chat with {one}."
#: The line for the names no agent answers to, which no chat can be opened with.
_NOT_FOUND_NOTICE = (
    "ℹ No agent named {names} was found, so {it} can't be used from this chat. "
    "Your agents are listed under Customize > Custom agents."
)
_GATE_LIMIT = (
    "it carries a Kiro Crew setting, such as a blocked web address, that is not applied "
    "to a sub-agent"
)
_UNATTESTED = "it uses {servers}, which this chat's own agent does not load"
_WIDER_TOOLS = (
    "a built-in agent that keeps its own tool list, while this agent's tool list holds "
    'neither "*" nor "@builtin", or excludes a built-in tool'
)
_PAST_CAP = f"the list's patterns add at most {MAX_SUBAGENT_TARGETS} agents together"
#: The default agent's mount, which reads no pattern (:func:`_notice`'s count).
_PAST_FOLDER_CAP = f"only the first {MAX_SUBAGENT_TARGETS} own agents in name order are tried"
_BATCH_FULL = "the chat's agent list is full"
#: Also for an agent whose hooks could not be read, the parent included.
_UNFIRED = "its turn after a mode switch is not known to run all of this agent's preToolUse hooks"
#: For a target the parent is denied that declares ``preToolUse`` hooks, whatever
#: its own refusal: only a registered target's hooks are checked again at a claim.
_LEFT_OUT = "it has preToolUse hooks and is not registered in this chat"

#: The engine's bundled sub-agents whose own tool list reaches past a narrowed
#: parent's built-ins: ``general-task-execution`` mounts every tool (``"*"``) and
#: ``custom-agent-creator`` reads and writes files. KAS runs a sub-agent inside its
#: parent's permission rules but with the sub-agent's own tool list, so a parent's
#: ``tools`` / ``excludedTools`` narrowing does not reach these two. The engine's
#: other bundled agents only read. shortcut: the ids are the engine's own and are
#: matched by name, so a renamed or added wide built-in is not denied; read the
#: engine's bundled roster again when the pinned engine moves.
ENGINE_WIDE_AGENTS = ("general-task-execution", "custom-agent-creator")
_SHARED = (
    "it sets up its own {servers}, and this chat gives every agent one shared stub "
    "of each instead"
)

#: The :data:`CREW_SPEC_DENIES_KEY` fields the gate refuses a call by
#: (``spec_denied_gate.spec_denies_refusal``) that only the gate applies. Its
#: ``webFetchBlocked`` list is read by :func:`_gate_only_limits` on its own: only
#: the entries KAS cannot carry as a host deny count. The default agent's mount
#: reads the record whole (:func:`_left_to_the_gate`).
_DENY_RECORD_LIMITS = ("deniedCommands", "deniedPaths")

#: What a projected entry keeps for Kiro Crew alone (``CREW_ONLY_ENTRY_KEYS``) that
#: holds a sub-agent to nothing. Six are grants: Crew's gate answers the session
#: agent's own request by them, and a native sub-agent's request carries none
#: (``session_handle_permissions._denies_only``), so the call one would
#: have answered asks. The settings stamp is finished into the entry's own servers
#: and ``excludedTools`` before the wire (``kas_settings_mcp.finish_settings_mcp``).
#: Every other such key keeps one of the person's own agents out of the default
#: agent's mount (:func:`_left_to_the_gate`): the deny record by its fields, and
#: any key not named here, so a key the projection gains keeps the agent out until
#: it is judged.
_BINDS_NO_CHILD: frozenset[str] = frozenset(
    {
        CREW_ANSWERED_BUILTINS_KEY,
        CREW_ANSWERED_COMMANDS_KEY,
        CREW_ANSWERED_HOOK_HELD_KEY,
        CREW_ANSWERED_PATHS_KEY,
        CREW_ANSWERED_READ_PATHS_KEY,
        CREW_ANSWERED_WRITES_KEY,
        CREW_SETTINGS_MCP_KEY,
    }
)

#: The :data:`CREW_SPEC_DENIES_KEY` fields that only grant: what the gate answers
#: once the record's denies are checked, and ``askedCommands`` and ``askedRules``,
#: which only narrow them (their rules travel to the engine). It empties them for a
#: sub-agent's request (``spec_denied_grant.denies_only``).
_RECORD_GRANTS: frozenset[str] = frozenset(
    {"builtins", "commands", "webFetchTrusted", "askedCommands", "askedRules"}
)

#: Every other field of that record refuses, with the one value under which it
#: refuses nothing (``hookShellAsk``, only ever written ``true``, is a note on the
#: grants). A field named in neither, and a value of another type, count as a
#: refusal.
_RECORD_REFUSES_NOTHING: dict[str, Any] = {
    "deniedCommands": [],
    "deniedPaths": [],
    "webFetchBlocked": [],
    "webFetchBlockedComplete": True,
    "hookShellAsk": True,
}

#: Server-entry keys that never change which process a server launches or which
#: endpoint it reaches (the shared ``mcp_cleanup.NOT_LAUNCH_KEYS`` plus two stamps). Here
#: ``disabledTools`` is carried in the target's own ``excludedTools`` whichever copy
#: it reaches, and ``disabled`` as the whole ``@server`` there
#: (:func:`_excluding_switched_off`), so the stub still serves the session's own
#: agent and never the target that switched it off. ``autoApprove`` never crosses
#: the wire, and ``timeout`` and its ``timeoutMs`` alias are a start budget
#: (``kas_settings_mcp._with_timeout``). ``poolable`` is a hint the pooling
#: rewriter reads, not a launch input (``rewriter_launch.py``), and
#: :data:`~kiro_crew.mcp_provenance.COPIED_KEY` records who copied the entry, and
#: :data:`~kiro_crew.mcp_provenance.MOUNT_ONLY_KEY` that a change card added it
#: (with :data:`~kiro_crew.mcp_provenance.ASK_TOOLS_KEY` or ``CHOSEN_TOOLS_KEY``, which
#: of its tools ask).
#: Every other key counts, so a key not named here refuses rather than shares.
_NOT_LAUNCH_KEYS = NOT_LAUNCH_KEYS | {
    COPIED_KEY,
    MOUNT_ONLY_KEY,
    ASK_TOOLS_KEY,
    CHOSEN_TOOLS_KEY,
}

#: The transport a command entry launches when it names none.
_DEFAULT_TRANSPORT = "stdio"


def _selects_subagent_tool(entry: Any) -> bool:
    """Whether one KAS tool-list *entry* selects the sub-agent tool, as the engine reads it.

    An entry equal to a :data:`_SUBAGENT_TOOL_NAMES` member, or a pattern that
    matches one, where ``*`` is any run, ``?`` any one character and every other
    character itself.
    """
    if not isinstance(entry, str):
        return False
    # ``[`` opens a character set to fnmatch and is itself to the engine.
    pattern = entry.replace("[", "[[]")
    return any(fnmatch.fnmatchcase(name, pattern) for name in _SUBAGENT_TOOL_NAMES)


def mounts_subagent_tool(entry: Any) -> bool:
    """Whether the projected *entry* mounts KAS's sub-agent tool and keeps it.

    Read as the engine filters an agent's tools: ``"*"`` mounts every tool, a list
    mounts what one of its entries selects, and ``excludedTools`` takes away what
    one of its entries selects (:func:`_selects_subagent_tool`).
    """
    if not isinstance(entry, dict):
        return False
    excluded = entry.get("excludedTools")
    if isinstance(excluded, list) and any(_selects_subagent_tool(t) for t in excluded):
        return False
    tools = entry.get("tools")
    if tools == "*":
        return True
    return isinstance(tools, list) and any(_selects_subagent_tool(t) for t in tools)


#: The prefixes an entry selects the engine's per-agent ``subagent_<id>`` tool
#: by: kiro-cli v3's ``subagent/<name>`` spelling and KAS's own id. A ``*`` or
#: ``?`` in the entry is a pattern the engine reads, as for the generic tool.
_PER_AGENT_TOOL_PREFIXES = ("subagent/", "subagent_")


def _selects_per_agent_tool(entry: Any) -> bool:
    """Whether one KAS tool-list *entry* selects a per-agent sub-agent tool."""
    return isinstance(entry, str) and entry.startswith(_PER_AGENT_TOOL_PREFIXES)


def _lists_per_agent_tool(entry: Any) -> bool:
    """Whether projected *entry*'s ``tools`` mount any per-agent sub-agent tool.

    kiro-cli v3 limits what an agent may spawn by listing ``subagent/<name>``
    entries instead of the generic tool, and KAS files the same tools under
    ``subagent_<name>``. Read from ``tools`` alone: an entry whose
    ``excludedTools`` also take one of them away still gains the engine's wide
    agents' deny, which only narrows.
    """
    if not isinstance(entry, dict):
        return False
    tools = entry.get("tools")
    if tools == "*":
        return True
    return isinstance(tools, list) and any(_selects_per_agent_tool(t) for t in tools)


def _mounts_per_agent_tool(entry: Any, name: str) -> bool:
    """Whether projected *entry* mounts *name*'s per-agent tool and keeps it.

    ``name``'s tool is the engine's ``subagent_<name>``, which kiro-cli v3 spells
    ``subagent/<name>``; either may be selected by a ``*`` or ``?`` pattern.
    """
    if not isinstance(entry, dict):
        return False
    candidates = (f"subagent/{name}", f"subagent_{name}")

    def selects(raw: Any) -> bool:
        if not isinstance(raw, str):
            return False
        # ``[`` opens a character set to fnmatch and is itself to the engine.
        pattern = raw.replace("[", "[[]")
        return any(fnmatch.fnmatchcase(c, pattern) for c in candidates)

    excluded = entry.get("excludedTools")
    if isinstance(excluded, list) and any(selects(t) for t in excluded):
        return False
    tools = entry.get("tools")
    if tools == "*":
        return True
    return isinstance(tools, list) and any(selects(t) for t in tools)


def _narrows_tools(entry: dict[str, Any]) -> bool:
    """Whether projected *entry* leaves out any built-in tool.

    Its ``tools`` is neither ``"*"`` nor a list holding ``@builtin``, or an
    ``excludedTools`` entry names a built-in (anything but an ``@server`` ref).
    shortcut: a narrowing of MCP servers alone does not count, since every agent
    of the batch reaches the session-level servers; count it if a bundled
    sub-agent is ever found reaching a server its parent excludes.
    """
    tools = entry.get("tools")
    if tools != "*" and not (isinstance(tools, list) and "@builtin" in tools):
        return True
    excluded = entry.get("excludedTools")
    return isinstance(excluded, list) and any(
        isinstance(t, str) and (not t.startswith("@") or t.startswith("@builtin")) for t in excluded
    )


def deny_own_agents(custom_agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*custom_agents* with Kiro Crew's own agents denied to each sub-agent tool.

    Every entry gains a ``subagent`` deny naming :data:`OWNED_KIRO_AGENT_NAMES`,
    whether or not it selects ``invoke_sub_agent`` and whether or not its spec lists
    ``availableAgents``: the engine's per-agent ``subagent_<id>`` tools run through
    the same name check, and a spec can select one alone. Leaving a name out of the batch does not keep
    the tool from running it: the engine also keeps the on-disk profiles that
    carry a ``permissions`` block, as the specs Kiro Crew generates do, and an
    ``availableAgents`` deny excludes every name the list holds. A deny only
    narrows, so it needs no pass through the governance ceiling.
    """
    rule = {"capability": "subagent", "match": sorted(OWNED_KIRO_AGENT_NAMES), "effect": "deny"}
    out: list[dict[str, Any]] = []
    for entry in custom_agents:
        if isinstance(entry, dict):
            held = entry.get("permissions")
            block = dict(held) if isinstance(held, dict) else {}
            block["rules"] = [*(block.get("rules") or []), rule]
            entry = {**entry, "permissions": block}
            audit_subagent_policy(
                "kas_subagent_own_agents_denied",
                str(entry.get("id") or ""),
                f"sub-agent tool denied {len(rule['match'])} of Kiro Crew's own agents",
            )
        out.append(entry)
    return out


#: The rule that takes every engine sub-agent away from an entry. The engine has two
#: kinds of sub-agent tool, ``invoke_sub_agent`` and one ``subagent_<id>`` per agent
#: its registry holds, and files both under the ``subagent`` capability: a capability
#: denied whole leaves the agent's tool list, and a call that still names one is
#: refused by the rule. The shape ``kas_subagent_rules._available_agents_rules``
#: sends for ``availableAgents: []``.
NO_ENGINE_SUBAGENTS_RULE: dict[str, Any] = {"capability": "subagent", "effect": "deny"}


def deny_every_subagent(entry: dict[str, Any], operation: str, why: str) -> dict[str, Any]:
    """*entry* refusing every engine sub-agent, recorded as security event *operation*.

    A deny only narrows, so it needs no pass through the governance ceiling, and
    KAS resolves the most restrictive matching rule, so it holds against an
    ``availableAgents`` exclude and a ``trustedAgents`` allow on the same entry.
    Only the rule is added: the entry's ``tools``, ``excludedTools`` and servers
    stay, so a Kiro Crew MCP tool it mounts is untouched. An entry that already
    carries the rule is returned as it is.
    """
    held = entry.get("permissions")
    block = dict(held) if isinstance(held, dict) else {}
    rules = block.get("rules")
    kept = rules if isinstance(rules, list) else []
    if NO_ENGINE_SUBAGENTS_RULE in kept:
        return entry
    block["rules"] = [*kept, dict(NO_ENGINE_SUBAGENTS_RULE)]
    audit_subagent_policy(operation, str(entry.get("id") or ""), why)
    return {**entry, "permissions": block}


def excludes_subagent_tool(entry: Any) -> bool:
    """Whether the projected *entry*'s ``excludedTools`` withhold the sub-agent tool.

    Read as :func:`mounts_subagent_tool` reads an exclusion: an entry equal to the
    tool's id (which the projection also writes for kiro-cli's ``use_subagent``),
    or a tag or pattern that covers it.
    """
    excluded = entry.get("excludedTools") if isinstance(entry, dict) else None
    return isinstance(excluded, list) and any(_selects_subagent_tool(t) for t in excluded)


def deny_excluded_subagent_tool(custom_agents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*custom_agents* with every engine sub-agent denied to an entry that excludes the tool.

    The engine's tool filter applies an exclusion of ``invoke_sub_agent`` (or of
    ``@builtin``) to that tool alone. Its per-agent ``subagent_<id>`` tools carry
    neither that id nor that tag, so an agent whose file says "no sub-agent tool"
    keeps them and starts a child through one. The file's author withheld the
    tool, so the entry gets the rule that withholds both kinds
    (:func:`deny_every_subagent`), recorded as ``kas_subagent_tool_excluded``.
    """
    return [
        (
            deny_every_subagent(
                entry,
                "kas_subagent_tool_excluded",
                "every engine sub-agent denied (its excludedTools withhold the sub-agent tool)",
            )
            if excludes_subagent_tool(entry)
            else entry
        )
        for entry in custom_agents
    ]


def audit_subagent_policy(operation: str, agent_id: str, what: str) -> None:
    """Record a ``subagent`` rule a projection adds in the security event log.

    It only narrows, so no ceiling decides it, but it is part of the session's
    permission policy and the trail must be able to reconstruct it. Never fails the
    projection on an audit error.
    """
    try:
        sel().log_api_access(
            caller="system",
            operation=operation,
            outcome="ok",
            source="kas_agent_projection",
            resources=f"{what} for agent {agent_id or '?'}",
        )
    except Exception:  # noqa: BLE001 - audit must not break projection
        logger.debug("SEL audit unavailable for a KAS sub-agent rule", exc_info=True)


@one_profile_snapshot
def project_subagent_targets(
    parent: str,
    parent_spec: dict[str, Any],
    custom_agents: list[dict[str, Any]],
    work_dir: str | Path | None,
    *,
    stub_server_names: frozenset[str],
    session_key: str,
    withheld_out: kas_agents_mod.WithheldOut,
    engine_features: frozenset[str],
    settings_dir: str | Path | None = None,
    forward_ssh_auth_sock: bool = False,
    scope_muted: frozenset[str] | None = None,
    folder_gated_out: set[str] | None = None,
    refused_out: set[str] | None = None,
    every_agent: bool = False,
    refused_why: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """The entries to append to *parent*'s batch, and the notice for what is left out.

    *refused_out* gains each named target Crew found and refused to register
    (:func:`_denied_when_refused`), and each target left out past
    :data:`MAX_SUBAGENT_TARGETS` or a full batch; *refused_why* gains the reason
    for each, which the deny's security event records. Leaving it out of the batch does not stop the
    engine: its on-disk loader keeps a profile that carries a ``permissions``
    block (AIM-installed specs carry one beside their kiro-cli keys), and runs
    it inside this turn without the target's own hooks or gate-only limits. The
    caller denies those names on *parent*'s entry (:func:`deny_refused_targets`).

    When its spec declares no ``availableAgents`` nothing is registered and the
    engine's own roster answers. The notice then names only an agent the spec's
    ``tools`` name as ``subagent/<name>`` (:func:`_agents_named_in_tools`): one
    whose file that roster skips (:func:`_skipped_by_engine`), or a wide bundled
    agent denied here. A spec that names none gets no notice. A narrowed entry that
    starts sub-agents by the generic tool, or only by per-agent tools
    (:func:`_lists_per_agent_tool`), is denied those wide agents; without the
    generic tool, one its ``tools`` select by name is spared. With a list, nothing
    is registered when *parent*'s entry does
    not mount the sub-agent tool. A
    list registers nothing when *parent*'s entry already carries the
    unconditional ``subagent`` deny (:data:`_SPAWNS_NOTHING`). Of the entries
    ``spawn_allowlist`` keeps, an agent named by one with no ``*`` never counts
    toward ``MAX_SUBAGENT_TARGETS``; only those a ``*`` pattern alone finds do, and
    the batch never passes ``kas_agents.KAS_MAX_CUSTOM_AGENTS``. Blocking file I/O: runs in the
    projection's worker thread. A target that fails to project costs that target
    and a notice line, never the session.
    *settings_dir* is the directory whose ``mcp.json`` the parent's entry was
    stamped from, *work_dir* when ``None``. *forward_ssh_auth_sock* is the
    verdict the session's own entry was built with
    (``kas_agents._project_mcp_servers``). *folder_gated_out* gains each folder
    target left out for the folder hooks this session's batch projects.

    *every_agent* is the default agent's engine mount
    (``with_engine_subagents``), which reads neither the
    parent's tool list nor an ``availableAgents`` list: the targets are the
    person's own agents, as a ``*`` list names them less Kiro Crew's own, the
    first :data:`MAX_SUBAGENT_TARGETS` in name order. The notice then counts the
    rest without naming them, and an empty agents folder is no line.
    """
    from kiro_crew.mcp_gateway.rewriter_spec import _named_in_tools
    from kiro_crew.subagent import spawn_allowlist

    entry = next((a for a in custom_agents if a.get("id") == parent), None)
    # The default agent's mount adds the tool after this projection.
    mounted = every_agent or mounts_subagent_tool(entry)
    globs = None if every_agent else spawn_allowlist(parent_spec)
    if globs is None and not every_agent:
        # No ``availableAgents``: nothing is registered and the engine's own roster
        # answers. The notice names only the agents the file's ``tools`` name.
        # A per-agent ``subagent/<name>`` entry starts a sub-agent too, so a narrowed
        # parent that lists only those is denied the engine's wide agents as well.
        starts_subagents = mounted or _lists_per_agent_tool(entry)
        wide: tuple[str, ...] = ()
        if starts_subagents and entry is not None and _narrows_tools(entry):
            # A wide agent the file mounts by name is its own choice, as an
            # ``availableAgents`` name is; the generic tool reaches every name.
            wide = tuple(
                n for n in ENGINE_WIDE_AGENTS if mounted or not _mounts_per_agent_tool(entry, n)
            )
        if wide and refused_out is not None:
            refused_out.update(wide)
            if refused_why is not None:
                refused_why.update(dict.fromkeys(wide, _WIDER_TOOLS))
        named_in_tools = _agents_named_in_tools(parent_spec, entry)
        if not named_in_tools:
            return [], ""
        # The advice to name the agent in a list is given only where a list would
        # register it: the entry mounts the tool and does not deny every sub-agent.
        registers_listed = mounted and not _spawns_nothing(entry)
        why = _CLI_ONLY if registers_listed else _CLI_ONLY_FILE
        missed = _skipped_by_engine(parent, work_dir, named_in_tools, why)
        missed.update((n, _WIDER_TOOLS) for n in wide if n in named_in_tools)
        return [], _notice(parent, missed, 0)
    if not mounted:
        # Its per-agent ``subagent_<id>`` tools can still run a listed target's
        # on-disk profile, so a refusal is still classified for the deny; nothing
        # is registered and no notice or withheld line is added.
        if refused_out is None or not isinstance(entry, dict):
            return [], ""
        withheld_out, folder_gated_out = {}, set()
    if every_agent:
        found, named, missed = _target_names(parent, ("*",), work_dir)
        missed.pop("*", None)
        # Kiro Crew's own agents are never registered, so they take no place.
        found = [n for n in found if not (is_owned_agent_name(n) or is_mate_service_agent(n))]
    else:
        if not globs or _spawns_nothing(entry):
            # ``()`` is "spawn nothing": no list to register.
            return [], ""
        found, named, missed = _target_names(parent, globs, work_dir)
    pattern_only = [n for n in found if n not in named]
    under_cap = set(pattern_only[:MAX_SUBAGENT_TARGETS])
    names = [n for n in found if n in named or n in under_cap]
    own_servers = entry.get("mcpServers") if isinstance(entry, dict) else None
    parent_servers = frozenset(own_servers) if isinstance(own_servers, dict) else frozenset()
    declared = parent_spec.get("mcpServers")
    # A pooled stub launches only a declaration the spec's ``tools`` names; one it
    # leaves out gets a stub that starts nothing, or none.
    parent_declared = (
        _named_in_tools(declared, parent_spec.get("tools")) if isinstance(declared, dict) else {}
    )
    overflow = max(0, len(pattern_only) - MAX_SUBAGENT_TARGETS)
    # KAS refuses the whole ``_meta.kiro`` when the batch holds more entries.
    room = kas_agents_mod.KAS_MAX_CUSTOM_AGENTS - len(custom_agents)
    full: list[str] = []
    entries: list[dict[str, Any]] = []
    notices: list[str] = []
    session_hooks = _session_hook_matchers(parent, parent_spec) if names else ()
    # The entries the turn fires from the session agent's own spec: a target's own
    # preToolUse hooks are no loss when each is one of these. Only a registered
    # target is read again at each claim, so with no mount nothing covers one.
    from kiro_crew.acp.harness import kas as kas_harness

    projects = bool(work_dir) and kas_harness.session_projects_folder_hooks(session_key)
    checkout = str(work_dir) if projects else None
    cover = session_cover(parent, session_key, checkout) if names and mounted else []
    target_hooks: dict[str, OwnHooks | None] = {}
    for i, name in enumerate(names):
        if len(entries) >= room:
            full = names[i:]
            break
        cause: Exception | None = None
        try:
            projected = _project_target(
                name,
                work_dir,
                stub_server_names=stub_server_names,
                session_key=session_key,
                withheld_out=withheld_out,
                engine_features=engine_features,
                notices=notices,
                settings_dir=settings_dir or work_dir,
                parent_servers=parent_servers,
                parent_declared=parent_declared,
                session_hooks=session_hooks,
                cover=cover,
                declared_out=target_hooks,
                forward_ssh_auth_sock=forward_ssh_auth_sock,
                scope_muted=scope_muted,
                folder_gated_out=folder_gated_out,
                for_default_mount=every_agent,
            )
        except Exception as exc:  # noqa: BLE001 - a target never costs the session
            cause, projected = exc, _UNUSABLE
        if isinstance(projected, str):
            missed[name] = projected.format(parent=parent) if projected == _OWN_HOOKS else projected
            # The notice gives a person the reason in plain words; the log keeps this
            # one, at warning (``gateway.log``'s floor) for a listed name the tool is denied
            # and for a file that could not be used, on either mount, with the cause, and
            # a trace for an unexpected error.
            denied = _denied_when_refused(projected)
            trace = cause if cause is not None and not isinstance(cause, _Unusable) else None
            loud = (denied and not every_agent) or cause is not None
            log = logger.warning if loud else logger.info
            why = f"{missed[name]} ({cause})" if cause is not None else missed[name]
            log("sub-agent %r of %r is not registered: %s", name, parent, why, exc_info=trace)
            if refused_out is not None and denied:
                refused_out.add(name)
                if refused_why is not None:
                    refused_why[name] = missed[name]
        else:
            entries.append(projected)
    if not mounted:
        # Nothing is registered, so release what each projection wrote (launch
        # snapshots, Connection bridges), as a refused projection does.
        kas_env_launch.discard_batch(entries)
        return [], ""
    # A target left out for its hooks is denied to the registered targets too, and
    # so is one with hooks that is left out for another reason: only a registered
    # target is read again at each claim.
    own_hooks = (_OWN_HOOKS.format(parent=parent), _HOOKS_REFUSED)
    hooked = {name for name, own in target_hooks.items() if own and own[0]}
    left_out = [name for name, why in missed.items() if why in own_hooks or name in hooked]
    entries = _deny_unfired(parent, entries, target_hooks, left_out, session_key, checkout)
    # A person's whole agents folder is counted, not listed.
    untried = () if every_agent else pattern_only[MAX_SUBAGENT_TARGETS:]
    if refused_out is not None:
        refused_out.update(pattern_only[MAX_SUBAGENT_TARGETS:], full)
    if refused_why is not None:
        past_cap = _PAST_FOLDER_CAP if every_agent else _PAST_CAP
        refused_why.update(dict.fromkeys(pattern_only[MAX_SUBAGENT_TARGETS:], past_cap))
        refused_why.update(dict.fromkeys(full, _BATCH_FULL))
    registered = {e.get("id") for e in entries}
    skipped = {
        n: (own[1], own[2]) for n, own in target_hooks.items() if n in registered and own and own[1]
    }
    notice = _notice(
        parent, missed, overflow, untried, full, whole_folder=every_agent, skipped=skipped
    )
    return entries, "\n\n".join(n for n in (*notices, notice) if n)


def _deny_unfired(
    parent: str,
    entries: list[dict[str, Any]],
    declared: dict[str, OwnHooks | None],
    left_out: Sequence[str],
    session_key: str,
    checkout: str | None = None,
) -> list[dict[str, Any]]:
    """Registered target *entries*, each denied the agents whose own PreToolUse
    hooks its turn would not fire.

    A mode switch moves the session to a registered target, whose turn then fires
    that target's spec hooks and not *parent*'s. So each target is judged as the
    agent the turn runs (``kas_target_hooks.unfired_under``): *parent* and every
    other registered target whose hooks its spec does not carry is denied to its
    sub-agent tool (:func:`deny_refused_targets`), and so is each of *left_out*,
    the targets *parent* is denied for their hooks. A batch with no such hook
    gains no rule.
    """
    registered = {str(e.get("id")) for e in entries}
    batch: dict[str, OwnHooks | None] = {
        parent: session_hooks(parent, session_key, checkout),
        **{n: h for n, h in declared.items() if n in registered},
        **{n: None for n in left_out},
    }
    out: list[dict[str, Any]] = []
    for entry in entries:
        name = str(entry.get("id"))
        # The engine checks the id an agent is registered under (*parent*'s may differ).
        named = unfired_under(name, batch, session_key, checkout)
        unfired = [kas_wire_agent_id(n) for n in named]
        why = {kas_wire_agent_id(n): _LEFT_OUT if n in left_out else _UNFIRED for n in named}
        [entry] = deny_refused_targets([entry], name, unfired, why)
        out.append(entry)
    return out


#: The refusals that leave a spec the engine's own loader may still run. A name
#: Crew found no spec for, or a pattern, names no file; a reserved name is already
#: denied by the parent's ``subagent`` rule.
_NOT_DENIED_WHEN_REFUSED = frozenset({_NOT_FOUND, _NO_MATCH, _FOLDER_UNREAD, _RESERVED})


def _denied_when_refused(reason: str) -> bool:
    """Whether a target refused for *reason* is denied to the sub-agent tool."""
    return reason not in _NOT_DENIED_WHEN_REFUSED


def deny_refused_targets(
    custom_agents: list[dict[str, Any]],
    parent: str,
    names: Iterable[str],
    reasons: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """*custom_agents* with *names* denied to *parent*'s sub-agent tool, each with
    its *reasons* entry in the security event.

    A deny only narrows, so it needs no pass through the governance ceiling, and
    KAS resolves the most restrictive matching rule, so it holds against the
    ``availableAgents`` exclude that names the same agent. Each deny is recorded
    as a ``kas_subagent_target_denied`` security event, so the trail can rebuild
    the session's permission policy.
    """
    denied = sorted(set(names))
    if not denied:
        return custom_agents
    rule = {"capability": "subagent", "match": denied, "effect": "deny"}
    out: list[dict[str, Any]] = []
    for entry in custom_agents:
        if isinstance(entry, dict) and entry.get("id") == parent:
            held = entry.get("permissions")
            block = dict(held) if isinstance(held, dict) else {}
            block["rules"] = [*(block.get("rules") or []), rule]
            entry = {**entry, "permissions": block}
            logger.info(
                "sub-agent tool of %r denied %d refused target(s): %s",
                parent,
                len(denied),
                ", ".join(denied),
            )
            _audit_refused_deny(
                parent, denied, {n: w for n, w in (reasons or {}).items() if n in denied}
            )
        out.append(entry)
    return out


def spawn_runs_instead(parent: str, why: str) -> bool:
    """Whether a target *parent* refused for *why* runs with ``spawn_sub_agents`` instead.

    Each such reason was found on an agent file that was read, and names a limit,
    hook or server that a session of the agent's own keeps: the run is its own
    session on that agent. A name no agent answers to, an engine or Kiro Crew agent,
    a file this backend does not load, a hook the policy refused and a file that
    could not be set up are not.
    """
    if why in (_GATE_ONLY, _GATE_LIMIT, _OWN_HOOKS.format(parent=parent)):
        return True
    return any(
        re.fullmatch(re.escape(t).replace(re.escape("{servers}"), ".+"), why)
        for t in (_SHARED, _UNATTESTED)
    )


#: The tool a chat starts a left-out agent with, as ``tools`` and ``excludedTools`` name it.
_CORE_SERVER = "kirocrew-core"
_SPAWN_SUB_AGENTS_REF = f"@{_CORE_SERVER}/spawn_sub_agents"
_SPAWN_INSTEAD_LINE = (
    "The sub-agent tool cannot start {names} in this chat. To hand work to {one}, call "
    "`spawn_sub_agents` with its name as `agent_or_mode`: it runs as a session of its own, "
    "under its own limits."
)
#: shortcut: process memory holding the newest 512 sessions (a bound so a long-running
#: gateway does not grow it); an older session, or one before its first start after a
#: restart, renders no line. Move it to the session record if that is ever seen.
_SPAWN_INSTEAD_MAX = 512
_spawn_instead: OrderedDict[str, tuple[str, tuple[str, ...]]] = OrderedDict()
_spawn_instead_lock = threading.Lock()


def note_spawn_instead(
    session_key: str,
    agent: str,
    custom_agents: list[dict[str, Any]],
    refused: Mapping[str, str],
    session_servers: frozenset[str] = frozenset(),
) -> None:
    """Record, for *session_key*'s contract, the *refused* agents ``spawn_sub_agents`` runs.

    *refused* maps each name denied to *agent*'s sub-agent tool to its reason. Only
    for a top-level chat (a sub-agent run is held to its parents' denies) whose
    finished entry keeps ``spawn_sub_agents``, and only names in the agent-name
    grammar (plain text in a prompt) whose reason a session of their own keeps.
    *session_servers* are the servers the session-level array carries (the shared
    gateway's stubs), which the entry does not declare again.
    """
    entry = next((a for a in custom_agents if isinstance(a, dict) and a.get("id") == agent), None)
    names: tuple[str, ...] = ()
    if not session_key.startswith("subagent:") and _keeps_spawn_tool(entry, session_servers):
        names = tuple(
            sorted(
                n
                for n, why in refused.items()
                if is_registered_agent_name(n) and spawn_runs_instead(agent, why)
            )
        )
    with _spawn_instead_lock:
        _spawn_instead.pop(session_key, None)
        if session_key and names:
            _spawn_instead[session_key] = (agent, names)
            while len(_spawn_instead) > _SPAWN_INSTEAD_MAX:
                _spawn_instead.popitem(last=False)


def _keeps_spawn_tool(entry: Any, session_servers: frozenset[str] = frozenset()) -> bool:
    """Whether finished *entry* reaches Kiro Crew's core server, declared or on the
    session-level array (*session_servers*), and keeps ``spawn_sub_agents``.

    Strict on ``tools`` (a sure grant mounts it) and broad on ``excludedTools`` (any
    entry that may reach it takes it away), so a doubt reads as no tool.
    """
    if not isinstance(entry, dict):
        return False
    servers = entry.get("mcpServers")
    if _CORE_SERVER not in session_servers and not (
        isinstance(servers, dict) and _CORE_SERVER in servers
    ):
        return False
    tools, excluded = entry.get("tools"), entry.get("excludedTools")
    if isinstance(excluded, list) and any(
        isinstance(t, str) and entry_reaches(t, _SPAWN_SUB_AGENTS_REF) for t in excluded
    ):
        return False
    return tools == "*" or (
        isinstance(tools, list)
        and any(isinstance(t, str) and entry_grants(t, _SPAWN_SUB_AGENTS_REF) for t in tools)
    )


def spawn_instead_line(session_key: str | None, agent: str | None) -> str:
    """The contract line :func:`note_spawn_instead` recorded for *agent*'s session, or ``""``."""
    with _spawn_instead_lock:
        noted, names = _spawn_instead.get(session_key or "", ("", ()))
    if not names or noted != agent:
        return ""
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"
    return _SPAWN_INSTEAD_LINE.format(
        names=listed, one=names[0] if len(names) == 1 else "one of them"
    )


def _audit_refused_deny(parent: str, denied: list[str], reasons: dict[str, str]) -> None:
    """Record a refused-target deny in the security event log; never fails the session.

    ``resources`` keeps the names and the parent, as short as before: the log clips
    that field. The reason for each name goes in ``metadata``.
    """
    try:
        sel().log_api_access(
            caller="system",
            operation="kas_subagent_target_denied",
            outcome="ok",
            source="kas_agent_projection",
            resources=f"sub-agent tool denied {', '.join(denied)} for agent {parent or '?'}",
            metadata={"reasons": reasons} if reasons else None,
        )
    except Exception:  # noqa: BLE001 — audit must not break projection
        logger.debug("SEL audit unavailable for refused sub-agent targets", exc_info=True)


def _target_names(
    parent: str, globs: tuple[str, ...], work_dir: str | Path | None
) -> tuple[list[str], set[str], dict[str, str]]:
    """The agent ids *globs* select, in order; those an entry with no ``*`` names;
    and each pattern that names none.

    An agent is kept once, at its first position, and counts as named when any
    entry with no ``*`` equals it, also one after a pattern that matched it first.

    A pattern KAS cannot read alike is skipped: the ``subagent`` rule
    (``kas_permissions._available_agents_rules``) already denies what it would
    name, and the translation notice names it. A ``*`` pattern is matched with
    kiro-cli's case-sensitive ``fnmatch`` against the agents the spawn gate offers.
    """
    names: list[str] = []
    named: set[str] = set()
    missed: dict[str, str] = {}
    roster: list[str] | None = None
    read = False
    # The parent's own wire id is the parent, never a second entry.
    own = {parent, kas_wire_agent_id(parent)}
    for raw in globs:
        glob = _agent_glob(raw.strip())
        if glob is None:
            continue
        if "*" not in glob:
            found = [glob]
            named.add(glob)
        else:
            if not read:
                roster, read = _glob_roster(work_dir), True
            found = [n for n in roster or () if fnmatch.fnmatchcase(n, glob)]
            if not found:
                missed[glob] = _NO_MATCH if roster is not None else _FOLDER_UNREAD
        for name in found:
            if name not in own and name not in names:
                names.append(name)
    return names, named, missed


def _spawns_nothing(entry: dict[str, Any] | None) -> bool:
    """Whether *entry*'s rules hold :data:`_SPAWNS_NOTHING` itself (no other deny-all spelling)."""
    permissions = entry.get("permissions") if isinstance(entry, dict) else None
    rules = permissions.get("rules") if isinstance(permissions, dict) else None
    return isinstance(rules, list) and _SPAWNS_NOTHING in rules


def _glob_roster(work_dir: str | Path | None) -> list[str] | None:
    """The agent names a ``*`` pattern is matched against, sorted, or ``None``
    when the agents folders could not be read.

    The spawn gate's set (``subagent._validate_agent``): the user-level agents and
    the checkout's, less Kiro Crew's generated specs and the agents reached by
    omitting a name. A crewmate's own folder is not listed, as no roster lists it.
    """
    from kiro_crew.agent_discovery import is_internal_agent_spec, list_agents
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.subagent import UNADVERTISED_AGENTS

    try:
        agents = list_agents(paths_mod.kiro_agents_dir(), project_dir=work_dir or None)
    except Exception:  # noqa: BLE001 - a pattern then matches nothing and is named
        logger.warning("agents folder unreadable for sub-agent patterns", exc_info=True)
        return None
    return sorted(
        {
            a.name
            for a in agents
            if a.name not in UNADVERTISED_AGENTS and not is_internal_agent_spec(a)
        }
    )


def _agents_named_in_tools(spec: dict[str, Any], entry: Any) -> frozenset[str]:
    """The agents the agent file *spec*'s ``tools`` name one by one.

    The engine gives each agent of its registry one tool, ``subagent_<name>``,
    tagged ``subagent``, ``@subagent`` and ``subagent/<name>``. A ``tools`` entry
    equal to that last tag selects it: kiro-cli's own way to list the agents an
    agent may start. Read from the file's own list, since the projection folds a
    list holding ``*`` into ``"*"``. A ``*`` or ``?`` pattern names no agent.
    Neither does an entry the projected *entry*'s ``excludedTools`` take away: one
    that selects the sub-agent tool itself (:func:`excludes_subagent_tool`), or
    that agent's own tool by its id or a tag, as the engine's filter reads it.
    shortcut: a ``subagent/<folder>`` entry, which the engine reads as every agent
    under that folder, names none here, and an id the engine shortens (a name past
    64 characters) is matched as written; read both when such agents are listed.
    """
    tools = spec.get("tools")
    if not isinstance(tools, list) or not isinstance(entry, dict):
        return frozenset()
    if excludes_subagent_tool(entry):
        return frozenset()
    excluded = [
        # ``[`` opens a character set to fnmatch and is itself to the engine.
        t.replace("[", "[[]")
        for t in entry.get("excludedTools") or []
        if isinstance(t, str)
    ]

    def taken_away(name: str) -> bool:
        selected_by = (f"subagent_{name}", "subagent", "@subagent", _PER_AGENT_TAG + name)
        return any(fnmatch.fnmatchcase(s, pattern) for s in selected_by for pattern in excluded)

    names = (
        tag[len(_PER_AGENT_TAG) :]
        for tag in tools
        if isinstance(tag, str) and tag.startswith(_PER_AGENT_TAG) and not set(tag) & set("*?")
    )
    return frozenset(name for name in names if name and not taken_away(name))


def _skipped_by_engine(
    parent: str, work_dir: str | Path | None, names: frozenset[str], why: str
) -> dict[str, str]:
    """Each agent of *names* the engine's own roster skips, with the reason *why*.

    The engine's on-disk loader drops a profile written for kiro-cli: ``allowedTools``
    or ``toolsSettings`` and no ``permissions`` block. With no ``availableAgents``
    nothing registers such an agent, so a call naming it is "not found in registry".
    A name with no such file is not reported: the engine's registry also holds
    agents Kiro Crew cannot see, its bundled ones among them.
    """
    from kiro_crew.agent_discovery import (
        SCOPE_PROJECT,
        is_internal_agent_spec,
        list_agents,
        read_agent_spec_strict,
    )
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.subagent import UNADVERTISED_AGENTS

    user_dir = paths_mod.kiro_agents_dir()
    try:
        agents = list_agents(user_dir, project_dir=work_dir or None)
    except Exception:  # noqa: BLE001 - the notice is advisory, never the session
        logger.warning("agents folder unreadable for the sub-agent notice", exc_info=True)
        return {}
    own = {parent, kas_wire_agent_id(parent)}
    skipped: dict[str, str] = {}
    for a in sorted(agents, key=lambda a: a.name):
        if (
            a.name not in names
            or a.name in own
            or a.name in UNADVERTISED_AGENTS
            or is_internal_agent_spec(a)
            or is_mate_service_agent(a.name)
            or not a.filename.endswith(".json")
        ):
            continue
        if a.scope == SCOPE_PROJECT:
            if not work_dir:
                continue
            folder = paths_mod.project_agents_dir(work_dir)
        else:
            folder = user_dir
        try:
            spec = read_agent_spec_strict(
                folder / a.filename, operation="kas_subagent_notice", source="unknown"
            )
        except (OSError, ValueError):
            continue
        if (
            isinstance(spec, dict)
            and "permissions" not in spec
            and ("allowedTools" in spec or "toolsSettings" in spec)
        ):
            skipped[a.name] = why
    return skipped


def _project_target(
    name: str,
    work_dir: str | Path | None,
    *,
    stub_server_names: frozenset[str],
    session_key: str,
    withheld_out: kas_agents_mod.WithheldOut,
    engine_features: frozenset[str],
    notices: list[str],
    settings_dir: str | Path | None,
    parent_servers: frozenset[str],
    parent_declared: dict[str, Any],
    session_hooks: tuple[str, ...],
    cover: list[dict[str, Any]],
    forward_ssh_auth_sock: bool,
    declared_out: dict[str, OwnHooks | None] | None = None,
    scope_muted: frozenset[str] | None = None,
    folder_gated_out: set[str] | None = None,
    for_default_mount: bool = False,
) -> dict[str, Any] | str:
    """*name*'s projected entry, or the reason it is not registered.

    The spec comes through the gates the session's own agent passes (fork
    governance, nearest-first resolution with a checkout's spec trusted for
    nothing), and the entry from the same projection, stamped with the same
    ``mcp.json`` settings read (``stamp_with_env_shadows``). A derived agent is
    not registered, whatever its freshness gate answers. *parent_servers* names
    the servers the session's own entry declares: a Kiro Crew server outside them
    refuses the target, and one inside them is left out of its entry.
    *parent_declared* is the session's own spec's ``mcpServers`` its ``tools`` names,
    which the pooled stubs launch: a pooled server the target declares otherwise refuses it
    (:func:`_pooled_elsewhere`). *session_hooks* are the session agent's own spec
    PreToolUse matchers, whose coverage the entry withholds too. *cover* is what
    the turn fires from that spec (``kas_target_hooks.session_cover``): a target
    with a PreToolUse hook of its own is registered only when each is one of
    those entries (``kas_target_hooks.hooks_left_out``), and *declared_out* gains
    the hooks of each target that passes. A server the spec
    switches off is excluded whole (:func:`_excluding_switched_off`).
    *withheld_out* and *notices* gain this target's lines only once it registers;
    *folder_gated_out* gains *name* when its folder hooks, kept because the session
    projects them, refuse it. *for_default_mount* is the default agent's engine
    mount: the target holds none of Kiro Crew's own servers, which run under the
    session's identity, so each one it declares is dropped instead of refusing it,
    and every one is excluded whole, the session's copy included; it asks for
    every MCP call (:func:`_asking_for_mcp`); and its entry carries its spec's
    ``model`` (:func:`_on_its_own_model`).
    """
    from kiro_crew import agent as agent_mod
    from kiro_crew.acp.harness import kas as kas_harness
    from kiro_crew.acp.kas_mcp_json_legacy import legacy_mcp_json
    from kiro_crew.acp.kas_settings_mcp_env import stamp_with_env_shadows
    from kiro_crew.acp.session_mcp import (
        session_mcp_disabled_servers,
        session_mcp_disabled_tools,
    )
    from kiro_crew.config import paths as paths_mod

    own_notices: list[str] = []
    if kas_wire_agent_id(name) != name:
        # Registered under another id, which the parent's ``subagent`` rule denies.
        return _RESERVED
    if is_owned_agent_name(name):
        return _SERVICE
    agents_dir = paths_mod.kiro_agents_dir()
    project_hooks = kas_harness.session_projects_folder_hooks(session_key)
    read_from: list[Path] = []
    try:
        agent_mod.require_fork_governance(name, work_dir)
        if agent_mod.require_fresh_derived_spec(name, work_dir) is not None:
            # Derived from the default spec: its verified snapshot is re-checked once
            # the host has loaded the payload only for the agent the session runs
            # (``runtime_mode_activation._activate_mode_bracketed``), so a change to
            # the default spec landing while the session starts would leave this
            # copy registered.
            return _SERVICE
        spec, prompt_dir = kas_harness.resolve_projected_spec(
            agents_dir,
            name,
            work_dir,
            own_notices,
            project_hooks=project_hooks,
            read_from=read_from,
        )
    except kas_agents_mod.KasAgentSpecAbsent:
        return _NOT_FOUND
    except (
        agent_mod.ForkGovernanceUnresolved,
        agent_mod.DerivedSpecStale,
        kas_agents_mod.KasAgentTranslationError,
    ) as exc:
        raise _Unusable(str(exc)) from exc
    checkout = str(work_dir) if work_dir and project_hooks else None
    spec_file = read_from[0] if read_from else None
    own = declared_hooks(
        name,
        spec,
        folder=prompt_dir,
        session_key=session_key,
        checkout=checkout,
        spec_file=spec_file,
    )
    left_out = hooks_left_out(own, cover)
    if declared_out is not None and not left_out:
        declared_out[name] = own
    if left_out:
        folder = paths_mod.project_agents_dir(work_dir) if work_dir else None
        if folder_gated_out is not None and project_hooks and prompt_dir == folder:
            folder_gated_out.add(name)
        return _HOOKS_REFUSED if left_out == POLICY_REFUSED else _OWN_HOOKS
    if for_default_mount and _denies_by_default(spec):
        return _GATE_ONLY
    from kiro_crew.mate_held_rules import HeldLimitsNotApplied, held_child_spec

    # A target of a Bot's session runs under the Bot's identity: its held limits ask.
    try:
        spec = held_child_spec(spec, session_key)
    except HeldLimitsNotApplied as exc:
        # Not registered rather than registered with its full pre-approvals.
        raise _Unusable(str(exc)) from exc
    # Decided before the projection, so a refused target writes no launch files.
    muted = session_mcp_disabled_servers(spec, None)
    elsewhere = _pooled_elsewhere(spec, parent_declared, stub_server_names, muted)
    if elsewhere:
        return _SHARED.format(servers=", ".join(elsewhere))
    # The target runs in the parent's session, whose cwd *settings_dir* is.
    scope_rules, skill_copies = kas_harness._skill_scope(
        name,
        spec,
        prompt_dir,
        work_dir,
        own_notices,
        session_dir=settings_dir,
        kas_subagent=True,
    )
    projected = spec
    if skill_copies:
        declared = spec.get("resources")
        kept = declared if isinstance(declared, list) else []
        projected = {**spec, "resources": [*kept, *skill_copies]}
    withheld: kas_agents_mod.WithheldOut = {}
    unread: list[Path] = []
    [entry] = kas_agents_mod.build_kas_custom_agents(
        prompt_dir,
        name,
        projected,
        stub_server_names=stub_server_names,
        session_key=session_key,
        skill_scope_rules=scope_rules,
        withheld_out=withheld,
        prompt_unread_out=unread,
        engine_features=engine_features,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        scope_muted=scope_muted,
        # Its calls run in the session's folder, whose .kiro/hooks files gate them.
        hook_checkout=str(settings_dir) if project_hooks and settings_dir else None,
    )
    if not for_default_mount and _gate_only_limits(entry):
        # The launch files this projection wrote belong to no registered entry.
        kas_env_launch.discard_batch([entry])
        return _GATE_ONLY
    crew = _crew_servers(entry)
    unattested = [] if for_default_mount else [n for n in crew if n not in parent_servers]
    if unattested:
        kas_env_launch.discard_batch([entry])
        return _UNATTESTED.format(servers=", ".join(unattested))
    [entry] = with_switched_off_tools([entry], session_mcp_disabled_tools(name, spec=spec))
    entry = _excluding_switched_off(entry, muted)
    # The wire envelope finishes this entry from it as it does the session's own:
    # the mcp.json servers it does not declare excluded unless it opts in, the glob
    # ``disabledTools`` of the ones it reaches, and kiro-cli's start budget. The
    # session's own stamp already reported an unreadable file. A switched-off
    # server is not one it declares, so a pooled stub of the file's server that no
    # agent of the batch loads is not sent (``without_excluded_stubs``). A file
    # server whose ``${env:NAME}`` KAS would not expand gets the target's own shadow.
    [entry] = stamp_with_env_shadows(
        [entry],
        name,
        spec,
        settings_dir,
        legacy_mcp_json=legacy_mcp_json(name, agents_dir, spec) and prompt_dir == agents_dir,
        stub_server_names=stub_server_names,
        session_key=session_key,
        engine_features=engine_features,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        scope_muted=scope_muted,
    )
    entry = _withhold_session_hooks(entry, name, session_hooks)
    if for_default_mount:
        from kiro_crew.acp.session_mcp import builtin_app_identity_launches

        entry = _excluding_switched_off(
            entry,
            frozenset(kas_agents_mod.MANAGED_MCP_SERVER_NAMES)
            | frozenset(builtin_app_identity_launches()),
        )
        entry = _on_its_own_model(_asking_for_mcp(entry), spec)
        # Read last, from the finished entry: no later step adds a key to it.
        if _left_to_the_gate(entry, spec):
            kas_env_launch.discard_batch([entry])
            shell = _gate_only_limits(entry) or _spec_denies_uncarried(entry, spec)
            return _GATE_ONLY if shell else _GATE_LIMIT
    withheld_out.update(withheld)
    notices.extend([*own_notices, prompt_unread_notice(name, unread)])
    return _without_servers(entry, crew)


def _gate_only_limits(entry: dict[str, Any]) -> bool:
    """Whether projected *entry* carries a limit only Crew's gate applies.

    The gate applies them only to the agent the session runs:
    ``session_handle_permissions._build_permission_event`` hands a native
    sub-agent's request the session agent's limits, never the target's own.
    A ``web_fetch.blocked`` entry KAS carries as a host deny binds the target
    itself; one only the gate refuses (``gate_refused_blocked``) does not.
    """
    if CREW_SHELL_ALLOWLIST_KEY in entry or CREW_WRITE_ALLOWLIST_KEY in entry:
        return True
    record = entry.get(CREW_SPEC_DENIES_KEY)
    if not isinstance(record, dict):
        return False
    if any(record.get(k) for k in _DENY_RECORD_LIMITS):
        return True
    blocked = record.get("webFetchBlocked")
    return isinstance(blocked, list) and bool(
        gate_refused_blocked({"web_fetch": {"blocked": blocked}})
    )


def _left_to_the_gate(entry: dict[str, Any], spec: dict[str, Any] | None = None) -> bool:
    """Whether finished *entry*, projected from *spec*, keeps a limit that only
    Crew's gate would apply.

    Asked of one of the person's own agents under the default agent's mount. The
    gate hands a native sub-agent's request its parent's limits and none of its
    own (``session_handle_permissions._denies_only``), so a limit the entry
    keeps for the gate would bind no one. Each key that never reaches the engine
    (``CREW_ONLY_ENTRY_KEYS``, and any other key that starts with ``_``) holds a
    sub-agent to nothing (:data:`_BINDS_NO_CHILD`) or keeps the agent out, and the
    deny record is read field by field (:func:`_record_refuses`). Wider than
    :func:`_gate_only_limits`, which a custom parent's listed agent is read by.

    One field of the record is no limit of the gate alone: its ``deniedCommands``
    when the engine refuses every command they name for a sub-agent too
    (:func:`_engine_holds_denied_commands`). The grant the record lifts for them
    answers nothing for a sub-agent.

    A shell ``deniedCommands`` entry of *spec* the engine does not carry whole keeps
    the agent out too, record or not (:func:`_spec_denies_uncarried`): the gate may
    not read it at all, and admitted, the agent's call would run on its parent's
    grants.
    """
    if _spec_denies_uncarried(entry, spec):
        return True
    for key, value in entry.items():
        if key == CREW_SPEC_DENIES_KEY:
            held = _engine_holds_denied_commands(entry, spec)
            if _record_refuses(value, frozenset({"deniedCommands"}) if held else frozenset()):
                return True
        elif key not in _BINDS_NO_CHILD and (key in CREW_ONLY_ENTRY_KEYS or key.startswith("_")):
            return True
    return False


def _spec_denies_uncarried(entry: dict[str, Any], spec: dict[str, Any] | None) -> bool:
    """Whether *spec* has a shell ``deniedCommands`` entry finished *entry* does not
    carry whole as an engine deny rule.

    Read as the Bot worker's hold reads it (``kas_spec_denies.denied_command_items``
    with ``top_level_split_carries=False``): an entry that reaches KAS only as the
    branches of a top-level ``|`` counts as not carried, since each branch glob is
    narrower than the entry's own regex, which anchors only its outer ends.
    """
    from kiro_crew.acp.kas_spec_denies import denied_command_items
    from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings

    if spec is None:
        return False
    tools_settings, _ = canonical_tools_settings(spec.get("toolsSettings"))
    return bool(
        denied_command_items(
            tools_settings, entry.get("permissions"), top_level_split_carries=False
        )
    )


def _record_refuses(record: Any, engine_held: frozenset[str] = frozenset()) -> bool:
    """Whether a :data:`CREW_SPEC_DENIES_KEY` *record* refuses a call the engine
    would not, or cannot be read.

    A grant field (:data:`_RECORD_GRANTS`) refuses nothing, and a field in
    *engine_held* refuses nothing the engine does not. Any other field refuses
    unless it holds its :data:`_RECORD_REFUSES_NOTHING` value, so a blocked URL, an
    incomplete blocked list, a denied command or path, and a field this does not
    know all answer yes.
    """
    if not isinstance(record, dict):
        return True
    for field, value in record.items():
        if field in _RECORD_GRANTS or field in engine_held:
            if not isinstance(value, list):
                return True
        elif field not in _RECORD_REFUSES_NOTHING:
            return True
        else:
            nothing = _RECORD_REFUSES_NOTHING[field]
            if type(value) is not type(nothing) or value != nothing:
                return True
    return False


def _engine_holds_denied_commands(entry: dict[str, Any], spec: dict[str, Any] | None) -> bool:
    """Whether the engine refuses, for a sub-agent too, every command *entry*'s
    deny record names. False with no *spec* to read.

    Read from the record: each of its ``deniedCommands`` reached *entry*'s
    ``permissions`` as an engine deny rule (``kas_permissions.shell_deny_carried``).
    And from *spec*, as the projection reads it: no ``deniedCommands`` entry of
    its shell settings is left without a rule
    (``kas_permissions.shell_denies_carried``), so one the record leaves out
    keeps the agent out too.
    """
    from kiro_crew.acp.kas_permissions import (
        shell_denies_carried,
        shell_deny_carried,
        shell_deny_globs,
    )
    from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings

    record = entry.get(CREW_SPEC_DENIES_KEY)
    named = record.get("deniedCommands") if isinstance(record, dict) else None
    if spec is None or not isinstance(named, list):
        return False
    permissions = entry.get("permissions")
    globs = shell_deny_globs(permissions)
    if not all(isinstance(raw, str) and shell_deny_carried(raw, globs) for raw in named):
        return False
    tools_settings, _ = canonical_tools_settings(spec.get("toolsSettings"))
    return shell_denies_carried(tools_settings, permissions)


def _denies_by_default(spec: dict[str, Any]) -> bool:
    """Whether *spec* sets the shell's ``denyByDefault``, whatever else it grants.

    The projection keeps that allowlist for the gate (:func:`_gate_only_limits`
    then refuses the target), except where the spec's own ``allowedTools`` names
    the shell and every deny travels: there it records none
    (``kas_permissions.spec_shell_allowlist``). Run as a sub-agent the agent's own
    grant answers nothing, so with no record its ``denyByDefault`` would bind no
    one. Read from the spec, with one key per kiro-cli alias group.
    """
    from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings

    tools_settings, _ = canonical_tools_settings(spec.get("toolsSettings"))
    return isinstance(tools_settings, dict) and any(
        isinstance(settings, dict) and settings.get("denyByDefault")
        for settings in tools_settings.values()
    )


def _spec_pre_tool_matchers(agent_id: str, spec: dict[str, Any]) -> tuple[str, ...]:
    """The matchers of *spec*'s own PreToolUse hooks that run, read as
    ``kas_agents.pre_tool_hook_matchers`` reads that source."""
    from kiro_crew.agent_sdk.spec_hooks import spec_script_hooks
    from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE

    return tuple(
        h.matcher
        for h in spec_script_hooks(agent_id, spec)
        if h.enabled and h.event == HOOK_EVENT_PRE_TOOL_USE and h.command.strip()
    )


def _session_hook_matchers(parent: str, parent_spec: dict[str, Any]) -> tuple[str, ...]:
    """*parent*'s own spec PreToolUse matchers, or ``("*",)`` when they cannot be read."""
    try:
        return _spec_pre_tool_matchers(parent, parent_spec)
    except Exception:  # noqa: BLE001 - fail toward gating, as pre_tool_hook_matchers does
        logger.warning(
            "spec hooks of %r could not be listed; its sub-agents auto-approve nothing",
            parent,
            exc_info=True,
        )
        return ("*",)


def _withhold_session_hooks(
    entry: dict[str, Any], name: str, matchers: tuple[str, ...]
) -> dict[str, Any]:
    """Target *entry* with an ``ask`` for what the session agent's own hooks cover.

    The turn fires those hooks on every permission request it raises, a native
    sub-agent's included (``turn_spec_hooks._fire``), but the target's own
    projection met only the shared hooks and its own spec's. An auto-approved call
    raises no request, so without the ask the hook would never see it.
    """
    if not matchers:
        return entry
    held = entry.get("permissions")
    permissions = withhold_hook_gated_auto_approval(
        held,
        matchers,
        audit_decision=lambda refs, outcome, reason: kas_agents_mod._audit_permission_decision(
            refs, outcome, reason, name
        ),
        agent_id=name,
    )
    if permissions is held or not permissions:
        return entry
    return {**entry, "permissions": {**(held if isinstance(held, dict) else {}), **permissions}}


def registered_unprompted(active: Any, custom_agents: Any) -> list[Any]:
    """What a live session lets KAS decide without Crew, one answer per agent.

    *active* is the answer recorded for the agent the session runs
    (``kas_auto_approved``), then each entry's of the registered batch
    (``unprompted_capabilities``), each once and none empty. An answer that only
    names servers (``mcp-server:``) lets KAS decide nothing, so it counts as empty.
    Never their union:
    an ``mcp-held:`` pattern, or the servers an entry's ``mcp`` grant is confined
    to, says nothing about another entry's grant. KAS keeps the whole batch for
    the session's life, and a registered target's calls run under its own entry
    inside the session agent's turn, so the staleness check
    (``spec_hooks.hook_projection_stale``) meets each answer with that turn's hooks.
    """
    entries = custom_agents if isinstance(custom_agents, list) else []
    parts: list[Any] = []
    for part in (
        active,
        *(unprompted_capabilities(a.get("permissions")) for a in entries if isinstance(a, dict)),
    ):
        decides = any(
            not (isinstance(e, str) and e.startswith(APPROVED_MCP_SERVER_PREFIX))
            for e in part or ()
        )
        if decides and part not in parts:
            parts.append(part)
    return parts


def _crew_servers(entry: dict[str, Any]) -> list[str]:
    """The Kiro Crew servers projected *entry* declares, sorted.

    Crew's managed servers and the builtin app servers that run Crew's own code,
    whose every call needs this session's identity. The runtime launches them with
    it only from the session's own entry, hoisted into the session-level array
    (``kas_agents.hoist_servers_for_session``); a copy left in a target's entry is
    launched without it.
    """
    declared = entry.get("mcpServers")
    if not isinstance(declared, dict):
        return []
    return _crew_names(n for n in declared if isinstance(n, str))


def _crew_names(names: Iterable[str]) -> list[str]:
    """The Kiro Crew servers among *names*, sorted (:func:`_crew_servers`)."""
    crew: list[str] = []
    rest: list[str] = []
    for n in names:
        (crew if n in kas_agents_mod.MANAGED_MCP_SERVER_NAMES else rest).append(n)
    if rest:
        from kiro_crew.acp.session_mcp import builtin_app_identity_launches

        apps = builtin_app_identity_launches()
        crew.extend(n for n in rest if n in apps)
    return sorted(crew)


def _pooled_elsewhere(
    spec: dict[str, Any],
    parent_declared: dict[str, Any],
    stub_server_names: frozenset[str],
    muted: frozenset[str] = frozenset(),
) -> list[str]:
    """The pooled servers target *spec* declares other than the session's agent does, sorted.

    A name in *stub_server_names* reaches every agent of the batch as one
    session-level broker stub, which launches the session's own agent's
    declaration of it (``mcp_gateway.session_servers.pooled_session_servers``), and
    the projection drops a target's declaration of that name by name
    (``kas_agents._project_mcp_servers``). A target whose declaration launches
    something else (another command, argument, environment, working directory or
    endpoint) would reach the stub under its own server's name. So would one the
    session's own spec does not declare at all, a stub the global ``mcp.json``
    supplies: nothing here can show that stub launches the target's declaration.
    The two declarations are compared like with like
    (``kas_engine_child_grants.set_up_alike``): the rebuild rewrites the default
    agent's command and no target's.
    A Kiro Crew server keeps the treatment :func:`_crew_servers` gives it. A name in
    *muted* (the target's spec switches that server off whole) is not compared: it
    never launches, and :func:`_excluding_switched_off` keeps the session's copy
    out of the target's reach.
    """
    declared = spec.get("mcpServers")
    if not stub_server_names or not isinstance(declared, dict):
        return []
    pooled = [
        n
        for n, e in declared.items()
        if isinstance(n, str) and n in stub_server_names and n not in muted and isinstance(e, dict)
    ]
    from kiro_crew.acp.kas_engine_child_grants import set_up_alike

    crew = set(_crew_names(pooled))
    return sorted(
        n
        for n in pooled
        if n not in crew and not set_up_alike(declared[n], parent_declared.get(n), _launch)
    )


def _launch(entry: Any) -> dict[str, Any] | None:
    """*entry*'s keys that decide what its server launches, an empty value as unset.

    An explicit ``type: "stdio"`` is the transport an entry gets when it names none,
    so it reads as unset; any other transport stays a difference.
    """
    if not isinstance(entry, dict):
        return None
    return {
        k: v
        for k, v in entry.items()
        if k not in _NOT_LAUNCH_KEYS
        and v not in (None, "", [], {})
        and not (k == "type" and v == _DEFAULT_TRANSPORT)
    }


def _asking_for_mcp(entry: dict[str, Any]) -> dict[str, Any]:
    """Target *entry* with an ``ask`` on every MCP call it makes.

    The engine answers a sub-agent by its parent's decision unless the sub-agent's
    own is a deny or an ask, and an ``mcp`` rule names a server, not what the
    server launches. So without this the parent's allow on a server name would
    answer for a target's own server of that name, whatever that one runs. An ask
    only narrows, so it needs no pass through the governance ceiling.
    """
    held = entry.get("permissions")
    block = dict(held) if isinstance(held, dict) else {}
    block["rules"] = [*(block.get("rules") or []), {"capability": "mcp", "effect": "ask"}]
    return {**entry, "permissions": block}


def _on_its_own_model(entry: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    """Target *entry* carrying its spec's ``model``, so the engine runs it on that model.

    kiro-cli runs a sub-agent on the model its agent file names. The session's own
    entry never carries one: its model has one owner, the protocol verb
    (``kas_agents``). A sub-agent has no verb, so its entry is the only place to
    say it. An id of another shape than a model the runtime accepts
    (``validation.MODEL_ID_RE``) is left out, and for an id it does not serve the
    engine itself runs the sub-agent on the session's model.
    """
    from kiro_crew.validation import MODEL_ID_RE

    model = spec.get("model")
    if not isinstance(model, str) or not MODEL_ID_RE.fullmatch(model):
        return entry
    return {**entry, "model": model}


def _excluding_switched_off(entry: dict[str, Any], muted: frozenset[str]) -> dict[str, Any]:
    """Target *entry* with ``@server`` in its ``excludedTools`` for each *muted* server.

    *muted* is what the target's spec switches off whole
    (``session_mcp.session_mcp_disabled_servers``, the shared launch predicate, so
    a non-boolean ``disabled`` mutes too). The projection drops each such
    declaration (``kas_agents._project_mcp_servers``), which keeps the target's own
    copy from starting but not a server of the name that reaches it anyway: a
    pooled stub or a Crew server the session-level array carries for the session's
    own agent, or an ``mcp.json`` server. Crew's servers and KAS's always-started
    ones are not exempt, as they are in ``kas_settings_mcp.excluded_whole``: that
    spares servers an agent never named, and the target named these and switched
    them off. Its existing exclusions keep their order. Each ref is
    ``default_crew_servers.kas_server_exclusion``'s: ``@<name>/*`` for a name KAS
    reads as its own tag (``@mcp`` is on every MCP tool). One named ``builtin``
    gets no ref, since built-in tools answer to ``@builtin/...`` too.
    """
    if not muted:
        return entry
    from kiro_crew.acp.default_crew_servers import kas_server_exclusion

    current = entry.get("excludedTools")
    kept = current if isinstance(current, list) else []
    refs = [kas_server_exclusion(n) for n in sorted(muted) if n != _BUILTIN_TAG_NAME]
    return {**entry, "excludedTools": list(dict.fromkeys([*kept, *refs]))}


def on_legacy_negotiation(entry: dict[str, Any], alike: Any = None) -> dict[str, Any]:
    """*entry* with each stdio server that names no ``versionNegotiation`` on ``legacy``.

    KAS reads the key in a sub-agent's own entry and otherwise probes the server with
    ``server/discover`` first, so a classic-only one is started, killed and started again.
    A server declared exactly as *alike* (the session agent's wire entry) declares it is
    left as is, so the two stay one declaration.
    """
    declared = entry.get("mcpServers")
    if not isinstance(declared, dict):
        return entry
    theirs = alike.get("mcpServers") if isinstance(alike, dict) else None
    theirs = theirs if isinstance(theirs, dict) else {}
    servers = {
        n: (
            {**e, "versionNegotiation": "legacy"}
            if isinstance(e, dict)
            and e.get("command")
            and e.get("type") != "registry"
            and "versionNegotiation" not in e
            and theirs.get(n) != e
            else e
        )
        for n, e in declared.items()
    }
    return {**entry, "mcpServers": servers}


def _without_servers(entry: dict[str, Any], names: list[str]) -> dict[str, Any]:
    """*entry* without the *names* servers, whose launch files are removed.

    Each is a Kiro Crew server the session's own entry declares too. The session's
    copy reaches every agent of the batch from the session-level array, as the
    stub of a pooled server both declare alike does, and a second declaration of
    the name would be an unattested launch of it. ``tools`` and ``excludedTools``
    refs stay: one resolves wherever its server is declared.
    """
    declared = entry.get("mcpServers")
    if not names or not isinstance(declared, dict):
        return entry
    dropped = {n: e for n, e in declared.items() if n in names}
    kas_env_launch.discard_batch([{"mcpServers": dropped}])
    out = {k: v for k, v in entry.items() if k != "mcpServers"}
    kept = {n: e for n, e in declared.items() if n not in names}
    if kept:
        out["mcpServers"] = kept
    return out


def _notice(
    parent: str,
    missed: dict[str, str],
    overflow: int,
    untried: Iterable[str] = (),
    full: Sequence[str] = (),
    *,
    whole_folder: bool = False,
    skipped: dict[str, tuple[tuple[str, ...], bool]] | None = None,
) -> str:
    """The session-start lines naming the targets the sub-agent tool cannot reach,
    and the registered ones that start without their *skipped* hooks.

    *whole_folder* is the default agent's engine mount, which reads no pattern of
    anyone's: its overflow is counted without the pattern wording.
    """
    # Three groups, each with a next step that is true for it: the targets left out
    # for their hooks, the names no agent answers to, and every other reason.
    unmatched = [name for name, why in missed.items() if why == _OWN_HOOKS.format(parent=parent)]
    # No chat of its own is offered: the policy may refuse the hook there too.
    refused = [name for name, why in missed.items() if why == _HOOKS_REFUSED]
    hooked = unmatched + refused
    absent = [name for name, why in missed.items() if why in (_NOT_FOUND, _NO_MATCH)]
    lines: list[str] = []
    if unmatched:
        its, one = ("its", unmatched[0]) if len(unmatched) == 1 else ("their", "each")
        why = _OWN_HOOKS_WHY.format(its=its)
        lines.append(_HOOKS_NOTICE.format(names=_listed(unmatched, "and"), why=why, one=one))
    if refused:
        its = "its" if len(refused) == 1 else "their"
        lines.append(_HOOKS_REFUSED_NOTICE.format(names=_listed(refused, "and"), its=its))
    by_events: dict[tuple[tuple[str, ...], bool], list[str]] = {}
    for name, events_runs in (skipped or {}).items():
        by_events.setdefault(events_runs, []).append(name)
    for (events, runs), names in by_events.items():
        single = len(names) == 1
        start, its = ("starts", "its") if single else ("start", "their")
        line = _SKIPPED_HOOKS_NOTICE.format(
            names=_listed(names, "and"), start=start, its=its, events=_listed(list(events), "and")
        )
        step = _RUN_SKIPPED_HOOKS.format(one=names[0] if single else "each") if runs else ""
        lines.append(line + step)
    if absent:
        it = "it" if len(absent) == 1 else "they"
        lines.append(_NOT_FOUND_NOTICE.format(names=_listed(absent, "or"), it=it))
    # A pattern over an unread folder names no one agent to choose, and spawn_run
    # reads the same folder, so its line offers no next step.
    unread = [name for name, why in missed.items() if why == _FOLDER_UNREAD]
    if unread:
        lines.append(
            f"ℹ In this chat, agent {parent} cannot hand work to the agents "
            f"{_listed(unread, 'or')} would match: {_FOLDER_UNREAD}."
        )
    # The engine's bundled agents are no file a chat can be started with, so their
    # line offers no next step.
    wide = [name for name, why in missed.items() if why == _WIDER_TOOLS]
    if wide:
        lines.append(
            f"ℹ In this chat, agent {parent} cannot hand work to "
            f"{'; '.join(f'{name} ({_WIDER_TOOLS})' for name in wide)}."
        )
    parts = [
        f"{name} ({why})"
        for name, why in missed.items()
        if name not in hooked and name not in absent and name not in wide + unread
    ]
    if overflow and whole_folder:
        parts.append(
            f"{overflow} more agents (only the first {MAX_SUBAGENT_TARGETS} own agents "
            "in name order are tried)"
        )
    elif overflow:
        named = ", ".join(untried)
        parts.append(
            f"{overflow} more agents its patterns match{f' ({named})' if named else ''}"
            f" (patterns add at most {MAX_SUBAGENT_TARGETS} agents)"
        )
    if full:
        parts.append(
            f"{len(full)} more agents ({', '.join(full)}) (a chat registers at most "
            f"{kas_agents_mod.KAS_MAX_CUSTOM_AGENTS} agents, its own included)"
        )
    if parts:
        lines.append(
            f"ℹ In this chat, agent {parent} cannot hand work to {'; '.join(parts)}. "
            "Choose that agent for a chat of its own, or start it with spawn_run, which "
            "runs it with its own limits and hooks."
        )
    return "\n\n".join(lines)


def _listed(names: Sequence[str], word: str) -> str:
    """*names* as ``a``, ``a <word> b`` or ``a, b <word> c``."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} {word} {names[-1]}"
