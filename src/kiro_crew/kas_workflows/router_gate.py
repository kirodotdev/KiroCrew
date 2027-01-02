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
import dataclasses
import logging
from typing import TYPE_CHECKING, Any, Callable, Collection, Mapping, NamedTuple

from kiro_crew.constants import DENY_CAUSE_SURFACE_POLICY
from kiro_crew.deny_notice import (
    DENY_CAUSE_CHECK_FAILED,
    DENY_CAUSE_UNPROVEN_TOOL,
    HostSaid,
    told_cause,
)
from kiro_crew.kas_workflows import asks, policy
from kiro_crew.kas_workflows import router_answers as _r_answers
from kiro_crew.kas_workflows import router_base, wire
from kiro_crew.kas_workflows.router_base import PendingApproval, RunOrigin
from kiro_crew.kas_workflows.step_identity import with_chat_session_rules

if TYPE_CHECKING:
    from kiro_crew.dashboard.answering_mode import Answer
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
        return None, HostSaid("the step's identity could not be read", DENY_CAUSE_CHECK_FAILED)


class Mode(NamedTuple):
    """What a chat's mode says of one of its runs' steps, read at one moment (:func:`_mode_now`)."""

    #: ``(mode, SEL provenance)`` for an ordinary call (:func:`_step_mode`).
    ordinary: tuple[str, str] | None
    #: What answers the calls the gate holds for a person or a deny rule refuses.
    answer: Answer
    #: Whether a cloud command that cannot be undone asks (:func:`_asks_cloud`).
    asks_cloud: bool


def _mode_now(self: KasWorkflowRouter, workflow_id: str) -> Mode:
    ordinary = _step_mode(self, workflow_id)
    return Mode(ordinary, _answer(self, workflow_id), _asks_cloud(self, workflow_id, ordinary))


async def _step_refusal(
    self: KasWorkflowRouter,
    params: Mapping[str, Any] | None,
    owner: tuple[str, str],
    *,
    plan: bool = False,
    event: Any = None,
    fire_hooks: bool = True,
    identity: tuple[Any, str | None] | None = None,
) -> tuple[str | None, policy.StepGate, Any, tuple[str, str] | None]:
    """Judge a step's request: ``(refusal, the tool gate's verdict, identity event, mode)``.

    A step of a run a Dashboard card's turn started, and any step while the switch
    is off, is refused before anything else (:func:`_run_refusal`). Then the
    identity (*identity*, read when the request arrived; else built
    here from the reader's caches, unless *event* is the one admission built),
    then the input screen, then the tool
    gate. A refusal rejects the request; the verdict's ``held`` keeps it for a person. A
    check that raises refuses.

    ``mode`` is the one :func:`_step_mode` reading the whole verdict was made under, which
    the caller's approval uses too (:meth:`KasWorkflowRouter._auto_approve`). PreToolUse
    hooks can run for seconds: when the chat's mode moved meanwhile, either way, the
    checks run again under the new one, and the hooks do not fire a second time.
    """
    refused = await _run_refusal(self, owner[0])
    if refused:
        return refused, policy.StepGate(), event, None
    if event is None:
        if params is None:
            lost = HostSaid("identity: the step's request was not kept", DENY_CAUSE_CHECK_FAILED)
            return lost, policy.StepGate(), None, None
        event, why = identity if identity is not None else _identity_now(self, params, plan=plan)
        if event is None:
            # A check that ran and found no identity it can prove, unless it broke.
            cause = getattr(why, "cause", DENY_CAUSE_UNPROVEN_TOOL)
            return HostSaid(f"identity: {why}", cause), policy.StepGate(), None, None
    now = _mode_now(self, owner[0])
    for _ in range(MAX_MODE_READS):
        read = now
        refusal, gate = await _judge(self, params, owner, event, read, fire_hooks=fire_hooks)
        now = _mode_now(self, owner[0])
        if refusal or now == read:
            return refusal, gate, event, read.ordinary
        fire_hooks = False
    # Its mode moved during every reading: no mode approves it, so a person is asked.
    return None, gate, event, None


