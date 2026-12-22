"""The KAS workflow router's step judgement: one identity, the chat turn's checks.

Every decision on a workflow step -- admission, a Trust or Trust reads
auto-approve, an "Always" grant's use, the mode-change sweep, a plan handoff and
a person's answer -- is made on ONE identity event, derived the way a chat turn
derives it for the same engine (:mod:`kiro_crew.kas_workflows.step_identity`),
and runs the checks a chat turn runs for it: the deny-rule screen on its command,
the title and tool-input screen, the tool gate (``HookManager.on_tool_call``),
the PreToolUse hooks and a moved Bot's held rules (:mod:`kiro_crew.kas_workflows.
policy`). An identity that cannot be derived refuses.

Each function here whose first parameter is ``self`` is a
:class:`~kiro_crew.kas_workflows.router.KasWorkflowRouter` method the class binds
by name. Nothing here redacts: every text that leaves is built in ``router.py``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Collection, Mapping, NamedTuple

from kiro_crew.kas_workflows import asks
from kiro_crew.kas_workflows import router_answers as _r_answers
from kiro_crew.kas_workflows import router_base, wire
from kiro_crew.kas_workflows.router_base import PendingApproval
from kiro_crew.kas_workflows.step_identity import with_chat_session_rules

if TYPE_CHECKING:
    from kiro_crew.kas_workflows.router import KasWorkflowRouter

logger = logging.getLogger("kiro_crew.kas_workflows.router")

_SESSION_UPDATE = "session/update"


def _observe_step_update(
    self: KasWorkflowRouter, method: str, params: Mapping[str, Any], runtime: Any = None
) -> None:
    """Feed a step session's ``session/update`` to its transcript and identity caches.

    A live ``turn_end`` also ends every ask the session made. On the reader loop.
    Only a frame from the runtime that drives that step (the one its
    ``node_start`` came on, as ``_claims_step`` requires of its requests) is
    read. The transcript also takes the frames of a step session the router is
    replaying (``router_reads.step_transcript``), which may be an earlier loop
    iteration's session the mirror does not name as its node's; the identity
    caches take only the sessions the mirror names.
    """
    if method != _SESSION_UPDATE or runtime is None:
        return
    session_id = params.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        return
    _note_card_run_call(self, session_id, params.get("update"))
    # The O(1) route check first: this runs on every chat's streamed chunk too.
    owner = self._step_runtime.get(session_id)
    if owner is None or owner() is None or owner() is not runtime():
        # A new step session's options come before the node_start that routes it.
        self._step_transcripts.note_early(session_id, params.get("update"), runtime)
        return
    step = self.mirror.run_for_step_session(session_id)
    update = params.get("update")
    _transcript_moved(self, self._step_transcripts.observe(session_id, update, step))
    _r_answers._end_turn_asks(self, session_id, update, runtime)
    if step is None:
        return
    # A turn_start here never clears a Stop: it may be the stopped turn's,
    # still buffered on the pipe (only Crew's re-drive clears it).
    self._step_calls.observe(session_id, update)


def _fresh_step_session(
    self: KasWorkflowRouter, method: str, params: Mapping[str, Any]
) -> str | None:
    """The step session a ``node_start`` names when no run the mirror holds knew it yet.

    Read before the mirror folds the notification in. Such a session was just
    created, so the frames that follow are its whole history; a session the
    mirror knew (a reply continuing it, a step resumed after a restart) has
    history this gateway may not hold.
    """
    if method != wire.NOTIFY_NODE_START:
        return None
    step = wire.as_str(params.get("sessionId"))
    if not step or step in self.mirror.step_session_ids():
        return None
    return step


def _open_step_transcript(
    self: KasWorkflowRouter, session_id: str | None, runtime: Any = None
) -> None:
    """Start the transcript of a step session :func:`_fresh_step_session` named, once routed.

    *runtime* is the process the ``node_start`` came on: the options it reported
    for the session before that (``StepTranscripts.note_early``) are its first
    model reading.
    """
    step = self.mirror.run_for_step_session(session_id) if session_id else None
    if session_id and step is not None:
        self._step_transcripts.open(session_id, step, complete=True, source=runtime)


def _note_step_ask(self: KasWorkflowRouter, session_id: str, params: Mapping[str, Any]) -> None:
    """Show the tool call a step's permission request names as waiting for an answer."""
    tool_call = params.get("toolCall")
    call_id = tool_call.get("toolCallId") if isinstance(tool_call, Mapping) else None
    if isinstance(call_id, str):
        _transcript_moved(self, self._step_transcripts.asked(session_id, call_id))


def _transcript_moved(self: KasWorkflowRouter, step: tuple[str, str] | None) -> None:
    """Tell the dashboard a step's transcript changed. Best effort, never blocks."""
    hook = self._hooks.transcript_changed
    if step is None or hook is None:
        return
    try:
        hook(step[0], step[1])
    except Exception:  # noqa: BLE001 -- a hook costs the signal, never the run
        logger.debug("KAS workflow transcript hook failed", exc_info=True)


