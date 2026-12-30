"""What a session's context includes: context-group scope, skills and steering.

A spawning parent narrows the switchable context groups for its sub-agent, the
agent's own spec can drop the memory and lessons groups (:func:`_spec_scoped_groups`)
and the operator's toggles narrow them further; :func:`_build_context_scope_section`
names what a parent withheld. :func:`_render_folder_steering_section` is the one folder
steering renderer, :func:`skill_parts` the one loader call, and
:func:`steering_resources_part` the one steering-resources gate for a harness that
reads no agent ``resources`` (the ``ACP_BACKENDS_CREW_LOADS_SPEC_STEERING`` members), that session start and
post-compaction re-injection share.

Three inclusion rules stay on :mod:`kiro_crew.context`: ``_skills_injection_plan``
(a doc pins its return expression there), ``_config_scoped_groups`` (callers rebind
it) and ``_project_steering_delivered`` (the provider-identity guard scans that
file). The steering loader lives in
:mod:`kiro_crew.context_assembly.agent_spec`, beside the agent-spec read it shares
with the agent prompt.

New inclusion rules -- which group, skill or steering source reaches a session --
belong here.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.context_assembly import agent_spec as _agent_spec
from kiro_crew.context_assembly import budget as _budgets

if TYPE_CHECKING:
    from kiro_crew.context import ContextBuilder

logger = logging.getLogger("kiro_crew.context")

# ── Switchable context groups ──
#
# A spawning parent decides which of these groups its sub-agent inherits (the
# ``include_memory`` / ``include_lessons`` / ``include_project`` flags on
# spawn_run); for a child the model starts whose call left memory unset,
# ``agent.subagent_memory`` decides (``child_groups``). ``None``
# means every group and is what every other caller passes, so the dashboard /
# Slack / cron / eval paths are unaffected.
#
# The unlisted fourth group is conduct — critical rules, date, agent identity,
# runtime, UI language, workspace identity, skills index. It is not switchable:
# every member is an output contract or a capability pointer, so a sub-agent
# without it cannot discover what it can do or format what it reports back.
CONTEXT_GROUP_MEMORY = "memory"
CONTEXT_GROUP_LESSONS = "lessons"
CONTEXT_GROUP_PROJECT = "project"
SWITCHABLE_CONTEXT_GROUPS = (
    CONTEXT_GROUP_MEMORY,
    CONTEXT_GROUP_LESSONS,
    CONTEXT_GROUP_PROJECT,
)

#: The scope a child runs with when ``agent.subagent_memory`` withholds memory:
#: lessons and project are kept as a full scope would give them.
CHILD_GROUPS_WITHOUT_MEMORY = frozenset({CONTEXT_GROUP_LESSONS, CONTEXT_GROUP_PROJECT})

# ``agent.subagent_memory``: what a child the model starts gets when its call left
# memory unset (a spawn tool child, a workflow node, a task_run step).
CHILD_MEMORY_FULL = "full"
CHILD_MEMORY_SHADOW = "shadow"
CHILD_MEMORY_WITHHOLD = "withhold"

#: ``context_blocks`` labels of the memory group's blocks, measured in shadow mode.
_MEMORY_BLOCK_LABELS = (
    "memory",
    "memory_tools",
    "semantic_memory",
    "task_facts",
    "episodic_memory",
)


def child_memory_mode() -> str:
    """The configured ``agent.subagent_memory``; ``full`` when it cannot be read."""
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        mode = KiroCrewConfig.load().agent.subagent_memory
    except Exception:
        return CHILD_MEMORY_FULL
    if mode in (CHILD_MEMORY_SHADOW, CHILD_MEMORY_WITHHOLD):
        return mode
    return CHILD_MEMORY_FULL


def child_groups(asked: bool) -> tuple[frozenset[str] | None, bool]:
    """``(context_groups, shadow)`` for a workflow node or task step.

    *asked* is a call that asked for memory: every group, never shadowed. Otherwise
    ``withhold`` drops the memory group and ``shadow`` keeps it and asks the caller
    to log it (:func:`log_memory_shadow`).
    """
    if asked:
        return None, False
    mode = child_memory_mode()
    if mode == CHILD_MEMORY_WITHHOLD:
        return CHILD_GROUPS_WITHOUT_MEMORY, False
    return None, mode == CHILD_MEMORY_SHADOW


def run_scope(include_memory: bool, memory_default: bool) -> tuple[frozenset[str] | None, bool]:
    """``(context_groups, shadow)`` for every turn of a task run, plan and steps alike.

    A run started with ``include_memory`` false never gets memory; one the model's
    ``task_run`` started without naming it (*memory_default*) follows the setting.
    """
    if not include_memory:
        return CHILD_GROUPS_WITHOUT_MEMORY, False
    return child_groups(not memory_default)


def shadow_span_kwargs(text: str, out: list[int], shadow: bool) -> dict[str, Any]:
    """``build_message`` keywords that write *text*'s bounds in the built message to *out*.

    ``build_message`` is the only code that sees every transform of the turn (a
    rewriting hook, the multibyte fold), so it reports the exact span. Empty when
    *shadow* is off, so a call outside ``shadow`` is unchanged.
    """
    return {"user_text_range": (0, len(text)), "user_span_out": out} if shadow else {}


def log_memory_shadow(door: str, key: str, message: str, span: list[int]) -> dict[str, int]:
    """Log what ``withhold`` would leave out of *message*: each memory block's chars.

    Measured on the message already built, so the child's prompt is unchanged. The
    request's own *span* in *message* (``[start, end]``, as ``build_message`` reports
    it through ``shadow_span_kwargs``) is excluded, so a task that quotes memory
    markers is not counted. The size estimate is chars / 4. Returns the per-block sizes.
    """
    from kiro_crew.context_blocks import split_blocks

    bounds = (span[0], span[1]) if len(span) == 2 else (0, 0)
    blocks = split_blocks(message, user_span=bounds)
    sizes = {label: blocks[label] for label in _MEMORY_BLOCK_LABELS if blocks.get(label)}
    total = sum(sizes.values())
    logger.info(
        "Child memory shadow: %s %s: withhold would leave out %d chars (~%d model units): %s",
        door,
        key,
        total,
        total // 4,
        ", ".join(f"{label}={size}" for label, size in sizes.items()) or "none",
    )
    return sizes


_GROUP_DESCRIPTIONS = {
    CONTEXT_GROUP_MEMORY: "memory (user preferences, projects, prior sessions)",
    CONTEXT_GROUP_LESSONS: "lessons (learned corrections, user profile)",
    CONTEXT_GROUP_PROJECT: "project (docs pointer, steering files, project directory)",
}


def _group_included(groups: frozenset[str] | None, group: str) -> bool:
    """True when *group* is in scope; ``None`` ⇒ every group."""
    return groups is None or group in groups


def _build_context_scope_section(groups: frozenset[str] | None) -> str:
    """Name the groups a parent withheld, or ``""`` when nothing was withheld.

    A sub-agent that silently lacks a group guesses at what it cannot see —
    inventing user preferences is the specific failure. Naming the gap converts
    that into an honest "not provided", which is what makes an aggressive
    opt-out cheap to recover from.
    """
    if groups is None:
        return ""
    missing = [g for g in SWITCHABLE_CONTEXT_GROUPS if g not in groups]
    if not missing:
        return ""
    recall = (
        "If you have memory_recall, ask it one specific question.\n"
        if CONTEXT_GROUP_MEMORY in missing
        else ""
    )
    return (
        "[CONTEXT SCOPE] Your parent withheld: "
        + "; ".join(_GROUP_DESCRIPTIONS[g] for g in missing)
        + ".\n"
        + recall
        + "If the task needs any of it, say it was not provided and ask the "
        "parent — do not guess.\n[End of context scope]\n\n"
    )


def _agent_includes_cross_session_context(
    agent: str | None, project: str | None = None, session_key: str | None = None
) -> bool:
    """Whether this session of *agent* gets the memory and lessons kept from other sessions.

    ``False`` for a conversation that others read (``is_shared_session_key``): a group on
    a Bot would get the Bot's saved preferences and projects. Else ``False`` only for a
    custom agent whose effective spec sets
    ``includeCrossSessionContext`` to anything but ``true``, or cannot be read
    (:func:`_agent_spec._read_include_cross_session_context`). *project* is where
    the session's agent template is looked up ahead of the global directories, and
    *session_key* finds the file a pinned session runs from. No agent and a
    built-in agent then answer ``True``: its spec is generated, so it has no
    author to opt out.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.agent_files import is_kirocrew_default_agent
    from kiro_crew.messaging.dispatch import is_shared_session_key

    if is_shared_session_key(session_key or ""):
        return False
    if not agent or is_kirocrew_default_agent(agent):
        return True
    return _agent_spec._read_include_cross_session_context(
        agent, project, spec_path=ctx.pinned_session_skill_spec(session_key)
    )