#: How often one request is judged while its chat's mode moves (:func:`_step_refusal`).
MAX_MODE_READS = 4


async def _judge(
    self: KasWorkflowRouter,
    params: Mapping[str, Any] | None,
    owner: tuple[str, str],
    event: Any,
    mode: Mode,
    *,
    fire_hooks: bool,
) -> tuple[str | None, policy.StepGate]:
    """``(refusal, the tool gate's verdict)`` of the identity *event* under *mode*."""
    answer = mode.answer
    waivers = await _call_waivers(answer, event)
    try:
        reason = await asyncio.to_thread(self._input_screen, event, params, **waivers)
    except Exception:  # noqa: BLE001 -- a screen that cannot run refuses
        logger.warning("workflow step input screen failed; rejecting", exc_info=True)
        unrun = "input screen: the tool-input screen could not run"
        return HostSaid(unrun, DENY_CAUSE_CHECK_FAILED), policy.StepGate()
    if reason:
        cause = told_cause(reason)
        return HostSaid(f"input screen: {reason}", cause), policy.StepGate()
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
            **({"answer": answer} if answer.mode else {}),
            **({"cloud_allowed": _cloud_allowed(self, owner[0])} if mode.asks_cloud else {}),
            **waivers,
        )
    except Exception:  # noqa: BLE001 -- a gate that cannot run refuses
        logger.warning("workflow step tool gate failed; rejecting", exc_info=True)
        unrun = "tool gate: the tool gate could not run"
        return HostSaid(unrun, DENY_CAUSE_CHECK_FAILED), policy.StepGate()
    if verdict.refusal:
        cause = told_cause(verdict.refusal)
        return HostSaid(f"tool gate: {verdict.refusal}", cause), policy.StepGate()
    return None, verdict


async def _recheck_refusal(
    self: KasWorkflowRouter, approval: PendingApproval
) -> tuple[str | None, policy.StepGate, tuple[str, str] | None]:
    """Every admission check again on a held step, before the sweep or a person allows it.

    The operator's rules may have changed since it was held. The identity event
    admission built is judged again (its caches may be gone by now); the
    PreToolUse hooks are not fired a second time. A held step that kept no event
    cannot be judged, and refuses. Returns ``(refusal, verdict, mode)``, as
    :func:`_step_refusal`.
    """
    if approval.gate_event is None:
        why = HostSaid("identity: the step's identity was not kept", DENY_CAUSE_CHECK_FAILED)
        return why, policy.StepGate(), None
    command = approval.raw_command
    if command is not None:
        reason = await _command_refusal(self, approval.workflow_id, command, approval.gate_event)
        if reason:
            return reason, policy.StepGate(), None
    refusal, gate, _event, mode = await self._step_refusal(
        approval.raw_params,
        (approval.workflow_id, approval.node_id),
        plan=approval.is_plan,
        event=approval.gate_event,
        fire_hooks=False,
    )
    return refusal, gate, mode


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


async def _command_refusal(
    self: KasWorkflowRouter, workflow_id: str, command: str, event: Any
) -> str | None:
    """Why the operator's deny rules refuse *command*, past those the chat's mode passes for
    the call's identity *event*.

    A screen that cannot run refuses.
    """
    try:
        waivers = await _call_waivers(_answer(self, workflow_id), event)
        reason = await asyncio.to_thread(self._screen, command, **waivers)
        if not reason:
            return None
        cause = told_cause(reason)
        return HostSaid(f"deny rule: {reason}", cause)
    except Exception:  # noqa: BLE001 -- a screen that cannot run refuses
        logger.warning("workflow step screen failed; rejecting", exc_info=True)
        unrun = "deny rule: the deny-rule screen could not run"
        return HostSaid(unrun, DENY_CAUSE_CHECK_FAILED)


async def _call_waivers(answer: Answer, event: Any) -> dict[str, frozenset[str]]:
    """``{"waived": ...}``, the deny rules *answer* passes with no card for the call *event*,
    else ``{}``: only a call an override may reach, as on every surface."""
    from kiro_crew.dashboard.deny_override import call_may_override

    if not call_may_override(event):
        return {}
    keys = await asyncio.to_thread(answer.waivers)
    return {"waived": keys} if keys else {}


