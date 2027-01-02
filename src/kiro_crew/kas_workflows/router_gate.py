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
from typing import TYPE_CHECKING, Any, Collection, Mapping

from kiro_crew.deny_notice import (
    DENY_CAUSE_CHECK_FAILED,
    DENY_CAUSE_UNPROVEN_TOOL,
    HostSaid,
    told_cause,
)
from kiro_crew.kas_workflows import policy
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


async def _step_refusal(
    self: KasWorkflowRouter,
    params: Mapping[str, Any] | None,
    owner: tuple[str, str],
    *,
    plan: bool = False,
    event: Any = None,
    fire_hooks: bool = True,
    identity: tuple[Any, str | None] | None = None,
) -> tuple[str | None, policy.StepGate, Any]:
    """Judge a step's request: ``(refusal, the tool gate's verdict, identity event)``.

    The identity first (*identity*, read when the request arrived; else built
    here from the reader's caches, unless *event* is the one admission built),
    then the input screen, then the tool
    gate. A refusal rejects the request; the verdict's ``held`` keeps it for a person. A
    check that raises refuses.
    """
    if event is None:
        if params is None:
            lost = HostSaid("identity: the step's request was not kept", DENY_CAUSE_CHECK_FAILED)
            return lost, policy.StepGate(), None
        event, why = identity if identity is not None else _identity_now(self, params, plan=plan)
        if event is None:
            # A check that ran and found no identity it can prove, unless it broke.
            cause = getattr(why, "cause", DENY_CAUSE_UNPROVEN_TOOL)
            refused = HostSaid(f"identity: {why}", cause)
            return refused, policy.StepGate(), None
    answer = _answer(self, owner[0])
    waivers = await _call_waivers(answer, event)
    try:
        reason = await asyncio.to_thread(self._input_screen, event, params, **waivers)
    except Exception:  # noqa: BLE001 -- a screen that cannot run refuses
        logger.warning("workflow step input screen failed; rejecting", exc_info=True)
        unrun = "input screen: the tool-input screen could not run"
        return HostSaid(unrun, DENY_CAUSE_CHECK_FAILED), policy.StepGate(), event
    if reason:
        cause = told_cause(reason)
        return HostSaid(f"input screen: {reason}", cause), policy.StepGate(), event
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
            **waivers,
        )
    except Exception:  # noqa: BLE001 -- a gate that cannot run refuses
        logger.warning("workflow step tool gate failed; rejecting", exc_info=True)
        unrun = "tool gate: the tool gate could not run"
        return HostSaid(unrun, DENY_CAUSE_CHECK_FAILED), policy.StepGate(), event
    if verdict.refusal:
        cause = told_cause(verdict.refusal)
        return HostSaid(f"tool gate: {verdict.refusal}", cause), policy.StepGate(), event
    return None, verdict, event


async def _recheck_refusal(
    self: KasWorkflowRouter, approval: PendingApproval
) -> tuple[str | None, policy.StepGate]:
    """Every admission check again on a held step, before the sweep or a person allows it.

    The operator's rules may have changed since it was held. The identity event
    admission built is judged again (its caches may be gone by now); the
    PreToolUse hooks are not fired a second time. A held step that kept no event
    cannot be judged, and refuses.
    """
    if approval.gate_event is None:
        why = HostSaid("identity: the step's identity was not kept", DENY_CAUSE_CHECK_FAILED)
        return why, policy.StepGate()
    command = approval.raw_command
    if command is not None:
        reason = await _command_refusal(self, approval.workflow_id, command, approval.gate_event)
        if reason:
            return reason, policy.StepGate()
    refusal, gate, _event = await self._step_refusal(
        approval.raw_params,
        (approval.workflow_id, approval.node_id),
        plan=approval.is_plan,
        event=approval.gate_event,
        fire_hooks=False,
    )
    return refusal, gate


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


