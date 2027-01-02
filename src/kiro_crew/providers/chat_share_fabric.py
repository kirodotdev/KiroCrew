"""Chat runtime sharing on the start path with the runtime fabric on.

Loaded only with the ``runtime_fabric`` preview on: :func:`kiro_crew.providers.chat_share.resolve_chat_share`
reads the switch first and hands the start here. With it off that module runs main's
``chat_runtime_sharing`` preview exactly. What differs here: the key carries the
gateway's one sharing pool (:func:`~kiro_crew.acp.chat_runtime_sharing_fabric.share_principal_of`)
instead of its session tree (a session with masks keeps the tree beside it,
``mask_tree``), a KAS start records its readiness, a lease-table wait is
timed as queue time, a joiner whose MCP init failed closes a poisoned engine to joins,
and a KAS engine at the native sub-agent floor lets such a chat share. The placement
stands on its own: it inherits nothing from main's class, whose unchanged methods it
carries (``test_fabric_copies_follow_main.py`` holds them equal), and it imports the rules
it shares with main from their owner. From :mod:`kiro_crew.providers.chat_share` it takes
only the helpers main's class does not own (a harness's own sign-in era among them), which
stay there once that class is gone.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from kiro_crew import (
    engine_skill_folders_fabric,
    engine_start_load_fabric,
    fabric_session_verdict,
    runtime_ownership,
    runtime_recovery_fabric,
    turn_timing,
)
from kiro_crew.acp import (
    chat_runtime_sharing_fabric,
    engine_native_leave,
    kas_deferral_share_fabric,
)
from kiro_crew.acp.chat_runtime_sharing import (
    agent_pins_tool_surface,
    agent_spawns_native_subagents,
    agent_spec_generation,
    chat_runtime_sharing_harness_enabled,
    keys_tool_surface,
    share_tree_root_of,
)
from kiro_crew.acp.chat_runtime_sharing_fabric import (
    KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE,
    ChatRuntimeKey,
    chat_runtime_cap,
    chat_sharing_ineligible_reason,
    hidden_credential_paths,
    kas_chat_sharing_ready,
    member_scope_of,
    note_kas_ready,
    per_session_fields,
    project_seal_of,
    share_principal_of,
    trust_scope_for,
)
from kiro_crew.acp.declared_server_count_fabric import count_declared_servers
from kiro_crew.acp.kas_file_servers_fabric import connected_from_files
from kiro_crew.acp.mcp_session_report import McpSessionReport, sanitize_sink_text
from kiro_crew.acp.runtime import AcpRequestTimeout, AcpRuntimeError
from kiro_crew.acp.session_handle_mcp import KasGovernanceOffError
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.claims_fabric import SHARED_ENGINE_DIED
from kiro_crew.fabric_session_verdict import SESSION_ENGINE_NATIVE, SessionFacts, Tri
from kiro_crew.metrics.chat_runtime_share import record_placed, record_refused
from kiro_crew.providers.chat_share import (
    _PLACEMENT_ATTEMPTS,
    _UNIQUE_GENERATION_PREFIXES,
    _coder_env_mark,
    _codex_external_sandbox_for,
    _kas_telemetry_for,
    _kill_stranded,
    _names_owner,
    _seeds_auto_permission_mode,
    _self_signed_era,
)
from kiro_crew.runtime_ownership import CHAT_RUNTIME_CAP, Acquisition
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.ssh_auth_sock_consent import coder_agent_env_present, coder_env_outdated

if TYPE_CHECKING:
    from kiro_crew.acp.runtime import AcpRuntime
    from kiro_crew.providers.acp import AcpProvider

#: The head logged these lines under main's module name; they keep it.
logger = logging.getLogger("kiro_crew.providers.chat_share")

#: The skill folders a chat sees now (``engine_skill_folders_fabric.read_skill_folders``).
_SkillFoldersSeen = dict[str, engine_skill_folders_fabric.FolderId | None]

#: How long a start goes by what it read: about as long as reading it all again takes. What
#: changes within it counts from the next start on.
_READING_HOLDS_SECS = 0.05


class _Reading(NamedTuple):
    """What :func:`resolve_chat_share` read for a start beside its key, and when it was done."""

    facts: SessionFacts
    skills: _SkillFoldersSeen
    at: float


async def _settle_release(lease: str) -> AcpRuntime | None:
    """Release *lease* and return the runtime the release hands back, through any cancellation.

    The release runs as one task this frame waits on in a shield loop, so a
    second cancellation cannot strand the lease the first one was unwinding. The
    caller re-raises its own exception afterwards.
    """
    task = asyncio.ensure_future(runtime_ownership.table().release(lease))
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    return cast("AcpRuntime | None", task.result())


def _in_instance_slice(
    spawn: Callable[[], Awaitable[AcpRuntime]],
) -> Callable[[], Awaitable[AcpRuntime]]:
    """*spawn* for an engine other chats may join: started in the instance slice.

    A process sits in one cgroup, and with Shared Crew's fair admission a start runs in
    its person's slice: that person's ``MemoryMax`` would then end every tenant's turn.
    """

    async def found() -> AcpRuntime:
        from kiro_crew.shared_crew.containment import principal_scope

        with principal_scope(None):
            return await spawn()

    return found


class ChatSharePlacement:
    """One eligible chat start's placement: its key, its lease, and whether it joined."""

    #: ``None`` once a placement found the key changed: what was read with it is out of date.
    reading: _Reading | None = None

    def __init__(
        self,
        provider: AcpProvider,
        *,
        work_dir: str | Path,
        agent: str,
        sandbox_mode: str,
        extra_env: dict[str, str],
        mcp_gateway_overlay: Any,
        mcp_gateway_socket: Any,
        configured_model: str,
        launch_agent: str,
        session_key: str,
        cap: int,
        spec_generation: str,
        sandbox_tier: str,
        forward_ssh: bool,
        agent_env: dict[str, str] | None = None,
        kas_telemetry: bool = True,
        codex_external_sandbox: bool = False,
        principal: str = "",
        member_scope: tuple[str, str] = ("", ""),
        tool_surface_pinned: bool = False,
        harness_era: str | None = None,
        sealed_paths: tuple[str, ...] = (),
        kas_chat_flags: tuple[bool, bool] = (True, True),
        servers: tuple[int, frozenset[str]] = (0, frozenset()),
    ) -> None:
        self._provider = provider
        #: How many MCP servers this start connects, 0 where they do not load the engine, and
        #: the web ones' names.
        self._servers = servers
        # KAS takes ``codeIntelligence`` once, at ``initialize``, from the founder's folder.
        self._kas_chat_flags = kas_chat_flags
        #: The provider's start-queue callbacks, pinned by a test: a lease-table wait is queue time.
        names = ("_on_gate_queued", "_on_gate_acquired")
        self._clock = tuple(getattr(provider, name, None) for name in names)
        # The folder's sealed project MCP files, keyed where the folder is not.
        self._sealed_paths = sealed_paths
        # The sharing scope, read once at this start: the gateway's one pool, and off
        # KAS a Bot session's own member and store (``trust_scope_for``).
        self._principal = principal or session_key
        self._member_scope = member_scope
        # A chat whose engine is sent a Tool Search list keys that list, or its own agent
        # and spec where the list can serve no other agent (``kas_deferral_share_fabric``).
        self._tool_surface_pinned = tool_surface_pinned
        # codex and claude read their own credential, never Kiro's, so their era is
        # their own (:func:`_self_signed_era`), read and re-read in place of Kiro's.
        self._self_signed_backend = (
            str(getattr(getattr(provider, "_client", None), "backend", "") or "")
            if harness_era is not None
            else ""
        )
        # ``agent.env`` as this start read it: a child takes it at spawn and never
        # re-reads it, so a saved change must found a new process rather than join
        # one that carries the old values. A founding spawn launches with this same
        # snapshot (``spawn_agent_env``), so a process always carries what its key says.
        self._agent_env = dict(agent_env or {})
        # The telemetry opt-out as this start read it (KAS only; True elsewhere). KAS
        # takes it once at ``initialize``, so a founding spawn sends this same value
        # (``spawn_kas_telemetry``) and a process always carries what its key says.
        self._kas_telemetry = kas_telemetry
        # The codex sandbox setting. Codex takes it once at spawn, so a founding spawn uses
        # this same value (``spawn_codex_external_sandbox``).
        self._codex_external_sandbox = codex_external_sandbox
        self._work_dir = work_dir
        self._agent = agent
        self._sandbox_mode = sandbox_mode
        self._extra_env = extra_env
        self._overlay = mcp_gateway_overlay
        self._socket = mcp_gateway_socket
        self._model = configured_model
        self._launch_agent = launch_agent
        self.session_key = session_key
        self.cap = cap
        self._spec_generation = spec_generation
        self._sandbox_tier = sandbox_tier
        self._forward_ssh = forward_ssh
        # The RAW era this start observed. An empty read (no reader wired, or a
        # failed read) never becomes an empty KEY field: two failed reads would
        # compare equal and join across accounts. It becomes a token unique to
        # this start, which no other key can equal, so the session founds its
        # own process. The confirm compares raw against raw.
        self._raw_era = (
            harness_era
            if harness_era is not None
            else str(getattr(provider, "pre_spawn_identity", "") or "")
        )
        self._era = self._raw_era or f"unverified-{uuid.uuid4().hex}"
        self._identity_reader = getattr(provider, "spawn_identity_reader", None)
        # False once placement gave up and made the key unique: nothing can join
        # it, so the spawn reads the forwarding consent fresh instead of the
        # frozen one.
        self.joinable = True
        self.lease: str | None = None
        self.joined = False
        self.leases_on_runtime = 0
        self.key = self._build_key()

    def _build_key(self) -> ChatRuntimeKey:
        """This session's key from the state as it stands NOW."""
        p = self._provider
        return ChatRuntimeKey.build(
            work_dir=self._work_dir,
            # It shares by the settings its engine is sent, not by the agent.
            agent="" if self._shares_by_surface else self._agent,
            sandbox_mode=self._sandbox_tier,
            spawn_sandbox_mode=self._sandbox_mode,
            extra_env=self._extra_env,
            acp_backend=p._client.backend,
            tool_search=p._tool_search_settings(),
            memory_mode=p.memory_mode,
            mcp_gateway_overlay=self._overlay,
            mcp_gateway_socket=self._socket,
            model=self._model,
            reasoning_effort=p._resolve_effort(),
            spawn_identity=self._era,
            spec_generation=self._spec_generation,
            forward_ssh_auth_sock=self._forward_ssh,
            launch_agent=self._launch_agent,
            harness_pin=getattr(p, "_harness_pin", "") or "",
            agent_env=self._agent_env,
            kas_telemetry=self._kas_telemetry,
            codex_external_sandbox=self._codex_external_sandbox,
            trust_scope=trust_scope_for(p._client.backend, self._principal, self._member_scope),
            tool_surface_pinned=self._tool_surface_pinned,
            sealed_paths=self._sealed_paths,
            kas_chat_flags=self._kas_chat_flags,
            mask_tree=mask_tree(_facts_of(p), self.session_key),
        )

    def _deferral_key(self) -> str:
        """:func:`_deferral_key` for this chat as its spec stands now: the value it was
        placed under while that still fits. Blocking."""
        if not self._tool_surface_pinned:
            return ""
        return _deferral_key(
            self._provider,
            self._work_dir,
            self._agent,
            self.session_key,
            (self._spec_generation,),
        )

    @property
    def _shares_by_surface(self) -> bool:
        """Whether the key's spec field holds the Tool Search settings this chat's engine is
        sent (``kas_deferral_share_fabric.deferral_surface``) in place of its spec."""
        return self._spec_generation.startswith(kas_deferral_share_fabric.SURFACE_PREFIX)

    @property
    def _keys_spec(self) -> bool:
        """Whether the key holds the agent's spec: not where a harness takes it per session,
        nor where the key holds a Tool Search list instead. Only a keyed one is read again."""
        return not self._shares_by_surface and (
            self._tool_surface_pinned
            or "spec_generation" not in per_session_fields(self._provider._client.backend)
        )

    @property
    def tree_kind(self) -> str:
        """``bot`` for a Bot's tree, ``chat`` otherwise: the placement metric's label."""
        return "bot" if self._member_scope[0] else "chat"

    def spawn_agent_env(self) -> dict[str, str]:
        """The ``agent.env`` snapshot a founding spawn launches with: the one keyed on."""
        return dict(self._agent_env)

    def spawn_kas_telemetry(self) -> bool:
        """The telemetry opt-out a founding KAS spawn sends: the one keyed on."""
        return self._kas_telemetry

    def spawn_surface(self) -> str:
        """The Tool Search settings a founding KAS spawn sends: the ones keyed on."""
        return self._spec_generation if self._shares_by_surface else ""

    def spawn_codex_external_sandbox(self) -> bool | None:
        """The codex sandbox setting a founding spawn uses: the one keyed on, else fresh."""
        return self._codex_external_sandbox if self.joinable else None

    def spawn_forward_ssh(self) -> bool | None:
        """The forwarding request a founding spawn uses: frozen on a joinable key, else fresh."""
        return self._forward_ssh if self.joinable else None

    async def _read_confirmation(self) -> tuple[str, str, str, bool, bool, bool]:
        """Re-read the six unsheddable inputs after the acquisition."""
        from kiro_crew.kiro_prerequisite import pre_spawn_identity
        from kiro_crew.sandbox import _forward_ssh_auth_sock, effective_sandbox_mode

        generation = (
            await asyncio.to_thread(agent_spec_generation, self._work_dir, self._agent)
            if self._keys_spec
            else ""
        )
        if self._self_signed_backend:
            era = (
                await asyncio.to_thread(
                    _self_signed_era, self._self_signed_backend, self._extra_env
                )
                or ""
            )
        elif self._identity_reader is not None:
            era = await pre_spawn_identity(self._identity_reader)
        else:
            era = self._raw_era
        forward = await asyncio.to_thread(_forward_ssh_auth_sock, self._sandbox_mode, ())
        tier = await asyncio.to_thread(effective_sandbox_mode, self._sandbox_mode)
        tier += await asyncio.to_thread(_coder_env_mark)
        telemetry, codex_sandbox = await asyncio.to_thread(self._read_backend_settings)
        return generation, era, tier, forward, telemetry, codex_sandbox

    async def _account_now(self) -> str:
        """The raw era as it stands now. The session layer read the account before it prepared
        this start, or before a first try that hung, so the start's own reading leaves it out."""
        if self._self_signed_backend or self._identity_reader is None:
            return self._raw_era
        from kiro_crew.kiro_prerequisite import pre_spawn_identity

        return await pre_spawn_identity(self._identity_reader)

    def _fresh_reading(self) -> _Reading | None:
        """What this start read, while it holds (:data:`_READING_HOLDS_SECS`)."""
        read = self.reading
        return read if read and time.monotonic() - read.at < _READING_HOLDS_SECS else None

    def _read_again(
        self, generation: str
    ) -> tuple[str, tuple[tuple[str, ...], tuple[bool, bool]], SessionFacts]:
        """Re-read what :meth:`_read_confirmation` leaves out: :meth:`_deferral_key`, with the
        spec's *generation* where it has no answer, :func:`_folder_inputs` and the facts.
        Blocking."""
        backend = self._provider._client.backend
        if self._tool_surface_pinned:
            # Where no list fits its spec now, the chat keys the spec instead.
            generation = (
                self._deferral_key()
                or generation
                or agent_spec_generation(self._work_dir, self._agent)
            )
        return (
            generation,
            _folder_inputs(self._work_dir, backend, self._sandbox_mode),
            fabric_session_verdict.facts_at_placement(
                self.session_key,
                remote_workspace=False,
                backend=backend,
                agent=self._agent,
                work_dir=self._work_dir,
            ),
        )

    def _read_backend_settings(self) -> tuple[bool, bool]:
        """KAS's telemetry and codex's sandbox setting, in one worker call. Blocking."""
        backend = self._provider._client.backend
        return (
            _kas_telemetry_for(backend, self._work_dir, self._agent_env, self._extra_env),
            _codex_external_sandbox_for(backend),
        )

    async def place(
        self,
        spawn: Callable[[], Awaitable[AcpRuntime]],
        recorded_scratch: Path | None = None,
    ) -> AcpRuntime:
        """Take a lease on a compatible runtime (or found one), then confirm the placement.

        *recorded_scratch* is the directory a resumed chat was recorded in. It is
        held for the sweep's grace window before the acquisition
        (:func:`~kiro_crew.agent_scratch.shared_scratch_window`, as a spawn holds
        a tree it mounts), and a join that does not mount it adopts it at once
        (:meth:`_keep_unmounted_scratch`).
        """
        turn_timing.lap_start("place")
        if recorded_scratch is not None:
            from kiro_crew import agent_scratch

            await asyncio.to_thread(agent_scratch.shared_scratch_window, recorded_scratch)
            turn_timing.lap("place", "to_thread_shared_scratch_window")
        runtime = await self._place(spawn)
        turn_timing.lap("place", "_place")
        try:
            await self._open_mounted_scratch(recorded_scratch, runtime)
            turn_timing.lap("place", "_open_mounted_scratch")
            return await self._keep_unmounted_scratch(recorded_scratch, runtime, spawn)
        except BaseException:
            # The lease is already held (``_accept``) and the caller's release
            # path is not reached from here, so a failure or cancellation in the
            # owner update releases it, through any cancellation, before it
            # propagates -- as ``_admit_joiner`` does.
            lease, self.lease = self.lease, None
            if lease is not None:
                await _kill_stranded(
                    await _settle_release(lease),
                    "chat runtime sharing: scratch retention cancelled",
                )
                turn_timing.lap("place", "_kill_stranded")
            raise

    async def _place(self, spawn: Callable[[], Awaitable[AcpRuntime]]) -> AcpRuntime:
        """Take a lease on a compatible runtime (or found one), then confirm the placement.

        A join right after the reading its key was built from needs no second one, but for the
        account. An engine's launch, and whatever else held the start (its own preparation, a
        place, another start's launch, the look at the histories), leave time for a setting or
        an agent's file to change, so the inputs are read again then.
        """
        from kiro_crew.mate_worker import MATE_WORKER_AGENT

        if runtime_recovery_fabric.starts_alone(self.session_key):
            return await self._place_alone(
                spawn, "two shared processes in a row ended under this session's turns"
            )
        spawn_shared = _in_instance_slice(self._closed_below_the_floor(spawn))
        table = cast(FabricRuntimeOwnership, runtime_ownership.table())
        reading = self._fresh_reading()
        skills = await self._leave_replaced_skills(table, reading and reading.skills)
        for _ in range(_PLACEMENT_ATTEMPTS):
            if (
                self._tool_surface_pinned
                and not self._shares_by_surface
                and self._agent == MATE_WORKER_AGENT
            ):
                # The Bot's own file, merged in per session, decides this worker's tool
                # surface, and this key observes neither it nor the list it leads to.
                return await self._place_alone(
                    spawn, "the Bot's own file decides this worker's tools"
                )
            with engine_start_load_fabric.arriving(*self._servers):
                placed = await table.acquire(
                    self.key,
                    self.session_key,
                    spawn_shared,
                    cap=self.cap,
                    clock=self._clock,
                    loads=self._resumes(),
                )
            turn_timing.lap("place", "acquire")
            try:
                era = ""
                if placed.joined and self._fresh_reading():
                    era = await self._account_now()
                    turn_timing.lap("place", "_account_now")
                if era and (reading := self._fresh_reading()):  # the account's store may be slow
                    facts, native = reading.facts, False
                    generation, tier = self._spec_generation, self._sandbox_tier
                    forward, telemetry = self._forward_ssh, self._kas_telemetry
                    codex_sandbox = self._codex_external_sandbox
                    seal, chat_flags = self._sealed_paths, self._kas_chat_flags
                else:
                    (
                        generation,
                        era,
                        tier,
                        forward,
                        telemetry,
                        codex_sandbox,
                    ) = await self._read_confirmation()
                    turn_timing.lap("place", "_read_confirmation")
                    # A KAS key carries no spec, so the spec-decided admission (native
                    # subagents, tool surface) is read again here, inside the same
                    # release guard.
                    native = not self._keys_spec and await self._spec_needs_own_process_now()
                    turn_timing.lap("place", "_spec_needs_own_process_now")
                    generation, (seal, chat_flags), facts = await asyncio.to_thread(
                        self._read_again, generation
                    )
                    turn_timing.lap("place", "_read_again")
                # Read last. It is a file, and so a worker's, in a Coder workspace alone.
                coder_moved = (
                    await asyncio.to_thread(coder_env_outdated, placed.runtime)
                    if coder_agent_env_present()
                    else coder_env_outdated(placed.runtime, False)
                )
            except BaseException:
                await _kill_stranded(
                    await _settle_release(placed.lease),
                    "chat runtime sharing: placement cancelled before confirm",
                )
                turn_timing.lap("place", "_kill_stranded")
                raise
            # An empty re-read is not evidence the account held: it fails closed
            # to a retry, where the empty era becomes a unique token. A key whose
            # pre-read era was already empty carries such a token and could
            # never have joined, so it is not re-compared.
            era_holds = (not self._raw_era) or (bool(era) and era == self._raw_era)
            generation_holds = (
                self._spec_generation.startswith(_UNIQUE_GENERATION_PREFIXES)
                or generation == self._spec_generation
            )
            # Read last: a close answered during the reads leaves nothing to go back to.
            resident = table.resident_engines(self.session_key)
            # A fact that now refuses a shared process, as the admission would have.
            refusal = fabric_session_verdict.join_refusal(facts)
            # Back on the engine that may still hold its session: no other can serve it.
            back = refusal == SESSION_ENGINE_NATIVE and any(
                placed.runtime is engine for engine in resident
            )
            if back:
                refusal = ""
                # Held back there, so for its sub-agents the engine starts none.
                facts = dataclasses.replace(facts, engine_native=Tri.NO)
            # Masks that appeared or went are another key; the tree itself does not move.
            masks_hold = facts.masks is Tri.UNKNOWN or bool(self.key.mask_tree) is (
                facts.masks is Tri.YES
            )
            _keep_facts(self._provider, facts)
            folder_holds = seal == self._sealed_paths and chat_flags == self._kas_chat_flags
            if (
                generation_holds
                and masks_hold
                and folder_holds
                and era_holds
                and tier == self._sandbox_tier
                and forward == self._forward_ssh
                and telemetry == self._kas_telemetry
                and codex_sandbox == self._codex_external_sandbox
                and not coder_moved
            ):
                if native or refusal:
                    # The spec changed after the admission read in a way that
                    # fixes the process (native subagents, tool surface), or a fact
                    # read now refuses a shared one (masks unreadable, hard mode
                    # turned on, an engine that starts MCP servers itself), so this
                    # session takes a process nothing else can join.
                    why = "spec changed" if native else refusal
                    await _kill_stranded(
                        await _settle_release(placed.lease),
                        f"chat runtime sharing: {why} during placement",
                    )
                    turn_timing.lap("place", "_kill_stranded")
                    return await self._place_alone(spawn, f"{why} during placement")
                if placed.joined:
                    await self._admit_joiner(placed)
                    turn_timing.lap("place", "_admit_joiner")
                if self._provider._client.backend == ACP_BACKEND_KAS:
                    engine_native_leave.hold_back(placed.runtime, self.session_key, back)
                table.note_skill_folders(placed.lease, skills)
                return self._accept(placed)
            logger.info(
                "chat runtime sharing: a keyed input moved during placement "
                "(spec=%s era=%s tier=%s forward=%s telemetry=%s codex_sandbox=%s "
                "coder_env=%s masks=%s folder=%s); retrying on the fresh key",
                not generation_holds,
                not era_holds,
                tier != self._sandbox_tier,
                forward != self._forward_ssh,
                telemetry != self._kas_telemetry,
                codex_sandbox != self._codex_external_sandbox,
                coder_moved,
                not masks_hold,
                not folder_holds,
            )
            await _kill_stranded(
                await _settle_release(placed.lease),
                "chat runtime sharing: placement moved before confirm",
            )
            turn_timing.lap("place", "_kill_stranded")
            self.reading = None
            self._spec_generation = generation
            self._raw_era = era
            self._era = era or f"unverified-{uuid.uuid4().hex}"
            self._sandbox_tier = tier
            self._forward_ssh = forward
            self._kas_telemetry = telemetry
            self._codex_external_sandbox = codex_sandbox
            self._sealed_paths = seal
            self._kas_chat_flags = chat_flags
            self.key = self._build_key()
        return await self._place_alone(
            spawn, f"keyed inputs kept moving across {_PLACEMENT_ATTEMPTS} placements"
        )

    async def _leave_replaced_skills(
        self, table: FabricRuntimeOwnership, now: _SkillFoldersSeen | None = None
    ) -> _SkillFoldersSeen:
        """Close the engines whose skill folders were replaced since they read them, and
        return the folders this chat sees (*now*, read here when ``None``)."""
        if now is None:
            now = await asyncio.to_thread(
                _skill_folders_seen, self._work_dir, self._provider._client.backend
            )
            turn_timing.lap("place", "read_skill_folders")
        if now:
            if closed := table.close_where_skills_were_replaced(now):
                logger.info(
                    "chat-runtime-sharing skill folder replaced: %d engines take no more chats",
                    closed,
                )
        return now

    def _resumes(self) -> str:
        """The native session this start loads, as the start reads it; empty for a new one."""
        if getattr(self._provider, "memory_mode", "") != "persistent":
            return ""
        sid = getattr(self._provider._client, "_resume_session_id", "")
        return sid if isinstance(sid, str) else ""

    def _closed_below_the_floor(
        self, spawn: Callable[[], Awaitable[AcpRuntime]]
    ) -> Callable[[], Awaitable[AcpRuntime]]:
        """*spawn*, with an engine below its harness's recorded floor closed to joins.

        The release is in the handshake, so it is read once the process answered and
        before the table publishes it: this session keeps the engine and nobody joins it.
        The next starts are refused before they spawn (``below_floor_reason``).
        """

        async def found() -> AcpRuntime:
            with kas_deferral_share_fabric.founding(self.spawn_surface()):
                runtime = await spawn()
            backend = self._provider._client.backend
            version = chat_runtime_sharing_fabric.chat_sharing_version_of(runtime)
            refusal = chat_runtime_sharing_fabric.version_refusal(backend, version)
            if refusal:
                runtime.chat_joinable = False
                logger.warning(
                    "chat-runtime-sharing ineligible reason=%s backend=%s version=%s session=%s",
                    refusal,
                    backend,
                    sanitize_sink_text(version, 40) or "unknown",
                    self.session_key,
                )
                record_refused(refusal, backend=backend)
            if self._shares_by_surface:
                other = kas_deferral_share_fabric.surface_of(runtime) != self._spec_generation
            else:
                other = getattr(runtime, "defers_mcp_tools", False) is True
            if other:
                # The spec moved between the key and the handshake, to deferring or from
                # it: the key does not say what this engine describes up front.
                runtime.chat_joinable = False
            return runtime

        return found

    async def _spec_needs_own_process_now(self) -> bool:
        """Re-read the spec-decided admission after the acquisition (fails closed).

        True when the spec's native subagents now keep the chat off a shared process
        (the same rule as the admission, :func:`_refuses_native_subagents`, so a KAS
        engine that routes their frames lets them share here too), or the spec now
        fixes the process's tool surface (``agent_pins_tool_surface``) though the key
        was built without. A key that holds what its engine is sent is read again by
        :meth:`_deferral_key`.
        """
        provider, work_dir, agent = self._provider, self._work_dir, self._agent
        backend = provider._client.backend
        reads_surface = keys_tool_surface(backend) and not self._tool_surface_pinned

        def read() -> bool:
            return _refuses_native_subagents(provider, work_dir, agent, backend) or (
                reads_surface
                and agent_pins_tool_surface(
                    work_dir, agent, provider._tool_search_settings(), session_key=self.session_key
                )
            )

        try:
            return await asyncio.to_thread(read)
        except Exception:  # noqa: BLE001 - unreadable admission keeps its own process
            return True

    async def _place_alone(
        self, spawn: Callable[[], Awaitable[AcpRuntime]], why: str
    ) -> AcpRuntime:
        """Found this session a process under a key nothing can match.

        One session's own, so it starts in the slice the start runs in, as on main.
        """
        # A unique spec generation and principal: a KAS key leaves the spec
        # generation out, so only a unique scope makes that key unmatchable.
        self._spec_generation = f"unsettled-{uuid.uuid4().hex}"
        self._principal = self._spec_generation
        self.joinable = False
        self.key = self._build_key()
        logger.warning("chat runtime sharing: %s; this session takes its own process", why)
        placed = await cast(FabricRuntimeOwnership, runtime_ownership.table()).acquire(
            self.key, self.session_key, spawn, cap=self.cap, clock=self._clock
        )
        runtime = placed.runtime  # closed, so it is never kept as a spare nobody can join
        runtime_ownership.table().close_runtimes_to_joins(lambda other: other is runtime)
        return self._accept(placed)

    def _accept(self, placed: Acquisition) -> AcpRuntime:
        self.lease = placed.lease
        self.joined = placed.joined
        self.leases_on_runtime = placed.leases_on_runtime
        runtime = cast("AcpRuntime", placed.runtime)
        if self._provider._client.backend == ACP_BACKEND_CODEX:
            # codex starts an MCP fleet per session that ``session/close`` leaves
            # running (``acp/harness/codex.py``), so a shared codex process stops
            # taking chats once one leaves and dies with its last chat: at most
            # cap-1 departed fleets, never one per chat turnover.
            runtime.chat_closes_on_departure = True
        # One line per placement at WARNING, beside the refusal line: an operator
        # counting processes needs both. The key is not logged (paths, env).
        logger.warning(
            "chat-runtime-sharing %s runtime=%s tenants=%d session=%s",
            "joined" if placed.joined else "spawned",
            runtime.pid,
            placed.leases_on_runtime,
            self.session_key,
        )
        record_placed(
            joined=placed.joined,
            tenants=placed.leases_on_runtime,
            tree=self.tree_kind,
            backend=self._provider._client.backend,
        )
        if not placed.joined:
            _log_why_not_joined(self.key, self.session_key, runtime)
        return runtime

    async def abandon(
        self, runtime: AcpRuntime, session_id: str | None, failure: BaseException | None = None
    ) -> None:
        """Undo a start that failed after placement, without ending co-tenants.

        The session (when one was created) is evicted from the process, keeping
        its record, and the lease released; the runtime is killed only when this
        start held its last lease. Runs to completion through any cancellation: a
        cancellation landing in the eviction still returns the lease (the release
        is in a ``finally``) and is re-raised after it, so the process never leaks.
        A joiner whose MCP init *failure* means the engine went bad closes it to
        joins first (:func:`_close_poisoned`). A *failure* on a process that is dead
        is marked :data:`SHARED_ENGINE_DIED`: the claim starts again on another one. So is
        a chat's, by main's own mark, when the engine never read the organization's
        settings: the engine is closed here, so the next start is on another.
        """
        _close_poisoned(runtime, self.joined, failure)
        if isinstance(failure, KasGovernanceOffError):
            failure.new_start_reads_again = True
        if failure is not None and not runtime.is_alive():
            setattr(failure, SHARED_ENGINE_DIED, True)
        gone = not session_id
        try:
            if session_id:
                try:
                    if getattr(runtime, "acp_backend", None) == ACP_BACKEND_KAS:
                        gone = await runtime.evict_session(session_id) is not False
                    else:
                        from kiro_crew.acp.session_provider_shared import teardown_confirmed

                        # It returns answered or not, so the runtime is asked which.
                        await runtime.terminate_session(session_id)
                        gone = teardown_confirmed(runtime, session_id, killed=False)
                except Exception:
                    logger.debug(
                        "chat runtime sharing: failed-start eviction failed", exc_info=True
                    )
        finally:
            if not gone and session_id:
                # The engine may still hold the session: this chat's next start goes back.
                from kiro_crew.acp.session_provider_shared import close_after_unconfirmed_close

                close_after_unconfirmed_close(runtime, self.session_key, session_id)
            lease, self.lease = self.lease, None
            if lease is not None:
                await _kill_stranded(
                    await _settle_release(lease), "failed session setup cleanup (last holder)"
                )

    async def _admit_joiner(self, placed: Acquisition) -> None:
        """Run the fork-governance admission a founder ran inside ``spawn()``.

        A joiner lands on a live runtime without spawning, so it never passed
        that gate. A fork whose refresh failed leaves the spec bytes (and so the
        key) unchanged, which is exactly when a joiner matches. Refused or
        cancelled, the joiner's lease is released before the error propagates.
        """
        from kiro_crew.agent import ForkGovernanceUnresolved, require_fork_governance

        try:
            await asyncio.to_thread(require_fork_governance, self._agent, self._work_dir)
        except ForkGovernanceUnresolved as exc:
            await _kill_stranded(
                await _settle_release(placed.lease), "chat runtime sharing: join refused"
            )
            raise AcpRuntimeError(str(exc)) from exc
        except BaseException:
            await _kill_stranded(
                await _settle_release(placed.lease), "chat runtime sharing: join cancelled"
            )
            raise

    async def _open_mounted_scratch(self, recorded: Path | None, runtime: AcpRuntime) -> None:
        """A joiner whose recorded directory is the process's own: with no folder of its
        own there, its files are in it, so it stays on it."""
        live = getattr(runtime, "work_scratch_dir", None)
        if self.joined and isinstance(recorded, Path) and recorded == live:
            from kiro_crew.session_scratch_fabric import open_folder

            backend = self._provider._client.backend
            await asyncio.to_thread(open_folder, self.session_key, live, backend, recorded=True)

    async def _keep_unmounted_scratch(
        self,
        recorded: Path | None,
        runtime: AcpRuntime,
        spawn: Callable[[], Awaitable[AcpRuntime]],
    ) -> AcpRuntime:
        """Keep a joiner's recorded scratch directory alive as long as the tree's process.

        A JOINER runs in the process's own directory, so the one it recorded
        before (a resumed chat's old tree) is not mounted and its record
        moves to the process's directory. Left alone, that old directory's
        owner is a process that has exited, and the sweep reclaims it an hour
        later. The shared process is added as its owner instead
        (:func:`~kiro_crew.agent_scratch.adopt_owner`), so it lives exactly as
        long as the tree's process and is then swept by the ordinary rules.

        Runs right after the placement, before any session setup, so the hold
        :meth:`place` took on the directory covers the gap. The join stands only
        once the marker is read back naming the shared process. Any other answer
        -- no marker to join (``"recorded"`` on an unowned tree), a write that
        failed (``"unwritable"``, ``"stale"``), a planted link (``"refused"``) or
        a marker this module did not write (``"garbled"``) -- gives up the join,
        and this session founds its own process, which mounts its directory.
        """
        live = getattr(runtime, "work_scratch_dir", None)
        pid = runtime.pid
        if not self.joined or not isinstance(recorded, Path) or not isinstance(live, Path):
            return runtime
        if pid is None or recorded == live or not await asyncio.to_thread(recorded.is_dir):
            return runtime
        from kiro_crew import agent_scratch

        outcome = await asyncio.to_thread(agent_scratch.adopt_owner, recorded, pid)
        if outcome != "recorded" or not await asyncio.to_thread(_names_owner, recorded, pid):
            lease, self.lease = self.lease, None
            if lease is not None:
                await _kill_stranded(
                    await _settle_release(lease),
                    "chat runtime sharing: recorded scratch could not be kept",
                )
            return await self._place_alone(
                spawn,
                f"session {self.session_key} could not keep its scratch directory "
                f"{recorded.name!r} on a shared runtime (owner update: {outcome})",
            )
        logger.warning(
            "chat runtime sharing: session %s joined runtime=%s; its earlier scratch "
            "directory %r is not mounted and stays on disk while that runtime runs "
            "(owner update: %s)",
            self.session_key,
            runtime.pid,
            recorded.name,
            outcome,
        )
        return runtime

    async def replace_dead(
        self,
        spawn: Callable[[], Awaitable[AcpRuntime]],
        recorded_scratch: Path | None = None,
    ) -> AcpRuntime:
        """Place again after the runtime died during a resume.

        The lease on the corpse is released first, so the table forgets the dead
        entry, and the key is rebuilt. Through the same confirmed placement as the
        cold start.
        """
        if self.lease is not None:
            lease, self.lease = self.lease, None
            await _settle_release(lease)
        self.key = self._build_key()
        return await self.place(spawn, recorded_scratch)