def _answer(self: KasWorkflowRouter, workflow_id: str) -> Answer:
    """What answers for *workflow_id*'s steps now: the owning chat's mode, with that chat
    (``answering_mode``).

    Only for the chat's own run (:func:`_run_origin`), in a chat that is no app's and that no
    teammate may steer (``deny_override.others_may_steer``): the chat's model directs its
    runs' steps too.
    """
    from kiro_crew.dashboard import answering_mode, deny_override

    slot_key = self.slot_of(workflow_id) or ""
    identity = _chat_identity(self, slot_key)
    if identity is None or identity[1] or _run_origin(self, workflow_id) is not RunOrigin.CHAT:
        return answering_mode.NOTHING
    chat = getattr(self._slot_mode.get(slot_key), "chat", None)
    mode, reason = _step_mode(self, workflow_id) or ("", "")
    if mode != router_base.MODE_TRUST or deny_override.others_may_steer(chat):
        return answering_mode.NOTHING
    answered_by = answering_mode.YOLO if reason == "yolo" else answering_mode.TRUST
    return answering_mode.Answer(answered_by, chat)


def _asks_cloud(self: KasWorkflowRouter, workflow_id: str, mode: tuple[str, str] | None) -> bool:
    """Whether a step of *workflow_id* asks before a cloud command that cannot be undone
    (``security.soft_confirm``) that *mode* (:func:`_step_mode`) would approve.

    Under the chat's Trust, whoever's work the run does; the owner's yes then covers that
    CLI and service for the chat's session, or for the run (:func:`_yes_record`). Not under
    YOLO, nor in an app's chat no person has opened (its unattended reader), whose turn does
    not ask either. Every other mode leaves the call to the step's own card.
    """
    if mode is None or mode[0] != router_base.MODE_TRUST or mode[1] == "yolo":
        return False
    unattended = self._slot_unattended.get(self.slot_of(workflow_id) or "")
    try:
        return unattended is None or unattended() is not True
    except Exception:  # noqa: BLE001 -- an unreadable reader asks
        logger.debug("chat unattended state unreadable for %s", workflow_id, exc_info=True)
        return True


class _RunYes:
    """What a person allowed on the steps of one run, kept as a chat's session keeps it
    (``session_approvals.kinds_of``)."""

    def __init__(self) -> None:
        self._session_approvals: set[str] = set()


def _session_chat(self: KasWorkflowRouter, workflow_id: str) -> Any:
    """The chat whose session's yeses *workflow_id*'s steps read and add to, else None.

    Only where the chat's Trust answers for the run (:func:`_answer`): a listed channel
    sender's own turn may not use them either (``grant_answers.takes_answers``), and a run
    read again after a restart may have been anyone's.
    """
    from kiro_crew.dashboard import answering_mode

    answer = _answer(self, workflow_id)
    return answer.chat if answer.mode == answering_mode.TRUST else None


def _yes_record(self: KasWorkflowRouter, workflow_id: str) -> Any:
    """What keeps the cloud services allowed on *workflow_id*'s steps: the chat's session
    (:func:`_session_chat`), else the run's own record, so such a run asks once per service
    and not at every command."""
    chat = _session_chat(self, workflow_id)
    return chat if chat is not None else self._run_yes.get(workflow_id)


def _cloud_allowed(self: KasWorkflowRouter, workflow_id: str) -> Callable[[], frozenset[str]]:
    """How a step reads the cloud services allowed so far (:func:`_yes_record`).

    Read when the call is judged, after its hooks: a yes given meanwhile counts.
    """
    from kiro_crew.dashboard import session_approvals

    return lambda: session_approvals.cloud_services(_yes_record(self, workflow_id))