def _identity_now(
    self: KasWorkflowRouter, params: Mapping[str, Any], *, plan: bool = False
) -> tuple[Any, str | None]:
    """The step's identity event from the caches as they stand: ``(event, refusal)``.

    Synchronous, so the router reads it in frame order, when the request
    arrives. A builder that raises refuses.
    """
    try:
        return self._identity(params, plan=plan)
    except Exception:  # noqa: BLE001 -- an identity that cannot be read refuses
        logger.warning("workflow step identity failed; rejecting", exc_info=True)
        return None, "the step's identity could not be read"


async def _step_refusal(
    self: KasWorkflowRouter,
    params: Mapping[str, Any] | None,
    owner: tuple[str, str],
    *,
    plan: bool = False,
    event: Any = None,
    fire_hooks: bool = True,
    identity: tuple[Any, str | None] | None = None,
) -> tuple[str | None, bool, Any, bool, bool, tuple[str, str] | None]:
    """Judge a step's request: ``(refusal, held, identity event, soft only, soft confirm, mode)``.

    A step of a run a Dashboard card's turn started, and any step while the switch
    is off, is refused before anything else (:func:`_run_refusal`). Then the
    identity (*identity*, read when the request arrived; else built here from the
    reader's caches, unless *event* is the one admission built), then the input
    screen, then the tool gate. A refusal rejects the request; ``held`` keeps it for
    a person, and ``soft only`` says only the question before a cloud command that
    cannot be undone holds it (``policy.StepGate.soft_only``), and ``soft confirm``
    says that question asks the person, whatever else holds it too
    (``policy.StepGate.soft_confirm``). A check that raises
    refuses. ``mode`` is the chat's mode (:func:`_run_mode`), read once after the
    gate's hooks have run: it decides whether that question holds the request
    (:func:`_soft_confirm_asks`), and the caller's grant and approval use it too.
    """
    refused = await _run_refusal(self, owner[0])
    if refused:
        return refused, False, event, False, False, None
    if event is None:
        if params is None:
            return "identity: the step's request was not kept", False, None, False, False, None
        event, why = identity if identity is not None else _identity_now(self, params, plan=plan)
        if event is None:
            return f"identity: {why}", False, None, False, False, None
    try:
        reason = await asyncio.to_thread(self._input_screen, event, params)
    except Exception:  # noqa: BLE001 -- a screen that cannot run refuses
        logger.warning("workflow step input screen failed; rejecting", exc_info=True)
        reason = "the tool-input screen could not run"
    if reason:
        return f"input screen: {reason}", False, event, False, False, None
    slot_key = self.slot_of(owner[0]) or ""
    step_session = (params or {}).get("sessionId")
    # Judged under the key the chat's own turn is judged under, not the slot name
    # the router's maps are keyed by.
    chat = _chat_identity(self, slot_key)
    provider = self._slot_provider.get(slot_key)
    try:
        # With what the chat's own session stamps on its agent's requests: the agent
        # file's limits only Kiro Crew's gate applies. On a copy, so a held step's
        # re-check reads the chat's session as it is then.
        judged = with_chat_session_rules(provider, event, params)
        verdict = await self._gate(
            judged,
            chat[2] if chat else "",
            provider=provider,
            agent=self.mirror.step_agent(*owner) or "",
            chat=chat[:2] if chat else None,
            step_session=step_session if isinstance(step_session, str) else "",
            fire_hooks=fire_hooks,
        )
    except Exception:  # noqa: BLE001 -- a gate that cannot run refuses
        logger.warning("workflow step tool gate failed; rejecting", exc_info=True)
        return "tool gate: the tool gate could not run", False, event, False, False, None
    if verdict.refusal:
        return f"tool gate: {verdict.refusal}", False, event, False, False, None
    mode = _run_mode(self, owner[0])
    asks = verdict.soft_confirm and _soft_confirm_asks(self, owner[0], mode)
    held = verdict.held and not (verdict.soft_only and not asks)
    return None, held, event, held and verdict.soft_only, asks, mode


def _soft_confirm_asks(
    self: KasWorkflowRouter, workflow_id: str, mode: tuple[str, str] | None
) -> bool:
    """Whether a step of *workflow_id* asks its person before a cloud command that cannot be undone.

    As the turn that started the run would ask (``tool_approval``'s soft confirm): yes
    unless nobody drives the chat (its unattended reader, an app's chat no person has
    opened), a monitor's self-wake turn started the run (kept with the run until
    Kiro Crew restarts, :class:`RunStart`), or *mode*, the request's one reading of
    :func:`_run_mode`, says a live YOLO reaches this run's steps (never for a run a
    job's wake turn with no YOLO started). A chat with no mode reader, or a reader
    that raises, asks.
    """
    slot_key = self.slot_of(workflow_id)
    reader = self._slot_mode.get(slot_key) if slot_key else None
    if reader is None:
        return True
    if _run_start(self, workflow_id).self_wake:
        return False
    unattended = self._slot_unattended.get(slot_key) if slot_key else None
    try:
        if unattended is not None and unattended() is True:
            return False
    except Exception:  # noqa: BLE001 -- an unreadable reader asks
        logger.debug("chat unattended state unreadable for %s", slot_key, exc_info=True)
        return True
    return mode is None or mode[1] != "yolo"


def _yolo_reaches_run(self: KasWorkflowRouter, workflow_id: str) -> bool:
    """Whether a live YOLO reaches *workflow_id*'s steps now (:func:`_run_mode`).

    False with no reader, or one that raises.
    """
    mode = _run_mode(self, workflow_id)
    return mode is not None and mode[1] == "yolo"


