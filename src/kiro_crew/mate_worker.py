"""The crewmate worker: a source-defined base plus the crewmate's own additions.

``rfc-mate-owned-agent-config`` §5.1, §5.4. A crewmate's chat runs on
``kirocrew-mate-conductor`` and its hand-offs on ``kirocrew-mate-worker``, both
written from source on every start (``agent_materialization.service_agents``).
The crewmate's file, ``~/.kiro/mates/agents/<id>.json``, extends the WORKER only,
additively: its prompt after the base's, servers and skills the base lacks (a
base server always wins), and the ``allowedTools`` and ``tools`` selectors for
those servers and for a non-managed server the base declares
(:func:`base_server_selections`). Its restrictions (``excludedTools``, ``disabledTools``, MCP-page
switch-offs, :func:`globally_disabled_refs`) narrow whoever declared them;
its ``hooks``, ``permissions`` and ``toolsSettings`` are layered on exactly
(:mod:`kiro_crew.mate_spec_policy`); ``model`` is ignored, and a file that
names one is logged once (``crewmate_harness.note_unread_file_model``). Nothing from the file
reaches the conductor. The merged spec is governed
and the projection re-applies the ceiling, so an addition never lifts the worker
above POLICY ∩ PROFILE. Stateless.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import crewmate_prompts
from kiro_crew.agent_capabilities_resources import resource_row_key
from kiro_crew.agent_files import (
    MATE_CONDUCTOR_AGENT_FILENAME,
    MATE_WORKER_AGENT_FILENAME,
    is_mate_service_agent,
)
from kiro_crew.context_assembly.output_contract import ASK_CORE, WORKER_ASK_TAIL
from kiro_crew.user_json import copy_json_document

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.crewmate_harness import CrewBackendPin

logger = logging.getLogger(__name__)


class WorkerKitUnreadable(Exception):
    """A crewmate's worker cannot be projected: something holding its limits is unreadable."""


#: The agent a crewmate's worker sessions run on.
MATE_WORKER_AGENT = Path(MATE_WORKER_AGENT_FILENAME).stem
#: The agent a crewmate's own chat runs on.
MATE_CONDUCTOR_AGENT = Path(MATE_CONDUCTOR_AGENT_FILENAME).stem

#: The first line a worker's report opens with when the task needs a capability
#: it does not have; the crewmate's thread is told so on the report
#: (``mate_thread_wakes.report_prompt``).
MISSING_CAPABILITY_PREFIX = "MISSING CAPABILITY:"


@lru_cache(maxsize=1)
def mate_worker_prompt() -> str:
    """The worker's own principles, appended to its source-defined prompt
    (``service_agents._install_mate_worker_agent``), then the coding rules.

    Its crewmate is the one that can ask the user for a tool, so a gap goes back to
    it, named. Every other placeholder is a work-protocol rule ``kirocrew-worker`` is
    assembled from too (``agent._LEDGER_WORKER_RULES``), so the two workers cannot
    drift; a placeholder naming no rule raises ``KeyError`` at the first read. The
    coding rules are the same text ``kirocrew-worker`` carries, and so is the shared
    ask core and worker tail at the end (``context_assembly.output_contract``). A
    function, not a module constant: the rules live behind the ``agent`` facade,
    which this module does not import at load.
    """
    # Not a top-level import: only the facade may import ``agent_parts``
    # (``test_agent_parts.py``), and loading the facade here would pull it into
    # every importer of this module.
    from kiro_crew import agent as agent_mod

    rules = agent_mod._LEDGER_WORKER_RULES
    names = crewmate_prompts.placeholders("worker.principles") - {"missing_prefix"}
    principles = crewmate_prompts.fill(
        "worker.principles",
        missing_prefix=MISSING_CAPABILITY_PREFIX,
        **{name: rules[name].strip() for name in names},
    )
    return (
        principles
        + "\n\n"
        + crewmate_prompts.text("worker.coding_rules")
        + "\n\n"
        + ASK_CORE
        + WORKER_ASK_TAIL
    )


#: The sub-agent tools a crewmate's conductor does not mount. Its hand-off is a
#: worker session (``session_create`` / ``session_send`` /
#: ``session_read_message``), so ``spawn_run`` and the tools that only act on a
#: run it started are taken out of the conductor's tool list
#: (``excludedTools``, which both engines apply), and the spawn gate refuses a
#: spawn whose parent runs on the conductor
#: (``subagent_parts.agent_policy.conductor_spawn_refusal``).
MATE_CONDUCTOR_EXCLUDED_TOOLS = tuple(
    f"@kirocrew-core/{tool}"
    for tool in (
        "spawn_run",
        "spawn_sub_agents",
        "spawn_continue",
        "spawn_steer",
        "spawn_status",
        "spawn_release",
        "spawn_stop",
        "spawn_list",
        # These start work of their own; on the conductor that work goes to
        # the worker instead.
        "task_run",
        "workflow_run",
    )
)


def is_conductor_execution(execution: Any, config: Any = None) -> bool:
    """Whether *execution* (an attested ``ExecutionContext``) is a crewmate's conductor chat.

    Positive identity: a ``member`` selection that chats on the conductor. Given
    *config*, that is :func:`member_record_template` with the member's current
    binding, the rule its chat dispatches by, so a thread whose record kept an
    older template is still its crewmate's conductor. Without *config* only the
    record's own template is read. A worker the crewmate opened is a ``template``
    selection on the worker, so it answers False, as does a missing record.
    """
    if execution is None or getattr(execution, "selection_kind", "") != "member":
        return False
    template_id = getattr(execution, "template_id", "")
    if member_chat_template(template_id) == MATE_CONDUCTOR_AGENT:
        return True
    if config is None:
        return False
    bound = bound_kiro_agent_for(config, getattr(execution, "member_id", None))
    return member_record_template(template_id, bound) == MATE_CONDUCTOR_AGENT


def bound_kiro_agent_for(config: Any, member_id: Any) -> str:
    """The ``kiro_agent`` *member_id*'s row in *config* binds, else ``""``. In memory."""
    from kiro_crew.execution_context import member_config_for_id

    if not member_id:
        return ""
    try:
        _, binding = member_config_for_id(config, member_id)
    except Exception:  # noqa: BLE001 - an unknown or ambiguous id binds nothing
        return ""
    return str(getattr(binding, "kiro_agent", "") or "")


def member_record_template(template_id: str, bound_kiro_agent: str = "") -> str:
    """The agent a ``member`` record chats on, given its member's current binding.

    The conductor when *bound_kiro_agent* (the member's ``kiro_agent`` in config
    now) owns a crewmate file, whatever older template the record kept; else
    :func:`member_chat_template` on the record's own *template_id*. The one rule the
    chat (``session_agent_selection``) and :func:`is_conductor_execution` share.
    """
    if bound_kiro_agent and is_mate_owned_agent(bound_kiro_agent):
        return MATE_CONDUCTOR_AGENT
    return member_chat_template(template_id)


def member_chat_template(template_id: str) -> str:
    """The agent a ``member`` record's *template_id* chats on.

    A record naming the crewmate's own file chats on the conductor; any other
    template is returned as named.
    """
    if not template_id or template_id == MATE_CONDUCTOR_AGENT:
        return template_id
    return MATE_CONDUCTOR_AGENT if is_mate_owned_agent(template_id) else template_id


def is_legacy_binding(name: str, binding: Any) -> bool:
    """Whether ``config.agents[name]`` is a legacy built-in binding, not a crewmate.

    Positive signature: a ``builtin`` binding that never got a member identity
    (an older install's ``assistant``, the built-in ``kirocrew-conductor``).
    ``GET /api/agents`` lists one only once its DM thread holds a message, the
    rule ``GET /api/members`` applies to every non-dashboard-created row. The
    reserved ``default`` member is excluded by name, and a user-created crewmate
    on shared memory (``source`` ``kirocrew``, no id yet) is not legacy.
    """
    if name == "default":
        return False
    if getattr(binding, "source", "") != "builtin":
        return False
    return not str(getattr(binding, "member_id", "") or "").strip()


def conductor_mcp_servers() -> frozenset[str]:
    """The MCP servers a crewmate's conductor may mount: the gateway's own.

    The conductor's tool set is fixed by the gateway, whatever servers the user
    has: these are the platform servers Crew itself launches
    (``agent._MANAGED_MCP_SERVERS``). Every other server, the user's included,
    reaches the crewmate's worker only, through its own file.
    """
    from kiro_crew import agent as agent_mod

    return frozenset(agent_mod._MANAGED_MCP_SERVERS)