def _covered_services(
    self: KasWorkflowRouter, workflow_id: str, services: tuple[str, ...]
) -> dict[str, tuple[str, ...]]:
    """Which cloud *services* a person's yes to a step covers past the one call, by its
    ``PendingApproval`` field: all of them where such a command asks (:func:`_asks_cloud`),
    for the chat's session or for the run alone (:func:`_yes_record`)."""
    if not _asks_cloud(self, workflow_id, _step_mode(self, workflow_id)):
        return {}
    own = _session_chat(self, workflow_id) is None
    return {"run_services" if own else "session_services": services}


def _session_limits(
    self: KasWorkflowRouter, workflow_id: str, limits: tuple[str, ...]
) -> tuple[str, ...]:
    """Which held Bot *limits* a person's yes to a step covers for the chat's session: all of
    them under the chat's Trust, as on the chat's own card, else none."""
    return limits if _session_chat(self, workflow_id) is not None else ()


def _remember_limits(
    self: KasWorkflowRouter, approval: PendingApproval, gate: policy.StepGate
) -> None:
    """Keep a person's yes for each held limit and cloud service of *gate*, what holds the
    step now, that its card said the yes covers, and as widely as it said: for the chat's
    session (``PendingApproval.session_limits``, ``session_services``) or for the run
    (``run_services``)."""
    from kiro_crew.dashboard import session_approvals

    workflow_id = approval.workflow_id
    services = _covered_services(self, workflow_id, gate.services)
    kinds = session_approvals.held_kinds(
        [
            name
            for name in services.get("session_services", ())
            if name in approval.session_services
        ],
        [
            limit
            for limit in _session_limits(self, workflow_id, gate.limits)
            if limit in approval.session_limits
        ],
    )
    run_kinds = session_approvals.held_kinds(
        [name for name in services.get("run_services", ()) if name in approval.run_services]
    )
    if kinds:
        session_approvals.remember(_session_chat(self, workflow_id), kinds)
    elif run_kinds:
        for gone in [run for run in self._run_yes if run not in self.mirror]:
            self._run_yes.pop(gone)
        session_approvals.remember(self._run_yes.setdefault(workflow_id, _RunYes()), run_kinds)
    else:
        return

    def _answered(held: PendingApproval) -> bool:
        asked = session_approvals.held_kinds(
            (*held.session_services, *held.run_services), held.session_limits
        )
        record = _yes_record(self, held.workflow_id)
        return bool(asked) and all(session_approvals.covers(record, kind) for kind in asked)

    # Parallel steps ask the same question at once: that yes answers those too.
    slot_key = self.slot_of(workflow_id)
    covered = [
        key
        for key, held in self._pending.items()
        if self.slot_of(held.workflow_id) == slot_key and _answered(held)
    ]
    if covered:
        self._spawn(self.recheck_pending(covered=covered))


def _step_mode(self: KasWorkflowRouter, workflow_id: str) -> tuple[str, str] | None:
    """What answers an ordinary call of *workflow_id*'s steps now: ``(mode, SEL provenance)``.

    The owning chat's mode, read as the run's origin says (:func:`_run_origin`), and Normal
    for a run no mode answers for. None when the chat or its mode cannot be read.
    """
    slot_key = self.slot_of(workflow_id)
    reader = self._slot_mode.get(slot_key) if slot_key else None
    if reader is None:
        return None
    origin = _run_origin(self, workflow_id)
    if origin is RunOrigin.OUTSIDE:
        return router_base.MODE_NORMAL, ""
    try:
        return reader(origin is RunOrigin.CHANNEL)
    except Exception:  # noqa: BLE001 -- an unreadable mode asks
        logger.debug("chat approval mode unreadable for %s", slot_key, exc_info=True)
        return None


def _current_mode(self: KasWorkflowRouter, workflow_id: str) -> str | None:
    """The mode of :func:`_step_mode` alone, or None when unreadable."""
    mode = _step_mode(self, workflow_id)
    return mode[0] if mode is not None else None