def _run_mode(self: KasWorkflowRouter, workflow_id: str) -> tuple[str, str] | None:
    """The ``(mode, reason)`` *workflow_id*'s steps are judged under now; None when unreadable.

    The chat's mode reader, with the run's kept origin, so a run channel content
    started and a run whose origin was not kept get no CLI-only YOLO. Normal for a run
    a background job's wake turn with no Trust or YOLO started (:class:`RunStart`), so
    its steps get neither. None with no reader, or one that raises.
    """
    slot_key = self.slot_of(workflow_id)
    reader = self._slot_mode.get(slot_key) if slot_key else None
    if reader is None:
        return None
    start = _run_start(self, workflow_id)
    if start.job_wake:
        return router_base.MODE_NORMAL, ""
    try:
        return reader(start.from_channel)
    except Exception:  # noqa: BLE001 -- an unreadable mode asks
        logger.debug("chat approval mode unreadable for %s", slot_key, exc_info=True)
        return None


async def _recheck_refusal(
    self: KasWorkflowRouter, approval: PendingApproval
) -> tuple[str | None, bool, tuple[str, str] | None]:
    """Every admission check again on a held step, before the sweep or a person allows it.

    The operator's rules may have changed since it was held. The identity event
    admission built is judged again (its caches may be gone by now); the
    PreToolUse hooks are not fired a second time. A held step that kept no event
    cannot be judged, and refuses. Returns ``(refusal, held, mode)``, *mode* the
    chat's mode read once after the checks (:func:`_step_refusal`).
    """
    if approval.gate_event is None:
        return "identity: the step's identity was not kept", False, None
    command = approval.raw_command
    if command is not None:
        try:
            reason = await asyncio.to_thread(self._screen, command)
        except Exception:  # noqa: BLE001 -- a screen that cannot run refuses
            logger.warning("workflow step screen failed; rejecting", exc_info=True)
            reason = "the deny-rule screen could not run"
        if reason:
            return f"deny rule: {reason}", False, None
    refusal, held, _event, _soft_only, _soft_confirm, mode = await self._step_refusal(
        approval.raw_params,
        (approval.workflow_id, approval.node_id),
        plan=approval.is_plan,
        event=approval.gate_event,
        fire_hooks=False,
    )
    return refusal, held, mode


_event_command = router_base._event_command


async def _names_granted(self: KasWorkflowRouter, command: str | None, event: Any) -> bool:
    """The name-grant check on every command the step names: the request's and its event's.

    False when either is refused or a check cannot run (an auto-approve then asks).
    """
    for text in {c for c in (command, _event_command(event)) if c}:
        try:
            if await self._name_grant(text) is not None:
                return False
        except Exception:  # noqa: BLE001 -- a check that cannot run asks
            logger.debug("name-grant check failed for a workflow step", exc_info=True)
            return False
    return True


_NOTE_SEVERITIES = frozenset({"info", "success", "warning", "error"})


def _note_severity(value: Any) -> str:
    """A step note's severity, one of the known values (else ``info``)."""
    return value if isinstance(value, str) and value in _NOTE_SEVERITIES else "info"


def _held_params(approval: PendingApproval) -> dict[str, Any]:
    """The request shape a held step's refusal is built from: its title and options."""
    return {
        **dict(approval.raw_params or {}),
        "toolCall": {"title": approval.title},
        "options": [dict(o) for o in approval.options],
    }


async def _audit_person_answer(
    self: KasWorkflowRouter,
    approval: PendingApproval,
    allowed: bool,
    option_id: str,
    tool_name: str,
    node_id: str | None = None,
) -> dict[str, Any]:
    """Write a person's answer to the security event log, as the chat path does.

    *tool_name* and *option_id* are already redacted and capped (``router.py``
    builds them: every redactor call
    stays in the module the security posture registry names). An allow is
    audit-or-ask: a log that cannot be written raises, and the caller leaves the
    step held. A reject is sent whatever the log does. Returns the row it wrote.
    """
    fields = {
        "session_key": self.slot_of(approval.workflow_id) or "kas-workflow",
        "agent": "kas-workflow",
        "source": "dashboard",
        "tool_name": tool_name,
        "tool_kind": "workflow_step",
        "outcome": "approved" if allowed else "rejected",
        "request_id": _r_answers.log_id(approval.request_id),
        "metadata": {
            "reason": "person",
            "optionId": option_id,
            "workflowId": approval.workflow_id,
            "nodeId": node_id,
        },
    }
    if allowed:
        await asyncio.to_thread(self._audit, critical=True, **fields)
        return fields
    try:
        await asyncio.to_thread(self._audit, **fields)
    except Exception:  # noqa: BLE001 -- a reject goes out regardless
        logger.warning("workflow step rejection not logged", exc_info=True)
    return fields


def _current_mode(self: KasWorkflowRouter, workflow_id: str) -> str | None:
    """The approval mode *workflow_id*'s steps are judged under now, or None when unreadable."""
    mode = _run_mode(self, workflow_id)
    return mode[0] if mode is not None else None


