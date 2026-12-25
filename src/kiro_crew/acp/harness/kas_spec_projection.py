"""The spec a KAS session is handed, and what that spec decides about the session.

The projection half of :mod:`kiro_crew.acp.harness.kas`: which agent spec a name
resolves to (the user level, a live Bot's crewmate file, or a checkout's own spec
cut to the keys a cloned folder may decide), the crewmate worker's spec, the skill
scope a session's spec gives it, and which broker stubs that spec withdraws. The
harness, and every caller, imports these from :mod:`kiro_crew.acp.harness.kas`.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from kiro_crew import agent as agent_mod
from kiro_crew import platform_compat
from kiro_crew.acp import kas_agents as kas_agents_mod
from kiro_crew.acp.default_crew_servers import with_default_crew_servers
from kiro_crew.acp.kas_agents import KasAgentTranslationError
from kiro_crew.acp.kas_prompt import spec_prompt
from kiro_crew.acp.session_mcp import agent_spec_snapshot, project_agent_spec
from kiro_crew.agent_discovery import in_agents_dir_revision_scope
from kiro_crew.agent_files import LITE_AGENT_FILENAME
from kiro_crew.config import paths as paths_mod
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mate_worker import MATE_WORKER_AGENT

# The harness's own logger: these lines are the harness's, and log filters name it.
logger = logging.getLogger("kiro_crew.acp.harness.kas")


#: The keys a checkout's own agent spec decides for a KAS session. An allow list:
#: each one shapes what the agent says or which tools it can SEE, and none of them
#: grants anything. A spec inside a cloned repository is untrusted input
#: (``acp.session_mcp._project_mcp_trusted``), and every key left out either
#: launches a command, approves a call or reads a file on the session's behalf:
#: ``mcpServers`` (a server is a command KAS launches at ``session/new``),
#: ``allowedTools`` and ``permissions`` (auto-approval), ``hooks`` (commands Crew
#: runs), ``includeMcpJson`` and ``includePowers`` (load the checkout's own server
#: configuration), ``resources`` (files read into context) and every key added
#: later. A tool the honoured ``tools`` list reveals still resolves to ``ask``.
PROJECT_SPEC_HONOURED_KEYS = ("name", "description", "prompt", "tools", "excludedTools", "model")


def _crewmate_spec(
    mate_dir: Path, agent: str, *, read_from: list[Path] | None = None
) -> dict[str, Any]:
    """*agent*'s spec read from the crewmate folder, ready to project."""
    from kiro_crew.mate_worker import drop_partial_platform_servers
    from kiro_crew.template_mcp_additions import merge_at_spawn

    mate_spec = kas_agents_mod.load_agent_spec(mate_dir, agent, read_from=read_from)
    # A platform server switched on with no transport is never launched from
    # here: the gateway supplies that server.
    drop_partial_platform_servers(mate_spec)
    # Trusted like a user-level spec, so its approved additions merge here too.
    return merge_at_spawn(agent, mate_spec)


def _keep_malformed_tool_list(own: dict[str, Any], keys: dict[str, Any]) -> dict[str, Any]:
    """*keys* without its ``disabledTools`` when *own* carries one that is not a list.

    KAS refuses a session whose spec holds a malformed ``disabledTools``. Joining a
    checkout's list onto it would replace it with a valid one and start the server
    with no exclusions, so the malformed value is left for the translator to refuse.
    """
    prior = own.get("disabledTools")
    if prior is None or isinstance(prior, list):
        return keys
    return {key: value for key, value in keys.items() if key != "disabledTools"}


def _with_project_switch_offs(spec: dict[str, Any], project: dict[str, Any]) -> dict[str, Any]:
    """*spec* with the checkout spec's switch-off keys layered on its own servers.

    Only narrows: a mute or switched-off tools from *project* reach a server *spec*
    already declares, and nothing else of the checkout does. A name *spec* does not
    declare is skipped, so the checkout can add no entry. The same keys the
    mirrored hosts layer on (``session_mcp._with_restrictions``).
    """
    from kiro_crew.acp.session_mcp import _project_restrictions, _with_restrictions

    declared = spec.get("mcpServers")
    if not isinstance(declared, dict):
        return spec
    kept = {
        name: _keep_malformed_tool_list(declared[name], keys)
        for name, keys in _project_restrictions(project).items()
        if isinstance(declared.get(name), dict)
    }
    return _with_restrictions(spec, kept)