#: Refusals that say only that the start's harness does not share. Sharing is on
#: by default, so every chat on such a harness meets one: INFO.
_HARNESS_REFUSALS = frozenset({"backend_not_chat_shareable", "harness_switched_off"})


#: Prefix of the error a session start raises when a server's MCP init failed
#: (``session_handle_mcp.wait_mcp_ready``).
_MCP_INIT_FAILED = "KAS managed MCP initialization failed: "


#: How long a server failing on a fresh engine marks a later failure as the same.
_FRESH_FAILURE_WINDOW_SECS = 600.0


#: Server name -> monotonic time it last failed MCP init on an engine this start
#: founded, for :data:`_FRESH_FAILURE_WINDOW_SECS` after it.
_FRESH_MCP_FAILURES: dict[str, float] = {}


def _failed_mcp_server(failure: BaseException | None) -> str:
    """The server named by an MCP init failure, or ``""`` for any other error."""
    text = str(failure or "")
    if not text.startswith(_MCP_INIT_FAILED):
        return ""
    return text[len(_MCP_INIT_FAILED) :].split(":", 1)[0].strip()


def _close_poisoned(runtime: object, joined: bool, failure: BaseException | None) -> None:
    """Close *runtime* to joins when a join failed MCP init there and a fresh engine did not.

    One failed MCP init left a shared engine failing every later join (1000-worker
    run: 213 and 192) while placement kept joining it, so a joiner's failure closes
    it: it drains, and new starts found a fresh engine. A failure on an engine this
    start founded is recorded instead, and while the same server failed on a fresh
    engine within :data:`_FRESH_FAILURE_WINDOW_SECS` a joiner's failure is that
    same fault (a broken MCP config): the error goes to the chat, and the engine
    stays open so each next chat does not found another that fails. A session start
    that timed out closes it too, joiner or founder and with no memo: an engine that
    did not answer one (stopped, wedged) took the same session back on its resume.
    So does an engine that could not read the organization's settings: every session
    that starts there before the engine's own next read has no tools and fails too.
    Never raises.
    """
    server = _failed_mcp_server(failure)
    timed_out = isinstance(failure, AcpRequestTimeout) and failure.session_start_failed
    unread = isinstance(failure, KasGovernanceOffError)
    if not server and not timed_out and not unread:
        return
    now = time.monotonic()
    if server and not joined:
        for old, at in list(_FRESH_MCP_FAILURES.items()):
            if now - at > _FRESH_FAILURE_WINDOW_SECS:
                del _FRESH_MCP_FAILURES[old]
        _FRESH_MCP_FAILURES[server] = now
        return
    if (
        server
        and now - _FRESH_MCP_FAILURES.get(server, float("-inf")) <= _FRESH_FAILURE_WINDOW_SECS
    ):
        logger.warning(
            "chat runtime sharing: %s fails MCP init on fresh engines too; "
            "keeping the engine open to joins",
            sanitize_sink_text(server, 120),
        )
        return
    pid = getattr(runtime, "pid", None)
    try:
        if isinstance(pid, int) and runtime_ownership.table().close_to_joins(pid):
            from kiro_crew.metrics.chat_runtime_share import record_reclaimed

            if server:
                reason, words = "mcp_init", f"{sanitize_sink_text(server, 120)} failed MCP init"
            elif unread:
                reason, words = "settings_unread", "it could not read the organization's settings"
            else:
                reason, words = "start_timeout", "a start timed out"
            record_reclaimed(reason)
            logger.warning("chat runtime sharing: closed PID %s to joins after %s", pid, words)
    except Exception:  # noqa: BLE001 - a failed close never masks the start's error
        logger.debug("chat runtime sharing: close to joins failed", exc_info=True)