class RunStart(NamedTuple):
    """What the turn that started a run had, kept with the run (:func:`_note_run_start`).

    A run gets one only when this router sees it start: the launch route's own start,
    its ``run_workflow`` call, or its first notification (:func:`_note_first_sight`).
    A run it first read from Kiro Agent (a reattach, boot recovery, a list), whose
    start no record of this gateway names, reads as :data:`UNKNOWN_RUN_START`.
    """

    #: Channel content reached that turn: the ``--approval yolo`` grant does not reach
    #: the run's steps.
    from_channel: bool
    #: That turn was a monitor's self-wake: the steps ask nobody before a cloud command
    #: that cannot be undone, as that turn does not.
    self_wake: bool = False
    #: That turn was a background job's wake with no Trust or YOLO: the steps are
    #: judged as Normal.
    job_wake: bool = False


#: The start of a run with no record: channel content's, the side that keeps the
#: ``--approval yolo`` grant from its steps; its steps ask before a cloud command
#: that cannot be undone, and follow the chat's mode.
UNKNOWN_RUN_START = RunStart(from_channel=True)


def _run_start(self: KasWorkflowRouter, workflow_id: str) -> RunStart:
    """What the turn that started *workflow_id* had: its kept record, else :data:`UNKNOWN_RUN_START`."""
    return self._run_starts.get(workflow_id, UNKNOWN_RUN_START)


def _from_channel(self: KasWorkflowRouter, workflow_id: str) -> bool:
    """Whether channel content started *workflow_id* (:func:`_run_start`); True with no record."""
    return _run_start(self, workflow_id).from_channel


def observe_from_channel(self: KasWorkflowRouter, message: str) -> bool:
    """Whether channel content started the run whose end observe *message* reads.

    Read by the observe turn before it spends the token (``router.observe_from_turn``):
    the turn inherits the run's origin, so a channel-started run's end, and a run its
    model starts, keep the ``--approval yolo`` grant away as the run's own steps do.
    True for a message this router holds no observe for.
    """
    held = self._observes.get(self.observe_token(message) or "")
    return held is None or held[3] is not False


def observe_from_card(self: KasWorkflowRouter, message: str) -> bool:
    """Whether a Dashboard card's turn started the run whose end observe *message* reads.

    The dashboard's observe starter runs such a turn as a card's turn
    (:func:`_stop_card_run`'s runs), so its calls get what the card's own turn would.
    """
    held = self._observes.get(self.observe_token(message) or "")
    return held is not None and held[4] is True


def _expire_observes(self: KasWorkflowRouter) -> None:
    cutoff = self._clock() - router_base.MARKER_TTL_SECS
    for token in [t for t, held in self._observes.items() if held[1] < cutoff]:
        self._observes.pop(token, None)


def take_observe(self: KasWorkflowRouter, slot_key: str, token: str) -> str | None:
    """Consume *token* and return the session it watches, only for *slot_key*."""
    self._expire_observes()
    held = self._observes.get(token)
    if held is None or held[0] != slot_key:
        return None
    self._observes.pop(token, None)
    return held[2]


def _note_run_start(self: KasWorkflowRouter, workflow_id: str, start: RunStart) -> None:
    """Keep what the turn that started *workflow_id* had, for the run's whole life.

    Kept in memory until Kiro Crew restarts. Past ``MAX_ROUTED_RUNS`` records, the
    oldest record of a run the mirror does not hold goes first, as the run routes
    go (``KasWorkflowRouter._prune_routes``), and no other: a run the mirror holds
    keeps its record, and the mirror holds at most that many runs; a pending
    ``run_workflow`` call's record can be dropped only when nearly every other record
    is of a run the mirror holds, and the run's ``run_start`` then takes it again
    from the same turn's readers. A run reattached after a restart, or one the
    mirror let go and Kiro Agent sends again, may then
    read as :data:`UNKNOWN_RUN_START`: a step of it keeps the ``--approval yolo``
    grant away, asks once before a cloud command that cannot be undone as a
    person's run does, and follows the chat's Trust and YOLO. An id longer than the
    mirror holds (``MAX_RUN_ID_CHARS``) is not kept: no step of such a run is routed.
    """
    from kiro_crew.kas_workflows.mirror import MAX_RUN_ID_CHARS
    from kiro_crew.kas_workflows.router import MAX_ROUTED_RUNS

    if len(workflow_id) > MAX_RUN_ID_CHARS:
        return
    self._run_starts.pop(workflow_id, None)
    self._run_starts[workflow_id] = start
    while len(self._run_starts) > MAX_ROUTED_RUNS:
        # The new record's run may not be in the mirror yet: its call came first.
        gone = next(
            (w for w in self._run_starts if w != workflow_id and w not in self.mirror), None
        )
        if gone is None:
            return
        del self._run_starts[gone]


def _turn_start(self: KasWorkflowRouter, slot_key: str | None, session_id: str) -> RunStart:
    """What *slot_key*'s turn on KAS session *session_id* has, for a run it starts now."""
    return RunStart(
        _turn_from_channel(self, slot_key),
        _turn_is_self_wake(self, slot_key),
        _turn_is_job_wake(self, slot_key, session_id),
    )