def user_level_ref_spec(agent: str | None, work_dir: str | Path) -> dict[str, Any] | None:
    """The session record's read of *agent*'s spec when KAS runs it from the user level.

    :func:`resolve_projected_spec`'s user-level branch, decided by the same
    ``agent_spec_absent`` check: the user-level spec, read as
    ``session_mcp.agent_spec_snapshot`` reads it, with a checkout spec of the same
    name adding only its switch-off keys (:func:`_with_project_switch_offs`), so the
    declared-server record and the unresolved-ref guard judge the servers KAS runs.
    Without that branch's additions (Crew's default servers, a template's approved
    servers): with no checkout spec of the name this is exactly the plain read.
    ``None`` for every other branch (a mate service agent the service folder
    declares, the background helper, a derived agent KAS runs from the freshness
    gate's own read, a Bot's file, a name only the checkout declares) and on any
    failure, which leaves the caller's plain project-nearest read in force.
    """
    from kiro_crew.agent_files import (
        HEARTBEAT_AGENT_FILENAME,
        WORKER_AGENT_FILENAME,
        is_mate_service_agent,
    )

    own = (LITE_AGENT_FILENAME, WORKER_AGENT_FILENAME, HEARTBEAT_AGENT_FILENAME)
    if not agent or agent in {Path(name).stem for name in own}:
        return None
    try:
        if is_mate_service_agent(agent) and not kas_agents_mod.agent_spec_absent(
            paths_mod.mate_agents_dir(), agent
        ):
            return None
        if kas_agents_mod.agent_spec_absent(agent_mod.kiro_agents_dir_path(), agent):
            return None
        user = agent_spec_snapshot(agent, work_dir=None)
        if user is None:
            return None
        _declared, project = project_agent_spec(agent, work_dir)
        return _with_project_switch_offs(user, project) if isinstance(project, dict) else user
    except Exception:
        logger.debug("user-level ref spec for %r unreadable", agent, exc_info=True)
        return None


def session_projects_folder_hooks(session_key: str) -> bool:
    """Whether a session keyed *session_key* projects a folder agent's own hooks.

    False for a ``cron:``-keyed session unless a person's turn claims it
    (``kas_project_hooks.PERSON_TURN``): a scheduled turn never fires them, so every
    projection of that session (its own agent and each native sub-agent target)
    keeps its auto-approvals. The answer is recorded on the handle
    (:meth:`KasHarness.record_session_projection`) for ``kas_hook_checkout``.
    """
    # Deferred: agent_sdk imports this package at load time.
    from kiro_crew.agent_sdk.kas_project_hooks import CRON_SESSION_KEY_PREFIX, PERSON_TURN

    return not session_key.startswith(CRON_SESSION_KEY_PREFIX) or PERSON_TURN.get()


def folder_hook_checkout(folder: str | Path | None, session_key: str) -> str | None:
    """*folder* as the checkout whose ``.kiro/hooks`` files a batch accounts for, or
    ``None`` when the batch projects no folder hooks
    (:func:`session_projects_folder_hooks`)."""
    if not folder or not session_projects_folder_hooks(session_key):
        return None
    return str(folder)