def _run_origin(self: KasWorkflowRouter, workflow_id: str) -> RunOrigin:
    """Whose work *workflow_id* does: its kept origin, a channel's with none.

    A run gets an origin only when this router sees it start: the launch route's
    own start, its ``run_workflow`` call (:func:`_note_card_run_call`), or its first
    notification (:func:`_note_first_sight`). A run it
    first read from Kiro Agent (a reattach, boot recovery, a list), whose start no
    record of this gateway names, counts as channel content's
    (:attr:`~RunOrigin.CHANNEL`).

    A run kept with what it holds on (``router_base.HeldOrigin``) is another's
    (:func:`_note_outside`) from the first read its check fails or raises, so a teammate
    who lost access has the next step of a run their turn started wait for a person.
    """
    origin = self._run_origins.get(workflow_id, RunOrigin.CHANNEL)
    kept = self._run_holds.get(workflow_id) if origin is not RunOrigin.OUTSIDE else None
    if kept is None:
        return origin
    try:
        held = kept.holds() is True
    except Exception:  # noqa: BLE001 -- a check that cannot answer gives no rights
        held = False
    if held:
        return origin
    _note_outside(self, workflow_id)
    return RunOrigin.OUTSIDE


def _run_senders(self: KasWorkflowRouter, workflow_id: str) -> tuple[str, ...]:
    """The teammates *workflow_id*'s own-chat origin holds on (``router_base.HeldOrigin``)."""
    kept = self._run_holds.get(workflow_id)
    return kept.senders if kept is not None else ()


def observe_from_channel(self: KasWorkflowRouter, message: str) -> RunOrigin:
    """The origin of the run whose end observe *message* reads, falsy for the chat's own.

    Read by the observe turn before it spends the token (``router.observe_from_turn``):
    the turn inherits the run's origin, so another's run's end, and a run its model
    starts, take from the chat's mode what the run's own steps do. A channel's for a
    message this router holds no observe for.
    """
    held = self._observes.get(self.observe_token(message) or "")
    return RunOrigin.CHANNEL if held is None else held[3]


def observe_senders(self: KasWorkflowRouter, message: str) -> tuple[str, ...]:
    """The teammates whose words started the run whose end observe *message* reads.

    Read with :func:`observe_from_channel`: the turn checks each again at every call,
    as it checks a teammate who steered it. None for a message this router holds no
    observe for.
    """
    held = self._observes.get(self.observe_token(message) or "")
    return () if held is None else held[4]


def observe_from_card(self: KasWorkflowRouter, message: str) -> bool:
    """Whether a Dashboard card's turn started the run whose end observe *message* reads.

    The dashboard's observe starter runs such a turn as a card's turn
    (:func:`_stop_card_run`'s runs), so its calls get what the card's own turn would.
    """
    held = self._observes.get(self.observe_token(message) or "")
    return held is not None and held[5] is True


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


def _note_run_origin(self: KasWorkflowRouter, workflow_id: str, origin: RunOrigin) -> None:
    """Keep whose work *workflow_id* does, for the run's whole life.

    Past ``MAX_ROUTED_RUNS`` records, the oldest record of a run the mirror does not hold
    goes first, as the run routes go (``KasWorkflowRouter._prune_routes``), and no other:
    a run the mirror holds keeps its record, and the mirror holds at most that many runs.
    A run whose entry went counts as channel content's again (:func:`_run_origin`). An id
    longer than the mirror holds (``MAX_RUN_ID_CHARS``) is not kept: no step of such a run
    is routed, and no entry counts as channel content's.
    """
    from kiro_crew.kas_workflows.mirror import MAX_RUN_ID_CHARS
    from kiro_crew.kas_workflows.router import MAX_ROUTED_RUNS

    if len(workflow_id) > MAX_RUN_ID_CHARS:
        return
    self._run_origins.pop(workflow_id, None)
    self._run_holds.pop(workflow_id, None)
    self._run_yes.pop(workflow_id, None)
    self._run_origins[workflow_id] = origin
    while len(self._run_origins) > MAX_ROUTED_RUNS:
        # The new record's run may not be in the mirror yet: its call came first.
        gone = next(
            (w for w in self._run_origins if w != workflow_id and w not in self.mirror), None
        )
        if gone is None:
            return
        self._run_origins.pop(gone)
        self._run_holds.pop(gone, None)
        self.__dict__.get("_outside_answers", {}).pop(gone, None)


