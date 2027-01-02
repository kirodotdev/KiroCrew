"""The session-start context block: ``ContextBuilder.build_session_context``.

One function assembles the whole first-turn context and decides which blocks it
carries and in which order, admitted against the background budget. Its sections are
stamped with ``_mark`` (member, preamble, profile, workspace, docs, steering, thread
history, stop notes, memory, skills, lessons, provenance) and recorded by
:func:`_emit_context_section_timings`: the block is built after the user's message
arrives, so its cost lands on time-to-first-token. The member section is delivered
through the ``members.member_turn_context`` chokepoint.

Replayed thread history is redacted here before it is framed; the transcript reads
behind it stay in :mod:`kiro_crew.context` (``_recall_rows``,
``_build_stop_event_notes``). Every name callers rebind on the facade is read through
it at call time.

Builder state read: ``conversation_log``. The member section, the essentials envelope
and the shown-lesson record are reached through the builder's own methods
(``_build_member_section``, ``_build_v2_essentials``, ``_remember_startup_lessons``), so a
patch of any of them applies.

New session-start blocks belong in the owner that renders them; their place in the
order is decided here.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator, Mapping
from typing import Any

from kiro_crew.context_assembly import budget as _budgets
from kiro_crew.context_assembly import inclusion as _inclusion
from kiro_crew.context_assembly import member as _member
from kiro_crew.context_assembly import replay as _replay
from kiro_crew.context_assembly import sections as _sections
from kiro_crew.context_assembly import store_admission as _store_admission
from kiro_crew.context_assembly import tool_names as _tool_names

logger = logging.getLogger("kiro_crew.context")


def _emit_context_section_timings(
    marks: list[tuple[str, float]],
    *,
    scope: str,
    is_custom: bool,
    total_chars: int = 0,
) -> None:
    """Log and record per-section durations for a first-turn context build.

    The build runs after the user's message arrives, so its cost lands on
    time-to-first-token; the per-section split says which section to blame.

    *marks* is an ordered list of ``(label, monotonic)`` checkpoints. The first
    entry only stamps the start, so a section's duration is the delta from its
    predecessor. Repeated labels accumulate.

    ``custom`` is a bool, not the agent name, so the series count does not grow
    with the number of agents.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    if len(marks) < 2:
        return
    timings: dict[str, float] = {}
    for (_, prev), (label, current) in zip(marks, marks[1:]):
        timings[label] = timings.get(label, 0.0) + (current - prev) * 1000.0
    total_ms = (marks[-1][1] - marks[0][1]) * 1000.0
    ranked = sorted(timings.items(), key=lambda kv: kv[1], reverse=True)
    # Sub-millisecond sections stay out of the log line (they are still
    # recorded below); a build with none over 1 ms logs nothing.
    reportable = [(label, ms) for label, ms in ranked if ms >= 1.0]
    if reportable:
        logger.info(
            "Context timings [%s]: total=%.0fms chars=%d %s",
            scope,
            total_ms,
            total_chars,
            " ".join(f"{label}={ms:.0f}ms" for label, ms in reportable),
        )
    try:
        recorder = ctx.get_recorder()
        for label, ms in timings.items():
            recorder.histogram(
                "kirocrew.context.section.duration",
                ms,
                unit="ms",
                attrs={"section": label, "custom": is_custom},
            )
    except Exception:
        logger.debug("Context section metric emission failed", exc_info=True)