#: The conductor-only ``kirocrew-mate`` tools the worker does not mount: the
#: worker does the work, and a capability it lacks is reported back to the
#: conductor, which alone reads the catalog and asks the user for an addition.
MATE_WORKER_EXCLUDED_TOOLS = (
    "@kirocrew-mate/request_capabilities",
    "@kirocrew-mate/find_capabilities",
)

#: The parts of a crewmate's file that extend the worker. A template copied in as
#: the worker's extra kit (``mate_worker_kit``) copies exactly these.
ADDITION_KEYS = ("prompt", "mcpServers", "resources", "skills", "allowedTools")


def is_mate_owned_agent(kiro_agent: str) -> bool:
    """Whether *kiro_agent* names a crewmate-owned file and nothing at the user level.

    Read from the materialized-agents snapshot, which the crewmate writers update.
    An unknown name is rescanned off the loop. On the loop a rescan is scheduled
    and the answer comes from :func:`_mate_file_on_disk`, two file stats, so a
    crewmate created a moment ago (its file written by another process) chats on
    the conductor and never on its own file.
    """
    import asyncio

    from kiro_crew.config import loader

    if not kiro_agent:
        return False
    if loader._MATERIALIZED_AGENTS_READY and kiro_agent in loader._MATERIALIZED_MATE_ONLY:
        return True
    known = loader._MATERIALIZED_AGENTS_READY and kiro_agent in loader._MATERIALIZED_AGENTS
    if not known:
        # Not in the snapshot at all: a file another process wrote (the command
        # line's create) or one written before any scan. Off the loop it is
        # rescanned here; on the loop a rescan is scheduled and this one call
        # answers from the two files a full scan would weigh, not a rescan.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loader.refresh_materialized_agents(heal_default=False)
        else:
            loader.schedule_materialized_agents_refresh()
            return _mate_file_on_disk(kiro_agent)
    return kiro_agent in loader._MATERIALIZED_MATE_ONLY


def _mate_file_on_disk(kiro_agent: str) -> bool:
    """Whether *kiro_agent*'s Bot file is a file and ``<agents>/<kiro_agent>.json`` is not.

    The on-loop answer for a name the snapshot does not know yet: two ``stat``
    calls, no directory scan. A user-level file of that name wins, the rule the
    full scan applies, so a real user agent is never read as a crewmate. Both ask
    for a regular file: on Windows ``Nul.json`` stats as the NUL device. The mate
    conductor and worker share the crewmate folder and are never a crewmate's file.
    A name that is not a plain file stem, or a stat that fails, answers False.
    """
    from kiro_crew.agent_files import is_mate_service_agent
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.mate_config import mate_config_path

    if is_mate_service_agent(kiro_agent) or Path(kiro_agent).name != kiro_agent:
        return False
    if kiro_agent in (".", ".."):
        return False
    try:
        if (paths_mod.kiro_agents_dir() / f"{kiro_agent}.json").is_file():
            return False
        return mate_config_path(kiro_agent).is_file()
    except (OSError, ValueError):
        return False


def member_chat_agent(kiro_agent: str) -> str:
    """The agent a crewmate's own chat runs on, for its bound ``kiro_agent``.

    The conductor when the binding owns a crewmate file
    (:func:`is_mate_owned_agent`), else the bound name through
    ``dispatch_kiro_agent``. The crewmate file never reaches the chat.
    """
    from kiro_crew.config.loader import dispatch_kiro_agent

    if is_mate_owned_agent(kiro_agent):
        return MATE_CONDUCTOR_AGENT
    return dispatch_kiro_agent(kiro_agent)


#: Keys a platform-server entry may carry and still say nothing of its own: an
#: on/off switch with no transport.
_BARE_OVERRIDE_KEYS = frozenset({"disabled"})


def drop_partial_platform_servers(spec: Any) -> list[str]:
    """Remove from *spec* each platform-server entry that is only an on/off switch.

    The gateway supplies platform servers (:func:`conductor_mcp_servers`); an entry
    like ``{"disabled": false}`` with no transport would never launch. Anything
    else, and a switch-OFF (a restriction, :func:`disabled_base_servers`), stays.
    Edits *spec* in place; returns the names removed.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    servers = spec.get("mcpServers") if isinstance(spec, dict) else None
    if not isinstance(servers, dict):
        return []
    platform = conductor_mcp_servers()
    dropped = [
        name
        for name, entry in servers.items()
        if name in platform
        and isinstance(entry, dict)
        and set(entry) <= _BARE_OVERRIDE_KEYS
        and not mcp_entry_is_muted(entry)
    ]
    for name in dropped:
        del servers[name]
    return dropped


def _server_of(ref: str) -> str:
    """The server a ``@server`` / ``@server/tool`` reference names, else ``""``."""
    if not ref.startswith("@"):
        return ""
    return ref[1:].split("/", 1)[0]


def covered_by(ref: str, selectors: Iterable[str]) -> bool:
    """Whether a strictly broader selector grants everything *ref* selects.

    Grant/approval decisions use ``mcp_refs.entry_reaches``; this is deduplication.
    """
    refs = set(selectors)
    return (ref != "*" and "*" in refs) or (
        ref.startswith("@") and "/" in ref and f"@{_server_of(ref)}" in refs
    )


def collapse_selectors(refs: Iterable[str]) -> list[str]:
    """Keep unique selectors in order, omitting those covered by a broader one."""
    unique = dict.fromkeys(refs)
    return [ref for ref in unique if not covered_by(ref, unique)]


def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def resource_entries(value: Any) -> dict[str, Any]:
    """*value*'s ``resources`` entries by row key, first one of each key kept.

    A string is its own key and an object (a knowledge base) is keyed
    ``<type>:<name>`` (``agent_capabilities_resources.resource_row_key``), so an
    object is carried as written and a list never gains two entries sharing a key.
    """
    out: dict[str, Any] = {}
    for entry in value if isinstance(value, list) else []:
        key = resource_row_key(entry)
        if key is not None and key not in out:
            out[key] = copy_json_document(entry)
    return out


def _servers(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return {k: v for k, v in value.items() if isinstance(k, str) and isinstance(v, dict)}


def disabled_tool_refs(servers: Any) -> list[str]:
    """``@server/tool`` for every tool an ``mcpServers`` entry's ``disabledTools`` turns off.

    The KAS customAgents wire drops ``disabledTools`` from a server entry
    (``kas_agents._KAS_DISCARDED_ENTRY_KEYS``), so the restriction is re-expressed
    in a field the wire carries and the engine applies: ``excludedTools``, which
    takes the tool out of the session's tool list. Only string tool names count.
    """
    refs: list[str] = []
    for name, entry in _servers(servers).items():
        for tool in _strings(entry.get("disabledTools")):
            ref = f"@{name}/{tool}"
            if tool.strip() and ref not in refs:
                refs.append(ref)
    return refs


def server_selectors(spec: dict[str, Any], names: Any) -> list[str]:
    """The ``tools`` entries of *spec* that select a tool on one of the servers *names*.

    ``@server`` mounts the whole server and ``@server/tool`` one tool of it, so
    a template that lists only ``@notes/read`` gives ``notes`` that one tool. A
    ``*`` in *spec*'s tools selects every server whole. A server *spec* never
    selects gets nothing: declaring a server is not mounting it.
    """
    wanted = set(names)
    tools = _strings(spec.get("tools"))
    if "*" in tools:
        return [f"@{name}" for name in names]
    return [ref for ref in dict.fromkeys(tools) if _server_of(ref) in wanted]


def worker_additions(base: dict[str, Any], mate_spec: dict[str, Any]) -> dict[str, Any]:
    """What *mate_spec* adds on top of the worker *base*.

    Anything the base already carries is not an addition, so a file holding a
    full copy of a template that matches the base (the default template) adds
    nothing. The prompt's addition is what it carries beyond the base's own
    prompt text: a prompt that opens with the base's text adds only the rest.
    """
    base_servers = _servers(base.get("mcpServers"))
    added_servers = {
        name: copy_json_document(entry)
        for name, entry in _servers(mate_spec.get("mcpServers")).items()
        if name not in base_servers
    }
    base_prompt = base.get("prompt") if isinstance(base.get("prompt"), str) else ""
    raw_prompt = mate_spec.get("prompt")
    prompt = raw_prompt.strip() if isinstance(raw_prompt, str) else ""
    own = (base_prompt or "").strip()
    if own and prompt and own.startswith(prompt):
        # The base opens with this whole prompt (the worker base is the default
        # template's prompt plus the worker's own principles), so it adds nothing.
        prompt = ""
    elif own and prompt.startswith(own):
        # A template built on the default one opens with the base's own text;
        # only what follows it is an addition, or the worker would read it twice.
        prompt = prompt[len(own) :].strip()
    additions: dict[str, Any] = {"prompt": prompt, "mcpServers": added_servers}
    # The file's own selectors for the servers it adds, so a template that
    # mounts one tool of a server does not hand the worker the whole server.
    additions["tools"] = [
        *server_selectors(mate_spec, added_servers),
        *base_server_selections(base, mate_spec, "tools"),
    ]
    have = set(_strings(base.get("skills")))
    additions["skills"] = [
        s for s in dict.fromkeys(_strings(mate_spec.get("skills"))) if s not in have
    ]
    held = resource_entries(base.get("resources"))
    additions["resources"] = [
        entry
        for key, entry in resource_entries(mate_spec.get("resources")).items()
        if key not in held
    ]
    additions["allowedTools"] = [
        *(
            ref
            for ref in dict.fromkeys(_strings(mate_spec.get("allowedTools")))
            if _server_of(ref) in added_servers
        ),
        *base_server_selections(base, mate_spec, "allowedTools"),
    ]
    # A restriction, not an addition: the file's per-tool limits count for EVERY
    # server it names, a base server included, because the server entry the base
    # wins with must not carry the file's narrowing away.
    additions["disabledTools"] = disabled_tool_refs(mate_spec.get("mcpServers"))
    # The file's own ``excludedTools`` is a restriction too, kept whole: a tool it
    # takes out stays out of the worker, whoever declared it.
    additions["excludedTools"] = list(dict.fromkeys(_strings(mate_spec.get("excludedTools"))))
    # A whole-server switch-off on a server the base declares is a restriction as
    # well. Only the NAME is carried: the base's entry keeps its transport, and the
    # merge mutes it. (A server the file adds keeps its own ``disabled`` above.)
    additions["disabledServers"] = disabled_base_servers(base, mate_spec)
    # The file's hooks, permission rules and tool settings, kept whole: the
    # merge layers them on exactly or refuses (``mate_spec_policy.layer_policy``).
    from kiro_crew.mate_spec_policy import policy_of

    additions.update(policy_of(mate_spec))
    return additions


def base_server_selections(base: dict[str, Any], mate_spec: dict[str, Any], key: str) -> list[str]:
    """The file's own *key* selectors for servers the worker *base* declares.

    The base declares some servers without selecting their tools; a Bot whose
    file names ``@server`` or ``@server/tool`` for one of them gets those tools.
    Only explicit selectors count: a ``*`` in the file selects the servers the
    file adds, never every server the base declares. Crew's own managed servers
    keep the base's selection, so the file cannot widen the control plane.
    """
    from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS

    # A base server the file switches off selects nothing.
    base_servers = (
        set(_servers(base.get("mcpServers")))
        - set(KIROCREW_BIN_MCP_SERVERS)
        - set(disabled_base_servers(base, mate_spec))
    )
    have = _strings(base.get(key))
    return [
        ref
        for ref in dict.fromkeys(_strings(mate_spec.get(key)))
        if _server_of(ref) in base_servers and ref not in have and not covered_by(ref, have)
    ]


def disabled_base_servers(base: dict[str, Any], mate_spec: dict[str, Any]) -> list[str]:
    """The base servers *mate_spec* switches off whole (``disabled``, read fail-closed).

    Read with :func:`kiro_crew.mcp_cleanup.mcp_entry_is_muted`, the launch
    decision's own reading, so the merge mutes exactly what a launch would skip.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    base_servers = _servers(base.get("mcpServers"))
    return [
        name
        for name, entry in _servers(mate_spec.get("mcpServers")).items()
        if name in base_servers and mcp_entry_is_muted(entry)
    ]