def _log_why_not_joined(key: ChatRuntimeKey, session_key: str, runtime: object) -> None:
    """One INFO line naming which key fields keep a founded start off each live process.

    Only field names and whether each side is empty: a key holds paths, env and
    an account era, none of which belong in a log. A candidate is a live process
    of the same trust scope; with none, the line says so.
    """
    try:
        names = [f.name for f in dataclasses.fields(key)]
        candidates = [
            other
            for other in runtime_ownership.table().live_keys(exclude=runtime)
            if isinstance(other, ChatRuntimeKey) and other.trust_scope == key.trust_scope
        ]
        if not candidates:
            logger.info(
                "chat-runtime-sharing founded: no live process in this trust scope session=%s",
                session_key,
            )
            return
        for i, other in enumerate(candidates):
            diffs = [
                f"{n}(ours={'empty' if not getattr(key, n) else 'set'},"
                f"theirs={'empty' if not getattr(other, n) else 'set'})"
                for n in names
                if getattr(key, n) != getattr(other, n)
            ]
            logger.info(
                "chat-runtime-sharing founded: differs from candidate %d in %s session=%s",
                i,
                ", ".join(diffs) or "nothing (full or closed)",
                session_key,
            )
    except Exception:  # noqa: BLE001 - a diagnostic never fails a placement
        logger.debug("chat-runtime-sharing: key diff log failed", exc_info=True)


