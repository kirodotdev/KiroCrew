"""The KAS engine: through kiro-cli's own ACP relay, or from Crew's own bundle.

Two spawn routes, one harness. Where kiro-cli can run a session, KAS shares
kiro-cli's binary (the relay, :mod:`kiro_crew.acp.kas_transport`). With
``agent.kas_bundle`` on, or where the relay cannot run (:mod:`kiro_crew.acp.kas_route`),
the harness spawns the engine laid down under the data home
(:mod:`kiro_crew.acp.kas_bundle`, installed by the gateway when missing) with its
own Node runtime, and no kiro-cli is involved. Every seam after the spawn is identical: the wire is the
engine's either way. KAS reports MCP readiness through session-scoped
``_kiro/mcp/status`` and ``_kiro/tools/didChange`` snapshots.

It takes no ``--agent`` flag, so the agent definition travels on every session
start and has to be re-sent on resume. Its ``protocolVersion`` is an integer, not
a date string. It can ask Crew for the access token instead of holding one. And
its teardown verb DESTROYS the session record rather than evicting it; an engine
that advertises ``sessionCapabilities.close`` also offers the evict-only half,
which :meth:`KasHarness.release` names.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

# The pre-spawn helpers are reached through their defining MODULE, not bound as
# local names: a local binding cannot be patched at its definition site, so a
# test aiming there would silently get the real filesystem work instead of a
# stub. Only the exception type is bound directly -- an exception class is
# compared by identity, never substituted.
from kiro_crew import agent as agent_mod
from kiro_crew import build_reuse
from kiro_crew import sandbox as sandbox_mod
from kiro_crew import session_head
from kiro_crew.acp import kas_agents as kas_agents_mod
from kiro_crew.acp import kas_approve_for_me, kas_build_default, kas_client_secret
from kiro_crew.acp import kas_route as kas_route_mod
from kiro_crew.acp._dispatch import advertised_mode_origin
from kiro_crew.acp.child_env_defaults import apply_child_env_defaults
from kiro_crew.acp.default_crew_servers import with_default_crew_servers
from kiro_crew.acp.harness._common import (
    KIRO_FAMILY_ALIASES,
    MembershipHarness,
    defer_mandatory_mcps_env,
    pin_mandatory_mcps_env,
)
from kiro_crew.acp.harness.base import (
    NotificationAliases,
    SessionExtras,
    SpawnContext,
    SpawnPlan,
    TeardownPolicy,
)
from kiro_crew.acp.harness.kas_missing_agent import _kiro_cli_builtin_reason, _missing_agent_reason
from kiro_crew.acp.kas_agents import KasAgentTranslationError
from kiro_crew.acp.kas_agents_session_hoist import without_subagent_refused_servers
from kiro_crew.acp.kas_app_identity import resolve_app_identity_launches
from kiro_crew.acp.kas_endpoints import CLOUD_CONFIG_ENDPOINT_ENV
from kiro_crew.acp.kas_host_auth import answer_get_access_token, vault_holds_identity_off_loop
from kiro_crew.acp.kas_mcp_json_legacy import legacy_mcp_json
from kiro_crew.acp.kas_member_goal_tools import with_member_goal_tools
from kiro_crew.acp.kas_native_batch import name_left_out, native_batch
from kiro_crew.acp.kas_parent_grants import founding_grants_spec, limit_to_founders
from kiro_crew.acp.kas_parent_limits import (
    ParentLimitsUnreadable,
    hold_to_parents,
    projected_parent_limits,
    run_is_held,
)
from kiro_crew.acp.kas_prompt import prompt_unread_notice, spec_prompt
from kiro_crew.acp.kas_settings_mcp import (
    declared_servers,
    excluded_whole,
    include_mcp_json,
    stamp_settings_mcp,
)
from kiro_crew.acp.kas_spec_carry import use_aws_notice
from kiro_crew.acp.kas_start_agent import START_AGENT_ID, with_start_agent
from kiro_crew.acp.kas_steering import inheritance_off_notice, with_kas_steering
from kiro_crew.acp.kas_subagent_targets import (
    _excluding_switched_off,
    deny_refused_targets,
    project_subagent_targets,
)
from kiro_crew.acp.kas_tool_limits import (
    kas_globs,
    unmatched_disabled_globs,
    unmatched_globs_notice,
    with_switched_off_tools,
)
from kiro_crew.acp.kas_transport import (
    METHOD_KAS_AUTH_GET_ACCESS_TOKEN,
    build_kas_argv,
    build_kas_bundle_argv,
)
from kiro_crew.acp.kas_withheld_notice import withheld_credentials_notice
from kiro_crew.acp.node_compile_cache import apply_node_compile_cache, ensure_engine_bundle_cache
from kiro_crew.acp.session_mcp import (
    project_agent_spec,
    session_mcp_disabled_servers,
    session_mcp_disabled_tools,
)
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_HOST_AUTH_CALLBACK,
    KAS_CLIENT_CAPABILITIES,
    METHOD_KAS_MCP_GOVERNANCE_DISABLED,
    METHOD_KAS_MCP_STATUS,
    METHOD_KAS_SESSION_DELETE,
    METHOD_KAS_TOOLS_CHANGED,
    METHOD_SESSION_CLOSE,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    PROVIDER_LABEL_KAS,
)
from kiro_crew.agent import ForkGovernanceUnresolved
from kiro_crew.agent_files import LITE_AGENT_FILENAME
from kiro_crew.agent_sdk import kas_machine
from kiro_crew.config import paths as paths_mod
from kiro_crew.kiro_cli import (
    chat_sibling,
    installed_kiro_cli_version,
    kas_auth_client_flag_supported,
    resolved_kiro_cli_version,
    standalone_kiro_cli,
)
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.mcp_gateway import session_servers as session_servers_mod
from kiro_crew.platform.tool_names import kas_verified_releases, kas_vocabulary_drift

logger = logging.getLogger(__name__)

__all__ = [
    "PROTOCOL_VERSION_KAS",
    "KasHarness",
    "resolve_projected_spec",
    "warn_kas_vocabulary_drift",
]

#: The kiro-cli release the tool-vocabulary drift warning was last logged for in
#: this process, ``None`` before the first. One slot, not a set: the warning is
#: said once per release, and the release a gateway sees changes only when
#: kiro-cli is upgraded under it, so the slot is what "once per release" needs
#: and is bounded by its own shape.
_DRIFT_WARNED_VERSION: tuple[int, int, int] | None = None

#: Oldest kiro-cli whose KAS applies a ``customAgents`` prompt: 2.33.1 ships KAS
#: 0.66.58 (``kas/worker-kit-live.jsonl``, ``kas/markdown-agent-live.jsonl``).
#: KAS 0.66.43 (kiro-cli 2.32.0) dropped the prompt of every custom agent.
KAS_AGENT_PROMPT_MIN_KIRO_CLI: tuple[int, int, int] = (2, 33, 1)


def kas_agent_prompt_issue(version: tuple[int, int, int] | None) -> str:
    """The upgrade notice for a relay-route KAS on kiro-cli *version*, or ``""``.

    Warn, never refuse: the chat still runs, without the agent's own prompt. An
    unknown version says nothing, as for the steer floor (``steer_version_issue``).
    """
    if version is None or version >= KAS_AGENT_PROMPT_MIN_KIRO_CLI:
        return ""
    installed, minimum = (".".join(map(str, v)) for v in (version, KAS_AGENT_PROMPT_MIN_KIRO_CLI))
    return (
        f"kiro-cli {installed} is older than {minimum}, so KAS drops this agent's own "
        "prompt and the chat runs without it. Update it: run 'kiro-cli update', "
        "then restart Kiro Crew."
    )


def warn_kas_vocabulary_drift(version: tuple[int, int, int] | None) -> None:
    """Say once per kiro-cli release, at KAS spawn, that the installed kiro-cli
    is not one the KAS tool-vocabulary tables were measured on.

    The mount direction fails silent on an id a different engine does not
    recognise and the policy direction fails permissive on one the tables do
    not know, so an operator relying on kiro-cli-spelled denies binding on KAS
    should see the drift where sessions start, not only in a doctor command
    they must run by hand. Same comparison as the doctor row
    (``kas_vocabulary_drift``), on the same reading (the pinned binary's own
    ``--version``: KAS reports no ``agentInfo.version`` on the wire). Lives on
    this harness and nowhere shared (H13): the tables describe KAS only. An
    unknown version is the doctor's "unknown" and says nothing.
    """
    global _DRIFT_WARNED_VERSION
    drift = kas_vocabulary_drift(version)
    if version is None or drift in ("", "unknown") or version == _DRIFT_WARNED_VERSION:
        return
    _DRIFT_WARNED_VERSION = version
    logger.warning(
        "kas backend: installed kiro-cli %s is %s the releases the KAS tool-name tables were "
        "verified on (%s); a renamed, added or absent built-in would mount or be governed "
        "under a name Crew does not know (kirocrew doctor reports the same; re-measure per "
        "test/fixtures/kas_builtin_tool_ids.json and append the release to its "
        "verified_kiro_cli_versions)",
        ".".join(str(p) for p in version),
        {"older": "older than", "newer": "newer than", "unverified": "not among"}[drift],
        kas_verified_releases(),
    )


#: KAS numbers ACP revisions. It rejects the date-string spelling kiro-cli takes,
#: so the TYPE here is part of the contract, not an encoding detail.
PROTOCOL_VERSION_KAS = 1

#: What a bundle spawn is logged under. The argv's program is a Node binary, which
#: names no engine at all; this does.
KAS_BUNDLE_SPAWN_LABEL = "kas-bundle"

#: ``(node path, engine version)`` of bundles whose Node already ran once in this
#: process for the preview's route, so the probe costs one spawn per install.
_PROBED_BUNDLE_NODES: set[tuple[str, str]] = set()


def _chat_sharing_preview_on() -> bool:
    """Whether the ``chat_runtime_sharing`` preview is on with KAS's own switch on.

    Blocking; never raises. KAS's switch off means no KAS chat shares, so this
    reads False exactly as with the preview off.
    """
    try:
        from kiro_crew.acp.chat_runtime_sharing import (
            chat_runtime_sharing_enabled,
            chat_runtime_sharing_harness_enabled,
        )
        from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        return chat_runtime_sharing_enabled(cfg) and chat_runtime_sharing_harness_enabled(
            cfg, ACP_BACKEND_KAS
        )
    except Exception:  # noqa: BLE001 - an unreadable config keeps the preview off
        return False


def _relay_engine_version_or_unknown(cli: tuple[int, int, int] | None) -> str:
    """The engine kiro-cli *cli*'s relay runs (``chat_runtime_sharing.relay_engine_version``),
    ``""`` when unread. Blocking (reads kiro-cli's engine extract); never raises,
    so a failed read never fails the spawn."""
    if cli is None:
        return ""
    try:
        from kiro_crew.acp import chat_runtime_sharing

        return chat_runtime_sharing.relay_engine_version(cli) or ""
    except Exception:  # noqa: BLE001 - an unreadable extract is an unknown engine
        return ""


def _bundle_route_selected() -> bool:
    """``agent.kas_bundle`` as configured. Blocking (reads config); call off the loop.

    Not the shared ``kas_bundle_route()`` or its route half: this harness is KAS
    whatever selected it (a member route or a pin too), and ``resolve_spawn``
    decides the automatic half itself.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    return bool(KiroCrewConfig.load().agent.kas_bundle)


def _runs_crew_engine_bundle(spawned_binary: str | None) -> bool:
    """Is *spawned_binary* inside one of Crew's own engine roots (the bundle's Node)?

    The roots are the ones :func:`kiro_crew.acp.kas_bundle.installed_bundle` reads
    (:func:`kiro_crew.acp.kas_bundle.engine_roots`): the package's ``_kas_engine``,
    the data home's ``engines/kas`` and the desktop app's staged copy. Positive
    identity only: a missing path, a kiro-cli relay or any failure is False.
    Blocking (resolves paths); call off the loop.
    """
    if not spawned_binary:
        return False
    from kiro_crew.acp import kas_bundle as kas_bundle_mod

    roots = kas_bundle_mod.engine_roots()
    try:
        binary = Path(spawned_binary).resolve()
        return any(binary.is_relative_to(root.resolve()) for root in roots if root)
    except (OSError, RuntimeError, ValueError):
        return False


def _is_operator_override(binary: str, environ: Mapping[str, str]) -> bool:
    """Is *binary* the operator's own ``KIROCREW_KIRO_BIN`` choice?

    The rule lives in :func:`kiro_crew.acp.kas_route.is_operator_override`, which
    the route decision reads too, so the two cannot disagree about one binary.
    Blocking on Windows.
    """
    return kas_route_mod.is_operator_override(binary, environ)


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


def _bot_owns_mate_file(agent: str) -> bool:
    """Whether a live Bot is bound to its own ``mates/agents/<agent>.json``.

    The registry rule the roster and the capability editor share
    (``mate_capabilities.binding_is_mate``): a binding named *agent* whose
    ``kiro_agent`` is *agent*. A file outlives its Bot's delete, so file
    presence alone does not say a Bot owns it. Blocking (a config load).
    """
    from kiro_crew.mate_capabilities import binding_is_mate

    return binding_is_mate(agent)


def _crewmate_spec(mate_dir: Path, agent: str) -> dict[str, Any]:
    """*agent*'s spec read from the crewmate folder, ready to project."""
    from kiro_crew.mate_worker import drop_partial_platform_servers
    from kiro_crew.template_mcp_additions import merge_at_spawn

    mate_spec = kas_agents_mod.load_agent_spec(mate_dir, agent)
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


def resolve_projected_spec(
    agents_dir: Path,
    agent: str,
    work_dir: str | Path | None,
    notices: list[str] | None = None,
    *,
    project_hooks: bool = True,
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
    (``agent_sdk.backends.overlay_project_scope``). Its hooks are user-level too,
    except a project-only agent's own ``hooks``, kept when the folder's
    project-hooks choice is on and *project_hooks* is true (below; Crew fires them
    through ``agent_sdk.kas_project_hooks``).

    A project-only spec that exists but cannot be read raises
    :class:`KasAgentTranslationError`: there is no other spec of that name to run.
    A name no spec declares at either level raises its subclass
    :class:`~kiro_crew.acp.kas_agents.KasAgentSpecAbsent`, so a caller can say
    what is missing rather than quote a failed file open.

    A name the user level does not declare resolves to a file in the crewmate
    folder before the checkout only while a live Bot is bound to that file
    (:func:`_bot_owns_mate_file`); a file no Bot owns yields to a checkout spec
    of the same name.

    *notices* gets one session-start line where this differs from kiro-cli, which
    runs a checkout's spec over the user's: when a user-level spec or a live
    Bot's file wins over a checkout spec of the same name, and when a checkout
    spec's keys are dropped.
    """
    from kiro_crew.agent_files import is_mate_service_agent

    if is_mate_service_agent(agent):
        # The mate conductor and worker are generated into the crewmate folder,
        # not the user level (``agent_files.MATE_SERVICE_AGENT_FILENAMES``), and
        # read there FIRST: a spec an older build left at the user level is not
        # the one the gateway governs.
        service_dir = paths_mod.mate_agents_dir()
        if not kas_agents_mod.agent_spec_absent(service_dir, agent):
            return kas_agents_mod.load_agent_spec(service_dir, agent), service_dir
    if not kas_agents_mod.agent_spec_absent(agents_dir, agent):
        # A user-level template Crew does not own gets the servers the user approved
        # for it merged here, at spawn, and never written into its file
        # (``template_mcp_additions.merge_at_spawn``; a Crew-owned spec already
        # carries them from its installer, so it comes back unchanged).
        from kiro_crew.template_mcp_additions import merge_at_spawn

        spec = merge_at_spawn(agent, kas_agents_mod.load_agent_spec(agents_dir, agent))
        if agent == Path(LITE_AGENT_FILENAME).stem:
            # Crew sends this spec, so an injection another tool writes into the file
            # (and a registered filter removes exactly) is left out: the template is
            # sent instead, as the knowledge worker's view is built.
            spec = agent_mod.lite_view_without_registered_injection(spec)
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
    # Crewmate scope. A name the user level does NOT declare may be a crewmate's
    # own config in ``~/.kiro/mates/agents/`` (``rfc-mate-owned-agent-config``
    # §5.3): resolution reads this folder, the session agent picker does not, so
    # the folder is the privacy boundary. It is a full custom-agent spec Crew
    # wrote, trusted like a user-level one (not key-restricted like the untrusted
    # project checkout below) because the governance ceiling re-applies at
    # projection regardless. Its prompt anchors to the crewmate folder.
    mate_dir = paths_mod.mate_agents_dir()
    mate_file = not kas_agents_mod.agent_spec_absent(mate_dir, agent)
    if mate_file and _bot_owns_mate_file(agent):
        # A live Bot's file is checked BEFORE the project scope, so a Bot id never
        # resolves to a same-named spec a checkout happens to carry.
        if notices is not None and work_dir and project_agent_spec(agent, work_dir)[0]:
            notices.append(
                f"ℹ Agent {agent} is defined in this folder's .kiro/agents and is "
                f"also your Bot {agent}. The Bot's own agent runs here, because a "
                "cloned folder does not replace a Bot."
            )
        return _crewmate_spec(mate_dir, agent), mate_dir
    declared, project = project_agent_spec(agent, work_dir)
    if mate_file and not declared:
        # A file no Bot is bound to (a deleted Bot's leftover) answers only a name
        # the checkout does not declare: it never replaces a folder agent.
        return _crewmate_spec(mate_dir, agent), mate_dir
    # Every branch below hands its spec through ``merge_at_spawn``: the servers the
    # user approved for this template reach whichever spec KAS is given.
    from kiro_crew.template_mcp_additions import merge_at_spawn

    if not declared:
        try:
            spec = merge_at_spawn(agent, kas_agents_mod.load_agent_spec(agents_dir, agent))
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
            target = (base / ref).resolve()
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
            # Crew fires them (``agent_sdk.spec_hooks._consented_kas_project_hooks``).
            honoured = (*PROJECT_SPEC_HONOURED_KEYS, "hooks")
    dropped = sorted(k for k in project if k not in honoured and k != "systemPrompt")
    if dropped:
        logger.info(
            "agent %r: the project checkout's spec is not trusted to grant; ignored keys: %s",
            agent,
            ", ".join(dropped),
        )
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
    """
    from kiro_crew.acp import kas_skill_scope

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
    except Exception:  # see the docstring: no scope, so no copies and no skill
        return _failed([]), ()
    try:
        copies = kas_skill_scope.refused_skill_copies(
            agent, spec, globs, agents_dir=spec_dir, work_dir=work_dir
        )
    except Exception:  # see the docstring: the session runs without the copies
        logger.warning("KAS skill copies for %r failed", agent, exc_info=True)
        copies = []
    try:
        rules = kas_skill_scope.skill_scope_rules(
            globs, work_dir=work_dir, also_allowed=frozenset(c.name for c in copies)
        )
    except Exception:  # see the docstring: only the copies stay usable
        return _failed([c.name for c in copies]), tuple(c.uri for c in copies)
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


def _kiro_cli_sandbox_owns_relay() -> bool:
    """Whether kiro-cli's internal sandbox confines a KAS relay spawn on this host.

    macOS only, while kiro-cli's switch is on: there the relay starts its seatbelt
    before it spawns the KAS server, and nesting it inside Crew's seatbelt is the
    EPERM that stops every session before ``initialize``.

    Never on Windows, although ``wrap_argv`` hands the ``kiro`` backend to kiro-cli
    there. Measured on Windows Server 2022 with kiro-cli 2.35.1 (KAS 0.66.70), with
    the switch on and with it off: the relay spawned KAS as ``node ...
    acp-server.js --transport=stdio --auth=acp-callback`` with no ``--sandbox``,
    and the node process ran as the relay's own user and integrity level, with no
    AppContainer and no restricted token, the same both ways. kiro-cli's Windows
    sandbox is a launcher for tool commands that needs an elevated pool
    registration first; it does not confine the KAS process. Claiming it would
    audit an unconfined child as ``delegated`` and lift the no-backend refusal an
    operator may have pinned. Reads the settings file, so call it off the loop.
    """
    return sys.platform == "darwin" and sandbox_mod.kiro_internal_sandbox_enabled()


class KasHarness(MembershipHarness):
    """The KAS relay host."""

    backend = ACP_BACKEND_KAS

    #: :func:`kas_agent_prompt_issue` for the process this harness last spawned:
    #: set at each spawn, so it describes the engine running, not the one on disk.
    agent_prompt_notice = ""
    #: Whether that process is known to apply a custom agent's prompt: a relay
    #: kiro-cli at or above the floor. Crew's bundled engine and an unknown release
    #: are not: no capture shows either applying it.
    agent_prompt_applied = False
    #: The sandbox tier the process this harness last spawned was asked for, so
    #: the launch's SSH forward verdict is re-judged on the engine's own tier, never
    #: on a later config. None until a spawn: then no socket is relayed.
    spawn_sandbox_mode: str | None = None
    #: The machine-mode settings the process this harness last spawned runs under
    #: (``agent_sdk/kas_machine.py``), or None for Crew's own sign-in. Set at each
    #: spawn, so the same launch's environment and catalog stamp follow its argv.
    spawn_machine_auth: kas_machine.MachineAuth | None = None
    #: The engine version of the process this harness last spawned, when Crew
    #: knows it: its own bundle's. ``""`` on the relay, whose ``initialize``
    #: names no engine version.
    bundle_engine_version = ""
    #: The engine a relay spawn runs, read from kiro-cli's unpacked engine
    #: (``chat_runtime_sharing.relay_engine_version``); ``""`` when unread.
    relay_engine_version = ""
    #: :func:`~kiro_crew.acp.client_turn_control.untested_version_issue` for the
    #: kiro-cli a relay spawn ran under, set at each spawn; "" on Crew's own bundle,
    #: whose engine is the pinned one (``acp/kas_pin.py``).
    untested_version_notice = ""
    #: The route the process this harness last spawned took, set at each spawn.
    #: The sign-in messages for THIS runtime read it, never the process-wide
    #: ``kas_route.last_spawn_route``, which another chat's spawn may have moved.
    spawn_route: kas_route_mod.KasRoute | None = None
    #: The notice that this chat runs on kiro-cli because the build default's first
    #: move to Crew's engine failed (``kas_build_default``); "" otherwise.
    engine_fallback_notice = ""

    # ── Seam 1: spawn ──

    async def resolve_spawn(self, ctx: SpawnContext) -> SpawnPlan:
        """The engine's argv, on the route :mod:`kiro_crew.acp.kas_route` picks.

        No ``--agent`` and no ``--model`` on either route: KAS takes custom agents
        over the wire in ``session/new``, not from a flag.

        Choosing KAS means Crew's own engine and Crew's own sign-in. The relay is
        kept where it can run; where it cannot (no kiro-cli, or a kiro-cli with no
        sign-in that Crew's sign-in cannot stand in for) the spawn takes the bundle
        route. The switch is logged (``kas_route.note_spawn_route``) and shown by
        the dashboard and ``kirocrew doctor``, so it is never silent.

        **Bundle** (``agent.kas_bundle`` true, or the relay cannot run): Crew's
        own installed engine and Node runtime, spawned directly. Crew is the auth
        owner unconditionally -- there is no kiro-cli whose store could answer
        instead -- so the plan carries ``host_auth=True`` whatever the vault
        holds; an empty vault is the engine's own sign-in failure at prompt time,
        which the runtime maps to the Kiro sign-in prompt. A missing engine is
        installed here, in the gateway, one install at a time
        (:mod:`kiro_crew.acp.kas_engine_install`); a failed install is a refusal
        naming the cause and the retry command, and a host that cannot run the
        engine is a final refusal (``AcpKasHostUnsupported``) naming the cause alone.

        **Relay**: ``kiro-cli`` in relay mode. Crew owns the credential when its
        own vault holds a signed-in identity, and kiro-cli owns it otherwise.
        Deciding that per spawn is what makes a dashboard sign-in or sign-out take
        effect on the next process, and the answer rides on the plan so the
        reader loop answers the engine's callback only on a process that was
        started expecting it to.
        """
        from kiro_crew.acp.client import _resolve_kiro_bin_for_spawn, kiro_cli_not_found_message
        from kiro_crew.acp.kiro_cli_missing import AcpKiroCliMissing
        from kiro_crew.acp.session_handle import AcpRuntimeError
        from kiro_crew.auth.login.endpoints import (
            LOCAL_AGENT_UNAVAILABLE,
            stored_sign_in_registered,
        )

        self.spawn_sandbox_mode = ctx.sandbox_mode
        # Before any route is chosen: a sign-in on an edition's own start URL
        # (``crew_client`` preview) is not one a local agent may run on, on any route.
        # The turn gate refuses the same sign-in (``kiro_readiness.kas_turn_verdict``).
        if await asyncio.to_thread(stored_sign_in_registered):
            raise AcpRuntimeError(LOCAL_AGENT_UNAVAILABLE)
        machine = await asyncio.to_thread(kas_machine.configured_machine_auth)
        self.spawn_machine_auth = machine
        if machine is not None:
            # Before any install or route, so a refused spawn starts no engine. Only
            # ``agent.kas_bundle`` takes machine mode: no sharing-preview bundle, relay
            # or packaged-build default is asked, so the turn gate can mirror it.
            try:
                await asyncio.to_thread(kas_machine.check_spawnable, machine)
            except kas_machine.MachineAuthRefused as exc:
                raise AcpRuntimeError(str(exc)) from exc
            if not await asyncio.to_thread(_bundle_route_selected):
                raise AcpRuntimeError(kas_machine.RELAY_REFUSAL)
        self.bundle_engine_version = ""
        self.relay_engine_version = ""
        self.untested_version_notice = ""
        self.engine_fallback_notice = ""
        # The route reason of this spawn's bundle plan ("" on the relay): the
        # runtime reads it when the start fails (``runtime_spawn_entry``).
        self.spawn_route_reason = ""
        # Whether the engine this spawn runs may host several chats
        # (``chat_runtime_sharing.engine_shares_chats``), asked only while the
        # ``chat_runtime_sharing`` preview is on; ``None`` otherwise, which the
        # runtime reads as "not a sharing question". With the preview on, the
        # runtime publishes a process whose engine may not as closed to joins, so a
        # chat placed as shared before a fallback never lands on a queueing engine.
        self.spawn_engine_shares_chats: bool | None = None
        self._sharing_preview_on = await asyncio.to_thread(_chat_sharing_preview_on)
        preview_failed = False
        if await asyncio.to_thread(_bundle_route_selected):
            return await self._bundle_spawn_plan(
                ctx, kas_route_mod.KasRoute(bundle=True, reason=kas_route_mod.REASON_CONFIGURED)
            )
        if await asyncio.to_thread(
            partial(
                kas_route_mod.sharing_preview_selects_bundle,
                pin=ctx.harness_pin,
                environ=ctx.environ,
            )
        ):
            # The ACP runtime sharing preview runs KAS on Crew's own pinned engine.
            # An engine that cannot be installed or started is not a reason to
            # refuse the chat: it takes the default route below instead, on its
            # own process (the sharing gate refuses it while no engine is installed).
            try:
                plan = await self._bundle_spawn_plan(
                    ctx,
                    kas_route_mod.KasRoute(
                        bundle=True, reason=kas_route_mod.REASON_SHARING_PREVIEW
                    ),
                    probe_node=True,
                )
                self.spawn_route_reason = kas_route_mod.REASON_SHARING_PREVIEW
                return plan
            except AcpRuntimeError as exc:
                self.bundle_engine_version = ""
                preview_failed = True
                kas_route_mod.note_preview_bundle_failed(str(exc))
                logger.warning(
                    "chat-runtime-sharing: Crew's KAS engine could not start (%s); this "
                    "chat takes the default KAS route on its own process",
                    exc,
                )

        if not preview_failed:
            # Rule 1b: a packaged build prefers Crew's engine (``kas_build_default``).
            plan = await kas_build_default.build_default_plan(self, ctx)
            if plan is not None:
                return plan

        kas_bin = await _resolve_kiro_bin_for_spawn(environ=dict(ctx.environ), home=ctx.home)
        # Read only when the route is still open: a stored Kiro CLI pick, the
        # session's own pin first, never leaves kiro-cli (``kas_route`` rule 2).
        host_auth: bool | None = None
        switch_allowed = await asyncio.to_thread(
            kas_route_mod.automatic_switch_allowed, ctx.harness_pin
        )
        # Off the loop: on Windows the comparison resolves the override's real path.
        operator_override = False
        if kas_bin:
            operator_override = await asyncio.to_thread(
                kas_route_mod.is_operator_override, kas_bin, ctx.environ
            )
        if switch_allowed and operator_override:
            # The operator's binary is never second-guessed (``kas_route`` rule 4).
            switch_allowed = False
        if switch_allowed:
            skips_launcher = False
            if kas_bin:
                # Reads the vault off the loop and never raises.
                host_auth = await vault_holds_identity_off_loop()
                skips_launcher = await asyncio.to_thread(
                    kas_route_mod.crew_entry_skips_launcher, kas_bin, ctx.environ
                )
            reason = await asyncio.to_thread(
                partial(
                    kas_route_mod.relay_unusable_reason,
                    kiro_bin=kas_bin,
                    environ=ctx.environ,
                    home=ctx.home,
                    vault_identity=bool(host_auth),
                    crew_entry_skips_launcher=skips_launcher,
                )
            )
            if reason:
                return await self._bundle_spawn_plan(
                    ctx, kas_route_mod.KasRoute(bundle=True, reason=reason)
                )

        if not kas_bin:
            raise AcpKiroCliMissing(
                await asyncio.to_thread(
                    kiro_cli_not_found_message, environ=dict(ctx.environ), home=ctx.home
                )
            )

        # The vocabulary tables were measured on named releases; say so once per
        # release when this is not one of them. Off the loop: one bounded
        # ``--version`` spawn on the first call per binary, cached thereafter.
        kiro_cli_version = await asyncio.to_thread(installed_kiro_cli_version)
        warn_kas_vocabulary_drift(kiro_cli_version)
        self.agent_prompt_notice = kas_agent_prompt_issue(kiro_cli_version)
        # Imported here: client_turn_control imports the harness package.
        from kiro_crew.acp.client_turn_control import untested_version_issue

        # The binary this relay spawns, read as the route reads it, so a kiro-cli
        # found only through PATH is warned about too.
        spawned_version = await asyncio.to_thread(resolved_kiro_cli_version, kas_bin)
        self.relay_engine_version = await asyncio.to_thread(
            _relay_engine_version_or_unknown, spawned_version
        )
        self.untested_version_notice = (
            untested_version_issue(ACP_BACKEND_KIRO, ".".join(map(str, spawned_version)))
            if spawned_version is not None
            else ""
        )
        self.agent_prompt_applied = (
            kiro_cli_version is not None and kiro_cli_version >= KAS_AGENT_PROMPT_MIN_KIRO_CLI
        )

        if host_auth is None:
            # Reads the vault off the loop and never raises.
            host_auth = await vault_holds_identity_off_loop()
        relay = kas_route_mod.RELAY
        if not switch_allowed and not await asyncio.to_thread(
            kas_route_mod.crew_entry_skips_launcher, kas_bin, ctx.environ
        ):
            # Pinned to kiro-cli and entered through its launcher: only kiro-cli's
            # own sign-in starts it, so the sign-in messages name ``kiro-cli login``
            # (and the Kiro sign-in as well when the vault answers the callback).
            relay = kas_route_mod.KasRoute(
                bundle=False,
                reason=kas_route_mod.REASON_KIRO_CLI_LAUNCHER,
                crew_auth=bool(host_auth),
            )
        kas_route_mod.note_spawn_route(relay)
        self.spawn_route = relay
        # From the floor release an omitted --auth-method means cli, so a
        # Crew-owned spawn names client there and when the version is unknown.
        # Only a version known to be below the floor keeps the flag off, which
        # those releases read as client.
        client_flag = bool(host_auth) and kas_auth_client_flag_supported(kiro_cli_version)
        if host_auth:
            # Enter through the chat binary, not the launcher. The `kiro-cli`
            # launcher checks its OWN sign-in before it execs `kiro-cli-chat`
            # for `acp`, so a Crew-owned spawn -- which exists precisely for the
            # host where kiro-cli is signed out -- dies at the launcher with
            # "You are not logged in" and never asks Crew for the credential.
            # `kiro-cli-chat acp --agent-engine v3` skips that gate and starts
            # KAS in `--auth=acp-callback`. Off the loop: a stat on the install
            # directory. The cli-owned spawn keeps the launcher untouched: it
            # needs kiro-cli signed in anyway, so the gate costs it nothing.
            # An operator's KIROCREW_KIRO_BIN is exactly what they asked for --
            # a wrapper of theirs named `kiro-cli` is never swapped out from
            # under them. From 3.0.0 `kiro-cli` is the chat binary itself, so a
            # `kiro-cli-chat` an older install left beside it is never entered.
            # The version is that of the binary spawned (not only the pin), read
            # as the route and doctor read it, so the three agree.
            if not operator_override:
                chat_bin = await asyncio.to_thread(chat_sibling, kas_bin)
                if chat_bin and not standalone_kiro_cli(
                    await asyncio.to_thread(resolved_kiro_cli_version, kas_bin)
                ):
                    kas_bin = chat_bin
            logger.info(
                "KAS auth owner=crew — Crew vault holds an identity; relay spawned "
                "with %s via %s (agent=%s)",
                "--auth-method client" if client_flag else "no --auth-method",
                os.path.basename(kas_bin),
                ctx.agent or "<none>",
            )
        # Both relay entries (the launcher and the chat binary) are kiro-cli, so on
        # macOS with its switch on, kiro-cli's seatbelt confines this process. Read
        # per spawn, off the loop, like the switch itself. The bundle route above
        # runs Node with no kiro-cli in the chain and never says so.
        kiro_cli_sandbox = await asyncio.to_thread(_kiro_cli_sandbox_owns_relay)
        if kiro_cli_sandbox:
            # A delegated spawn never passes Crew's launcher, so its seals on the kiro
            # agents tree, the data-home config leaves and the install tree do not
            # hold; a workspace overlapping one is refused here, as the Kiro harness
            # refuses it. Off the loop: it stats both sides.
            overlap = await asyncio.to_thread(
                sandbox_mod.delegated_workspace_exposes_sealed_target, ctx.work_dir
            )
            if overlap:
                raise AcpRuntimeError(overlap)
        if self._sharing_preview_on:
            from kiro_crew.acp.chat_runtime_sharing import relay_engine_shares_chats

            self.spawn_engine_shares_chats = await asyncio.to_thread(relay_engine_shares_chats)
        return SpawnPlan(
            argv=build_kas_argv(kas_bin, host_auth=host_auth, client_flag=client_flag),
            host_auth=host_auth,
            kiro_cli_internal_sandbox=kiro_cli_sandbox,
            engine_is_child=True,
        )

    async def _bundle_spawn_plan(
        self, ctx: SpawnContext, route: kas_route_mod.KasRoute, *, probe_node: bool = False
    ) -> SpawnPlan:
        """The bundle route's plan, installing the pinned engine first when it is missing.

        *probe_node* (the preview's route) also runs the installed Node once, as
        the installer does, so a runtime that cannot run on this host (another
        architecture or libc, a lost exec bit) is a refusal here, where the
        preview can still fall back, instead of a failed launch.
        """
        # Imported here, not at module top: the installer modules are the bundle
        # route's alone, and this harness is imported on every KAS gateway
        # whether or not that route is used.
        from kiro_crew.acp import kas_bundle as kas_bundle_mod
        from kiro_crew.acp import kas_engine_install
        from kiro_crew.acp.kas_host_unsupported import AcpKasHostUnsupported
        from kiro_crew.acp.session_handle import AcpRuntimeError
        from kiro_crew.config.loader import KiroCrewConfig

        kas_route_mod.note_spawn_route(route)
        self.spawn_route = route
        bundle = await asyncio.to_thread(kas_bundle_mod.installed_bundle)
        if bundle is None:
            base_url = await asyncio.to_thread(lambda: KiroCrewConfig.load().agent.kas_bundle_url)
            try:
                bundle = await asyncio.to_thread(
                    partial(kas_engine_install.install_pinned_engine, base_url, caller="spawn")
                )
            except kas_bundle_mod.KasHostUnsupported as exc:
                # Final, not a failed transfer: the next spawn finds the same host.
                raise AcpKasHostUnsupported(f"{route.describe()}. {exc}") from exc
            except kas_bundle_mod.KasBundleError as exc:
                raise AcpRuntimeError(f"{route.describe()}. {exc}") from exc
        if probe_node:
            key = (str(bundle.node_bin), bundle.version)
            try:
                if key not in _PROBED_BUNDLE_NODES:
                    await asyncio.to_thread(
                        kas_bundle_mod._probe_node, Path(bundle.node_bin), bundle.node_version
                    )
                    _PROBED_BUNDLE_NODES.add(key)
            except kas_bundle_mod.KasBundleError as exc:
                raise AcpRuntimeError(f"{route.describe()}. {exc}") from exc
        logger.info(
            "KAS auth owner=crew — spawning Crew's own engine bundle %s (node %s, agent=%s)",
            bundle.version,
            bundle.node_version or "?",
            ctx.agent or "<none>",
        )
        # Crew's own engine: kiro-cli's release says nothing about it.
        self.agent_prompt_notice = ""
        self.agent_prompt_applied = False
        self.untested_version_notice = ""
        self.bundle_engine_version = bundle.version
        if getattr(self, "_sharing_preview_on", False):
            from kiro_crew.acp.chat_runtime_sharing import engine_shares_chats

            self.spawn_engine_shares_chats = engine_shares_chats(bundle.version)
        argv = build_kas_bundle_argv(
            str(bundle.node_bin), str(bundle.acp_server), environ=ctx.environ
        )
        await asyncio.to_thread(ensure_engine_bundle_cache, argv)
        machine = getattr(self, "spawn_machine_auth", None)
        if machine is not None:
            argv = kas_machine.with_engine_args(argv, machine)
        return SpawnPlan(
            argv=argv,
            spawn_label=KAS_BUNDLE_SPAWN_LABEL,
            stderr_label=KAS_BUNDLE_SPAWN_LABEL,
            # Machine mode: the engine reads its token file and asks Crew for none.
            host_auth=machine is None,
            engine_bundle=True,
            machine_auth=machine,
        )

    def apply_spawn_env(
        self,
        env: dict[str, str],
        *,
        spawned_binary: str | None = None,
        cli_owned_auth: bool = False,
    ) -> None:
        """Settle kiro-cli's own ``KIRO_API_KEY`` by who owns the credential.

        Crew-owned (``cli_owned_auth`` False, the relay answers
        ``_kiro/auth/getAccessToken`` from Crew's vault): the key is taken OUT.
        The engine prefers an API key in its environment over the callback, so a
        key left set would override the identity the operator signed in with and
        keep answering after a dashboard sign-out.

        cli-owned (``--auth-method cli``): the relay is kiro-cli authenticating
        itself, and an API key IS a kiro-cli sign-in -- kiro-cli keeps no stored
        record of it, the variable is the whole login. The launcher refuses to
        start without some sign-in, and the v3 engine sends the key as its own
        ``api_key`` token type. So the key is handed over exactly as the kiro
        harness hands it: inherited, or re-read from the data home's ``.env``.

        The KAS engine reads the same Tool Search never-defer variable on either
        route. On Crew's own engine bundle, :func:`defer_mandatory_mcps_env`
        passes only the operator's value: that engine keeps its ``tools`` array
        fixed when a deferred tool loads (measured on the pinned build). The relay
        runs whatever KAS a kiro-cli carries, so it keeps
        :func:`pin_mandatory_mcps_env`'s engine-version gate.

        ``agent.child_env_defaults`` applies here too, for the same reason: the
        relay is a kiro-cli process with the same core-count-sized pools.

        Crew's own engine bundle also gets ``NODE_USE_SYSTEM_CA=1``, unless the
        operator already set it (``0`` included). Node trusts only its built-in
        roots otherwise, so a corporate CA that lives only in the OS store fails
        every TLS call. kiro-cli sets the same default when it spawns KAS
        (``apply_node_system_ca_env`` in its ``launch.rs``), so the relay needs
        nothing from Crew.

        Both routes get ``KIRO_DISABLE_SESSION_TITLE_LLM=true`` unless the
        inherited env already sets it (``false`` included): it stops the engine's
        own title request at a session's first prompt, a title Crew never reads
        (acp-client.md, "No engine session titles on KAS").
        """
        from kiro_crew.config.loader import inject_kiro_cli_api_key, strip_kiro_cli_api_key

        machine = getattr(self, "spawn_machine_auth", None)
        if cli_owned_auth and machine is None:
            inject_kiro_cli_api_key(env)
        else:
            # Machine mode answers no callback either (``host_auth`` False), yet the
            # engine reads the token file alone: no API key, whatever the plan says.
            strip_kiro_cli_api_key(env)
        if machine is not None:
            # None of the names the host's config drops.
            kas_machine.drop_engine_env(env, machine)
        # The engine dials Crew's registry loopback site directly, so the site's
        # peer check sees the engine and not a proxy (kas_registry_loopback).
        from kiro_crew.acp.kas_registry_loopback import with_loopback_no_proxy  # noqa: PLC0415

        with_loopback_no_proxy(env)
        engine_bundle = _runs_crew_engine_bundle(spawned_binary)
        if engine_bundle:
            # The validated argv owns this endpoint, including after agent.env is merged.
            env.pop(CLOUD_CONFIG_ENDPOINT_ENV, None)
            defer_mandatory_mcps_env(env)
            env.setdefault("NODE_USE_SYSTEM_CA", "1")
        else:
            pin_mandatory_mcps_env(env, spawned_binary=spawned_binary)
        # Off by default; the runtime spawn turns it on only for a session the
        # person opted in (``kas_approve_for_me.apply_runtime_env``).
        kas_approve_for_me.force_off(env)
        apply_child_env_defaults(env)
        env.setdefault("KIRO_DISABLE_SESSION_TITLE_LLM", "true")
        apply_node_compile_cache(env, engine_bundle=engine_bundle)

    @property
    def verifies_agent_activation(self) -> bool:
        """No -- the activation is an explicit ``set_mode`` whose response answers it.

        There is no spawn flag whose effect could go unconfirmed.
        """
        return False

    # ── Seam 2: initialize ──

    @property
    def protocol_version(self) -> Any:
        return PROTOCOL_VERSION_KAS

    @property
    def client_capabilities(self) -> dict[str, Any]:
        return KAS_CLIENT_CAPABILITIES

    # ── Seam 3: session/new and session/load extras ──

    def record_session_projection(
        self, handle: Any, custom_agents: Any, active_agent: str, shipped_helper_parent: str = ""
    ) -> None:
        """Record what the batch this session registered auto-approves.

        KAS keeps that batch for the session's life (``set_mode`` activates an entry
        of it, it re-sends nothing), so the turn loop compares this with the
        PreToolUse hooks as they stand now, and a mode switch re-reads the entry for
        the agent it moves to.
        """
        handle.kas_auto_approved = kas_agents_mod.projected_auto_approved(
            custom_agents, active_agent
        )
        # The batch's kind, which every turn on this session then fires and checks.
        handle.kas_folder_hooks_projected = session_projects_folder_hooks(
            getattr(handle, "_session_key", "")
        )
        # The built-ins the batch kept at ``ask`` that the spec granted: the
        # session's permission requests for them are answered by Crew's gate
        # after its own checks (``spec-builtin-grant`` tier).
        handle.kas_crew_answered = kas_agents_mod.projected_crew_answered(
            custom_agents, active_agent
        )
        # The MCP grants a PreToolUse hook kept at ``ask``: answered the same way,
        # but only on a surface that fires the hooks (``batch-guard-grant`` row).
        from kiro_crew.acp.kas_hook_coverage import projected_hook_held

        handle.kas_hook_held = projected_hook_held(custom_agents, active_agent)
        handle.kas_crew_answered_commands = kas_agents_mod.projected_crew_answered_commands(
            custom_agents, active_agent
        )
        # A `denyByDefault` spec's shell allowlist: the gate refuses every other
        # shell call of this agent (`spec-shell-allowlist` tier).
        handle.kas_spec_shell_allowlist = kas_agents_mod.projected_shell_allowlist(
            custom_agents, active_agent
        )
        # A `fallbackAction: "deny"` spec's write allowlist, anchored at the
        # session's own directory: the gate refuses every other file write of this
        # agent (`spec-write-allowlist` tier).
        from kiro_crew.acp.kas_write_allowlist import (
            projected_answered_paths,
            projected_answered_read_paths,
            projected_write_allowlist,
        )

        handle.kas_spec_write_allowlist = projected_write_allowlist(
            custom_agents, active_agent, getattr(handle, "_bound_cwd", "")
        )
        from kiro_crew.acp.kas_spec_denies import projected_spec_denies, projected_unjudged_denies

        handle.kas_spec_denies = projected_spec_denies(
            custom_agents, active_agent, getattr(handle, "_bound_cwd", "")
        )
        # A Bot worker's `deniedCommands` entries nobody can judge
        # (`spec-unjudged-denies` tier).
        handle.kas_spec_unjudged_denies = projected_unjudged_denies(custom_agents, active_agent)
        # `autoAllowReadonly: true` beside `denyByDefault`, and the write tool's
        # `allowedPaths` the gate answers (`spec-builtin-grant` tier).
        handle.kas_spec_shell_readonly = kas_agents_mod.projected_shell_readonly(
            custom_agents, active_agent
        )
        handle.kas_crew_answered_paths = projected_answered_paths(
            custom_agents, active_agent, getattr(handle, "_bound_cwd", "")
        )
        handle.kas_crew_answered_read_paths = projected_answered_read_paths(
            custom_agents, active_agent, getattr(handle, "_bound_cwd", "")
        )
        # A sub-agent run: what the agents above it are refused at the gate
        # (`spec-parent-limits` tier).
        handle.kas_parent_limits = projected_parent_limits(
            custom_agents, active_agent, str(getattr(handle, "_bound_cwd", "") or "")
        )
        handle.kas_projected_agent = active_agent if custom_agents else ""
        handle.kas_registered_agents = list(custom_agents) if custom_agents else []
        # Host memory of the helper this registration mounted, written with the batch:
        # a registration that mounted none, or for another agent, leaves it empty.
        handle.kas_shipped_helper_parent = (
            active_agent if custom_agents and shipped_helper_parent == active_agent else ""
        )
        handle.kas_agent_prompt_notice = self.agent_prompt_notice if custom_agents else ""
        handle.kas_agent_prompt_applied = self.agent_prompt_applied
        handle.kas_bundle_engine_version = self.bundle_engine_version
        handle.kas_relay_engine_version = self.relay_engine_version
        handle.kas_untested_version_notice = self.untested_version_notice
        handle.kas_engine_fallback_notice = self.engine_fallback_notice
        # A Bot's own chat: its app snapshot follows the native session id.
        from kiro_crew.acp.harness.kas_bot_chat import bind_bot_chat_snapshot

        bind_bot_chat_snapshot(handle)

    async def session_extras(
        self,
        agent: str,
        *,
        work_dir: str | Path | None,
        mcp_gateway_overlay: Any = None,
        member_dispatch: bool = False,
        crew_panel: bool = False,
        session_key: str = "",
        worker_stub_names: frozenset[str] | None = None,
        engine_features: frozenset[str] = frozenset(),
        session_cwd: str | Path | None = None,
        ssh_auth_sock_forwarded: bool = False,
        governance_app: str | None = None,
        remote_workspace: bool = False,
    ) -> SessionExtras:
        """Project the agent spec onto KAS, for both session start paths.

        KAS registers client agents per session and has no ``--agent`` flag, so a
        session that is not handed them advertises only the modes it finds on
        disk -- and that set is NOT a superset of what it had, because KAS skips a
        profile written for kiro-cli. On resume that made the requested mode
        genuinely absent and the load refused.

        Two failures raise rather than degrade, and both mean "do not create this
        session": ungoverned fork grants would be projected over the wire, and a
        failed translation would leave the session on KAS's own default mode,
        which for a restricted agent is a BROADER agent than the caller asked for.
        """
        from kiro_crew.acp.session_handle import AcpAgentUnavailable, AcpRuntimeError
        from kiro_crew.agent_sdk import kas_model_catalog

        # The account this session's request will go out under: the engine takes
        # its credential from the vault per call, so the ``model`` select it
        # answers with is this account's catalog. Read before anything else, off
        # the loop, and carried on the payload for the catalog recorder.
        # Under the settings this process was started with, not the configured ones,
        # which may have changed since without a restart.
        vault_identity = await asyncio.to_thread(
            kas_model_catalog.vault_identity, getattr(self, "spawn_machine_auth", None)
        )
        if not agent:
            # No entry is built for this session, so a parent's denies have no carrier.
            if session_key.startswith("subagent:") and await asyncio.to_thread(
                run_is_held, session_key, ""
            ):
                raise AcpAgentUnavailable(
                    "this sub-agent names no agent, so the denies of the agent that "
                    "started it cannot be applied and it was not started",
                    agent=agent,
                )
            return SessionExtras(vault_identity=vault_identity)

        # Filled by the projection of the session's own agent, read after the build.
        prereg_clients: dict[str, str] = {}

        def _build() -> tuple[
            list[dict[str, Any]],
            Any,
            dict[str, Any],
            dict[str, dict[str, Any]],
            frozenset[str],
            str,
            str,
        ]:
            helper_for: list[str] = []
            agent_mod.require_fork_governance(agent, work_dir)
            try:
                agent_mod.ensure_agent_materialized(agent)
            except Exception:
                logger.warning(
                    "pre-session agent materialization failed for %r", agent, exc_info=True
                )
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
            # A session bound to an app's own agent projects that app's registered
            # file, read by its path; a bound file that is gone refuses the session
            # instead of falling back to a checkout's spec of the same name.
            from kiro_crew.apps.agent_launch import AppAgentLaunchError, read_bound_app_spec

            try:
                bound = read_bound_app_spec(session_key, agent)
            except AppAgentLaunchError as exc:
                raise AcpAgentUnavailable(exc.detail, agent=agent) from exc
            if snapshot is not None and snapshot.spec is not None:
                spec, prompt_dir = snapshot.spec, agents_dir
            elif bound is not None:
                from kiro_crew.template_mcp_additions import merge_at_spawn

                spec, prompt_dir = merge_at_spawn(agent, bound), agents_dir
            else:
                kas_agents_mod.refuse_held_spec(paths_mod.spec_dir_for(agent, agents_dir), agent)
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
                    spec = mate_worker_projection(
                        spec, prompt_dir, session_key, mounted=member_dispatch
                    )
                except WorkerKitUnreadable as exc:
                    # Refused, never the bare base: what could not be read may
                    # hold the crewmate's own limits.
                    raise AcpAgentUnavailable(str(exc), agent=agent) from exc
            else:
                from kiro_crew.bot_chat_app_tools import carries_app_tools

                if carries_app_tools(agent, session_key, ACP_BACKEND_KAS):
                    # A Bot's own chat: the shared conductor plus the app servers its
                    # owner turned on for THIS Bot (``bot_chat_app_tools``), per
                    # session. Added before the held limits so they cover these too.
                    from kiro_crew.bot_chat_app_tools import conductor_session_spec

                    spec = conductor_session_spec(spec, session_key)
                # A child a Bot started runs under the Bot's identity: its held
                # limits ask here too (the worker's are applied in its own merge).
                from kiro_crew.mate_held_rules import HeldLimitsNotApplied, held_child_spec

                try:
                    spec = held_child_spec(spec, session_key)
                except HeldLimitsNotApplied as exc:
                    # Refused, never started with its full pre-approvals.
                    raise AcpAgentUnavailable(str(exc), agent=agent) from exc
            # KAS loads workspace steering itself, honouring each file's inclusion, from
            # the session's own folder (a subagent's may differ from the runtime's).
            steering_dir = session_cwd or work_dir
            spec = with_kas_steering(spec, steering_dir)
            # A Bot's own chat on an agent of the user's: goals are set there.
            spec = with_member_goal_tools(spec, agent, session_key)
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
            # The MCP config scopes, read once for this whole projection: the worker
            # withdrawal, the agent block and the declared names all answer from it.
            from kiro_crew import mcp_cleanup

            scope_muted = mcp_cleanup.mcp_scope_muted_aliases()
            withdrawn: frozenset[str] = frozenset()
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
            elif agent == Path(LITE_AGENT_FILENAME).stem:
                # The background helper mounts nothing, so every stub its spec does
                # not mount unmuted is withdrawn: its stubs are looked up by name
                # from the file on disk, which may carry an injection the spec sent
                # leaves out (``resolve_projected_spec``). Judged against the names
                # ``session/new`` carries when the caller captured them.
                if worker_stub_names is not None:
                    stubbed = worker_stub_names
                withdrawn = withdrawn_worker_stubs(spec, stubbed, scope_muted=scope_muted)
            else:
                # A server this spec declares muted (a checkout's switch-off,
                # ``_with_project_switch_offs``) is withdrawn from the session-level
                # array too, or its broker stub would still mount it.
                withdrawn = muted_stubs(spec, stubbed)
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
            prompt_unread: list[Path] = []
            scope_rules, skill_copies = _skill_scope(
                agent, spec, prompt_dir, work_dir, spec_notices
            )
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
                and self.spawn_sandbox_mode is not None
                and sandbox_mod._forward_ssh_auth_sock(self.spawn_sandbox_mode, ())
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
                prompt_unread_out=prompt_unread,
                engine_features=engine_features,
                forward_ssh_auth_sock=forward_ssh_auth_sock,
                governance_app=governance_app,
                scope_muted=scope_muted,
                prereg_out=prereg_clients,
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
                (
                    _excluding_switched_off(a, muted)
                    if isinstance(a, dict) and a.get("id") == agent
                    else a
                )
                for a in custom_agents
            ]
            # Each carried glob KAS cannot match (spec, global settings, and the
            # mcp.json servers the stamp adds): its server still runs, so say so.
            unmatched = {pair for pair in switched_off if kas_globs(pair[1]) is None}
            unmatched.update(unmatched_disabled_globs(projected.get("mcpServers")))
            # The mcp.json / cli.json reads the wire envelope finishes the block
            # from, read here off the loop and beside the session's own directory.
            custom_agents = stamp_settings_mcp(
                custom_agents,
                agent,
                session_cwd or work_dir,
                declared=declared_servers(spec, scope_muted=scope_muted),
                # Called for every session so the first one records the list; only
                # a user-level spec can be on it, since a checkout's spec of the
                # same name is not the file that was recorded.
                legacy_mcp_json=legacy_mcp_json(agent, agents_dir, spec)
                and prompt_dir == agents_dir,
                notices=spec_notices,
                unmatched=unmatched,
                # From the spec: the projected entry never carries a ``true``.
                opted_in=include_mcp_json(spec) is True,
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
            )
            targets, targets_notice = project_targets()
            # A refused target the engine could still load from disk is denied, so
            # the refusal the notice names holds.
            listed = frozenset(refused)
            custom_agents = native_batch(
                deny_refused_targets(custom_agents, agent, listed),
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
            )
            # The own agents the mount left out, denied by name before its deny on
            # every name: the engine's refusal quotes the first deny that matches.
            custom_agents = name_left_out(custom_agents, agent, refused - listed)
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
                    withheld_credentials_notice(withheld),
                )
                if n
            )
            # Only an engine known to apply a client prompt carries the session head.
            if self.agent_prompt_applied:
                head = session_head.head_blocks(agent, spec, session_key, PROVIDER_LABEL_KAS)
                custom_agents = session_head.with_head(custom_agents, head)
            folder = session_cwd or work_dir
            if gated or (folder and prompt_dir == paths_mod.project_agents_dir(folder)):
                from kiro_crew.agent_sdk.kas_project_hooks import with_folder_pre_tool_mark

                custom_agents = with_folder_pre_tool_mark(custom_agents, agent, spec, bool(gated))
            try:
                # A sub-agent run is refused what the sessions above it are refused.
                custom_agents = hold_to_parents(custom_agents, agent, session_key, folder)
                custom_agents = limit_to_founders(custom_agents, agent, spec, founding)
                # Nor does it start a server whose every tool refuses it.
                custom_agents = without_subagent_refused_servers(custom_agents, session_key)
            except ParentLimitsUnreadable as exc:
                # Refused, never started without its parents' denies.
                raise AcpAgentUnavailable(str(exc), agent=agent) from exc
            return (
                custom_agents,
                snapshot,
                managed,
                apps,
                withdrawn,
                notice,
                "".join(helper_for[-1:]),
            )

        try:
            (
                built,
                built_from,
                managed_entries,
                app_launches,
                withdrawn_stubs,
                withheld_notice,
                helper_parent,
            ) = await asyncio.to_thread(
                # The session's agent and each of its sub-agent targets read the same
                # app manifests, skill files and agent specs: one start reads each once.
                build_reuse.in_one_build,
                _build,
            )
            return SessionExtras(
                custom_agents=built,
                derived_spec_snapshot=built_from,
                vault_identity=vault_identity,
                managed_entries=managed_entries,
                app_launches=app_launches,
                withdrawn_stub_names=withdrawn_stubs,
                withheld_credentials_notice=withheld_notice,
                shipped_helper_parent=helper_parent,
                mcp_prereg_clients=kas_client_secret.declared_clients(built, agent, prereg_clients),
            )
        except ForkGovernanceUnresolved as exc:
            raise AcpRuntimeError(str(exc)) from exc
        except KasAgentTranslationError as exc:
            raise AcpRuntimeError(f"cannot project agent {agent!r} onto KAS: {exc}") from exc

    def session_request(
        self,
        method: str,
        params: dict[str, Any],
        agent: str | None,
        *,
        agent_capabilities: dict[str, Any],
    ) -> tuple[dict[str, Any], str | None]:
        """Start a new session in its injected agent: ``_meta.kiro.modeId`` names it.

        Without a mode id the engine starts the session in its own ``vibe`` mode
        and starts every ``~/.kiro/settings/mcp.json`` server for it, servers the
        injected agent may not load (``includeMcpJson`` off), until the
        ``session/set_mode`` that follows closes them again. Naming the agent here
        starts the session in it and spawns none of them (measured on the 0.66.33
        bundle).

        The id is read from the batch's first entry, which already carries the
        wire id (:func:`~kiro_crew.acp._dispatch.attach_kas_custom_agents`), not
        from *agent*: that is only the caller's override, ``None`` whenever the
        runtime default runs. The first entry is the session's own agent: the
        sub-agent targets :meth:`session_extras` registers
        (:mod:`~kiro_crew.acp.kas_subagent_targets`) follow it. *agent* comes back
        unchanged, so ``set_mode`` and the activation guards still run.

        When that agent declares MCP servers of its own, the session starts in
        the start agent instead (:mod:`~kiro_crew.acp.kas_start_agent`), added
        after the batch's entries, so the ``set_mode`` that follows is what
        queues the agent's servers, behind Kiro Crew's.

        ``session/load`` names no mode, because the engine resumes in the one it
        stored, but registers the start agent under the same refusals: that
        stored mode is the start agent while a re-open a person waits on is under
        way (:func:`~kiro_crew.acp.kas_start_agent.parking_load`), and a mode the
        batch does not carry resumes in ``vibe``. Any other method, and a batch
        whose first entry has no id, is sent as built, as the same object; the
        caller's dicts are never mutated.
        """
        if method not in (METHOD_SESSION_NEW, METHOD_SESSION_LOAD):
            return params, agent
        meta = params.get("_meta")
        if not isinstance(meta, dict):
            return params, agent
        kiro = meta.get("kiro")
        if not isinstance(kiro, dict):
            return params, agent
        batch = kiro.get("customAgents")
        if not isinstance(batch, list) or not batch or not isinstance(batch[0], dict):
            return params, agent
        wire_id = batch[0].get("id")
        if not isinstance(wire_id, str) or not wire_id:
            return params, agent
        held = with_start_agent(batch)
        if held is not None:
            kiro = {**kiro, "customAgents": held}
            wire_id = START_AGENT_ID
        if method == METHOD_SESSION_LOAD:
            if held is None:
                return params, agent
            return {**params, "_meta": {**meta, "kiro": kiro}}, agent
        return {**params, "_meta": {**meta, "kiro": {**kiro, "modeId": wire_id}}}, agent

    def start_mode_ran_servers(self, mode_id: str) -> bool:
        """``False`` for the start agent: it declares no server.

        Every report staged while a session ran in it names a session-level
        server, which the switch to the session's own agent leaves running, so
        those reports still count toward readiness. Without this a start whose
        Kiro Crew servers all connected before ``set_mode`` went out would wait
        for a status frame the engine has no reason to send again.
        """
        return mode_id != START_AGENT_ID

    def activation_refusal(self, agent: str, resp: dict[str, Any]) -> str | None:
        """Refuse an id the engine advertises as ITS OWN built-in rather than ours.

        The definition Crew sent rode ``_meta.kiro.customAgents``, so the
        advertised mode of that id should carry ``origin: client``. The stamp
        ``bundled`` -- the one value MEASURED on kiro-cli 2.23.0 for
        ``vibe``/``spec``/``plan``/... -- means the engine kept a built-in
        agent under the id and discarded the client entry: the one shape the
        is-it-advertised check cannot see, because the id IS advertised, and a
        ``set_mode`` would succeed and run the built-in under the crewmate's
        name. The ids measured to do this (``KAS_RESERVED_AGENT_IDS``) never
        reach the wire under their own name (``kas_wire_agent_id``), so *agent*
        here is the wire id; this reads the wire itself, so a built-in a later
        engine adds under a NEW id fails loudly instead of silently
        substituting. Only that measured stamp refuses. An absent stamp is not
        evidence either way, and a stamp this code has never seen (an engine
        that renames ``client`` to, say, ``custom``) is logged and let through:
        kiro-cli is the operator's own install, not pinned by Crew, so an
        unmeasured value must not turn into a session-start denial of every
        crewmate with a rename remedy that cannot help.
        """
        origin = advertised_mode_origin(resp, agent)
        if not origin or origin == "client":
            return None
        if origin != "bundled":
            logger.warning(
                "agent %r: the engine stamps this advertised id with an unmeasured "
                "origin=%r (neither 'client' nor 'bundled'); activating it unrefused",
                agent,
                origin,
            )
            return None
        # The refusal blames the NAME; the stamp is what justified that. Logged
        # raw so a later engine that changes its stamping (say, a disk-advertised
        # replacement stamped ``bundled``) shows up here as the same value on
        # every crewmate, instead of as a rename remedy that cannot help.
        logger.warning(
            "agent %r: the engine advertises this id as its own built-in "
            "(origin=%r); refusing to activate it",
            agent,
            origin,
        )
        return (
            f"Rename this Bot's template: “{agent}” is reserved for a built-in "
            "agent, so the Bot's own prompt and tools would not run under it. "
            "Both fixes are on the Bot's Agent Template tab: for the Bot's own "
            "copy, 'Save as new template…' under another name (it keeps its "
            "customizations) or 'Reset my changes'; for a shared template, the template "
            "picker at the top of the tab."
        )

    def session_mcp_servers(
        self,
        requested: list[dict[str, Any]],
        *,
        agent_capabilities: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """The caller's list, with Crew's own servers marked as registry pointers.

        This host reads its own agent spec, so the session-level array is an
        override of same-named entries rather than the whole tool surface, and it
        accepts every transport Crew injects.

        On an engine known to read a session-level ``_meta.kiro.type`` (the
        bundle's, :data:`kas_registry_loopback.POINTER_MIN_ENGINE_VERSION`), each
        of Crew's own stdio elements is marked ``registry``. Without an MCP
        registry the engine runs the element's own launch, so nothing changes;
        under one it runs the catalog entry of that name, which reaches Crew's
        loopback site (:mod:`kiro_crew.acp.kas_registry_loopback`). Any other
        engine gets the same object back, byte-identical to before.
        """
        from kiro_crew.acp import kas_registry_loopback  # noqa: PLC0415

        version = self.bundle_engine_version or self.relay_engine_version
        if not kas_registry_loopback.engine_resolves_session_pointers(version):
            return requested
        return kas_registry_loopback.mark_control_plane_pointers(requested)

    # ── Seam 4: inbound requests the host answers ──

    @property
    def host_answered_methods(self) -> tuple[str, ...]:
        """The access-token callback, when this backend is in the callback set.

        Resolved from the membership set rather than asserted, so the harness and
        the runtime's reader-loop guard cannot disagree about who answers what.
        """
        if self.backend not in ACP_BACKENDS_HOST_AUTH_CALLBACK:
            return ()
        return (METHOD_KAS_AUTH_GET_ACCESS_TOKEN,)

    async def answer_request(self, method: str) -> dict[str, Any]:
        """Build the access-token response from Crew's vault.

        The result is never cached here and never logged. Raises
        ``HostAuthCallbackError`` with a token-free message, which the runtime
        turns into a JSON-RPC error -- the engine reads that as an expired
        credential and shows its sign-in prompt instead of hanging on the call.
        """
        if method != METHOD_KAS_AUTH_GET_ACCESS_TOKEN:
            raise NotImplementedError(f"KAS harness does not answer {method!r}")
        return await answer_get_access_token()

    # ── Seam 5: notification aliases ──

    @property
    def notification_aliases(self) -> NotificationAliases:
        return replace(
            KIRO_FAMILY_ALIASES,
            # governance_disabled travels in the same staged window: it arrives
            # under the session id during session/new, before the response --
            # without the alias it drops as an unroutable init frame and a
            # fail-closed start waits out the whole readiness budget.
            mcp_init=KIRO_FAMILY_ALIASES.mcp_init
            + (
                METHOD_KAS_MCP_STATUS,
                METHOD_KAS_TOOLS_CHANGED,
                METHOD_KAS_MCP_GOVERNANCE_DISABLED,
            ),
            mcp_readiness=True,
        )

    # ── Seam 6: teardown ──

    @property
    def teardown(self) -> TeardownPolicy:
        """Delete the session record outright.

        Every local transcript-retention choice is therefore a no-op on this
        host, and a later resume degrades to "conversation gone".

        A request, like the kiro verb it stands in for: the deletion is what the
        answer confirms, and a delete whose outcome is unknown is worth waiting for.
        """
        return TeardownPolicy(method=METHOD_KAS_SESSION_DELETE, notification=False)

    def release(self, agent_capabilities: Mapping[str, Any] | None) -> TeardownPolicy | None:
        """Close the session, keeping its record, when this engine has the verb.

        ``session/close`` disposes the session in memory as the delete does and
        removes nothing from disk. The engine says it has the verb by
        advertising ``sessionCapabilities.close`` in its ``initialize`` answer,
        and an engine older than the verb does not, so anything else is refused
        and the caller deletes as before. A request: the engine answers ``{}``.
        """
        session_caps = (agent_capabilities or {}).get("sessionCapabilities")
        if isinstance(session_caps, Mapping) and isinstance(session_caps.get("close"), Mapping):
            return TeardownPolicy(method=METHOD_SESSION_CLOSE, notification=False)
        return None