def current_date_block() -> str:
    """The ``[CURRENT DATE]`` line: now, in ``KiroCrewConfig.timezone``, naming that zone.

    The gateway host is often UTC, which would make "today" wrong for the user.
    ``%Z`` alone is ambiguous (``CST`` is Chicago and Shanghai), so the IANA name
    follows it; a zone whose abbreviation is already its name (``UTC``) gets none.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    tz_name, tz = ctx.get_local_tz()
    now = ctx.datetime.now(tz)
    named = "" if tz_name == now.strftime("%Z") else f" ({tz_name})"
    return f"[CURRENT DATE] {now.strftime('%A, %Y-%m-%d %H:%M %Z')}{named}\n\n"


def language_part(cfg: Any, session_key: str | None, runtime_source: str | None) -> str:
    """``[UI LANGUAGE]``, then the reply language of a workflow's own session.

    For every session start, a minimal one included, and the first turn after a
    compaction. The second outranks the reply sentence of the first, so they go together.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner

    key = session_key or ""
    frame_delivered = ctx._response_preferences_apply(key, runtime_source)
    return ctx._build_ui_language_section(
        cfg, frame_delivered=frame_delivered
    ) + _sections.workflow_language_line(cfg, key, runtime_source)


def orientation_parts(
    cfg: Any,
    *,
    agent: str | None,
    workspace: str | None,
    context_groups: frozenset[str] | None,
    store_groups: frozenset[str] | None,
) -> Iterator[tuple[str, str]]:
    """Who the user is, which workspace this is and where the docs are, by ``_mark`` label.

    The one gate for a full session start and the first turn after a compaction. A part
    its gate leaves out is ``""``.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew.agent_files import is_kirocrew_default_agent

    # Onboarding role and technical comfort: the person, not the project.
    lessons = ctx._group_included(
        ctx._config_scoped_groups(store_groups, cfg), ctx.CONTEXT_GROUP_LESSONS
    )
    yield "profile", ctx._build_user_profile_section(cfg) if lessons else ""
    # Kiro Crew's own agent only: a custom agent uses no workspace and none of its docs.
    own = not agent or is_kirocrew_default_agent(agent)
    ws_name = workspace or "default"
    yield (
        "workspace",
        _sections.workspace_identity_block(ws_name, ctx.workspace_dir_for(ws_name)) if own else "",
    )
    project = ctx._group_included(context_groups, ctx.CONTEXT_GROUP_PROJECT)
    yield "docs", ctx._build_docs_section() if own and project else ""


def build_session_context(
    self,
    session_key: str | None = None,
    agent: str | None = None,
    resumed: bool = False,
    workspace: str | None = None,
    memory_store: str | None = None,
    compressed_history: str | None = None,
    mode: str = "",
    blocks_reads: bool = False,
    provider_type: str | None = None,
    minimal_context: bool = False,
    *,
    runtime_source: str | None = None,
    exclude_last_n: int = 0,
    model_window: int | None = None,
    context_groups: frozenset[str] | None = None,
    query_text: str = "",
    project: str | None = None,
    member: str = "",
    execution_context: Any = None,
    steering_dirs: tuple[str, ...] = (),
    steering_off: frozenset[str] = frozenset(),
    _v2_essentials: str | None = None,
    member_dispatch_mounted: bool | None = None,
    served_model: str = "",
    conversation_reset: bool = False,
    native_documents: Mapping[str, str] | None = None,
    _keeps_stored_context: bool | None = None,
    loads_project_memory: bool = False,
    agent_prompt_block: str = "",
    user_memory_loaded: frozenset[str] = frozenset(),
    current_agent: str | None = None,
    spawns_forbidden: bool = False,
) -> str:
    """Build context for a new session (memory + skills + history).

    Injected once at session start, not on every message.

    *compressed_history* replaces the truncated thread-history fallback. An
    empty string suppresses the fallback; only None requests it. build_message
    passes "" when it owns a separately budgeted outer replay.

    *model_window* is accepted for caller compatibility only: background
    admission does not grow with it.

    Every provider, Claude Code included, gets the same injected context, so
    the dashboard/Slack UI contracts behave the same everywhere; steering is
    the one exception.

    *provider_type* names the harness, when the caller knows it. It reaches
    :meth:`_build_v2_essentials` as given: ``None`` is an unknown harness, not
    kiro-cli, so a private member keeps kiro-cli's default resources. Otherwise
    it only gates steering, which is injected on the CC backend alone:
    kiro-cli loads an agent's ``resources`` itself when spawned with
    ``--agent`` (acp/client_start.py ``_spawn``), claude-agent-acp does not.

    *native_documents* is the live session's launch record, passed only on a
    fresh session start. ``[CRITICAL RULES]`` and ``[TOOL NAMES]`` are left out
    when the session head (:mod:`kiro_crew.session_head`) holds
    that exact text; otherwise they are sent as always.

    *agent_prompt_block* is the agent prompt the caller's message carries in its
    ``[AGENT SYSTEM PROMPT]`` block, ``""`` when it carries none; on Claude Code it
    includes the part the session's system prompt holds instead. With the launch
    record it decides whether ``[CRITICAL RULES]`` repeat the ask policy or point
    at the agent prompt that holds it (``output_contract._critical_rules_for``).

    *served_model* is the model id the live session reports serving, passed only
    for a harness whose own system prompt names no model
    (:func:`kiro_crew.agent_sdk.served_model_identity.crew_states_served_model`);
    it becomes the ``[ACTIVE MODEL]`` block, in a minimal start too. Empty adds
    nothing.

    *loads_project_memory* is the live provider's record that this session's harness
    loads the project's own memory files (``LLMProvider.loads_project_memory``); it
    only decides whether the steering load and a member's essentials leave
    ``AGENTS.md`` out on Claude Code. *user_memory_loaded* names the user's own
    memory files Claude Code loaded (``LLMProvider.user_memory_loaded``): a steering
    document that is one of them is left out too.

    *current_agent* is the agent a minimal start's ``[CURRENT AGENT]`` line names, when the
    conversation runs on the prompt of another one than *agent*. *spawns_forbidden* is
    ``build_message``'s own; only ``[TOOL NAMES]`` reads it here.

    *context_groups* selects which switchable groups are injected (see
    ``SWITCHABLE_CONTEXT_GROUPS``). ``None`` injects all of them. An omitted
    group's sections are skipped, not capped to zero, since a zero cap still
    yields a truncation marker. A sub-agent is told by name which groups were
    withheld (``_build_context_scope_section``) so it reports the gap instead
    of guessing.

    Custom agents (non-kirocrew) skip workspace identity and get skills only
    when the injection plan says so. Critical rules and the dashboard tool nudges
    go to every agent unless it
    sets ``includeCrewContext: false``. Hooks go to all, and so do memory and
    lessons unless the agent sets ``includeCrossSessionContext: false``.
    """
    from kiro_crew import context as ctx  # circular import: the facade imports this owner
    from kiro_crew import session_head as _session_head
    from kiro_crew.agent_files import TOOL_LESS_AGENT_NAMES, is_kirocrew_default_agent
    from kiro_crew.mate_worker import is_own_worker_execution, is_told_of_own_library

    execution_context, desk_member, member, memory_store, blocks_reads = _member.resolve_turn_owner(
        execution_context, session_key, member, memory_store, blocks_reads
    )
    is_custom = bool(agent) and not is_kirocrew_default_agent(agent)
    # ``includeCrossSessionContext: false`` on the agent's spec drops the memory and
    # lessons groups before any builder below reads a store. The caller's
    # ``context_groups`` is kept for the project group and for [CONTEXT SCOPE].
    # ``build_message`` hands in its own reading of the spec, which also knows the
    # template directory; a direct caller gets one taken here.
    keeps_stored = (
        _inclusion._agent_includes_cross_session_context(agent, project, session_key)
        if _keeps_stored_context is None
        else _keeps_stored_context
    )
    store_groups = _inclusion._spec_scoped_groups(keeps_stored, context_groups)
    # A harness that is not named is not assumed to be kiro-cli: the
    # essentials builder, the folder dedup and the ``is_cc`` gate all read
    # the value as given.
    is_cc = ctx.is_claude_code(provider_type)
    caps = ctx._resolve_caps(model_window)
    blocks = _budgets.ContextParts(recalls=agent not in TOOL_LESS_AGENT_NAMES)
    parts = blocks.parts
    append_required = blocks.append_required

    essentials = _v2_essentials
    if essentials is None:
        essentials = self._build_v2_essentials(
            memory_store,
            member=member,
            member_is_id=bool(execution_context and execution_context.member_id),
            project=project,
            workspace=workspace,
            blocks_reads=blocks_reads,
            context_groups=store_groups,
            member_template=execution_context.template_id if execution_context else "",
            steering_dirs=steering_dirs,
            desk_withheld=ctx._desk_withheld(execution_context, desk_member),
            provider_type=provider_type,
            dispatch_mounted=member_dispatch_mounted,
            loads_project_memory=loads_project_memory,
            own_library=is_told_of_own_library(execution_context),
            own_worker=is_own_worker_execution(execution_context),
            user_memory_loaded=user_memory_loaded,
            recalls=blocks.recalls,
            session_key=session_key or "",
        )

    # Minimal V1 is date/time + agent identity (~30-50k tokens less per cron
    # run). Private V2 also carries the full essential envelope.
    if minimal_context:
        parts.append(current_date_block())
        agent_label = current_agent or agent or "kirocrew"
        parts.append(f"[CURRENT AGENT] {agent_label}\n")
        if session_key:
            runtime = ctx._runtime_display_name(session_key, runtime_source)
            parts.append(_sections.runtime_head(runtime))
        parts.append("\n")
        # Minimal runs still render tool-call pills in the dashboard, so the
        # UI-language contract (chrome, not style) is kept; empty on "auto".
        from kiro_crew.config import load_memo

        _min_cfg = load_memo.memoized("context.config", ctx.KiroCrewConfig.load, lambda c: c)
        parts.append(language_part(_min_cfg, session_key, runtime_source))
        # A minimal run still calls Kiro Crew's tools, so it gets the same
        # naming and loading rule for its harness.
        parts.append(
            _tool_names.tool_names_block(
                provider_type, agent, session_key=session_key, spawns_forbidden=spawns_forbidden
            )
        )
        # A cron run can be asked which model it is too; nothing when no id came.
        parts.append(_sections.active_model_block(served_model))
        logger.debug(
            "Minimal session context: agent=%s, %d chars",
            agent_label,
            sum(len(p) for p in parts),
        )
        return "".join(parts) + essentials

    # The injection plan, not ``is_custom``, decides skills: a custom agent
    # with ``skill://`` resources, or one inheriting kiro-cli's default skill
    # trees, does get them. Computed once so the log and the skills block
    # below cannot disagree.
    inject_skills, skill_globs = ctx._skills_injection_plan(
        agent,
        is_cc=is_cc,
        project_dir=project,
        provider_type=provider_type,
        session_key=session_key,
    )
    if is_custom:
        logger.info(
            (
                "Custom agent %r: injecting memory/lessons/rules, %s"
                if keeps_stored
                else "Custom agent %r: injecting rules, no memory/lessons (spec opt-out), %s"
            ),
            agent,
            "injecting skills" if inject_skills else "skipping skills",
        )
    else:
        logger.debug("Building session context for kirocrew agent")

    # One monotonic checkpoint per section; flat marks, not nested timers,
    # leave the assembly flow unchanged.
    _marks: list[tuple[str, float]] = [("", time.monotonic())]

    def _mark(label: str) -> None:
        _marks.append((label, time.monotonic()))

    # Critical rules (diff rendering, OPTIONS buttons, absolute-path file
    # links): the built-in assistant's dashboard/Slack UI contracts, for ALL
    # providers including Claude Code. The dashboard renders input-box options
    # only from the [OPTIONS: ...] tag (dashboard/state_parts/slot_transcript.py
    # and the frontend AssistantMessage), so every backend must be told to emit it.
    #
    # A CUSTOM app agent can OPT OUT with ``includeCrewContext: false``: its own
    # system prompt defines its output contract, and these mandates on top
    # conflict with it and, on a safety-tuned model, read as prompt injection.
    # DEFAULT is to inject, even for a custom agent with no flag. The tags still
    # RENDER for any agent that emits them; the opt-out only stops MANDATING them.
    held = native_documents or {}
    if ctx._agent_includes_crew_context(agent):
        rules = ctx._critical_rules_for(
            session_key,
            runtime_source,
            agent=agent,
            provider_type=provider_type,
            held=held,
            agent_prompt=agent_prompt_block,
        )
        if _session_head.holds(held, _session_head.RULES_KEY, rules):
            blocks.charge_held(rules)
        else:
            append_required(rules)

    # Date/time for ALL agents.
    append_required(current_date_block())

    # Agent identity and runtime for ALL agents; without it the model may tell
    # a dashboard user to "go to the dashboard". The dispatcher's trusted
    # per-turn source wins; the session key is the fallback.
    agent_label = agent or "kirocrew"
    if session_key:
        runtime = ctx._runtime_display_name(session_key, runtime_source)
        # The same resolution that picks the critical-rules variant.
        append_required(
            _sections.runtime_identity_block(
                agent_label,
                runtime,
                person_reads=ctx._resolve_runtime_source(session_key, runtime_source)
                not in _sections.AGENT_READ_SOURCES,
            )
        )

    # How this harness names and loads an MCP tool; prompts and skills point
    # here instead of naming a loader. Required, not budgeted: without it a
    # worker's first ``work_brief`` call can fail and it never reports.
    tool_names = _tool_names.tool_names_block(
        provider_type, agent, session_key=session_key, spawns_forbidden=spawns_forbidden
    )
    if tool_names and _session_head.holds(held, _session_head.TOOL_NAMES_KEY, tool_names):
        blocks.charge_held(tool_names)
    elif tool_names:
        append_required(tool_names)

    # A chat Kiro Crew gave the two worker tools, while it is bound: what to call
    # first and when to report (``worker_tools``). Required, for the reason the
    # tool names are: without it the agent may never report. Empty for every
    # other session, and for one whose current start received no injected mount.
    from kiro_crew.worker_tools import work_item_note

    work_item = work_item_note(session_key)
    if work_item:
        append_required(work_item)

    # The model serving the session, on a harness whose own prompt names none.
    # Required, not budgeted: it is the one grounded answer to "which model are
    # you?", and without it the model answers from training priors.
    active_model = _sections.active_model_block(served_model)
    if active_model:
        append_required(active_model)

    from kiro_crew.config import load_memo

    # One config read per build, shared by every gate below.
    _cfg = load_memo.memoized("context.config", ctx.KiroCrewConfig.load, lambda c: c)

    # Config toggles (memory.inject_memory / memory.inject_lessons, under
    # memory.persistence_enabled) are applied here, the one method every
    # surface's context build passes through. [CONTEXT SCOPE] below still reads
    # the caller's ``context_groups``: its "Your parent withheld" text is about
    # a parent's per-spawn choice, not the operator's standing config.
    effective_groups = ctx._config_scoped_groups(store_groups, _cfg)

    # Crew-member operating mode: only for a member's pinned DM session, and
    # only where the backend can mount the session_* tools the block teaches.
    _mode_block = _member.operating_mode_part(
        _cfg,
        mode=mode,
        session_key=session_key,
        dispatch_mounted=member_dispatch_mounted,
        agent_label=agent_label,
    )
    if _mode_block:
        append_required(_mode_block)

    # Legacy member-DM identity. Private V2 has already derived its owner
    # from the memory binding and reserved its separate envelope. Four
    # layers with distinct ownership, in fixed precedence order (a layer
    # outranks everything injected below it):
    #   1. identity   — derived from the crew's own config, nobody hand-writes it
    #   2. behavior   — product-owned working protocol (the constant below)
    #   3. rules      — user-owned, stored under the gateway-only member-records/
    #                   directory so nothing the member runs can rewrite
    #                   its own safety boundary
    #   4. briefing   — member-owned working memory, agent-writable by design
    #
    # Ordering vs the operating-mode block above: that block is the
    # dispatch-capability mechanics from the per-session session_* mount
    # (product-owned, backend-gated) and reads first so the four layers —
    # including the user-owned rules — rank below product protocol, per
    # the earlier-outranks-later convention of this preamble.
    #
    # FRESH leg of the member lifecycle: reaching this line means a full
    # (non-minimal) session-start build — the minimal path early-returned
    # above — so the verdict comes from the same chokepoint every other
    # delivery branch consults (kiro_crew.members.member_turn_context).
    # Delivery enforces the rules gate: the section builder reads
    # [PERMANENT RULES] fresh and fails closed on an unreadable file.
    if (
        ctx.member_turn_context(member, ctx.MemberLifecycle.FRESH).deliver_section
        and not essentials
    ):
        _member_section = self._build_member_section(
            member,
            include_briefing=not blocks_reads,
            desk_withheld=ctx._desk_withheld(execution_context, desk_member),
            dispatch_mounted=member_dispatch_mounted,
            own_library=is_told_of_own_library(execution_context),
            own_worker=is_own_worker_execution(execution_context),
            session_key=session_key or "",
        )
        if _member_section:
            append_required(_member_section)
    _mark("member")

    # UI language: a rendering contract like [RUNTIME], naming the language of
    # the chrome around tool calls. Empty unless the user picked one.
    append_required(language_part(_cfg, session_key, runtime_source))
    _mark("preamble")

    # Name any group the parent withheld, before the sections themselves, so
    # the sub-agent reads the scope as framing rather than discovering a gap.
    append_required(ctx._build_context_scope_section(context_groups))

    for label, part in orientation_parts(
        _cfg,
        agent=agent,
        workspace=workspace,
        context_groups=context_groups,
        store_groups=store_groups,
    ):
        parts.append(part)
        _mark(label)

    # Discovery is bounded by default. The legacy setting may request a
    # ranked index, but neither value expands the shared background budget.
    lazy_skills = bool(getattr(_cfg.skills, "lazy_load", False))
    max_context_chars = caps.max_context

    # Steering files from agent config resources: only on a harness that reads
    # no agent ``resources`` (Claude Code, Codex, OpenCode, Pi), since kiro-cli loads them
    # natively. The gate is shared with post-compaction re-injection.
    steering_ctx = _inclusion.steering_resources_part(
        agent=agent,
        provider_type=provider_type,
        essentials=essentials,
        context_groups=context_groups,
        project=project,
        steering_off=steering_off,
        loads_project_memory=loads_project_memory,
        user_memory_loaded=user_memory_loaded,
    )
    if steering_ctx:
        append_required(
            "[Steering resources]\n" + steering_ctx + "\n[End of steering resources]\n\n"
        )
    # Folder-inherited steering is NOT appended here. Its frame is in
    # ``_STRUCTURAL_MARKER_RES`` (a forged copy in a channel message or a
    # steering body must not read as operator-selected folder rules), and
    # the caller scrubs this whole tail with _neutralize_structural_markers,
    # so a genuine section placed here would be erased along with any
    # forgery. ``build_message`` mints it right after that scrub, gated on
    # the same conditions (non-member chat, project context group, not a
    # minimal/slim run); member chats carry it inside the essentials
    # envelope built above.
    _mark("steering")

    # Thread history, highest priority: LLM-compressed when available, else
    # truncated. CC needs it too, since a new CC subprocess has no history.
    if session_key and self.conversation_log and not resumed:
        _history_header = (
            "[THREAD CONVERSATION HISTORY — this is the PRIMARY context.\n"
            "When the user says 'just now', 'earlier', 'the task', 'try again', "
            "or refers to something discussed — ALWAYS look here first. "
            "Do NOT say 'there is no previous context' if content exists below. "
            "Do NOT re-execute past actions unprompted.]\n"
        )
        if compressed_history:

            with ctx.redaction_seams.output_seam(ctx.redaction_seams.ACP_PROMPT):
                compressed_history, _ = ctx.redact_credentials(compressed_history)
            compressed_history = ctx._MODE_IDENTITY_RE.sub("", compressed_history)
            logger.info(
                "build_session_context: session_key=%s LLM-compressed " "history (%d chars)",
                session_key,
                len(compressed_history),
            )
            parts.append(_history_header + compressed_history + "\n[End of thread history]\n\n")
        elif compressed_history is None:
            recent = ctx._recall_rows(
                self.conversation_log,
                session_key,
                conv_max=ctx._RECALL_FALLBACK_MAX_ROWS,
                exclude_last_n=exclude_last_n,
            )
            logger.info(
                "build_session_context: session_key=%s resumed=%s "
                "conv_log_entries=%d (fallback truncation)",
                session_key,
                resumed,
                len(recent),
            )
            if recent:
                history_block = _replay.thread_history_text(recent, caps)
                if history_block:
                    with ctx.redaction_seams.output_seam(ctx.redaction_seams.ACP_PROMPT):
                        history_block, _ = ctx.redact_credentials(history_block)
                    parts.append(_history_header + history_block + "\n[End of thread history]\n\n")
    elif session_key and resumed:
        logger.info(
            "build_session_context: session_key=%s RESUMED — "
            "skipping thread history (kiro-cli has native history)",
            session_key,
        )
    _mark("thread_history")

    # Tell the model which recent turns the user cancelled.
    if session_key and self.conversation_log:
        _stop_notes = ctx._build_stop_event_notes(self.conversation_log, session_key)
        if _stop_notes:
            append_required(_stop_notes)
    _mark("stop_notes")

    # Memory and lessons go to ALL agents, custom included, unless the agent's
    # spec opted out (``store_groups`` above); temporary sessions skip memory
    # reads. Store and workspace are separate arguments, not one key: they are
    # separate namespaces, and one key would let store "acme" and workspace
    # "acme" share a cache slot.
    from kiro_crew.member_essential_context import member_context_identity  # noqa: F811

    private = bool(
        member_context_identity(
            member, member_is_id=bool(execution_context and execution_context.member_id)
        )[0]
    )
    # Which memory answers: Crew's own (the path below, unchanged) or a provider
    # that replaces it. ``route_for`` is the only selection point
    # (``kiro_crew.memory_provider``); on a default config it answers builtin
    # without reading anything.
    from kiro_crew.memory_provider import chokepoints as _memory_provider

    # A read-blocked (temporary) build reads no memory at all, so it asks nothing.
    memory_route = (
        _memory_provider.BUILTIN_ROUTE
        if blocks_reads
        else _memory_provider.session_route(memory_store, session_key)
    )
    # Test recall's preview (``session_start_store_preview``) runs these same
    # route helpers, so the two cannot take different branches.
    memory, member_vectors, activity_ranked, provider_lesson_span = (
        _store_admission.routed_memory_parts(
            self,
            blocks,
            memory_route,
            private=private,
            blocks_reads=blocks_reads,
            effective_groups=effective_groups,
            workspace=workspace,
            memory_store=memory_store,
            session_key=session_key,
            execution_context=execution_context,
            project=project,
            caps=caps,
            essentials=essentials,
            cfg=_cfg,
            query_text=query_text,
        )
    )
    _mark("memory")

    # Skills. Three cases, in precedence order:
    #
    # 1. The template maps skills via ``skill://`` resources: kiro-cli loads
    #    them itself with ``--agent``, so only the CC backend gets the mapped
    #    set from Kiro Crew, scoped by ``only=``.
    # 2. No mapping + the kirocrew agent -> bounded discovery and project bodies.
    # 3. No mapping + a custom agent -> on kiro-cli, the skill trees it
    #    inherits (kiro-cli's own inheritance is off on native launches);
    #    elsewhere nothing.
    #
    # The loader injects a usage-ranked top-K of on-demand skills (plus
    # always:true pinned) and leaves the tail to skill_search. The plan comes
    # from the section top; build_message's post-compaction re-injection
    # shares it.
    if inject_skills:
        required_skills, skills_ctx = _inclusion.skill_parts(
            self,
            globs=skill_globs,
            project=project,
            caps=caps,
            lazy_skills=lazy_skills,
            provider_type=provider_type,
            agent=agent,
            session_key=session_key,
        )
        for required_skill in required_skills:
            append_required(required_skill)
        if skills_ctx:
            # The index is bounded by its own allowance (``caps.skills``, applied
            # by the loader), not by the pool: a large skill library must not
            # crowd the memory blocks out, and the memory blocks must not hide
            # skill names. Pinned bodies above stay pooled, as before.
            blocks.append_authored(skills_ctx)
    _mark("skills")

    # Lessons: injected for ALL agents (skipped for temporary sessions), gated
    # by the same project scope the skill loader applies; the store that
    # answers is chosen by population, not by what a render returned.
    lessons_renderer, lessons_part_index = _store_admission.session_lessons_part(
        self,
        blocks,
        memory=memory,
        member_vectors=member_vectors,
        activity_ranked=activity_ranked,
        effective_groups=effective_groups,
        workspace=workspace,
        memory_store=memory_store,
        project=project,
        caps=caps,
        essentials=essentials,
        query_text=query_text,
    )
    # V2 essential rules are query-free; V1 retains its query-ranked lessons.
    if memory_route.replaces:
        lessons_part_index = provider_lesson_span.rules_index
    # A read-only provider adds one background block after Crew's own blocks.
    _store_admission.augment_memory_part(
        blocks,
        memory_route,
        blocks_reads=blocks_reads,
        effective_groups=effective_groups,
        memory_store=memory_store,
        session_key=session_key,
        execution_context=execution_context,
        project=project,
        caps=caps,
        query_text=query_text,
    )
    _mark("lessons")

    # Source snippets may exist only in this conversation's log, not in the
    # vector index. Retain that already-bounded base projection verbatim.
    # Not after a conversation reset (``/clear``, Reset conversation): the
    # snippets are this same session's turns from before the reset, and quoting
    # them hands the fresh conversation exactly what the user asked it to forget.
    if (
        session_key
        and self.conversation_log
        and not blocks_reads
        and not conversation_reset
        and ctx._group_included(effective_groups, ctx.CONTEXT_GROUP_MEMORY)
    ):
        provenance = self.conversation_log.recent_with_provenance(
            session_key, exclude_last_n=exclude_last_n
        )
        if provenance:
            append_required(
                "## Recent Session Context\n"
                + "\n".join(
                    f"- [thread {p['source_thread']}, {p['ts'][:16]}] {p['snippet']}"
                    for p in provenance
                )
                + "\n\n"
            )
    _mark("provenance")

    # If a later protected block consumed part of the model-safe allowance,
    # re-render lessons against the exact remaining room. Preferences,
    # identity, and safety rules are never sliced to make space.
    protected_chars = _store_admission.refit_lessons(
        blocks,
        essentials=essentials,
        caps=caps,
        renderer=lessons_renderer,
        part_index=lessons_part_index,
    )
    if session_key and _cfg.memory.inject_lessons_per_turn != "off":
        # The block as sent, after any trim: per-message lessons skip what it holds.
        self._remember_startup_lessons(
            session_key,
            parts[lessons_part_index] if lessons_part_index is not None else "",
            shadow=_cfg.memory.inject_lessons_per_turn == "shadow",
        )

    # Admit background as whole source blocks, never by slicing the joined
    # prompt. Protected rules/preferences are outside this discretionary pool.
    context = _budgets.admit_background(
        blocks,
        protected_chars=protected_chars,
        max_context_chars=max_context_chars,
        caps=caps,
        compressed_history=compressed_history,
    )

    if essentials:
        prefix = next(
            (r for r in ctx._CRITICAL_RULES_VARIANTS if context.startswith(r)),
            "",
        )
        context = prefix + essentials + context[len(prefix) :]

    logger.debug(
        "Session context: agent=%s, custom=%s, %d chars",
        agent or "kirocrew",
        is_custom,
        len(context),
    )
    _mark("finalize")
    _emit_context_section_timings(
        _marks,
        scope="build_session_context",
        is_custom=bool(is_custom),
        total_chars=len(context),
    )
    return context
