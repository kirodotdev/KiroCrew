"""The KAS workflow router's run, step and recovery controls.

Each maps one dashboard action onto the KAS verb that does it, on the process that
drives the run. Each function here whose first parameter is ``self`` is a
:class:`~kiro_crew.kas_workflows.router.KasWorkflowRouter` method: the class binds it
by name (``retry = _r_controls.retry``), so it reads and writes the router's own state,
and a patch of the method on the class or on an instance reaches every caller. Nothing
here redacts: ``end_step``, whose reply carries KAS's text, stays in ``router.py``, the
module the security posture registry names as the sink.

*owners*, on every action that says what a run does next, is whether the machine's owner
asked. Anyone else's request takes the run out of its chat's mode
(``router_gate._note_outside``), once its checks pass and before its frame goes out.
"""

from __future__ import annotations

import asyncio
import weakref
from typing import TYPE_CHECKING, Any, Callable, Mapping

from kiro_crew.kas_workflows import router_answers as _r_answers
from kiro_crew.kas_workflows import router_gate as _r_gate
from kiro_crew.kas_workflows import router_reads as _r_reads
from kiro_crew.kas_workflows import wire
from kiro_crew.kas_workflows.router_base import (
    _VERBS,
    ACCESS_ENDED,
    CONTROL_METHODS,
    KasWorkflowError,
    StepNotStarted,
    _alive,
    _now_iso,
)

if TYPE_CHECKING:
    from kiro_crew.kas_workflows.router import KasWorkflowRouter


async def control(
    self: KasWorkflowRouter,
    workflow_id: str,
    action: str,
    reason: str | None = None,
    *,
    owners: bool = True,
) -> None:
    method = CONTROL_METHODS.get(action)
    if method is None:
        raise KasWorkflowError(f"Unknown action {action!r}.")
    try:
        params = wire.user_control_params(workflow_id, reason)
    except ValueError as exc:
        raise KasWorkflowError(str(exc)) from exc
    runtime = _alive(self._run_runtime.get(workflow_id))
    if runtime is None:
        status = self.mirror.status(workflow_id)
        if action != "delete" or status not in wire.TERMINAL_RUN_STATUSES:
            raise KasWorkflowError(self._NOT_CONNECTED)
        # A finished run has no driver to race; any process may delete it.
        runtime = await self._reader()
    self._require(runtime, method, _VERBS.get(action, action))
    if method in (wire.METHOD_RESUME, wire.METHOD_RETRY, wire.METHOD_INVOKE):
        if not owners:
            _r_gate._note_outside(self, workflow_id)
        await _redrive(self, runtime, method, params, self._stops_of_run(workflow_id))
    else:
        await self._call(runtime, method, params)
    if action == "delete":
        self.mirror.forget(workflow_id)
        self._run_runtime.pop(workflow_id, None)
        self._step_transcripts.forget_run(workflow_id)
        for key in [k for k, a in self._pending.items() if a.workflow_id == workflow_id]:
            approval = self._pending.pop(key)
            self._drop_claim(approval.claim)
            self._retire(key)
        for key in [k for k, q in self._questions.items() if q.workflow_id == workflow_id]:
            question = self._questions.pop(key)
            self._drop_claim(question.claim)
            self._retire(key)
    self.revision += 1


def _driver(self: KasWorkflowRouter, workflow_id: str) -> Any:
    runtime = _alive(self._run_runtime.get(workflow_id))
    if runtime is None:
        raise KasWorkflowError(self._NOT_CONNECTED)
    return runtime


def _finished_runtime(self: KasWorkflowRouter, workflow_id: str) -> Any:
    """The process that may re-drive a finished run, or None.

    Its last driver while that process lives; otherwise the process of the
    run's chat, but only while the chat's session is still the run's
    parent, since a step's permissions come from that session.
    """
    live = _alive(self._run_runtime.get(workflow_id))
    if live is not None:
        return live
    slot_key = self.slot_of(workflow_id)
    held = self._slot_binding.get(slot_key) if slot_key else None
    parent = self.mirror.parent_of(workflow_id)
    if held is None or parent is None or held[1] != parent:
        return None
    return _alive(held[0])


