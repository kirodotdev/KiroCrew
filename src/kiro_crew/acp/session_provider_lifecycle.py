"""The provider's runtime session: its start, its runtime lease, whether it is alive,
how a dead connection is translated, and its cancel.

Each function here is an ``AcpSessionProvider`` method: the class binds it by name,
so it reads and writes the provider's own state on the instance, and a patch of the
method on the class or on an instance reaches every caller. It logs under
``kiro_crew.acp.session_provider``.
"""

from __future__ import annotations

import logging
from typing import Any

from kiro_crew.acp import session_handle_lifecycle as _handle_lifecycle
from kiro_crew.acp.client import (
    AcpAuthRequired,
    AcpError,
    AcpProcessDied,
    registration_rate_limited_error,
    registration_throttle_line,
)
from kiro_crew.acp.runtime import (
    AcpRuntime,
    AcpRuntimeDead,
    AcpRuntimeError,
    AcpRuntimeStdinStalled,
)
from kiro_crew.acp.types import ACP_BACKEND_KIRO
from kiro_crew.agent_sdk import host_auth
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.providers.base import CancelOutcome
from kiro_crew.runtime_ownership import CHAT_RUNTIME_CAP, table

logger = logging.getLogger("kiro_crew.acp.session_provider")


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

    acquisition = await table().acquire(
        runtime,
        self._session_key,
        _already_spawned,
        cap=CHAT_RUNTIME_CAP,
    )
    self._runtime_lease = acquisition.lease


def set_delete_delay(self, seconds: float) -> None:
    """Keep this session's record for ``seconds`` after it ends, then delete it.

    Takes effect where the runtime can free a session and keep its record
    (``AcpSessionHandle.destroy``); elsewhere the session ends as before.
    Set by a workflow worker for its pooled conversations, and carried to the
    next one by :meth:`new_conversation`.
    """
    self._handle.delete_delay_secs = max(0.0, float(seconds))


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
    await table().release(lease)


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


async def cancel(self, *, wait_ack_timeout: float = 0.0) -> CancelOutcome:
    """Cancel the current turn."""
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


async def ensure_ready(self) -> None:
    """Verify the runtime is alive. No-op equivalent of AcpClient.ensure_ready().
    Raises within the AcpError hierarchy (AcpProcessDied / AcpAuthRequired) so
    callers that catch AcpError see it — NOT the raw AcpRuntimeError."""
    if not self._runtime.is_alive():
        raise self._translate_dead(AcpRuntimeDead("Runtime is not alive"))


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


async def refresh_process_tree(self) -> None:
    """Record descendants the runtime started since its last snapshot, before a teardown.

    The kill handle reads ``_child_pids`` through this provider from the
    runtime (above), so the refresh is the runtime's: its own guarded walk,
    which verifies the root before and after and writes before it publishes.
    """
    await self._runtime.refresh_process_tree()
