"""A dashboard turn's Kiro Workflows steps: the phase once it holds its session
(``_turn_kas_workflows``), and the step before its claim that sends the switch again
to a live Kiro Agent session whose record disagrees with it (``_follow_workflows_switch``)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        DashboardState,
        KiroCrewConfig,
        kas_workflows_enabled,
        logger,
    )
    from kiro_crew.dashboard.chat_turn.kas_step_mode import (
        _kas_card_turn_reader,
        _kas_step_identity_reader,
        _kas_step_mode_reader,
        _kas_step_unattended_reader,
        _kas_turn_channel_reader,
        _kas_turn_job_wake_reader,
    )
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn, _Flow


def _on_kiro_agent(client: Any) -> bool:
    """Whether a chat's session provider *client* runs on a harness with Kiro Agent's engine.

    Reads the backend of the process the provider runs on, as the router's
    ``router_base.session_binding`` does, without loading a Kiro Workflows module,
    so a turn on another harness loads none.
    """
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_NATIVE_WORKFLOWS

    runtime = getattr(getattr(client, "client", None), "runtime", None)
    return getattr(runtime, "acp_backend", "") in ACP_BACKENDS_NATIVE_WORKFLOWS


def _session_has_workflows(session_key: str, client: Any) -> bool:
    """Whether *client*, the Kiro Agent session claimed under *session_key*, got the workflow tools.

    *session_key* is the turn's claimed key (``turn.session_key``), the one the session's
    start recorded its answer under; a result tab linked to another chat's session holds
    a slot key that names no session. Called only for a session on Kiro Agent, whose start
    loaded the module it reads.
    """
    from kiro_crew.kas_workflows.chat import has_kas_workflows

    return has_kas_workflows(session_key, client)


def _router_sent(turn: _ChatTurn) -> bool:
    """Whether the Kiro Workflows router sent *turn*'s message, rather than a person.

    True for a marker the router queued, whose queue entry carries ``DRAINS_ALONE_META``
    (the durable queue writes it to disk and restores it with the entry), and for one
    it started on an idle chat (``_router_marker``). A person's message carries neither,
    whatever its text, and the answer does not depend on what the router still holds.
    An entry a person edited (``edit_rev`` above 0, which the durable queue also keeps)
    is the person's: it keeps ``DRAINS_ALONE_META``, so it still drains alone.
    """
    from kiro_crew.dashboard.chat_utils_injected_rows import DRAINS_ALONE_META

    return turn._router_marker or any(
        (entry.get("meta") or {}).get(DRAINS_ALONE_META) is True
        and not (entry.get("edit_rev") or 0) > 0
        for entry in turn._queued_entries
    )


async def _turn_kas_workflows(
    turn: _ChatTurn,
    loaded_cfg: KiroCrewConfig | None,
    *,
    reconnect: bool,
    observes_run_parent: bool,
) -> _Flow | None:
    """Wire the claimed turn to the Kiro Workflows router; ``_Flow.END`` when it answered.

    A reconnect message, and an observe turn the router refuses, are answered here
    with a row and no prompt; a reconnect message reattaches only while
    ``agent.kas_workflows`` is on when it runs. Any other turn goes on (None), and while
    ``agent.kas_workflows`` is on an interrupted run of its chat is re-attached in
    the background. *reconnect* says the message is a reconnect message, and
    *observes_run_parent* that an observe turn reads a run on the session this claim
    created (both read by ``_turn_admit``, which reads a marker on another harness only
    when the router sent it, :func:`_router_sent`). An ordinary turn on another harness,
    and one on Kiro Agent while the switch is off and its session was started without
    the workflow tools, go on at once: they build no router and name no chat.
    """
    on_kiro_agent = _on_kiro_agent(turn.client)
    # The session's start read the switch again after *loaded_cfg* was read, so a
    # session it gave the workflow tools is named whatever *loaded_cfg* says.
    if not (
        reconnect
        or turn._kas_observe
        or (
            on_kiro_agent
            and (
                kas_workflows_enabled(loaded_cfg)
                or _session_has_workflows(turn.session_key, turn.client)
            )
        )
    ):
        return None
    # Not at module top, so the server import loads no router module (``_turn_admit``).
    from kiro_crew.kas_workflows.router import get_router as get_kas_workflow_router
    from kiro_crew.kas_workflows.router import observe_from_turn as observe_kas_workflow_from_turn
    from kiro_crew.kas_workflows.router import (
        reconnect_from_turn as reconnect_kas_workflow_from_turn,
    )
    from kiro_crew.kas_workflows.router_base import RunOrigin

    client = turn.client
    is_new = turn.is_new
    message = turn.message
    slot = turn.slot
    state = turn.state
    # Tells the router which chat this KAS session is and how to read the
    # chat's approval mode, agent and app, so the steps of a run the model starts
    # follow them, and whether channel content reached this turn when it starts one.
    # A chat on another harness has no Kiro Agent session to name.
    if on_kiro_agent:
        try:
            get_kas_workflow_router().note_chat_session(
                slot.key,
                client,
                _kas_step_mode_reader(state, slot),
                identity=_kas_step_identity_reader(slot),
                turn_channel=_kas_turn_channel_reader(slot),
                card_turn=_kas_card_turn_reader(slot),
                unattended=_kas_step_unattended_reader(slot),
                turn_job_wake=_kas_turn_job_wake_reader(slot),
            )
        except Exception:  # noqa: BLE001 -- never costs the turn
            logger.debug("KAS workflow chat not noted", exc_info=True)
    if reconnect:
        if kas_workflows_enabled(loaded_cfg):
            _reconnect_reply = await reconnect_kas_workflow_from_turn(slot.key, message, client)
        else:
            # The switch went off, or the backend changed, while the message
            # waited in the queue: the routes refuse a reconnect then, so the
            # message spends its token, reattaches and resumes nothing, and the
            # row is the routes' own answer.
            from kiro_crew.dashboard.handlers.kas_workflows import switched_off_text

            get_kas_workflow_router().spend_reconnect(slot.key, message)
            _reconnect_reply = switched_off_text(loaded_cfg)
        slot.append("assistant", _reconnect_reply or "", "msg msg-a")
        state.push_slots_update()
        return _Flow.END
    if turn._kas_observe:
        # The turn that reads a run's end inherits the run's origin; read before
        # the token is spent.
        _run_origin = get_kas_workflow_router().observe_from_channel(message)
        # A run this turn's model starts after a monitor's run is a monitor's too.
        if get_kas_workflow_router().observe_from_loop(message):
            turn._loop_opened = True
        # The teammates whose turn started the run: this turn runs their work, so each
        # call asks again whether they are still admitted (``contributors_admitted``).
        from kiro_crew.shared_crew.turn_sender import reached

        reached(slot, get_kas_workflow_router().observe_senders(message))
        _observe_refusal = observe_kas_workflow_from_turn(
            slot.key, message, client, is_new=is_new and not observes_run_parent
        )
        if _observe_refusal is not None:
            slot.append("assistant", _observe_refusal, "msg msg-a")
            state.push_slots_update()
            return _Flow.END
        if _run_origin is not RunOrigin.CHAT:
            # The turn's own calls and a run its model starts keep the
            # ``--approval yolo`` grant away, as the run's steps do, and neither
            # YOLO nor the owner's Trust answers a deny-rules override or a
            # confirm-only ask on it, nor passes one for a sub-agent it spawns
            # (readers: ``slot_ladder``'s comment on the field).
            slot._turn_run_from_channel = True
            # A run no mode answers for hands that on to one this turn starts.
            slot._turn_foreign_steered = _run_origin is RunOrigin.OUTSIDE
            from kiro_crew.dashboard.deny_override import mark_others_wrote, mark_wake_foreign

            # Nor does the wake of a job it starts (``background_tasks``).
            slot._wake_card_wrote = True
            mark_others_wrote(slot)
            mark_wake_foreign(slot)
    # An ordinary turn on a chat whose workflow run lost its Kiro Agent process
    # (a restart) re-attaches the run in the background; a no-op otherwise.
    # With the switch off an interrupted run stays parked, as the routes refuse
    # to resume it.
    if kas_workflows_enabled(loaded_cfg):
        try:
            get_kas_workflow_router().schedule_reattach(slot.key, client)
        except Exception:  # noqa: BLE001 -- never costs the turn
            logger.debug("KAS workflow reattach not scheduled", exc_info=True)
    return None


async def _follow_workflows_switch(state: DashboardState, session_key: str) -> None:
    """Send the switch again to *session_key*'s live Kiro Agent session when its record disagrees.

    The switch flip sends it to every running chat (``chat_switch.follow_switch``); a
    call that failed there is sent again here, before the turn's claim, so the turn
    runs with the switch's value, or with the old one when this call fails too
    (``chat_switch.follow_switch_for_turn``, which logs it). A chat on another harness
    returns at once and loads no Kiro Workflows module.
    """
    if not _on_kiro_agent(state.sessions.get_provider(session_key)):
        return
    from kiro_crew.kas_workflows.chat_switch import follow_switch_for_turn

    await follow_switch_for_turn(state, session_key)