def _redriven(self: KasWorkflowRouter, workflow_id: str, runtime: Any) -> None:
    """A finished run is running again on *runtime*: it is live in every record."""
    self._route_run(workflow_id, weakref.ref(runtime))
    self._observed_runs.pop(workflow_id, None)
    self._inspected.discard(workflow_id)
    self.revision += 1


async def retry(
    self: KasWorkflowRouter,
    workflow_id: str,
    node_id: str | None = None,
    path: str | None = None,
    *,
    owners: bool = True,
) -> list[str]:
    """Retry every failed/aborted step of a finished run, or one (KAS ``retry``).

    KAS resets the step(s) and their containers and drives the run again.
    It names a step by id alone and resolves the FIRST instance, so a step
    inside a loop iteration is retried only with all failed steps.
    """
    status = self.mirror.status(workflow_id)
    if status not in (wire.STATUS_FAILED, wire.STATUS_ABORTED):
        raise KasWorkflowError("Only a failed or stopped run can be retried.")
    if path:
        if any(
            seg.startswith(wire.ITERATION_SEGMENT_PREFIX)
            for seg in path.strip(wire.NODE_PATH_SEP).split(wire.NODE_PATH_SEP)
        ):
            raise KasWorkflowError(
                "A step inside a loop can only be retried together with every failed step."
            )
        known = self.mirror.node_ids_at(workflow_id, path)
        if known is not None and node_id is not None and known != node_id:
            raise KasWorkflowError("That path is not this step.")
        node_id = node_id or known
    if node_id is not None and self.mirror.instance_status(workflow_id, node_id, path) not in (
        wire.STATUS_FAILED,
        wire.STATUS_ABORTED,
    ):
        raise KasWorkflowError("Only a failed or stopped step can be retried.")
    runtime = self._finished_runtime(workflow_id)
    if runtime is None:
        raise KasWorkflowError(self._NOT_CONNECTED)
    try:
        params = wire.retry_params(workflow_id, node_id)
    except ValueError as exc:
        raise KasWorkflowError(str(exc)) from exc
    self._require(runtime, wire.METHOD_RETRY, "retry")
    if not owners:
        _r_gate._note_outside(self, workflow_id)
    stops = self._stops_of_run(workflow_id)
    response = await _redrive(self, runtime, wire.METHOD_RETRY, params, stops)
    self._redriven(workflow_id, runtime)
    return [n for n in wire.as_list(response.get("retriedNodeIds")) if isinstance(n, str)]


async def restart(self: KasWorkflowRouter, workflow_id: str, *, owners: bool = True) -> None:
    """Run a finished run again from scratch (KAS ``invoke`` on a terminal run)."""
    if self.mirror.status(workflow_id) not in wire.TERMINAL_RUN_STATUSES:
        raise KasWorkflowError("Only a finished run can be run again.")
    runtime = self._finished_runtime(workflow_id)
    if runtime is None:
        raise KasWorkflowError(self._NOT_CONNECTED)
    self._require(runtime, wire.METHOD_INVOKE, "running a workflow again")
    if not owners:
        _r_gate._note_outside(self, workflow_id)
    stops = self._stops_of_run(workflow_id)
    await _redrive(self, runtime, wire.METHOD_INVOKE, {"workflowId": workflow_id}, stops)
    self._redriven(workflow_id, runtime)


async def grant(
    self: KasWorkflowRouter,
    workflow_id: str,
    node_id: str,
    iterations: int,
    reason: str | None = None,
    *,
    owners: bool = True,
) -> None:
    """Grant an exhausted loop more passes and drive it (KAS ``resume`` + ``extendRepeat``).

    Done iterations are kept; KAS re-checks the stop condition first and
    refuses a budget past its cap.
    """
    try:
        params = wire.extend_repeat_params(workflow_id, node_id, iterations, reason)
    except ValueError as exc:
        raise KasWorkflowError(str(exc)) from exc
    driver = self._driver(workflow_id)
    self._require(driver, wire.METHOD_RESUME, "granting more passes")
    if not owners:
        _r_gate._note_outside(self, workflow_id)
    await _redrive(self, driver, wire.METHOD_RESUME, params, self._stops_of_run(workflow_id))
    self.revision += 1


