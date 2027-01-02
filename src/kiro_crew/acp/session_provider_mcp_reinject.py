"""Applying a dashboard MCP config change to a LIVE wire-projected session.

On a host in ``ACP_BACKENDS_MCP_WIRE_REINJECT`` (KAS) the session's MCP servers
travel inside the projected agent (``_meta.kiro.customAgents``) and the engine
registers that batch once, so no file watcher and no re-sent ``set_mode`` can
change a running session's set. What the engine does take -- measured, see the
set's own note in :mod:`kiro_crew.agent_sdk.backends_mcp` -- is ``session/close``
on the resident session, ``session/load`` of the SAME id carrying the new batch,
and ``session/set_mode``: it replays the conversation it kept and the next turn
runs with the new tools. ``AcpRuntime.load_session`` already performs the load
and activation with every guard the first load had (projection freshness, the
managed-stub hoist, the readiness wait, mode refusal), so re-injection is one
evict and one load, done at the session's own next turn boundary.

The dashboard writer marks the provider (:meth:`mark_mcp_config_changed`) in the
same breath as it skips the all-sessions reset; the mark is applied the next time
the provider is asked to run a turn (:meth:`apply_pending_mcp_reinjection`, called
from ``stream`` under the shared-turn claim, so no turn is in flight on the
session). Never mid-turn: ``session/close`` on a session with a running prompt
would cut it.

The close drops the engine's last hold on every MCP connection the session has,
so a re-inject restarts ALL its servers, and most writes change nothing a given
session carries. So the load is composed first and compared with the set the
session was sent (:mod:`kiro_crew.acp.mcp_projection_fingerprint`): when they
are equal nothing is closed or sent and the mark is spent; only a different set
closes the session and sends the load.

The close also stops every background job the session runs. So a set that only ADDS
servers waits while a job holds the session: the turn runs on the set it has, and the
first turn after the job and its wake applies the change. Any other difference is
applied at once, because it may take access away.

Each function here whose first parameter is ``self`` is an ``AcpSessionProvider``
method: the class binds it by name, so it reads and writes the provider's own
state on the instance, and a patch of the method on the class or on an instance
reaches every caller. The runtime side -- the record-keeping teardown scope and
the eviction -- is ``acp/runtime_session_registry.py``.

Instance fields written: ``_handle``, ``_mcp_reinject_pending``, ``_mcp_reinject_applying``.

Instance fields read: ``_channel_id``, ``_handle``, ``_runtime``, ``_session_key``,
``kas_memory_mode``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew.acp import kas_client_secret
from kiro_crew.acp.client import DEFAULT_MODEL, AcpError
from kiro_crew.acp.mcp_projection_fingerprint import McpProjectionUnchanged, only_adds_servers
from kiro_crew.acp.types import ACP_BACKENDS_MCP_WIRE_REINJECT, ACP_BACKENDS_MEMBER_DISPATCH
from kiro_crew.agent_sdk import background_tasks
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.acp.session_provider import AcpSessionProvider

#: The provider's logger: a re-injection is part of that session's story.
logger = logging.getLogger("kiro_crew.acp.session_provider")


def mcp_config_wire_reinject(self: AcpSessionProvider) -> bool:
    """Whether this LIVE session takes a re-sent projection at its next turn.

    Membership (harness-parity H6 -- opt-in per harness, never inferred) on a
    session that exists: this provider is constructed around a handle, so there
    is always a session to re-load. The placeholder client a session starts
    from is not this class and answers the ``LLMProvider`` default, False.
    """
    return self._runtime.acp_backend in ACP_BACKENDS_MCP_WIRE_REINJECT


def mark_mcp_config_changed(self: AcpSessionProvider) -> None:
    """Note that this session's projection is behind the MCP config on disk.

    A flag, applied at the next turn boundary. Kept on the PROVIDER rather than
    the handle because the apply replaces the handle. A second mark landing
    while one is pending collapses into it (the load reads the config as it is
    then, which covers both writes); one landing while an apply is already
    running survives that apply, because the apply consumes its mark before it
    awaits anything (:func:`apply_pending_mcp_reinjection`).
    """
    if not self.mcp_config_wire_reinject:
        # A host that does not re-inject is reset by the writer instead; a mark
        # left set here would make the first turn on it attempt a verb the host
        # was never measured to take.
        return
    self._mcp_reinject_pending = True


async def _keep_resident_session(
    self: AcpSessionProvider, old: Any, unchanged: McpProjectionUnchanged, waits: bool
) -> None:
    """Leave the session as it runs: the load it composed carries the set it was sent.

    *waits*: it carries added servers too, and a background job holds the session. The
    mark is set again, so the next turn asks once more, and no client secret is sent:
    one may belong to a server this session does not have yet.

    Nothing was sent, so the engine still holds the session and every MCP
    connection stays up. The composition still took holds on launch snapshots and
    pushed a claim for the token it minted; the holds go to this handle, released
    at its shutdown as a loaded handle's are, and the claim is pushed again for
    the token the running stubs carry. The session's own agent is active, so a
    confidential client whose earlier send failed is sent to it now; one the
    engine took is skipped (``kas_client_secret.deliver_prereg_clients``).
    """
    old.kas_launch_snapshots = [
        *getattr(old, "kas_launch_snapshots", []),
        *unchanged.launch_snapshots,
    ]
    try:
        self.reclaim()
    except Exception:
        logger.debug("re-injection: stub re-claim failed", exc_info=True)
    if waits:
        self._mcp_reinject_pending = True
        logger.info(
            "session %s: MCP servers added; applied once its background job ended",
            old.session_id,
        )
        return
    if unchanged.prereg_clients:
        await kas_client_secret.deliver_prereg_clients(
            self._runtime, old.session_id, unchanged.prereg_clients
        )
    logger.info(
        "session %s: MCP config changed, but not the set this session runs; kept as is",
        old.session_id,
    )


#: What KAS answers a ``session/load`` of an id whose ``session/close`` it is still
#: running. The close's own request budget (5 s) can end first, so the load is sent
#: into it. Lower-case, as the start path's lock markers are matched.
CLOSE_IN_PROGRESS_MARKER = "a close is in progress"

#: Session ids whose re-inject load timed out: their next start skips the native
#: load and opens a fresh session with the chat's history (:func:`take_load_timed_out`).
#: An id leaves when that start takes it, so the set holds only chats whose
#: re-inject failed and that have not started since.
_LOAD_TIMED_OUT_SIDS: set[str] = set()


def take_load_timed_out(session_id: str) -> bool:
    """Whether *session_id*'s re-inject load timed out; forgets it once asked.

    Read by the provider's start (``providers.acp_runtime_start``) before it tries
    the native load: one that just ran past its whole budget would run past it again
    and only delay the fresh session the start falls back to.
    """
    if session_id in _LOAD_TIMED_OUT_SIDS:
        _LOAD_TIMED_OUT_SIDS.discard(session_id)
        return True
    return False


def _timed_out(exc: BaseException) -> bool:
    """Whether *exc* is the ``session/load`` request itself running past its budget.

    ``load_session`` raises that timeout marked ``session_start_failed``
    (``runtime_session_load``, ``_session_start_stalled``). A timeout of a later step
    (the mode activation) is not marked, and its native load may well work.
    """
    from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout

    return (
        isinstance(exc, AcpRequestTimeout) and getattr(exc, "session_start_failed", False) is True
    )


async def _load_after_the_close(
    runtime: Any, sid: str, closed: Callable[[], bool], **kwargs: Any
) -> Any:
    """``runtime.load_session`` of *sid*, sent again while a close of it is in progress.

    Only after this apply sent the close (*closed*), and only for
    :data:`CLOSE_IN_PROGRESS_MARKER`; any other error is raised at once. The bound
    is the start path's own retry of a held session lock (its attempts and its
    doubling backoff, ``providers.acp_runtime_start``): it guards a close that never
    ends, and the load then fails like any other.
    """
    from kiro_crew.providers.acp_runtime_start import (  # the provider layer sits above
        _RESUME_BACKOFF_BASE_S,
        _RESUME_MAX_ATTEMPTS,
    )

    for attempt in range(_RESUME_MAX_ATTEMPTS):
        try:
            return await runtime.load_session("", sid, **kwargs)
        except McpProjectionUnchanged:
            raise
        except Exception as exc:
            if (
                not closed()
                or CLOSE_IN_PROGRESS_MARKER not in str(exc).lower()
                or attempt + 1 >= _RESUME_MAX_ATTEMPTS
            ):
                raise
            backoff = _RESUME_BACKOFF_BASE_S * (2**attempt)
            logger.info(
                "session %s: its close is still in progress; loading again in %.1f s",
                sid,
                backoff,
            )
            await asyncio.sleep(backoff)
    raise AssertionError("unreachable: the last attempt raises or returns")


async def _apply_pending_mcp_reinjection(self: AcpSessionProvider) -> None:
    """Re-send this session's projection if a config change is pending.

    Called under the shared-turn claim, before the prompt. No-op when nothing is
    pending. Otherwise ``AcpRuntime.load_session`` on the same id re-reads the
    agent spec, re-projects the batch, re-declares the broker stubs and
    activates the mode exactly as a resume does; the resident session is evicted
    (``session/close``, record kept) just before that load is sent. A session
    whose start recorded the set it was sent is evicted only when the composed
    load carries a different one: an equal one sends nothing and the session
    keeps running, its servers untouched (``_keep_resident_session``). A session
    with no recorded set is evicted before the load is composed. The returned handle replaces
    this provider's, and the session's gateway claim is re-pushed for the stubs
    the load relaunched.

    A load that only adds servers (``only_adds_servers``) while a background job holds
    the session (``background_tasks.provider_jobs_held``) sends nothing either, and its
    mark is set again: the close would stop the job. Any other change is applied now.

    The previous non-default model is re-applied, as ``new_conversation`` does:
    the engine restores the session's own model on load, but a slot pinned to a
    non-default one must not depend on that. It is the LAST step, after the
    handle swap, so a cancel during that round trip leaves a usable session.

    The mark is CONSUMED before the first await and never cleared after one: a
    write landing while the load runs marks the provider again, and that mark
    survives this apply, so the next boundary re-loads from the spec as it is
    then. A load the engine answers ``A close is in progress`` is sent again after
    the close it waits on, with the start path's lock backoff
    (``providers.acp_runtime_start``). When the load still fails:

    * nothing was closed yet (the compose raised before the close, so the new set
      is not known): the mark is set again and the turn is refused. The resident
      session must not run the old set, because the change may have taken access
      away (a server removed or muted, a tool turned off, a credential changed);
    * the session was closed: the mark is not set again, and an ``AcpError`` marked ``session_unknown`` is
      raised, so the turn's lost-session recovery starts this chat again
      (``llm_helpers.acp_error_is_session_not_found``) -- on a fresh session with
      the chat's history when the native load fails there too. A load that timed
      out here is not tried natively again (:func:`take_load_timed_out`).

    The load runs inside ``AcpRuntime.keep_record_on_teardown``: its failure arms
    (an activation refusal, a stale spec, a timed-out ``set_mode``) end the
    session through ``terminate_session``, whose KAS verb deletes the stored
    record -- the conversation this apply exists to keep. Inside the scope that
    teardown is the record-keeping eviction instead.
    """
    if not getattr(self, "_mcp_reinject_pending", False):
        return
    old = self._handle
    sid = old.session_id
    runtime = self._runtime
    if not runtime.is_alive():
        # The resident copy died with the process; the next start re-projects.
        self._mcp_reinject_pending = False
        return
    # Consumed here, before any await: see the docstring.
    self._mcp_reinject_pending = False
    agent = old.active_agent or runtime._agent or None
    logger.info(
        "session %s: MCP config changed; re-sending its projection before this turn",
        sid,
    )
    # The reload keeps the batch kind the session was projected for.
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_claim

    person = getattr(old, "kas_folder_hooks_projected", False) is True
    if runtime_fabric_on():
        # Before anything is closed: a chat whose agent now has the engine start MCP
        # servers itself leaves a shared engine, or has them held back on it.
        from kiro_crew.acp.engine_native_leave import settle_engine_native  # noqa: PLC0415

        await settle_engine_native(self, agent)
    # Whether this apply sent ``session/close``: after it the engine holds nothing
    # of the session, so a failed load cannot fall back to the resident copy.
    closed = False
    # Whether the composed set only adds servers and waits for a background job.
    waits = False
    started = time.monotonic()
    # What the resident session's start recorded for background jobs, which the load
    # rewrites as it composes: put back while that session runs on (kept or refused).
    jobs_before = background_tasks.session_jobs_record(self._session_key or "")
    if runtime_fabric_on():
        # So are the generations its servers were declared with, which its children take.
        from kiro_crew.acp import kas_mcp_session_scope  # noqa: PLC0415

        generations_before = kas_mcp_session_scope.owner_generations(self._session_key or "")
    try:
        # The same rule as the provider layer's ``_member_session_key``: a member
        # DM, or a Bot worker that conducts, on a dispatch-capable backend re-mounts
        # its dispatch server on load, and this load must carry what the first one
        # carried or the session loses its tools mid-conversation. A worker keeps the
        # mount only when its start took it (the old handle's
        # ``member_dispatch_mounted``) and its Bot's switch is still on: a re-inject
        # never mounts the kit on a worker that started plain, since only a real
        # start's first turn checks its approval mode against the Bot's Profile,
        # and a switch turned off reloads it plain. Resolved here because the
        # provider layer sits above this module, and inside the ``try`` because a
        # worker's answer reads its Bot's record off the loop: a cancel during that
        # read restores the consumed mark like any other exit below.
        member_session_key = ""
        if runtime.acp_backend in ACP_BACKENDS_MEMBER_DISPATCH and self._session_key:
            from kiro_crew.members import is_member_session_key, mounts_session_control

            if is_member_session_key(self._session_key) or (
                getattr(old, "member_dispatch_mounted", None) is True
                and await asyncio.to_thread(mounts_session_control, self._session_key)
            ):
                member_session_key = self._session_key
        # A session whose start recorded the set it was sent is evicted only once the
        # load is composed and carries a different one; any other is evicted first.
        recorded = getattr(old, "mcp_projection_fingerprint", "")
        comparable = isinstance(recorded, str) and bool(recorded)
        compare: dict[str, Any] = {}
        if comparable:

            async def _send_if_changed(fingerprint: str) -> bool:
                nonlocal closed, waits
                # Once closed, every later call of this hook (a fallback retry
                # recomposes the same load) sends: the engine holds nothing of the
                # closed session, whatever the retry composed.
                if closed:
                    return True
                if runtime_fabric_on():
                    from kiro_crew.acp.mcp_projection_fabric import (  # noqa: PLC0415
                        unless_grant_lost,
                    )

                    composed, stub_token = fingerprint, getattr(old, "stub_session_token", "")
                    fingerprint = unless_grant_lost(composed, recorded, stub_token)
                if fingerprint == recorded:
                    return False
                if background_tasks.provider_jobs_held(self) and only_adds_servers(
                    recorded, fingerprint
                ):
                    waits = True
                    return False
                # Cleared before the close: after it the engine holds nothing the
                # old handle records, so a load that then fails must not let a
                # later equal compose keep the closed session.
                old.mcp_projection_fingerprint = ""
                closed = True
                if runtime_fabric_on():
                    from kiro_crew.acp import kas_start_agent_fabric  # noqa: PLC0415 -- on only

                    parked = await kas_start_agent_fabric.park_before_close(
                        runtime, sid, recorded, composed, priority["start_priority"]
                    )
                    # On the hook: a load sent again while the close runs has the same one.
                    setattr(_send_if_changed, "parked", parked)
                await runtime.evict_session(sid)
                return True

            compare["before_send"] = _send_if_changed
        with runtime.keep_record_on_teardown(sid), person_turn_claim(person):
            if not comparable:
                closed = True
                await runtime.evict_session(sid)
            priority: dict[str, Any] = {}
            if runtime_fabric_on():
                # The turn's own priority: a person's turn waits on this load and
                # its grant, which a gatewayd restart's re-grant pass serves first.
                from kiro_crew import cpu_lane  # noqa: PLC0415

                priority["start_priority"] = cpu_lane.PRIORITY.get()
            try:
                new_handle = await _load_after_the_close(
                    runtime,
                    sid,
                    lambda: closed,
                    cwd=old._bound_cwd or None,
                    agent=agent,
                    crew_agent=old._crew_agent,
                    member_session_key=member_session_key,
                    session_key=self._session_key,
                    channel_id=self._channel_id or "",
                    kas_memory_mode=self.kas_memory_mode,
                    harness_options=self._harness_options,
                    **compare,
                    **priority,
                )
            except McpProjectionUnchanged as unchanged:
                background_tasks.restore_session_jobs(self._session_key or "", jobs_before)
                if runtime_fabric_on():
                    kas_mcp_session_scope.restore_owner_generations(
                        self._session_key or "", generations_before
                    )
                await _keep_resident_session(self, old, unchanged, waits)
                return
    except BaseException as exc:
        if not closed:
            background_tasks.restore_session_jobs(self._session_key or "", jobs_before)
        if runtime_fabric_on() and not closed:
            kas_mcp_session_scope.restore_owner_generations(
                self._session_key or "", generations_before
            )
            from kiro_crew.acp.front_upgrade_fabric import given_up  # noqa: PLC0415

            if given_up(old, exc):
                # A chat leaving its stubs: no config changed, so the set the session runs
                # is still the right one and the turn runs on it.
                if isinstance(exc, Exception):
                    return
                raise
        if not isinstance(exc, Exception):
            # A cancel is no verdict on the change: it is applied at the next boundary.
            self._mcp_reinject_pending = True
            raise
        timed_out = _timed_out(exc)
        logger.warning(
            "session %s: re-sending its projection failed after %.1f s (%s); %s",
            sid,
            time.monotonic() - started,
            "load timed out" if timed_out else type(exc).__name__,
            "the chat reconnects on a new session" if closed else "the change stays pending",
            exc_info=True,
        )
        if not closed:
            # The new set was never composed, so nothing shows the change only adds:
            # running the turn on the old set could call a server or tool the person
            # just turned off. Refused, and owed to the next turn.
            self._mcp_reinject_pending = True
            raise AcpError(
                "The MCP change could not be applied to this chat yet; "
                "send again, or restart the session to apply it."
            ) from exc
        # Not set again: after the close, a failure that repeated on every turn would
        # refuse them all; the lost-session recovery starts the chat from the spec.
        if timed_out:
            _LOAD_TIMED_OUT_SIDS.add(sid)
        lost = AcpError(
            "The MCP change could not be loaded into this chat, and its session was "
            "already closed for it; the chat reconnects on a new session."
        )
        lost.session_unknown = True
        raise lost from exc
    # The handle is swapped BEFORE anything else is awaited: the old one's queue is
    # unregistered, so a cancel landing between here and the model re-apply would
    # otherwise leave the provider prompting a session whose replies route to a
    # queue nobody reads. The per-session facts the load cannot read back off the
    # wire travel with the swap.
    new_handle.keep_transcript = old.keep_transcript
    new_handle.memory_mode = old.memory_mode
    # A task-runner or workflow session's delete delay (``released_sessions``): a new
    # handle defaults to 0, which would delete the record at once when it ends.
    new_handle.delete_delay_secs = getattr(old, "delete_delay_secs", 0.0)
    # Set by this turn's admission on the OLD handle before the apply ran; a new
    # handle defaults to the fail-closed False, which would auto-reject a routed
    # child permission request the dashboard can present.
    new_handle.child_fidelity_aware = old.child_fidelity_aware
    if runtime_fabric_on():
        # Set by the same admission: this turn can show a person what a server asks. A chat
        # is also loaded again with no config change (``front_upgrade_fabric``), and the
        # question after it must not be declined for that.
        new_handle.accepts_elicitation = getattr(old, "accepts_elicitation", False)
    # The keepalive route's mark: the registry holds this provider, not the handle.
    new_handle.keepalive_routed = getattr(old, "keepalive_routed", False) is True
    # The load restores the session's model; the mark that it was inherited, not
    # pinned, travels with it so a later fresh conversation re-applies it. One the
    # load itself re-applied (``ensure_served_default``) stands when the old had none.
    new_handle.inherited_model = getattr(old, "inherited_model", "") or getattr(
        new_handle, "inherited_model", ""
    )
    # Accumulated, not replaced: the old handle's KAS launch snapshots are this
    # session's too, and only this provider's shutdown removes them.
    new_handle.kas_launch_snapshots = [
        *getattr(old, "kas_launch_snapshots", []),
        *getattr(new_handle, "kas_launch_snapshots", []),
    ]
    # The same session: what the engine held before the reload it still holds.
    new_handle.holds_engine_state = bool(
        getattr(old, "holds_engine_state", True) or getattr(new_handle, "holds_engine_state", True)
    )
    self._handle = new_handle
    self._rewatch_agent_turns()
    self._install_mcp_consent_hook()
    # Whoever follows this session's MCP report follows the reloaded one, and is
    # told at once: the server set it describes has changed.
    old.mcp_session_report().hand_over(new_handle.mcp_session_report())
    # The load relaunched this session's stubs with a fresh token nothing has
    # named yet; claim it against the session this provider serves.
    try:
        self.reclaim()
    except Exception:
        logger.debug("re-injection: stub re-claim failed", exc_info=True)
    logger.info("session %s: projection re-sent; the new MCP set is live", sid)
    prior_model = old.model
    if isinstance(prior_model, str) and prior_model and prior_model != DEFAULT_MODEL:
        # Last, and after the swap, so a failure or a cancel here costs the pinned
        # model for this session (the engine restored its own) and nothing else.
        try:
            await new_handle.set_model(prior_model)
        except Exception:
            logger.warning(
                "session %s: re-applying model %s after re-injection failed; "
                "the session runs the model the engine restored",
                sid,
                prior_model,
                exc_info=True,
            )


async def apply_pending_mcp_reinjection(self: AcpSessionProvider) -> None:
    """:func:`_apply_pending_mcp_reinjection`, with ``_mcp_reinject_applying`` held
    True from the consumed mark until it returns or raises.

    The mark is consumed before the load's first await, but the slot keeps the old
    session's MCP report until the swap hands it over, so for that whole load the
    mark alone would say the old report is current. ``AcpProvider.mcp_reinject_pending``
    reads both, so a reader of a worker's report waits for the reloaded one.
    """
    if runtime_fabric_on():
        from kiro_crew.mcp_gateway import http_rule

        http_rule.hand_back_at_turn(self)
        from kiro_crew.acp import front_upgrade_fabric

        await front_upgrade_fabric.upgrade_at_turn(self)
        from kiro_crew.agent_sdk import grant_reinject_fabric

        grant_reinject_fabric.settle(self)
    if not getattr(self, "_mcp_reinject_pending", False):
        return
    self._mcp_reinject_applying = True
    try:
        await _apply_pending_mcp_reinjection(self)
    finally:
        self._mcp_reinject_applying = False
        if runtime_fabric_on():
            from kiro_crew.acp.engine_native_leave import loaded_again  # noqa: PLC0415

            loaded_again(self)