def has_additions(additions: dict[str, Any]) -> bool:
    """Whether *additions* would change the worker at all."""
    return any(additions.get(key) for key in ADDITION_KEYS)


def merge_worker_spec(base: dict[str, Any], additions: dict[str, Any]) -> dict[str, Any]:
    """The worker spec: *base* with *additions* layered on, then governed.

    *base* must carry its prompt as literal text (the caller resolves a
    ``file://`` prompt first); the result's prompt is literal too. The base is
    never mutated.
    """
    spec = copy_json_document(base)
    spec["name"] = MATE_WORKER_AGENT
    extra = additions.get("prompt") or ""
    if extra:
        own = spec.get("prompt") if isinstance(spec.get("prompt"), str) else ""
        spec["prompt"] = f"{own.rstrip()}\n\n{extra}" if own else extra
    servers = _servers(spec.get("mcpServers"))
    added = _servers(additions.get("mcpServers"))
    for name, entry in added.items():
        servers.setdefault(name, copy_json_document(entry))
    # The file's switch-off of a base server mutes the base's own entry; the
    # transport is never taken from the file. The KAS projection does not declare
    # a muted entry (``kas_agents``), so the worker does not launch it.
    muted = [name for name in _strings(additions.get("disabledServers")) if name in servers]
    for name in muted:
        servers[name] = {**servers[name], "disabled": True}
    spec["mcpServers"] = servers
    extra_skills = _strings(additions.get("skills"))
    if extra_skills:
        spec["skills"] = list(dict.fromkeys([*_strings(spec.get("skills")), *extra_skills]))
    extra_resources = resource_entries(additions.get("resources"))
    if extra_resources:
        merged = resource_entries(spec.get("resources"))
        for key, entry in extra_resources.items():
            merged.setdefault(key, entry)
        spec["resources"] = list(merged.values())
    # Selectors reach a server the file adds, and one the base declares
    # (``base_server_selections`` already chose which of those count).
    selectable = set(servers) - set(muted)
    tools = _strings(spec.get("tools"))
    if "*" not in tools:
        for ref in _strings(additions.get("tools")):
            if _server_of(ref) in selectable and ref not in tools:
                tools.append(ref)
    spec["tools"] = tools
    allowed = _strings(spec.get("allowedTools"))
    for ref in _strings(additions.get("allowedTools")):
        if _server_of(ref) in selectable and ref not in allowed:
            allowed.append(ref)
    # A muted server's approvals grant nothing; drop them so none outlives the mute.
    allowed = [ref for ref in allowed if _server_of(ref) not in muted]
    # Per-tool limits, from the base's own entries and the file's, are hidden from
    # the session rather than refused at its start: each disabled tool joins
    # ``excludedTools`` and loses any auto-approval naming it.
    off = list(
        dict.fromkeys([*disabled_tool_refs(servers), *_strings(additions.get("disabledTools"))])
    )
    excluded = list(
        dict.fromkeys(
            [*_strings(spec.get("excludedTools")), *_strings(additions.get("excludedTools")), *off]
        )
    )
    if excluded:
        spec["excludedTools"] = excluded
        allowed = [ref for ref in allowed if ref not in excluded]
        for ref in excluded:
            if not ref.startswith("@") or "/" not in ref:
                continue
            server, _, tool = ref[1:].partition("/")
            entry = servers.get(server)
            approve = entry.get("autoApprove") if isinstance(entry, dict) else None
            if isinstance(approve, list) and tool in approve:
                entry["autoApprove"] = [t for t in approve if t != tool]
    spec["allowedTools"] = allowed
    from kiro_crew.mate_spec_policy import POLICY_KEYS, layer_policy

    # Raises ``SpecPolicyUncarried`` (a ``WorkerKitUnreadable``) for a field that
    # cannot land exactly, so the worker is refused rather than run looser.
    layer_policy(spec, {k: additions[k] for k in POLICY_KEYS if k in additions}, worker=True)
    # The ceiling applies to the MERGED spec, not to the file alone: a grant the
    # file carries for a server it adds is withheld here exactly as it would be
    # on any other spec Crew writes.
    from kiro_crew.platform.governance import sanitize_agent_config_governance

    sanitize_agent_config_governance(spec)
    return spec


def mate_file_for_member(member_id: str, config: Any = None) -> str:
    """The name of the crewmate file *member_id*'s binding owns, else ``""``.

    The binding's ``kiro_agent`` names the file; it counts only when the name is
    declared in the crewmate folder and NOT at the user level (a user-level spec
    of the same name is someone's custom agent, never this crewmate's additions).
    Blocking file I/O; callers run it off the event loop.
    """
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.execution_context import member_config_for_id

    if config is None:
        from kiro_crew.config.loader import KiroCrewConfig

        config = KiroCrewConfig.load()
    try:
        _, binding = member_config_for_id(config, member_id)
    except Exception:  # noqa: BLE001 - an unknown or ambiguous id owns no file
        return ""
    name = getattr(binding, "kiro_agent", "") or ""
    if not name or is_mate_service_agent(name):
        # The conductor and worker specs share the crewmate folder; neither is
        # any crewmate's file.
        return ""
    if not agent_specs.agent_spec_absent(paths_mod.kiro_agents_dir(), name):
        return ""
    if agent_specs.agent_spec_absent(paths_mod.mate_agents_dir(), name):
        return ""
    return name