async def cancel_step(
    self: KasWorkflowRouter, workflow_id: str, node_id: str, path: str | None = None
) -> None:
    """Stop one running step (``session/cancel`` on its own session).

    KAS parks that step ``paused`` ("stopped by user"), keeps its session,
    and lets parallel siblings run on; the run settles paused once they
    finish, and Resume or a reply re-drives the step. Any ask still open on
    the step's session is answered ``cancelled``, as ACP requires.
    """
    if path:
        session_id = self.mirror.step_session_at(workflow_id, path)
    else:
        session_id = self.mirror.step_session(workflow_id, node_id)
    if session_id is None:
        raise StepNotStarted("This step has not started.")
    if self.mirror.instance_status(workflow_id, node_id, path) != wire.STATUS_RUNNING:
        raise KasWorkflowError("This step is not running.")
    runtime = self._driver(workflow_id)
    # Marked before the cancel is queued: from here no allow for any of its
    # requests is written, even one already waiting on the write lock.
    self._mark_stopped(session_id)
    try:
        await runtime.send_notification(wire.METHOD_SESSION_CANCEL, {"sessionId": session_id})
    except Exception as exc:  # noqa: BLE001 -- a dead pipe is the run's state to report
        raise KasWorkflowError(f"Kiro Agent did not take the stop: {exc}") from exc
    await self._withdraw_session_asks(session_id)
    self.revision += 1


async def reply_to_step(
    self: KasWorkflowRouter,
    workflow_id: str,
    node_id: str,
    path: str | None,
    text: str,
    *,
    owners: bool = True,
) -> None:
    """Send the person's *text* to a step parked for their next message.

    KAS has no special method for this: a ``session/prompt`` on the step's
    own session is recognised as the paused step's continuation, answered
    ``end_turn`` at once, and the step's turn runs under the workflow. Only
    a step KAS lists as waiting for a reply is sent one (a running step
    would take the prompt as an unrelated chat turn), and only on the
    process driving the run. A step session that process does not hold now
    (it restarted) is loaded first, as KAS's guide prescribes.
    """
    body = (text or "").strip()
    if not body:
        raise KasWorkflowError("Write a reply first.")
    if len(body) > wire.MAX_STEP_REPLY_CHARS:
        raise KasWorkflowError("That reply is too long.")
    if path:
        session_id = self.mirror.step_session_at(workflow_id, path)
    else:
        session_id = self.mirror.step_session(workflow_id, node_id)
    if session_id is None:
        raise StepNotStarted("This step has not started.")
    if not self.mirror.step_awaits_reply(workflow_id, session_id):
        raise KasWorkflowError("This step is not waiting for a reply.")
    runtime = self._driver(workflow_id)
    # One reply per parked step at a time. The waiting check above reads the
    # mirror, which moves only when KAS reports the step running again, so a
    # second reply (a double send, another tab) would pass it too and reach
    # KAS as an unrelated chat turn on the step's session.
    if session_id in self._replies_in_flight:
        raise KasWorkflowError("A reply to this step is already being sent.")
    if not owners:
        _r_gate._note_outside(self, workflow_id)
    self._replies_in_flight.add(session_id)
    try:
        await self._send_step_reply(workflow_id, session_id, runtime, body)
    finally:
        self._replies_in_flight.discard(session_id)
    self.revision += 1


async def answer_question(
    self: KasWorkflowRouter,
    key: str,
    answers: Mapping[str, Any] | None,
    *,
    dismiss: bool = False,
    owners: bool = True,
    still: Callable[[], bool] | None = None,
) -> None:
    """Answer a held question with one offered option or the person's own words, or dismiss it.

    *still*, a teammate's answer's recheck, is asked under the runtime's write lock: False
    sends nothing and leaves the question waiting as it was, logged as not sent.

    The answer goes back on the question's own request: the picked option
    (KAS hands its label to the step as the answer) or, dismissed, "no
    answer" (``cancelled`` on the legacy bridge; on ``_kiro/userInput`` text
    saying the person declined, never read as yes).
    """
    question = self._questions.get(key)
    if question is None:
        raise KasWorkflowError("That question is no longer waiting.")
    if dismiss:
        result: dict[str, Any] = question.dismiss_result(person=True)
    else:
        try:
            result = question.answer_result(answers or {})
        except ValueError as exc:
            raise KasWorkflowError(str(exc).capitalize() + ".") from exc
    # One answer per question at a time: a second one waits for no audit of its own.
    if key in self._answering:
        raise KasWorkflowError("That question is already being answered.")
    self._answering.add(key)
    try:
        await _answer_held_question(self, key, question, result, dismiss, owners, still)
    finally:
        self._answering.discard(key)