def _deferral_key(
    provider: AcpProvider,
    work_dir: str | Path,
    agent: str,
    session_key: str,
    live: tuple[str, ...],
) -> str:
    """What a KAS chat keys in place of its agent and spec: the Tool Search settings its
    engine is sent, one of *live* when that fits. ``""`` for a chat that must key its own,
    and off KAS. Blocking."""
    if provider._client.backend == ACP_BACKEND_KAS:
        return kas_deferral_share_fabric.deferral_surface(
            provider._tool_search_settings(), agent, work_dir, session_key, live
        )
    return ""


def _live_surfaces() -> tuple[str, ...]:
    """The Tool Search settings of the running engines that take a start now. One whose chats
    still connect many MCP servers is passed over (``engine_start_load_fabric``): the start
    goes to another list's engine that fits, or the table founds one of its own."""
    table = cast(FabricRuntimeOwnership, runtime_ownership.table())
    return tuple(
        {
            key.spec_generation
            for key in table.keys_with_room()
            if isinstance(key, ChatRuntimeKey)
            and key.spec_generation.startswith(kas_deferral_share_fabric.SURFACE_PREFIX)
        }
    )


def _skill_folders_seen(work_dir: str | Path, backend: str) -> _SkillFoldersSeen:
    """The skill folders a chat in *work_dir* sees now. Empty off KAS: no other engine keeps
    one skill list for all its sessions. Blocking."""
    if backend == ACP_BACKEND_KAS:
        return engine_skill_folders_fabric.read_skill_folders(work_dir)
    return {}