def globally_disabled_refs(server_names: Any) -> list[str]:
    """``@server/tool`` for each tool the user switched off on the dashboard's MCP page.

    The KAS wire carries only the agent spec, so the page's ``disabledTools``
    switch is applied here to *server_names*, read through ``list_servers`` as
    the page shows it. An unreadable config adds nothing. Blocking.
    """
    names = set(server_names or ())
    if not names:
        return []
    try:
        from kiro_crew.mcp_discovery import list_servers

        rows = list_servers()
    except Exception:  # noqa: BLE001 - no readable config means no switch to honour
        logger.warning("MCP config unreadable; the worker keeps its own tool limits", exc_info=True)
        return []
    refs: list[str] = []
    for row in rows:
        if getattr(row, "name", None) not in names:
            continue
        for tool in getattr(row, "disabled_tools", None) or []:
            if isinstance(tool, str) and tool.strip():
                refs.append(f"@{row.name}/{tool}")
    return list(dict.fromkeys(refs))


def _with_global_tool_offs(base: dict[str, Any], additions: dict[str, Any]) -> dict[str, Any]:
    """*additions* with the dashboard's per-tool switches for every mounted server."""
    names = [*_servers(base.get("mcpServers")), *_servers(additions.get("mcpServers"))]
    refs = globally_disabled_refs(names)
    if not refs:
        return additions
    out = dict(additions)
    out["disabledTools"] = list(dict.fromkeys([*_strings(additions.get("disabledTools")), *refs]))
    return out


def resolve_worker_spec(
    base: dict[str, Any],
    member_id: str | None,
    *,
    refuse_tool_limits: bool = False,
    refuse_spec_policy: bool = False,
    mcp_tool_limits_carried: bool = False,
    native_tool_limits_carried: bool = False,
    conducting: bool = False,
    app_turn: bool = False,
) -> dict[str, Any]:
    """The worker spec a session of *member_id*'s worker runs on.

    *base* has its prompt literal. No member, or a member not on its own file, gives
    the governed base less its revocations. A binding on its own file whose file is
    absent or shadowed, or an unreadable file or record, raises
    :class:`WorkerKitUnreadable` (fail closed). With *refuse_tool_limits* (a host
    that cannot honour single-tool limits), a file that sets any refuses with
    ``capability_tool_limits_unsupported``, judged on the same read the merge uses;
    with *mcp_tool_limits_carried* too (a host that carries the MCP half,
    ``ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS``), only what
    :func:`uncarried_tool_limits_of` names refuses, read with
    *native_tool_limits_carried*.
    With *refuse_spec_policy* (a host that applies none of ``hooks``, ``permissions``
    and ``toolsSettings``), a file that sets any refuses with
    :class:`~kiro_crew.mate_spec_policy.SpecPolicyUncarried` naming them.
    With *conducting* (the session is one of the Bot's conducting workers, decided
    by :func:`worker_session_spec`), the conducting kit
    (:func:`kiro_crew.mate_worker_conducts.conducting_worker_kit`) is layered on
    the governed merge before the revocations and held approvals strip it.
    With *app_turn* (an app's turn for the Bot, :func:`worker_session_spec`), the turn's
    switch-offs join the file's additions (``mate_worker_app_turns``): no scheduling
    server and no core tool that starts other work.
    """
    from kiro_crew import mate_approval_revocations as revocations
    from kiro_crew.mate_worker_app_turns import app_turn_additions

    def _offs(additions: dict[str, Any]) -> dict[str, Any]:
        return _with_global_tool_offs(
            base, app_turn_additions(additions) if app_turn else additions
        )

    if not member_id:
        return merge_worker_spec(base, _offs({}))
    name = mate_file_for_member(member_id)
    if not name:
        claimed = _claimed_file(member_id)
        if claimed:
            raise WorkerKitUnreadable(
                f"Bot {member_id!r}: its own file {claimed!r} is missing or shadowed "
                f"by a user-level agent, so its worker would run without its limits"
            )
        return revocations.strip(
            _with_conducting_kit(merge_worker_spec(base, _offs({})), conducting),
            _revoked_or_refuse(member_id, _binding_alias(member_id)),
        )
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.config import paths as paths_mod

    mate_dir = paths_mod.mate_agents_dir()
    try:
        mate_spec = agent_specs.load_agent_spec(mate_dir, name)
        prompt = agent_specs.spec_prompt(mate_spec)
        # Resolved only when the file names a prompt: ``resolve_prompt`` answers
        # a prompt-less spec with the KAS fallback text, which is not an addition.
        if isinstance(prompt, str) and prompt.strip():
            mate_spec["prompt"] = agent_specs.resolve_prompt(
                mate_spec, agent_id=name, agents_dir=mate_dir
            )
        else:
            mate_spec["prompt"] = ""
    except agent_specs.AgentSpecUnreadable as exc:
        logger.warning(
            "Bot %r: its worker file %r is unreadable; refusing the worker",
            member_id,
            name,
            exc_info=True,
        )
        raise WorkerKitUnreadable(
            f"Bot {member_id!r}: its worker file {name!r} cannot be read, so its "
            f"worker would run without the Bot's own limits; fix or re-save the file"
        ) from exc
    from kiro_crew.agent_discovery import spec_model

    file_model = spec_model(mate_spec).strip()
    if file_model and file_model != "auto":
        from kiro_crew.crewmate_harness import note_unread_file_model

        note_unread_file_model(member_id, name, file_model)
    if mcp_tool_limits_carried:
        limits = uncarried_tool_limits_of(
            mate_spec, native_tool_limits_carried=native_tool_limits_carried
        )
    else:
        limits = tool_limits_of(mate_spec)
    if refuse_tool_limits and limits:
        from kiro_crew.session_capabilities import CapabilityStartupError

        raise CapabilityStartupError("capability_tool_limits_unsupported")
    if refuse_spec_policy:
        from kiro_crew.mate_spec_policy import policy_of, uncarried

        carried = policy_of(mate_spec)
        if carried:
            raise uncarried(sorted(carried), "this backend does not apply them; run the Bot on kas")
    _use_registered_app_launch_lines(base, mate_spec)
    additions = worker_additions(base, mate_spec)
    from kiro_crew.mate_held_rules import strip_held_approvals

    # An approval the owner took away in Approvals stays away, base-granted or not,
    # and a capability a held limit covers keeps no pre-approval, so its calls ask.
    return strip_held_approvals(
        revocations.strip(
            _with_conducting_kit(merge_worker_spec(base, _offs(additions)), conducting),
            _revoked_or_refuse(member_id, name),
        ),
        member_id,
        name,
    )


def _with_conducting_kit(spec: dict[str, Any], conducting: bool) -> dict[str, Any]:
    """*spec* with the conducting kit layered on when *conducting*, else untouched."""
    if not conducting:
        return spec
    from kiro_crew.mate_worker_conducts import conducting_worker_kit

    return conducting_worker_kit(spec)


def _use_registered_app_launch_lines(base: dict[str, Any], mate_spec: dict[str, Any]) -> bool:
    """Launch each enabled app's server *mate_spec* adds as the gateway registers it now.

    The file says WHICH of an app's servers the Bot has; how to start one is the
    app's current install, re-read from the agent config the add copied it from,
    so an upgrade that replaces the install leaves no worker on a deleted path.
    The file keeps the keys an add never copies (``autoApprove``, ``disabled``,
    ``disabledTools``). Every other server, an app server that config does not
    list now, and one whose declared name has a ``/`` keep the file's entry: only
    an unaliased ``app:server`` key carries a ``:``, and an alias can be another
    server's. False when that config could not be read: every entry stays the file's.
    Blocking.
    """
    servers = mate_spec.get("mcpServers")
    base_servers = _servers(base.get("mcpServers"))
    if not isinstance(servers, dict) or not any(":" in n for n in set(servers) - set(base_servers)):
        return True
    from kiro_crew import agent as agent_mod
    from kiro_crew.apps import bridges
    from kiro_crew.mate_capability_catalog import _TRANSPORT_DROP
    from kiro_crew.mcp_provenance import DERIVED_KEY, SOURCE_KEY, WITHHELD_KEY

    enabled = agent_mod._app_owned_mcp_keys()
    try:
        registered = bridges.registered_app_mcp_servers(strict=True)
    except Exception:  # noqa: BLE001 - any failed read keeps the file's lines
        return False
    not_launch = _TRANSPORT_DROP | {DERIVED_KEY, WITHHELD_KEY, SOURCE_KEY}
    for name, entry in servers.items():
        live = registered.get(name)
        if name in base_servers or ":" not in name or enabled.get(name) is not True:
            continue
        if not isinstance(entry, dict) or not isinstance(live, dict):
            continue
        own = {k: v for k, v in entry.items() if k in _TRANSPORT_DROP}
        servers[name] = {**{k: v for k, v in live.items() if k not in not_launch}, **own}
    return True