async def _answer_held_question(
    self: KasWorkflowRouter,
    key: str,
    question: Any,
    result: dict[str, Any],
    dismiss: bool,
    owners: bool,
    still: Callable[[], bool] | None,
) -> None:
    """:func:`answer_question` once the answer is built and this press holds the key."""
    owner = (question.workflow_id, question.node_id)
    # The person's answer, as the chat path records one (dismissed: decline). The
    # question stays waiting, its notice with it, until the answer is written.
    await self._audit_question(question.claim, "decline" if dismiss else "accept", "person", owner)
    if self._questions.get(key) is not question:
        raise KasWorkflowError("That question is no longer waiting.")
    try:
        sent = await self._send(question.claim, result, still=still)
    except _r_answers.AccessEnded:
        await self._audit_question(question.claim, "not_sent", "access_ended", owner)
        raise KasWorkflowError(ACCESS_ENDED) from None
    if self._questions.get(key) is question:
        self._questions.pop(key, None)
        self.revision += 1
        self._retire(key)
    if not sent:
        await self._audit_question(question.claim, "not_sent", "session_gone", owner)
        raise KasWorkflowError("The step's Kiro Agent session is gone; nothing was answered.")
    if not (owners or dismiss):
        # Once the answer is written: a refused one changes nothing.
        _r_gate._note_outside(self, question.workflow_id)


#: The step statuses whose session can still run a turn: running, or parked.
_STEP_CAN_RUN = frozenset({wire.STATUS_RUNNING, wire.STATUS_PAUSED})


async def set_step_model(
    self: KasWorkflowRouter,
    workflow_id: str,
    node_id: str,
    path: str | None,
    *,
    model: str | None = None,
    effort: str | None = None,
) -> dict[str, str | None]:
    """Change the model or the effort level of a step's next turn; the values now in force.

    Sent as ``session/set_config_option`` on the step's own session, on the
    process driving the run (Kiro Agent loads the session there first when it
    does not hold it). Kiro Agent applies a value from the session's next
    prompt, and a turn already running keeps its own; a step parked for a reply
    takes it for the turn the reply starts, since Kiro Agent does not apply the
    step's own model again to a session it holds. Only a value the session's
    options list (:meth:`StepTranscripts.models`) is sent: Kiro Agent takes any
    model id and then fails the step's next prompt on one it cannot serve, and
    ignores an effort level the model does not take. The model goes first, so
    *effort* is checked against the model it will apply to; an empty *effort*
    picks that model's own default level.
    """
    if model is None and effort is None:
        raise KasWorkflowError("Pick a model or an effort level.")
    if path:
        session_id = self.mirror.step_session_at(workflow_id, path)
    else:
        session_id = self.mirror.step_session(workflow_id, node_id)
    if session_id is None:
        raise StepNotStarted("This step has not started.")
    if (
        self.mirror.status(workflow_id) in wire.TERMINAL_RUN_STATUSES
        or self.mirror.instance_status(workflow_id, node_id, path) not in _STEP_CAN_RUN
    ):
        raise KasWorkflowError("This step has finished, so its model can no longer change.")
    runtime = self._driver(workflow_id)
    reading = self._step_transcripts.models(session_id)
    if reading is None:
        raise KasWorkflowError(
            "Kiro Agent has not reported this step's models yet. Try again in a moment."
        )
    if model is not None and reading.option(model) is None:
        raise KasWorkflowError("Kiro Agent does not offer that model for this step.")
    target = model if model is not None else reading.model
    if effort is not None:
        levels = reading.levels_of(target)
        if not levels:
            raise KasWorkflowError("This step's model takes no effort level.")
        if effort == "":
            option = reading.option(target)
            effort = option.default_effort if option is not None else None
        if effort not in levels:
            raise KasWorkflowError("Kiro Agent does not offer that effort level for this model.")
    # A load the set triggers replays the step's open requests: route them here.
    self._route_step(session_id, weakref.ref(runtime))
    if model is not None and model != reading.model:
        await _set_step_option(self, runtime, session_id, wire.CONFIG_ID_MODEL, model)
    held = self._step_transcripts.models(session_id) or reading
    if effort is not None and effort != held.effort:
        await _set_step_option(self, runtime, session_id, wire.CONFIG_ID_EFFORT, effort)
    held = self._step_transcripts.models(session_id) or reading
    return {"model": held.model, "effort": held.effort}