def _folder_inputs(
    work_dir: str | Path, backend: str, sandbox_mode: str
) -> tuple[tuple[str, ...], tuple[bool, bool]]:
    """What the home and *work_dir* decide for *backend*'s process as they stand now.

    The paths its spawn hides or seals because they exist, and KAS's ``codeIntelligence``
    and ``knowledge``. Read before the acquisition and again after it. Blocking.
    """
    from kiro_crew.acp import kas_cli_settings

    kas = backend == ACP_BACKEND_KAS
    return (
        (
            *hidden_credential_paths(sandbox_mode, work_dir),
            *(project_seal_of(work_dir) if "work_dir" in per_session_fields(backend) else ()),
        ),
        (
            not kas or kas_cli_settings.kiro_cli_code_intelligence_enabled(work_dir),
            not kas or kas_cli_settings.kiro_cli_knowledge_enabled(work_dir),
        ),
    )


def _keep_facts(provider: AcpProvider, facts: SessionFacts | None) -> None:
    """Keep *facts* on *provider* for this placement; the next one reads them again."""
    setattr(provider, "_session_facts", facts)


def _facts_of(provider: AcpProvider) -> SessionFacts | None:
    facts = getattr(provider, "_session_facts", None)
    return facts if isinstance(facts, SessionFacts) else None