async def _pin_allowed_programs(approval: PendingApproval) -> None:
    """Record the program files of the shell command a person allowed on a held step's card.

    The chat card's witness (``name_grant.pin_human_approval``), so a later Trust call naming
    the same files passes :func:`_names_granted`. Taken before the answer releases the step.
    """
    from kiro_crew.name_grant import pin_human_approval

    command = _event_command(approval.gate_event)
    if approval.is_plan or approval.command_unreadable or not command:
        return
    await asyncio.to_thread(
        pin_human_approval,
        command,
        shell_loads_no_profile=getattr(approval.gate_event, "shell_loads_no_profile", False)
        is True,
    )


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
) -> None:
    """Write a person's answer to the security event log, as the chat path does.

    *tool_name* and *option_id* are already redacted and capped (``router.py``
    builds them: every redactor call
    stays in the module the security posture registry names). An allow is
    audit-or-ask: a log that cannot be written raises, and the caller leaves the
    step held. A reject is sent whatever the log does.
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
        return
    try:
        await asyncio.to_thread(self._audit, **fields)
    except Exception:  # noqa: BLE001 -- a reject goes out regardless
        logger.warning("workflow step rejection not logged", exc_info=True)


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


def _session_limits(
    self: KasWorkflowRouter, workflow_id: str, limits: tuple[str, ...]
) -> tuple[str, ...]:
    """Which held Bot *limits* a person's yes to a step covers for the chat's session: all
    of them under the chat's Trust, as on the chat's own card, else none."""
    from kiro_crew.dashboard import answering_mode

    answer = _answer(self, workflow_id)
    return limits if answer.mode == answering_mode.TRUST and answer.chat is not None else ()


def _remember_limits(
    self: KasWorkflowRouter, approval: PendingApproval, limits: tuple[str, ...]
) -> None:
    """Keep a person's yes for each of the step's *limits* held now that its card said the
    yes covers (``PendingApproval.session_limits``)."""
    from kiro_crew.dashboard import session_approvals

    now = _session_limits(self, approval.workflow_id, limits)
    if kept := [limit for limit in now if limit in approval.session_limits]:
        chat = _answer(self, approval.workflow_id).chat
        session_approvals.remember(chat, session_approvals.held_kinds((), kept))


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
    own start, or its first notification (:func:`_note_first_sight`). A run it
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


def _note_run_origin(self: KasWorkflowRouter, workflow_id: str, origin: RunOrigin) -> None:
    """Keep whose work *workflow_id* does, for the run's whole life.

    Bounded like the run routes; the oldest goes first, and a run whose entry
    went counts as channel content's again (:func:`_run_origin`). An id longer
    than the mirror holds (``MAX_RUN_ID_CHARS``) is not kept: no step of such a run
    is routed, and no entry counts as channel content's.
    """
    from kiro_crew.kas_workflows.mirror import MAX_RUN_ID_CHARS
    from kiro_crew.kas_workflows.router import MAX_ROUTED_RUNS

    if len(workflow_id) > MAX_RUN_ID_CHARS:
        return
    self._run_origins.pop(workflow_id, None)
    self._run_holds.pop(workflow_id, None)
    self._run_origins[workflow_id] = origin
    while len(self._run_origins) > MAX_ROUTED_RUNS:
        oldest = next(iter(self._run_origins))
        self._run_origins.pop(oldest)
        self._run_holds.pop(oldest, None)
        self.__dict__.get("_outside_answers", {}).pop(oldest, None)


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


def _note_first_sight(self: KasWorkflowRouter, workflow_id: str) -> None:
    """Keep the origin of a run the mirror did not hold before its notification just read.

    A run the chat's model starts shows first this way, while the turn that
    started it still runs: Kiro Agent sends its ``run_start`` once the model's
    ``run_workflow`` call has completed, before that turn's ``turn_end`` and its
    prompt's answer. The chat's turn reader says whose work that turn does; a run
    the mirror would not hold, one whose chat is not known, a
    chat with no reader, or a reader that raises, counts as channel content's.
    """
    slot_key = self.slot_of(workflow_id) if workflow_id in self.mirror else None
    reader = self._slot_turn_channel.get(slot_key) if slot_key else None
    origin = RunOrigin.CHANNEL
    kept: router_base.HeldOrigin | None = None
    try:
        if reader is not None:
            answer = reader()
            if isinstance(answer, router_base.HeldOrigin):
                kept = answer
                origin = RunOrigin(answer.origin)
            else:
                origin = RunOrigin(answer)
    except Exception:  # noqa: BLE001 -- an unreadable turn counts as channel content's
        logger.debug("chat turn's origin unreadable for %s", slot_key, exc_info=True)
        origin, kept = RunOrigin.CHANNEL, None
    _note_run_origin(self, workflow_id, origin)
    if kept is not None and workflow_id in self._run_origins:
        self._run_holds[workflow_id] = kept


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


async def recheck_pending(self: KasWorkflowRouter, approving: Collection[str] = ()) -> int:
    """Judge held approvals again after a chat's approval mode changed.

    Called on every change (the dashboard's mode route and a press on one of the
    chat's own permission requests). Every held tool approval whose chat's mode
    changed since it was last judged meets every admission check again, and a
    refusal rejects it. *approving* names the chats (slot keys) whose own held
    calls the change approved (``slot_approval._sweep_pending_approvals``, the mode
    set to Trust or YOLO): a held step of one of those chats that now reads Trust
    is approved too, whether or not its mode changed. A change to Trust reads, and
    a press on one request, approve no held step. Returns how many were answered here.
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
        approve = (self.slot_of(approval.workflow_id) or "") in approving
        mode = self._current_mode(approval.workflow_id)
        if not approve and mode == self._decided_under.get(key):
            continue  # nothing changed since this one was last judged
        self._decided_under[key] = mode
        refusal, gate = await self._recheck_refusal(approval)
        if self._pending.get(key) is not approval or key in self._answering:
            # Answered, or a person began answering it, meanwhile: not
            # decided here, so a later sweep may still decide it.
            self._decided_under.pop(key, None)
            continue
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
        if not approve or mode != router_base.MODE_TRUST:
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