def _binding_alias(member_id: str) -> str:
    """The roster key of *member_id*'s binding (its file id), ``""`` when unknown."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.execution_context import member_config_for_id

    try:
        return member_config_for_id(KiroCrewConfig.load(), member_id)[0]
    except Exception:  # noqa: BLE001 - an unknown or ambiguous id has no binding
        return ""


def _claimed_file(member_id: str, config: Any = None) -> str:
    """The file id *member_id*'s binding points at as its own, ``""`` when it does not."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.execution_context import member_config_for_id

    try:
        alias, binding = member_config_for_id(config or KiroCrewConfig.load(), member_id)
    except Exception:  # noqa: BLE001 - an unknown or ambiguous id claims no file
        return ""
    return alias if getattr(binding, "kiro_agent", "") == alias else ""


def _claimed_crewmate_file(member_id: str, config: Any = None) -> str:
    """The crewmate file *member_id* had and lost, ``""`` for any other binding.

    Positive identity, not a guess from what does not resolve: the binding's
    ``kiro_agent`` is its own alias AND the crewmate owner record names that id
    (:func:`mate_config.crewmate_file_on_record`; every crewmate file write
    records it, and nothing removes it). A self-named binding to an installed,
    workspace-declared or built-in agent was never a crewmate file, so it keeps
    the member route. An owner record that cannot be read keeps a self-named
    binding refused. Blocking file I/O.
    """
    from kiro_crew.mate_config import MateConfigError, crewmate_file_on_record

    claimed = _claimed_file(member_id, config)
    if not claimed:
        return ""
    try:
        return claimed if crewmate_file_on_record(claimed) else ""
    except MateConfigError:
        logger.warning("Bot owner record unreadable; %r stays refused", claimed)
        return claimed


def _revoked_or_refuse(member_id: str, file_id: str) -> list[str]:
    from kiro_crew import mate_approval_revocations as revocations

    try:
        return revocations.revoked(file_id)
    except revocations.RevocationsUnreadable as exc:
        raise WorkerKitUnreadable(
            f"Bot {member_id!r}: the approvals its owner revoked cannot be read "
            f"(revoked-approvals.json), so its worker would run them again; fix the file"
        ) from exc


def _is_bare_dashboard_slot(key: str) -> bool:
    """Whether *key* is a dashboard chat slot's own name.

    That is ``chat-7`` or ``chat-7-1785396512``, the part of its session key
    after ``dashboard:``. ``isascii`` keeps the digits to 0-9, since
    ``str.isdigit`` alone accepts other Unicode digits.
    """
    if not key.startswith("chat-"):
        return False
    parts = key[len("chat-") :].split("-")
    return 1 <= len(parts) <= 2 and all(p.isascii() and p.isdigit() for p in parts)


def _worker_scope_key(session_key: str) -> str:
    """*session_key* as the worker's execution record is filed under.

    A worker's record is bound under its ``dashboard:<slot>`` session key
    (``session_create``), so a bare slot name finds no record and the worker's
    skill scope is refused. Only the exact bare-slot shape is mapped, and
    only when it names no record of its own; every other key is returned
    unchanged and still has to name a record. Blocking.
    """
    if not session_key or not _is_bare_dashboard_slot(session_key):
        return session_key
    # A record filed under the bare name itself is that session's own, so it is
    # kept; no binder writes one today (``session_create`` binds dashboard:).
    from kiro_crew.execution_context import read_session_execution

    try:
        if read_session_execution(session_key) is not None:
            return session_key
    except Exception:  # noqa: BLE001 - the seam below refuses an unreadable record itself
        return session_key
    # The caller that sends a bare slot name is unknown; the stack names it.
    logger.warning(
        "worker session %s: bare slot name, read as dashboard:%s",
        session_key,
        session_key,
        stack_info=True,
    )
    return f"dashboard:{session_key}"


def _side_turn_parent_key(session_key: str) -> str | None:
    """The parent chat's session key for a side or thread turn on a worker chat.

    A side chat runs under ``side:<slot>[:<gen>]`` and a reply thread under
    ``thread:<slot>:<mid>``; neither binds an execution record of its own, so the
    parent's ``dashboard:<slot>`` record names the Bot. ``None`` for any other key,
    or a parent that is not a dashboard chat slot.
    """
    for prefix in ("side:", "thread:"):
        if session_key.startswith(prefix):
            slot = session_key[len(prefix) :].split(":", 1)[0]
            return f"dashboard:{slot}" if _is_bare_dashboard_slot(slot) else None
    return None


def mate_service_scope_spec(
    agent: str, session_key: str, *, member_id: str | None = None
) -> tuple[dict | None, Path] | None:
    """``(spec or None when unreadable, path)`` the crewmate conductor's or worker's
    skill scope and Crew-fired spec hooks read, else ``None``: their specs live in
    the crewmate folder, which the roster does not list. A worker's is its session's
    merged spec, or *member_id*'s for a worker whose session is not opened yet; the
    conductor's is the stock spec."""
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.config import paths as paths_mod

    if agent not in (MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT):
        return None
    path = paths_mod.mate_agents_dir() / f"{agent}.json"
    try:
        spec = agent_specs.load_agent_spec(path.parent, agent)
        if agent == MATE_WORKER_AGENT and member_id is not None:
            spec = resolve_worker_spec({**spec, "prompt": ""}, member_id)
        elif agent == MATE_WORKER_AGENT:
            spec = worker_session_spec({**spec, "prompt": ""}, session_key)
    except (agent_specs.AgentSpecUnreadable, WorkerKitUnreadable):
        return None, path
    return spec, path


def is_own_worker_execution(execution: Any) -> bool:
    """Whether *execution* is a crewmate's own worker: the worker on that crewmate's store.

    Positive identity from the attested record ``session_create`` binds at the
    child's birth: a ``template`` selection running :data:`MATE_WORKER_AGENT`
    with a member id. Every other record, and no record, answers False.
    """
    return (
        execution is not None
        and getattr(execution, "selection_kind", "") == "template"
        and getattr(execution, "template_id", "") == MATE_WORKER_AGENT
        and bool(getattr(execution, "member_id", None))
    )


def is_told_of_own_library(execution: Any) -> bool:
    """Whether this turn is told of the member's own knowledge library.

    Read from the execution record, not from the desk: the member runs as itself on
    its thread, on a channel and on a schedule, and its own worker works for it. A
    delegate on any other template is not told. A record with no member id has no
    library of its own.
    """
    if execution is None or not execution.member_id:
        return False
    return execution.selection_kind == "member" or is_own_worker_execution(execution)


def is_conducting_worker_execution(session_key: str, execution: Any, config: Any = None) -> bool:
    """Whether *execution* on *session_key* is a crewmate's own worker that conducts.

    :func:`is_own_worker_execution` on the attested record, and the session the
    Bot's own thread created with the Bot's ``worker_conducts`` switch on
    (``members.conducting_worker_session``: marked thread-born, known as the Bot's
    worker, switch read now). A worker a worker created never answers True. The
    switch is read from *config* when the caller holds the loaded config, else from
    the cached load (blocking; such callers run it off the loop).
    """
    from kiro_crew.members import conducting_worker_session

    return is_own_worker_execution(execution) and conducting_worker_session(session_key, config)


def cron_worker_execution(execution: Any, config: Any = None) -> Any:
    """The worker execution a crewmate's scheduled agent turn runs, else ``None``.

    A crewmate's ``member`` cron capture runs on its worker, member, store, mode
    and app kept. A crewmate whose own file is gone runs on the worker too
    (:func:`_claimed_crewmate_file`), so the worker's own refusal
    (:func:`resolve_worker_spec`) stops it rather than the conductor running it.
    A user-level spec of the crewmate's name answers that name, and its chats run
    on it (:func:`member_chat_agent`), so its turn keeps the member route there.
    ``None`` for any other record.
    Blocking config read.
    """
    from kiro_crew.config import loader

    member_id = getattr(execution, "member_id", None)
    if execution is None or getattr(execution, "selection_kind", "") != "member" or not member_id:
        return None
    if not mate_file_for_member(member_id, config=config):
        claimed = _claimed_crewmate_file(member_id, config)
        # Only a user-level spec that parses and declares the name answers it, as
        # for chats: a same-stem file naming another agent, or one that does not
        # parse, leaves the name mate-owned or undeclared, so the worker refuses.
        if not claimed or (
            not is_mate_owned_agent(claimed) and claimed in loader._MATERIALIZED_AGENTS
        ):
            return None
    # The hand-off's own spelling (``session_create``): a template selection on
    # the worker under its own name, the member id kept.
    return execution.with_template(MATE_WORKER_AGENT, MATE_WORKER_AGENT)