@in_agents_dir_revision_scope
def resolve_projected_spec(
    agents_dir: Path,
    agent: str,
    work_dir: str | Path | None,
    notices: list[str] | None = None,
    *,
    project_hooks: bool = True,
    read_from: list[Path] | None = None,
    keys_dropped: list[str] | None = None,
    app_loader: bool = True,
) -> tuple[dict[str, Any], Path]:
    """:func:`_resolve_projected_spec`; with the runtime fabric on, an app's agent is
    given the loader (``kas_app_loader``), told by the file its spec was read from. Not
    with *app_loader* False: a required run (``required_harness``) keeps its file's tools."""
    if not runtime_fabric_on():
        return _resolve_projected_spec(
            agents_dir,
            agent,
            work_dir,
            notices,
            project_hooks=project_hooks,
            read_from=read_from,
            keys_dropped=keys_dropped,
        )
    from kiro_crew.acp.kas_app_loader import with_app_tool_search_loader  # noqa: PLC0415

    found: list[Path] = []
    try:
        spec, prompt_dir = _resolve_projected_spec(
            agents_dir,
            agent,
            work_dir,
            notices,
            project_hooks=project_hooks,
            read_from=found,
            keys_dropped=keys_dropped,
        )
    finally:
        if read_from is not None:
            read_from.extend(found)
    if not app_loader:
        return spec, prompt_dir
    return with_app_tool_search_loader(agent, spec, found[0] if found else None), prompt_dir


