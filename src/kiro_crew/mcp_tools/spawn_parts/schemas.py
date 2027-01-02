"""The spawn tools' advertisement half, and the agent roster their descriptions name.

:func:`schemas` builds the descriptors ``tools/list`` answers from for the spawn domain,
reading the live sub-agent cap for a description. :func:`_agent_roster_hint` is the short
roster ``spawn_run``'s description ends with, and :func:`_parent_allowlist_filter` narrows a
roster to the agents the calling parent may spawn, for the hint and for ``spawn_list``.
The handlers that run these tools are the other half:
``kiro_crew.mcp_tools.spawn.HANDLERS`` maps each name advertised here to one of them.

This module is an owner of :mod:`kiro_crew.mcp_tools.spawn`, which serves every name here
and stays the import path and the patch seam: a patch through it reaches this module too
(:mod:`kiro_crew._facade_mirror`). It never imports the facade.

A stdio server builds these descriptors before it has loaded its tool handlers, so nothing
here imports ``kiro_crew.mcp_core``, ``kiro_crew.subagent`` or the facade, the modules that
load them. A name one of those binds is read with ``catalog.loaded_binding``: from that
module once it is loaded, where a test patches it, and until then from the module that
defines it (the sub-agent readers: :mod:`kiro_crew.subagent_standalone`).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any

from kiro_crew import resource_status as host_status
from kiro_crew import subagent_standalone
from kiro_crew.agent_discovery import (
    SCOPE_GLOBAL,
    _kiro_agents_dir,
    is_internal_agent_spec,
    list_agents,
    parsed_agent_specs,
    spec_is_toolless,
)
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.execution_context import read_session_execution
from kiro_crew.mcp_core_parts.identity import _resolve_session_key
from kiro_crew.mcp_listing_relay import built_for_a_tool_server
from kiro_crew.mcp_tools.catalog import loaded_binding
from kiro_crew.spawn_label import SPAWN_LABEL_MAX_CHARS
from kiro_crew.validation import (
    MAX_LONG_STRING,
    SPAWN_STATUS_LIMIT_MAX,
    SPAWN_STATUS_OFFSET_MAX,
)

# Roster carried in the spawn_run description. Kept small on purpose:
# a tool description is always-on context in every session, so this buys
# self-correction for a few dozen characters, not a full agent listing.
_MAX_ROSTER_NAMES = 8

# The bound the validator holds every brief field to (``core_agent_schemas``), named
# as learn_add names its own: the model cannot measure its text, so it is told the
# bound before it writes, not by a refusal.
_BRIEF_LIMIT = f" HARD LIMIT: {MAX_LONG_STRING} characters; put a longer brief in a file."

#: The same property on both tools that take several sub-agents in one call.
_SHARED_BRIEF_PROP: dict[str, Any] = {
    "type": "string",
    "maxLength": MAX_LONG_STRING,
    "description": (
        "What every sub-agent must know (goal, rules, paths), added to its own text "
        "within that text's limit."
    ),
}

#: The import path and patch surface of the identity resolver and the agent scan. Importing
#: it loads every tool handler, so the two names are read from it only once it is loaded.
_CORE = "kiro_crew.mcp_core"

#: This family's facade, which binds the sub-agent readers as ``kiro_crew.subagent`` holds
#: them and is where a test patches them. It loads with the handlers, like ``_CORE``.
_SPAWN = "kiro_crew.mcp_tools.spawn"


def _subagent_reader(name: str) -> Any:
    """The sub-agent reader *name*: the facade's binding once the handlers are loaded,
    and until then the one that works without them (``kiro_crew.subagent_standalone``)."""
    return loaded_binding(_SPAWN, name, getattr(subagent_standalone, name))


def _parent_template_for_roster() -> str:
    """The kiro agent template THIS tool server's session runs as, or ``""``.

    Advisory input to the roster only: the session key comes from the ordinary
    resolver (token, env, PID map), and its execution record names the template.
    A pool process that has not been rekeyed yet, a caller with no session, or a
    record this process cannot read all answer ``""`` -- and an empty answer means
    "filter nothing", the roster's pre-existing shape. The gateway's gate does its
    own resolution and is the decision; this only stops the description from
    advertising names that gate would refuse.
    """
    try:
        session_key = loaded_binding(_CORE, "_resolve_session_key", _resolve_session_key)()
        if not session_key:
            return ""
        execution = read_session_execution(session_key)
    except Exception:
        return ""
    return execution.template_id if execution is not None else ""


def _parent_allowlist_filter(names: Iterable[str]) -> tuple[list[str], bool]:
    """Keep the *names* the parent agent's spec allows spawning.

    Returns ``(kept, restricted)``: ``restricted`` is True only when the parent's
    spec DECLARES ``toolsSettings.subagent.availableAgents``; an omitted key, an
    unresolvable parent, or a spec the gate will refuse as unreadable (``None``
    from the resolver -- the gate's own denial names that, and this roster is
    advisory) keeps every name and reports False, so the roster a session without
    a declaration sees is the one it always saw. Bare-name aliasing is not
    applied here: this process has no verified app identity, and the roster
    lists installed names as the gate will see them.
    """
    allowlists = _subagent_reader("parent_spawn_allowlists")(_parent_template_for_roster())
    if not allowlists:
        return list(names), False
    matches = _subagent_reader("agent_matches_allowlist")
    return [n for n in names if all(matches(n, al) for al in allowlists)], True


#: The mark a roster puts after an agent whose spec mounts no tool at all.
_TOOLLESS_MARK = " (no tools)"


def _toolless_agent_names(rows: Iterable[Any]) -> set[str]:
    """The names of the user-level *rows* whose spec mounts nothing (``spec_is_toolless``).

    The spec judged is the one a spawn of that name runs: the declared-name resolver
    with ``agent.spec_pins`` applied (``declared_spec_claim``), not the file a roster
    row kept, which may be another claimant's. The user-level specs come from the
    hardened ``parsed_agent_specs`` snapshot, revalidated by the folder signature
    ``list_agents`` uses, so a build while no spec changed opens no spec file. A row
    with no file name, a name the resolver refuses (an ambiguous or broken pin), or a
    spec that cannot be read, is not tool-less (no mark is the safe answer). A name no
    file declares falls back to the row's own file. A row of another scope is not
    judged and stays unmarked: the rosters list the user-level folder only, and the
    resolver judges only specs in that folder. Blocking: the caller holds the roster's
    own ``try``.
    """
    from kiro_crew.agent_discovery import (
        AgentSpecPinError,
        AmbiguousAgentSpecError,
        declared_spec_claim,
    )

    agents_dir = _kiro_agents_dir()
    parsed: list[tuple[dict[str, Any], Any]] | None = None
    by_file: dict[str, Any] = {}
    names: set[str] = set()
    for row in rows:
        name, filename = getattr(row, "name", ""), getattr(row, "filename", "")
        if not (isinstance(name, str) and name and isinstance(filename, str) and filename):
            continue
        if getattr(row, "scope", SCOPE_GLOBAL) != SCOPE_GLOBAL:
            continue
        if parsed is None:
            parsed = parsed_agent_specs(agents_dir, operation="spawn_roster", source="subagent")
            by_file = {path.name: spec for spec, path in parsed}
        try:
            claim = declared_spec_claim(
                agents_dir,
                name,
                operation="spawn_roster",
                source="subagent",
                parsed_rows=parsed,
            )
        except (AgentSpecPinError, AmbiguousAgentSpecError):
            continue
        spec = claim.spec if claim is not None else by_file.get(filename)
        if spec_is_toolless(spec):
            names.add(name)
    return names


def _roster_with_tools_first(
    names: list[str],
    toolless: Collection[str],
    *,
    limit: int | None,
    exclude: Iterable[str] | None = None,
) -> tuple[list[str], int]:
    """*names* rendered as a roster: agents with tools first, *toolless* ones marked last.

    A tool-less agent (:func:`_toolless_agent_names`) can only answer in text, and a bare
    name in front of a model reads like any other child, so a file job sent to one was
    lost. Each part keeps the caller's order and goes through ``visible_agent_names``
    (grammar, redaction, bound), the tool-less part taking what the bound leaves, so a cap
    cuts tool-less names first. Returns ``(shown, withheld)``.
    """
    visible = _subagent_reader("visible_agent_names")
    kwargs: dict[str, Any] = {} if exclude is None else {"exclude": exclude}
    with_tools, withheld = visible([n for n in names if n not in toolless], limit=limit, **kwargs)
    if not toolless:
        return with_tools, withheld
    room = None if limit is None else max(limit - len(with_tools), 0)
    marked, withheld_marked = visible([n for n in names if n in toolless], limit=room, **kwargs)
    return [*with_tools, *(n + _TOOLLESS_MARK for n in marked)], withheld + withheld_marked


def _agent_roster_hint() -> str:
    """Valid agent names, for the end of ``spawn_run``'s description.

    The roster is otherwise reachable only through ``spawn_list``'s OUTPUT, so a
    caller that goes straight to ``spawn_run`` never sees it and invents
    plausible-sounding names instead. It is in the tool's description, not in the
    ``agent`` parameter's: Codex shows no field text of a tool this size.

    ADVISORY only, and deliberately never a gate: this process scans the
    user-level agents directory, while the gateway ALSO accepts a project-scope
    agent it cannot see from here. An incomplete roster is harmless as a hint --
    the gateway still owns the accept/refuse decision -- but refusing a name on
    this reading would reject an agent kiro-cli can load.

    Every name is matched against ``_AGENT_NAME_RE`` before it is rendered, then
    redacted, then the list is bounded -- all of it in
    ``subagent.visible_agent_names``, shared with the refusal roster and
    ``spawn_list`` so the filter cannot drift between them. The grammar is what
    makes this safe to put in front of a model: an agent spec's ``name`` field is
    taken verbatim by discovery with no validation, so a spec can declare a
    newline plus instruction-shaped text -- pure ASCII, and an isascii check would
    pass it straight into every session's tool list. The same grammar already
    gates the ``agent`` parameter in ``SPAWN_RUN_SCHEMA``, so a name that fails it
    is one no caller could pass here anyway.
    """
    try:
        # Sorted by DECLARED name, before redaction, so the order matches the
        # refusal roster's and a credential-shaped name is rewritten in place
        # rather than re-sorted into a different slot. Names the parent agent's
        # spec forbids spawning are dropped FIRST: advertising them would send
        # the model straight into the gate's refusal. So are Kiro Crew's own
        # generated specs (``is_internal_agent_spec``), which the gate refuses.
        rows = [
            a
            for a in loaded_binding(_CORE, "list_agents", list_agents)()
            if a.name and not is_internal_agent_spec(a)
        ]
        names, restricted = _parent_allowlist_filter(sorted(a.name for a in rows))
        shown, withheld = _roster_with_tools_first(
            names, _toolless_agent_names(rows), limit=_MAX_ROSTER_NAMES
        )
    except Exception:
        return ""  # never let a directory read break the tool advertisement
    if not shown:
        # A declared allowlist that admits no installed agent is still a fact the
        # caller needs: naming any agent will be refused, so say so rather than
        # advertising nothing and letting it guess.
        return (
            " This agent's availableAgents allows none of the "
            "installed agents, so every spawn is refused; ask the operator to widen the list."
            if restricted
            else ""
        )
    hint = f" Valid names right now: {', '.join(shown)}"
    if withheld:
        hint += f" (+{withheld} more)"
    if restricted:
        hint += " (restricted by this agent's availableAgents)"
    return hint + "."


def schemas(*, names_only: bool = False) -> list[dict[str, Any]]:
    """Descriptors for the spawn tools.

    ``names_only`` is set by the in-process discovery read (via
    ``mcp_tools.build_tool_names``), which keeps only tool NAMES and discards
    every description. Under it the three reads that exist solely to fill a
    description -- the live sub-agent cap, the agents-directory roster scan and
    the cwd roots -- are skipped, so a names-only caller never performs on-loop
    work for text it throws away. The returned names and their order are
    unchanged; only the descriptions that would have carried those values are
    left without them. This is why no read needs a ``get_running_loop`` guard of
    its own.
    """
    # Advertise the concurrent sub-agent cap so the model fans out with
    # confidence instead of self-limiting. The cap IN FORCE is preferred:
    # ``agent.max_subagents`` is a ceiling the adaptive controller may have cut
    # after admitted work kept failing, and a model sized to the ceiling queues
    # work it believes is running. The live figure comes from the in-process
    # registry only (``adaptive_exec_cap``, a dict read) -- this function runs
    # on the gateway's discovery cycle as well as in a tool server, and a
    # loopback request here would dial the gateway from inside the gateway. In
    # a tool server that registry is empty, so the configured ceiling is what
    # gets printed, LABELLED as a ceiling; ``resource_status`` is the tool that
    # pays for the API read and reports the live cap from any process.
    # resolve_max_subagents is the single source of truth for the ceiling
    # (agent.subagent_auto_max when agent.max_subagents is 0, else the explicit
    # pin; never 0) and the gateway's SubagentManager re-derives its ENFORCED
    # ceiling through the same function on every config reload. The count is a
    # high ceiling: free host memory bounds each start beneath it, which is what
    # the memory note says. A snapshot at tool-list time is fine: this is
    # advisory guidance, not an enforced limit, and SubagentManager
    # auto-queues any overflow regardless. That overflow rule is each tool's own
    # description's to state, unconditionally ("past the cap it queues"), so a list
    # whose config could not be read, which prints no cap, still says it.
    _queue_note = (
        "; each start also waits until host memory can hold it, so a wide batch "
        "may start in waves. Submit only useful, ready independent tasks; capacity "
        "is a ceiling, not a target. Keep dependent tasks for a later batch."
    )
    # A names-only caller discards every description, so none of the live cap,
    # the cwd roots or the roster scan below runs for it: the three values exist
    # only to fill text it throws away. This is the whole reason those reads need
    # no running-loop skip -- the names path never reaches them.
    _cap_hint = ""
    _agent_hint = ""
    _cwd_hint = ""
    if not names_only:
        # Both spawn ``cwd`` descriptions end with the roots the admission gate hands
        # ``validate_cwd``, so the model sees the rule before a refusal teaches it. An
        # unreadable config names the setting and no roots: the gate then refuses
        # every cwd too. A config that did not parse reads as no roots, the gate's
        # rule (``subagent_backend_guards.allowed_cwd_roots``), spelled here so a tool
        # server does not load that module for one line.
        try:
            from kiro_crew.config.unparsed import read_as_defaults

            _loaded = KiroCrewConfig.load()
            _roots = (
                []
                if read_as_defaults(_loaded)
                else list(_loaded.agent.subagent_cwd_allowed_roots or [])
            )
        except Exception:
            _cwd_hint = " Must be under an agent.subagent_cwd_allowed_roots entry."
        else:
            _cwd_hint = (
                f" Must be under agent.subagent_cwd_allowed_roots: [{', '.join(_roots)}]."
                if _roots
                else " Disabled: agent.subagent_cwd_allowed_roots is empty."
            )
        # A list the gateway builds for a tool server to relay reads as that server's
        # own, so it prints the ceiling sentence below, never the gateway's.
        _live_cap = 0 if built_for_a_tool_server() else host_status.adaptive_exec_cap()
        if _live_cap > 0:
            _cap_hint = (
                f" You can run up to {_live_cap} sub-agents concurrently right now (the "
                "cap in force, at most your configured max)" + _queue_note
            )
        else:
            try:
                _max_sub = _subagent_reader("resolve_max_subagents")(KiroCrewConfig.load())
            except Exception:
                _max_sub = 0
            _cap_hint = (
                f" Your configured sub-agent ceiling is {_max_sub}; the cap actually in "
                "force may be lower (resource_status reports it)" + _queue_note
                if _max_sub > 0
                else ""
            )
        # The valid agent names, read once, so a caller that never called spawn_list
        # still sees them. They ride once, at the end of spawn_run's description:
        # every agent-taking field points there (and at spawn_list) instead of
        # repeating the roster in a second always-on copy.
        _agent_hint = _agent_roster_hint()
    # Context-scope switches, shared by spawn_run and spawn_sub_agents so the
    # rule cannot drift between them. The model reads these descriptions at
    # call time, which is why the rule lives here and not only in the prompt.
    # A parameter states its own semantics only; a cost the whole call shares (the
    # dedicated process) is stated once, in the tool description.
    _context_group_props = {
        "include_memory": {
            "type": "boolean",
            "description": (
                "Unset follows agent.subagent_memory (on by default). False when your "
                "task text fully specifies the work (put any fact the child needs from "
                "your memory in it); true for open-ended work on the user's own history."
            ),
        },
        "include_lessons": {
            "type": "boolean",
            "description": (
                "Default true. False ONLY when the sub-agent purely reads and reports "
                "(search, summarize, analyze, review). Keep true whenever it writes "
                "code, edits files, runs git or pushes: without the user's learned "
                "corrections it repeats mistakes the user already corrected."
            ),
        },
        "include_project": {
            "type": "boolean",
            "description": (
                "Default true. False for work outside the active project tree: web "
                "research, another repo, pure reasoning."
            ),
        },
    }
    # Shared by spawn_run and spawn_sub_agents so the rule cannot drift between
    # them, like the context-scope switches above.
    _SILENT_DESC = (
        "Default false. Set true when YOU collect the results (spawn_status, a "
        "blocking wait): drops the per-completion notifications (the dashboard bell; "
        "under a cron, its channel post), failed and cancelled ones included. Results "
        "still arrive and stay readable; approval and injection-failure alerts still "
        "ring. Spawns under a silent cron are always silent, with or without it."
    )
    tools: list[dict[str, Any]] = [
        {
            "name": "spawn_run",
            "description": (
                "Run subagent task(s) in the background. "
                "One task, or a few short ones, is almost always faster done yourself: spawn "
                "for two or more long independent parts (keep one for yourself), or when a "
                "step would flood your context with bulk output. "
                "Returns immediately; results arrive as [Subagent completion event] "
                "messages. If you are a subagent, none reach you: use spawn_sub_agents, "
                "which returns results in your turn. "
                "Parallel work goes in `tasks`, one entry per part, in one call (past the cap "
                "it queues)."
                + _cap_hint
                + " Follow the returned parent-work boundary; do not poll or duplicate child"
                " work. Validate all results before declaring the user task complete."
                " A shared-session spawn takes ~200ms and little memory; a per-spawn"
                " model or reasoning_effort can run each subagent in its own process"
                " (~3-5s, ~0.55 GB), so check resource_status before a wide wave."
                " A memory-pressure refusal means take a lighter path."
                " awaiting_approval means the run launched and waits on the parent's"
                " approval surface, not that it failed: tell the user and end your turn."
                " An unknown agent name is refused, never replaced by the default: do not"
                " guess."
                # Last, so a harness that cuts a long description cuts names only.
                + _agent_hint
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "maxLength": MAX_LONG_STRING,
                        "description": (
                            "A bounded assignment with goal, ready inputs, ownership, "
                            "verifiable outputs and stop conditions. Never forward the whole "
                            "request to an equivalent worker merely to wait and relay."
                            + _BRIEF_LIMIT
                        ),
                    },
                    "tasks": {
                        "type": "array",
                        "items": {
                            "type": ["string", "object"],
                            # maxLength binds the string arm only; the object arm's
                            # bound is on its task property.
                            "maxLength": MAX_LONG_STRING,
                            "properties": {
                                "task": {
                                    "type": "string",
                                    "maxLength": MAX_LONG_STRING,
                                    "description": "The task brief." + _BRIEF_LIMIT,
                                },
                                "model": {"type": "string"},
                                "reasoning_effort": {"type": "string"},
                                "backend": {"type": "string"},
                                "label": {"type": "string"},
                                "light": {"type": "boolean"},
                                "task_kind": {
                                    "type": "string",
                                    "description": "Overrides task_kind for this task.",
                                },
                            },
                            "required": ["task"],
                            "additionalProperties": False,
                        },
                        "description": (
                            "Tasks for one parallel wave, whose results arrive together. Each "
                            "sub-agent sees only its entry and `shared_brief`: "
                            "a prompt string, or an object of only these fields, "
                            "{task, model?, reasoning_effort?, backend?, label?, light?, "
                            "task_kind?}, which override this call's batch-wide value for "
                            "that task (e.g. one review prompt on two models or two "
                            "backends). Give `task` or `tasks`, never both."
                        ),
                    },
                    "shared_brief": _SHARED_BRIEF_PROP,
                    "agent": {
                        "type": "string",
                        "description": "Agent name, from this tool's description or spawn_list.",
                    },
                    "crew": {
                        "type": "string",
                        "description": (
                            "Bot name from select_crew or route_crew: selects that "
                            "member's memory and provider template (agent alone selects a "
                            "template). Naming a member is enough; its Triggers only steer "
                            "automatic selection. Omit to inherit the current member. "
                            "Applies to every task."
                        ),
                    },
                    "target_member": {
                        "type": "string",
                        "description": (
                            "Explicit target Bot: uses its existing memory, not a copy of "
                            "the parent's learning. Omit to inherit the current member."
                        ),
                    },
                    "agents": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Agent names corresponding to each task in 'tasks' array. Same "
                            "rule as 'agent': every name here must already exist."
                        ),
                    },
                    "max_turns": {
                        "type": "integer",
                        "minimum": 0,
                        "description": (
                            "Tool-call limit; the partial result is kept (0 or more; 0 or "
                            "omitted is no limit)"
                        ),
                    },
                    "cwd": {
                        "type": "string",
                        "description": (
                            "Absolute path to launch in instead of the default sandbox; "
                            "cwd-relative globs (.kiro/steering, AGENTS.md, CLAUDE.md) "
                            "resolve against it. Batch-wide." + _cwd_hint
                        ),
                    },
                    "isolate": {
                        "type": "string",
                        "enum": ["worktree"],
                        "description": (
                            "'worktree': each task gets its own git worktree of cwd's "
                            "repository, detached at HEAD (uncommitted changes are not "
                            "copied). Needs `cwd`. Without it, tasks in one cwd share its "
                            "checkout and git index."
                        ),
                    },
                    "model": {
                        "type": "string",
                        "description": (
                            "Optional model override for the subagent (e.g. 'deepseek-3.2', "
                            "'claude-haiku-4.5'): ONE id, from the target backend's own list "
                            "(`kirocrew models --json` lists the default harness's); two "
                            "models go in `tasks`. Omitted: what the sub-agent settings "
                            "pick, not necessarily your model. Setting it can force the "
                            "dedicated-process path."
                        ),
                    },
                    "backend": {
                        "type": "string",
                        "description": (
                            "Agent harness for the run, e.g. 'kiro', 'claude', 'codex'. "
                            "One unavailable AT SPAWN TIME is REFUSED with the available "
                            "list (and its install command when it is only missing), never "
                            "replaced by the default. Batch-wide; a tasks[] object can "
                            "override it. Omitted: the configured route (a Bot's pin, the "
                            "member route or the gateway default); in a session created on "
                            "a harness (session_create `backend`), that harness, unless "
                            "`crew` is named. A spawn_continue follow-up asks for the "
                            "run's backend."
                        ),
                    },
                    "reasoning_effort": {
                        "type": "string",
                        "description": (
                            "'low', 'medium', 'high', 'xhigh' or 'max' (empty = unset). "
                            "Batch-wide; wins over the configured subagent role pin. Forces "
                            "the dedicated-process path; a model without effort ignores the "
                            "level but the process is still paid for."
                        ),
                    },
                    "light": {
                        "type": "boolean",
                        "description": (
                            "A helper job (search, lookup, run-and-report, summarize): runs "
                            "on the cheaper model and lower effort the user configured for "
                            "helpers, when agent.subagent_light_tier is on, for a model or "
                            "reasoning_effort this call leaves unset. Off for design, "
                            "review and edits. Batch-wide; a tasks[] object's own value "
                            "wins."
                        ),
                    },
                    "task_kind": {
                        "type": "string",
                        "enum": ["coding", "research", "writing", "review"],
                        "description": (
                            "What the work is: picks the owner's default model and effort "
                            "for that kind, if set; only this call's own pick outranks it."
                        ),
                    },
                    "label": {
                        "type": "string",
                        "description": (
                            "Short name for the task, shown in the dashboard's task box and "
                            "in this tool's result instead of the task text "
                            f"(one line, at most {SPAWN_LABEL_MAX_CHARS} characters; longer "
                            "is cut). The subagent still receives the task text. "
                            "Batch-wide; a tasks[] object can set its own."
                        ),
                    },
                    "keep": {
                        "type": "boolean",
                        "description": (
                            "Every run is already continuable best-effort (~1h) via "
                            "spawn_continue; keep=true guarantees resumability (dedicated "
                            "process) and keeps it several hours. For a long-lived "
                            "delegation workstream."
                        ),
                    },
                    "silent": {
                        "type": "boolean",
                        "description": _SILENT_DESC,
                    },
                    **_context_group_props,
                },
            },
        },
        {
            "name": "spawn_continue",
            "description": (
                "Dispatch a follow-up task into ANY completed subagent run's "
                "conversation — no flag needed at spawn time. The subagent "
                "resumes with its full accumulated context (no re-explaining). "
                "Continuing promotes the conversation: retention extends from "
                "~1h (default) to several hours; release with spawn_release "
                "when the workstream is done. Returns immediately; the result "
                "arrives as a normal [Subagent completion event]. Typed "
                "failures: conversation_busy (run in flight — use spawn_steer), "
                "conversation_gone (files expired — re-spawn with a summary), "
                "resume_failed (session could not be restored; never executes "
                "context-free). Context scope is inherited from the run being "
                "continued, so the include_* flags are not accepted here. "
                "A continue always means yield: report it and end your turn."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "conversation": {
                        "type": "string",
                        "description": (
                            "Conversation id — the run id of any completed subagent "
                            "run (keep=true only extends retention)"
                        ),
                    },
                    "task": {
                        "type": "string",
                        "maxLength": MAX_LONG_STRING,
                        "description": (
                            "Follow-up task/instruction for the subagent." + _BRIEF_LIMIT
                        ),
                    },
                    "agent": {"type": "string", "description": "Agent name override"},
                    "max_turns": {
                        "type": "integer",
                        "minimum": 0,
                        "description": (
                            "Tool-call limit for this turn; its partial result is kept "
                            "(0 or more; 0 or omitted is no limit)"
                        ),
                    },
                    "model": {"type": "string", "description": "Model override"},
                },
                "required": ["conversation", "task"],
            },
        },
        {
            "name": "spawn_steer",
            "description": (
                "Inject a message into a RUNNING subagent's in-flight turn "
                "(course-correct without restarting it) — like steering a chat "
                "session. A steer arriving while a just-started run's session "
                "is still registering waits briefly for it (typed "
                "session_starting error if it still isn't up — retry then); "
                "runs still WAITING in the spawn queue return queued_not_started "
                "(409, 'queued — not started') until they start. Only works while the run is executing; for a "
                "finished continuable run use spawn_continue instead. "
                "mode='follow_up' queues the message instead of interrupting: "
                "it is delivered as a continuation on the run's conversation "
                "AFTER its current turn completes — use it when the correction "
                "can wait and interrupting critical work mid-execution would "
                "do more harm than good."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agent_id": {
                        "type": "string",
                        "description": "The running subagent's id (from spawn_run/spawn_list)",
                    },
                    "message": {
                        "type": "string",
                        "maxLength": MAX_LONG_STRING,
                        "description": (
                            "Instruction to inject into the running turn." + _BRIEF_LIMIT
                        ),
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["interrupt", "follow_up"],
                        "description": (
                            "interrupt (default): inject into the running turn "
                            "now. follow_up: wait for the current turn to "
                            "complete, then deliver as a continuation on the "
                            "run's conversation (its result arrives as a "
                            "separate completion event; multiple queued "
                            "follow-ups drain as one continuation)"
                        ),
                    },
                },
                "required": ["agent_id", "message"],
            },
        },
        {
            "name": "spawn_release",
            "description": (
                "End a continuable subagent conversation (spawn_run keep=true): "
                "deletes its persisted session so it can no longer be continued. "
                "A backend that keeps its own session store answers 'Not "
                "disposed': that session may still resume. "
                "Call when the delegated workstream is finished. Idle "
                "conversations also expire automatically after several hours. "
                "On a run of yours that is still queued (accepted, not started) "
                "it CANCELS the run instead: it never starts."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "conversation": {
                        "type": "string",
                        "description": (
                            "Conversation id — the run id of any completed subagent "
                            "run (keep=true only extends retention), or of a queued "
                            "run to cancel"
                        ),
                    },
                },
                "required": ["conversation"],
            },
        },
        {
            "name": "spawn_stop",
            "description": (
                "Stop a subagent run YOU started that is running or still queued, "
                "the same stop as the dashboard card's Stop; a queued run never "
                "starts. The run's completion event carries its outcome. A run "
                "another session started is refused, a finished run answers "
                "not_running, and a harness-native sub-agent (native:*) answers "
                "not_stoppable."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agent_id": {
                        "type": "string",
                        "description": "The run's id (from spawn_run/spawn_list)",
                    },
                },
                "required": ["agent_id"],
            },
        },
        {
            "name": "spawn_list",
            "description": (
                "List all running, queued (accepted, not yet started) and completed "
                "subagents (read-only, no commands executed)"
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "spawn_status",
            "description": (
                "Read a subagent's live status and partial transcript while it runs, or its "
                "retained transcript after it ends, instead of re-running it (the completion "
                "event's transcript path also works with the read and grep tools). Page a "
                "large transcript with offset/limit (lines) or filter it with grep; while "
                "the run is going the view grows and is cut from the front, so offsets can "
                "shift until it completes. A finished run reports elapsed time and credit "
                "usage when recorded."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agent_id": {
                        "type": "string",
                        "description": "Subagent ID from completion event",
                    },
                    "offset": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": SPAWN_STATUS_OFFSET_MAX,
                        "description": (
                            "0-based start line for a paged read "
                            f"(0-{SPAWN_STATUS_OFFSET_MAX}, default 0)"
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": SPAWN_STATUS_LIMIT_MAX,
                        "description": (
                            f"Max lines to return (0-{SPAWN_STATUS_LIMIT_MAX}). 0 or "
                            "omitted returns the full transcript when offset and grep "
                            f"are unset, else up to {SPAWN_STATUS_LIMIT_MAX} lines; use "
                            "with offset to page through a large result."
                        ),
                    },
                    "grep": {
                        "type": "string",
                        "description": (
                            "Case-insensitive regex; return only transcript lines that "
                            "match (offset/limit then apply to the matches)."
                        ),
                    },
                },
                "required": ["agent_id"],
            },
        },
        {
            "name": "spawn_sub_agents",
            "description": (
                "Spawn sub-agents (past the cap they queue) and BLOCK until all complete; "
                "each runs in its own session with full tool access, and the reply collects "
                "their results (one the spawn gate deferred is reported with why it waits; "
                "its result arrives later as a completion event). Use spawn_run instead "
                "unless you are a subagent, no person reads this turn, or the user explicitly "
                "asks to wait for the results: it keeps the chat responsive and shows a task "
                "card." + _cap_hint
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "agents": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "agent_or_mode": {
                                    "type": "string",
                                    # The roster rides once, in spawn_run's description.
                                    "description": "Agent name, from spawn_list or "
                                    "spawn_run's description. An unknown name is refused, "
                                    "not defaulted.",
                                },
                                "prompt": {
                                    "type": "string",
                                    # A brief, held to the bound spawn_run's are: the
                                    # handler refuses a longer prompt (``spawn_sub_agents``
                                    # in ``wave.py``).
                                    "maxLength": MAX_LONG_STRING,
                                    "description": "Task/prompt for the sub-agent." + _BRIEF_LIMIT,
                                },
                            },
                            "required": ["prompt"],
                        },
                        "description": "Array of sub-agents to spawn in parallel",
                    },
                    "shared_brief": _SHARED_BRIEF_PROP,
                    "cwd": {
                        "type": "string",
                        "description": (
                            "Optional absolute path to launch sub-agents in." + _cwd_hint
                        ),
                    },
                    "silent": {
                        "type": "boolean",
                        "description": _SILENT_DESC,
                    },
                    **_context_group_props,
                },
                "required": ["agents"],
            },
        },
        {
            "name": "resource_status",
            "description": (
                "Check host headroom BEFORE a heavy step (a full test suite, a large "
                "build, a wide sub-agent wave): free memory, CPU load, an advisory posture "
                "(ample / tight / critical), and the sub-agent cap ACTUALLY in force "
                "against your configured max (and why it is lower, when it is). Also YOUR "
                "OWN session's memory (its size, process and MCP server counts, its "
                "sub-agents' shared runtime, the runs you started; numbers only, never "
                "other sessions) and free space and inodes in /tmp and $TMPDIR (a full temp "
                "directory fails tests with ENOSPC whatever memory is free). If Guidance says "
                "so, take a lighter path (targeted tests, fewer sub-agents, a "
                "deferred build) or wait for memory to free. Read-only and advisory: it "
                "reserves and enforces nothing, and headroom can change before you act."
            ),
            "inputSchema": {"type": "object", "properties": {}},
        },
    ]
    if runtime_fabric_on():
        from kiro_crew.fabric_fields_on import listed  # noqa: PLC0415 -- on only

        return listed(tools)
    return tools
