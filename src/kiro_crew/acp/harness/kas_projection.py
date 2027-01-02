"""The KAS session projection of one session start, as a function of its inputs.

:meth:`KasHarness.session_extras` builds the agent batch a KAS ``session/new``
carries: the spec, its fork and freshness gates, the app and sub-agent targets, the
MCP and skill scopes and every withholding, refusal and notice. Every input this
needs is on :class:`ProjectionRequest` and every output on :class:`ProjectionResult`;
the harness runs it in a worker thread of the gateway.

Names are read off :mod:`kiro_crew.acp.harness.kas` at call time, so a patch of a
name there reaches this function as it did when the body lived in that module.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew.edition_locks import runtime_fabric_on


@dataclass(frozen=True)
class ProjectionRequest:
    """Everything one projection reads that is not on disk."""

    agent: str
    work_dir: Any
    mcp_gateway_overlay: Any
    member_dispatch: bool
    crew_panel: bool
    session_key: str
    worker_stub_names: frozenset[str] | None
    engine_features: frozenset[str]
    session_cwd: Any
    ssh_auth_sock_forwarded: bool
    governance_app: str | None
    remote_workspace: bool
    session_head_sent: bool
    spawn_sandbox_mode: Any
    #: The session's ``(selection, bare)`` (``worker_mcp_selection.session_scope``),
    #: read on the event loop before the build; ``(None, False)`` for none.
    mcp_scope: tuple[tuple[str, ...] | None, bool] = (None, False)
    #: Whether the engine starts none of its own MCP servers for this session yet
    #: (``acp.engine_native_leave.deferred``): fabric only.
    engine_native_deferred: bool = False
    #: Whether this session's Crew pointers reach the registry loopback site
    #: (``kas_registry_loopback.harness_marks_pointers``), read off the harness.
    marks_pointers: bool = False
    #: The run's required harness guarantee (``required_harness.session_pick``), or None.
    required: Any = None
    #: Off, the harness: the build reads the two fields above off it where main did.
    harness: Any = None


class ProjectionResult(NamedTuple):
    """What :func:`project` returns, in the order ``session_extras`` unpacks it."""

    custom_agents: list[dict[str, Any]]
    snapshot: Any
    managed: dict[str, Any]
    apps: dict[str, dict[str, Any]]
    withdrawn: frozenset[str]
    notice: str
    shell_refused: str
    #: Whether a line of *notice* names a tool that was refused or withheld.
    names_refusal: bool
    helper_parent: str
    prereg_clients: dict[str, str]
    held: tuple[tuple[str, str], ...] = ()
    #: A required run's projected tool list, for the sent-entry check
    #: ``session_extras`` runs on the finished batch; ``None`` for any other run.
    sent_tools: Any = None


def project(req: ProjectionRequest) -> ProjectionResult:
    """Build *req*'s KAS agent batch. Blocking: run it in a worker thread."""
    from kiro_crew.acp.harness import kas as _k
    from kiro_crew.acp.session_handle import AcpAgentUnavailable, AcpRuntimeError

    agent = req.agent
    work_dir = req.work_dir
    mcp_gateway_overlay = req.mcp_gateway_overlay
    member_dispatch = req.member_dispatch
    crew_panel = req.crew_panel
    session_key = req.session_key
    worker_stub_names = req.worker_stub_names
    engine_features = req.engine_features
    session_cwd = req.session_cwd
    ssh_auth_sock_forwarded = req.ssh_auth_sock_forwarded
    governance_app = req.governance_app
    remote_workspace = req.remote_workspace
    live = req if req.harness is None else req.harness
    ACP_BACKEND_KAS = _k.ACP_BACKEND_KAS  # harness-ok: kas.py's binding, read for its patches
    LITE_AGENT_FILENAME = _k.LITE_AGENT_FILENAME
    MATE_WORKER_AGENT = _k.MATE_WORKER_AGENT
    PROVIDER_LABEL_KAS = _k.PROVIDER_LABEL_KAS
    ParentLimitsUnreadable = _k.ParentLimitsUnreadable
    _excluding_switched_off = _k._excluding_switched_off
    _kiro_cli_builtin_reason = _k._kiro_cli_builtin_reason
    _missing_agent_reason = _k._missing_agent_reason
    _skill_scope = _k._skill_scope
    as_subagent_parent = _k.as_subagent_parent
    folder_hook_checkout = _k.folder_hook_checkout
    agent_mod = _k.agent_mod
    deny_refused_targets = _k.deny_refused_targets
    excluded_whole = _k.excluded_whole
    founding_grants_spec = _k.founding_grants_spec
    hold_to_parents = _k.hold_to_parents
    inheritance_off_notice = _k.inheritance_off_notice
    kas_agents_mod = _k.kas_agents_mod
    kas_globs = _k.kas_globs
    legacy_mcp_json = _k.legacy_mcp_json
    limit_to_founders = _k.limit_to_founders
    logger = _k.logger
    mate_worker_projection = _k.mate_worker_projection
    muted_stubs = _k.muted_stubs
    name_left_out = _k.name_left_out
    native_batch = _k.native_batch
    note_spawn_instead = _k.note_spawn_instead
    partial = _k.partial
    paths_mod = _k.paths_mod
    project_subagent_targets = _k.project_subagent_targets
    prompt_unread_notice = _k.prompt_unread_notice
    with_managed_stub = _k.with_managed_stub
    with_rendered_prompt = _k.with_rendered_prompt
    resolve_app_identity_launches = _k.resolve_app_identity_launches
    resolve_projected_spec = _k.resolve_projected_spec
    sandbox_mod = _k.sandbox_mod
    session_head = _k.session_head
    session_mcp_disabled_servers = _k.session_mcp_disabled_servers
    session_mcp_disabled_tools = _k.session_mcp_disabled_tools
    session_projects_folder_hooks = _k.session_projects_folder_hooks
    session_servers_mod = _k.session_servers_mod
    names_withheld_server = _k.names_withheld_server
    shell_refused_notice = _k.shell_refused_notice
    worker_shell_refused_notice = _k.worker_shell_refused_notice
    stamp_with_env_shadows = _k.stamp_with_env_shadows
    unmatched_disabled_globs = _k.unmatched_disabled_globs
    unmatched_globs_notice = _k.unmatched_globs_notice
    use_aws_notice = _k.use_aws_notice
    with_kas_steering = _k.with_kas_steering
    with_member_goal_tools = _k.with_member_goal_tools
    with_switched_off_tools = _k.with_switched_off_tools
    withdrawn_worker_stubs = _k.withdrawn_worker_stubs
    withheld_credentials_notice = _k.withheld_credentials_notice
    withheld_servers = _k.withheld_servers
    without_subagent_refused_servers = _k.without_subagent_refused_servers
    without_subagent_dead_tools = _k.without_subagent_dead_tools
    MATE_SERVER = _k.MATE_SERVER
    session_uses_mate_tools = _k.session_uses_mate_tools
    without_idle_mate_server = _k.without_idle_mate_server
    from kiro_crew import required_harness

    required = req.required
    # Filled by the projection of the session's own agent.
    prereg_clients: dict[str, str] = {}
    helper_for: list[str] = []
    agent_mod.require_fork_governance(agent, work_dir)
    try:
        agent_mod.ensure_agent_materialized(agent)
    except Exception:
        logger.warning("pre-session agent materialization failed for %r", agent, exc_info=True)
    # OUTSIDE that handler, deliberately. The materialization above is
    # best-effort -- a missing default spec costs a set_mode fallback -- but a
    # STALE derived spec is the hazard itself, so its refusal must abort the
    # session the way ``require_fork_governance`` above does. Inside the block
    # the broad ``except`` would log the refusal and project the stale spec.
    try:
        snapshot = agent_mod.require_fresh_derived_spec(agent, work_dir)
    except agent_mod.DerivedSpecStale as exc:
        raise AcpRuntimeError(str(exc)) from exc
    # The spec the projection runs on comes from the GATE for a derived agent, so
    # this path reads the file ZERO times. A read placed here instead would be a
    # second observation of a file the gate had already finished with, however
    # tight the sequence looks, and a revocation landing between the two would
    # reach the session as its whole tool surface as though it had been checked.
    # No lock closes that -- both halves are this process's own reads -- so the
    # second read is removed rather than re-verified. Every other agent mirrors
    # nothing, has no snapshot, and is resolved nearest-first here.
    agents_dir = paths_mod.kiro_agents_dir()
    spec_notices: list[str] = []
    # The lines among them that say the agent's own file refuses the shell.
    shell_refused: list[str] = []
    # The keys a folder's own agent file set that this session does not take.
    keys_dropped: list[str] = []
    # A session bound to an app's own agent projects that app's registered
    # file, read by its path, as it starts (an unattended task's as judged); a
    # bound file that is gone refuses the session instead of falling back to a
    # checkout's spec of the same name.
    from kiro_crew.apps.agent_launch import AppAgentLaunchError, read_bound_app_spec

    try:
        bound = read_bound_app_spec(session_key, agent, at_spawn=True)
    except AppAgentLaunchError as exc:
        raise AcpAgentUnavailable(exc.detail, agent=agent) from exc
    if snapshot is not None and snapshot.spec is not None:
        spec, prompt_dir = snapshot.spec, agents_dir
    elif bound is not None:
        spec, prompt_dir = bound, agents_dir
        if runtime_fabric_on() and required is None:  # its spec check refuses the loader
            from kiro_crew.acp.kas_app_loader import with_app_tool_search_loader  # noqa: PLC0415

            spec = with_app_tool_search_loader(agent, spec, bound=True)
        # No file to name: the app's line names the app instead.
        shell_refused.append(shell_refused_notice(agent, spec, None))
    else:
        kas_agents_mod.refuse_held_spec(paths_mod.spec_dir_for(agent, agents_dir), agent)
        read_from: list[Path] = []
        try:
            spec, prompt_dir = resolve_projected_spec(
                agents_dir,
                agent,
                # The session's own folder, the one Crew fires its folder
                # agent's hooks from (``spec_hooks.kas_hook_checkout``), so a
                # sub-agent in another folder projects that folder's choice.
                session_cwd or work_dir,
                spec_notices,
                project_hooks=session_projects_folder_hooks(session_key),
                read_from=read_from,
                keys_dropped=keys_dropped,
                app_loader=required is None,
            )
        except kas_agents_mod.KasAgentSpecAbsent as exc:
            # Nothing defines the agent, so name what removed it (an app
            # switched off, usually) and the fix, rather than a file open
            # that failed. Still a refusal: there is no spec to run. A
            # kiro-cli built-in no app declares gets its own reason.
            from kiro_crew.apps.manager import owning_app_for_agent
            from kiro_crew.config.loader_snapshots import KIRO_CLI_BUILTIN_AGENTS

            if agent in KIRO_CLI_BUILTIN_AGENTS and owning_app_for_agent(agent) is None:
                reason = _kiro_cli_builtin_reason(agent)
            else:
                reason = _missing_agent_reason(agent, session_key)
            raise AcpAgentUnavailable(reason, agent=agent) from exc
        # The file the read took, so the line names that file and no other.
        spec_file = read_from[0] if read_from else None
        shell_refused.append(shell_refused_notice(agent, spec, spec_file))
    spec_notices.extend(n for n in shell_refused if n)
    # Preview on, a sub-agent run: approved as the chat that founded it is.
    spec, founding = founding_grants_spec(
        spec, agent, session_key, spec_notices, session_cwd or work_dir
    )
    if agent == MATE_WORKER_AGENT:
        # A crewmate's worker: its source base plus that crewmate's own
        # additions, governed as one spec, with its prompt as literal
        # text that anchors to no directory.
        from kiro_crew.mate_worker import WorkerKitUnreadable

        try:
            # The kit follows this start's mount, so a load that mounts no
            # session control (the re-inject of a worker that started plain)
            # carries no conductor verbs either.
            spec = mate_worker_projection(spec, prompt_dir, session_key, mounted=member_dispatch)
        except WorkerKitUnreadable as exc:
            # Refused, never the bare base: what could not be read may
            # hold the crewmate's own limits.
            raise AcpAgentUnavailable(str(exc), agent=agent) from exc
        worker_line = worker_shell_refused_notice(spec, session_key)
        shell_refused.append(worker_line)
        spec_notices.extend(n for n in (worker_line,) if n)
    else:
        from kiro_crew.bot_chat_app_tools import carries_app_tools

        if carries_app_tools(agent, session_key, ACP_BACKEND_KAS):
            # A Bot's own chat: the shared conductor plus the app servers its
            # owner turned on for THIS Bot (``bot_chat_app_tools``), per
            # session. Added before the held limits so they cover these too.
            from kiro_crew.channel_host.bot_grant import bot_chat_spec

            spec = bot_chat_spec(spec, session_key)
        else:
            # A Bot's own chat on another agent (the reserved default member,
            # a Bot bound to an agent of the owner's own) still answers the
            # channels given to it; any other session's spec is unchanged.
            from kiro_crew.channel_host.bot_grant import granted_chat_spec

            spec = granted_chat_spec(spec, session_key)
        # A child a Bot started runs under the Bot's identity: its held
        # limits ask here too (the worker's are applied in its own merge).
        from kiro_crew.mate_held_rules import HeldLimitsNotApplied, held_child_spec

        try:
            spec = held_child_spec(spec, session_key)
        except HeldLimitsNotApplied as exc:
            # Refused, never started with its full pre-approvals.
            raise AcpAgentUnavailable(str(exc), agent=agent) from exc
    if runtime_fabric_on():
        # A conductor's ``mcp_servers`` on this session's record (``worker_mcp_selection``).
        from kiro_crew.worker_mcp_selection import narrowed_spec  # noqa: PLC0415

        spec = narrowed_spec(spec, *req.mcp_scope)
    # KAS loads workspace steering itself, honouring each file's inclusion, from
    # the session's own folder (a subagent's may differ from the runtime's).
    steering_dir = session_cwd or work_dir
    spec = with_kas_steering(spec, steering_dir)
    # A Bot's own chat on an agent of the user's: goals are set there.
    spec = with_member_goal_tools(spec, agent, session_key)
    # And the default agent does not start kirocrew-mate on a session no tool
    # of it answers: only a Bot's own thread (``session_uses_mate_tools``).
    # Dropped from the spec here, before the projection, so neither the
    # session agent's entry nor a sub-agent target's subtraction names it;
    # its pooled stub is withdrawn below.
    spec = without_idle_mate_server(spec, agent, session_key)
    spec_notices.extend(
        n for n in (inheritance_off_notice(steering_dir), use_aws_notice(agent, spec)) if n
    )
    try:
        # A session-injected server outranks an agent-declared one, so
        # declaring both is a double registration. Only the caller holds
        # the overlay that answers which servers those are.
        stubbed = session_servers_mod.injection_server_names(
            mcp_gateway_overlay,
            agent,
            # Deliberately UNSCOPED. A checkout spec of this name never
            # sets the servers: those stay the user-level spec's
            # (``resolve_projected_spec``). Handing the
            # checkout to a name-keyed lookup over that same user-level
            # directory would collapse this set to empty, project the
            # user-level servers un-subtracted, and run them outside the
            # broker: no pool, no caller-identity attribution, no
            # governance. ``agent_sdk.backends.overlay_project_scope``
            # answers ``{}`` for this host on the injection half for
            # the same reason.
            work_dir=None,
        )
    except Exception:
        # Empty is the SAFE direction: it declares a stubbed server twice
        # (the injection still wins) rather than withholding one nothing
        # else will supply.
        logger.debug(
            "stubbed-server lookup failed for %r; projecting every declared server",
            agent,
            exc_info=True,
        )
        stubbed = frozenset()
        by_name_read = False
    else:
        by_name_read = True
    # Crew's added stubs sit apart in the overlay, so the by-name lookup
    # above does not name them; the names ``session/new`` carries do
    # (``runtime_session_setup._kas_lookup_keys``), handed in below.
    by_name = frozenset(stubbed)
    # The MCP config scopes, read once for this whole projection: the worker
    # withdrawal, the agent block and the declared names all answer from it.
    from kiro_crew import mcp_cleanup

    scope_muted = mcp_cleanup.mcp_scope_muted_aliases()
    withdrawn: frozenset[str] = frozenset()
    # The worker stubs withdrawn below, the only withdrawal recorded as one.
    worker_withdrawn: frozenset[str] = frozenset()
    if worker_stub_names is not None and agent == MATE_WORKER_AGENT:
        # A crewmate's worker: the names of the stubs its session/new
        # carries, from the caller's one overlay lookup
        # (``runtime_session_setup._kas_worker_stub_names``). Asking the
        # overlay again, by name or by session, could answer differently
        # and leave a server on neither side.
        stubbed = worker_stub_names
        # The worker spec above was read AFTER those stubs were picked,
        # so a server muted or removed in between is withdrawn from the
        # session-level array too: this payload is the later reading.
        withdrawn = withdrawn_worker_stubs(spec, worker_stub_names, scope_muted=scope_muted)
        worker_withdrawn = withdrawn
    elif agent == Path(LITE_AGENT_FILENAME).stem:
        # The background helper mounts nothing, so every stub its spec does
        # not mount unmuted is withdrawn: its stubs are looked up by name
        # from the file on disk, which may carry an entry the spec sent, Crew's
        # own template, leaves out (``resolve_projected_spec``). Judged against the names
        # ``session/new`` carries when the caller captured them.
        if worker_stub_names is not None:
            stubbed = worker_stub_names
        withdrawn = withdrawn_worker_stubs(spec, stubbed, scope_muted=scope_muted)
    else:
        # The names ``session/new`` carries, when the caller captured them:
        # the boot's first overlay rewrite can land between its lookup and
        # the one above, which would then withhold servers the session is
        # never handed.
        if worker_stub_names is not None:
            stubbed = worker_stub_names
        # A server this spec declares muted (a checkout's switch-off,
        # ``_with_project_switch_offs``) is withdrawn from the session-level
        # array too, or its broker stub would still mount it.
        withdrawn = muted_stubs(spec, stubbed)
        # The handed Crew stubs were picked on an earlier read of the spec.
        # One Crew does not add to the spec consumed here (the author
        # declares their own entry) is withdrawn, so that entry runs as
        # written; so is one a config scope mutes now.
        from kiro_crew.acp.default_crew_servers import (
            DEFAULT_CREW_SERVERS,
            crew_added_servers,
        )

        # Without the by-name read a handed Crew name cannot be told from
        # an ordinary stub, so nothing is withdrawn (a double declaration
        # rather than a server outside the broker).
        handed_crew = (frozenset(stubbed) & frozenset(DEFAULT_CREW_SERVERS)) - by_name
        if handed_crew and by_name_read:
            from kiro_crew.mcp_utils import mcp_server_alias

            added_now = frozenset(crew_added_servers(agent, spec))
            gone = {
                n for n in handed_crew if n not in added_now or mcp_server_alias(n) in scope_muted
            } - withdrawn
            stubbed = frozenset(stubbed) - gone
            withdrawn = frozenset(withdrawn) | gone
    if MATE_SERVER in stubbed and not session_uses_mate_tools(agent, session_key):
        # Its pooled stub would mount the server the spec above dropped, so it
        # is withdrawn from the session-level array as a muted one is.
        stubbed = frozenset(stubbed) - {MATE_SERVER}
        withdrawn = frozenset(withdrawn) | {MATE_SERVER}
    if member_dispatch:
        # The member's dashboard server arrives as a session-level entry
        # too, so it joins the subtraction set for the same reason: an
        # identity-less spec declaration could otherwise shadow the
        # member-keyed entry.
        from kiro_crew.members import MEMBER_DISPATCH_SERVER

        stubbed = frozenset(stubbed) | {MEMBER_DISPATCH_SERVER}
    if crew_panel:
        # And the panel server, for the same reason on the same path.
        from kiro_crew.members import MEMBER_PANEL_SERVER

        stubbed = frozenset(stubbed) | {MEMBER_PANEL_SERVER}
    # The snapshot travels WITH the payload it built. This payload is where the
    # spec is CONSUMED on this host -- ``set_mode`` activates what is already
    # registered and reads nothing -- so the check that proves the consumed spec
    # did not change has to compare against this snapshot rather than against a
    # fresh read of the file.
    withheld: kas_agents_mod.WithheldOut = {}
    # The session's own agent only: a sub-agent target's drops are not its.
    dropped: dict[str, str] = {}
    prompt_unread: list[Path] = []
    # Set when a skill is held back for the user, which its sub-agents would lose.
    took: list[str] = []
    scope_rules, skill_copies = _skill_scope(
        agent,
        spec,
        prompt_dir,
        work_dir,
        spec_notices,
        session_dir=req.session_cwd,
        took_out=took,
    )
    if required is not None:
        # The spec rules again, on the spec object this session projects: an
        # edit to the agent file since the spawn check cannot widen the run.
        try:
            required_harness.check_session_spec(spec)
        except required_harness.RequiredHarnessUnavailable as exc:
            raise AcpRuntimeError(str(exc)) from None
    projected = spec
    if skill_copies:
        # Crew's own copies of the spec's skills, not a widening of the
        # spec: each stands in for a skill already in its scope.
        declared = spec.get("resources")
        kept = declared if isinstance(declared, list) else []
        projected = {**spec, "resources": [*kept, *skill_copies]}
    # The verdict the engine's own sandbox wrap applied, re-judged here
    # (off the loop) on the tier it was spawned under: a floor raised or a
    # consent revoked since must not reach new servers. The AND only drops.
    forward_ssh_auth_sock = bool(
        ssh_auth_sock_forwarded
        and live.spawn_sandbox_mode is not None
        and sandbox_mod._forward_ssh_auth_sock(live.spawn_sandbox_mode, ())
    )
    custom_agents = kas_agents_mod.build_kas_custom_agents(
        prompt_dir,
        agent,
        projected,
        stub_server_names=stubbed,
        member_dispatch=member_dispatch,
        crew_panel=crew_panel,
        session_key=session_key,
        skill_scope_rules=scope_rules,
        withheld_out=withheld,
        dropped_out=dropped,
        prompt_unread_out=prompt_unread,
        engine_features=engine_features,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        governance_app=governance_app,
        scope_muted=scope_muted,
        prereg_out=prereg_clients,
        # The folder whose own .kiro/hooks files the session fires
        # (``spec_hooks.kas_hook_checkout``); none for a scheduled turn's batch.
        hook_checkout=folder_hook_checkout(session_cwd or work_dir, session_key),
    )
    from kiro_crew.bot_chat_app_tools import carries_app_tools

    if carries_app_tools(agent, session_key, ACP_BACKEND_KAS):
        # A Bot's own chat: settle its app-server record from what this
        # projection really declares, after every withholding above.
        from kiro_crew.acp.harness.kas_bot_chat import settle_bot_chat_projection

        custom_agents = settle_bot_chat_projection(session_key, custom_agents)
    if agent == MATE_WORKER_AGENT:
        # A Bot's worker: the `deniedCommands` entries nobody can judge
        # hold its shell at the gate, whatever its Bot's Permissions.
        from kiro_crew.acp.kas_spec_denies import with_unjudged_denies

        custom_agents = with_unjudged_denies(custom_agents, agent, spec)
    # Every per-tool switch, the global settings file's included: the spec
    # rebuild never copies one onto Crew's own servers. Read here, off the loop.
    switched_off = session_mcp_disabled_tools(agent, spec=spec)
    custom_agents = with_switched_off_tools(custom_agents, switched_off)
    # A server the spec mutes whole (a checkout's switch-off included) is
    # excluded as ``@server`` too, as a sub-agent target's is, so a copy of
    # the name from the settings file or ``mcp.json`` does not reach it.
    muted = session_mcp_disabled_servers(spec, None)
    custom_agents = [
        (_excluding_switched_off(a, muted) if isinstance(a, dict) and a.get("id") == agent else a)
        for a in custom_agents
    ]
    # Each carried glob KAS cannot match (spec, global settings, and the
    # mcp.json servers the stamp adds): its server still runs, so say so.
    unmatched = {pair for pair in switched_off if kas_globs(pair[1]) is None}
    unmatched.update(unmatched_disabled_globs(projected.get("mcpServers")))
    registry_files: set[str] = set()
    # The mcp.json / cli.json reads the wire envelope finishes the block
    # from, read here off the loop and beside the session's own directory.
    # Before the parents' and founders' limits below, so those reach the
    # settings-file servers Kiro Crew launches for their ``${env:NAME}``.
    custom_agents = stamp_with_env_shadows(
        custom_agents,
        agent,
        spec,
        session_cwd or work_dir,
        # Called for every session so the first one records the list; only
        # a user-level spec can be on it, since a checkout's spec of the
        # same name is not the file that was recorded.
        legacy_mcp_json=legacy_mcp_json(agent, agents_dir, spec) and prompt_dir == agents_dir,
        notices=spec_notices,
        unmatched=unmatched,
        registry_out=registry_files,
        stub_server_names=stubbed,
        session_key=session_key,
        engine_features=engine_features,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        scope_muted=scope_muted,
    )
    # A server KAS does not start at all (muted in the spec, so never
    # declared, or an mcp.json server the agent does not load) needs no
    # word on its tools.
    not_started = set(session_mcp_disabled_servers(spec, None)).union(
        *(excluded_whole(a) for a in custom_agents if isinstance(a, dict))
    )
    line = unmatched_globs_notice(sorted(p for p in unmatched if p[0] not in not_started))
    if line:
        spec_notices.append(line)
    # The agents its sub-agent tool may name: KAS resolves that name only
    # in the session's registry, which keeps no kiro-cli spec from disk.
    # A stub withdrawn above is off the session-level array, so a target
    # that enables that server keeps its own declaration of it.
    gated: set[str] = set()
    refused: set[str] = set()
    refused_why: dict[str, str] = {}
    project_targets = partial(
        project_subagent_targets,
        agent,
        spec,
        custom_agents,
        work_dir,
        stub_server_names=stubbed - withdrawn,
        session_key=session_key,
        withheld_out=withheld,
        engine_features=engine_features,
        settings_dir=session_cwd or work_dir,
        forward_ssh_auth_sock=forward_ssh_auth_sock,
        scope_muted=scope_muted,
        folder_gated_out=gated,
        refused_out=refused,
        refused_why=refused_why,
    )
    targets, targets_notice = project_targets()
    # A refused target the engine could still load from disk is denied, so
    # the refusal the notice names holds.
    listed = frozenset(refused)
    custom_agents = native_batch(
        deny_refused_targets(custom_agents, agent, listed, refused_why),
        targets,
        agent=agent,
        session_key=session_key,
        member_dispatch=member_dispatch,
        crew_panel=crew_panel,
        agents_dir=agents_dir,
        work_dir=work_dir,
        stub_server_names=stubbed - withdrawn,
        settings_dir=session_cwd or work_dir,
        notices=spec_notices,
        parent_spec=spec,
        spec_dir=prompt_dir,
        remote_workspace=remote_workspace,
        mounted_out=helper_for,
        # The same projection, for the person's own agents: called only
        # once the default agent's engine mount is accepted.
        own_agents=partial(project_targets, every_agent=True),
        as_parent=(
            (
                lambda entry: as_subagent_parent(
                    entry,
                    scope_rules,
                    _skill_scope(
                        agent,
                        spec,
                        prompt_dir,
                        work_dir,
                        session_dir=session_cwd,
                        kas_subagent=True,
                    ),
                )
            )
            if took
            else None
        ),
        # A required run gets no engine-mounted tool on its own entry,
        # whatever the preview and ``engine_subagents_on`` say.
        mount_nothing=required is not None,
    )
    # The own agents the mount left out, denied by name before its deny on
    # every name: the engine's refusal quotes the first deny that matches.
    custom_agents = name_left_out(custom_agents, agent, refused - listed, refused_why)
    if runtime_fabric_on():
        if req.engine_native_deferred:
            from kiro_crew.acp.kas_engine_native import without_engine_servers  # noqa: PLC0415

            custom_agents = without_engine_servers(
                custom_agents, agent, spec, session_cwd or work_dir
            )
        else:
            from kiro_crew.acp.kas_file_servers_fabric import declared_by_crew  # noqa: PLC0415

            # The mcp.json servers the engine would start get this session's own copy.
            custom_agents = declared_by_crew(
                custom_agents,
                session_cwd or work_dir,
                stub_server_names=frozenset(stubbed),
                session_key=session_key,
                engine_features=engine_features,
                forward_ssh_auth_sock=forward_ssh_auth_sock,
                scope_muted=scope_muted,
            )
    # Before the prompt is rendered, which reads it: the agents denied above
    # that spawn_sub_agents runs as a session of their own. None on a remote
    # workspace, which refuses a run on an agent with its own limits.
    note_spawn_instead(
        session_key,
        agent,
        custom_agents,
        ({} if remote_workspace else {n: refused_why[n] for n in refused if n in refused_why}),
        # The shared gateway's stubs, which the entry does not declare again.
        session_servers=frozenset(stubbed - withdrawn),
    )
    custom_agents = with_managed_stub(custom_agents, agent, spec, prompt_unread)
    custom_agents = with_rendered_prompt(custom_agents, agent, session_key, PROVIDER_LABEL_KAS)
    # Resolved HERE, in this thread, for the runtime's hoist: the managed
    # launch it stamps the session token onto comes from the ``kirocrew``
    # launcher lookup, which probes the filesystem and PATH.
    managed = kas_agents_mod.resolve_managed_entries(custom_agents, agent)
    apps = resolve_app_identity_launches(
        custom_agents, agent, work_dir, kas_agents_mod.MANAGED_MCP_SERVER_NAMES
    )
    notice = "\n\n".join(
        n
        for n in (
            *spec_notices,
            prompt_unread_notice(agent, prompt_unread),
            targets_notice,
            # Marked as registry pointers, Crew's own servers run wherever the
            # catalog lists them or no registry governs: the session names the
            # ones its start found dropped (``AcpProvider.withheld_credentials_notice``).
            withheld_credentials_notice(
                withheld, own_registry=not req.marks_pointers, from_file=registry_files
            ),
        )
        if n
    )
    names_refusal = (
        # A listed sub-agent the tool is denied, which the notice names, stays in view.
        bool(listed and targets_notice)
        or any(shell_refused)
        or "mcpServers" in keys_dropped
        or names_withheld_server(
            withheld, own_registry=not req.marks_pointers, from_file=registry_files
        )
    )
    # Only the route the session head was measured on carries it.
    if live.session_head_sent:
        head = session_head.head_blocks(agent, spec, session_key, PROVIDER_LABEL_KAS)
        custom_agents = session_head.with_head(custom_agents, head)
    folder = session_cwd or work_dir
    from kiro_crew.agent_sdk.kas_project_hooks import with_folder_pre_tool_mark
    from kiro_crew.agent_sdk.project_hook_files import project_files_pre_tool

    # A PreToolUse hook in the folder's .kiro/hooks files marks the batch as a
    # folder agent's own one does, so a scheduled turn re-projects without it.
    files_gate = project_files_pre_tool(folder_hook_checkout(folder, session_key))
    if gated or files_gate or (folder and prompt_dir == paths_mod.project_agents_dir(folder)):
        custom_agents = with_folder_pre_tool_mark(
            custom_agents, agent, spec, bool(gated or files_gate)
        )
    try:
        # A sub-agent run is refused what the sessions above it are refused.
        custom_agents = hold_to_parents(custom_agents, agent, session_key, folder)
        custom_agents = limit_to_founders(custom_agents, agent, spec, founding)
        # Nor does it start a server it has no use for (SUBAGENT_REFUSED_SERVERS),
        # or list a tool that refuses it (SUBAGENT_DEAD_TOOLS).
        custom_agents = without_subagent_refused_servers(custom_agents, session_key)
        custom_agents = without_subagent_dead_tools(custom_agents, session_key)
        if runtime_fabric_on():
            from kiro_crew.worker_mcp_selection import narrowed_batch_with  # noqa: PLC0415

            custom_agents = narrowed_batch_with(custom_agents, *req.mcp_scope, spec)
    except ParentLimitsUnreadable as exc:
        # Refused, never started without its parents' denies.
        raise AcpAgentUnavailable(str(exc), agent=agent) from exc
    # ``session_extras`` runs the grant batch after this; it edits no server block,
    # so the withheld servers read the batch KAS is sent.
    held = withheld_servers(
        agent,
        spec,
        dropped,
        worker_withdrawn,
        custom_agents,
        registry_files,
        kas_agents_mod._registry_governed(),
    )
    return ProjectionResult(
        custom_agents,
        snapshot,
        managed,
        apps,
        withdrawn,
        notice,
        "\n\n".join(n for n in shell_refused if n),
        names_refusal,
        "".join(helper_for[-1:]),
        prereg_clients,
        held,
        kas_agents_mod._project_tools(projected, agent) if required is not None else None,
    )