def _spec_scoped_groups(
    keeps_stored: bool, context_groups: frozenset[str] | None
) -> frozenset[str] | None:
    """The caller-passed scope, minus the memory and lessons groups unless *keeps_stored*.

    *keeps_stored* is :func:`_agent_includes_cross_session_context`'s answer for
    the session. An agent that sets ``includeCrossSessionContext: false`` loses
    the two groups that carry content from the user's other sessions: stored
    memory, the activity index, recent-session snippets, a memory provider's
    blocks, learned corrections and experience, per-message lessons and the user
    profile. The result feeds the same group gates the operator's
    ``memory.inject_memory`` / ``memory.inject_lessons`` toggles feed
    (``_config_scoped_groups``), so the spec key is those two toggles for one agent.
    It can only remove groups, never add one back, and it leaves the project group
    and this conversation's own history alone. On-demand recall tools are not
    context injection and are not touched.

    Callers keep the caller-passed value for the ``[CONTEXT SCOPE]`` block, whose
    "your parent withheld" text is about a spawn's choice, not the agent's own.
    """
    if keeps_stored:
        return context_groups
    base = SWITCHABLE_CONTEXT_GROUPS if context_groups is None else context_groups
    return frozenset(base) - {CONTEXT_GROUP_MEMORY, CONTEXT_GROUP_LESSONS}