def _keep_origin(
    self: KasWorkflowRouter, workflow_id: str, origin: RunOrigin | router_base.HeldOrigin
) -> None:
    """:func:`_note_run_origin` for what a turn's reader answered, with what it holds on."""
    if not isinstance(origin, router_base.HeldOrigin):
        _note_run_origin(self, workflow_id, origin)
        return
    _note_run_origin(self, workflow_id, origin.origin)
    if workflow_id in self._run_origins:
        self._run_holds[workflow_id] = origin


def _note_outside(self: KasWorkflowRouter, workflow_id: str) -> None:
    """Someone other than the machine's owner directs *workflow_id* from here on: no mode of
    its chat answers its steps any more, nor does an "Always" given in one before. Who
    it rested on stays kept (:func:`_run_senders`): a turn that reads its end runs their
    words."""
    kept = self._run_holds.get(workflow_id)
    _note_run_origin(self, workflow_id, RunOrigin.OUTSIDE)
    if workflow_id in self._run_origins:
        # Each outside answer counts: an "Always" decided before it and written after goes.
        counts = self.__dict__.setdefault("_outside_answers", {})
        counts[workflow_id] = counts.get(workflow_id, 0) + 1
    if kept is not None and workflow_id in self._run_origins:
        self._run_holds[workflow_id] = kept
    for session_id in list(self._step_grants):
        step = self.mirror.run_for_step_session(session_id)
        if step is not None and step[0] == workflow_id:
            self._step_grants.pop(session_id)


def _note_directed(self: KasWorkflowRouter, workflow_id: str, owners: bool) -> None:
    """Someone drives *workflow_id* from here on: the machine's owner (*owners*) or not.

    Not the owner: :func:`_note_outside`. The owner: a run stopped as a Dashboard card's
    loses that mark, so its steps are not refused; what it does is still the card's
    idea, so each call waits for a person. Any other run keeps its marks.
    """
    if not owners or self._card_runs.pop(workflow_id, None) is not None:
        _note_outside(self, workflow_id)


def _note_first_sight(self: KasWorkflowRouter, workflow_id: str) -> None:
    """Keep whose work the turn does that ran when a run the mirror did not hold was first seen.

    A run the chat's model starts shows first this way, while the turn that
    started it still runs: Kiro Agent sends its ``run_start`` once the model's
    ``run_workflow`` call has completed, before that turn's ``turn_end`` and its
    prompt's answer. The chat's turn reader says whose work that turn does
    (:func:`_turn_origin`); a run the mirror would not hold, or one whose chat is not
    known, counts as channel content's. A run whose ``run_workflow`` call frames were
    read first has its origin kept from the call (:func:`_note_card_run_call`), and is
    not first seen here.
    """
    slot_key = self.slot_of(workflow_id) if workflow_id in self.mirror else None
    parent = self.mirror.parent_of(workflow_id) if slot_key else None
    _keep_origin(self, workflow_id, _turn_origin(self, slot_key, parent or ""))
    if slot_key and (_card_turn_runs(self, slot_key) or _turn_is_cards(self, parent)):
        _stop_card_run(self, workflow_id)


def _turn_origin(
    self: KasWorkflowRouter, slot_key: str | None, session_id: str
) -> RunOrigin | router_base.HeldOrigin:
    """Whose work a run does that *slot_key*'s turn on KAS session *session_id* starts now.

    What the chat's turn reader says, a channel's with no reader or one that raises; and
    another's while a background job's wake that takes no Trust or YOLO runs on that
    session by the frames read so far (:func:`_turn_is_job_wake`), which the chat's own
    turn may not have marked yet, or may have stopped marking.
    """
    if _turn_is_job_wake(self, slot_key, session_id):
        return RunOrigin.OUTSIDE
    reader = self._slot_turn_channel.get(slot_key) if slot_key else None
    try:
        answer = RunOrigin.CHANNEL if reader is None else reader()
        if isinstance(answer, router_base.HeldOrigin):
            return dataclasses.replace(answer, origin=RunOrigin(answer.origin))
        return RunOrigin(answer)
    except Exception:  # noqa: BLE001 -- an unreadable turn counts as channel content's
        logger.debug("chat turn's origin unreadable for %s", slot_key, exc_info=True)
        return RunOrigin.CHANNEL


