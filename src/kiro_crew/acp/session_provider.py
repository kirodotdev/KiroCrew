"""AcpSessionProvider — adapts AcpSessionHandle to the LLMProvider interface.

Used by Phase 3 session sharing AND the unified kiro-path provider. When
the kiro backend is active, AcpProvider delegates to an AcpSessionProvider
(backed by AcpRuntime + AcpSessionHandle) instead of AcpClient. This gives:
- Single-reader demux: parent session + N subagents on one process
- LLMProvider interface: SubagentManager, chat_runner, etc. work unchanged
- AcpClient-compatible API: AcpProvider can call the same methods regardless
  of backend (kiro → AcpSessionProvider, CC → AcpClient)

The adapter exposes the SAME public interface as AcpClient so AcpProvider
doesn't need to branch on every method call.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing
from pathlib import Path
from typing import Any, cast

from kiro_crew.acp import kas_mcp_apps, request_limit_gate
from kiro_crew.acp import session_handle_lifecycle as _handle_lifecycle
from kiro_crew.acp import session_provider_agent_turns as _sp_agent_turns
from kiro_crew.acp import session_provider_claim as _sp_claim
from kiro_crew.acp import session_provider_context as _sp_context
from kiro_crew.acp import session_provider_keepalive as _sp_keepalive
from kiro_crew.acp import session_provider_mcp_consent as _sp_mcp_consent
from kiro_crew.acp import session_provider_mcp_reinject as _sp_mcp_reinject
from kiro_crew.acp import session_provider_native_children as _sp_children
from kiro_crew.acp import session_provider_new_conversation as _sp_new_conversation
from kiro_crew.acp import session_provider_observe as _sp_observe
from kiro_crew.acp import session_provider_permissions as _sp_permissions
from kiro_crew.acp import session_provider_shared as _sp_shared
from kiro_crew.acp import session_provider_untracked as _sp_untracked
from kiro_crew.acp import stale_compaction
from kiro_crew.acp.client import (
    AcpAuthRequired,
    AcpError,
    AcpModelUnavailable,
    AcpProcessDied,
    advertised_model_ids,
    model_is_unusable,
    registration_rate_limited_error,
    registration_throttle_line,
    resolve_pin_spelling_on,
    resolve_prompt_timeout_for_deadline,
)
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.runtime import (
    AcpRuntime,
    AcpRuntimeDead,
    AcpRuntimeError,
    AcpRuntimeStdinStalled,
    AcpSessionHandle,
)
from kiro_crew.acp.session_handle_model_selection import kas_auto_judged_ids
from kiro_crew.acp.types import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_COMPACT,
    ACP_BACKENDS_CONTEXT_RECYCLE,
)
from kiro_crew.acp.types import (
    ACP_BACKENDS_HARNESS_MANAGED_COMPACTION as ACP_BACKENDS_HARNESS_MANAGED,
)
from kiro_crew.acp.types import (
    ACP_BACKENDS_MATE_WORKER_KIT,
    ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS,
    ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT,
    ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
    ACP_BACKENDS_MEMBER_CAPABILITIES,
    ACP_BACKENDS_MEMBER_TOOL_LIMITS,
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_END_TURN,
)
from kiro_crew.agent_sdk import host_auth
from kiro_crew.agent_sdk.capabilities import SessionCapabilities, capabilities_for
from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_USER
from kiro_crew.agent_sdk.tool_gate import ADAPTER_EXPOSED_CREDENTIAL_LEAVES
from kiro_crew.constants import COMPACT_WAIT_TIMEOUT_SECS
from kiro_crew.mcp_gateway.claim import (  # noqa: F401 - session_provider_claim reads it here
    schedule_claim,
)
from kiro_crew.process_identity import record_live_children_after_turn
from kiro_crew.providers.base import CancelOutcome, LLMEvent, LLMProvider
from kiro_crew.recovery.ladder import InfraError
from kiro_crew.runtime_ownership import (
    CHAT_RUNTIME_CAP,
    RUNTIME_OWNERSHIP,
    RuntimeTeardownCommitted,
    claim_runtime_tenancy,
    release_runtime_tenancy,
)
from kiro_crew.session_token_sig import (  # noqa: F401 - session_provider_claim reads it here
    schedule_session_token_publish,
)
from kiro_crew.tracing import turn_anomalies
from kiro_crew.tracing import turns as trace_turns

logger = logging.getLogger(__name__)


def _prompts_since(turn: tuple[Any, Any]) -> int:
    """Prompts written on *turn*'s handle since the turn began, or 0 when unknown."""
    handle, before = turn
    after = getattr(handle, "prompts_written", 0)
    if isinstance(before, int) and isinstance(after, int):
        return max(0, after - before)
    return 0


def _handle_str(name: str) -> property:
    """A read-only property forwarding the handle's str field *name*, see ``AcpSessionHandle``."""

    def read(self: AcpSessionProvider) -> str:
        value = getattr(self._handle, name, "")
        return value if isinstance(value, str) else ""

    return property(read, doc=f"See ``AcpSessionHandle.{name}``.")