def _render_folder_steering_section(
    steering_dirs: tuple[str, ...],
    project: str | None,
    cap: int,
    *,
    skip_delivered_roots: bool = True,
    delivered_sources: Collection[str] = (),
) -> str:
    """The folder-steering prompt section, capped like the steering section.

    One helper for the fresh-session path and the post-compaction reinjection
    path so the two cannot drift in what they skip as already delivered or how
    they truncate. The caller takes the provider-delivery verdict once:
    :func:`_project_steering_delivered` says whether the provider delivers the
    project and global ``.kiro/steering`` trees wholesale (then they are
    skipped by root). A kiro-cli chat whose workspace opts out gets them
    through the folder instead, minus *delivered_sources*: the paths of the
    guides the serving process's launch record names, which kiro-cli loads
    itself and re-reads for every request, so the collector skips each by path
    and an edited guide reaches the model through kiro-cli. If no provider or
    launch record exists, the caller supplies no delivered sources and the
    folder carries the trees whole, preferring a duplicate over dropping a
    document.

    The reader itself lives in :mod:`kiro_crew.folder_steering`; ``cap`` is
    ``caps.steering`` ALWAYS, not only under ``skills.lazy_load``: the section
    is appended as required (protected from budget trims), so without its own
    finite bound an operator-pointed tree of up to 64 x 256 KB would be handed
    to the model whole and reject every turn. The bound is applied BY the
    renderer, which reserves the omission notices and footer before spending
    the budget on bodies; a bare slice would cut off exactly the lines that
    say the section is incomplete.

    The bodies and labels are scrubbed with :func:`_neutralize_structural_markers`
    INSIDE the renderer, before the genuine ``[FOLDER STEERING -- ...]`` frame
    is minted around them; the frame itself is in ``_STRUCTURAL_MARKER_RES``,
    so the returned section must be appended AFTER any scrub of the
    surrounding text, never inside the scrubbed session-context tail. Both
    callers do exactly that.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    return ctx.render_folder_steering(
        ctx.collect_folder_steering(
            steering_dirs,
            project=project,
            skip_delivered_roots=skip_delivered_roots,
            delivered_sources=delivered_sources,
        ),
        max_chars=cap,
        scrub=ctx._neutralize_structural_markers,
    )


def _folder_steering_delivery_snapshot(
    *,
    provider_type: str | None,
    native_steering: bool,
    project: str | None,
    native_launch_sources: Collection[str],
    agent: str | None,
) -> tuple[bool, Collection[str]]:
    """Resolve root dedup and the launch record the folder skips by path.

    ``native_launch_sources`` names the documents in the serving process's
    launch record, which kiro-cli loads and re-reads for every request.
    ``agent`` is the chat's agent, as :func:`steering_resources_part` receives
    it: Crew's steering load serves only the default agent, so the folder skips
    the trees for that load only when it runs.
    ``provider_type`` is the harness as the caller named it. ``None`` is not
    kiro-cli: unless the provider reports ``native_steering``, nothing is
    skipped as delivered and no launch record applies, so the folder carries
    the trees whole (a duplicate at worst, never a loss).
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    skip_delivered_roots = ctx._project_steering_delivered(
        provider_type, native_steering, project, agent=agent
    )
    if skip_delivered_roots or not ctx.label_inherits_kiro_defaults(provider_type):
        return skip_delivered_roots, ()
    return skip_delivered_roots, native_launch_sources