def _note_first_sight(self: KasWorkflowRouter, workflow_id: str) -> None:
    """Keep what the turn running when a run the mirror did not hold was first seen had.

    A run the chat's model starts shows first this way, while the turn that
    started it still runs: Kiro Agent sends its ``run_start`` once the model's
    ``run_workflow`` call has completed, before that turn's ``turn_end`` and its
    prompt's answer. The chat's turn readers say whether channel content reached
    that turn, whether it is a monitor's self-wake, and whether it is a background
    job's wake with no Trust or YOLO on the run's parent session (:func:`_turn_start`);
    a run the mirror would not hold, or one whose chat is not known, reads as channel
    content's. A run whose ``run_workflow`` call frames were read first has its
    record kept from the call (:func:`_note_card_run_call`), and is not first seen here.
    """
    slot_key = self.slot_of(workflow_id) if workflow_id in self.mirror else None
    parent = self.mirror.parent_of(workflow_id) if slot_key else None
    _note_run_start(self, workflow_id, _turn_start(self, slot_key, parent or ""))
    if slot_key and (
        _card_turn_runs(self, slot_key) or _turn_is_cards(self, self.mirror.parent_of(workflow_id))
    ):
        _stop_card_run(self, workflow_id)


def _turn_is_self_wake(self: KasWorkflowRouter, slot_key: str | None) -> bool:
    """Whether *slot_key*'s running turn is a monitor's self-wake; False when it cannot be read."""
    reader = self._slot_self_wake.get(slot_key) if slot_key else None
    try:
        return reader is not None and reader() is True
    except Exception:  # noqa: BLE001 -- an unreadable turn asks
        logger.debug("chat turn's self-wake mark unreadable for %s", slot_key, exc_info=True)
        return False


def _turn_is_job_wake(self: KasWorkflowRouter, slot_key: str | None, session_id: str) -> bool:
    """Whether a job's wake with no Trust or YOLO runs on *slot_key*'s KAS session *session_id*.

    False with no reader; True when the reader raises, so the run's steps are judged
    as Normal.
    """
    reader = self._slot_job_wake.get(slot_key) if slot_key else None
    try:
        return reader is not None and reader(session_id) is True
    except Exception:  # noqa: BLE001 -- an unreadable turn is judged as Normal
        logger.debug("chat turn's job wake mark unreadable for %s", slot_key, exc_info=True)
        return True


def _turn_from_channel(self: KasWorkflowRouter, slot_key: str | None) -> bool:
    """Whether channel content reached *slot_key*'s running turn; True when it cannot be read."""
    reader = self._slot_turn_channel.get(slot_key) if slot_key else None
    try:
        return True if reader is None else reader() is not False
    except Exception:  # noqa: BLE001 -- an unreadable turn counts as channel content's
        logger.debug("chat turn's channel content unreadable for %s", slot_key, exc_info=True)
        return True


#: The security log's reason for a refused request of a run a card's turn started.
CARD_RUN_REFUSAL = "card turn: a turn started by a Dashboard card cannot start a workflow"
#: The security log's reason for a step request refused while the switch is off.
SWITCHED_OFF_REFUSAL = "Kiro Workflows is turned off"
#: What a person's allow of a held step shows when the switch is off: nothing was sent.
SWITCHED_OFF_ANSWER = (
    "Kiro Workflows is turned off, so this step was not allowed. It waits until you stop "
    "its run or turn Kiro Workflows back on."
)


def workflows_on() -> bool:
    """Whether ``agent.kas_workflows`` is on now (``chat.chat_workflows_enabled``), read per call."""
    from kiro_crew.kas_workflows import chat as kas_chat

    return kas_chat.chat_workflows_enabled()


async def _run_refusal(self: KasWorkflowRouter, workflow_id: str) -> str | None:
    """Why every request of *workflow_id*'s steps is refused now, or None.

    A run a Dashboard card's turn started (:func:`_stop_card_run`), and any run while
    the switch is off, read off the loop: with it off nothing of Kiro Agent's
    workflows goes on but the reads and Stop of a held run, so a new request that
    reads it off here is refused and none is answered. A new request whose last
    switch read, under the write lock right before its approval is written
    (``router_answers._send``), finds it off is held. A request held before the switch went off stays held: for
    a held step, :data:`SWITCHED_OFF_REFUSAL` is not a refusal, and a person's allow
    or the mode sweep that reads it leaves the step waiting for a Stop.
    """
    if workflow_id in self._card_runs:
        return CARD_RUN_REFUSAL
    if not await _r_answers._switched_on(self):
        return SWITCHED_OFF_REFUSAL
    return None


def _card_turn_runs(self: KasWorkflowRouter, slot_key: str) -> bool:
    """Whether a Dashboard card's turn runs on *slot_key*'s session now; a reader that raises says yes."""
    reader = self._slot_card_turn.get(slot_key)
    try:
        return reader is not None and reader() is True
    except Exception:  # noqa: BLE001 -- an unreadable mark counts as a card's turn
        logger.warning("card turn mark unreadable for %s", slot_key, exc_info=True)
        return True