class AcpSessionProvider(LLMProvider):
    """LLMProvider adapter over an AcpSessionHandle on a shared runtime.

    Exposes the same API surface as AcpClient so AcpProvider can treat them
    interchangeably. For methods that only apply to the Claude backend
    (permission modes), this returns safe no-op values.

    Lifecycle:
    - For subagents: created by SubagentManager, shutdown() destroys session
      but does NOT kill the shared runtime.
    - For parent sessions (unified path): created by AcpProvider, shutdown()
      kills the runtime (entire session group dies together).
    """

    approval_withdrawable = True
    # Class defaults, so a provider built without ``__init__`` (``__new__`` in
    # tests, a copy) still counts from zero; ``stream`` sets the instance values.
    _prompts_written: int = 0
    # The open turn's handle and that handle's count when the turn began.
    _open_turn_count: tuple[Any, Any] | None = None
    #: The chat's own choices a per-session harness reads at each session start
    #: (``HarnessAdapter.prepare_session``), set by the start that built this
    #: provider. None: the host reads none.
    _harness_options: dict[str, Any] | None = None
    #: The chat's agent-turn callback (``watch_agent_turns``), re-registered on
    #: each handle that replaces this session's. None: nothing watches.
    _agent_turn_callback: Callable[[], None] | None = None
    #: Set to True by ``shutdown_shared`` when the session runs on a shared KAS
    #: engine and ``session/close`` was not confirmed by the host (timeout or
    #: refusal).  Read by ``discard_conversation(confirm_teardown=True)`` callers
    #: (bot app stop) to treat an unconfirmed KAS close as a failure.
    _kas_shutdown_unconfirmed: bool = False
    #: Saved on an unconfirmed KAS close: the runtime to retry the remote close on.
    _kas_unconfirmed_runtime: Any = None
    #: Saved on an unconfirmed KAS close: the session_id to retry the remote close for.
    _kas_unconfirmed_session_id: str | None = None
    #: The chat's consent hook (``set_mcp_consent_hook``), installed again on the
    #: runtime after an MCP re-injection reload. None: no chat follows.
    _mcp_consent_hook: Callable[[dict[str, str]], bool] | None = None

    # Applying a dashboard MCP config change to this live session by re-sending
    # its projection: ``kiro_crew.acp.session_provider_mcp_reinject``.
    mark_mcp_config_changed = _sp_mcp_reinject.mark_mcp_config_changed
    apply_pending_mcp_reinjection = _sp_mcp_reinject.apply_pending_mcp_reinjection

    @property
    def mcp_config_wire_reinject(self) -> bool:
        """Whether this LIVE session takes a re-sent MCP projection (H6 opt-in)."""
        return _sp_mcp_reinject.mcp_config_wire_reinject(self)

    def __init__(
        self,
        handle: AcpSessionHandle,
        runtime: AcpRuntime,
        *,
        owns_runtime: bool = False,
        runtime_lease: str | None = None,
        shared_runtime: bool = False,
        session_key: str = "",
        channel_id: str | None = None,
        agent: str = "",
        crew_agent: str | None = None,
        member_context: bool | None = None,
        kas_memory_mode: str = "",
    ) -> None:
        self._handle = handle
        self._runtime = runtime
        # The agent, crew identity and member projection THIS session was created
        # with. On a shared chat runtime the process's own (``runtime._agent`` and
        # its siblings) are the founder's, so a fresh conversation, the loaded
        # template and the session-info agent read these. Empty / None: the
        # runtime's, as before (an unshared session's are the same values).
        self._session_agent = agent
        self._session_crew_agent = crew_agent
        self._session_member_context = member_context
        # When True, shutdown() kills the runtime (parent session owns it).
        # When False, shutdown() only destroys the session handle (subagent).
        self._owns_runtime = owns_runtime
        # This provider's LEASE on the runtime, or None when it holds none.
        #
        # The durable form of ``_owns_runtime``: that flag says "I may kill this
        # process" but lives only inside this object, so nothing else asking "is
        # anyone still using pid N?" can see it. The lease records the same claim
        # in the one registry the kill gate consults, which is what lets a
        # non-owning killer -- the dashboard's reset-all fallback, a pid sweep --
        # be refused instead of taking a co-tenant's runtime with it.
        #
        # A session-sharing SUBAGENT never takes one. It is handed a runtime it
        # did not spawn and must not kill, and its co-tenancy is a TENANCY scoped
        # to the turn (``_claim_shared_turn``), so it neither consumes the cap nor
        # changes which process a chat session lands on.
        #
        # A shared CHAT session's lease arrives here already taken: the chat start
        # decides whether to join a process before it spawns one, and that
        # decision IS the acquisition (``providers.chat_share``). With the
        # ``chat_runtime_sharing`` preview off nothing is handed in and
        # ``acquire_runtime_lease`` takes the lease at registration, as before.
        self._runtime_lease: str | None = runtime_lease
        # Whether this session's runtime may be serving OTHER chat sessions, which
        # neither value of ``_owns_runtime`` can express: the owning arm kills
        # without evicting the session, the subagent arm evicts and never kills.
        # A session leaving a shared process must evict itself, and kill only when
        # the lease table hands the runtime back, which it does for the LAST
        # holder alone (``_shutdown_shared``). True for the founder as well as a
        # joiner: which one is last is only known at release time.
        self._shared_runtime = shared_runtime
        if shared_runtime:
            # A handle starts unshared; only a shared one is marked, so the preview
            # off writes nothing onto the handle.
            handle.chat_shared = True
        self._resumed_flag: bool = False
        self._resume_session_id: str = ""
        # The session this provider serves. ``rekey()`` sets it on a warm-pool
        # claim, but a COLD start reaches no rekey at all (pool miss, pooling
        # off, a subagent's own session), so the creating caller — which knows
        # the key, having just used it to name this session's stub token — hands
        # it in here. Left empty it is not merely cosmetic: ``reclaim()`` would
        # push a claim with an empty ``session_key``, which gatewayd rejects as
        # malformed BEFORE it records the token binding, so a token could never
        # be re-bound after a daemon respawn and the session would stay
        # identity-less for the rest of its life.
        self._session_key: str = session_key
        # The notice naming kiro-cli's chat.defaultModel, which this KAS session
        # did not start on (``kas_cli_settings.default_model_notice``); "" otherwise.
        self.kas_default_model_notice: str = ""
        self._channel_id: str | None = channel_id
        # The mode stored on this exact SID. Reloads can resend the matching
        # tool mount, but cannot change KAS's stored memory policy.
        self.kas_memory_mode = kas_memory_mode
        # Set by a dashboard MCP write on a re-injecting host; applied at the
        # next turn boundary (``apply_pending_mcp_reinjection``).
        self._mcp_reinject_pending: bool = False
        # True from that mark's consumption until its apply returns.
        self._mcp_reinject_applying: bool = False
        # A shared KAS sub-agent's tenancy from its bind to its shutdown
        # (``hold_shared_session``); None otherwise.
        self._session_claim: str | None = None

    # ── LLMProvider interface ──

    async def start(self) -> None:
        """No-op — the session handle is already initialized.

        Deliberately NOT where the runtime lease is taken. The kiro startup path
        constructs this provider and assigns it to the outer provider's
        ``_client`` without ever awaiting this method, so a lease taken here would
        never exist in a running gateway. ``acquire_runtime_lease`` is called from
        the registration point instead.
        """

    async def acquire_runtime_lease(self) -> None:
        """Record this session's claim on the runtime in the kill gate's registry.

        Bookkeeping only, and no I/O: the runtime is running and the handle
        initialized before this provider was constructed. Idempotent, and a no-op
        for a subagent, which is handed a runtime it must not kill.

        Called when the session becomes a REGISTERED tenant, so the lease means
        the same thing as membership of the session registry: a live session is
        using this process. That is what makes every pre-registration cleanup path
        -- a failed ``start``, a failed identity stamp, a discarded pool provider
        -- authorized without exception, because none of them has a tenant yet.

        The runtime is passed in already spawned, so the ``spawn`` callback hands
        the existing one back rather than making a second. At ``cap=1`` no entry
        that holds a lease has room, so this always founds its own entry with
        exactly one lease -- one process per owning session, which is what the
        unpooled path already did.
        """
        if not self._owns_runtime or self._runtime_lease is not None:
            return
        runtime = self._runtime

        async def _already_spawned() -> AcpRuntime:
            return runtime

        acquisition = await RUNTIME_OWNERSHIP.acquire(
            runtime,
            self._session_key,
            _already_spawned,
            cap=CHAT_RUNTIME_CAP,
        )
        self._runtime_lease = acquisition.lease

    def _claim_shared_turn(self) -> str | None:
        """Defend the SHARED runtime for the length of this subagent's turn.

        A session-sharing subagent holds no lease: it is handed a runtime it did
        not spawn and must not kill, and at ``cap=1`` an acquisition cannot join
        an occupied runtime, so a lease of its own would either be placed on a
        second process or found a duplicate entry for the one it already shares.
        Without a claim of some other kind it is undefended in one window: once
        the principal's teardown releases the principal's lease, nothing in the
        kill gate's registry says the process is still in use, so the reset-all
        fallback or a sweep may SIGTERM a live subagent mid-turn -- the abandoned
        prompt keeps burning credits, its frames are dropped as unknown-session,
        and the sessionId can wedge the next prompt.

        A tenancy is the claim that fits: not a lease, so it neither consumes the
        cap nor changes placement, and it outlives the entry the principal's last
        release forgets. Scoped to the TURN rather than to this object's life,
        because a turn is what a signal destroys and because a claim paired inside
        one function cannot outlive it -- an object-lifetime claim would leak on
        any path that drops a provider without shutting it down, and a leaked
        claim refuses that pid's kills for the life of the gateway. A child on a
        KAS parent also holds :meth:`hold_shared_session` from its bind, which
        only its shutdown releases.

        Returns None for an owning provider, which already holds a lease for its
        whole session: a second claim would defend a process that is defended, and
        would refuse its owner's teardown until the turn ended.

        A claim that cannot be RECORDED ends the turn. The tenancy is not only kill
        defence: it is the one record that admits this session's declared
        ``X-Session-Key`` on a shared pid. The principal's lease keeps that pid's
        bound set non-empty, so a turn without its claim would have every stub call
        refused ``403 peer_session_unbound`` for the rest of the turn, with nothing
        to say why. Raising ``AcpProcessDied`` instead is an immediate, logged
        death that callers already answer by getting another runtime. The state is
        read directly rather than through defaults, so a wiring break surfaces
        instead of being papered over by a guessed value -- and a provider
        assembled without ``__init__``, which the unit tests of this class's
        exception translation do, is inert here rather than an ``AttributeError``
        raised into someone's turn: it has no runtime to claim.

        A committed teardown is the one refusal that must NOT be swallowed. It says
        the process is being ended right now and a claim would defend nothing -- the
        first signal has already left -- so proceeding would run the turn on a
        corpse and surface as a mid-stream death with no cause attached. It is
        translated into the same ``AcpProcessDied`` a dead runtime raises, which is
        the answer callers already handle by getting another runtime.

        Raised directly rather than through ``_translate_dead``: that mapping exists
        to tell a login-expiry death from an ordinary one by reading runtime state,
        and reading more state inside a guard written expressly not to crash is the
        wrong trade -- a committed teardown is a death whatever the login state says.
        """
        try:
            if self._owns_runtime:
                return None
            runtime, session_key = self._runtime, self._session_key
        except AttributeError:
            logger.debug("_claim_shared_turn: provider has no runtime to claim", exc_info=True)
            return None
        try:
            return claim_runtime_tenancy(
                runtime,
                holder=f"subagent:{session_key or 'unnamed'}",
                # The same key this session's stubs declare in ``X-Session-Key``,
                # and the reason the dashboard's peer check can admit them: a
                # shared session holds no lease and the session manager never
                # registers it, so this claim is the only record binding the key
                # to the process. Passed as itself rather than reused from the
                # holder label, which carries a prefix for a human reading a
                # refusal log.
                session_key=session_key or "",
            )
        except RuntimeTeardownCommitted as exc:
            logger.warning("_claim_shared_turn: shared runtime is being torn down: %s", exc)
            raise AcpProcessDied(str(exc)) from exc
        except Exception as exc:
            logger.warning(
                "_claim_shared_turn: tenancy claim could not be recorded, ending the turn",
                exc_info=True,
            )
            raise AcpProcessDied(f"shared-runtime tenancy claim failed: {exc}") from exc

    async def _end_shared_turn(self, claim: str | None) -> None:
        """Stop defending the shared runtime, and end it if nobody is left on it.

        A hand-back means the runtime is ORPHANED -- this was the last tenancy and
        no lease owns it -- which happens when the principal's teardown was
        refused on this turn's behalf and then returned without signalling. Its
        own shield keeps the sweep off it and no session owns it, so the tenant
        that just finished is the only party that will ever visit it again.

        Shielded because this runs in a ``finally`` that a cancellation reaches:
        a subagent reaped mid-turn is exactly the case that leaves an orphan, so
        letting the cancellation skip the teardown would leak the process in the
        one scenario it is written for.
        """
        try:
            orphan = release_runtime_tenancy(claim)
        except Exception:
            logger.debug("_end_shared_turn: tenancy release failed", exc_info=True)
            return
        if orphan is None:
            return
        try:
            await asyncio.shield(
                self._runtime.kill(
                    expected=True,
                    reason="last shared tenant finished; runtime left with no owner",
                )
            )
        except Exception:
            logger.debug("_end_shared_turn: orphaned runtime teardown failed", exc_info=True)

    # A shared KAS sub-agent's hold on its parent's process, and an owner's close of
    # its own session on a process its refused kill left alive
    # (``acp/session_provider_shared.py``).
    hold_shared_session = _sp_shared.hold_shared_session
    _close_own_session_left_on_process = _sp_shared.close_own_session_left_on_process

    @property
    def close_leaves_mcp_servers(self) -> bool:
        """Whether ``session/close`` leaves the closed session's MCP servers running.

        True on codex: its close evicts the session, but the stdio MCP servers it
        started for it from ``config.toml`` keep running under the process, so a
        fresh conversation on the same process would add one more set each time.
        :meth:`new_conversation` refuses such a backend, and
        ``AcpProvider.swaps_conversation_in_place`` reads this too.
        """
        return self.backend == ACP_BACKEND_CODEX

    # A fresh conversation on the same runtime: ``kiro_crew.acp.session_provider_new_conversation``.
    new_conversation = _sp_new_conversation.new_conversation

    @property
    def memory_mode(self) -> str:
        return self._handle.memory_mode

    @memory_mode.setter
    def memory_mode(self, value: str) -> None:
        from kiro_crew.execution_context import stricter_memory_mode

        self._handle.memory_mode = stricter_memory_mode(self._handle.memory_mode, value)
        if self.memory_mode != "persistent":
            self._handle.keep_transcript = False
            self._runtime.recording_allowed = False

    def set_delete_delay(self, seconds: float) -> None:
        """Keep this session's record for ``seconds`` after it ends, then delete it.

        Takes effect where the runtime can free a session and keep its record
        (``AcpSessionHandle.destroy``); elsewhere the session ends as before.
        Set by a workflow worker for its pooled conversations, and carried to the
        next one by :meth:`new_conversation`.
        """
        self._handle.delete_delay_secs = max(0.0, float(seconds))

    def set_keep_transcript(self, value: bool) -> None:
        """Mark the underlying session handle to keep (or delete) its
        transcript files at destroy(). Set True by SubagentManager before
        teardown so the transcript survives as spawn_continue's resume
        material; the tombstone pruner / conversation TTL sweep owns its
        eventual deletion."""
        try:
            self._handle.keep_transcript = value and self.memory_mode == "persistent"
        except Exception:  # pragma: no cover - handle types without the attr
            logger.debug("set_keep_transcript: handle rejected attribute", exc_info=True)

    @property
    def kas_auto_approved_capabilities(self) -> frozenset[str] | None:
        """See ``AcpSessionHandle.kas_auto_approved``."""
        return getattr(self._handle, "kas_auto_approved", None)

    @property
    def kas_projected_agent(self) -> str:
        """See ``AcpSessionHandle.kas_projected_agent``."""
        value = getattr(self._handle, "kas_projected_agent", "")
        return value if isinstance(value, str) else ""

    @property
    def kas_registered_agents(self) -> list[dict[str, Any]]:
        """A copy of ``AcpSessionHandle.kas_registered_agents``: the batch KAS holds."""
        value = getattr(self._handle, "kas_registered_agents", None)
        return [dict(a) for a in value if isinstance(a, dict)] if isinstance(value, list) else []

    @property
    def kas_auto_judged_ids(self) -> list[str]:
        """A copy of the ids a KAS ``set_model("auto")`` on this session is judged by.

        ``session_handle_model_selection.kas_auto_judged_ids`` over the handle, for
        the turn's settle step, which holds this provider rather than the handle.
        """
        return list(kas_auto_judged_ids(self._handle))

    @property
    def kas_active_mode_id(self) -> str:
        """The last mode id KAS reported for this session, or ``""`` before any switch."""
        value = getattr(self._handle, "_last_kas_mode_id", "")
        return value if isinstance(value, str) else ""

    # Each reads the handle's field of the same name, ``""`` when it is not a str.
    kas_agent_prompt_notice = _handle_str("kas_agent_prompt_notice")
    kas_bundle_engine_version = _handle_str("kas_bundle_engine_version")
    kas_untested_version_notice = _handle_str("kas_untested_version_notice")
    kas_client_origin_notice = _handle_str("kas_client_origin_notice")
    kas_telemetry_notice = _handle_str("kas_telemetry_notice")
    kas_withheld_credentials_notice = _handle_str("kas_withheld_credentials_notice")
    shell_refused_notice = _handle_str("shell_refused_notice")
    model_pin_scoped_out = _handle_str("model_pin_scoped_out")
    kas_notice_names_refusal = property(
        lambda self: getattr(self._handle, "kas_notice_names_refusal", False) is True
    )

    @property
    def zero_tool_ban_notice(self) -> str:
        """See ``AcpSessionHandle.zero_tool_ban_notice``."""
        read = getattr(self._handle, "zero_tool_ban_notice", None)
        value = read() if callable(read) else ""
        return value if isinstance(value, str) else ""

    @property
    def work_scratch_dir(self) -> Path | None:
        """The session tree's ``$KIROCREW_SCRATCH`` directory (see ``AcpRuntime.work_scratch_dir``)."""
        return self._runtime.work_scratch_dir

    # A native child card's Stop: ``kiro_crew.acp.session_provider_native_children``.
    cancel_native_child = _sp_children.cancel_native_child
    native_child_requests = _sp_children.native_child_requests

    def flush_native_child_text(self) -> list:
        """See AcpSessionHandle.flush_native_child_text (a turn cut short)."""
        flush = getattr(self._handle, "flush_native_child_text", None)
        return list(flush()) if callable(flush) else []

    # Turns the agent starts on its own: ``kiro_crew.acp.session_provider_agent_turns``.
    watch_agent_turns = _sp_agent_turns.watch_agent_turns
    _rewatch_agent_turns = _sp_agent_turns._rewatch_agent_turns
    agent_turn_pending = _sp_agent_turns.agent_turn_pending
    stream_unsolicited = _sp_agent_turns.stream_unsolicited

    @property
    def sandbox_mode(self) -> str | None:
        """Spawn tier of this session's runtime (H14); a task step's tenant reports its run's."""
        return self._runtime.sandbox_mode

    @property
    def child_fidelity_aware(self) -> bool:
        """See AcpSessionHandle.child_fidelity_aware."""
        return getattr(self._handle, "child_fidelity_aware", False)

    @child_fidelity_aware.setter
    def child_fidelity_aware(self, value: bool) -> None:
        if hasattr(self._handle, "child_fidelity_aware"):
            self._handle.child_fidelity_aware = value

    @property
    def accepts_elicitation(self) -> bool:
        """See AcpSessionHandle.accepts_elicitation."""
        return getattr(self._handle, "accepts_elicitation", False)

    @accepts_elicitation.setter
    def accepts_elicitation(self, value: bool) -> None:
        if hasattr(self._handle, "accepts_elicitation"):
            self._handle.accepts_elicitation = bool(value)

    async def answer_elicitation(
        self,
        request_id: str | int,
        action: str,
        content: dict[str, Any] | None = None,
        *,
        person: bool = True,
    ) -> bool:
        """Answer a pending MCP elicitation (see AcpSessionHandle.answer_elicitation)."""
        return await self._guarded(
            self._handle.answer_elicitation(request_id, action, content, person=person)
        )

    def set_mcp_sign_in_ended_hook(self, hook: Callable[[str], None]) -> None:
        """See LLMProvider. Installed on the runtime for this provider's current session."""
        self._runtime.set_mcp_sign_in_ended_hook(self._handle.session_id, hook)

    # The chat's MCP consent hook: ``kiro_crew.acp.session_provider_mcp_consent``.
    set_mcp_consent_hook = _sp_mcp_consent.set_mcp_consent_hook
    _install_mcp_consent_hook = _sp_mcp_consent.install_mcp_consent_hook

    def mcp_sign_in_ended(self, server_name: str) -> bool:
        """See LLMProvider. The runtime holds a sign-in's slot until its attempt ends.

        ``reattempts_mcp_servers`` is the live-host test ``begin_mcp_sign_in`` makes:
        elsewhere Crew starts no sign-in, and a link is the engine's own.
        """
        return self._runtime.reattempts_mcp_servers and not self._runtime.mcp_sign_in_holds(
            self._handle.session_id, server_name
        )

    def starts_mcp_sign_in_when_named(self) -> bool:
        """See LLMProvider. The same live-host test ``begin_mcp_sign_in`` makes."""
        return self._runtime.reattempts_mcp_servers is True

    async def release_runtime_lease(self) -> None:
        """Give up this provider's lease on the runtime, if it holds one.

        Idempotent, and a no-op for a subagent, which never took one. The lease
        handle is cleared first so a second call -- a teardown that races the
        dashboard's reset, or a shutdown retried after a cancellation -- cannot
        release a lease a later acquisition now owns.

        Separate from ``shutdown`` because the callers differ. ``shutdown`` is the
        owner ending its own runtime. The other caller is a path that kills a
        process it did not lease: it must release the sessions it IS ending, so
        their runtimes die, and must NOT release the ones it is not, so the gate
        refuses and a co-tenant survives. Folding this into ``shutdown`` would
        force such a path to choose between a full teardown and no release.
        """
        lease = self._runtime_lease
        if lease is None:
            return
        self._runtime_lease = None
        await RUNTIME_OWNERSHIP.release(lease)

    # A chat session on a SHARED runtime (``chat_runtime_sharing`` preview): the
    # teardown that leaves the process (``acp/session_provider_shared.py``).
    _shutdown_shared = _sp_shared.shutdown_shared

    async def shutdown(self) -> None:
        """Destroy the session and optionally kill the runtime.

        - Parent sessions (owns_runtime=True): kill the entire runtime.
        - Subagent sessions (owns_runtime=False): cancel any in-flight turn,
          then destroy the handle only.

        Either way the local MCP launch snapshots this session's projection wrote
        go with it (``acp.kas_env_launch``): they hold env values, and a later
        resume projects and writes new ones. Only the files this session's
        projections wrote are removed (its registered batch, plus every name the
        handle recorded before a ``session/load`` hoist and across a handle swap),
        so another provider of the same session, and every other session, keeps
        its own.
        """
        handle = getattr(self, "_handle", None)
        batch = getattr(handle, "kas_registered_agents", None)
        written = list(getattr(handle, "kas_launch_snapshots", None) or [])
        try:
            await self._shutdown_session()
        finally:
            if batch or written:
                from kiro_crew.acp import kas_env_launch

                await asyncio.to_thread(kas_env_launch.discard_batch, list(batch or []), written)

    async def _shutdown_session(self) -> None:
        if getattr(self, "_shared_runtime", False):
            await self._shutdown_shared()
            return
        if self._owns_runtime:
            # A runtime kill cancels only its reader tasks, so the handle's own
            # in-flight hook executions are stopped here first.
            cancel_hooks = getattr(self._handle, "_cancel_hook_tasks", None)
            if callable(cancel_hooks):
                cancel_hooks()
            # Release BEFORE the kill, and before the destroy that precedes it.
            # From this line on this provider is committed to ending the runtime,
            # so holding the lease any longer would only make the gate refuse
            # this teardown -- the process's owner refusing its own kill.
            #
            # Releasing first also covers the paths that never reach the kill
            # below. A cancellation delivered into this coroutine leaves the
            # process alive exactly as it does today, and the hard-kill fallback
            # that cleans up after it then finds no lease and is authorized. Were
            # the release after the kill, that fallback would be refused and the
            # leak it exists to prevent would become permanent.
            await self.release_runtime_lease()
            killed = False
            try:
                if self.memory_mode != "persistent" and (
                    await _handle_lifecycle.leave_record_to_sweep(
                        self._runtime, getattr(self._handle, "session_id", None)
                    )
                ):
                    # The record's delete is stored or already sent, so the runtime is
                    # killed first rather than cutting a delete off mid-scan; the
                    # destroy then sends nothing to the dead runtime.
                    try:
                        await self._runtime.kill(
                            expected=True, reason="provider shutdown (non-persistent)"
                        )
                    finally:
                        await self._handle.destroy()
                elif self.memory_mode != "persistent":
                    try:
                        await self._handle.destroy()
                    finally:
                        await self._runtime.kill(
                            expected=True, reason="provider shutdown (non-persistent)"
                        )
                else:
                    await self._runtime.kill(expected=True, reason="provider shutdown")
                killed = True
            except Exception:
                logger.debug("AcpSessionProvider.shutdown: runtime kill failed", exc_info=True)
            closed = False
            try:
                closed = await self._close_own_session_left_on_process()
            finally:
                # The kill returning is not evidence the app servers under it are
                # gone: a descendant that left the process group survives it. Only a
                # whole tree confirmed dead settles the close
                # (``_sp_shared.teardown_confirmed``), or, on a process a refused kill
                # left alive, the host's answer to the close sent above.
                sid = getattr(self._handle, "session_id", None)
                if not closed and not (
                    killed and _sp_shared.teardown_confirmed(self._runtime, sid, killed=True)
                ):
                    _sp_shared.note_unconfirmed_teardown(self, self._runtime, sid)
        else:
            # Session-sharing subagent: the runtime is SHARED with co-tenant
            # sessions (parent + sibling subagents), so we must NOT kill it.
            # But destroy() only unregisters this session's queue — it does not
            # tell kiro-cli to stop an in-flight prompt. Reaping a subagent
            # mid-turn (timeout / user cancel) would otherwise leave the abandoned
            # prompt running on the shared process: it keeps burning credits, its
            # frames get dropped (unknown-session), and it can wedge the next
            # prompt on that sessionId with "already in progress". So cancel the
            # session's turn first (best-effort, bounded so an unresponsive
            # runtime can't turn shutdown into a hang), then destroy the handle.
            # The destroy is in a `finally` because the cancel above can be
            # left through a door `except Exception` does not cover:
            # `asyncio.CancelledError` is a `BaseException`. That is not a
            # theoretical exit — the session-restart path runs
            # `asyncio.wait_for(p.shutdown(), timeout=_SHUTDOWN_TIMEOUT_SECS)`
            # inside an `asyncio.gather`, so both a shutdown that outruns the
            # budget and a cancelled restart task deliver a cancellation into
            # this coroutine, at whatever await it is sitting on.
            #
            # Sequentially, that skipped the destroy entirely — and the destroy
            # is where this arm's two invariants live: `terminate_session`
            # evicts the session from the SHARED kiro-cli process (it is the
            # only RSS reclaim on a runtime nothing here is allowed to kill),
            # and the transcript unlink is the only thing that removes
            # `~/.kiro/sessions/cli/{sid}.json(+.jsonl)`, as the comment below
            # says. Nothing retries: every caller drops the provider afterwards.
            # Before the first await, so a sharing decision made meanwhile sees it.
            self._runtime.subagent_departed = True
            try:
                try:
                    if self._handle.is_turn_active:
                        try:
                            await asyncio.wait_for(self._handle.cancel(recovery=True), timeout=5.0)
                        except Exception:
                            logger.debug(
                                "AcpSessionProvider.shutdown: session cancel failed", exc_info=True
                            )
                finally:
                    destroyed = False
                    try:
                        if (
                            getattr(self._handle, "keep_transcript", False) is True
                            and self._runtime.can_release() is True
                        ):
                            # A host whose teardown verb deletes the record (KAS) but
                            # that can free a session and keep it: the record is
                            # ``spawn_continue``'s resume material, so the session is
                            # closed instead, and the tombstone pruner deletes the
                            # record once no other run folder holds it back.
                            with self._runtime.keep_record_on_teardown(self._handle.session_id):
                                await self._handle.destroy()
                        else:
                            await self._handle.destroy()
                        destroyed = True
                    except Exception:
                        logger.debug("AcpSessionProvider.shutdown: destroy failed", exc_info=True)
                    # Same judge as every other teardown branch (``teardown_confirmed``).
                    sub_sid = getattr(self._handle, "session_id", None)
                    if not (
                        destroyed
                        and _sp_shared.teardown_confirmed(self._runtime, sub_sid, killed=False)
                    ):
                        _sp_shared.note_unconfirmed_teardown(self, self._runtime, sub_sid)
            finally:
                # After the close, so the last party off an orphaned process ends it
                # only once this session has left it (``hold_shared_session``).
                claim, self._session_claim = getattr(self, "_session_claim", None), None
                await self._end_shared_turn(claim)
            # destroy() deletes the shared-subagent session transcript
            # (~/.kiro/sessions/cli/{sid}.json+.jsonl); no separate cleanup call
            # needed. cleanup_session() below remains for the LLMProvider API.

    async def cleanup_session(self, session_id: str = "") -> None:
        """Delete this session's native record from the host it ran on.

        Overrides the no-op LLMProvider.cleanup_session. kiro-cli's record is its
        ``.json`` + ``.jsonl`` pair, KAS's is in the engine's store and codex's is
        the rollout under its ``CODEX_HOME``; ``delete_native_record`` routes by
        the runtime's backend and does blocking disk work in a worker thread.
        """
        sid = session_id or getattr(self._handle, "session_id", "") or ""
        if not sid:
            return
        await _handle_lifecycle.delete_native_record(self._runtime, sid)

    @property
    def context_incarnation(self) -> object:
        return _sp_context.context_incarnation(self)

    @property
    def context_provider_type(self) -> str:
        return _sp_context.context_provider_type(self)

    @property
    def native_context_documents(self) -> dict[str, str]:
        return _sp_context.native_context_documents(self)

    @property
    def session_head_held(self) -> bool:
        return _sp_context.session_head_held(self)

    @property
    def member_dispatch_mounted(self) -> bool | None:
        return _sp_context.member_dispatch_mounted(self)

    @property
    def native_steering(self) -> bool:
        return _sp_context.native_steering(self)

    @property
    def reports_compaction(self) -> bool:
        return _sp_context.reports_compaction(self)

    def prompt_timeout_for_deadline(self, deadline: float) -> float:
        """Resolve the immutable transport budget this ACP session supports."""
        return resolve_prompt_timeout_for_deadline(deadline)

    async def stream(
        self,
        message: str,
        timeout: float | None = None,
        *,
        allow_image: bool = True,
        sign_in_ask: str = "",
        prompt_gate: Callable[[], None] | None = None,
    ) -> AsyncIterator[LLMEvent]:
        """Send a prompt and yield LLMEvent objects until the turn completes."""
        async with aclosing(
            self._stream_turn(
                message,
                timeout,
                allow_image=allow_image,
                sign_in_ask=sign_in_ask,
                prompt_gate=prompt_gate,
            )
        ) as events:
            async for event in events:
                yield event

    async def _stream_turn(
        self,
        message: str,
        timeout: float | None = None,
        *,
        allow_image: bool = True,
        sign_in_ask: str = "",
        prompt_gate: Callable[[], None] | None = None,
    ) -> AsyncGenerator[LLMEvent, None]:
        """The turn :meth:`stream` runs.

        ``prompt_gate`` goes to the handle, which has it called under the write
        lock, right before the prompt is written; whatever it raises ends the
        turn with nothing sent.
        """
        # Re-establish this session's gateway claim before the turn can call a
        # tool. The shared identity publisher does the same at every surface that
        # drives a USER turn, and this is the boundary the sessions it cannot see
        # cross — a subagent's, which no dispatch surface publishes for, and
        # which is the session type the token exists to protect. Without it a
        # daemon respawn mid-run leaves a subagent's stubs refused for the whole
        # remaining run rather than for one turn. Idempotent and
        # fire-and-forget: gatewayd skips a connection already carrying this
        # session, so the steady-state effect is refreshing the token binding.
        #
        # Guarded, like the identity publisher's own call: a turn must never fail
        # because a claim could not be pushed, and the worst case of not pushing
        # is a session that stays fail-closed for one more turn. The guard is
        # here rather than inside ``reclaim``, which reads its state directly so
        # a wiring break surfaces where it is asserted.
        try:
            self.reclaim()
        except Exception:
            logger.debug("stream: stub re-claim failed", exc_info=True)
        claim = self._claim_shared_turn()
        # A pending MCP config change is applied HERE, under the claim and before
        # the prompt, so the turn runs on the new set and no turn is cut by the
        # close. Replaces ``self._handle`` on success; read it after this.
        try:
            await self.apply_pending_mcp_reinjection()
        except BaseException:
            # Outside the turn's own try below, so its claim is released here.
            await self._end_shared_turn(claim)
            raise
        # Bind only to this attempt's handle, after any re-injection replaced it.
        send = self._handle.prompt
        stale_compaction.sync_provider_compaction_delivery(self, self.essential_delivery)
        if sign_in_ask:
            send = functools.partial(send, sign_in_ask=sign_in_ask)
        if prompt_gate is not None:
            send = functools.partial(send, prompt_gate=prompt_gate)
        if not allow_image:
            send = functools.partial(send, allow_image=False)
        if timeout is not None:
            send = functools.partial(send, timeout=timeout)
        # The handle this turn writes through, read after the reinjection above
        # may have replaced it, so its count is the one this turn moves.
        handle = self._handle
        # A turn whose generator was abandoned without being closed still holds
        # the live slot; settle it before this turn takes the slot.
        if self._open_turn_count is not None:
            self._settle_turn_count(self._open_turn_count)
        open_turn = (handle, getattr(handle, "prompts_written", 0))
        self._open_turn_count = open_turn
        emitted = False
        try:
            async with aclosing(
                turn_anomalies.watched(
                    self,
                    trace_turns.traced(
                        self,
                        self.essential_delivery.stream(
                            message,
                            send,
                            lambda: self.context_incarnation,
                            cancel_keeps_history=lambda: capabilities_for(
                                self.backend
                            ).keeps_history_on_cancel,
                            unanswered_failure_keeps_history=lambda: capabilities_for(
                                self.backend
                            ).keeps_history_on_unanswered_failure,
                        ),
                    ),
                )
            ) as events:
                async for event in events:
                    emitted = True
                    yield event
        except AcpAuthRequired:
            raise
        except AcpError as exc:
            if not emitted and await self._connection_failure_is_signed_out(exc):
                raise AcpAuthRequired(
                    host_auth.signed_out_message(self.backend, route=self._runtime.kas_spawn_route),
                    backend=self.backend,
                ) from exc
            # A masked codex can open its session and only fail the AWS
            # credential load at the turn; name the mask the way the start
            # paths do. One table read, so the kiro path compares and stops (H13).
            # The error's own text only: the stderr tail spans every turn.
            if self.backend in ADAPTER_EXPOSED_CREDENTIAL_LEAVES:
                # Local import: acp_runtime_start imports this module.
                from kiro_crew.providers.acp_runtime_start import _name_credential_mask

                _name_credential_mask(self._runtime, exc, read_stderr=False)
            raise
        except AcpRuntimeDead as exc:
            # Translate the shared-runtime death into the exception types
            # chat_runner handles (parity with AcpClient) — see _translate_dead.
            # Without this, AcpRuntimeDead (an AcpRuntimeError, NOT an AcpError)
            # escapes both the AcpProcessDied and AcpError handlers and surfaces
            # as an unhandled crash.
            raise self._translate_dead(exc) from exc
        except AcpRuntimeError as exc:
            # Base AcpRuntimeError (e.g. prompt()'s "turn already active"
            # concurrent-prompt guard) is also OUTSIDE the AcpError hierarchy;
            # keep the provider surface within AcpError so chat_runner catches
            # it instead of hitting its generic `except Exception`.
            raise AcpError(str(exc)) from exc
        finally:
            self._settle_turn_count(open_turn)
            # End the shared turn FIRST so the tenancy release is never delayed
            # or skipped, then record any child this turn forked while the
            # leader is still alive (it stays alive past the turn), so a leader
            # that exits before teardown does not leave them unrecorded and
            # their group reported "kill failed". The record is bounded and a
            # cancel during it propagates, so releasing the claim first keeps
            # that release off the record's cancel path.
            await self._end_shared_turn(claim)
            await record_live_children_after_turn(self)

    def _settle_turn_count(self, turn: tuple[Any, Any]) -> None:
        """Fold *turn*'s prompts into the settled count, once, and free the slot."""
        if self._open_turn_count is not turn:
            return
        self._open_turn_count = None
        self._prompts_written += _prompts_since(turn)

    @property
    def prompts_written(self) -> int:
        """Prompts this provider's turns have written to the backend.

        A turn counts once its prompt request is written, whether or not it then
        finishes. A caller whose turn timed out compares this against a snapshot
        taken before the turn to tell a prompt the backend received from one that
        never left, and so avoids sending the same prompt twice.

        The open turn is read live off its handle. A caller cancelled while it
        awaits something other than the next event leaves this generator
        suspended at a ``yield`` and unclosed, so its cleanup has not run yet
        when that caller reads the count.
        """
        turn = self._open_turn_count
        return self._prompts_written + (_prompts_since(turn) if turn is not None else 0)

    # KAS-only session verbs: ``kiro_crew.acp.session_provider_observe``.
    stream_observe = _sp_observe.stream_observe
    discard_unanswered_prompt = _sp_observe.discard_unanswered_prompt
    kas_command_call = _sp_observe.kas_command_call
    kas_job_call = _sp_observe.kas_job_call
    steer_moving_command = property(_sp_observe.steer_moving_command)

    async def steer(self, message: str, *, origin: str = STEER_ORIGIN_USER) -> bool:
        """Forward a mid-turn steer, and who wrote it, to the session handle (kiro _session/steer).

        A failed steer is ambiguous only when its OWN frame was left buffered:
        the session's outstanding prompt says nothing about a steer that was
        refused before its first byte, and marking that steer possibly
        delivered would make the next turn skip an instruction that never
        reached the backend.
        """
        return await self._guarded(self._handle.steer(message, origin=origin), own_write_only=True)

    def forget_refused_steer(self, *texts: str) -> None:
        """Tell the handle that a message queued for a refused steer is gone."""
        self._handle.forget_refused_steer(*texts)

    @property
    def last_steer_monotonic(self) -> float:
        """Monotonic time of the handle's last steer (0.0 if never steered)."""
        return float(getattr(self._handle, "last_steer_monotonic", 0.0) or 0.0)

    @property
    def held_steers_possibly_delivered(self) -> frozenset[str]:
        """See ``AcpSessionHandle.held_steers_possibly_delivered``."""
        value = getattr(getattr(self, "_handle", None), "held_steers_possibly_delivered", None)
        return value if isinstance(value, frozenset) else frozenset()

    @property
    def supports_steer(self) -> bool:
        """True when the backing handle takes a user's mid-turn steer."""
        return self._handle.supports_steer

    @property
    def supports_steer_retract(self) -> bool:
        """True when the backing handle can take back a steer its turn has not read."""
        return self._handle.supports_steer_retract is True

    async def clear_pending_steers(self) -> bool | None:
        """Forward a steer clear to the session handle (kiro ``_session/steer/clear``)."""
        return await self._guarded(self._handle.clear_pending_steers(), own_write_only=True)

    @property
    def steer_needs_loss_recovery(self) -> bool:
        """True when a delivered steer can still be lost (see the handle)."""
        return self._handle.steer_needs_loss_recovery is True

    @property
    def supports_refusal_steer(self) -> bool:
        """True when the backing handle can steer a deny notice into a refused turn."""
        return self._handle.supports_refusal_steer

    def command_is_native(self, command: str) -> bool:
        """True when *command* goes to native ``commands/execute``, with no model request."""
        return bool(self._handle.command_is_native(command))

    async def stream_command(self, command: str) -> AsyncIterator[LLMEvent]:
        """Execute a slash command natively via ``_kiro.dev/commands/execute``.

        Routes through AcpSessionHandle.stream_command so kiro-cli executes the
        command itself and returns its structured output deterministically —
        no LLM round-trip. Routing it through ``session/prompt`` instead would be
        a full model turn that summarized the output rather than returning it.
        The handle keeps /compact, /help, and
        non-kiro backends (KAS) on the prompt transport — see its docstring.
        Same exception translation as stream(): everything leaving this
        surface stays within AcpError.
        """
        if stale_compaction.is_compact_command(
            command
        ) and stale_compaction.provider_refuses_compaction(self):
            raise AcpError(stale_compaction.UNRESOLVED_COMPACTION_ERROR)
        # /compact and /clear discard native history; invalidate before dispatch
        # so the next warm turn resends the complete snapshot even when the
        # status receipt is missing or arrives late.
        stale_compaction.sync_provider_compaction_delivery(self, self.essential_delivery)
        self.essential_delivery.prepare_command(command)
        claim = self._claim_shared_turn()
        try:
            async with aclosing(
                self.essential_delivery.stream(
                    command,
                    self._handle.stream_command,
                    lambda: self.context_incarnation,
                    # Native commands/execute makes no model request.
                    requests_model=not self.command_is_native(command),
                )
            ) as events:
                async for event in events:
                    yield event
        except AcpRuntimeDead as exc:
            raise self._translate_dead(exc) from exc
        except AcpRuntimeError as exc:
            raise AcpError(str(exc)) from exc
        finally:
            await self._end_shared_turn(claim)
            await record_live_children_after_turn(self)

    async def _connection_failure_is_signed_out(self, exc: AcpError) -> bool:
        """Whether a pre-output connection failure is really a missing sign-in.

        A signed-out bundled ``kiro-cli-chat`` starts and opens sessions normally,
        then fails every ``session/prompt`` with ``dispatch failure`` and writes
        nothing to stderr, so ``saw_not_logged_in`` stays False and the frame is
        classified as a retryable network drop. Only kiro-cli's own ``whoami``
        can tell the two apart; the gateway's prerequisite service runs it and
        answers True only on an explicit "not logged in".

        Asked only for the kiro backend (KAS has its own sign-in owner) and only
        for an error ``_raise_acp_error`` tagged ``connection_failure``, so every
        other error keeps its ordinary path with no probe.
        """
        kiro_connection_failure = (
            self.backend == ACP_BACKEND_KIRO and getattr(exc, "connection_failure", None) is True
        )
        if not kiro_connection_failure:
            return False
        # Local import: ``kiro_prerequisite`` pulls in the sandbox plane (see
        # ``client.py``'s imports of it for the same reason).
        from kiro_crew.kiro_prerequisite import kiro_signed_out_confirmed

        if not await kiro_signed_out_confirmed():
            return False
        logger.warning(
            "kiro-cli prompt failed as a connection error and whoami reports it is "
            "not logged in; raising AcpAuthRequired instead of retrying"
        )
        return True

    def _translate_dead(
        self, exc: AcpRuntimeDead, *, own_write_only: bool = False
    ) -> AcpProcessDied | AcpAuthRequired:
        """Map a shared-runtime death (AcpRuntimeDead — an AcpRuntimeError OUTSIDE
        the AcpError hierarchy) to the AcpError-hierarchy exception every caller
        expects: AcpAuthRequired on auth-expiry, the typed transient
        AcpRegistrationRateLimited when the retained stderr shows a throttled
        dynamic registration, else AcpProcessDied. Keeps the ENTIRE
        AcpSessionProvider surface within AcpError (+ asyncio.TimeoutError)
        so a runtime.send_* failure never escapes to a caller that only catches
        AcpError (e.g. chat_runner) and lands on its generic `except Exception`
        (raw error card, no retry/reset). Mirrors stream()'s translation.

        Auth is asked FIRST: a rejected credential is terminal and actionable,
        so it must never be downgraded to a retryable throttle by a stray
        throttle line in the same tail. The throttle branch is additionally
        gated on the handle's ``prompt_or_tool_seen`` latch — a session that
        already produced output or ran a tool must fail generically, because
        the transient verdict would license a replay that can repeat side
        effects. ``getattr`` fails CLOSED (seen=True) so a handle double
        without the latch never widens the retry surface."""
        if self._runtime.saw_not_logged_in():
            # Same per-harness remedy as stream(): this translation is shared by
            # every runtime-touching call, so a literal here would misinform an
            # operator on any harness that does not sign in through kiro-cli.
            return AcpAuthRequired(
                host_auth.signed_out_message(
                    self._runtime.acp_backend, route=self._runtime.kas_spawn_route
                ),
                backend=self._runtime.acp_backend,
            )
        # A stdin-stall death is the host's own verdict, never a throttle: the
        # transient subclass would license a verbatim replay of a prompt the
        # live child may still read. Ambiguity is the stalling write's own flag
        # or, for a co-tenant, its prompt left outstanding in the stalled pipe.
        handle = getattr(self, "_handle", None)
        ambiguous = getattr(exc, "ambiguous_delivery", False) is True or (
            not own_write_only and getattr(handle, "prompt_outstanding_on_stall", False) is True
        )
        stalled = isinstance(exc, AcpRuntimeStdinStalled) or (
            getattr(self._runtime, "stdin_stall_death", False) is True
        )
        if not stalled and not getattr(handle, "prompt_or_tool_seen", True):
            tail = getattr(self._runtime, "redacted_stderr_tail", lambda: "")()
            if tail and (cause := registration_throttle_line(tail)) is not None:
                shown = getattr(self._runtime, "shown_stderr_line", lambda line: line)(cause)
                return registration_rate_limited_error(str(exc), shown)
        return AcpProcessDied(str(exc), ambiguous_delivery=ambiguous)

    async def _guarded(self, awaitable: Any, *, own_write_only: bool = False) -> Any:
        """Await a runtime-touching handle coroutine, translating AcpRuntimeDead
        into the AcpError hierarchy (see _translate_dead), and any other base
        AcpRuntimeError into a generic AcpError so nothing outside AcpError
        escapes the provider surface."""
        try:
            return await awaitable
        except AcpRuntimeDead as exc:
            raise self._translate_dead(exc, own_write_only=own_write_only) from exc
        except AcpRuntimeError as exc:
            raise AcpError(str(exc)) from exc

    # Permission answers and kept refusal reasons: ``kiro_crew.acp.session_provider_permissions``.
    approve_tool = _sp_permissions.approve_tool
    take_batch_refusal = _sp_permissions.take_batch_refusal
    take_floor_refusal = _sp_permissions.take_floor_refusal
    reject_tool = _sp_permissions.reject_tool

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> CancelOutcome:
        """Cancel the current turn, or end its wait at the request limit gate."""
        if request_limit_gate.abort_waiting(self._handle):
            return "acked"
        if not self._handle.is_turn_active:
            return await self.cancel_untracked_turn(wait_ack_timeout=wait_ack_timeout)
        if not capabilities_for(self.backend).keeps_history_on_cancel:
            self.essential_delivery.invalidate()
        try:
            await self._handle.cancel(grace_secs=wait_ack_timeout)
            if wait_ack_timeout > 0:
                done = await self._handle.wait_turn_done(timeout=wait_ack_timeout)
                # A turn the handle ended itself because the agent never
                # answered the cancel is no ack: the agent may still run it.
                acked = done and not self._handle.cancel_went_unacked
                return "acked" if acked else "timeout"
            return "acked"
        except AcpRuntimeDead:
            return "error"
        except Exception:
            logger.warning("AcpSessionProvider.cancel failed", exc_info=True)
            return "error"

    def context_usage_pct(self) -> float:
        """Return last known context usage percentage."""
        return self._handle.last_prompt_stats.context_pct

    def context_usage_unknown(self) -> bool:
        """True when the 0% reading is a post-compaction unknown, not an empty
        transcript."""
        return self._handle.last_prompt_stats.context_pct_unknown

    def context_window_tokens(self) -> int:
        """Return the context window size in tokens."""
        return self._handle.last_prompt_stats.context_window_tokens

    def context_used_tokens(self) -> int:
        """Return tokens used in the current context."""
        return self._handle.last_prompt_stats.context_used_tokens

    def billing_stats(self) -> object | None:
        """Live per-turn billing stats (public — see LLMProvider).

        The same object ``last_prompt_stats`` exposes and the context accessors
        above read; declaring it here is what makes the accounting path's read a
        stated capability instead of a search for that attribute name. The handle
        installs a fresh object as each turn begins, which is the identity the
        accounting path compares against.
        """
        return self._handle.last_prompt_stats

    @property
    def session_id(self) -> str:
        """The ACP session ID."""
        return self._handle.session_id

    def kas_mcp_app_channel(self) -> Any:
        """See LLMProvider. ``kas_mcp_apps.AppChannel`` for this session, or None."""
        return kas_mcp_apps.app_channel(self._runtime, self._handle.session_id)

    @property
    def session_activity_at(self) -> float | None:
        """See AcpSessionHandle.session_activity_at."""
        return self._handle.session_activity_at

    @property
    def runtime(self) -> AcpRuntime:
        """The shared process this session lives on (the KAS workflow launcher sends on it)."""
        return self._runtime

    def is_alive(self) -> bool:
        """True if the underlying runtime is still alive.

        A PROCESS-level answer wearing a session-level name. Every session on a
        shared runtime gets the same one, so it is right about death (the process
        dying does end all of them) and wrong about eviction: a session removed
        by ``terminate_session`` still reads alive while its co-tenants keep the
        process up. A caller asking "may I still use MY session" needs a
        per-session liveness bit, which this contract has no vocabulary for.
        """
        return self._runtime.is_alive()

    def is_process_alive(self) -> bool:
        """True if the runtime process exists and has not exited.

        Process-level by name as well as by behaviour, and shared by every
        session on the runtime. Do not read it as "my session is usable" -- see
        :meth:`is_alive`.
        """
        return self._runtime.is_alive()

    @property
    def process_tree_confirmed_dead(self) -> bool:
        """Whether the owned runtime confirmed its whole process tree exited."""
        return self._runtime.process_tree_confirmed_dead

    @property
    def process_instance(self) -> str:
        """Per-spawn identity of the shared runtime's current process (see base).

        A direct read on purpose: a `getattr` hedge would convert a future
        wiring break into "no banner is ever live", indistinguishable from
        correct expiry.
        """
        return self._runtime.process_instance

    @property
    def member_capabilities_supported(self) -> bool:
        """Saved member-spec loading or projection is opt-in (harness-parity H6)."""
        return self._runtime.acp_backend in ACP_BACKENDS_MEMBER_CAPABILITIES

    @property
    def member_tool_limits_supported(self) -> bool:
        """Per-tool ``disabledTools`` in a saved member spec is opt-in (H6)."""
        return self._runtime.acp_backend in ACP_BACKENDS_MEMBER_TOOL_LIMITS

    @property
    def mate_worker_kit_supported(self) -> bool:
        """A crewmate worker's per-session kit is carried by opt-in (H6)."""
        return self._runtime.acp_backend in ACP_BACKENDS_MATE_WORKER_KIT

    @property
    def mate_worker_prompt_in_context(self) -> bool:
        """A crewmate worker reads its prompt from the context block by opt-in (H6)."""
        return self._runtime.acp_backend in ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT

    @property
    def mate_worker_tool_limits_supported(self) -> bool:
        """A crewmate worker's single-tool limits are honoured by opt-in (H6)."""
        return self._runtime.acp_backend in ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS

    @property
    def mate_worker_mcp_tool_limits_supported(self) -> bool:
        """The MCP half of a crewmate worker's single-tool limits, by opt-in (H6)."""
        return self._runtime.acp_backend in ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS

    @property
    def loaded_capability_template(self) -> str:
        if not (self._owns_runtime and self._runtime.is_alive()):
            return ""
        from kiro_crew.acp.types import ACP_BACKEND_KAS  # noqa: PLC0415

        if self._runtime.acp_backend in (ACP_BACKEND_KIRO, ACP_BACKEND_KAS):
            if self._handle.active_agent == self._agent:
                return self._handle.active_agent
            return ""
        return self._handle.confirmed_projection_template

    @property
    def capability_projection_gaps(self) -> tuple[str, ...]:
        return self._handle.capability_projection_gaps

    @property
    def exit_code(self) -> int | None:
        """Runtime process exit code (None if still running)."""
        proc = getattr(self._runtime, "_process", None)
        return proc.returncode if proc else None

    # What the keepalive route stamps on this session, its touch and a tool's
    # heartbeat: ``kiro_crew.acp.session_provider_keepalive``.
    touch_activity = _sp_keepalive.touch_activity
    note_tool_heartbeat = _sp_keepalive.note_tool_heartbeat
    mark_keepalive_routed = _sp_keepalive.mark_keepalive_routed

    # A warm-pool claim and its per-turn re-push:
    # ``kiro_crew.acp.session_provider_claim``.
    rekey = _sp_claim.rekey
    reclaim = _sp_claim.reclaim

    @property
    def session_identity_token(self) -> str:
        """This session's per-session identity token, or ``""``.

        The uniform name the shared per-turn publisher reads
        (``messaging.identity._publish_session_token``), parity with
        :attr:`AcpClient.session_identity_token`. On this provider the token lives
        on the session HANDLE rather than on the runtime, because the runtime is
        shared by every session on it and the token names exactly one.
        """
        token = getattr(self._handle, "stub_session_token", "")
        return token if isinstance(token, str) else ""

    @property
    def _agent(self) -> str:
        """Agent/mode name from the backing runtime (parity with AcpClient._agent).
        Read by session.py session-info introspection via provider.client._agent;
        a missing attribute AttributeErrors that (unguarded) code path whenever a
        kiro-shared session is listed. This session's own agent on a shared chat
        runtime, whose process agent is the founder's."""
        return getattr(self, "_session_agent", "") or self._runtime._agent

    # ── AcpClient-compatible API ──
    # These methods mirror AcpClient's public interface so AcpProvider can
    # call them without branching on backend type.

    async def ensure_ready(self) -> None:
        """Verify the runtime is alive. No-op equivalent of AcpClient.ensure_ready().
        Raises within the AcpError hierarchy (AcpProcessDied / AcpAuthRequired) so
        callers that catch AcpError see it — NOT the raw AcpRuntimeError."""
        if not self._runtime.is_alive():
            raise self._translate_dead(AcpRuntimeDead("Runtime is not alive"))

    @property
    def backend(self) -> str:
        """ACP backend identifier, delegated to the runtime that serves it.

        Not a constant: this provider fronts whichever backend ``AcpRuntime``
        spawned, and it replaces the placeholder ``AcpClient`` on
        ``AcpProvider._client`` once startup completes — so it is the only
        remaining place a consumer can read the backend back off a started
        provider. Reporting kiro unconditionally would persist every KAS
        session under the kiro label.
        """
        return self._runtime.acp_backend

    @property
    def capabilities(self) -> SessionCapabilities:
        """Same answer as ``AcpProvider.capabilities``, for the bare shared-runtime
        shape (a task run's session, a sub-agent sharing its parent's runtime)."""
        return capabilities_for(self.backend)

    def settings_withheld_cause(self) -> str:
        """Why Crew's MCP tools are withheld from this session, or ``""``.

        A claude session on the shared runtime keeps the per-chat client's answer
        on its own harness state (``ClaudeSharedSession``); every other session
        has none and reads ``""``, as ``LLMProvider`` does.
        """
        return self._harness_state_text("settings_withheld_cause")

    def settings_withheld_reason(self, *, with_fix: bool = False) -> str:
        """The clause for that withholding, off the same harness state, or ``""``."""
        return self._harness_state_text("settings_withheld_reason", with_fix=with_fix)

    def _harness_state_text(self, name: str, **kwargs: Any) -> str:
        """The str this session's harness state answers to *name*, or ``""``."""
        handle = self._handle
        states = getattr(self._runtime, "_session_harness_states", None) or {}
        read = getattr(states.get(handle.session_id) if handle else None, name, None)
        value = read(**kwargs) if callable(read) else ""
        return value if isinstance(value, str) else ""

    def advertised_commands(self) -> list[dict[str, str]]:
        """The commands this session's ``available_commands_update`` last listed.

        Kept on the session's own harness state on a claude session of the shared
        runtime (``ClaudeHarness.take_session_frame``), and on a KAS session's handle
        (``session_handle_kas``), as the per-chat client keeps them; else empty.
        """
        handle = self._handle
        states = getattr(self._runtime, "_session_harness_states", None) or {}
        state = states.get(handle.session_id) if handle else None
        read = getattr(state if state is not None else handle, "advertised_commands", None)
        value = read() if callable(read) else []
        return list(value) if isinstance(value, list) else []

    def effective_spec_declares_zero_tools(self, *, authored_before_spawn: bool = False) -> bool:
        """``AcpClient.effective_spec_declares_zero_tools``, judged on the runtime serving this session.

        The runtime carries the agent, work directory and native skill projection
        that function reads. Blocking; async callers use ``asyncio.to_thread``.
        """
        from kiro_crew.acp.client_mcp_array import effective_spec_declares_zero_tools

        return effective_spec_declares_zero_tools(
            cast(Any, self._runtime), authored_before_spawn=authored_before_spawn
        )

    @property
    def manual_compact_unsupported_backend(self) -> str | None:
        """Backend id when a manual ``/compact`` cannot be served, else ``None``.

        Same ``ACP_BACKENDS_COMPACT`` membership answer as
        ``AcpProvider.manual_compact_unsupported_backend``, for the
        bare shared-subagent shape that is handed out without the
        ``AcpProvider`` wrapper.
        """
        backend = self.backend
        if not isinstance(backend, str) or backend in ACP_BACKENDS_COMPACT:
            return None
        return backend

    @property
    def compaction_self_managed(self) -> bool:
        """Same membership answer as ``AcpProvider.compaction_self_managed``, for
        the bare shared-subagent shape handed out without the wrapper."""
        backend = self.backend
        if not isinstance(backend, str):
            return True
        return backend in ACP_BACKENDS_COMPACT or backend in ACP_BACKENDS_HARNESS_MANAGED

    @property
    def harness_managed_compaction_backend(self) -> str | None:
        """Same membership answer as
        ``AcpProvider.harness_managed_compaction_backend``, for the bare
        shared-subagent shape handed out without the wrapper."""
        backend = self.backend
        if not isinstance(backend, str) or backend not in ACP_BACKENDS_HARNESS_MANAGED:
            return None
        return backend

    @property
    def harness_compact_verb_advertised(self) -> bool:
        """Whether the KAS engine serving this session listed its compaction verb.

        Identity is positive: only a KAS session asks its handle
        (``AcpSessionHandle._kas_compact_advertised``, which fails closed on a
        missing ``initialize`` record). Every other backend answers ``False``, the
        ABC default. Only a literal ``True`` passes, so a mocked handle never
        reads as advertised.
        """
        if self.backend == ACP_BACKEND_KAS:
            probe = getattr(self._handle, "_kas_compact_advertised", None)
            return callable(probe) and probe() is True
        return False

    @property
    def compaction_unmanaged_backend(self) -> str | None:
        """Backend id when neither Crew nor the harness compacts, else ``None``.

        Same ``ACP_BACKENDS_CONTEXT_RECYCLE`` membership answer as
        ``AcpProvider.compaction_unmanaged_backend``, for the bare
        shared-subagent shape that is handed out without the ``AcpProvider``
        wrapper.
        """
        backend = self.backend
        if not isinstance(backend, str) or backend not in ACP_BACKENDS_CONTEXT_RECYCLE:
            return None
        return backend

    @property
    def uses_kiro_identity_store(self) -> bool:
        """True when this provider's child signs in from kiro-cli's own store.

        Membership in ``backends_retired_by_host_logout()`` (harness-parity
        H5/H14), read off the runtime's backend for the same reason
        :attr:`backend` is: this provider fronts whichever backend the runtime
        spawned.
        """
        # A KAS machine-mode process reads a host token file instead
        # (``agent_sdk/kas_machine.py``), so a personal sign-out does not retire it.
        from kiro_crew.agent_sdk.kas_machine import runs_machine_auth

        return self._runtime.acp_backend in host_auth.backends_retired_by_host_logout() and not (
            runs_machine_auth(self._runtime)
        )

    def has_active_turn(self) -> bool:
        """True if a prompt turn is currently in progress.

        A METHOD (not a property) to match AcpClient.has_active_turn — every
        caller (AcpProvider.cancel, chat_handlers) invokes it with parens, so a
        @property here raised `TypeError: 'bool' object is not callable` on the
        kiro path.
        """
        return self._handle.is_turn_active

    def has_unfinished_turn(self) -> bool:
        """True if the native turn has not reached its done boundary —
        INDEPENDENT of cancel state (unlike :meth:`has_active_turn`).

        Parity with ``AcpClient.has_unfinished_turn``: reports a
        cancelled-but-not-yet-acked turn as still unfinished so the shutdown
        drain waits for its ack before the shared runtime is killed. Delegates
        to the handle's ``has_unfinished_turn`` (which omits the cancelled
        exclusion that ``is_turn_active`` applies).
        """
        return self._handle.has_unfinished_turn

    # A turn the handle does not track: ``kiro_crew.acp.session_provider_untracked``.
    native_turn_running = _sp_untracked.native_turn_running
    cancel_untracked_turn = _sp_untracked.cancel_untracked_turn

    async def wait_turn_done(self, timeout: float = 30.0) -> str:
        """Wait for the current turn to finish; return its stop_reason (str) or
        raise asyncio.TimeoutError.

        MUST match AcpClient.wait_turn_done's contract (str, not bool): the
        shared AcpProvider.cancel() checks `reason in (CANCELLED, END_TURN)` and
        catches asyncio.TimeoutError. Returning the handle's bool made that
        check always False → cancel always reported "timeout" → a spurious hard
        kill of the SHARED runtime (killing co-tenant sessions).
        """
        done = await self._handle.wait_turn_done(timeout=timeout)
        if not done:
            raise asyncio.TimeoutError()
        # The unresponsive-cancel terminal is reported as itself, which
        # AcpProvider.cancel() reads as a timeout: the agent never answered the
        # cancel and may still be running the turn, so the Stop must escalate.
        if self._handle.cancel_went_unacked:
            return STOP_REASON_CANCEL_UNACKED
        # The other synthetic terminals (tool-interrupted / stale) set _turn_done
        # WITHOUT a stopReason, leaving _last_stop_reason "". Returning "" makes
        # AcpProvider.cancel()'s `reason in (CANCELLED, END_TURN)` check False → it
        # reports a timeout → spurious HARD KILL of the SHARED runtime (killing
        # co-tenant sessions). Treat a done-but-empty turn as a benign END_TURN.
        return self._handle._last_stop_reason or STOP_REASON_END_TURN

    def is_responsive(self, stale_threshold: float = 600.0) -> bool:
        """True if runtime is alive AND has had activity within threshold."""
        return self._handle.is_responsive(stale_threshold)

    async def cancel_session(self, grace_secs: float = 0.0) -> None:
        """Cancel the current session turn (alias for cancel()).

        Accepts grace_secs for signature parity with AcpClient.cancel_session —
        AcpProvider.cancel() calls this with grace_secs=wait_ack_timeout, so
        omitting it raised TypeError on every kiro-path cancel.

        MUST NOT raise, matching AcpClient.cancel_session's swallow-all contract:
        AcpProvider.cancel() only catches AcpError, so a raised AcpRuntimeDead
        (from handle.cancel() -> runtime.send_notification() when the runtime
        died mid-turn) would escape to session.stop_turn() and crash the stop
        handler (500). handle.cancel() records _cancelled BEFORE the
        notification, so the turn still terminates via the grace path / queue
        poison even when the notification fails.
        """
        try:
            await self._handle.cancel(grace_secs=grace_secs)
        except Exception:
            logger.debug(
                "AcpSessionProvider.cancel_session: cancel notification failed "
                "(runtime may be dead); cancel state already recorded",
                exc_info=True,
            )

    # ── Commands & Config ──

    async def send_command(self, command: str, args: dict[str, Any] | None = None) -> str:
        """Execute a kiro slash command. Returns response text."""
        return await self._guarded(self._handle.send_command(command, args))

    async def command_result(self, command: str) -> dict[str, Any]:
        """Execute a native kiro command and return its structured result."""
        return await self._guarded(self._handle.command_result(command))

    async def set_config_option(self, config_id: str, value: str) -> None:
        """Set a session config option (e.g. effort level)."""
        await self._guarded(self._handle.set_config_option(config_id, value))

    async def compact(self, context: str = "") -> None:
        """Trigger context compaction.

        While an earlier compaction status is unresolved, this sends nothing
        and the next :meth:`wait_for_compaction` returns one ``failed`` result.
        """
        if stale_compaction.refuse_provider_compaction(self):
            return
        self.essential_delivery.invalidate()
        await self._guarded(self._handle.compact(context))

    async def wait_for_compaction(
        self, timeout: float = COMPACT_WAIT_TIMEOUT_SECS
    ) -> dict[str, str]:
        """Wait for compaction completed/failed event, or return a refused compact's result."""
        refusal = stale_compaction.take_provider_compaction_refusal(self)
        if refusal is not None:
            return refusal
        return await self._guarded(self._handle.wait_for_compaction(timeout))

    async def _drain_post_compaction_metadata(self) -> None:
        """Grace-drain for kiro's post-compaction metadata (delegates to the
        handle). Called by ``AcpProvider.wait_for_compaction`` on its cached
        mid-turn result so the shared-runtime path reports real numbers."""
        await self._guarded(self._handle._drain_post_compaction_metadata())

    # ── Model & Effort ──

    async def set_model(self, model_id: str) -> None:
        """Switch the active model.

        An explicit pick the account cannot run is REFUSED here rather than
        silently downgraded (the opposite of the spawn path in ``providers.acp``,
        which withholds an inherited default): the user asked for this exact
        model, so reporting success while running another one would be a lie.
        Raises :class:`AcpModelUnavailable` so the caller surfaces it as a user
        error instead of recovering with a session reset — a reset here would
        destroy the live conversation and still land on a different model.

        A refusal is never issued on the session-init snapshot alone. That
        snapshot is one answer, captured at one instant, and a lookup racing a
        token refresh can answer with the default tier — freezing a
        false "not entitled" verdict into the session for its whole life. So a
        would-be refusal first revalidates against a fresh backend probe
        (:meth:`AcpSessionHandle.refresh_available_models`) and only stands if
        the fresh answer ALSO lacks the model. A failed probe keeps the stale
        verdict (fail-safe: no evidence, no entitlement granted).
        """
        advertised = advertised_model_ids(self._handle.available_models)
        if model_is_unusable(model_id, advertised):
            # A pair-id harness (e.g. codex-acp) stores a pin in its BARE
            # spelling while the advertised rows carry a ``[effort]`` suffix, so
            # the bare id reads as unadvertised here even though it is the exact
            # spelling the harness's config-option write accepts. Ask the
            # backend-aware resolver: a non-empty answer means this pin resolves
            # to a real served model for this backend, so it is usable — let the
            # handle do the wire translation rather than hard-killing a provider
            # on a pin the harness routinely stores. Only refuse when the
            # resolver also finds nothing, after a fresh probe.
            if not resolve_pin_spelling_on(model_id, advertised, backend=self.backend):
                # A user's explicit pick must earn a FRESH probe, not be refused
                # on a recent no-evidence failure the picker read path may have
                # cached (force=True skips the failure/empty attempt-clock replay).
                fresh = advertised_model_ids(
                    await self._guarded(self._handle.refresh_available_models(force=True))
                )
                if not resolve_pin_spelling_on(
                    model_id, fresh, backend=self.backend
                ) and model_is_unusable(model_id, fresh or advertised):
                    raise AcpModelUnavailable(model_id, fresh or advertised, backend=self.backend)
        await self._guarded(self._handle.set_model(model_id))

    async def set_mode(self, agent_name: str) -> None:
        """Switch the active agent via session/set_mode."""
        await self._guarded(self._handle.set_mode(agent_name))

    # ── State (mirrors AcpClient properties/attributes) ──

    @property
    def _model(self) -> str:
        """Current model name (AcpClient-compatible attribute)."""
        return self._handle.model

    @_model.setter
    def _model(self, value: str) -> None:
        """Set model name (AcpClient-compatible attribute)."""
        self._handle._model = value

    @property
    def model_pin_refused(self) -> str:
        """The model a non-strict push was refused on — see the handle's field."""
        return self._handle.model_pin_refused

    @model_pin_refused.setter
    def model_pin_refused(self, value: str) -> None:
        """Record a refusal decided above the handle (AcpClient-compatible attribute)."""
        self._handle.model_pin_refused = value

    @property
    def model_pin_partial(self) -> str:
        """The bare model a pair pin landed as — see the handle's field."""
        return self._handle.model_pin_partial

    @property
    def served_model(self) -> str:
        """Backend-resolved model id serving this session (``""`` until known).

        Public delegation to :attr:`AcpSessionHandle.served_model` — covers
        both the explicit ``set_model`` path and the backend-default path
        (``currentModelId``), unlike ``_model`` which only reflects the
        former.
        """
        return self._handle.served_model

    @property
    def agent_version(self) -> str:
        """The version the backing process runs — see :attr:`AcpSessionHandle.agent_version`."""
        return self._handle.agent_version

    @property
    def initialize_result(self) -> dict:
        """The backing process's ``initialize`` result — see :attr:`AcpSessionHandle.initialize_result`."""
        return self._handle.initialize_result

    @property
    def _session_id(self) -> str:
        """Session ID (AcpClient-compatible attribute)."""
        return self._handle.session_id

    @property
    def _work_dir(self) -> Path:
        """Working directory (AcpClient-compatible attribute)."""
        return self._runtime._work_dir

    @property
    def cwd(self) -> str:
        """The directory THIS session is bound to, not the runtime's.

        Overrides the ``LLMProvider`` default ("") so reuse validation reads the real
        path through the public capability rather than probing a private attribute.
        Reads it off the HANDLE: a shared runtime carries sessions opened against
        different projects, so answering with the runtime's own directory would report a
        workspace this session never bound, and reuse validation would evict a live
        session -- losing its conversation -- for failing to be somewhere it never was.
        Falls back to the runtime for a handle predating the record, which is the
        single-session case where the two agree anyway.
        """
        return str(getattr(self._handle, "_bound_cwd", "") or self._work_dir)

    @property
    def _permission_mode(self) -> str:
        """Permission mode — always empty for kiro (no CC permission modes)."""
        return ""

    @_permission_mode.setter
    def _permission_mode(self, value: str) -> None:
        """No-op setter — kiro has no permission modes."""

    @property
    def acp_config_options(self) -> list[dict[str, Any]]:
        """Config options reported by ACP."""
        return self._handle.config_options

    @property
    def _raw_sdk(self) -> Any:
        """The handle's background-task state (``acp.raw_sdk_tasks``), which the
        dashboard reads through the slot's client."""
        return self._handle._raw_sdk

    def available_models(self) -> list[dict[str, str]]:
        """Models advertised by the backend."""
        return self._handle.available_models

    async def refresh_available_models(self) -> list[dict[str, str]]:
        """A fresh advertised-model answer for this session (AcpClient-compatible).

        Forced, as :meth:`set_model`'s revalidation is: it is asked before a
        named model is refused, so a recent failed probe is not replayed.
        """
        return await self._guarded(self._handle.refresh_available_models(force=True))

    async def maybe_refresh_available_models(self, catalog_ids: list[str]) -> list[dict[str, str]]:
        """Revalidate the advertised-model snapshot on the read path.

        The read-path counterpart to the refresh-before-refuse in
        :meth:`set_model`: the dashboard picker filter narrows the catalog
        through this session's snapshot, and an unconfirmed startup-race snapshot
        would hide models the account actually has with no explicit pick to
        trigger the refusal-path heal. Delegates the staleness decision and the
        single-flight probe to
        :meth:`AcpSessionHandle.maybe_refresh_available_models`, and propagates
        its contract: on the read deadline it raises
        :class:`~kiro_crew.acp.session_handle.EntitlementRevalidating` (the probe
        keeps running); on a probe FAILURE it returns the current snapshot (fail
        open).
        """
        return await self._guarded(self._handle.maybe_refresh_available_models(catalog_ids))

    def pop_pending_oauth_requests(self) -> list[dict[str, str]]:
        """Drain OAuth requests captured while the shared session initialized."""
        return self._handle.pop_pending_oauth_requests()

    def mcp_session_report(self) -> McpSessionReport:
        """This session's MCP registration report."""
        return self._handle.mcp_session_report()

    async def wait_for_declared_mcp(
        self, timeout: float, skip: tuple[str, ...] = ()
    ) -> tuple[str, ...]:
        """Hold the first prompt until the spec's servers report (see the handle)."""
        return await self._handle.wait_for_declared_mcp(timeout, skip)

    def get_valid_effort_levels(self) -> list[str]:
        """Valid effort levels from config options."""
        return self._handle.get_valid_effort_levels()

    def supports_config_option(self, config_id: str) -> bool:
        """Whether the session advertised a config option with this id."""
        return self._handle.supports_config_option(config_id)

    def supports_permission_mode(self, mode: str) -> bool:
        """Whether the session supports a CC permission mode. Always False for kiro."""
        return False

    async def set_permission_mode(self, mode: str) -> None:
        """No-op — kiro has no Claude backend permission modes."""

    @property
    def last_prompt_stats(self):
        """Per-turn statistics (context usage, credits, etc.)."""
        return self._handle.last_prompt_stats

    @property
    def last_compaction_transient(self) -> bool:
        """Whether that failure is worth retrying (from the live session handle).

        Coerced to a real ``bool`` because the consumer compares against
        ``True`` — a truthy stand-in must not read as a verdict.
        """
        return getattr(self._handle, "last_compaction_transient", False) is True

    @property
    def last_infra_error(self) -> InfraError | None:
        """The live session handle's L1 verdict — read THROUGH, never cached.

        The handle clears it at turn start and overwrites it on every later tool
        result, so a copy stored here would keep serving a spent verdict after a
        success or an empty output. Deliberately NOT the
        ``child_fidelity_aware`` shape (stored then re-applied): that one exists
        only because the placeholder client is discarded, and an InfraError
        belongs to one tool result and cannot be re-applied to another.

        ``isinstance``, not truthiness: a stand-in handle that auto-creates
        attributes must not read as a verdict.
        """
        err = getattr(self._handle, "last_infra_error", None)
        return err if isinstance(err, InfraError) else None

    @property
    def undelivered_host_refusals(self) -> tuple[tuple[str, str, str], ...]:
        """The live handle's refusals of this turn that no steer delivered, read THROUGH.

        A copy, so no consumer can add to or clear the handle's record. Anything but
        the handle's list (a stand-in that auto-creates attributes) reads as none.
        """
        refusals = getattr(self._handle, "undelivered_host_refusals", None)
        return tuple(refusals) if isinstance(refusals, list) else ()

    # ── Streaming (AcpClient-compatible method name) ──

    def stream_events(
        self, message: str, timeout: float | None = None, *, allow_image: bool = True
    ) -> AsyncIterator[LLMEvent]:
        """Send a prompt and yield events. AcpClient-compatible name for stream().

        Delegates to stream() (NOT self._handle.prompt() directly) so it
        inherits the AcpRuntimeDead -> AcpProcessDied / AcpAuthRequired
        translation. Returning the raw handle iterator let AcpRuntimeDead (an
        AcpRuntimeError, not an AcpError) escape chat_runner's handlers on a
        runtime death at prompt start -> unhandled crash instead of retry/login.
        """
        if timeout is None:
            return self.stream(message, allow_image=allow_image)
        return self.stream(message, timeout=timeout, allow_image=allow_image)

    @property
    def resumed(self) -> bool:
        """Whether the session was restored via session/load."""
        return self._resumed_flag

    @resumed.setter
    def resumed(self, value: bool) -> None:
        self._resumed_flag = value

    def set_resume_session_id(self, sid: str) -> None:
        """Store a session ID for future resume via session/load."""
        self._resume_session_id = sid

    # NOTE: no load_session() here. Resume is performed once, up front, by
    # AcpProvider._start_kiro_runtime via AcpRuntime.load_session() (direct
    # session/load under the transcript's original sid). A per-provider resume
    # method would re-introduce the mismatched-sid load that killed the runtime.

    # ── PID (for orphan tracking) ──

    @property
    def _pid(self) -> int | None:
        """PID of the runtime process."""
        return self._runtime.pid

    @property
    def _child_pids(self) -> dict[int, Any]:
        """Child PIDs of the runtime (for process sweep)."""
        return getattr(self._runtime, "_child_pids", {})

    @property
    def _start_time(self) -> int | None:
        """Process start time (for PID recycle detection)."""
        return getattr(self._runtime, "_start_time", None)

    @property
    def _mcp_gateway_socket(self) -> str | None:
        """The runtime's gatewayd socket, read beside ``_pid`` for the abort push.

        ``LLMProvider.runtime_abort_target`` reads ``_client._pid`` and
        ``_client._mcp_gateway_socket``. After startup the provider's client is
        this object, so without this property the socket read ``None`` and a hard
        stop skipped the abort, leaving in-flight pooled tool calls running.
        """
        return getattr(self._runtime, "_mcp_gateway_socket", None)

    async def refresh_process_tree(self) -> None:
        """Record descendants the runtime started since its last snapshot, before a teardown.

        The kill handle reads ``_child_pids`` through this provider from the
        runtime (above), so the refresh is the runtime's: its own guarded walk,
        which verifies the root before and after and writes before it publishes.
        """
        await self._runtime.refresh_process_tree()
