"""``session/load`` end to end.

Resuming a prior session on this runtime, parking it in the host's start agent first when
a person waits on the re-open, and waiting for its managed MCP servers.

Each function here whose first parameter is ``self`` is an ``AcpRuntime`` method: the class
binds it by name, so it reads and writes the runtime's own state on the instance, and a patch
of the method on the class or on an instance reaches every caller.

Instance fields written: ``_load_replay_frames``, ``_parked_copies``, ``_session_cwds``,
``_session_harness_states``, ``_session_inits_in_flight``, ``_session_queues``.

Instance fields read: ``_acp_backend``, ``_agent``, ``_agent_capabilities``,
``_agent_version``, ``_can_load_session``, ``_crew_agent``, ``_expect_mcp_reports``,
``_fold_mcp_frame``, ``_hold_project_servers``, ``_host_sends_mcp_init``, ``_initialized``,
``_kas_host_auth``, ``_kas_sign_in_not_renewed``,
``_kas_served_token_digest``, ``_kas_telemetry_sent``, ``_mcp_gateway_overlay``,
``_mcp_switched_off``, ``_model``, ``_open_mcp_report``, ``_park_in_start_agent``, ``_pid``,
``_pool_lookup``, ``_record_keeping_sessions``, ``_record_tree_in_background``,
``_refuse_over_ceiling_start``,
``_remote_session_servers``, ``_remote_workspace_agents``, ``_sandbox_wrapped_by_crew``,
``_scratch_dir``, ``_session_label_elements``, ``_start_time``, ``_wire_mode_id``, ``_work_dir``,
``_workflow_sink``, ``_write_remote_token``,
``can_release``,
``kas_spawn_route``, ``release_session``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Mapping

from kiro_crew import kas_registry_loopback, session_head
from kiro_crew.acp import (
    batch_guard,
    kas_approve_for_me,
    kas_cli_settings,
    kas_client_secret,
    kas_env_launch,
)
from kiro_crew.acp._dispatch import attach_kas_custom_agents, parse_session_modes
from kiro_crew.acp.kas_agents import hoist_servers_for_session
from kiro_crew.acp.kas_background_jobs import jobs_settings, kas_jobs_on, moves_long_calls
from kiro_crew.acp.kas_host_auth import HostSignInNotRenewed, sign_in_refused
from kiro_crew.acp.kas_hung_start import session_answered
from kiro_crew.acp.kas_settings_mcp import without_excluded_stubs
from kiro_crew.acp.kas_start_agent import START_AGENT_ID, parking_load
from kiro_crew.acp.mcp_projection_fingerprint import McpProjectionUnchanged, projection_fingerprint
from kiro_crew.acp.mcp_prune import prune_session_servers, record_pruned
from kiro_crew.acp.mcp_reattempt import SandboxRuleRefusal, retried_over_loopback
from kiro_crew.acp.mcp_relay_note import record_stand_ins
from kiro_crew.acp.mcp_session_report import (
    active_custom_agent,
    required_managed_servers,
    roster_names,
)
from kiro_crew.acp.mcp_start_reason import record_sent_entries
from kiro_crew.acp.mcp_start_wait import (
    APP_SERVER_WAIT_SECS,
    first_prompt_brief_wait,
    left_to_first_turn,
    owning_app_for_start,
    person_waits,
    policy_hidden_servers,
    sent_server_names,
    sent_server_prefixes,
    servers_of,
)
from kiro_crew.acp.mcp_startable import PrunedServer
from kiro_crew.acp.member_goal_mount import mount_member_goal_tools
from kiro_crew.acp.runtime_session_create import (
    _add_start_phase,
    _log_mcp_settle_times,
    _merge_start_phases,
)
from kiro_crew.acp.runtime_session_setup import (
    _as_sent,
    _disable_check_scope,
    _drop_withdrawn_stubs,
    _kas_worker_stub_names,
    _pooled_session_servers_and_ref_spec,
    registry_record_waits,
)
from kiro_crew.acp.session_frame_queue import set_parked
from kiro_crew.acp.session_handle import (
    AcpFrameTooLarge,
    AcpRequestTimeout,
    AcpRuntimeError,
    AcpSessionHandle,
    _load_watchdog_settings,
)
from kiro_crew.acp.session_handle_agent_turns import frame_queue_for, new_session_queue
from kiro_crew.acp.session_handle_mcp import (
    MOUNTED_MCP_WAIT_SECS,
    KasGovernanceOffError,
    _declared_governed,
    wait_own_app_servers,
)
from kiro_crew.acp.session_handle_runtime_contract import AcpResumeNotRestored, host_refused
from kiro_crew.acp.session_handle_watchdog import start_watchdog_settings
from kiro_crew.acp.session_mcp import session_mcp_server_is_disabled
from kiro_crew.acp.transport_errors import AcpAuthRequired
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_ADVERTISED_MODEL_SELECTION,
    ACP_BACKENDS_APPROVE_FOR_ME,
    ACP_BACKENDS_LOAD_WITHOUT_MODES,
    ACP_BACKENDS_MCP_WIRE_REINJECT,
    ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP,
    ACP_BACKENDS_RESUME_WITHOUT_LOAD,
    ACP_BACKENDS_SEED_LOCAL_SETTINGS,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_RESUME,
    METHOD_SET_MODE,
    JsonRpcMessage,
)
from kiro_crew.acp.workflow_sink import routes_runs
from kiro_crew.agent_files import kas_wire_agent_id
from kiro_crew.agent_sdk import host_auth
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_SCOPED_LAZY_MCP
from kiro_crew.agent_sdk.tool_search import with_client_meta_settings
from kiro_crew.bot_chat_ending_fence import (
    abandoned_start,
    capture_start_snapshot,
    close_pending,
    current_start_key,
    runtime_session_start,
)
from kiro_crew.dashboard.side_readonly_spec import unavailable_mode_explanation
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.mcp_gateway.manager_http_regrant import note_http_start, revoked_on_failed_start
from kiro_crew.providers.mirrors.registry import has_mirror
from kiro_crew.start_priority import StartPriority

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime

#: The runtime's logger: this code logged under that name before the split.
logger = logging.getLogger("kiro_crew.acp.runtime")


@runtime_session_start
@retried_over_loopback
@revoked_on_failed_start
async def load_session(
    self: AcpRuntime,
    session_file: str,
    resume_sid: str,
    cwd: str | Path | None = None,
    agent: str | None = None,
    crew_agent: str | None = None,
    member_session_key: str = "",
    session_key: str = "",
    channel_id: str = "",
    kas_memory_mode: str | None = None,
    require_replay: bool = False,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    focus_resume: bool = False,
    harness_options: Mapping[str, Any] | None = None,
    harness_state: Any = None,
    crew_web_port: int = 0,
    phases: dict[str, float] | None = None,
    before_send: Callable[[str], Awaitable[bool]] | None = None,
) -> AcpSessionHandle:
    """Resume a prior session via session/load — mirrors AcpClient.

    Unlike create_session()+handle.load(), this issues session/load
    DIRECTLY (no session/new first), using the ORIGINAL sid as sessionId
    and passing cwd + the pooled broker stubs + the full transcript path,
    exactly as AcpClient._initialize_session does. This avoids the
    double-session footgun (fresh session/new context replayed on top of
    the loaded transcript) that produced stopReason='refusal'. Raises on
    failure so the caller can fall back to create_session().

    ``member_session_key`` mirrors create_session(): session/load
    re-initializes the session's MCP servers and re-registers the wire
    agent, so a member session resumed WITHOUT the same injection loses
    its dispatch tools mid-conversation — the mount must ride every path
    that (re)establishes the session's tool set, not just the first one.

    ``session_key`` mirrors create_session() for the same reason: load
    re-declares the broker stubs, so it re-launches them, and a resumed
    session whose stubs carried no token would fall back to resolving as the
    runtime — the parent slot — for the rest of its life.

    ``channel_id`` mirrors create_session() for the same reason the array
    does: session/load re-initializes this session's MCP servers, so a resume
    that dropped it would take the channel identity away from a conversation
    that already had it.

    ``kas_memory_mode`` names the saved SID's native policy. The load re-sends
    its tool mount and policy for a missing record; an explicit stored record
    remains authoritative. Its acknowledgement must match before prompting.
    ``""`` states none; ``None`` follows
    :func:`~kiro_crew.acp.kas_memory.runtime_memory_mode`. The mode sent is
    recorded on the handle, so a live reload can re-send it unchanged.

    ``require_replay`` makes the load fail when the engine replayed no earlier
    turn before answering. KAS answers ``session/load`` for an id whose stored
    record is gone by creating a new, empty record under that id, and the
    response looks like a real resume (it carries ``modes``). Taken as one, the
    conversation is lost while the turn is told its history was restored. The
    replayed frames are the evidence that history came back: KAS marks each
    ``_meta.kiro.replay: true``. A load with none is evicted (the stored record
    is kept) and raised, so the caller starts a fresh session and replays Kiro
    Crew's own transcript. Every load counts those frames, asked or not, so the
    reader counts each one as replay, never as a lost update
    (``_note_dropped_frame``); the flag decides only whether a load with none fails.

    ``start_priority`` and ``focus_resume`` say whether a person is waiting on
    this re-open (``mcp_start_wait.person_waits``). When one is, and the host
    can park a stored session in its start agent, the load is preceded by
    :func:`_park_in_start_agent`, so Kiro Crew's servers connect ahead of the
    agent's own and the first prompt does not wait behind them. Every other
    resume sends the one load it always sent.

    ``phases`` takes this load's steps as ``create_session`` takes its own, inside
    the provider's ``session_load``: ``session_load.compose``, ``.rpc``, ``.mode`` and
    ``.mcp_ready``. A load has no start gate, and the park above is in none of them.
    The steps inside ``compose`` are added with it: ``session_load.compose.mcp`` builds
    the MCP server array and, on Kiro Agent only, ``.agents`` the agent payload; a load
    reads no steering.

    ``before_send`` is the live MCP re-inject's hook
    (:mod:`~kiro_crew.acp.session_provider_mcp_reinject`): awaited once the request
    is composed and before anything is sent, with the request's
    :func:`~kiro_crew.acp.mcp_projection_fingerprint.projection_fingerprint`. True
    sends the load; False stops it with
    :class:`~kiro_crew.acp.mcp_projection_fingerprint.McpProjectionUnchanged`,
    because the resident session already runs that set.
    """
    if self._harness.per_session_state and harness_state is None:
        # A host whose sessions each carry their own setup; see create_session.
        return await self._load_session_with_harness_state(
            session_file,
            resume_sid,
            cwd=cwd,
            agent=agent,
            crew_agent=crew_agent,
            member_session_key=member_session_key,
            session_key=session_key,
            channel_id=channel_id,
            kas_memory_mode=kas_memory_mode,
            require_replay=require_replay,
            start_priority=start_priority,
            focus_resume=focus_resume,
            harness_options=harness_options,
            crew_web_port=crew_web_port,
            phases=phases,
            before_send=before_send,
        )
    if self.acp_backend == ACP_BACKEND_KAS and resume_sid not in getattr(
        self, "_record_keeping_sessions", ()
    ):
        # The id names a stored conversation. Every failure arm past the load ends
        # the session through ``terminate_session``, whose KAS verb deletes that
        # record, so a refused resume (a gateway restart's first, say) would lose
        # the chat's history for good. Inside this scope the arm evicts
        # with ``session/close`` and keeps the record; it ends with the load, so a
        # later teardown of the returned handle deletes as before. The body is
        # re-run through this module's function, not the bound method, so the scope
        # costs no second call of ``AcpRuntime.load_session``.
        with self.keep_record_on_teardown(resume_sid):
            return await load_session(
                self,
                session_file,
                resume_sid,
                cwd=cwd,
                agent=agent,
                crew_agent=crew_agent,
                member_session_key=member_session_key,
                session_key=session_key,
                channel_id=channel_id,
                kas_memory_mode=kas_memory_mode,
                require_replay=require_replay,
                start_priority=start_priority,
                focus_resume=focus_resume,
                harness_options=harness_options,
                harness_state=harness_state,
                crew_web_port=crew_web_port,
                phases=phases,
                before_send=before_send,
            )
    if not self._initialized:
        raise AcpRuntimeError("Runtime not initialized — call spawn() first")
    if not self._can_load_session:
        raise AcpRuntimeError("Backend does not advertise session/load support")
    if runtime_fabric_on():
        from kiro_crew.acp import abandoned_load_fabric, load_replay_fabric  # noqa: PLC0415

        await abandoned_load_fabric.wait_closed(self, resume_sid)
    # A Bot chat's load (``current_start_key``) first waits out a close of an
    # abandoned load of this id still in flight, so its teardown cannot end the
    # session this load restores; any other load runs as it does without them.
    bot_start = bool(current_start_key())
    abandoned = _PENDING_ABANDONED_CLOSES.get((id(self), resume_sid)) if bot_start else None
    if abandoned is not None:
        await asyncio.wait({abandoned})
    if bot_start and close_pending(self, resume_sid):
        # Its close retry would end the session this load restores: the caller
        # starts a fresh session with history replay instead.
        raise AcpResumeNotRestored(
            f"session/load of {resume_sid} refused: a Bot-chat close of it is still pending"
        )
    compose_t0 = time.monotonic()
    agent = await self._source_agent(agent)
    # The effective agent, checked before anything is acquired, as create_session()
    # does: a resume that names no agent inherits the spawn agent.
    await self._refuse_over_ceiling_start(agent or self._agent)
    # The verb that restores a session on this host, read from the set
    # ``AcpClient`` reads (``client_start``): ``ResumeSessionRequest`` carries the
    # same fields as ``LoadSessionRequest``, so only the method name differs.
    restore_method = (
        METHOD_SESSION_RESUME
        if self.acp_backend in ACP_BACKENDS_RESUME_WITHOUT_LOAD
        else METHOD_SESSION_LOAD
    )

    # Re-declare the pooled broker stubs so a resumed session keeps talking
    # to the broker — same injection as create_session() and the AcpClient
    # resume path (client_start.py). session/load re-initializes the session's MCP
    # servers (see the budget note below), so an empty list here is APPLIED,
    # not ignored: the stubs stop shadowing the agent spec's same-named
    # entries and kiro-cli spawns its own copy of every pooled server,
    # silently un-pooling the session for the rest of its life. Resolved off
    # the event loop — the overlay lookup stats and reads files. Empty when
    # the shared gateway is disabled, so non-pooled installs still send [].
    active_agent = agent or self._agent
    # Hoisted above the array for the same reason create_session() hoists it: a
    # mirrored host's projection resolves the agent spec against this directory.
    session_work_dir = str(await self._session_work_dir(cwd))
    denied_tools: frozenset[tuple[str, str]] = frozenset()
    zero_tools = False
    builtin_tools: tuple[str, ...] | None = None
    mirrored_snapshot: Any = None
    consumed_spec: Any = None
    ref_spec: Any = None
    # The mcp.json servers the spec opts in to, read beside it in the pooled hop.
    mcp_json: tuple[str, ...] = ()
    # The servers the spec writer dropped for a command not found, read in the same hop.
    spec_dropped: tuple[PrunedServer, ...] = ()
    # A mirrored host re-declares the array its projection built, not the raw
    # pooled one: session/load re-initializes the session's servers, so an
    # unprojected array here does not merely fail to withhold a stub -- it MOUNTS
    # one on a conversation whose session/new withheld it.
    #
    # Gated on the registry read rather than entered unconditionally, for the
    # reason this method already gives for gating the KAS re-attach on the
    # backend: the kiro resume path must reach a comparison and STOP -- no awaited
    # step, nothing to unwind, no shared coroutine that could grow a failure mode
    # later. A membership read is the sanctioned form of that comparison.
    mirrored = None
    # A KAS session's stub names, set beside its one overlay lookup.
    worker_stubs: frozenset[str] | None = None
    spec_side: frozenset[str] = frozenset()
    member_withheld = False
    compose_steps: dict[str, float] = {}
    compose_mcp_t0 = time.monotonic()
    if member_session_key:
        # circular import: members' module graph is heavy; resolved at call
        # time, same as create_session().
        from kiro_crew.members import MEMBER_DISPATCH_SERVER

        # Asked on the resume path for the reason it is asked on create, and it
        # matters MORE here: session/load re-initializes the session's servers, so
        # an unasked question would re-mount a switched-off server onto a
        # conversation whose session/new withheld it. Asked before the array is
        # built, so a mirrored host's projection gives a crewmate worker the
        # conducting kit only on a resume that mounts it, and keyed by the session,
        # so a worker's Bot's file is read as its spec reads it.
        member_withheld = await asyncio.to_thread(
            session_mcp_server_is_disabled,
            MEMBER_DISPATCH_SERVER,
            active_agent,
            work_dir=_disable_check_scope(self.acp_backend, session_work_dir),
            session_key=session_key or "",
        )
    if has_mirror(self.acp_backend):
        mirrored = await self._mirrored_session_mcp(
            active_agent,
            work_dir=session_work_dir,
            session_key=session_key,
            channel_id=channel_id,
            permission_surface_owned=(
                harness_state is not None and self._harness.permission_surface_owned(harness_state)
            ),
            session_control_mounted=bool(member_session_key) and not member_withheld,
            harness_state=harness_state,
        )
    # The Connection bridge snapshots the array below wrote, for shutdown.
    crew_bridged: list[str] = []
    if mirrored is not None:
        mcp_servers = mirrored.servers
        # Mirrors create_session: a resumed session re-declares its bridges.
        crew_bridged = list(mirrored.crew_bridged)
        stub_token = mirrored.stub_token
        denied_tools = mirrored.denied_tools
        zero_tools = mirrored.zero_tools
        builtin_tools = mirrored.builtin_tools
        mirrored_snapshot = mirrored.derived_spec_snapshot
        consumed_spec = mirrored.agent_spec
        ref_spec = mirrored.ref_spec
        spec_dropped = mirrored.spec_dropped
    else:
        pool_agent, launch_spec = self._pool_lookup(active_agent)
        pooled, ref_spec, mcp_json, spec_dropped = await asyncio.to_thread(
            _pooled_session_servers_and_ref_spec,
            self._mcp_gateway_overlay,
            pool_agent,
            self.acp_backend,
            session_work_dir,
            launch_spec,
            session_key or "",
        )
        if runtime_fabric_on():
            from kiro_crew.acp.fabric_runtime_session_create import placed_pooled_servers

            spec_side, pooled = await placed_pooled_servers(
                self, pooled, active_agent, start_priority, session_key or ""
            )
        mcp_servers = await self._unpooled_control_planes(pooled, active_agent, session_work_dir)
        worker_stubs = _kas_worker_stub_names(
            self.acp_backend, pool_agent, session_key or "", pooled, spec_side
        )
        mcp_servers, stub_token = await self._own_stub_session(
            mcp_servers, session_key, session_work_dir
        )
        # After the token stamp, so a label element never carries the token.
        mcp_servers = await self._session_label_elements(
            mcp_servers, active_agent, session_work_dir, session_key
        )
    # Whether the member session-control entry is IN the array, the one fact
    # the context builder needs to teach the session_* tools truthfully.
    member_mounted = False
    # False for every non-member session, set without an awaited call so the
    # Kiro construction path is untouched by this capability (H13).
    panel_mounted = False
    if member_session_key:
        from kiro_crew.members import MEMBER_DISPATCH_SERVER, member_dispatch_session_server

        member_entry = (
            None
            if member_withheld
            else await asyncio.to_thread(
                member_dispatch_session_server, member_session_key, stub_token
            )
        )
        member_mounted = member_entry is not None
        if member_entry is not None:
            mcp_servers = [e for e in mcp_servers if e.get("name") != member_entry["name"]] + [
                member_entry
            ]
        elif member_withheld:
            logger.warning(
                "member session %s: %s is switched off for this session "
                "(disabled), so session control is not mounted on resume — the DM "
                "thread runs as plain chat; re-enable that server to restore it",
                member_session_key,
                MEMBER_DISPATCH_SERVER,
            )
        else:
            logger.warning(
                "member session %s: dashboard server unresolved on resume — "
                "the DM thread runs as plain chat this session",
                member_session_key,
            )
        # INSIDE the branch, for the reason create_session() states.
        mcp_servers, panel_mounted = await self._mount_member_panel(
            mcp_servers,
            member_session_key=member_session_key,
            agent_name=active_agent,
            session_work_dir=session_work_dir,
            stub_token=stub_token,
            resuming=True,
        )
        mcp_servers = await mount_member_goal_tools(
            self,
            mcp_servers,
            member_session_key=member_session_key,
            agent_name=active_agent,
            session_work_dir=session_work_dir,
            stub_token=stub_token,
        )
    _add_start_phase(compose_steps, "session_load.compose.mcp", compose_mcp_t0)
    mirror_used = mirrored is not None
    if mirrored is not None:
        mcp_servers = _as_sent(self, mcp_servers, mirrored)
    # Narrowed by the host for the same reason session/new is, and it matters
    # MORE here: session/load re-initializes the session's servers, so a
    # rejected array does not just fail to add tools -- it takes them away from
    # a conversation that already had them.
    # Bound once, for the same consumers as session/new: see the note there.
    await self._write_remote_token()
    # The project servers the person has not approved, as session/new holds them.
    if self.acp_backend == ACP_BACKEND_KIRO:
        mcp_servers = await self._hold_project_servers(mcp_servers, active_agent, session_work_dir)
    # The same prune session/new gets (``mcp_prune``), for the same hosts.
    pruned = None
    if self.acp_backend in ACP_BACKENDS_PRUNE_UNSTARTABLE_MCP:
        pruned = await prune_session_servers(self.acp_backend, mcp_servers)
        mcp_servers = pruned.kept
    wire_servers = self._remote_session_servers(
        self._harness.session_mcp_servers(mcp_servers, agent_capabilities=self._agent_capabilities)
    )
    load_params: dict[str, Any] = {
        "sessionId": resume_sid,
        "cwd": session_work_dir,
        "mcpServers": wire_servers,
    }
    if session_file:
        # The CALLER decides, because the caller is what knows whether a
        # transcript exists: a host that locates the session from its id is
        # called with an empty path and the field never reaches it. Asking the
        # HOST instead would send the same requests today and cost something
        # real -- the _meta merge invariant below is pinned by a test that puts
        # a transcript path on KAS deliberately, and a per-host gate deletes
        # the only way to construct that collision.
        load_params["_meta"] = {"_kiro.dev/session_file": session_file}
    # Re-inject the agent definition, for the same reason create_session()
    # does: KAS registers client agents per session and has no --agent flag,
    # so a resumed session that is not handed them again advertises only the
    # modes it can find on disk. That set is NOT a superset of what
    # session/new had — KAS skips an agent profile written for kiro-cli — so
    # omitting this made the requested mode genuinely absent on resume, and
    # Guard A below then refused the load rather than run the backend default.
    #
    # Guarded on the backend rather than on the projection answering None, so
    # the kiro resume path reaches a comparison and STOPS: no awaited step,
    # nothing to unwind, no shared coroutine that could grow a failure mode
    # later. create_session() enters the same seam unconditionally, which is
    # the shape this one deliberately does not copy (the synchronous
    # ``session_request`` below is asked on every host, as on create). Reading the backend and
    # stopping is the smallest non-zero delta the kiro path can take for KAS
    # behaviour to exist here at all, and the harness exposes no property
    # meaning "this host needs its agent re-sent on resume" that could answer
    # it instead — the projection's own None is the only such signal, and
    # consuming it is what would cost the kiro path the awaited step.
    # None on the kiro path, where the host took its agent at spawn time; on KAS it is
    # the generation the wire payload was built from, and the activation bracket below
    # compares against it rather than re-reading the file.
    kas_agents = None
    helper_parent = ""
    launch_snapshots: list[str] = []
    payload_snapshot = None
    request_identity = ""
    withheld_notice = ""
    names_refusal = False
    # The servers the projection withholds (``SessionExtras.withheld_servers``); empty off KAS.
    withheld: tuple[tuple[str, str], ...] = ()
    # Confidential MCP clients' secrets for ``setClientSecret``; empty off KAS.
    prereg_clients: Any = None
    # The load that parks the session in the host's start agent first, when a
    # person waits on this re-open; ``None`` on every other resume and host.
    parking: dict[str, Any] | None = None
    # The native memory policy the load actually asks KAS for; "" states none.
    sent_kas_memory_mode = ""
    # What this load stated for background jobs; its queue follows it.
    kas_jobs = False
    # Whether this load turned Kiro Agent's workflows on.
    kas_workflows_on = False
    if self._acp_backend == ACP_BACKEND_KAS:
        if self._harness.client_meta_settings:
            # Read once, before the agent batch and the session head are rendered:
            # their contract follows the value this load states (``contract_jobs_on``).
            kas_jobs = await kas_jobs_on(self, session_key or "", active_agent)
        compose_agents_t0 = time.monotonic()
        kas_extras = await self._kas_custom_agents(
            active_agent,
            # The grant follows the withhold here too -- see create_session().
            member_dispatch=bool(member_session_key) and not member_withheld,
            crew_panel=panel_mounted,
            session_key=session_key,
            session_cwd=session_work_dir,
            **({} if worker_stubs is None else {"worker_stub_names": worker_stubs}),
        )
        _add_start_phase(compose_steps, "session_load.compose.agents", compose_agents_t0)
        kas_agents = kas_extras.custom_agents
        helper_parent = getattr(kas_extras, "shipped_helper_parent", "")
        payload_snapshot = kas_extras.derived_spec_snapshot
        # Mirrors create_session: the vault identity the request goes out under,
        # for the KAS catalog recorder (a load echoes the select too).
        request_identity = kas_extras.vault_identity
        # Mirrors create_session: the session-start notice (an unreadable prompt
        # file, withheld server settings) belongs to the resumed session too.
        withheld_notice = kas_extras.withheld_credentials_notice
        names_refusal = kas_extras.notice_names_refusal
        prereg_clients = getattr(kas_extras, "mcp_prereg_clients", None)
        withheld = getattr(kas_extras, "withheld_servers", ())
        # Same carriage as create_session: a resumed session re-initializes
        # its servers, and the managed ones must win the same-name contest
        # on load exactly as they did on new. User-declared servers go where they
        # went on new: the session-level array on an engine that reads its
        # ``_meta.kiro.timeout``, else the agent block, which KAS launches on a
        # cold session/load too and where it reads a user server's ``timeout``
        # (finish_settings_mcp). Probe record: the session/load hoist section of
        # docs/system-specs/modules/acp-client.md.
        # Read BEFORE the hoist: it moves launcher entries out of the batch, and
        # the recorded batch then lacks the snapshots this projection wrote.
        launch_snapshots = kas_env_launch.batch_snapshot_names(kas_agents)
        # Same as create_session: a worker stub the payload's spec read muted.
        mcp_servers = _drop_withdrawn_stubs(mcp_servers, kas_extras.withdrawn_stub_names)
        mcp_servers = await self._hold_project_servers(
            mcp_servers, active_agent, session_work_dir, kas_agents
        )
        mcp_servers = without_excluded_stubs(mcp_servers, kas_agents)
        kas_agents, mcp_servers = hoist_servers_for_session(
            kas_agents,
            active_agent,
            mcp_servers,
            session_token=stub_token,
            managed_entries=kas_extras.managed_entries,
            app_launches=kas_extras.app_launches,
            user_servers=kas_extras.hoist_user_servers,
            registry_pointers=kas_extras.hoist_registry_pointers,
        )
        if self.acp_backend in ACP_BACKENDS_SCOPED_LAZY_MCP and runtime_fabric_on():
            from kiro_crew.acp.kas_mcp_list_ask import scoped_current  # noqa: PLC0415 -- as create

            kas_agents, mcp_servers = await scoped_current(kas_agents, mcp_servers, session_key)
        # REBIND, not just re-assign the param: the hoist changes the array, and
        # wire_servers is what the stall diagnostic and the session report read.
        # Setting only load_params would leave both describing the pre-hoist roster
        # -- naming servers this resume did not send.
        wire_servers = self._remote_session_servers(
            self._harness.session_mcp_servers(
                mcp_servers, agent_capabilities=self._agent_capabilities
            )
        )
        load_params["mcpServers"] = wire_servers
        # Same as create_session: a sub-agent the workspace cannot bind is named.
        remote_notices: list[str] = []
        registered = len(kas_agents or ())
        kas_agents = self._remote_workspace_agents(
            kas_agents, wire_servers, active_agent=active_agent, notices_out=remote_notices
        )
        if len(kas_agents or ()) < registered:
            # Same re-prune as create_session, rebinding the request with the array.
            wire_servers = self._remote_session_servers(
                without_excluded_stubs(wire_servers, kas_agents)
            )
            load_params["mcpServers"] = wire_servers
        withheld_notice = "\n\n".join(n for n in (withheld_notice, *remote_notices) if n)
        from kiro_crew.acp import kas_memory

        kas_memory_mode = kas_memory.runtime_memory_mode(self.acp_backend, kas_memory_mode)
        if kas_memory_mode:
            load_params = with_client_meta_settings(
                load_params, kas_memory.memory_settings(kas_memory_mode)
            )
        # KAS reads the workflow setting per session and keeps it only from
        # the request it arrives on; the allowlist must name its tools too
        # (see create_session). Written after the agent batch, which owns
        # ``_meta.kiro`` and would replace a settings key written before it.
        # Imported only on this Kiro Agent path, so another harness loads no workflow module.
        from kiro_crew.kas_workflows import chat as kas_chat

        kas_wants = await kas_chat.wants_workflows(session_key)
        # Asked only for a chat that wants the tools: it may build the router (see create_session).
        kas_workflows_on = kas_wants and routes_runs(self._workflow_sink)
        kas_chat.record_session_workflows(session_key, kas_workflows_on)
        if kas_workflows_on:
            attach_kas_custom_agents(
                load_params,
                kas_chat.with_workflow_tools(kas_agents, active_agent),
                memory_mode=kas_memory_mode,
            )
        else:
            attach_kas_custom_agents(load_params, kas_agents, memory_mode=kas_memory_mode)
        if kas_chat.is_chat_session_key(session_key):
            # A chat's load states the setting, on or off: KAS keeps the value it
            # saved when a load states none, which after a gateway restart could be
            # an earlier ``true`` the switch has since turned off.
            load_params = with_client_meta_settings(
                load_params, kas_chat.workflow_settings(kas_workflows_on)
            )
        if self._harness.client_meta_settings:
            # Background jobs, stated on or off on every KAS load: KAS keeps a value
            # it saved when a load states none (see create_session). The queue below
            # follows what the request stated.
            auto = moves_long_calls(session_key or "") if kas_jobs else True
            load_params = with_client_meta_settings(
                load_params, jobs_settings(kas_jobs, auto_move=auto)
            )
        # The same last word session/new gets, asked before the steps below that
        # read what it returned.
        load_params, agent = self._harness.session_request(
            restore_method,
            load_params,
            agent,
            agent_capabilities=self._agent_capabilities,
        )
        # The policy the resume was actually asked for, which KAS must acknowledge.
        sent_kas_memory_mode = kas_memory.sent_memory_mode(load_params)
        if resume_sid in self._parked_copies:
            # A re-open on this process was cut off before the engine confirmed
            # freeing the copy it parked. The engine ignores the batch of a load
            # for a session it holds, and that copy's agent declares no server.
            raise AcpRuntimeError(
                f"session/load of {resume_sid}: this process still holds the copy "
                "loaded to park it in the start agent"
            )
        # Only where the engine can free a session and keep its record: the
        # parked copy must be gone before the load below.
        if person_waits(start_priority, focus_resume=focus_resume) and self.can_release():
            parking = parking_load(load_params)
    else:
        # The same last word every other host's session/new gets: codex asks its
        # adapter to hold the ``session/resume`` reply for the array's MCP startup.
        load_params, agent = self._harness.session_request(
            restore_method,
            load_params,
            agent,
            agent_capabilities=self._agent_capabilities,
        )
    if harness_state is not None:
        # What this session enforces, from the spec its array was projected from.
        await self._harness.adopt_session_spec(
            harness_state,
            consumed_spec if isinstance(consumed_spec, dict) else None,
            crew_wrapped=self._sandbox_wrapped_by_crew,
        )
        # This session's own envelope, on every host that prepared per-session
        # state, built after the final array it travels with: a resume carries
        # the same settings exclusion its session/new did.
        meta = self._harness.session_meta(
            harness_state,
            wire_servers,
            zero_tools=zero_tools,
            builtin_tools=builtin_tools,
            stub_token=stub_token,
        )
        if meta is not None:
            load_params["_meta"] = {**(load_params.get("_meta") or {}), **meta}
    if self.acp_backend in ACP_BACKENDS_SEED_LOCAL_SETTINGS:
        from kiro_crew.agent_sdk.project_mcp_holds import hold_session_params

        load_params = await hold_session_params(
            self.acp_backend, active_agent, load_params, agent_version=self._agent_version
        )
    # What this load applies, taken before the park and the web entries below, on a
    # host that re-injects: the re-inject compares it with what the resident session
    # was sent. Every other host computes nothing.
    mcp_fingerprint = ""
    if self.acp_backend in ACP_BACKENDS_MCP_WIRE_REINJECT:
        mcp_fingerprint = projection_fingerprint(
            load_params,
            stub_token,
            projection=kas_agents,
            spec=ref_spec,
            prereg_clients=prereg_clients,
            vault_identity=request_identity,
            member_mounted=member_mounted,
            helper_parent=helper_parent,
        )
        if before_send is not None and not await before_send(mcp_fingerprint):
            raise McpProjectionUnchanged([*launch_snapshots, *crew_bridged], prereg_clients)
    if runtime_fabric_on():
        from kiro_crew.acp.start_steps_fabric import parking_needed, switch_needed  # noqa: PLC0415
        from kiro_crew.session_scratch_fabric import with_session_scratch  # noqa: PLC0415

        load_params = await with_session_scratch(self, load_params, session_key or "")
        # Parked before its close, unless a refused load took it out of the start agent since.
        parked = getattr(before_send, "parked", False) and not crew_web_port
        if parking and (
            parked or not parking_needed(self, load_params, kas_agents or [], session_key or "")
        ):
            parking = None
        load_params, parking = load_replay_fabric.last_turn_only(
            self.acp_backend, load_params, parking, must_exist=require_replay
        )
    budget = await self._session_start_budget()
    _add_start_phase(phases, "session_load.compose", compose_t0)
    _merge_start_phases(phases, compose_steps)
    if parking is not None:
        # The park's own load replays the conversation too: counted as replay, and
        # never toward this load's ``require_replay``, whose count starts again below.
        self._load_replay_frames[resume_sid] = 0
        try:
            await self._park_in_start_agent(resume_sid, parking, budget)
        finally:
            self._load_replay_frames.pop(resume_sid, None)
    # Before the request, as on session/new, and after the park, whose release
    # unregisters this id and its record with it (kas_registry_loopback).
    kas_registry_loopback.register(
        self.pid,
        wire_servers,
        str(session_work_dir),
        session_id=resume_sid,
        started=getattr(self, "_start_time", None),
        channel_id=channel_id,
    )
    if crew_web_port:
        # As on session/new: the load the engine's sandbox rule refused, sent
        # again. Here for the same reason as the record above: after the park.
        wire_servers = kas_registry_loopback.web_entries(
            self.pid,
            wire_servers,
            str(session_work_dir),
            crew_web_port,
            resume_sid,
            getattr(self, "_start_time", None),
            channel_id,
        )
        load_params["mcpServers"] = wire_servers
    # Only the frames this load brings decide it, never an earlier start's.
    kas_registry_loopback._RULE_SEEN.pop(resume_sid, None)
    self._session_inits_in_flight += 1
    loaded_session_id = ""
    # Every load counts the turns the engine replays for it, so the reader tells that
    # replay from a lost update; only ``require_replay`` refuses a load with none.
    self._load_replay_frames[resume_sid] = 0
    rpc_t0 = time.monotonic()
    try:
        # session/load is gated by the SAME MCP (re-)initialization as
        # session/new — kiro-cli re-initializes the session's servers on
        # load, and the runtime stages mcp/oauth_request frames while
        # EITHER request is in flight (the _session_inits_in_flight-keyed
        # staging in _reader_loop, closed by _finish_session_init; see
        # docs/system-specs/modules/acp-client.md "loading a session
        # triggers MCP re-initialization") — so it gets the same budget.
        capture_start_snapshot(session_key)  # this load's own app snapshot
        request_sent_at = time.time()
        if runtime_fabric_on() and harness_state is None and not current_start_key():
            sent = self._send_and_await(restore_method, load_params, timeout=budget)
            resp = await abandoned_load_fabric.load_or_close(self, resume_sid, session_key, sent)
        elif harness_state is None and not current_start_key():
            resp = await self._send_and_await(restore_method, load_params, timeout=budget)
        else:
            # A per-session host's load, and a Bot chat's, is kept to its end: a load
            # abandoned while the adapter works on it (a cancel, a timeout) would
            # leave a session resident with no owner on a process other chats keep
            # alive, so it is closed once the request settles (``_close_abandoned_load``),
            # and a Bot chat's start is held until that close is confirmed.
            load_task = asyncio.ensure_future(
                self._send_and_await(restore_method, load_params, timeout=budget)
            )
            try:
                resp = await asyncio.shield(load_task)
            except BaseException:
                _abandon_load(self, resume_sid, load_task)
                raise

        # A genuine resume echoes "modes" in the response (same signal AcpClient
        # keys on). Anything else means load did not actually restore state. A
        # host that never sends one (``ACP_BACKENDS_LOAD_WITHOUT_MODES``) restored
        # the session when it answered without an error, as ``AcpClient`` reads it.
        if "modes" not in resp and self.acp_backend not in ACP_BACKENDS_LOAD_WITHOUT_MODES:
            raise AcpRuntimeError(f"{restore_method} did not resume session {resume_sid}: {resp}")
        loaded_session_id = resume_sid
    except AcpFrameTooLarge as exc:
        exc.session_start_failed = True
        raise
    except AcpRequestTimeout as exc:
        # Read the staged MCP reports before the finally below clears them.
        raise self._session_start_stalled(exc, restore_method, wire_servers) from exc
    finally:
        _add_start_phase(phases, "session_load.rpc", rpc_t0)
        buffered_init = self._finish_session_init(loaded_session_id)
        # The count ends with the load, however it ends, so the map holds only loads
        # in flight. shortcut: a turn the engine still replays after a load that
        # timed out or was cancelled counts as a lost update; keep the count to the
        # load's late answer if that ever shows in the series.
        replayed_turn_frames = self._load_replay_frames.pop(resume_sid, 0)
        if not loaded_session_id:
            # Nothing was restored: the fresh session that replaces this load
            # on the same runtime must not find its record.
            # shortcut: a cancel after the response and before the handle leaves
            # the record with the resident session, as it leaves that session's
            # queue; close the window for both if it bites.
            kas_registry_loopback.forget(pid=self.pid, session_id=resume_sid)

    if runtime_fabric_on():
        replayed_turn_frames += load_replay_fabric.older_entries(resp)
    if require_replay and not replayed_turn_frames:
        # Free the resident session but keep its stored record: on KAS the
        # teardown verb deletes the record, and a refusal that was wrong would
        # then lose a real conversation. The caller starts a fresh session.
        await self.evict_session(resume_sid)
        raise AcpResumeNotRestored(
            f"session/load of {resume_sid} replayed no earlier turn: "
            "the stored conversation was not restored"
        )

    if sent_kas_memory_mode:
        from kiro_crew.acp import kas_memory

        try:
            kas_memory.require_memory_ack(resp, sent_kas_memory_mode)
        except Exception:
            # A refused resume must retain its stored conversation.
            await self.evict_session(resume_sid)
            raise

    # Register the queue AFTER _send_and_await returns. During session/load
    # kiro-cli replays the full prior transcript on stdout; without a
    # registered queue those replay frames hit the "unknown session -> drop"
    # path in the reader loop and are silently discarded. Only frames
    # arriving AFTER this point (from future prompt() calls) reach the queue.
    # The load response itself routes via _pending_requests, not the session
    # queue, so this reorder is safe.
    # session/load re-initializes this session's servers, so the resumed
    # session gets its own report against the roster load re-declared. Opened
    # with the queue and no await in between, as create_session does.
    report = self._open_mcp_report(resume_sid, wire_servers)
    # What the array left out is this resume's own failure, on its new report: the
    # prune's servers, and the spec writer's drops, which no array carries.
    record_pruned(
        report,
        (*(pruned.pruned if pruned is not None else ()), *spec_dropped),
        pruned.omitted if pruned is not None else 0,
    )
    # Mirrors create_session: what the projection decided not to hand this session.
    if mirrored is not None:
        withheld = mirrored.withheld
    report.record_withheld(
        withheld,
        wait_for_host=mirrored is None or registry_record_waits(self.acp_backend, session_key),
    )
    record_sent_entries(report, kas_agents, active_agent, wire_servers)
    # A host with per-session state (claude) can start a turn on its own; its
    # queue tells the handle (``session_handle_agent_turns``). One flag read.
    # A KAS chat with background jobs on reads the turn a job's end starts, too.
    queue: asyncio.Queue[JsonRpcMessage | None] = frame_queue_for(
        self._harness.per_session_state,
        kas_jobs,
    )
    queue = new_session_queue(self, kas_jobs, queue)
    self._session_queues[resume_sid] = queue
    self._session_cwds[resume_sid] = str(session_work_dir)
    for msg in buffered_init:
        queue.put_nowait(msg)
        self._fold_mcp_frame(resume_sid, msg)
    if harness_state is not None:
        self._session_harness_states[resume_sid] = harness_state
    if harness_state is not None or self._harness.checks_stateless_session_start:
        try:
            # A restored session carries the mode it was left in, so it is checked
            # again before its first prompt. A refusal ends only this session.
            await self._harness.after_session_start(
                harness_state,
                resume_sid,
                resp,
                send_request=lambda method, req: self._send_and_await(method, req, timeout=budget),
                close_session=lambda: self.terminate_session(resume_sid),
                agent_version=self._agent_version,
            )
        except BaseException:
            await asyncio.shield(self.terminate_session(resume_sid))
            raise

    if mirror_used:
        await record_stand_ins(report, self._scratch_dir, wire_servers, stub_token)
    # Mirrors create_session: a resumed session gets the same
    # canonical-crew watchdog snapshot, resolved off-loop.
    _crew = crew_agent if crew_agent is not None else self._crew_agent
    _wd = await start_watchdog_settings(_load_watchdog_settings, _crew)
    handle = AcpSessionHandle(
        session_id=resume_sid,
        queue=queue,
        runtime=self,
        watchdog=_wd,
        crew_agent=_crew,
        session_key=session_key,
        bound_cwd=str(load_params["cwd"]),
        mcp_report=report,
    )
    # Mirrors create_session: the resumed session's own stub token.
    handle.stub_session_token = stub_token
    note_http_start(self, handle, stub_token, request_sent_at)
    handle.mcp_projection_fingerprint = mcp_fingerprint
    handle.kas_memory_mode = sent_kas_memory_mode
    # A load that replayed turns restored a conversation the engine holds.
    handle.holds_engine_state = bool(replayed_turn_frames)
    # The restored history predates this handle's batch guard.
    batch_guard.mark_resumed(handle._batch_window)
    handle.member_dispatch_mounted = member_mounted
    # A fresh handle has no baseline of its own for the restored ledger, whose
    # counter already carries the session's earlier spend: it starts from the
    # last reading this process saw, and adopts its first one if it saw none.
    handle.last_prompt_stats.restore_cost_session(resume_sid)
    # Mirrors create_session: the resumed session re-declares the array, so it
    # re-derives the deny set that array came with and re-checks the generation.
    handle.spec_denied_tools = denied_tools
    handle.spec_zero_tools = zero_tools
    handle.consumed_agent_spec = consumed_spec
    handle.mirror_used = mirror_used
    if harness_state is not None:
        # Mirrors create_session: what the host's own setup decided that the
        # handle enforces.
        self._harness.bind_session_handle(harness_state, handle)
    # Mirrors create_session: the re-registered batch is what this session now
    # runs.
    self._harness.record_session_projection(handle, kas_agents, active_agent, helper_parent)
    # shortcut: a load that fails before this line leaves its bridge snapshots to the
    # boot sweep, as a failed KAS load leaves its batch; track them earlier if that bites.
    handle.kas_launch_snapshots.extend([*launch_snapshots, *crew_bridged])
    handle.kas_withheld_credentials_notice = withheld_notice
    handle.kas_notice_names_refusal = names_refusal
    if self._kas_telemetry_sent is not None:
        handle.kas_telemetry_notice = await asyncio.to_thread(
            kas_cli_settings.session_telemetry_notice, self._kas_telemetry_sent, session_work_dir
        )
    if self._mirrored_spec_check_needed(mirrored_snapshot):
        await self._require_unchanged_mirrored_spec(resume_sid, mirrored_snapshot)
    handle.request_vault_identity = request_identity
    handle.store_session_config(resp)
    # Feed and persist the advertised-model cache from the resumed session's
    # capture, same as the create path, and gated the same way so the kiro
    # path gains no call (harness-parity H13).
    if self.acp_backend in ACP_BACKENDS_ADVERTISED_MODEL_SELECTION:
        handle._feed_advertised_model_cache()
        await handle._persist_advertised_models_if_changed()
    # session/load echoes ``currentModelId`` exactly like session/new, and a
    # session persisted before the account's served list changed can come
    # back on a default the account does not serve — so the resumed session gets
    # the same served-default check as a fresh one.
    await handle.ensure_served_default()
    # Same as create_session, and for the same reason a resumed session gets
    # the served-default check: the option list came back on THIS response,
    # and a resumed session prompts the host exactly as a fresh one does, so
    # its permission boundary has to be armed here too. Refusal terminates
    # the resume_sid session rather than leaking it, matching the set_mode
    # cleanup below.
    try:
        await handle.apply_session_permission_routing()
        if self.acp_backend in ACP_BACKENDS_APPROVE_FOR_ME:
            # Before any prompt: the session's approve-for-me reads ``on`` or ``off``.
            await kas_approve_for_me.settle(handle)
    except Exception:
        await self.terminate_session(resume_sid)
        raise
    scope = (getattr(mirrored, "ref_scope", (None, False)),) if runtime_fabric_on() else ()
    self._guard_unresolved_mcp_refs(handle, ref_spec, active_agent, wire_servers, mcp_json, *scope)
    # Mirrors create_session: load re-declares the servers, so re-record them.
    handle.record_mcp_launches(ref_spec, wire_servers)
    await self._harness.note_mcp_servers(handle, active_agent, ref_spec, wire_servers, kas_agents)
    self._start_mount_check(handle, wire_servers, resume_sid, session_key, request_sent_at)

    mode_switched = False
    staged_before_switch = 0
    set_mode_ran = False
    activated_alias: str | None = None
    # Activate the agent (mirrors AcpClient step 4 — set_mode applies to a
    # resumed session too, not just fresh ones). If set_mode raises, the
    # caller falls back to create_session() (a fresh sid + its own queue),
    # so terminate this resume_sid session first — session/load already
    # succeeded so kiro-cli holds it; a plain local unregister would leak it
    # in the shared process (and leave the reader routing late transcript-
    # replay frames to an abandoned queue). terminate_session unregisters too.
    #
    # Guard (A2), same as create_session: the check below reads `agent`, and
    # this method's only caller passes `agent=agent or None`, so a resume with
    # no override reaches no check at all. A fresh runtime resuming a session
    # re-reads the spec from disk, so the spawn agent can fail to load here
    # exactly as it can on a cold start.
    await self._verify_spawn_agent_active(resume_sid, resp, override=agent)
    # Same routing-table question as create_session: a host with no agent
    # spec has no mode to resume onto either.
    mode_agent = agent if self._activates_agent_by_mode() else None
    _ids, _resumed_in, _adv = parse_session_modes(resp)
    if (
        mode_agent is None
        and kas_agents
        and self._activates_agent_by_mode()
        and (
            not self._harness.start_mode_ran_servers(_resumed_in or "")
            or (bool(_resumed_in) and active_custom_agent(load_params, _resumed_in) is None)
        )
    ):
        # The session came back in the host's server-less start agent (a re-open
        # that parked it there, finished or cut off), or in a mode this load
        # sent no definition for: the host's own default, which is where a
        # stored start agent resumes when the batch does not carry it. No
        # prompt runs in either, so the session's own is activated even with no
        # override, as create_session activates an injected default, and guard
        # (A) below refuses a session whose own agent is not advertised.
        # shortcut: two things are not told apart here. The host answers a load
        # of a session its start agent fell back from exactly as one a built-in
        # the host or another client left it in (measured, kiro-cli 3.2.1), so
        # that built-in is replaced by the session's own agent too; Kiro Crew
        # itself offers no way into one (pinned by
        # test_kas_reopen_parking.py::test_no_kiro_crew_entry_point_switches_a_running_session).
        # And the start agent is known by its id alone, so a session switched to
        # another agent carrying that id is put back as well. Record the parked
        # state where the re-open writes it if either is ever reported.
        mode_agent = self._agent
    # Guard (C) -- see create_session: advertised, but as the host's own.
    # Same wire id as create_session: the batch this load re-sent was renamed.
    mode_wire = (
        kas_wire_agent_id(mode_agent)
        if mode_agent and kas_agents
        else self._wire_mode_id(mode_agent)
    )
    refusal = self._harness.activation_refusal(mode_wire, resp) if mode_wire else None
    if refusal:
        await self.terminate_session(resume_sid)
        raise AcpRuntimeError(refusal)
    if mode_agent and mode_wire and self._mode_available(mode_wire, resp):
        # Measured BEFORE the request goes out, which is the only moment the
        # answer is unambiguous: everything queued right now initialized
        # under the pre-switch mode. Reading it after set_mode returns would
        # count the switched-to agent's own registrations -- which kiro-cli
        # can emit before it answers -- as pre-switch, and those frames are
        # then consumed without being recorded, leaving the panel at a false
        # "no report" for the rest of the session.
        staged_before_switch = handle.queued_frame_count()
        reported_before_switch = handle.mcp_session_report().fold_mark()
        self._switched_model_record().pop(resume_sid, None)
        mode_t0 = time.monotonic()
        try:
            if runtime_fabric_on() and not switch_needed(kas_agents, resp, mode_wire):
                # It runs in that agent: what is left of the switch is its check of the file.
                await self._require_unchanged_mirrored_spec(resume_sid, payload_snapshot)
            else:
                activated_alias = await self._activate_mode_bracketed(
                    resume_sid,
                    mode_agent,
                    budget=budget,
                    payload_snapshot=payload_snapshot,
                    wire_registered=kas_agents is not None,
                    mode_id=mode_wire,
                )
        finally:
            _add_start_phase(phases, "session_load.mode", mode_t0)
        set_mode_ran = True
        handle.active_agent = mode_agent
        await self._served_default_after_mode(handle, resume_sid)
        # See create_session: after a real mode switch, registration frames
        # staged during session/load describe the pre-switch roster, unless
        # that mode was the host's server-less start agent.
        _ids, _current, _adv = parse_session_modes(resp)
        mode_switched = (
            mode_wire != _current
            and (bool(_current) or self._harness.notification_aliases.mcp_readiness)
            and self._harness.start_mode_ran_servers(_current or "")
        )
        if mode_switched:
            # See create_session: those frames were the previous agent's roster.
            handle.mcp_session_report().forget_reported(reported_before_switch)
    elif mode_agent:
        # Guard (A) — see create_session. A resumed session always echoes a
        # `modes` list (checked above), so an absent agent means its config
        # isn't loaded. Fail closed rather than silently resuming on a
        # different (broader) default agent than the one requested.
        _ids, _current, _adv = parse_session_modes(resp)
        await self.terminate_session(resume_sid)
        cause, remedy = await asyncio.to_thread(
            unavailable_mode_explanation,
            mode_agent,
            kiro_cli_engine=self._harness.backend == ACP_BACKEND_KIRO,
        )
        raise AcpRuntimeError(
            f"Agent mode {mode_agent!r} is not available for resumed session "
            f"{resume_sid} (advertised modes: {_ids or 'none'}); {cause} Refusing "
            f"to run the backend default mode {_current or '(unknown)'} in its place. "
            f"{remedy}"
        )

    # Drain MCP-init / oauth / config notifications before the first prompt
    # (parity with AcpClient). Transcript-replay frames were already dropped
    # before the queue was registered above, so only genuine init frames
    # remain to drain here. MCP-free runtimes skip the no-report ceiling.
    # After a real mode SWITCH, staged reports are pre-switch — don't arm.
    mcp_t0 = time.monotonic()
    try:
        if self._harness.notification_aliases.mcp_readiness:
            await self._wait_managed_mcp(
                handle,
                load_params,
                active_agent,
                budget,
                staged_before_switch if mode_switched else 0,
                start_priority,
                focus_resume=focus_resume,
            )
        elif self._expect_mcp_reports and self._host_sends_mcp_init:
            await handle.drain_init(
                stale_report_frames=staged_before_switch if mode_switched else 0
            )
            from kiro_crew.acp.crew_servers_wait import wait_crew_servers  # call-time: facade

            await wait_crew_servers(handle)
        else:
            await handle.drain_init(no_report_ceiling=0.0)
    finally:
        _add_start_phase(phases, "session_load.mcp_ready", mcp_t0)
    # The load has read every frame it counts: the queue now waits for a turn.
    # No turn can be running yet, since the handle has not been handed out.
    set_parked(self._session_queues.get(resume_sid), True)

    if active_agent == self._agent and str(session_work_dir) == str(self._work_dir):
        self._copy_native_launch_sources(
            handle, set_mode_ran=set_mode_ran, activated_alias=activated_alias
        )
    # The head this load re-sent, when the engine is known to apply it: a resumed
    # turn re-sends the agent prompt only when the session does not hold one.
    for definition in kas_agents or ():
        if definition.get("id") == active_agent and handle.kas_agent_prompt_applied:
            session_head.record(
                handle.native_context_documents, active_agent, definition.get("prompt")
            )

    # A resume re-initializes the MCP servers and forks the same agent
    # processes a fresh session does, so it needs the same scan; without it
    # every descendant a resumed session created stays unrecorded. It runs
    # beside the session, as create_session's does, and every kill waits for it.
    self._record_tree_in_background()

    if prereg_clients:
        # After the session's own agent is active, as create_session sends them: a
        # re-open parked in the start agent declares no server the request could
        # name until ``set_mode`` above. Nothing holds the handle yet, so a
        # cancellation in the wait frees the session here, keeping its stored
        # conversation as a refused resume does.
        try:
            await kas_client_secret.deliver_prereg_clients(self, resume_sid, prereg_clients)
        except BaseException:
            await asyncio.shield(self.evict_session(resume_sid))
            raise

    if kas_workflows_on:
        from kiro_crew.kas_workflows import launch_setting  # only here: other harnesses load none

        # The chat's "Use workflows" pick may be newer than the value the load restored.
        try:
            await launch_setting.apply_pick(handle, session_key, restored=True)
        except BaseException:  # a cancel: the session is freed as above
            await asyncio.shield(self.evict_session(resume_sid))
            raise

    # The MCP start summary a new session writes, timed from the restore request.
    _log_mcp_settle_times(self, resume_sid, rpc_t0)
    logger.info("Resumed session %s on runtime PID %d", resume_sid, self._pid or 0)
    return handle


async def _park_in_start_agent(
    self: AcpRuntime, session_id: str, params: dict[str, Any], timeout: float
) -> None:
    """Make the stored session *session_id* come back in the host's start agent.

    Up to three requests. For a session stored in its own agent none of them
    starts a project MCP server: ``session/load`` with
    *params* (``kas_start_agent.parking_load``: the session's own agent without
    its servers, only project-server refusal stubs at session level), ``session/set_mode`` to the start
    agent, which is what the engine stores, and the release that frees the
    resident copy and keeps the record. The caller's own ``session/load`` then
    resumes in the start agent.

    A load that fails here raises as the caller's own would, so the provider's
    retry and fresh-session paths see one failure, not two. A load the engine
    answered with an error loaded nothing, so nothing is held and the id is not
    listed: the provider's retry past a stale session lock loads it again. A
    load with no answer, or one too large to read, may still be held. A session
    the engine brought back in another agent than its own (one it was switched
    to) is left in it, and a ``set_mode`` that
    fails leaves the stored mode as it was; either way the caller's load takes the
    order it always took. A copy the engine did not confirm freeing raises: the
    engine ignores the batch of a load for a session it still holds, and the
    held copy's agent declares no server.

    No session queue is registered for the id while this runs, so the turns the
    engine replays are dropped by the reader, as they are during any load, and
    counted as replay (the caller keeps ``_load_replay_frames`` for the id).
    """
    from kiro_crew.agent_sdk.project_mcp_holds import hold_session_params

    params = await hold_session_params(self.acp_backend, self._agent, params)
    started = time.monotonic()
    parked = False
    # Held by the engine from the request below until its release is confirmed;
    # load_session refuses the id on this process for as long as it is listed.
    self._parked_copies.add(session_id)
    held = True
    try:
        try:
            resp = await self._send_and_await(METHOD_SESSION_LOAD, params, timeout=timeout)
        except (AcpRequestTimeout, AcpFrameTooLarge):
            raise
        except AcpRuntimeError:
            # The engine's own answer: it did not load the session.
            held = False
            raise
        session_answered(self)
        ids, current, _adv = parse_session_modes(resp)
        parked = current == START_AGENT_ID
        # Only a session stored in its own agent, the batch's first entry, is
        # parked: the switch after the caller's load puts that agent back, which
        # would replace any other agent the session was switched to.
        own_id = params["_meta"]["kiro"]["customAgents"][0].get("id")
        if not parked and current == own_id and START_AGENT_ID in ids:
            try:
                await self._send_and_await(
                    METHOD_SET_MODE,
                    {"sessionId": session_id, "modeId": START_AGENT_ID},
                    timeout=timeout,
                )
                parked = True
            except Exception:
                logger.warning(
                    "session %s: could not park it in the start agent; "
                    "its MCP servers connect in the stored order",
                    session_id,
                    exc_info=True,
                )
    finally:
        if not held or await self.release_session(session_id):
            self._parked_copies.discard(session_id)
    if session_id in self._parked_copies:
        raise AcpRuntimeError(
            f"session/load of {session_id}: the copy loaded to park it in the start "
            "agent could not be freed"
        )
    logger.info(
        "session %s: %s for its re-open in %.0f ms",
        session_id,
        "parked in the start agent" if parked else "left in its stored mode",
        (time.monotonic() - started) * 1000,
    )


async def _wait_managed_mcp(
    self: AcpRuntime,
    handle: AcpSessionHandle,
    params: dict[str, Any],
    agent: str,
    timeout: float,
    stale_report_frames: int,
    start_priority: StartPriority = StartPriority.BACKGROUND,
    *,
    focus_resume: bool = False,
) -> None:
    from kiro_crew import turn_timing  # noqa: PLC0415 -- not at import
    from kiro_crew.platform_compat import awake_now  # noqa: PLC0415

    # *params* carries the batch as sent, so its entry is keyed by the wire id.
    wire_agent = kas_wire_agent_id(agent)
    required = required_managed_servers(params, wire_agent)
    t_own = awake_now() if turn_timing.ENABLED else 0.0
    try:
        # Read off the loop: the declaration is config I/O.
        governed = bool(required) and await asyncio.to_thread(_declared_governed)
        if required:
            # Off the loop too: the agent's managed tool policy is read from its spec.
            policy_hidden = await asyncio.to_thread(policy_hidden_servers, agent, required)
            try:
                await handle.wait_mcp_ready(
                    required,
                    timeout,
                    stale_report_frames=stale_report_frames,
                    tool_policy=active_custom_agent(params, wire_agent),
                    # The names THIS request injected at session level, as sent:
                    # the one declaration site a provenance-less backend is
                    # known to honour over a same-named global server.
                    injected=frozenset(roster_names(params.get("mcpServers"))) & set(required),
                    # Declared registry mode: the KAS customAgents wire has no slot for
                    # the registry marker (see ``kas_agents._project_mcp_servers``), so
                    # a governed host's catalog filter drops Crew's managed servers and
                    # never reports them. The full budget would only be spent and then
                    # fail, and the retry meets the same filter. After a short settle
                    # with nothing named, the session starts instead; a server the host
                    # did name keeps the full budget and every readiness guard.
                    governed=governed,
                    policy_hidden=policy_hidden,
                )
                turn_timing.fabric_phase("mcp_own_ready", (awake_now() - t_own) * 1000.0)
            except KasGovernanceOffError as exc:
                # A governance read Kiro refused because Crew's sign-in is dead
                # is a sign-in problem, not a transient one: say so now rather
                # than let the retry ladder meet the same wall. Only Crew-owned
                # auth can be checked here; kiro-cli owns a cli-owned relay's.
                not_renewed = self._kas_sign_in_not_renewed
                blocked = False  # The check renews again, and raises while the rule holds.
                try:
                    dead = self._kas_host_auth and await sign_in_refused(
                        self._kas_served_token_digest,
                        bundle=bool(getattr(self.kas_spawn_route, "bundle", False)),
                    )
                except HostSignInNotRenewed as renewal:
                    dead, not_renewed, blocked = False, True, renewal.organization_blocked
                if dead:
                    raise AcpAuthRequired(
                        host_auth.signed_out_message(self.acp_backend, route=self.kas_spawn_route),
                        backend=self.acp_backend,
                    ) from exc
                # The host reads them once per process. One that serves another
                # session outlives this failed start, and the next would meet it again.
                exc.new_start_reads_again = not (set(self._session_queues) - {handle.session_id})
                if not_renewed:
                    # The engine had no token Kiro takes to read them with. Say that instead.
                    text, tag = host_auth.renewal_failure(blocked)
                    setattr(exc, tag, True)
                    exc.args = (text,)
                raise
            except AcpRuntimeError as exc:
                # Not a fault of Crew's servers when the engine refused to start
                # them itself under the organization's sandbox rule: the start is
                # run again with them as web entries (``retried_over_loopback``).
                if type(exc) is AcpRuntimeError and kas_registry_loopback.sandbox_rule_refused(
                    handle.session_id,
                    params.get("mcpServers"),
                    lambda: handle.mcp_session_report(),
                ):
                    raise SandboxRuleRefusal(str(exc)) from exc
                raise
        else:
            # An external-only agent still needs the ordinary OAuth/config
            # drain, even though it has no managed readiness requirement. A
            # process with MCP switched off starts no server, so no report can
            # ever arm the drain: holding for one would only spend the ceiling.
            expects_report = (
                self._expect_mcp_reports
                and self._host_sends_mcp_init
                and not self._mcp_switched_off
            )
            if expects_report and runtime_fabric_on():
                from kiro_crew.acp import fabric_runtime_session_setup  # noqa: PLC0415

                expects_report = fabric_runtime_session_setup.starts_a_server(params, wire_agent)
            await handle.drain_init(
                stale_report_frames=stale_report_frames,
                no_report_ceiling=None if expects_report else 0.0,
            )
        # An app agent's own app servers first, whoever is waiting: its prompt is
        # written around their tools. Bounded, never required (``servers_of``).
        # The agent's own id, not its wire alias: the lookup knows the declared name.
        # Only an owner named before a separator in a sent server name can be waited
        # for, so the lookup's walk ends at the last entry so named; a start whose
        # names have no such part skips it. The sent names are read once, so the
        # walk's end and the wait come from the same list.
        sent = sent_server_names(params, wire_agent)
        stop_after = sent_server_prefixes(sent)
        owner_app = (
            await asyncio.to_thread(owning_app_for_start, agent, stop_after) if stop_after else ""
        )
        app_own = servers_of(sent, owner_app)
        if app_own:
            await wait_own_app_servers(handle, app_own, APP_SERVER_WAIT_SECS)
        # Best effort, never required: a slow or dead one must not block the start.
        # Which servers, and why not the user's own when a person is waiting:
        # ``first_prompt_brief_wait``.
        brief = first_prompt_brief_wait(
            params, wire_agent, required, start_priority, focus_resume=focus_resume
        )
        # Waited for above already, on its own bound.
        brief = tuple(name for name in brief if name not in app_own)
        if brief:
            await handle.wait_mounted_mcp(brief, MOUNTED_MCP_WAIT_SECS)
        # The agent's own servers a person-waited start skipped: its first turn
        # is told of them, or holds its prompt for them (same rule).
        left, more = left_to_first_turn(
            params, wire_agent, required, start_priority, focus_resume=focus_resume
        )
        # An app server the start already waited for on its own bound is not held
        # for again by the first turn: the two waits would add up.
        left = tuple(name for name in left if name not in app_own)
        if left:
            report = handle.mcp_session_report()
            report.left_to_turn, report.left_omitted = left, more
        # KAS 0.66.117 and later send the ``model`` select after ``session/new``;
        # read it and run the served-default check on it before any prompt.
        await handle.settle_kas_model_select()
    except BaseException:
        # No handle escapes on failure. A fresh session/new has no history
        # to preserve, so evict it from the host and reap its MCP children.
        # A loaded one is closed instead, which frees the same but keeps its
        # record for a later resume. A SandboxRuleRefusal needs that too: the load
        # is sent again, and the engine takes a new array only for a session it
        # does not hold. Shielded, so a second cancel cannot cut the close.
        if "sessionId" in params:
            if runtime_fabric_on():
                from kiro_crew.acp.abandoned_load_fabric import close_left  # noqa: PLC0415

                await asyncio.shield(close_left(self, handle.session_id, handle._session_key))
            else:
                await asyncio.shield(self.evict_session(handle.session_id))
        else:
            await self.terminate_session(handle.session_id)
        raise


#: Closes of loads their caller abandoned: asyncio keeps only weak task references.
_ABANDONED_LOAD_CLOSES: set[asyncio.Task[Any]] = set()


def _abandon_load(runtime: AcpRuntime, resume_sid: str, load: asyncio.Future[Any]) -> None:
    """Hold the session id from the moment its caller abandons the load.

    A barrier is registered now, before the load settles, and a load of the same id
    waits on it (``_load_session_with_harness_state``); it is resolved once the load
    settled and, when that left a session to close, the close finished. So no retry
    can register the id while the abandoned load or its teardown is in flight.
    """
    key = (id(runtime), resume_sid)
    barrier: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    _PENDING_ABANDONED_CLOSES[key] = barrier
    # The chat's start lasts, and the session stays on its record, until the load's
    # own outcome settles it (``abandoned_start``).
    finish = abandoned_start(runtime, f"load:{resume_sid}:{id(load)}")
    bot_start = bool(current_start_key())

    def _release(*outcome: Any) -> None:
        finish(*outcome)
        if _PENDING_ABANDONED_CLOSES.get(key) is barrier:
            del _PENDING_ABANDONED_CLOSES[key]
        if not barrier.done():
            barrier.set_result(None)

    def _settled(fut: asyncio.Future[Any]) -> None:
        close = _close_abandoned_load(runtime, resume_sid, fut, bot_start)
        if close is None:
            exc = None if fut.cancelled() else fut.exception()
            # Only the host's own refusal restored nothing; anything else stays kept.
            _release("", host_refused(exc))
        else:
            close.add_done_callback(lambda _t: _release(resume_sid))

    load.add_done_callback(_settled)


def _close_abandoned_load(
    runtime: AcpRuntime, resume_sid: str, load: asyncio.Future[Any], bot_start: bool = False
) -> asyncio.Task[Any] | None:
    """Close the session a ``session/load`` its caller left restored, once it settles.

    A load that failed restored nothing; one that answered, or ran out of time while
    the adapter may still be loading, may have left the session resident, and no
    handle will ever own it. Teardown closes only this session: on KAS through
    ``evict_session``, which keeps the stored conversation (its teardown verb would
    delete it), elsewhere through ``terminate_session``, which also releases any
    per-session state recorded. A load that is not a Bot chat's closes through
    ``terminate_session`` on every host, as it does without the Bot's app tools.
    The close task, or None when nothing is closed.
    """
    if load.cancelled():
        return None
    exc = load.exception()
    if exc is not None and not isinstance(exc, AcpRequestTimeout):
        return None
    if resume_sid in runtime._session_queues:
        # A session of this id is registered: not the abandoned load's, which
        # registered nothing, so closing the id would end that session.
        return None
    from kiro_crew.acp.session_handle_lifecycle import _teardown_deletes_record

    close = (
        runtime.evict_session
        if bot_start and _teardown_deletes_record(runtime.acp_backend)
        else runtime.terminate_session
    )
    task = asyncio.ensure_future(close(resume_sid))
    _ABANDONED_LOAD_CLOSES.add(task)
    task.add_done_callback(_ABANDONED_LOAD_CLOSES.discard)
    return task


#: An abandoned load's barrier, by runtime and session id (``_abandon_load``).
_PENDING_ABANDONED_CLOSES: dict[tuple[int, str], asyncio.Future[None]] = {}


async def _load_session_with_harness_state(
    self: AcpRuntime, session_file: str, resume_sid: str, **kwargs: Any
) -> AcpSessionHandle:
    """:meth:`load_session` on a host that prepares each session itself.

    The twin of ``_create_session_with_harness_state``: the state is prepared in
    the session's own working directory first, and released here when the load
    fails before the session is recorded. A close of an abandoned load of the same
    id still in flight is awaited first, so its teardown cannot end this session.
    """
    pending = _PENDING_ABANDONED_CLOSES.get((id(self), resume_sid))
    if pending is not None:
        await asyncio.wait({pending})
    agent = kwargs["agent"] or self._agent
    work_dir = await self._session_work_dir(kwargs["cwd"])
    state = await self._harness.prepare_session(
        work_dir=work_dir,
        agent=agent,
        model=self._model or "",
        session_key=kwargs["session_key"],
        channel_id=kwargs["channel_id"],
        memory_mode="persistent",
        options={
            **(kwargs.get("harness_options") or {}),
            "agent_version": self._agent_version,
            "restored": True,
        },
    )
    try:
        return await self.load_session(session_file, resume_sid, **kwargs, harness_state=state)
    except BaseException:
        # Recorded but no handle came back (a cancel or a failure after the load
        # registered it): no caller holds the session, so it is closed here, which
        # releases the state too. Shielded, so the cancel cannot cut the close.
        owned = [sid for sid, held in self._session_harness_states.items() if held is state]
        if owned:
            await asyncio.shield(self.terminate_session(owned[0]))
        else:
            await self._harness.end_session(state)
        raise