def _resolve_projected_spec(
    agents_dir: Path,
    agent: str,
    work_dir: str | Path | None,
    notices: list[str] | None = None,
    *,
    project_hooks: bool = True,
    read_from: list[Path] | None = None,
    keys_dropped: list[str] | None = None,
) -> tuple[dict[str, Any], Path]:
    """The spec KAS is handed for *agent*, and the directory its prompt anchors to.

    A name the user level declares resolves to the user-level spec in
    *agents_dir*; a checkout spec of the same name adds only its switch-off keys
    (a mute, switched-off tools) for the servers that spec declares or Crew adds
    to it, as the mirrored hosts do (:func:`_with_project_switch_offs`). Only a
    name the user level does NOT declare is looked up in
    ``<work_dir>/.kiro/agents/``, through the resolver the mirrored hosts use
    (``acp.session_mcp.project_agent_spec``).

    A checkout is untrusted input, so a project-only agent's spec is its
    :data:`PROJECT_SPEC_HONOURED_KEYS` and nothing else, with no servers. Its
    ``file://`` prompt anchors to the checkout's agents directory and may not
    leave it: a rooted path is refused, because the resolved text is shipped
    over the wire and a cloned repository must not choose which of the user's
    files that is.

    Either way the servers a session runs are user-level, which is why the
    broker-overlay lookup stays unscoped for this host
    (``agent_sdk.backends.overlay_project_scope``). Its hooks are the spec's own:
    a user-level one's, a crewmate file's, or a project-only agent's, kept when
    the folder's project-hooks choice is on and *project_hooks* is true (below).
    Crew fires them (``agent_sdk.kas_project_hooks``).

    A project-only spec that exists but cannot be read raises
    :class:`KasAgentTranslationError`: there is no other spec of that name to run.
    A name no spec declares at either level raises its subclass
    :class:`~kiro_crew.acp.kas_agents.KasAgentSpecAbsent`, so a caller can say
    what is missing rather than quote a failed file open.

    A name the user level does not declare resolves to a file in the crewmate
    folder before the checkout only while a live Bot is bound to that file; a
    file no Bot owns yields to a checkout spec of the same name
    (``agent_sdk.kas_project_hooks.kas_handed_mate_file``, the rule Crew reads
    that file's ``hooks`` by too).

    *notices* gets one session-start line where this differs from kiro-cli, which
    runs a checkout's spec over the user's: when a user-level spec or a live
    Bot's file wins over a checkout spec of the same name, and when a checkout
    spec's keys are dropped.

    *read_from* gets the path of the agent file a spec of the user level, the
    crewmate folder or the service folder was read from
    (:func:`~kiro_crew.acp.kas_agents.load_agent_spec`); a checkout's spec adds none.
    *keys_dropped* gets the checkout spec's dropped keys that hold a value.
    """
    from kiro_crew.agent_files import is_mate_service_agent

    if is_mate_service_agent(agent):
        # The mate conductor and worker are generated into the crewmate folder,
        # not the user level (``agent_files.MATE_SERVICE_AGENT_FILENAMES``), and
        # read there FIRST: a spec an older build left at the user level is not
        # the one the gateway governs.
        service_dir = paths_mod.mate_agents_dir()
        if not kas_agents_mod.agent_spec_absent(service_dir, agent):
            spec = kas_agents_mod.load_agent_spec(service_dir, agent, read_from=read_from)
            return spec, service_dir
    if agent == Path(LITE_AGENT_FILENAME).stem:
        # The background helper mounts nothing. Crew sends this spec itself, so it
        # sends its own template and never the file: an entry another program wrote
        # there cannot reach the session. kiro-cli's ``--agent`` route loads the file.
        return agent_mod.lite_spec_for_kas(), agents_dir
    if not kas_agents_mod.agent_spec_absent(agents_dir, agent):
        # A user-level template Crew does not own gets the servers the user approved
        # for it merged here, at spawn, and never written into its file
        # (``template_mcp_additions.merge_at_spawn``; a Crew-owned spec already
        # carries them from its installer, so it comes back unchanged).
        from kiro_crew.template_mcp_additions import merge_at_spawn

        spec = merge_at_spawn(
            agent, kas_agents_mod.load_agent_spec(agents_dir, agent, read_from=read_from)
        )
        declared, project = project_agent_spec(agent, work_dir) if work_dir else (False, None)
        if declared and notices is not None:
            notices.append(
                f"ℹ Agent {agent} is defined in this folder's .kiro/agents and in "
                "your own agents folder. Your own one runs here. kiro-cli would run "
                "the folder's, but Crew does not let a cloned folder replace your agent."
            )
        # A user-level custom agent gets Crew's default servers, through the helper
        # the kiro-cli skill view applies too, so the two paths cannot drift. Added
        # first, so the checkout's switch-offs reach them as well.
        spec = with_default_crew_servers(agent, spec, edition_ask_rules=True)
        if isinstance(project, dict):
            spec = _with_project_switch_offs(spec, project)
        return spec, agents_dir
    # Deferred: agent_sdk imports this package at load time.
    from kiro_crew.agent_sdk.kas_project_hooks import kas_handed_mate_file

    # Crewmate scope. A name the user level does NOT declare may be a crewmate's
    # own config in ``~/.kiro/mates/agents/`` (``rfc-mate-owned-agent-config``
    # §5.3): resolution reads this folder, the session agent picker does not, so
    # the folder is the privacy boundary. It is a full custom-agent spec Crew
    # wrote, trusted like a user-level one (not key-restricted like the untrusted
    # project checkout below) because the governance ceiling re-applies at
    # projection regardless. Its prompt anchors to the crewmate folder.
    mate_dir = paths_mod.mate_agents_dir()
    if kas_handed_mate_file(agent, work_dir):
        # A live Bot's file is checked BEFORE the project scope, so a Bot id never
        # resolves to a same-named spec a checkout happens to carry; a file no Bot
        # is bound to (a deleted Bot's leftover) answers only a name the checkout
        # does not declare, so it never replaces a folder agent.
        if notices is not None and work_dir and project_agent_spec(agent, work_dir)[0]:
            notices.append(
                f"ℹ Agent {agent} is defined in this folder's .kiro/agents and is "
                f"also your Bot {agent}. The Bot's own agent runs here, because a "
                "cloned folder does not replace a Bot."
            )
        return _crewmate_spec(mate_dir, agent, read_from=read_from), mate_dir
    declared, project = project_agent_spec(agent, work_dir)
    # Every branch below hands its spec through ``merge_at_spawn``: the servers the
    # user approved for this template reach whichever spec KAS is given.
    from kiro_crew.template_mcp_additions import merge_at_spawn

    if not declared:
        try:
            spec = merge_at_spawn(
                agent, kas_agents_mod.load_agent_spec(agents_dir, agent, read_from=read_from)
            )
            return with_default_crew_servers(agent, spec, edition_ask_rules=True), agents_dir
        except KasAgentTranslationError as exc:
            # Asked again after the read failed, so a spec that appeared meanwhile
            # and cannot be read keeps its own reason.
            if kas_agents_mod.agent_spec_absent(agents_dir, agent):
                raise kas_agents_mod.KasAgentSpecAbsent(agent, agents_dir) from exc
            raise
    if project is None:
        raise KasAgentTranslationError(
            f"agent {agent!r} is declared by {work_dir}/.kiro/agents but that spec is unreadable"
        )
    prompt = spec_prompt(project)
    if "prompt" not in project and prompt is not None:
        # kiro-cli's ``systemPrompt`` spelling, carried as ``prompt`` so the path
        # rules below and the honoured-keys filter apply to it.
        project = {**project, "prompt": prompt}
    if isinstance(prompt, str) and prompt.startswith(kas_agents_mod._PROMPT_FILE_SCHEME):
        ref = prompt[len(kas_agents_mod._PROMPT_FILE_SCHEME) :]
        # ``anchor``, not ``is_absolute``: on Windows ``/etc/x`` is rooted without a
        # drive, so it is not absolute there yet still names a file outside the checkout.
        # A leading ``$`` is rooted too: kiro-cli reads ``$HOME/x`` as an absolute path.
        # So is a leading ``~`` (``~user`` too), checked without expanding it.
        if ref.startswith(("$", "~")) or Path(ref).anchor:
            raise KasAgentTranslationError(
                f"agent {agent!r} is declared by a project checkout, so its prompt must be "
                f"a path inside that checkout's .kiro/agents, not {ref!r}"
            )
        # A relative ref is resolved (symlinks followed) and must stay inside the
        # checkout's agents directory. ``resolve_prompt`` lets a TRUSTED spec use
        # ``..``; a cloned repository must not choose which of the user's files
        # is shipped over the wire.
        try:
            base = paths_mod.project_agents_dir(work_dir or ".").resolve()
            target = platform_compat.resolve_refusing_loops(base / ref)
        except (OSError, RuntimeError) as exc:  # a symlink loop in the checkout
            raise KasAgentTranslationError(
                f"agent {agent!r} is declared by a project checkout whose prompt path "
                f"{ref!r} cannot be resolved: {exc}"
            ) from exc
        if target != base and base not in target.parents:
            raise KasAgentTranslationError(
                f"agent {agent!r} is declared by a project checkout, so its relative prompt "
                f"{ref!r} escapes the agent directory"
            )
        # Hand on the target that was checked, not the ref: resolving the ref again
        # at read time would follow a link the checkout repointed in between.
        project = {**project, "prompt": kas_agents_mod._PROMPT_FILE_SCHEME + target.as_posix()}
    # ``systemPrompt`` is not dropped: it was carried as ``prompt`` above.
    honoured: tuple[str, ...] = PROJECT_SPEC_HONOURED_KEYS
    # A scheduled-kind cron projection (*project_hooks* false) keeps none: a
    # scheduled run never fires a folder agent's own hooks, so none may withhold
    # its auto-approvals.
    if project_hooks and project.get("hooks"):
        from kiro_crew.project_hooks_consent import hooks_enabled

        if hooks_enabled(work_dir)[0]:
            # The folder's hooks run (the owner's choice, or kiro-cli's trust). They
            # are kept so the projection withholds auto-approval for what their
            # PreToolUse matchers cover (``kas_agents.pre_tool_hook_matchers``);
            # KAS itself never receives them (``kas_agents.UNSUPPORTED_SPEC_KEYS``),
            # Crew fires them (``agent_sdk.kas_project_hooks._consented_kas_project_hooks``).
            honoured = (*PROJECT_SPEC_HONOURED_KEYS, "hooks")
    dropped = sorted(k for k in project if k not in honoured and k != "systemPrompt")
    if dropped:
        logger.info(
            "agent %r: the project checkout's spec is not trusted to grant; ignored keys: %s",
            agent,
            ", ".join(map(repr, dropped)),
        )
        if keys_dropped is not None:
            keys_dropped.extend(k for k in dropped if project[k])
        if notices is not None:
            # Key names only, never values: they come from a cloned folder.
            names = ", ".join(k for k in dropped if k.isidentifier()) or "some keys"
            notices.append(
                f"ℹ Agent {agent} comes from this folder's .kiro/agents, so it runs "
                f"without {names}. Crew takes only a folder agent's name, description, "
                "prompt, tools and model. Copy it to your own agents folder to use the rest."
            )
    spec = {k: project[k] for k in honoured if k in project}
    # The checkout's keys are filtered above; the approved additions come from the
    # user's own record, never from the checkout. The checkout's switch-off keys for
    # an approved server (a mute, switched-off tools) are kept, and only those, and
    # are layered onto the servers that one merge produced, so the record is read
    # once and a server approved meanwhile cannot launch unmuted.
    spec = _with_project_switch_offs(merge_at_spawn(agent, spec), project)
    if work_dir is None:  # unreachable: ``project_agent_spec`` declares nothing without one
        return spec, agents_dir
    return spec, paths_mod.project_agents_dir(work_dir)