def _turn_is_job_wake(self: KasWorkflowRouter, slot_key: str | None, session_id: str) -> bool:
    """Whether a job's wake with no Trust or YOLO runs on *slot_key*'s KAS session *session_id*.

    False with no reader; True when the reader raises, so no mode answers the run's steps.
    """
    reader = self._slot_job_wake.get(slot_key) if slot_key else None
    try:
        return reader is not None and reader(session_id) is True
    except Exception:  # noqa: BLE001 -- an unreadable turn takes no mode
        logger.debug("chat turn's job wake mark unreadable for %s", slot_key, exc_info=True)
        return True


#: The security log's reason for a refused request of a run a card's turn started.
CARD_RUN_REFUSAL = HostSaid(
    "card turn: a turn started by a Dashboard card cannot start a workflow",
    DENY_CAUSE_SURFACE_POLICY,
)
#: The security log's reason for a step request refused while the switch is off.
SWITCHED_OFF_REFUSAL = HostSaid("Kiro Workflows is turned off", DENY_CAUSE_SURFACE_POLICY)
#: What a person's allow of a held step shows when the switch is off: nothing was sent.
SWITCHED_OFF_ANSWER = (
    "This step was not allowed because Kiro Workflows is turned off. Turn it back on, or "
    "stop the run."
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
    cancel once a notification has routed it (:func:`_send_card_stop`). Kept until the
    machine's owner drives the run on (:func:`_note_directed`), bounded like the run
    routes: every request of its steps is refused, and its end writes the row that says why.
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
    that turn's when its completion is read during a card's turn: whose work that turn
    did (:func:`_turn_origin`, read at the call's first frame) is kept as its run's
    origin, so the run's first sight does not stop it either.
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
            self._person_calls[key] = _turn_origin(self, slot_key, session_id)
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
        _keep_origin(self, workflow_id, turn)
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
    return any(held[2] == session_id and held[5] for held in self._observes.values())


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
    self: KasWorkflowRouter,
    approving: Collection[str] = (),
    *,
    covered: Collection[str] = (),
) -> int:
    """Judge held approvals again after a chat's approval mode changed.

    Called on every change (the dashboard's mode route and a press on one of the
    chat's own permission requests). Every held tool approval whose chat's mode
    changed since it was last judged meets every admission check again, and a
    refusal rejects it. *approving* names the chats (slot keys) whose own held
    calls the change approved (``slot_approval._sweep_pending_approvals``, the mode
    set to Trust or YOLO): a held step of one of those chats that now reads Trust
    is approved too, whether or not its mode changed. A change to Trust reads, and
    a press on one request, approve no held step. *covered* names the held approvals a
    person's yes to another step just covered for the session (:func:`_remember_limits`),
    judged and approved the same way. Returns how many were answered here.

    A step the tool gate still holds for a person in the mode the chat is on now keeps
    waiting. One that kept no identity event is refused. With the switch off,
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
        approve = key in covered or (self.slot_of(approval.workflow_id) or "") in approving
        mode = self._current_mode(approval.workflow_id)
        if not approve and mode == self._decided_under.get(key):
            continue  # nothing changed since this one was last judged
        self._decided_under[key] = mode
        # ``judged``, the mode the checks ran under, decides the rest.
        refusal, gate, judged = await self._recheck_refusal(approval)
        if self._pending.get(key) is not approval or key in self._answering:
            # Answered, or a person began answering it, meanwhile: not
            # decided here, so a later sweep may still decide it.
            self._decided_under.pop(key, None)
            continue
        if refusal == SWITCHED_OFF_REFUSAL:
            self._decided_under.pop(key, None)
            continue  # the switch is off: it waits for a Stop, as every held step does
        if gate.held and not refusal:
            continue  # only a person may answer it, in the mode the chat is on now too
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