def _stop_card_run(self: KasWorkflowRouter, workflow_id: str) -> None:
    """Keep a run a Dashboard card's turn started as such, to be stopped.

    A card's turn may not start work elsewhere (``card_send``), and Kiro Agent asks
    no permission for ``run_workflow``, so the run is stopped with the Stop button's
    cancel once a notification has routed it (:func:`_send_card_stop`). Kept for the
    run's whole life, bounded like the run routes: every request of its steps is
    refused, and its end writes the row that says why.
    """
    from kiro_crew.kas_workflows.router import MAX_ROUTED_RUNS

    if workflow_id in self._card_runs:
        return
    self._card_runs[workflow_id] = False
    while len(self._card_runs) > MAX_ROUTED_RUNS:
        self._card_runs.pop(next(iter(self._card_runs)))


def _send_card_stop(self: KasWorkflowRouter, workflow_id: str) -> None:
    """Send the stop a kept card run is owed, once, after a notification routed it."""
    if self._card_runs.get(workflow_id) is False and workflow_id in self._run_runtime:
        self._card_runs[workflow_id] = True
        logger.warning("stopping KAS workflow %s: started by a Dashboard card's turn", workflow_id)
        self._spawn(_cancel_card_run(self, workflow_id))


def _note_card_run_call(self: KasWorkflowRouter, session_id: str, update: Any) -> None:
    """Keep the run a Dashboard card's turn starts, named by its ``run_workflow`` call.

    Kiro Agent reports the call completed, with the new run's id, on the chat's own
    session before the run's ``run_start``, and the router reads that frame before the
    chat's turn does. So a runs list read in between, the card's turn ending before
    ``run_start`` is read, or a mirror full of live runs does not hide the run. A call
    of another turn of the chat is read while no card mark is set, and a run the
    mirror holds under another session is another chat's, left alone. A call whose
    first frame (``tool_call``) was read with no card mark, and while no observe turn
    for a card run's end was pending on the session (:func:`_card_end_unread`), stays
    that turn's when its completion is read during a card's turn: what that turn had
    is kept as its run's record (:class:`RunStart`, read at the call's first frame),
    so the run's first sight does not stop it either.
    """
    from kiro_crew.kas_workflows.mirror import MAX_RUN_ID_CHARS
    from kiro_crew.kas_workflows.router import MAX_ROUTED_RUNS

    slot_key = self._parent_slot.get(session_id)
    if slot_key is None or not isinstance(update, Mapping):
        return
    _note_turn_boundary(self, session_id, slot_key, update)
    kind, call_id = update.get("sessionUpdate"), update.get("toolCallId")
    # An id over the cap keys nothing, as a call with no id: a cut prefix could be another's.
    key = (
        (session_id, call_id)
        if isinstance(call_id, str) and len(call_id) <= asks.MAX_ID_CHARS
        else None
    )
    ended = kind == "tool_call_update" and update.get("status") in ("completed", "failed")
    # Every end of the call leaves the record: a failed or refused call, a replayed one.
    turn = self._person_calls.pop(key, None) if ended and key is not None else None
    called, result = update.get("rawInput"), update.get("rawOutput")
    # run_workflow's two forms. update_workflow also takes a workflowPrompt, but names
    # the run it changes, as every other workflow tool of Kiro Agent does.
    if not isinstance(called, Mapping) or called.get("workflowId") is not None:
        return
    if called.get("workflowPath") is None and called.get("workflowPrompt") is None:
        return
    if kind == "tool_call":
        card = (
            _turn_is_cards(self, session_id)
            or _card_turn_runs(self, slot_key)
            or _card_end_unread(self, session_id)
        )
        if key is not None and not card:
            self._person_calls[key] = _turn_start(self, slot_key, session_id)
            while len(self._person_calls) > MAX_ROUTED_RUNS:
                self._person_calls.pop(next(iter(self._person_calls)))
        return
    if kind != "tool_call_update" or update.get("status") != "completed":
        return
    workflow_id = wire.as_str(result.get("workflowId")) if isinstance(result, Mapping) else None
    if not workflow_id or len(workflow_id) > MAX_RUN_ID_CHARS:
        return
    if self.mirror.parent_of(workflow_id) not in (None, session_id):
        return
    if turn is not None:
        _note_run_start(self, workflow_id, turn)
    elif _turn_is_cards(self, session_id) or _card_turn_runs(self, slot_key):
        _stop_card_run(self, workflow_id)
        _send_card_stop(self, workflow_id)


def _forget_person_calls(self: KasWorkflowRouter, session_id: str) -> None:
    """Drop the record of *session_id*'s calls and turn, once its chat runs on another
    session or process."""
    for key in [k for k in self._person_calls if k[0] == session_id]:
        del self._person_calls[key]
    self._session_turns.pop(session_id, None)
    self._card_wakes.pop(session_id, None)


class SessionTurn(NamedTuple):
    """What the router decided about a chat session's current turn, at its first frame."""

    #: Kiro Agent reported a client's prompt stored for it (a prompt's turn).
    prompted: bool
    #: It is a Dashboard card's turn: a card's prompt, or Kiro Agent's own turn that
    #: a card run's end or note woke.
    card: bool
    #: Its ``turn_start`` was read.
    started: bool