def _declared_by_project(agent: str | None, project: str | Path | None) -> bool:
    """Whether *project*'s checkout declares *agent*, the spec ``agent_skill_globs`` reads."""
    if not (agent and project):
        return False
    from kiro_crew.agent_discovery import SCOPE_PROJECT, list_agents

    row = next((r for r in list_agents(project_dir=str(project)) if r.name == agent), None)
    return row is not None and row.scope == SCOPE_PROJECT


def skill_parts(
    builder: ContextBuilder,
    *,
    globs: list[str],
    project: str | Path | None,
    caps: _budgets._ResolvedCaps,
    lazy_skills: bool,
    provider_type: str | None = None,
    agent: str | None = None,
    session_key: str | None = None,
) -> tuple[list[str], str]:
    """``(required skill bodies, bounded discovery block)`` for one injection.

    Session start and post-compaction re-injection both call this, so the two
    cannot drift in budget, scoping or the discovery-only choice: a mapped agent
    receives only its mapped set, and a pinned body is never sliced. A mapped
    agent on a harness that lists its ``skill://`` resources itself
    (``SessionCapabilities.lists_skills_natively``; *provider_type* is its ACP
    label) gets the short pointer, never a second full index. An unmapped agent
    keeps the index: its catalog includes trees that harness does not load. So
    does an *agent* declared by the *project* checkout: KAS is not handed a
    checkout spec's ``resources`` (``kas_spec_projection.PROJECT_SPEC_HONOURED_KEYS``),
    so it lists none of that mapping. A *session_key* session's whole-catalog index
    leaves out the packaged skills its own contract names in an off-block, and those
    that start agents when its spawn told it not to
    (``ContextBuilder._session_unlisted_skills``); a caller without one gets every
    row.
    """
    from kiro_crew.agent_sdk.capabilities import capabilities_for
    from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label

    backend = backend_of_provider_label(provider_type)
    native_index = (
        bool(globs)
        and backend is not None
        and capabilities_for(backend).lists_skills_natively
        and not _declared_by_project(agent, project)
    )
    required_skills: list[str] = []
    skills_ctx = builder.skills.get_context(
        budget=caps.skills,
        only=globs or None,
        project_dir=project,
        project_body_budget=caps.project_skill_bodies,
        discovery_only=native_index or (not lazy_skills and not globs),
        required_parts_out=required_skills,
        unlisted=builder._session_unlisted_skills(session_key, agent) if session_key else (),
    )
    return required_skills, skills_ctx