def mask_tree(facts: SessionFacts | None, session_key: str) -> str:
    """The session tree a process with *facts*' masks serves, ``""`` when it has none.

    The masks are the process's (``platform.interfaces.SpawnIdentity``: one process, one
    session tree), so a masked session shares only inside its own tree, as on main. Reads
    the gateway's live slots: call it on the event loop.
    """
    if facts is None or facts.masks is not Tri.YES:
        return ""
    return share_tree_root_of(session_key)


def prejoined_placement(held: Any) -> Any:
    """*held* when it is a placement the start's arm choice resolved here, else ``None``."""
    return held if isinstance(held, ChatSharePlacement) else None


def mark_started(share: Any, handle: Any = None) -> None:
    """The session of *share* is up: its shared process may take the next start, once the
    MCP servers *handle*'s session still connects leave room (``engine_start_load_fabric``)."""
    report = getattr(handle, "_mcp_report", None)
    table = cast(FabricRuntimeOwnership, runtime_ownership.table())
    table.mark_started(
        share.lease,
        report if isinstance(report, McpSessionReport) else None,
        connected_from_files(handle),
    )


def carry_refusal(provider: AcpProvider, runtime: AcpRuntime) -> None:
    """Hand *runtime*, a start's own process, the refusal that kept it from sharing, so
    its launch is judged by main's limits (``acp.launch_fabric``, ``limits_off.arriving``)."""
    setattr(runtime, "_join_refusal", getattr(provider, "_join_refusal", ""))