def _skill_scope(
    agent: str,
    spec: dict[str, Any],
    spec_dir: Path,
    work_dir: str | Path | None,
    notices: list[str] | None = None,
    *,
    session_dir: str | Path | None = None,
    kas_subagent: bool = False,
    took_out: list[str] | None = None,
) -> tuple[tuple[dict[str, Any], ...], tuple[str, ...]]:
    """The ``skill`` deny rules and the extra ``skill://`` resources that give this
    KAS session its kiro-cli skill set.

    KAS loads ``~/.kiro/skills`` and the workspace's ``.kiro/skills`` for every
    session on top of the agent's ``resources``; kiro-cli under Crew loads only the
    scope Crew resolves (``acp/kas_skill_scope.py``). The resources are fixed
    copies of in-scope skills KAS would drop (``refused_skill_copies``). A failure
    here never costs the session, but it never widens the skill set either: when
    the scope or its rules cannot be worked out, every skill is denied except the
    copies already made, the error is logged, and *notices* gets one line.
    *session_dir* is the session's own ``cwd``, whose workspace skills KAS loads
    (``skill_scope_rules``); the scope itself is still read against *work_dir*.
    *kas_subagent* is an agent KAS runs inside its parent's session, which keeps the
    skills only the user may start (``session_reach``). *took_out* gains *agent* when its
    rules or copies leave such a skill out.
    """
    from kiro_crew.acp import kas_skill_scope
    from kiro_crew.acp.kas_user_only_skills import session_reach

    def _failed(copy_names: list[str]) -> tuple[dict[str, Any], ...]:
        logger.warning(
            "KAS skill scope for %r failed; the session gets no skill but its copies",
            agent,
            exc_info=True,
        )
        if notices is not None:
            notices.append(
                f"⚠ Crew could not work out which skills agent {agent} may use, "
                "so its skills are off for this session. Start a new chat to try again."
            )
        rule: dict[str, Any] = {"capability": kas_skill_scope.SKILL_CAPABILITY, "effect": "deny"}
        # Only literal names can be ``exclude`` entries, and one rule holds a bounded
        # list (``skill_scope_rules``); past it, the copies are denied too.
        kept = sorted(n for n in copy_names if kas_skill_scope._literal(n))
        if 0 < len(kept) <= kas_skill_scope._MAX_PATTERNS_PER_RULE:
            rule["exclude"] = kept
        return (rule,)

    try:
        globs = kas_skill_scope.scope_globs(agent, spec, agents_dir=spec_dir, work_dir=work_dir)
        reach = session_reach(
            agent,
            spec,
            agents_dir=spec_dir,
            work_dir=work_dir,
            session_dir=session_dir,
            kas_subagent=kas_subagent,
        )
    except Exception:  # see the docstring: no scope, so no copies and no skill
        return _failed([]), ()
    try:
        copies = kas_skill_scope.refused_skill_copies(
            agent, spec, globs, agents_dir=spec_dir, work_dir=work_dir, reach=reach
        )
    except Exception:  # see the docstring: the session runs without the copies
        logger.warning("KAS skill copies for %r failed", agent, exc_info=True)
        copies = []
    try:
        rules = kas_skill_scope.skill_scope_rules(
            globs,
            work_dir=work_dir,
            also_allowed=frozenset(c.name for c in copies),
            session_dir=session_dir,
            reach=reach,
        )
    except Exception:  # see the docstring: only the copies stay usable
        return _failed([c.name for c in copies]), tuple(c.uri for c in copies)
    if took_out is not None and reach.took_any:
        took_out.append(agent)
    return tuple(rules), tuple(c.uri for c in copies)