def default_session_unlisted() -> tuple[str, ...]:
    """The skill keys a default-agent session starting now leaves out of its index.

    The agent prompt that session reads, rendered on live readings the way a
    session head renders it (``agent_spec.render_live_contract``) and read by the
    same ``agent_spec.contract_unlisted``. An unreadable prompt keeps every row.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    try:
        prompt = _agent_spec._read_prompt_file(ctx._prompt_path())
        contract = _agent_spec.render_live_contract("", prompt, "", "")
    except Exception:
        logger.debug("default contract unreadable; the index keeps every row", exc_info=True)
        return ()
    return _agent_spec.contract_unlisted(contract)


def steering_resources_part(
    *,
    agent: str | None,
    provider_type: str | None,
    essentials: str,
    context_groups: frozenset[str] | None,
    project: str | None = None,
    steering_off: Collection[str] = frozenset(),
    loads_project_memory: bool = False,
    local_memory_held: bool | None = None,
    user_memory_loaded: frozenset[str] = frozenset(),
) -> str:
    """The agent config's ``file://`` steering text for this session, or ``""``.

    Session start frames it as ``[Steering resources]``; post-compaction
    re-injection frames it as a ``[REINJECTED AFTER COMPACTION ...]`` block. One
    gate for both, so the two cannot drift in who receives it.

    kiro-cli loads an agent's ``resources`` natively when spawned with
    ``--agent`` (see acp/client_start.py ``_spawn``) and keeps them across its own
    compaction, so only a harness that does NOT read agent ``resources`` needs the
    explicit load: *provider_type*, the session's provider label, names one in
    ``ACP_BACKENDS_CREW_LOADS_SPEC_STEERING`` (Claude Code, Codex, OpenCode, Pi,
    Antigravity and MiMo Code, a positive membership). A custom agent loads its own prompt, a member chat (*essentials*
    non-empty) carries its steering inside the essentials envelope, and the
    ``project`` context group decides whether steering is in scope at all.
    *project* is the session's project: relative entries anchor there, as
    kiro-cli anchors them at its working directory, and it adds the project's
    steering and ``AGENTS.md`` that kiro-cli inherits. A harness that reads that
    ``AGENTS.md`` itself does not get it from this load
    (:func:`~kiro_crew.context_assembly.agent_spec.harness_reads_agents_md`): Codex,
    OpenCode and Pi from their working directory, MiMo Code from its working
    directory unless the operator's project-config flag reaches a folder Crew does not
    hold, and Claude Code when
    *loads_project_memory* (the live provider's record that this session loads the
    project's memory files) holds and the project's ``CLAUDE.md`` imports or links to
    it. *steering_off* holds the resolved paths this chat switched off; only a harness
    whose capability record says it honours the switch
    (``SessionCapabilities.honors_chat_steering_off``, Claude Code today) leaves
    them out, and a chat with none takes exactly the old call. *local_memory_held* is
    the live session's record that its envelope left the ``local`` source out
    (:func:`~kiro_crew.context_assembly.agent_spec.crew_loads_claude_local_memory`).
    *user_memory_loaded* is its record of the user's own memory files Claude Code loaded:
    those are left out
    (:func:`~kiro_crew.context_assembly.agent_spec.claude_loaded_user_files`).
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.agent_files import is_kirocrew_default_agent
    from kiro_crew.steering_off import honoured_for as steering_off_honoured

    # A Claude session that leaves the project (or local) setting source out does not
    # load the project's CLAUDE.md (or CLAUDE.local.md) itself, so this load carries it.
    memory: dict[str, Any] = {
        "claude_memory": _agent_spec.crew_loads_claude_memory(
            provider_type, project, loads_project_memory=loads_project_memory
        ),
        "claude_local_memory": _agent_spec.crew_loads_claude_local_memory(
            provider_type, project, local_memory_held=local_memory_held
        ),
    }
    if (
        (essentials or (agent and not is_kirocrew_default_agent(agent)))
        and ctx.acp_driver.crew_loads_spec_steering(provider_type)
        and _group_included(context_groups, CONTEXT_GROUP_PROJECT)
        and any(memory.values())
    ):
        # A member or named-agent session carries its own steering, but still needs
        # those memory files, which Claude Code would otherwise load.
        loaded = _agent_spec.claude_loaded_user_files(
            provider_type, project, user_memory_loaded=user_memory_loaded
        )
        if loaded:
            memory["harness_loaded"] = loaded
        return ctx._load_steering_resources(project, claude_memory_only=True, **memory)
    if essentials or not ctx.acp_driver.crew_loads_spec_steering(provider_type):
        return ""
    if agent and not is_kirocrew_default_agent(agent):
        return ""
    if not _group_included(context_groups, CONTEXT_GROUP_PROJECT):
        return ""
    reads_agents_md = _agent_spec.harness_reads_agents_md(
        provider_type, project, loads_project_memory=loads_project_memory
    )
    extra: dict[str, Any] = {k: v for k, v in memory.items() if v}
    harness_loaded = _agent_spec.claude_loaded_user_files(
        provider_type, project, user_memory_loaded=user_memory_loaded
    )
    if harness_loaded:
        extra["harness_loaded"] = harness_loaded
    if steering_off and steering_off_honoured(provider_type):
        return ctx._load_steering_resources(
            project, steering_off, harness_reads_agents_md=reads_agents_md, **extra
        )
    return ctx._load_steering_resources(project, harness_reads_agents_md=reads_agents_md, **extra)