#: How many engines may end one after another under one chat's load before it starts
#: fresh with its history as text.
LOAD_ENGINES = 3


async def next_engine(
    provider: AcpProvider,
    share: Any,
    runtime: AcpRuntime,
    spawn: Callable[[], Awaitable[AcpRuntime]],
) -> AcpRuntime:
    """The engine for a chat whose load did not finish because *runtime* ended under it.

    Engines can stop answering together, and a chat that leaves the first is placed on
    the next before that one is found stuck. The chat's record is whole, so it is loaded
    again there: a fresh session is told the conversation without its tool calls, and the
    model then runs again what it had already started.
    """
    try:
        await runtime.kill(expected=True, reason="reap before the chat loads elsewhere")
    except Exception:  # noqa: BLE001 - it is dead; the next engine does not depend on it
        logger.debug("reap of the ended runtime failed", exc_info=True)
    provider._shared_scratch = provider._shared_scratch or runtime.work_scratch_dir
    return await share.replace_dead(spawn, provider._shared_scratch)


async def abandon_start(
    share: Any, runtime: AcpRuntime, handle: Any, failure: BaseException
) -> None:
    """Undo *share*'s failed start on *runtime*, after main's line for *failure* in the
    words of a runtime that is left, and tell the placement what failed
    (:meth:`ChatSharePlacement.abandon`)."""
    from kiro_crew.providers import acp_runtime_start as start

    if isinstance(failure, Exception):
        start.logger.warning(
            "Kiro session setup failed on runtime PID %s (%s: %s); leaving the shared runtime",
            runtime.pid,
            type(failure).__name__,
            sanitize_sink_text(str(failure), start._SETUP_FAILURE_LOG_CAP),
        )
    await share.abandon(runtime, getattr(handle, "session_id", None), failure)