def spawn_worker_execution(execution: Any) -> Any:
    """The worker execution a sub-agent selected as a crewmate runs, else ``None``.

    A ``spawn_run(crew=...)`` (or ``target_member``) with no ``agent`` resolves
    the crewmate to a ``member`` selection on the agent its chat runs on. For a
    crewmate that owns its file that is the conductor, which hands work off
    rather than doing it. The run is work, so it runs on that crewmate's worker
    instead, member, store, mode and app kept: the record shape a hand-off and a
    scheduled turn give the worker (:func:`cron_worker_execution`). Answered
    from the record alone, so it reads no file and is safe on the event loop.
    ``None`` for any other record.
    """
    if (
        execution is None
        or getattr(execution, "selection_kind", "") != "member"
        or not getattr(execution, "member_id", None)
        or getattr(execution, "template_id", "") != MATE_CONDUCTOR_AGENT
    ):
        return None
    return execution.with_template(MATE_WORKER_AGENT, MATE_WORKER_AGENT)


def names_own_worker(agent: str, execution: Any) -> bool:
    """Whether a spawn naming *agent* from *execution* names the caller's own worker.

    True when *agent* is :data:`MATE_WORKER_AGENT` and the spawn that omits it runs
    on that caller's own worker: from the worker itself, or from its crewmate's
    conductor chat, which an omitted spawn moves onto the worker
    (:func:`spawn_worker_execution`). Answered from the record alone, so the
    admission gate and ``/api/spawn`` reach the same answer for one parent.
    """
    return agent == MATE_WORKER_AGENT and is_own_worker_execution(
        spawn_worker_execution(execution) or execution
    )


def spawn_policy_agent(agent: str, execution: Any, crew: str = "") -> str:
    """The agent name a spawn's agent scope judges at admission.

    The spawn's own *agent* when it names one. A spawn with no name that runs on
    the caller's own worker is judged by :data:`MATE_WORKER_AGENT`, the name its
    turn is judged by before it starts, so a policy that leaves the worker out
    refuses that spawn at admission, whether the worker was named or omitted. A
    spawn that selects a *crew* keeps its own name: its turn is judged by the
    crew's name, not the worker's.
    """
    if agent or crew or not is_own_worker_execution(execution):
        return agent
    return MATE_WORKER_AGENT


def note_worker_session(session_key: str, execution: Any) -> bool:
    """Publish *session_key* as a crewmate's worker when its record says so.

    What makes the backend selection (``members.select_provider_backend``) route
    the worker to its crewmate's backend: the selection is an in-memory test, and
    this is the one writer, called wherever the record is read before a session
    is allocated and when an agent switch records a new selection. Returns whether
    the key is a worker. Any other record (a session switched onto another
    template) drops the key, so the session leaves the crewmate's backend with its
    worker template.
    """
    from kiro_crew.members import forget_crewmate_worker_session, note_crewmate_worker_session

    if not is_own_worker_execution(execution):
        forget_crewmate_worker_session(session_key)
        return False
    note_crewmate_worker_session(session_key, str(execution.member_id))
    return True


def worker_session_spec(
    literal_base: dict[str, Any],
    session_key: str,
    *,
    refuse_tool_limits: bool = False,
    refuse_spec_policy: bool = False,
    mcp_tool_limits_carried: bool = False,
    native_tool_limits_carried: bool = False,
    mounted: bool | None = None,
    channel: bool = True,  # False: the caller applies the bot messaging channel rewrite
) -> dict[str, Any]:
    """The spec a crewmate's worker session on *session_key* runs: base plus its kit.

    The harness-neutral seam; *literal_base* has its prompt literal. The crewmate
    comes from the session's own execution record, never a supplied name; a session
    with no record or no member is refused (:class:`WorkerKitUnreadable`). KAS's
    projection reads it, and so does the session MCP projection the member-capable
    mirrored hosts read (``acp.session_mcp.session_mcp_projection``, keyed by the
    session). Blocking.

    *mounted* is what a caller that builds the spec for one session start knows of
    that start: whether it takes the session-control mount (KAS's projection, the
    session MCP projection the client and the runtime compose, and the context block
    from the live session). The conducting kit then follows the mount, so a start that
    mounted nothing carries no conductor verbs, and one that did is not judged again
    against the switch. ``None``, every other reader's call, reads the switch as the
    mount did.
    """
    from kiro_crew.execution_context import read_session_execution

    member_id: str | None = None
    # Every reader of the worker's spec (skill scope, spec hooks, KAS, the MCP
    # projection) comes through here, so one mapping keeps them on one record.
    session_key = _worker_scope_key(session_key)
    # A side or thread turn reads its parent chat's record for the Bot; the turn's
    # own key still decides below whether it conducts, so it never does.
    record_key = (session_key and _side_turn_parent_key(session_key)) or session_key
    try:
        execution = read_session_execution(record_key) if record_key else None
    except Exception as exc:  # noqa: BLE001 - any unreadable record refuses
        logger.warning(
            "worker session %s: execution record unreadable; refusing the worker",
            session_key,
            exc_info=True,
        )
        raise WorkerKitUnreadable(
            f"worker session {session_key}: its execution record cannot be read, so "
            f"its Bot (and that Bot's limits) is unknown"
        ) from exc
    if execution is not None:
        member_id = execution.member_id
    if not member_id:
        raise WorkerKitUnreadable(
            f"worker session {session_key}: it names no Bot, so whose limits apply is unknown"
        )
    # A worker the Bot's thread opened conducts while the Bot's switch is on
    # (``members.conducting_worker_session``, read here at every projection), or,
    # for a caller that knows this start's mount, when that start mounted session
    # control for it (``mate_worker_conducts.holds_conducting_kit`` reads the same
    # two facts). Handed down only when it holds, so every other worker's
    # projection is the call, and the spec, it was before.
    from kiro_crew.members import is_member_app_turn_key

    # An app's turn for the Bot never conducts and holds no tool that starts other
    # work, on a host that can hold those tools off (``mate_worker_app_turns``).
    app_turn = is_member_app_turn_key(session_key)
    if app_turn:
        from kiro_crew.mate_worker_app_turns import refuse_uncarried

        refuse_uncarried(
            refuse_tool_limits=refuse_tool_limits, mcp_tool_limits_carried=mcp_tool_limits_carried
        )
        conducts = False
    elif mounted is None:
        conducts = is_conducting_worker_execution(session_key, execution)
    else:
        from kiro_crew.members import is_thread_born_crewmate_worker

        conducts = (
            mounted
            and is_own_worker_execution(execution)
            and is_thread_born_crewmate_worker(session_key)
        )
    kit: dict[str, bool] = {"conducting": True} if conducts else {}
    if app_turn:
        kit["app_turn"] = True
    if refuse_tool_limits or refuse_spec_policy:
        spec = resolve_worker_spec(
            literal_base,
            member_id,
            refuse_tool_limits=refuse_tool_limits,
            refuse_spec_policy=refuse_spec_policy,
            mcp_tool_limits_carried=mcp_tool_limits_carried,
            native_tool_limits_carried=native_tool_limits_carried,
            **kit,
        )
    else:
        spec = resolve_worker_spec(literal_base, member_id, **kit)
    from kiro_crew.channel_host.bot_messaging_session import channel_session_spec  # bot messaging

    return channel_session_spec(spec, session_key) if channel else spec