def _note_turn_boundary(
    self: KasWorkflowRouter, session_id: str, slot_key: str, update: Any
) -> None:
    """Decide, at a chat session's turn boundary, whether the turn that follows is a card's.

    A prompt's turn begins with Kiro Agent's report that the prompt was stored
    (``user_message_id_assigned``), read while the card's turn that sent it still
    holds its mark. A turn Kiro Agent starts on its own has only its ``turn_start``,
    and is a card's when a card run's end or note was read for the session since its
    last boundary (:func:`_note_card_wake`) or an observe turn for one is pending.
    ``turn_end`` drops both records. A replayed frame decides nothing.
    """
    from kiro_crew.agent_sdk import kas_workflows_driver as driver

    if not isinstance(update, Mapping):
        return
    kiro = driver.kiro_meta(dict(update)) or {}
    if kiro.get("replay") is True:
        return
    if kiro.get("kind") == driver.KIND_USER_MESSAGE_ID_ASSIGNED:
        self._card_wakes.pop(session_id, None)
        _keep_turn(self, session_id, SessionTurn(True, _card_turn_runs(self, slot_key), False))
        return
    boundary = driver.turn_boundary(dict(update))
    if boundary is None:
        return
    if boundary[0] == driver.KIND_TURN_END:
        self._session_turns.pop(session_id, None)
        self._card_wakes.pop(session_id, None)
        return
    held = self._session_turns.get(session_id)
    if held is not None and held.prompted and not held.started:
        _keep_turn(self, session_id, held._replace(started=True))
        return
    woken = session_id in self._card_wakes
    self._card_wakes.pop(session_id, None)
    _keep_turn(
        self, session_id, SessionTurn(False, woken or _card_end_unread(self, session_id), True)
    )


def _keep_turn(self: KasWorkflowRouter, session_id: str, turn: SessionTurn) -> None:
    from kiro_crew.kas_workflows.router import MAX_ROUTED_RUNS

    self._session_turns.pop(session_id, None)
    self._session_turns[session_id] = turn
    while len(self._session_turns) > MAX_ROUTED_RUNS:
        self._session_turns.pop(next(iter(self._session_turns)))


def _note_card_wake(self: KasWorkflowRouter, workflow_id: str, parent: str | None) -> None:
    """Record that a card run's end or note was read for *parent*, the session it may wake."""
    from kiro_crew.kas_workflows.router import MAX_ROUTED_RUNS

    if workflow_id not in self._card_runs or not parent or parent not in self._parent_slot:
        return
    self._card_wakes.pop(parent, None)
    self._card_wakes[parent] = None
    while len(self._card_wakes) > MAX_ROUTED_RUNS:
        self._card_wakes.pop(next(iter(self._card_wakes)))


def _turn_is_cards(self: KasWorkflowRouter, session_id: str | None) -> bool:
    """Whether the turn *session_id*'s frames now belong to is a card's (:func:`_note_turn_boundary`)."""
    held = self._session_turns.get(session_id) if session_id else None
    return held is not None and held.card


def _card_end_unread(self: KasWorkflowRouter, session_id: str) -> bool:
    """Whether an observe turn for a card run's end on *session_id* is queued or starting.

    The turn Kiro Agent wakes for that end can send its first frames before the
    observe turn has entered the card mark.
    """
    self._expire_observes()
    return any(held[2] == session_id and held[4] for held in self._observes.values())


async def _cancel_card_run(self: KasWorkflowRouter, workflow_id: str) -> None:
    """Send the stop :func:`_stop_card_run` owes; a failure is logged."""
    try:
        await self.control(workflow_id, "cancel")
    except Exception:  # noqa: BLE001 -- its steps' requests stay refused
        logger.warning("KAS workflow %s not stopped", workflow_id, exc_info=True)


def _chat_identity(self: KasWorkflowRouter, slot_key: str) -> tuple[str, str, str] | None:
    """The chat's ``(agent, app, session key)`` now.

    None with no reader, or one that raised or misanswered; a session key that is
    not a non-empty string misanswers.
    """
    reader = self._slot_identity.get(slot_key) if slot_key else None
    if reader is None:
        return None
    try:
        agent, app, session_key = reader()
    except Exception:  # noqa: BLE001 -- an identity that cannot be read refuses
        logger.warning("workflow step's chat identity could not be read", exc_info=True)
        return None
    if not all(isinstance(value, str) for value in (agent, app, session_key)):
        return None
    return (agent, app, session_key) if session_key else None


def _record_step_grant(self: KasWorkflowRouter, session_id: str, grant_key: str) -> None:
    """Record a person's "Always" for *grant_key* in this step session, bounded."""
    from kiro_crew.kas_workflows.router_base import MAX_GRANT_SESSIONS, MAX_GRANTS_PER_STEP

    keys = self._step_grants.pop(session_id, set())
    if len(keys) < MAX_GRANTS_PER_STEP:
        keys.add(grant_key)
    self._step_grants[session_id] = keys
    while len(self._step_grants) > MAX_GRANT_SESSIONS:
        self._step_grants.pop(next(iter(self._step_grants)))


#: Longest identity-event title a held step keeps for its re-checks. The builder
#: redacts but does not cap a title, so a longer one keeps no event, and the
#: step's sweep or a person's allow then refuses it (``_recheck_refusal``).
MAX_RETAINED_TITLE_CHARS = 64 * 1024