async def resolve_chat_share(
    provider: AcpProvider,
    *,
    work_dir: str | Path,
    agent: str,
    sandbox_mode: str,
    extra_env: dict[str, str],
    mcp_gateway_overlay: Any,
    mcp_gateway_socket: Any,
    configured_model: str,
    launch_agent: str,
    remote_workspace: bool,
) -> ChatSharePlacement | None:
    """This start's placement, or ``None`` to spawn its own process as before.

    A refusal is also kept on *provider* for its launch (:func:`carry_refusal`).
    ``None`` for every start the eligibility rules refuse, logged naming the rule. What the
    rules that need a read ask for, and what the placement does (spec generation, sandbox
    tier, forwarding consent), is read in one hop off the event loop, as far as the first
    rule that refuses.
    """
    setattr(provider, "_join_refusal", "")
    _keep_facts(provider, None)
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = live.snapshot()
        if cfg is None:
            cfg = await asyncio.to_thread(KiroCrewConfig.load)
        backend = provider._client.backend
        harness_enabled = chat_runtime_sharing_harness_enabled(cfg, backend)
        configured_cap = int(
            getattr(cfg.agent, "chat_runtime_sharing_max_sessions", CHAT_RUNTIME_CAP)
        )
    except Exception:
        # An unreadable config leaves sharing OFF: absence must not enable a
        # feature nobody turned on.
        logger.debug("chat runtime sharing: config unreadable", exc_info=True)
        return None
    session_key = provider._owning_session_key()
    # The rules that need no reads first, with the read-backed inputs at their
    # permissive values: a start they refuse (a backend that never shares, a
    # remote, incognito or workspace-bound session) walks no tree and reads no
    # member record. Each read-backed rule only adds refusals, so this pass refuses
    # nothing the full one below would admit.
    refusal = chat_sharing_ineligible_reason(
        session_key=session_key,
        memory_mode=provider.memory_mode,
        sharing_enabled=True,
        backend=backend,
        member_context=provider.member_context,
        remote_workspace=remote_workspace,
        kas_engine_ready=True,
        member_scope_known=True,
        harness_enabled=harness_enabled,
    )
    if refusal:
        logger.log(
            logging.INFO if refusal in _HARNESS_REFUSALS else logging.WARNING,
            "chat-runtime-sharing ineligible reason=%s backend=%s session=%s",
            refusal,
            backend,
            session_key,
        )
        record_refused(refusal, backend=backend)
        setattr(provider, "_join_refusal", refusal)
        return None
    principal = share_principal_of(session_key)
    from kiro_crew.acp.agent_env import agent_env_overlay
    from kiro_crew.sandbox import _forward_ssh_auth_sock, effective_sandbox_mode

    pin = getattr(provider, "_harness_pin", "") or ""
    asks_engine = backend == ACP_BACKEND_KAS and harness_enabled
    table = cast(FabricRuntimeOwnership, runtime_ownership.table())
    # An engine that may still hold this session is the only one that can serve it, so an
    # agent that now has the engine start MCP servers goes back there, those held back.
    resident = bool(table.resident_engines(session_key))
    per_session = per_session_fields(backend)
    live_surfaces = _live_surfaces()

    def _read_admission() -> tuple[str, bool, tuple[str, str]]:
        """The code of the first rule that refuses, with what the rules read. The facts of
        the session have rules of their own (``join_refusal``)."""
        kas_ready = asks_engine and kas_chat_sharing_ready(pin)
        # The member record: a Bot session whose record is unreadable is refused, and
        # off KAS the Bot and store split the key (``trust_scope_for``).
        member_scope = member_scope_of(session_key)
        refusal = chat_sharing_ineligible_reason(
            session_key=session_key,
            memory_mode=provider.memory_mode,
            sharing_enabled=True,
            backend=backend,
            member_context=provider.member_context,
            remote_workspace=remote_workspace,
            kas_engine_ready=kas_ready,
            member_scope_known=bool(member_scope[0]),
            harness_enabled=harness_enabled,
        )
        if not refusal and _seeds_auto_permission_mode(provider, backend):
            refusal = "auto_permission_mode"
        if not refusal and _refuses_native_subagents(provider, work_dir, agent, backend):
            refusal = "native_subagents"
        return refusal, kas_ready, member_scope

    def _read_placement_inputs() -> tuple[
        str,
        str,
        bool,
        dict[str, str],
        bool,
        bool,
        str | None,
        bool,
        tuple[str, ...],
        tuple[bool, bool],
        tuple[int, frozenset[str]],
        _SkillFoldersSeen,
    ]:
        configured_env = agent_env_overlay()
        telemetry = _kas_telemetry_for(backend, work_dir, configured_env, extra_env)
        settings = provider._tool_search_settings()
        # Settings on the wire carry one list for every chat of the engine, so each keys
        # its own; with none sent, only an agent that mounts nothing needs an engine apart.
        pinned = keys_tool_surface(backend) and (
            settings is not None
            or agent_pins_tool_surface(work_dir, agent, settings, session_key=session_key)
        )
        return (
            (
                (pinned and _deferral_key(provider, work_dir, agent, session_key, live_surfaces))
                or agent_spec_generation(work_dir, agent)
                if pinned or "spec_generation" not in per_session
                else ""
            ),
            effective_sandbox_mode(sandbox_mode) + _coder_env_mark(),
            _forward_ssh_auth_sock(sandbox_mode, ()),
            configured_env,
            telemetry,
            pinned,
            _self_signed_era(backend, extra_env),
            _codex_external_sandbox_for(backend),
            *_folder_inputs(work_dir, backend, sandbox_mode),
            (
                count_declared_servers(agent, work_dir)
                if backend == ACP_BACKEND_KAS
                else (0, frozenset())
            ),
            _skill_folders_seen(work_dir, backend),
        )

    def _read_once() -> tuple[str, bool, tuple[str, str], SessionFacts | None, Any, float]:
        refusal, kas_ready, member_scope = _read_admission()
        if refusal:
            return refusal, kas_ready, member_scope, None, None, time.monotonic()
        inputs = _read_placement_inputs()
        # Last, so that what keeps a chat off a shared engine is as young as the reading's
        # age says: a change made while the rest was read is in it.
        facts = fabric_session_verdict.facts_at_placement(
            session_key,
            remote_workspace=remote_workspace,
            backend=backend,
            agent=agent,
            work_dir=work_dir,
        )
        refusal = fabric_session_verdict.join_refusal(facts)
        goes_on = not refusal or (resident and refusal == SESSION_ENGINE_NATIVE)
        return (
            refusal,
            kas_ready,
            member_scope,
            facts,
            inputs if goes_on else None,
            time.monotonic(),
        )

    refusal, kas_ready, member_scope, facts, inputs, read_at = await asyncio.to_thread(_read_once)
    if asks_engine:
        # The agent budget's lean price reads this answer (``last_kas_ready``).
        note_kas_ready(pin, kas_ready)
    _keep_facts(provider, facts)
    if inputs is None or facts is None:
        _refuse(provider, refusal, backend, session_key)
        return None
    (
        generation,
        tier,
        forward,
        configured_env,
        telemetry,
        pinned,
        harness_era,
        codex_external_sandbox,
        sealed_paths,
        chat_flags,
        servers,
        skills,
    ) = inputs
    from kiro_crew.limits_off import arriving

    with arriving(backend):  # the per-process session cap judges this chat's backend
        cap = chat_runtime_cap(sharing_enabled=True, configured=configured_cap)
    share = ChatSharePlacement(
        provider,
        work_dir=work_dir,
        agent=agent,
        sandbox_mode=sandbox_mode,
        extra_env=extra_env,
        mcp_gateway_overlay=mcp_gateway_overlay,
        mcp_gateway_socket=mcp_gateway_socket,
        configured_model=configured_model,
        launch_agent=launch_agent,
        session_key=session_key,
        cap=cap,
        spec_generation=generation,
        sandbox_tier=tier,
        forward_ssh=forward,
        agent_env=configured_env,
        kas_telemetry=telemetry,
        codex_external_sandbox=codex_external_sandbox,
        principal=principal,
        member_scope=member_scope,
        tool_surface_pinned=pinned,
        harness_era=harness_era,
        sealed_paths=sealed_paths,
        kas_chat_flags=chat_flags,
        servers=servers,
    )
    if refusal and not table.goes_back(share.key, session_key, cap):
        # That engine cannot take it (another key, full): refused as any other start.
        _refuse(provider, refusal, backend, session_key)
        return None
    share.reading = _Reading(facts, skills, read_at)
    return share


def _refuse(provider: AcpProvider, refusal: str, backend: str, session_key: str) -> None:
    logger.warning(
        "chat-runtime-sharing ineligible reason=%s backend=%s session=%s",
        refusal,
        backend,
        session_key,
    )
    record_refused(refusal, backend=backend)
    setattr(provider, "_join_refusal", refusal)


def _refuses_native_subagents(
    provider: AcpProvider, work_dir: str | Path, agent: str, backend: str
) -> bool:
    """Whether *agent*'s native sub-agents keep this chat off a shared process.

    Blocking. A KAS engine at or above ``KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE``
    names the parent's session on every sub-agent frame, so the frames route to
    this chat beside its co-tenants and the spec is not read at all. Every other
    harness, and an older or unreadable KAS engine, keeps a process per such chat.
    """
    if backend == ACP_BACKEND_KAS:
        if chat_runtime_sharing_fabric.kas_chat_sharing_ready(
            getattr(provider, "_harness_pin", "") or "", KAS_NATIVE_SUBAGENT_SHARING_MIN_ENGINE
        ):
            return False
        # Below the floor on this chat's own route, the engine's sub-agent mount
        # (``kas_engine_subagents``, read for the default route) may still be on, and
        # it is not in the spec read below: the ``kas_subagents`` preview refuses.
        from kiro_crew.acp.kas_engine_subagents import kas_subagents_preview_on
        from kiro_crew.config import live

        if kas_subagents_preview_on(live.snapshot()):
            return True
    return agent_spawns_native_subagents(work_dir, agent, backend)


__all__ = [
    "ChatSharePlacement",
    "carry_refusal",
    "prejoined_placement",
    "resolve_chat_share",
]