def crewmate_worker_backend(config: KiroCrewConfig, crewmate: str | None = None) -> str:
    """The backend a crewmate's worker runs on: its crewmate's, through the one gate.

    *crewmate* is the crewmate's ``config.agents`` key. Its own harness pin
    (``agents.<name>.acp_backend``) wins and fails closed through the pre-gate
    check (H17), raising
    :class:`~kiro_crew.crewmate_harness.CrewmateHarnessUnavailable` as
    ``crewmate_harness.crewmate_backend_pin`` does for the worker's own session
    before ``members.select_provider_backend`` runs.
    Without a pin it is ``agent.member_acp_backend`` as the loader reads it (a stored
    ``kiro`` already reads as KAS; with none stored, the harness
    ``config.loader_builders._read_backend_choice`` lands an inherited Bot on) crossed
    through ``resolve_selected_backend``, the same gate the member route applies.

    *config* is the whole loaded config, never its ``agent`` section: the pin
    lives in ``config.agents``, so a section passed here raises instead of
    silently reading as no pin and no member route.
    """
    from kiro_crew.acp_backends import resolve_selected_backend
    from kiro_crew.crewmate_harness import pinned_backend

    if not hasattr(config, "agent"):
        raise TypeError("crewmate_worker_backend takes the whole config, not its agent section")
    return pinned_backend(
        config,
        crewmate,
        resolve_selected_backend(getattr(config.agent, "member_acp_backend", "")),
    )


def subagent_start_backend(config: KiroCrewConfig, execution: Any, backend: str | None) -> str:
    """The backend a sub-agent run admitted under *execution* starts on.

    *backend* is the run's own (named or inherited at admission), ``None`` for
    none. The allocation gate's answer, read ahead of allocation: a run's own
    backend wins (``backend_override``); a crewmate's worker runs on its
    crewmate's (:func:`crewmate_worker_backend`); every other run starts on
    ``agent.acp_backend``. *execution* is taken as the run will hold it, so a
    conductor selection becomes its worker first (:func:`spawn_worker_execution`).
    Raises :class:`~kiro_crew.crewmate_harness.CrewmateHarnessUnavailable` for a
    crewmate pin that cannot start. Blocking config read.
    """
    from kiro_crew.acp_backends import resolve_selected_backend
    from kiro_crew.crewmate_harness import crew_for_member_id

    if backend is not None:
        return resolve_selected_backend(backend)
    execution = spawn_worker_execution(execution) or execution
    if is_own_worker_execution(execution):
        crew = crew_for_member_id(config, str(execution.member_id or ""))
        return crewmate_worker_backend(config, crew)
    return str(config.agent.acp_backend)


def worker_kit_backend_refusal(
    backend: str,
    config: KiroCrewConfig | None = None,
    crewmate: str | None = None,
    *,
    requested: bool = False,
) -> str | None:
    """Why a crewmate's worker cannot run on *backend*, or ``None`` when it can.

    Only ``ACP_BACKENDS_MATE_WORKER_KIT`` carry the per-session spec (H6). The
    remedy follows how *backend* was chosen, so it names a fix that applies:
    *requested* when the spawn named it (``spawn_run(backend=...)``); else
    *crewmate*'s own harness pin, read from *config*, which outranks
    ``agent.member_acp_backend`` (:func:`crewmate_worker_backend`); else the
    harness the Bot inherits (:func:`inherited_harness_remedy`). It offers only
    kit backends selectable now, and when this host cannot serve KAS it says why
    and names the fixes that bring KAS back.
    """
    from kiro_crew.agent_sdk import backends as _backends
    from kiro_crew.crewmate_harness import crewmate_pin_for, worker_harnesses

    if backend in _backends.ACP_BACKENDS_MATE_WORKER_KIT:
        return None
    where = "the backend its spawn named" if requested else "its Bot's backend"
    refusal = (
        f"a Bot's worker runs on {where} ({_backends.backend_to_stored(backend)}), which "
        "cannot carry the worker's own tools, servers and switched-off tools for one "
        "session; "
    )
    if config is not None and not requested:
        pin = crewmate_pin_for(config, crewmate)
        if pin is not None:
            return refusal + _pinned_worker_remedy(config, pin, backend)
    kit = sorted(
        _backends.backend_to_stored(b)
        for b in _backends.ACP_BACKENDS_MATE_WORKER_KIT & _backends.selectable_backends()
    )
    if not kit:
        refusal += "no backend this gateway can select carries it"
    elif requested:
        refusal += f"spawn it on one that does: {', '.join(kit)}"
    else:
        refusal += inherited_harness_remedy(config, worker_harnesses(config))
    kas_reason = _backends.host_unservable_reason(_backends.ACP_BACKEND_KAS)
    if kas_reason:
        refusal += f". KAS cannot run on this host because {kas_reason}"
    return refusal


def inherited_harness_remedy(config: KiroCrewConfig | None, harnesses: list[str]) -> str:
    """The fix for a session refused on the harness a Bot with no pin inherits.

    Pinning the Bot to one of *harnesses* (stored spelling) always applies: the pin
    outranks the member route. Settings -> Agent Harness applies unless a stored
    ``agent.member_acp_backend`` wins over it; then removing that does.
    """
    from kiro_crew.crewmate_harness import SOURCE_LEGACY, harness_label, inherited_harness_source

    fixes = []
    if harnesses:
        able = ", ".join(harness_label(h) for h in harnesses)
        fixes.append(f"in this bot's settings pick a harness that can ({able})")
    if config is not None and inherited_harness_source(config).source == SOURCE_LEGACY:
        fixes.append(
            "remove the stored agent.member_acp_backend to follow Settings → Agent Harness"
        )
    else:
        fixes.append("change Settings → Agent Harness")
    return " or ".join(fixes)


def _pinned_worker_remedy(config: KiroCrewConfig, pin: CrewBackendPin, backend: str) -> str:
    """The fix for a worker its Bot's harness pin *pin* put on *backend*.

    Clearing the pin helps only when the member route would carry the worker. A
    ``kiro`` pin resolves to KAS once kiro-cli is
    confirmed to offer engine v3 (``CrewBackendPin.resolve``), so on the v2 launch
    a kiro-cli update is a fix too, unless policy denies KAS.
    """
    from kiro_crew.agent_sdk import backends as _backends
    from kiro_crew.crewmate_harness import pin_remedy, worker_harnesses

    member_route = _backends.resolve_selected_backend(
        getattr(config.agent, "member_acp_backend", "")
    )
    remedy = pin_remedy(
        pin,
        worker_harnesses(config),
        clearing_helps=member_route in _backends.ACP_BACKENDS_MATE_WORKER_KIT,
    )
    kas = _backends.ACP_BACKEND_KAS
    kas_not_denied = kas in _backends.selectable_backends() or _backends.host_unservable_reason(kas)
    if (
        backend == _backends.ACP_BACKEND_KIRO
        and _backends.backend_from_stored(pin.stored) == _backends.ACP_BACKEND_KIRO
        and kas_not_denied
    ):
        remedy += (
            ". A Kiro CLI pin runs on Kiro Agent only once kiro-cli offers engine v3: "
            "run `kiro-cli update`, then restart Kiro Crew"
        )
    return remedy


def crewmate_tool_limited_servers(
    member_id: str,
    *,
    mcp_tool_limits_carried: bool = False,
    native_tool_limits_carried: bool = False,
) -> tuple[str, ...]:
    """What crewmate *member_id*'s own file narrows for its worker, sorted.

    The member rule on the file (``tool_limited_servers``: an entry's
    ``disabledTools``), plus every entry of its own ``excludedTools`` (as a copied
    kit keeps them): the server an ``@server`` / ``@server/tool`` names, or the
    native tool itself. The worker spec carries all of them as ``excludedTools``
    (:func:`worker_additions`), which only ``ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS``
    honour. A server the file mutes whole is not counted. With
    *mcp_tool_limits_carried*, only what :func:`uncarried_tool_limits_of` names, read
    with *native_tool_limits_carried*. Blocking.
    """
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.config import paths as paths_mod

    name = mate_file_for_member(member_id) if member_id else ""
    if not name:
        return ()
    try:
        spec = agent_specs.load_agent_spec(paths_mod.mate_agents_dir(), name)
    except agent_specs.AgentSpecUnreadable:
        return ()
    if mcp_tool_limits_carried:
        return uncarried_tool_limits_of(spec, native_tool_limits_carried=native_tool_limits_carried)
    return tool_limits_of(spec)


def kas_only_worker_fields(member_id: str, backend: str) -> tuple[str, ...]:
    """What Crew bot *member_id*'s own file sets that *backend* cannot carry for its worker.

    The fields :func:`resolve_worker_spec` refuses on *backend*: ``tool limits``
    (:func:`tool_limits_of`, outside ``ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS``) and
    each of ``hooks``, ``permissions`` and ``toolsSettings`` the file sets
    (``mate_spec_policy.policy_of``) where ``applies_spec_policy`` is false. One
    read of the file. Blocking.
    """
    return kas_only_worker_detail(member_id, backend)[0]


#: ``(group, name)``: one entry of a Bot's file a harness cannot carry, as the
#: person would change it (``("turned off", "github/create_issue")``,
#: ``("hooks", "preToolUse")``). *name* is the file's own text: untrusted.
KasOnlyItem = tuple[str, str]