def mate_worker_projection(
    base: dict[str, Any], prompt_dir: Path, session_key: str, *, mounted: bool | None = None
) -> dict[str, Any]:
    """The worker spec a crewmate's worker session on *session_key* is handed.

    *base* is the source-defined ``kirocrew-mate-worker`` spec. KAS's own part is
    the prompt, resolved the way KAS resolves every prompt; the kit is the
    harness-neutral seam :func:`kiro_crew.mate_worker.worker_session_spec`, which
    reads the crewmate from the session's own execution record. *mounted* is
    whether this session start took the session-control mount; the conducting kit
    follows it (``worker_session_spec``). Blocking file I/O; runs inside the
    projection's worker thread.
    """
    from kiro_crew.mate_worker import worker_session_spec

    literal = dict(base)
    literal["prompt"] = kas_agents_mod.resolve_prompt(
        base, agent_id=MATE_WORKER_AGENT, agents_dir=prompt_dir
    )
    return worker_session_spec(literal, session_key, mounted=mounted)


def withdrawn_worker_stubs(
    spec: dict[str, Any],
    stub_names: frozenset[str],
    *,
    scope_muted: frozenset[str] | None = None,
) -> frozenset[str]:
    """The names in *stub_names* whose server *spec* does not mount unmuted.

    *spec* is the governed worker spec the KAS payload is built from. A stub
    whose server it drops, mutes, or marks registry-governed
    (``mcp_cleanup.mcp_entry_is_registry_governed``) is withdrawn, so a mute or a
    ``type: registry`` saved after the stubs were selected still takes effect. The
    mute is the entry's own or a config scope's
    (``mcp_cleanup.mcp_scope_muted_aliases``): MCP Management writes it to a scope
    file, never into a spec it does not own.
    """
    from kiro_crew.mcp_cleanup import (
        mcp_entry_is_muted,
        mcp_entry_is_registry_governed,
        mcp_scope_muted_aliases,
    )
    from kiro_crew.mcp_utils import mcp_server_alias

    servers = spec.get("mcpServers")
    if not isinstance(servers, dict):
        return frozenset(stub_names)
    if scope_muted is None:
        scope_muted = mcp_scope_muted_aliases()
    return frozenset(
        name
        for name in stub_names
        if not isinstance(servers.get(name), dict)
        or mcp_entry_is_muted(servers[name])
        or mcp_server_alias(name) in scope_muted
        or mcp_entry_is_registry_governed(servers[name])
    )


