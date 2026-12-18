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
from kiro_crew.acp import (
    kas_approve_for_me,
    kas_build_default,
    kas_client_secret,
    kas_grant_batch,
)
from kiro_crew.acp import kas_route as kas_route_mod
from kiro_crew.acp._dispatch import advertised_mode_origin
from kiro_crew.acp.child_env_defaults import apply_child_env_defaults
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
from kiro_crew.acp.harness.kas_spec_projection import (
    _skill_scope,
    folder_hook_checkout,
    mate_worker_projection,
    muted_stubs,
    resolve_projected_spec,
    session_projects_folder_hooks,
    withdrawn_worker_stubs,
    withheld_servers,
)
from kiro_crew.acp.harness.kas_version_floors import (
    KAS_AGENT_PROMPT_MIN_KIRO_CLI,
    kas_agent_prompt_issue,
    kas_client_origin_issue,
    kas_jobs_floor_met,
    kiro_cli_update_step,
)
from kiro_crew.acp.kas_agents import KasAgentTranslationError
from kiro_crew.acp.kas_agents_session_hoist import without_subagent_refused_servers
from kiro_crew.acp.kas_app_identity import resolve_app_identity_launches
from kiro_crew.acp.kas_endpoints import CLOUD_CONFIG_ENDPOINT_ENV
from kiro_crew.acp.kas_engine_prompt import engine_applies_agent_prompt
from kiro_crew.acp.kas_host_auth import (
    answer_get_access_token,
    api_key_sign_in_applies_off_loop,
    api_key_waits_on_sign_out_off_loop,
    vault_holds_identity_off_loop,
)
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
from kiro_crew.acp.kas_prompt import prompt_unread_notice, with_managed_stub, with_rendered_prompt
from kiro_crew.acp.kas_settings_mcp import (
    declared_servers,
    excluded_whole,
    include_mcp_json,
    inherited_servers,
    stamp_settings_mcp,
)
from kiro_crew.acp.kas_shell_refused import shell_refused_notice, worker_shell_refused_notice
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
from kiro_crew.acp.session_mcp import session_mcp_disabled_servers, session_mcp_disabled_tools
from kiro_crew.acp.spec_read_remedy import spec_read_refusal
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_HOST_AUTH_CALLBACK,
    KAS_CLIENT_CAPABILITIES,
    KIRO_CLI_CLIENT_APPLICATION_ENV,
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
from kiro_crew.platform_compat_metrics import engine_malloc_arena_env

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

    #: Whether a spawn declares ``_meta.kiro.mcpApps`` (:mod:`kiro_crew.acp.kas_mcp_apps`),
    #: so the engine names MCP Apps for the servers it connects itself and a view's
    #: calls reach them through ``_kiro/mcp/callTool``.
    renders_mcp_apps = True

    #: :func:`kas_agent_prompt_issue` for the process this harness last spawned:
    #: set at each spawn, so it describes the engine running, not the one on disk.
    agent_prompt_notice = ""
    #: Whether that process is known to apply a custom agent's prompt: a relay
    #: kiro-cli at or above the floor, or Crew's own engine at or above the engine
    #: release that floor ships (``kas_engine_prompt``). An unknown release is not.
    agent_prompt_applied = False
    #: Whether that process is sent the session head (``session_head.py``): a relay
    #: kiro-cli at or above the floor, the route the head was measured on. Crew's
    #: own engine keeps those blocks in the first message.
    session_head_sent = False
    #: The sandbox tier the process this harness last spawned was asked for, so
    #: the launch's SSH forward verdict is re-judged on the engine's own tier, never
    #: on a later config. None until a spawn: then no socket is relayed.
    spawn_sandbox_mode: str | None = None
    #: The machine-mode settings the process this harness last spawned runs under
    #: (``agent_sdk/kas_machine.py``), or None for Crew's own sign-in. Set at each
    #: spawn, so the same launch's environment and catalog stamp follow its argv.
    spawn_machine_auth: kas_machine.MachineAuth | None = None
    #: The account key of the ``KIRO_API_KEY`` the process this harness last spawned
    #: was handed on Crew's own engine (``engine_sign_in.api_key_identity``), ``""``
    #: for any other sign-in. Set at each launch, so a retained engine keeps
    #: recording under the key it still holds after the key or the vault changes.
    spawn_api_key_identity = ""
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
    #: :func:`kas_client_origin_issue` for the kiro-cli a relay spawn ran under, set
    #: at each spawn; "" on Crew's own bundle, whose pinned engine names its client.
    client_origin_notice = ""
    #: Whether the kiro-cli a relay spawn ran under is at or past the background-jobs
    #: floor (``kas_jobs_floor_met``); True on the bundle route and before a spawn.
    jobs_floor_met = True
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
        owner -- there is no kiro-cli whose store could answer instead -- so the
        plan carries ``host_auth=True`` whatever the vault holds; an empty vault is
        the engine's own sign-in failure at prompt time, which the runtime maps to
        the Kiro sign-in prompt. The one exception is ``agent.kas_api_key_sign_in``
        with an empty vault and ``KIRO_API_KEY`` set: that plan is cli-owned and the
        engine signs in with the key itself. A missing engine is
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
        from kiro_crew.crewmate_harness import note_kiro_cli_session_started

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
        self.client_origin_notice = ""
        self.jobs_floor_met = True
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
            # Rule 1b: the build prefers Crew's engine (``kas_build_default``).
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
        # Imported here: client_turn_control imports the harness package.
        from kiro_crew.acp.client_turn_control import untested_version_issue

        # The binary this relay spawns, read as the route reads it, so a kiro-cli
        # found only through PATH is warned about too.
        spawned_version = await asyncio.to_thread(resolved_kiro_cli_version, kas_bin)
        self.relay_engine_version = await asyncio.to_thread(
            _relay_engine_version_or_unknown, spawned_version
        )
        # The three kiro-cli notices name the binary this relay spawns and read its
        # version, so they cannot disagree, and their step updates that copy. Off the
        # loop: the step reads the binary's real path.
        self.untested_version_notice = (
            untested_version_issue(
                ACP_BACKEND_KIRO,
                ".".join(map(str, spawned_version)),
                binary=kas_bin,
                update_step=await asyncio.to_thread(
                    partial(
                        kiro_cli_update_step,
                        kas_bin,
                        ctx.environ,
                        then="start a new chat",
                    )
                ),
            )
            if spawned_version is not None
            else ""
        )
        self.agent_prompt_notice = await asyncio.to_thread(
            kas_agent_prompt_issue, spawned_version, kas_bin, ctx.environ
        )
        self.client_origin_notice = await asyncio.to_thread(
            kas_client_origin_issue, spawned_version, kas_bin, ctx.environ
        )
        self.jobs_floor_met = kas_jobs_floor_met(spawned_version)
        # A known spawned version decides, the one the agent-prompt notice reads,
        # so the notice is shown only when the prompt travels in the first message
        # instead. A spawned binary whose version is not known (its PATH probe
        # pending or failed) is judged by the pin, so a prompt the engine applies
        # is not sent twice.
        prompt_version = spawned_version if spawned_version is not None else kiro_cli_version
        self.agent_prompt_applied = (
            prompt_version is not None and prompt_version >= KAS_AGENT_PROMPT_MIN_KIRO_CLI
        )
        self.session_head_sent = self.agent_prompt_applied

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
        note_kiro_cli_session_started()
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

        # A stored sign-in that wins over a key the operator turned on: recorded
        # on the route, so a sign-in message for this engine names the sign-out.
        if await api_key_waits_on_sign_out_off_loop(ctx.environ):
            route = replace(route, key_waits=True)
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
        # agent.kas_api_key_sign_in with an empty vault: the engine signs in with
        # KIRO_API_KEY itself, so the plan is cli-owned and the launch hands it the key.
        key_signs_in = await api_key_sign_in_applies_off_loop(ctx.environ)
        logger.info(
            "KAS auth owner=%s — spawning Crew's own engine bundle %s (node %s, agent=%s)",
            "KIRO_API_KEY" if key_signs_in else "crew",
            bundle.version,
            bundle.node_version or "?",
            ctx.agent or "<none>",
        )
        # Crew's own engine: kiro-cli's release says nothing about it, its own does.
        self.agent_prompt_notice = ""
        self.agent_prompt_applied = engine_applies_agent_prompt(bundle.version)
        self.session_head_sent = False
        self.untested_version_notice = ""
        self.bundle_engine_version = bundle.version
        if getattr(self, "_sharing_preview_on", False):
            from kiro_crew.acp.chat_runtime_sharing import engine_shares_chats

            self.spawn_engine_shares_chats = engine_shares_chats(bundle.version)
        argv = build_kas_bundle_argv(
            str(bundle.node_bin), str(bundle.acp_server), environ=ctx.environ
        )
        await asyncio.to_thread(ensure_engine_bundle_cache, argv, node_version=bundle.node_version)
        machine = getattr(self, "spawn_machine_auth", None)
        if machine is not None:
            argv = kas_machine.with_engine_args(argv, machine)
        return SpawnPlan(
            argv=argv,
            spawn_label=KAS_BUNDLE_SPAWN_LABEL,
            stderr_label=KAS_BUNDLE_SPAWN_LABEL,
            # Machine mode: the engine reads its token file and asks Crew for none.
            # Neither does an engine signing in with KIRO_API_KEY.
            host_auth=machine is None and not key_signs_in,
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
        So is Crew's own engine bundle under ``agent.kas_api_key_sign_in``.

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

        Crew's own engine bundle also gets ``MALLOC_ARENA_MAX=2`` and
        ``MALLOC_MMAP_THRESHOLD_=32768`` on Linux, each unless the operator
        already set it or its ``glibc.malloc.*`` tunable
        (:func:`kiro_crew.platform_compat_metrics.engine_malloc_arena_env`). The
        relay is a kiro-cli, so its route is left to it.

        Both routes get ``KIRO_DISABLE_SESSION_TITLE_LLM=true`` unless the
        inherited env already sets it (``false`` included): it stops the engine's
        own title request at a session's first prompt, a title Crew never reads
        (acp-client.md, "No engine session titles on KAS").
        """
        from kiro_crew.agent_sdk.engine_sign_in import api_key_identity
        from kiro_crew.config.loader import (
            CRED_KIRO_API_KEY,
            inject_kiro_cli_api_key,
            strip_kiro_cli_api_key,
        )

        machine = getattr(self, "spawn_machine_auth", None)
        engine_bundle = _runs_crew_engine_bundle(spawned_binary)
        self.spawn_api_key_identity = ""
        if cli_owned_auth and machine is None:
            inject_kiro_cli_api_key(env)
            if engine_bundle:
                # The key this engine signs in with is the account its model list is.
                self.spawn_api_key_identity = api_key_identity(env.get(CRED_KIRO_API_KEY) or "")
        else:
            # Machine mode answers no callback either (``host_auth`` False), yet the
            # engine reads the token file alone: no API key, whatever the plan says.
            strip_kiro_cli_api_key(env)
        if machine is not None:
            # None of the names the host's config drops.
            kas_machine.drop_engine_env(env, machine)
        # Where this gateway serves the registry loopback site, the engine dials it
        # directly, so the site's peer check sees the engine and not a proxy.
        from kiro_crew import kas_registry_loopback as loopback  # noqa: PLC0415

        if loopback.host_is_registry_governed():
            from kiro_crew.browser_harness.env import add_loopback_bypass  # noqa: PLC0415

            add_loopback_bypass(env)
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
        if engine_bundle:
            # After the operator's child_env_defaults, so a configured value wins.
            engine_malloc_arena_env(env)
        env.setdefault("KIRO_DISABLE_SESSION_TITLE_LLM", "true")
        # Inherited from a Crew-run kiro-cli, this marker would keep a KAS stub up
        # once its reconnect ends, so KAS never sees "Not connected" and never
        # queues the re-attempt (``mcp_gateway.stub``, ``acp.mcp_reattempt``).
        env.pop(KIRO_CLI_CLIENT_APPLICATION_ENV, None)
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
        handle.kas_client_origin_notice = self.client_origin_notice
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
        vault_identity = await asyncio.to_thread(kas_model_catalog.spawn_identity, self)
        # A run that requires a harness guarantee (``required_harness``): the session's
        # own route and engine version are checked before anything is projected.
        from kiro_crew import required_harness

        required = required_harness.session_pick(session_key)
        if required is not None:
            try:
                required_harness.check_session_engine(
                    required,
                    bundle=bool(getattr(self.spawn_route, "bundle", False)),
                    engine_version=self.bundle_engine_version,
                )
            except required_harness.RequiredHarnessUnavailable as exc:
                raise AcpRuntimeError(str(exc)) from None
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
        from kiro_crew import kas_registry_loopback as loopback  # noqa: PLC0415

        marks_pointers = loopback.harness_marks_pointers(self)

        def _build() -> tuple[
            list[dict[str, Any]],
            Any,
            dict[str, Any],
            dict[str, dict[str, Any]],
            frozenset[str],
            str,
            str,
            tuple[tuple[str, str], ...],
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
                # No file to name: the app's line names the app instead.
                spec_notices.extend(n for n in (shell_refused_notice(agent, spec, None),) if n)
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
                spec_notices.extend(n for n in (shell_refused_notice(agent, spec, spec_file),) if n)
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
                spec_notices.extend(
                    n for n in (worker_shell_refused_notice(spec, session_key),) if n
                )
            else:
                from kiro_crew.bot_chat_app_tools import carries_app_tools

                if carries_app_tools(agent, session_key, ACP_BACKEND_KAS):
                    # A Bot's own chat: the shared conductor plus the app servers its
                    # owner turned on for THIS Bot (``bot_chat_app_tools``), per
                    # session. Added before the held limits so they cover these too.
                    from kiro_crew.channel_host.bot_grant import bot_chat_spec

                    spec = bot_chat_spec(spec, session_key)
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
            # Crew's added stubs sit apart in the overlay, so the by-name lookup
            # above does not name them. The array carries one for each name Crew
            # adds to the user-level spec (``runtime_session_setup._kas_lookup_keys``).
            from kiro_crew.acp.default_crew_servers import crew_added_servers

            try:
                crew_in_overlay = session_servers_mod.crew_added_stub_names(
                    mcp_gateway_overlay, agent
                )
            except Exception:
                logger.debug("crew stub lookup failed for %r", agent, exc_info=True)
                crew_in_overlay = frozenset()
            # shortcut: this is a second read beside the array's (setup hop). If an
            # overlay rewrite or a capability change lands between the two, a name
            # can be dropped here with no stub sent, and that session lacks the
            # server until it restarts; upgrade to a hand-off of the array's names
            # if that is ever seen.
            by_name = frozenset(stubbed)
            crew_stub_names = (
                crew_in_overlay & frozenset(crew_added_servers(agent, spec))
                if crew_in_overlay
                else frozenset()
            )
            stubbed = by_name | crew_stub_names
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
                if crew_in_overlay:
                    from kiro_crew.mcp_utils import mcp_server_alias

                    # The array's stubs were picked on an earlier read of the spec.
                    # A name Crew does not add to the spec consumed here (the author
                    # declares their own entry) is withdrawn, so that entry runs as
                    # written; so is one a config scope mutes now.
                    gone = crew_in_overlay - crew_stub_names - frozenset(stubbed)
                    gone |= {
                        n for n in crew_stub_names - by_name if mcp_server_alias(n) in scope_muted
                    }
                    gone -= withdrawn
                    stubbed = frozenset(stubbed) - gone
                    withdrawn = frozenset(withdrawn) | gone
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
            scope_rules, skill_copies = _skill_scope(
                agent, spec, prompt_dir, work_dir, spec_notices, session_dir=session_cwd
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
            registry_files: set[str] = set()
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
                registry_out=registry_files,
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
                # A required run gets no engine-mounted tool on its own entry,
                # whatever the preview and ``engine_subagents_on`` say.
                mount_nothing=required is not None,
            )
            # The own agents the mount left out, denied by name before its deny on
            # every name: the engine's refusal quotes the first deny that matches.
            custom_agents = name_left_out(custom_agents, agent, refused - listed)
            custom_agents = with_managed_stub(custom_agents, agent, spec, prompt_unread)
            custom_agents = with_rendered_prompt(
                custom_agents, agent, session_key, PROVIDER_LABEL_KAS
            )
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
                        withheld, own_registry=not marks_pointers, from_file=registry_files
                    ),
                )
                if n
            )
            # Only the route the session head was measured on carries it.
            if self.session_head_sent:
                head = session_head.head_blocks(agent, spec, session_key, PROVIDER_LABEL_KAS)
                custom_agents = session_head.with_head(custom_agents, head)
            folder = session_cwd or work_dir
            from kiro_crew.agent_sdk.kas_project_hooks import with_folder_pre_tool_mark
            from kiro_crew.agent_sdk.project_hook_files import project_files_pre_tool

            # A PreToolUse hook in the folder's .kiro/hooks files marks the batch as a
            # folder agent's own one does, so a scheduled turn re-projects without it.
            files_gate = project_files_pre_tool(folder_hook_checkout(folder, session_key))
            if (
                gated
                or files_gate
                or (folder and prompt_dir == paths_mod.project_agents_dir(folder))
            ):
                custom_agents = with_folder_pre_tool_mark(
                    custom_agents, agent, spec, bool(gated or files_gate)
                )
            try:
                # A sub-agent run is refused what the sessions above it are refused.
                custom_agents = hold_to_parents(custom_agents, agent, session_key, folder)
                custom_agents = limit_to_founders(custom_agents, agent, spec, founding)
                # Nor does it start a server it has no use for (SUBAGENT_REFUSED_SERVERS).
                custom_agents = without_subagent_refused_servers(custom_agents, session_key)
            except ParentLimitsUnreadable as exc:
                # Refused, never started without its parents' denies.
                raise AcpAgentUnavailable(str(exc), agent=agent) from exc
            # Last, over the finished batch: a grant's session asks for every call.
            custom_agents = kas_grant_batch.batch_for_session(custom_agents, agent, session_key)
            if required is not None:
                # The sent-entry check: the session agent's finished entry holds only
                # what ``_project_tools`` returned for the spec. Any tool added after
                # the projection closes the start.
                # shortcut: the read-only memory tool ``attach_kas_custom_agents`` adds
                # at wire time is not seen here; move this check there if it must be.
                try:
                    required_harness.check_sent_entry(
                        custom_agents, agent, kas_agents_mod._project_tools(projected, agent)
                    )
                except required_harness.RequiredHarnessUnavailable as exc:
                    raise AcpRuntimeError(str(exc)) from None
            held = withheld_servers(
                agent,
                spec,
                dropped,
                worker_withdrawn,
                custom_agents,
                registry_files,
                kas_agents_mod._registry_governed(),
            )
            return (
                custom_agents,
                snapshot,
                managed,
                apps,
                withdrawn,
                notice,
                "".join(helper_for[-1:]),
                held,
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
                held_servers,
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
                withheld_servers=held_servers,
                withheld_credentials_notice=withheld_notice,
                shipped_helper_parent=helper_parent,
                mcp_prereg_clients=await asyncio.to_thread(
                    kas_client_secret.declared_clients,
                    built,
                    agent,
                    prereg_clients,
                    kas_client_secret.stored_secret_reader(engine_features),
                    lambda entry: inherited_servers(entry, session_cwd or work_dir),
                    kas_client_secret.row_issuer,
                ),
            )
        except ForkGovernanceUnresolved as exc:
            raise AcpRuntimeError(str(exc)) from exc
        except KasAgentTranslationError as exc:
            msg = await asyncio.to_thread(spec_read_refusal, agent, "Kiro Agent", exc)
            raise AcpRuntimeError(msg) from exc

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

        When that agent's block still declares MCP servers of its own (one the
        hoist moved onto the session does not count), the session starts in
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
        """The caller's list; under an MCP registry, Crew's own servers as pointers.

        This host reads its own agent spec, so the session-level array is an
        override of same-named entries rather than the whole tool surface, and it
        accepts every transport Crew injects. The same object comes back,
        byte-identical, unless :func:`kas_registry_loopback.marks_pointers` says
        this session's pointers would reach Crew's loopback site.
        """
        from kiro_crew import kas_registry_loopback as loopback  # noqa: PLC0415

        if not loopback.harness_marks_pointers(self):
            return requested
        return loopback.mark_control_plane_pointers(requested)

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
        """Build the access-token response from Crew's vault (a pod host's: bundle only).

        The result is never cached here and never logged. Raises
        ``HostAuthCallbackError`` with a token-free message, which the runtime
        turns into a JSON-RPC error -- the engine reads that as an expired
        credential and shows its sign-in prompt instead of hanging on the call.
        """
        if method != METHOD_KAS_AUTH_GET_ACCESS_TOKEN:
            raise NotImplementedError(f"KAS harness does not answer {method!r}")
        return await answer_get_access_token(bundle=getattr(self.spawn_route, "bundle", False))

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
