"""What a dashboard turn does to its chat's live session before its claim.

:func:`_settle_live_session` holds those steps in the turn's order: a model pick the
chat owes is committed, a session started on another model than the one the chat
inherits, on another harness or on another agent gets the session reset, a live Kiro
Agent session whose workflows value disagrees with the switch is sent it again, a model
pick deferred from a running turn lands, the owed reset is consumed, a session on a
previous Kiro account is retired, the chat of a goal agent or dispatched worker over
its context mark is trimmed, a session whose agent batch auto-approves what a
PreToolUse hook now covers is reset, and so, for a person's turn, is a scheduled
run's ``cron:`` session that leaves out the folder agent's consented hooks. The turn
(``_turn_admit``) runs it under the chat's switch lock, before its claim, and so does
the Kiro Workflows launch route on an idle chat, so a run starts on the session the
chat's next turn keeps. While a turn holds or has reserved the chat, that route asks
:func:`_live_session_stale` instead, which reads the same checks and changes nothing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, NamedTuple

from kiro_crew.dashboard.chat_utils import _normalize_model, slot_history_key
from kiro_crew.requested_start_agent import requested_start_agent

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        DashboardState,
        KiroCrewConfig,
        _ChatSlot,
        effective_session_key,
        invalidate_stale_kas_session,
        logger,
        save_slot_off_loop,
    )
    from kiro_crew.dashboard.chat_turn.account_identity import _retire_sessions_on_identity_change
    from kiro_crew.dashboard.chat_turn.background_compaction import (
        _switch_background_compaction,
    )
    from kiro_crew.dashboard.chat_turn.context_cap import _cap_conductor_context
    from kiro_crew.dashboard.chat_turn.kas_workflow_turn import _follow_workflows_switch
    from kiro_crew.dashboard.chat_turn.model_fallback import (
        _inherited_default_model,
        _live_session_off_slot_agent,
        _live_session_off_slot_backend,
    )
    from kiro_crew.dashboard.chat_turn.session_reset import _consume_pending_reset
    from kiro_crew.dashboard.chat_turn.turn_admission import _subagents_pending


class _LiveSessionSettle(NamedTuple):
    """What :func:`_settle_live_session` found.

    ``default_model`` is the default a chat that pins no model inherits now (``""``
    when it pins one or every tier defers to the backend). ``projection`` is
    ``invalidate_stale_kas_session``'s answer for the live session (fresh, reset, or
    stale and held by another turn), or, when that is fresh, the same answer of the
    person's re-projection of a scheduled run's batch (:func:`_person_projection`).
    """

    default_model: str
    projection: str


async def _settle_live_session(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    cfg: KiroCrewConfig | None,
    *,
    kiro_agent: str | None,
    crew_alias: str,
    agent_model: str,
    is_slash: bool,
    person_projection: bool,
    require_binding: Callable[[], None],
    switch_background: bool = True,
    reads_agent_turn: bool = False,
) -> _LiveSessionSettle:
    """Settle *slot*'s live session before a claim of *session_key*, as the chat's turn does.

    The caller holds ``slot_switch_session_lock(session_key)``. *kiro_agent*,
    *crew_alias* and *agent_model* are the resolved bindings' agent, canonical crew
    identity and default model, *cfg* the loaded config (None when unreadable),
    *is_slash* whether the message is a slash command, and
    *person_projection* whether to reset a scheduled run's batch for a person here
    (:func:`_person_projection`): only the Kiro Workflows launch route asks, since a
    turn's claim re-projects the batch itself (``reproject_person_turn``).
    *require_binding* raises when the chat's bindings changed during the awaits; it
    runs after the Kiro account check, before the context cap. *switch_background*
    False skips the background compaction switch: a KAS workflow launch settles the
    chat's session to run on it, so a switch there would discard the session it is
    about to claim. *reads_agent_turn* True is a turn the agent started in this session
    (a background job's end): the model, project, context cap and compaction resets wait
    for the next turn.
    """
    slot.model = _normalize_model(slot.model or "") or ""
    # The default a slot that pins nothing inherits, kept OUT of `slot.model`:
    # that field is persisted and re-sent as a `set_model` override on every
    # resume, so an empty value means "inherit" and the slot follows a later
    # change to `agent.model` or to the agent's pin. Read from the session
    # layer's own resolver (see _inherited_default_model) only to tell
    # whether the live session still runs it; the turn's allocation is asked
    # for no model and resolves the ladder itself.
    default_model = await _chat_default_model(
        state,
        slot,
        session_key,
        kiro_agent=kiro_agent,
        crew_alias=crew_alias,
        agent_model=agent_model,
    )
    # The agent's turn lives in this session: a reset that can wait would lose it, and
    # nothing starts it again. Each owed one stays owed for the next turn. A session on
    # another harness or agent cannot wait, as this turn's hooks are the chat's agent's;
    # nor can an account that is gone or a batch a hook now covers, below.
    keeps_session = (
        reads_agent_turn
        and not _live_session_off_slot_backend(state, slot)
        and not _live_session_off_slot_agent(state, slot, kiro_agent or slot.agent)
    )
    # Commit a pending session_set_model pick before get_or_create reads
    # slot.model. The pick's authorization is re-checked in the same
    # synchronous step as the write; when the model changed, queue a reset
    # so the consume below cold-starts this turn on the new model, or, for a
    # background job's sake, the switch in place below.
    # circular import: session_control imports this package's modules at module level.
    from kiro_crew.dashboard.session_control import (
        apply_deferred_model_switch,
        apply_pending_model_pick,
        arm_model_switch_reset,
        owe_model_switch,
        prewarm_enabled_check,
    )

    if not keeps_session:
        if slot._pending_model_pick is not None:
            # Warms the config the pick's fence re-check reads, so the
            # synchronous gate below does no file IO on the loop.
            await prewarm_enabled_check()
        if apply_pending_model_pick(state, slot):
            owe_model_switch(state, slot)
            # The commit above is memory-only; persist it before the provider is
            # acquired, so a gateway exit mid-turn does not restore the old pin.
            # Awaiting here is safe: the gate and the write already happened in
            # one synchronous step. A refused save leaves the slot dirty for the
            # periodic flush.
            _pick_history_key = slot_history_key(slot)
            if not await save_slot_off_loop(
                state, slot, force=True, expected_history_key=_pick_history_key
            ):
                slot._dirty = True
    # A slot with no pick of its own follows a change to what it inherits: the
    # Bot's model when its Bot pins one, else the default (``default_model``,
    # non-empty only then). A settings write rebuilds the factory but leaves
    # live sessions alone, so the session this slot already holds can still be
    # on the previous model. Its allocation stamp says which model it was
    # started on; when that differs from what the slot inherits now, queue the
    # same reset a model pick queues. The consume below runs it with
    # ``skip_if_busy``, so a turn another surface is streaming on the session is
    # never cut: the flag stays armed and lands at a later consume. A chat's
    # empty stamp means its session was allocated with no model, on Auto, and it
    # takes the same reset. The stamp names only the start model, so a session
    # Auto or an in-place pick had already put on the inherited model restarts
    # once too, as one with a recorded start model does. An engine fallback
    # moves the live session without moving its stamp, so it triggers nothing
    # here: the session stays on the engine's model until its next fresh start.
    # A slot created on a harness, or a Bot's own chat, whose live session runs
    # another harness takes the same reset, and the claim after this starts it on
    # the chat's own. So does a slot whose live session runs another agent than
    # the turn resolved, so the chat runs on the agent it is set to.
    if not keeps_session and _live_session_off_chat(
        state, slot, default_model=default_model, agent_model=agent_model, kiro_agent=kiro_agent
    ):
        arm_model_switch_reset(state, slot)
    # A live Kiro Agent session whose workflows value disagrees with the switch, because
    # the call at the flip failed, is sent it again, so this turn runs with the switch's
    # value on the same session (or, when this call fails too, with the old one).
    await _follow_workflows_switch(state, session_key)
    # A model pick the picker took while a turn ran on this session, not yet
    # landed: normally the end of that turn lands it (``_end_turn_tail``), and
    # this is the backstop for a turn that ended without its tail or ran on a
    # sibling alias. Before the consume below, because landing it may ARM the
    # reset that consume spends. ``session_lock_held=True``: the caller already
    # holds ``slot_switch_session_lock(session_key)`` for its cold start, so the
    # helper must take only ``_model_pick_lock`` -- that lock is not reentrant,
    # and re-acquiring it here would hang the turn at session creation.
    if not keeps_session:
        await apply_deferred_model_switch(state, slot, session_lock_held=True)
    # Consume a deferred project-change reset queued while idle, before
    # get_or_create or we'd reuse the stale session for one turn. Safe even
    # though the dispatch lock (slot_switch_session_lock) is held here: reset()
    # does not take that lock, and driven from the gateway rather than from
    # inside the session's own process group it cannot self-kill its caller.
    if not keeps_session:
        await _consume_pending_reset(state, slot)
    # Same "before get_or_create or we reuse a stale session for one turn"
    # reasoning as the reset above, for a staleness the session map cannot
    # see: the child is alive and healthy, but the account it authenticated
    # as is gone. Retiring it here means the turn cold-starts on the current
    # account instead of running as the previous one.
    await _retire_sessions_on_identity_change(state)
    require_binding()
    # The conductor context cap, before the claim for the same reason as the two
    # above and after the binding check, so it reads the binding the turn runs on: a
    # goal conductor's or a Bot's KAS chat over its marks is trimmed, and the turn
    # starts a new session seeded from the transcript instead of re-sending it all.
    # *kiro_agent* names a Bot's chat whose session expired or a restart lost.
    capped = ""
    if not keeps_session:
        capped = await _cap_conductor_context(
            state, slot, session_key, cfg, is_slash=is_slash, kiro_agent=kiro_agent
        )
    # Background compaction, after the cap and for the same reason: a KAS chat whose
    # summary is ready and whose reading is past its switch line starts a new session
    # seeded with that summary. A chat the cap just trimmed has no session left to
    # switch; its summary is dropped at the next check, as it names another session.
    if switch_background and not keeps_session and capped != "trimmed":
        await _switch_background_compaction(state, slot, session_key, is_slash=is_slash)
    # A live KAS session whose registered agent batch auto-approves a capability a
    # PreToolUse hook now covers is reset: that batch withheld auto-approval only
    # for the hooks of its day, so a hook added since would never see such a call.
    # The claim after this resumes it with a fresh projection. A busy session is
    # left for its next turn.
    projection = await invalidate_stale_kas_session(
        state.sessions, session_key, kiro_agent or slot.agent or ""
    )
    # A person's launch on a `cron:` session a scheduled run started runs on a batch
    # with the folder agent's consented hooks. An idle one is reset here, before the
    # run starts; a busy one is the launch's no-session refusal.
    from kiro_crew.agent_sdk.spec_hooks import PROJECTION_FRESH

    if person_projection and projection == PROJECTION_FRESH:
        projection = await _person_projection(
            state, slot, session_key, kiro_agent or slot.agent or ""
        )
    return _LiveSessionSettle(default_model, projection)


async def _person_projection(
    state: DashboardState, slot: _ChatSlot, session_key: str, agent_id: str
) -> str:
    """Reset *session_key*'s idle session when a person's turn re-projects its batch.

    :func:`_person_reprojects` decides. The answers are ``invalidate_stale_kas_session``'s:
    fresh when nothing needs doing, reset, or busy when another turn holds the session
    or the reset failed. A reset drops what *slot* recorded about the session it ended.
    """
    from kiro_crew.agent_sdk.spec_hooks import PROJECTION_BUSY, PROJECTION_FRESH, PROJECTION_RESET

    provider = state.sessions.get_provider(session_key)
    if provider is None or not await _person_reprojects(state, session_key, provider, agent_id):
        return PROJECTION_FRESH
    logger.info("%s: re-projecting the scheduled run's session for a person's turn", session_key)
    try:
        reset = await state.sessions.reset(session_key, skip_if_busy=True)
    except Exception:  # noqa: BLE001 - the claim's re-projection still decides
        logger.warning("person re-projection reset for %s failed", session_key, exc_info=True)
        return PROJECTION_BUSY
    if not reset:
        return PROJECTION_BUSY
    slot.forget_session_model_state()
    return PROJECTION_RESET


async def _person_reprojects(
    state: DashboardState, session_key: str, provider: object, agent_id: str
) -> bool:
    """Whether a person's turn re-projects *provider*'s batch, a scheduled run's ``cron:`` one.

    ``kas_project_hooks.person_turn_reprojects``, with the chat's sub-agent work as the
    pending work that keeps the batch (``_subagents_pending``).
    """
    from kiro_crew.agent_sdk.kas_project_hooks import person_turn_reprojects

    return await person_turn_reprojects(
        provider, agent_id, lambda: _subagents_pending(state, session_key)
    )


async def _live_session_stale(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    *,
    kiro_agent: str | None,
    crew_alias: str,
    agent_model: str,
    is_person: bool,
) -> bool:
    """Whether :func:`_settle_live_session` would reset *slot*'s live session now; nothing changes.

    The settle's resets that no owed flag records: a session on another model than the
    chat inherits, on another harness or agent (:func:`_live_session_off_chat`), a
    session whose agent batch auto-approves what a PreToolUse hook now covers (the check
    ``invalidate_stale_kas_session`` acts on), and for a person (*is_person*) a
    scheduled run's batch :func:`_person_projection` resets. For a caller that may not
    reset a session a turn holds or has reserved; the arguments are the settle's.
    """
    from kiro_crew.agent_sdk.spec_hooks import hook_projection_stale

    default_model = await _chat_default_model(
        state,
        slot,
        session_key,
        kiro_agent=kiro_agent,
        crew_alias=crew_alias,
        agent_model=agent_model,
    )
    if _live_session_off_chat(
        state, slot, default_model=default_model, agent_model=agent_model, kiro_agent=kiro_agent
    ):
        return True
    provider = state.sessions.get_provider(session_key)
    if provider is None:
        return False
    agent_id = kiro_agent or slot.agent or ""
    if await hook_projection_stale(provider, agent_id):
        return True
    return is_person and await _person_reprojects(state, session_key, provider, agent_id)


async def _chat_default_model(
    state: DashboardState,
    slot: _ChatSlot,
    session_key: str,
    *,
    kiro_agent: str | None,
    crew_alias: str,
    agent_model: str,
) -> str:
    """The default *slot* inherits now, or ``""`` when it or its agent (*agent_model*) pins one."""
    if slot.model or agent_model:
        return ""
    return await _inherited_default_model(
        state.sessions,
        slot,
        session_key,
        agent=requested_start_agent(kiro_agent, None, slot.agent),
        crew_agent=crew_alias,
    )


def _live_session_off_chat(
    state: DashboardState,
    slot: _ChatSlot,
    *,
    default_model: str,
    agent_model: str,
    kiro_agent: str | None,
) -> bool:
    """Whether *slot*'s live session runs on another model, harness or agent than the chat names.

    The model is the one the chat inherits (*default_model*, else *agent_model* when the
    chat pins none) against the one the session's allocation stamp says it started on;
    an empty stamp is a session started on Auto, so it differs too. Each check that
    finds a difference logs it.
    """
    off = False
    inherited = default_model or ("" if slot.model else agent_model)
    if inherited:
        live_key = effective_session_key(slot)
        stamped = state.sessions.allocation_requested_model(live_key)
        if (
            isinstance(stamped, str)
            and stamped != inherited
            and state.sessions.get_provider(live_key) is not None
        ):
            logger.info(
                "Slot %s inherits %s but its live session started on %s; "
                "resetting it onto the new model",
                slot.key,
                inherited,
                stamped or "Auto",
            )
            off = True
    if _live_session_off_slot_backend(state, slot):
        off = True
    if _live_session_off_slot_agent(state, slot, kiro_agent or slot.agent):
        off = True
    return off