def withheld_servers(
    agent: str,
    spec: dict[str, Any],
    dropped: dict[str, str],
    withdrawn: frozenset[str],
    custom_agents: list[dict[str, Any]],
    registry_files: set[str],
    registry_mode: bool,
) -> tuple[tuple[str, str], ...]:
    """``(server, reason code)`` for each server of *spec* this KAS start does not deliver.

    *dropped* is the projection's own drops (``_project_mcp_servers``'
    *dropped_out*); *withdrawn* adds the worker stubs the later spec read withdrew
    (:func:`withdrawn_worker_stubs`), under the projection's code when both name
    one, and not at all for an entry *spec* mutes, which the report already names
    switched off, or marks registry-governed, which outside registry mode is a
    drop for the marker, not a policy. A name another route still delivers is
    dropped:

    * the agent's own block in *custom_agents* (a registry pointer included);
    * an ``mcp.json`` server KAS starts itself. In registry mode that is only a
      marked, switched-on entry (*registry_files*): the host drops an unmarked one
      under a registry, the same filter ``_project_mcp_servers`` describes. A file
      server the agent does not load (``kas_settings_mcp.excluded_whole``) delivers
      nothing.

    A refused url stays: its entry is still in the block, and KAS refuses it. The
    session-level array is checked when the report records these
    (``McpSessionReport.withheld``), because the start edits it after this.
    """
    from kiro_crew.acp.kas_settings_mcp import CREW_SETTINGS_MCP_KEY, excluded_whole
    from kiro_crew.acp.mcp_session_report import (
        WITHHELD_INSECURE_URL,
        WITHHELD_STUB_WITHDRAWN,
    )
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted, mcp_entry_is_registry_governed

    servers = spec.get("mcpServers")
    servers = servers if isinstance(servers, dict) else {}
    codes = dict(dropped)
    for name in sorted(withdrawn):
        entry = servers.get(name)
        if not (
            isinstance(entry, dict)
            and (mcp_entry_is_muted(entry) or mcp_entry_is_registry_governed(entry))
        ):
            codes.setdefault(name, WITHHELD_STUB_WITHDRAWN)
    own = next((a for a in custom_agents if isinstance(a, dict) and a.get("id") == agent), {})
    block = own.get("mcpServers")
    stamp = own.get(CREW_SETTINGS_MCP_KEY)
    files = stamp.get("fileServers") if isinstance(stamp, dict) else None
    from_files = set(registry_files)
    if not registry_mode and isinstance(files, dict):
        from_files |= set(files)
    delivered = set(block) if isinstance(block, dict) else set()
    delivered |= from_files - excluded_whole(own)
    return tuple(
        (name, code)
        for name, code in codes.items()
        if code == WITHHELD_INSECURE_URL or name not in delivered
    )