def _retained_event(event: Any) -> Any:
    """The part of a held step's identity event its re-checks read, bounded; or None.

    Re-checks read the identity (title, kind, tool name, MCP pair, shell flags),
    the tool input and the raw params; never the offered options (the held
    ``PendingApproval.options`` is their bounded copy), the stated purpose or the
    wire title, so those are dropped. Every other string field is measured, not
    cut: one over :data:`MAX_RETAINED_TITLE_CHARS`, or an input or params over the
    tool-call cache's own bound (``TOOL_CALL_CACHE_MAX_PAYLOAD_CHARS``), keeps
    nothing.
    """
    import dataclasses
    import json

    from kiro_crew.kas_workflows.step_identity import payload_bound

    PAYLOAD = payload_bound()

    if event is None:
        return None
    kept = dataclasses.replace(event, options=[], tool_purpose="", wire_title="", text="")
    for spec in dataclasses.fields(kept):
        value = getattr(kept, spec.name)
        limit = PAYLOAD if spec.name == "tool_input" else MAX_RETAINED_TITLE_CHARS
        if isinstance(value, str) and len(value) > limit:
            return None
    params = kept.raw_tool_params
    try:
        if params is not None and len(json.dumps(params, default=str)) > PAYLOAD:
            return None
    except (TypeError, ValueError):
        return None
    return kept


async def recheck_pending(
    self: KasWorkflowRouter, approving: Collection[str] = (), yolo_on: Collection[str] = ()
) -> int:
    """Judge held approvals again after a chat's approval mode changed.

    Called on every change (the dashboard's mode route and a press on one of the
    chat's own permission requests). Every held tool approval whose chat's mode
    changed since it was last judged meets every admission check again, and a
    refusal rejects it. *approving* names the chats (slot keys) whose own held
    calls the change approved (``slot_approval._sweep_pending_approvals``, the mode
    set to Trust or YOLO): a held step of one of those chats that now reads Trust
    is approved too, whether or not its mode changed. A change to Trust reads, and
    a press on one request, approve no held step. Returns how many were answered here.

    A step a held rule or a person-only call holds is skipped, except one held only
    by the question before a cloud command that cannot be undone
    (``PendingApproval.soft_held``) in a chat of *yolo_on*, the chats this change
    turned YOLO on for, while a live YOLO reaches its run (:func:`_yolo_reaches_run`):
    it is judged again, and approved only when nothing else now holds or refuses it,
    as a live YOLO would have run it unasked. One that kept no identity event
    cannot be judged again, so it keeps waiting for the person. With the switch off,
    read when a step is judged again or under the write lock right before its
    approval is written (``router_answers._send``), nothing is approved or rejected:
    the step keeps waiting.
    """
    answered = 0
    for stale in [k for k in self._decided_under if k not in self._pending]:
        self._decided_under.pop(stale, None)
    for key in list(self._pending):
        approval = self._pending.get(key)
        if approval is None or approval.is_plan or approval.command_unreadable:
            continue
        if key in self._answering:
            continue  # a person is answering it
        slot_key = self.slot_of(approval.workflow_id) or ""
        approve = slot_key in approving
        if approval.gate_held and not (
            approval.soft_held
            and approval.gate_event is not None
            and approve
            and slot_key in yolo_on
            and _yolo_reaches_run(self, approval.workflow_id)
        ):
            continue  # a held rule or a person-only call covers it
        mode = self._current_mode(approval.workflow_id)
        if not approve and mode == self._decided_under.get(key):
            continue  # nothing changed since this one was last judged
        self._decided_under[key] = mode
        # ``judged``, the mode read once after the checks, decides the rest.
        refusal, held, judged = await self._recheck_refusal(approval)
        if self._pending.get(key) is not approval or key in self._answering:
            # Answered, or a person began answering it, meanwhile: not
            # decided here, so a later sweep may still decide it.
            self._decided_under.pop(key, None)
            continue
        if refusal == SWITCHED_OFF_REFUSAL:
            self._decided_under.pop(key, None)
            continue  # the switch is off: it waits for a Stop, as every held step does
        if held and not refusal:
            continue
        if refusal:
            self._pending.pop(key, None)
            self._decided_under.pop(key, None)
            self.revision += 1
            self._retire(key)
            await self._reject_unheld(
                approval.claim,
                _held_params(approval),
                (approval.workflow_id, approval.node_id),
                refusal,
                approval.raw_command,
            )
            continue
        if not approve or judged is None or judged[0] != router_base.MODE_TRUST:
            continue  # held: only a change that approved its chat's held calls approves it
        if approval.gate_held and judged[1] != "yolo":
            continue  # YOLO went off while it was judged: it still waits for the person
        self._pending.pop(key, None)
        self._sweeping[key] = approval
        ok = False
        try:
            # Its answer goes out only under its own claim (router_answers).
            ok = await self._auto_approve(
                approval.claim,
                (approval.workflow_id, approval.node_id),
                approval.raw_command,
                approval.options,
                approval.title,  # redacted before its cap, as every audit's is
                judged,
                approval.gate_event,
            )
        finally:
            # Gone from _sweeping: its session's asks were withdrawn meanwhile.
            withdrawn = self._sweeping.pop(key, None) is None
            if ok:
                answered += 1
                self.revision += 1
                self._decided_under.pop(key, None)
                self._retire(key)
            elif not withdrawn and key not in self._pending:
                self._pending[key] = approval
    return answered