async def _set_step_option(
    self: KasWorkflowRouter, runtime: Any, session_id: str, config_id: str, value: str
) -> None:
    """Set one option of a step session; its answer is the step's new model reading."""
    answer = await self._call(
        runtime,
        wire.METHOD_SESSION_SET_CONFIG_OPTION,
        {"sessionId": session_id, "configId": config_id, "value": value},
    )
    step = self._step_transcripts.note_models(session_id, answer.get("configOptions"))
    _r_gate._transcript_moved(self, step)


async def _send_step_reply(
    self: KasWorkflowRouter, workflow_id: str, session_id: str, runtime: Any, body: str
) -> None:
    prompt = {"sessionId": session_id, "prompt": [{"type": "text", "text": body}]}
    stops = self._stops_of_session(session_id)  # read before the reply is sent
    try:
        await _prompt_step(self, session_id, runtime, prompt, body, stops)
    except KasWorkflowError:
        cwd = await self._run_project(workflow_id, runtime)
        if not cwd:
            raise
        # A load replays the step's open requests (a plan approval is asked
        # again); they must reach this router, not the runtime's auto-reject.
        self._route_step(session_id, weakref.ref(runtime))

        async def _load() -> None:
            # It also replays the step's whole history, so the kept transcript
            # starts over and is whole again once the load answers.
            step = self.mirror.run_for_step_session(session_id)
            if step is not None:
                self._step_transcripts.open(session_id, step, complete=False)
            answer = await self._call(
                runtime,
                wire.METHOD_SESSION_LOAD,
                {"sessionId": session_id, "cwd": cwd, "mcpServers": []},
            )
            self._step_transcripts.note_models(session_id, answer.get("configOptions"))
            self._step_transcripts.finish_replay(session_id, replayed=True)

        # One load per step at a time: a step chat read meanwhile awaits this one.
        await _r_reads._load_once(self, workflow_id, session_id, _load)
        await _prompt_step(self, session_id, runtime, prompt, body, stops)


async def _redrive(
    self: KasWorkflowRouter,
    runtime: Any,
    method: str,
    params: dict[str, Any],
    stops: dict[str, int],
) -> dict[str, Any]:
    """Send a re-drive; the Stops in *stops* end the moment its successful answer is read.

    The answer's future is held from before the write, so the first request read after
    that answer, the resumed turn's own, finds them ended (``router_answers._settle_redrives``).
    A Stop marked meanwhile has a newer value and stays.
    """
    future: Any = None

    def hold(answer: asyncio.Future[dict[str, Any]]) -> None:
        self._redrives[answer] = stops

    try:
        future = await runtime.send_request_for_answer(method, params, on_registered=hold)
        return await asyncio.wait_for(future, self._timeout)
    except Exception as exc:
        if isinstance(exc, asyncio.TimeoutError):  # no text of its own: AcpRequestTimeout's words
            exc = TimeoutError(f"Request {method} timed out after {self._timeout:g}s")
        raise KasWorkflowError(f"Kiro Agent refused {method.rsplit('/', 1)[-1]}: {exc}") from exc
    finally:
        if future is not None:
            runtime.forget_request(future)  # a no-op once answered
        _r_answers._settle_redrives(self)


async def _prompt_step(
    self: KasWorkflowRouter,
    session_id: str,
    runtime: Any,
    prompt: dict[str, Any],
    body: str,
    stops: dict[str, int],
) -> None:
    """Send the reply *prompt* over *stops*; the step's transcript shows *body* from the send on.

    Kiro Agent sends no ``user_message_chunk`` for a prompt it was sent, so the
    reply is added here. It goes in before the prompt, because the step's answer
    can come down the pipe before this call returns and must read after it; a
    refused prompt takes it out again.
    """
    transcripts = self._step_transcripts
    entry = transcripts.note_reply(session_id, body, _now_iso(self._clock()))
    try:
        await _redrive(self, runtime, wire.METHOD_SESSION_PROMPT, prompt, stops)
    except Exception:
        if entry is not None:
            transcripts.withdraw(session_id, entry)
        raise
    if entry is not None:
        _r_gate._transcript_moved(self, self.mirror.run_for_step_session(session_id))