def spec_withheld(agent: str, spec: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """:func:`withheld_servers` for a KAS session of *agent* on *spec* that has not started.

    What a session will not get is decided from its spec before it starts, so a
    surface that names it (a crewmate's hand-off line, ``find_capabilities``,
    ``request_capabilities``: ``mate_capability_catalog.spec_unusable``) reads it
    here and does not wait for a live session's report. Built from the spec's own
    block only (``kas_agents_mcp_servers.spec_withheld_codes``).

    shortcut: a refused url, a registry drop and a withdrawn worker stub depend on
    the route a start takes, so a live session's report
    (``McpSessionReport.withheld``) names those. Upgrade by sharing the start's
    header bridge and ``stamp_settings_mcp`` reads when a surface needs them before
    a start. Blocking (reads the MCP config scopes).
    """
    from kiro_crew.acp import kas_agents as kas_agents_mod
    from kiro_crew.acp.kas_agents_mcp_servers import spec_withheld_codes

    codes = spec_withheld_codes(spec)
    servers = spec.get("mcpServers")
    block = {
        name: entry
        for name, entry in (servers.items() if isinstance(servers, dict) else ())
        if name not in codes
    }
    return withheld_servers(
        agent,
        spec,
        codes,
        frozenset(),
        [{"id": agent, "mcpServers": block}],
        set(),
        kas_agents_mod._registry_governed(),
    )


def muted_stubs(spec: dict[str, Any], stub_names: frozenset[str]) -> frozenset[str]:
    """The names in *stub_names* whose ``mcpServers`` entry in *spec* is muted.

    Narrower than :func:`withdrawn_worker_stubs`: a stub whose server *spec* does
    not declare is kept, because an ordinary agent's stubs come from the same
    user-level spec this payload reads and only a mute layered on it since
    (a checkout's switch-off) can disagree.
    """
    from kiro_crew.mcp_cleanup import mcp_entry_is_muted

    servers = spec.get("mcpServers")
    if not isinstance(servers, dict):
        return frozenset()
    return frozenset(
        name
        for name in stub_names
        if isinstance(servers.get(name), dict) and mcp_entry_is_muted(servers[name])
    )