def kas_only_worker_detail(
    member_id: str, backend: str
) -> tuple[tuple[str, ...], tuple[KasOnlyItem, ...]]:
    """:func:`kas_only_worker_fields` and the exact entries behind them, from one read.

    The entries are each switched-off tool (``turned off``) and ``excludedTools``
    entry the tool-limit rule counts, then each hook event, ``permissions`` key and
    ``toolsSettings`` tool, so the bell can say which to change. Blocking.
    """
    from kiro_crew.acp_backends import ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.config import paths as paths_mod
    from kiro_crew.mate_spec_policy import applies_spec_policy, policy_of

    name = mate_file_for_member(member_id) if member_id else ""
    if not name:
        return (), ()
    try:
        spec = agent_specs.load_agent_spec(paths_mod.mate_agents_dir(), name)
    except agent_specs.AgentSpecUnreadable:
        return (), ()
    fields: list[str] = []
    items: list[KasOnlyItem] = []
    from kiro_crew.acp_backends import (
        ACP_BACKEND_CLAUDE,
        ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS,
        ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS,
    )

    # The same rule ``resolve_worker_spec`` refuses on: a host that carries MCP
    # tool limits as denies is judged only on what no deny can carry.
    if backend in ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS:
        uncarried: tuple[str, ...] = ()
    elif backend in ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS:
        native = backend in ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS
        if native and backend == ACP_BACKEND_CLAUDE:
            # Below the session-options floor the start stops such a worker, so
            # the Bot keeps its KAS fallback there.
            from kiro_crew.agent_sdk.drivers.acp import claude_adapter_honours_session_options

            native = claude_adapter_honours_session_options()
        uncarried = uncarried_tool_limits_of(spec, native_tool_limits_carried=native)
        keep = set(uncarried)
        items.extend(
            (group, label) for group, label, key in _tool_limit_entries(spec) if key in keep
        )
    else:
        uncarried = tool_limits_of(spec)
        items.extend((group, label) for group, label, _key in _tool_limit_entries(spec))
    if uncarried:
        fields.append("tool limits")
    if not applies_spec_policy(backend):
        policy = policy_of(spec)
        fields.extend(sorted(policy))
        for field in sorted(policy):
            value = policy[field]
            names = (
                sorted(k for k in value if isinstance(k, str)) if isinstance(value, dict) else []
            )
            if names:
                items.extend((field, n) for n in names)
            else:
                items.append((field, field))
    return tuple(fields), tuple(items)


def _tool_limit_entries(spec: dict[str, Any]) -> list[tuple[str, str, str]]:
    """``(group, label, key)`` per tool limit in *spec*, in file order.

    *key* is the spelling :func:`uncarried_tool_limits_of` returns, so a caller can
    keep only the uncarried ones. A server the file mutes whole is skipped, as there.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    servers = _servers(spec.get("mcpServers"))
    out: list[tuple[str, str, str]] = []
    for name, entry in servers.items():
        disabled = entry.get("disabledTools")
        if not disabled or mcp_entry_is_muted(entry):
            continue
        if _unreadable_tool_names(disabled):
            out.append(("turned off", name, name))
            continue
        for tool in _strings(disabled):
            if tool.strip():
                out.append(("turned off", f"{name}/{tool.strip()}", f"@{name}/{tool}".strip()))
    for ref in _strings(spec.get("excludedTools")):
        ref = ref.strip()
        server = _server_of(ref)
        if ref and not (server and server in servers and mcp_entry_is_muted(servers[server])):
            out.append(("excludedTools", ref, ref))
    return out


def tool_limits_of(spec: dict[str, Any]) -> tuple[str, ...]:
    """What crewmate file *spec* narrows for its worker (see
    :func:`crewmate_tool_limited_servers`), from this one parse."""
    from kiro_crew.agent_capabilities import tool_limited_servers
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    limited = set(tool_limited_servers(spec))
    servers = _servers(spec.get("mcpServers"))
    for ref in _strings(spec.get("excludedTools")):
        server = _server_of(ref)
        if not server:
            # A native tool: the mirrored hosts project no exclusion for it either.
            if ref.strip():
                limited.add(ref.strip())
        elif not (server in servers and mcp_entry_is_muted(servers[server])):
            limited.add(server)
    return tuple(sorted(limited))


#: Characters that make an ``excludedTools`` entry a pattern rather than one name.
_GLOB_CHARS = frozenset("*?[")

#: The server kiro-cli reads ``@builtin`` / ``@builtin/<tool>`` as: its own native
#: tools (``kas_permissions._BUILTIN_PREFIX``), which no MCP deny names.
_BUILTIN_SERVER = "builtin"


def _unreadable_tool_names(value: Any) -> bool:
    """Whether a set ``disabledTools`` *value* is not a list of non-blank tool names."""
    if not value:
        return False
    return not isinstance(value, list) or not all(
        isinstance(tool, str) and tool.strip() for tool in value
    )


def uncarried_tool_limits_of(
    spec: dict[str, Any], *, native_tool_limits_carried: bool = False
) -> tuple[str, ...]:
    """The ``excludedTools`` entries of crewmate file *spec* no MCP deny can carry.

    A host in ``ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS`` carries a switched-off
    MCP tool (``disabledTools``, ``@server/tool``) and a whole excluded server
    (``@server``) as a deny naming that tool or server. What is left is a native
    tool (``shell``, ``fs_write``, or ``@builtin`` and ``@builtin/<tool>``, which
    kiro-cli reads as its native tools) and any entry, ``disabledTools`` included, with a
    wildcard or no tool after its ``/``, which names no one tool such a deny could
    spell, so the worker is refused rather than run wider. A ``disabledTools`` that
    is set but is not a list of tool names names that server, since no deny can be
    read from it. A server the file mutes whole is not counted, as in
    :func:`tool_limits_of`. With *native_tool_limits_carried* (a host in
    ``ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS``), a native tool the worker's
    ``tools`` list can withhold (``claude_worker_tools.excluded_builtin_rows``) is
    carried too.
    """
    from kiro_crew.agent_sdk.claude_worker_tools import excluded_builtin_rows
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    servers = _servers(spec.get("mcpServers"))
    refs = [*_strings(spec.get("excludedTools")), *disabled_tool_refs(servers)]
    uncarried: set[str] = {
        name
        for name, entry in servers.items()
        if _unreadable_tool_names(entry.get("disabledTools")) and not mcp_entry_is_muted(entry)
    }
    for ref in refs:
        ref = ref.strip()
        server = _server_of(ref)
        if server and server in servers and mcp_entry_is_muted(servers[server]):
            continue
        native = not server or server.strip() == _BUILTIN_SERVER
        if native and native_tool_limits_carried and excluded_builtin_rows(ref):
            continue
        if ref and (native or ref.endswith("/") or _GLOB_CHARS & set(ref)):
            uncarried.add(ref)
    return tuple(sorted(uncarried))


def worker_prompt_in_context_block(session_key: str) -> bool:
    """Whether worker *session_key* gets its prompt only from the context block.

    Answered by the session's own live provider, recorded at allocation
    (``mate_worker_prompt_in_context``, membership of its backend in
    ``ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT``), never by the config, which
    can name another backend while this session runs.
    """
    from kiro_crew.members import crewmate_worker_prompt_in_context

    return crewmate_worker_prompt_in_context(session_key)


def member_worker_spec(member: str) -> dict[str, Any]:
    """The spec a worker session of *member* would run on. Blocking."""
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.config import paths as paths_mod

    try:
        # Generated into the crewmate folder (``agent_files.MATE_SERVICE_AGENT_FILENAMES``).
        base = agent_specs.load_agent_spec(paths_mod.mate_agents_dir(), MATE_WORKER_AGENT)
    except agent_specs.AgentSpecUnreadable:
        logger.warning("the worker spec is unreadable; reading an empty worker")
        base = {"name": MATE_WORKER_AGENT, "tools": [], "mcpServers": {}}
    # Read for its tools and skills, never the prompt.
    base = {**base, "prompt": ""}
    return resolve_worker_spec(base, _roster_member_id(member))


def _roster_member_id(member: str) -> str:
    """The persisted ``member_id`` of the crewmate named *member* (its roster key).

    The worker merge reads the crewmate's file by member id, and a crewmate's
    name and id differ (``Briar`` / ``briar``). A name the roster does not hold
    is passed on as it is. Blocking.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        record = KiroCrewConfig.load().agents.get(member)
    except Exception:  # noqa: BLE001 - an unreadable config resolves nothing
        return member
    member_id = getattr(record, "member_id", "") if record is not None else ""
    return member_id if isinstance(member_id, str) and member_id else member
