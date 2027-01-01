"""Ask a person before a workflow the model starts runs, in the modes that ask.

Under the gateway's ``interactive`` and ``reads`` approval modes (``--approval``, else
the live ``agent.approval_mode``), a sub-agent the model spawns starts only on a rung of the
spawn ladder or on a person's answer. A dynamic workflow the model starts is held to
the same ladder: its ``workflow_run`` call (``source``, ``intent`` or ``workflow``) and
its ``workflow_rerun_subtree`` call reach the launch routes with the internal secret,
and :func:`model_start_refusal` answers before the run is admitted. The rungs are
``subagent_manager.admission.start_rungs.admitting_rung``; past them, ONE prompt goes
through the manager's spawn approval callback, on the surface that shows the session
that asked (a step of a running workflow asks in the chat that started the run, whose
Trust or YOLO answers it), and it stays open as long as a spawn's prompt does. A start a non-owner's channel turn asks
for (``messaging.owner_grants``) climbs none of the owner's rungs (YOLO, a trusted
session, the spawn hook), and its prompt is asked under that mark, as its spawn's
is. A start nobody approves is not run, and
nor is one no surface could show. An approved run is like any other: its steps keep
their own approval behaviour.

The wait holds no MCP worker (``docs/architecture/mcp.md``, "A tool that only waits
returns a ``DeferredTool``"): a start that has to ask is parked here under the prompt's
request id and answered ``202 workflow_start_pending`` as soon as the prompt has
started (one the callback decided before its first wait answers in that request). The tool then posts the same body again with ``approval: <id>`` from a
parked step; each of those waits one ``ASK_WAIT_SLICE_SECS`` slice and is answered
pending again until the prompt is decided. On a yes it goes on to admission and start
as an unasked start does, so the route's own checks run again for it, and the approval
is spent; a refusal answers 403.
A parked start is bound to the session, the route and the body that asked: another
caller, route or body never collects it. ``withdraw: true`` with the id drops it and
its prompt, for a tool call that ended. A body carrying ``approval`` or ``withdraw`` is
answered from the parked start under every mode: an id this process does not hold is
refused, so a collect or a withdrawal never starts a run of its own. At most
``MAX_PARKED_STARTS`` starts are parked at once; past that, a start that has to ask is
refused busy (429 ``workflow_start_busy``) and the parked ones stay collectable and
withdrawable.

The owner's own starts carry no internal secret and never reach the prompt: a
dashboard request, ``/workflow`` typed in a chat (``chat_turn/slash_commands.py``
starts it on the service), the Run button. Nor does a Crew API app's start. Under
``auto`` (the default) and ``yolo`` nothing here asks.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.validation import ASK_WAIT_SLICE_SECS

if TYPE_CHECKING:
    from kiro_crew.dashboard.workflow_step_mode import RunLaunch

logger = logging.getLogger(__name__)

#: The gateway approval modes under which a workflow the model starts asks first.
ASKING_MODES = frozenset({"interactive", "reads"})

#: Seconds a decided start stays collectable when its tool has not come back for it.
START_ASK_KEEP_SECS = 120.0

#: Body fields of the parked-start protocol; the start's own fields are the rest.
_PROTOCOL_FIELDS = ("approval", "withdraw")

#: Starts parked on a prompt at once in this gateway process, open or decided and not
#: yet collected. As ``kas_workflows.router_base.MAX_PENDING_APPROVALS`` for that router.
MAX_PARKED_STARTS = 64

#: The reply a refused start gets. It names no setting: the caller is the model,
#: and the how-to is the operator's (the log line below).
_NOT_APPROVED = "the workflow was not started: a person has to approve it here, and nobody did"
_NO_SURFACE = (
    "the workflow was not started: no surface could show the approval prompt, so nobody "
    "could answer it. Ask the operator to open the dashboard and try again."
)
_BUSY = (
    "the workflow was not started: too many workflow starts are already waiting for "
    "approval here. Try again once some of them are answered."
)
_UNKNOWN = (
    "the workflow was not started: its approval prompt is no longer open here (the "
    "gateway restarted or the prompt was withdrawn). Start it again if you still need it."
)


@dataclass
class _ParkedStart:
    """A start waiting on its prompt, and who may collect it."""

    session_key: str
    tool: str
    fingerprint: str
    decision: asyncio.Task[str]


#: Parked starts by prompt request id (``workflow:<hex>``), for this gateway process.
_PARKED: dict[str, _ParkedStart] = {}


async def _audit(session_key: str, tool: str, outcome: str, reason: str) -> None:
    """Best-effort SEL row, written off the loop while the log is cold.

    As ``decisions._audit``: a warm log's write is an enqueue, and a cold one retries
    the log's set-up on the caller's thread (``no-blocking-call-on-event-loop``).
    """
    from kiro_crew.sel import sel_is_warm

    def _write() -> None:
        # Late-bound, as ``workflows._sel``: tests patch the package-level seam.
        import kiro_crew.dashboard.handlers as handlers

        handlers.sel().log_tool_invocation(
            session_key=session_key,
            source="workflow",
            tool_name=tool,
            outcome=outcome,
            metadata={"reason": reason},
        )

    try:
        if sel_is_warm():
            _write()
        else:
            await asyncio.to_thread(_write)
    except Exception:
        logger.warning("SEL logging failed for a workflow start", exc_info=True)


async def _warm_log() -> None:
    """Build a cold SEL off the loop before a prompt starts.

    The first request waits one loop turn for its prompt (:func:`_collect`), and the
    decision writes its row before it is done: on a cold log that row takes a thread
    hop, which would answer pending a prompt the callback decided at once. A log that
    still fails to build is retried by that row, off the loop as well.
    """
    from kiro_crew.sel import sel_is_warm

    if sel_is_warm():
        return
    import kiro_crew.dashboard.handlers as handlers

    try:
        await asyncio.to_thread(handlers.sel)
    except Exception:
        logger.debug("SEL warm before a workflow start prompt failed", exc_info=True)


def _refusal(message: str, code: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=403)


def _fingerprint(request: web.Request, body: Any) -> str:
    """The route and the start's own fields, so an approval starts only what it showed."""
    fields = {k: v for k, v in body.items() if k not in _PROTOCOL_FIELDS}
    text = json.dumps([request.path, fields], sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Arrival:
    """What the asking turn lends the rungs, read when the request arrives (:func:`read_arrival`)."""

    #: The launch the start makes: the session it follows, and whether the turn follows it.
    launch: RunLaunch
    #: The turn's sender is denied the owner's grants (``messaging.owner_grants``).
    withheld: bool


def read_arrival(request: web.Request) -> Arrival:
    """The asking turn's part in the rungs, read as ``POST /api/spawn`` reads it.

    Read before the route's first await: a turn that ends meanwhile must not lend its
    successor's answer.
    """
    from kiro_crew.dashboard.handlers._shared import _run_of_key
    from kiro_crew.dashboard.workflow_step_mode import RunLaunch, launch_read
    from kiro_crew.messaging import owner_grants

    session_key = request.headers.get("X-Session-Key", "")
    if request.get("internal_auth") is not True:
        # It never asks (model_start_refusal).
        return Arrival(launch=RunLaunch(None, session_key), withheld=False)
    state = request.app["state"]
    return Arrival(
        launch=launch_read(state, session_key),
        withheld=owner_grants.dispatch_withheld(state, session_key, run_of_key=_run_of_key),
    )


def _rung(manager: Any, session_key: str, arrival: Arrival) -> str:
    """The spawn rung that starts this request now, read as the spawn gate reads it."""
    from kiro_crew.subagent_manager.admission.start_rungs import admitting_rung, lineage_root

    admission = getattr(manager, "_admission", None)
    run_id = admission.taskq_parent_id_for(session_key) if admission is not None else ""
    return admitting_rung(
        manager,
        session_key,
        lineage_root(manager, session_key, run_id),
        owner_grants=not arrival.withheld,
        follows=arrival.launch.follows_now,
        job_answers=lambda: arrival.launch.answer().with_no_chat,
    )


async def _decide(
    ask: Any,
    request_id: str,
    reason: str,
    opened: str,
    session_key: str,
    tool: str,
    state: Any,
    arrival: Arrival,
) -> str:
    """Wait on the prompt *reason*, whose card can open *opened*; ``""`` for a yes, else the
    refusal code. A parked start keeps both, so neither is the text it was asked with."""
    from kiro_crew.dashboard.deny_override import asking_for_session
    from kiro_crew.messaging import owner_grants
    from kiro_crew.subagent import SpawnApprovalUnreachable
    from kiro_crew.subagent_backend_guards import run_origin
    from kiro_crew.subagent_host_decision import HostSpawnDecision
    from kiro_crew.subagent_manager.admission.spawn_preview import card_opens

    try:
        # The approver reads both marks, as for a spawn's prompt (``_spawn_with_approval``).
        withheld = arrival.withheld
        lender = "" if withheld else arrival.launch.lender or ""
        with asking_for_session(lender), card_opens(opened):
            answer = await owner_grants.asked_about(
                withheld, ask(request_id, reason, run_origin(session_key, state) or session_key)
            )
    except SpawnApprovalUnreachable:
        logger.warning(
            "Workflow start refused: the approval prompt reached no surface that could "
            "answer it (session=%s). To let the model start workflows without a prompt, "
            "use any one of: turn on Trust for that session in the dashboard; set "
            'hooks.auto_approve_subagent_spawn to true in config.json; or add "subagent" '
            "to hooks.auto_approve_sources.",
            session_key or "<unowned>",
        )
        await _audit(session_key, tool, "rejected_workflow_start", "approval_undeliverable")
        return "workflow_start_unanswerable"
    except asyncio.CancelledError:
        await _audit(session_key, tool, "rejected_workflow_start", "withdrawn")
        raise
    except Exception:
        logger.error("Workflow start approval failed (session=%s)", session_key, exc_info=True)
        await _audit(session_key, tool, "rejected_workflow_start", "approval_failed")
        return "workflow_start_not_approved"
    # An answer the host gave with nobody asked is audited as the host's, with its cause.
    by = f"host:{answer.cause}" if isinstance(answer, HostSpawnDecision) else ""
    if answer:
        await _audit(session_key, tool, "approved_workflow_start", by or "approved")
        return ""
    await _audit(session_key, tool, "rejected_workflow_start", by or "denied")
    return "workflow_start_not_approved"


def _forget(request_id: str, parked: _ParkedStart) -> None:
    """Drop *parked* once decided and either collected or left past its keep time."""

    def _expire() -> None:
        if _PARKED.get(request_id) is parked:
            del _PARKED[request_id]

    def _on_decided(_task: asyncio.Task) -> None:
        asyncio.get_running_loop().call_later(START_ASK_KEEP_SECS, _expire)

    parked.decision.add_done_callback(_on_decided)


async def _collect(
    request_id: Any,
    session_key: str,
    tool: str,
    fingerprint: str,
    body: Any,
    *,
    first: bool = False,
) -> web.Response | None:
    """Answer for a parked start: pending, its refusal, or ``None`` to start it now.

    A collect waits one ``ASK_WAIT_SLICE_SECS`` slice for the answer. The *first*
    request only lets the prompt run up to its first wait: the tool posts it from the
    MCP dispatch worker, which must not wait on a person, so a prompt that is still
    open answers pending at once and the tool's parked step does the waiting.
    """
    parked = _PARKED.get(request_id) if isinstance(request_id, str) else None
    if (
        parked is None
        or parked.session_key != session_key
        or parked.tool != tool
        or parked.fingerprint != fingerprint
    ):
        return _refusal(_UNKNOWN, "workflow_start_not_approved")
    if body.get("withdraw") is True:
        del _PARKED[request_id]
        parked.decision.cancel()
        return web.json_response({"withdrawn": True}, status=200)
    if first:
        await asyncio.sleep(0)
    elif not parked.decision.done():
        await asyncio.wait({parked.decision}, timeout=ASK_WAIT_SLICE_SECS)
    if not parked.decision.done():
        return web.json_response(
            {"code": "workflow_start_pending", "approval": request_id}, status=202
        )
    if _PARKED.get(request_id) is not parked:
        # A second collect for the same prompt (a retried slice) took it first.
        return _refusal(_UNKNOWN, "workflow_start_not_approved")
    del _PARKED[request_id]
    code = (
        "workflow_start_not_approved" if parked.decision.cancelled() else parked.decision.result()
    )
    if code == "":
        return None
    return _refusal(_NO_SURFACE if code == "workflow_start_unanswerable" else _NOT_APPROVED, code)


async def model_start_refusal(
    request: web.Request,
    preview: str,
    body: Any,
    arrival: Arrival,
    tool: str = "workflow_run",
) -> web.Response | None:
    """``None`` when this start may run now, else the reply to return for it.

    *preview* names what would run: the source, the intent, the saved workflow's
    ref or the run being rerun. The prompt shows it followed by the body's ``args``
    when that is a non-empty object, since the routes hand those to the run (a task
    plan with no ``input`` takes ``args.input``); ``spawn_approval_reason`` redacts,
    screens and clips the whole text, each CRLF read as a line break first (a lone
    carriage return still hides the text). *body* is the request's JSON object,
    *arrival* is :func:`read_arrival` read when the request arrived, and *tool*
    is the call it names. A body carrying ``approval`` or ``withdraw`` is answered from
    its parked start under every mode. The reply is a refusal (403), a busy refusal (429)
    past ``MAX_PARKED_STARTS``, ``200 {"withdrawn": true}`` for a withdrawal, or, while
    the prompt is open, ``202 workflow_start_pending`` naming the id to collect it with.
    """
    if request.get("internal_auth") is not True:
        return None
    session_key = request.headers.get("X-Session-Key", "")
    if "approval" in body or "withdraw" in body:
        fingerprint = _fingerprint(request, body)
        return await _collect(body.get("approval"), session_key, tool, fingerprint, body)
    state = request.app["state"]
    from kiro_crew.approval_mode_live import configured_approval_mode

    # The boot copy is the fallback, as for every reader: while the ``agent`` section
    # is degraded the live document holds the default ``auto``, which never asks.
    mode = configured_approval_mode(
        getattr(state, "boot_config", None), getattr(state, "gateway_approval_mode", "")
    )
    if mode not in ASKING_MODES:
        return None
    from kiro_crew.subagent_manager.admission.spawn_preview import (
        openable_text,
        spawn_approval_reason,
    )

    fingerprint = _fingerprint(request, body)
    manager = getattr(state, "subagents", None)
    from kiro_crew.dashboard import answering_mode

    await answering_mode.refresh_job(arrival.launch.lender or "", state)
    rung = _rung(manager, session_key, arrival) if manager is not None else ""
    if rung:
        await _audit(session_key, tool, "auto_approved_workflow_start", rung)
        return None
    ask = getattr(manager, "_on_spawn_approval", None)
    if ask is None:
        await _audit(session_key, tool, "rejected_workflow_start", "no_approval_mechanism")
        return _refusal(_NOT_APPROVED, "workflow_start_not_approved")
    await _warm_log()
    # No await from here to the insert below, so concurrent starts cannot pass the limit.
    if len(_PARKED) >= MAX_PARKED_STARTS:
        logger.warning(
            "Workflow start refused: %d workflow starts are already waiting for approval, "
            "the limit MAX_PARKED_STARTS (session=%s). Answer or deny the open workflow "
            "approval cards first.",
            len(_PARKED),
            session_key or "<unowned>",
        )
        await _audit(session_key, tool, "rejected_workflow_start", "too_many_pending")
        return web.json_response({"error": _BUSY, "code": "workflow_start_busy"}, status=429)
    request_id = f"workflow:{uuid.uuid4().hex[:16]}"
    run_args = body.get("args")
    if isinstance(run_args, dict) and run_args:
        with_args = json.dumps(run_args, sort_keys=True, default=str, ensure_ascii=False)
        preview = f"{preview} args={with_args}"
    preview = preview.replace("\r\n", "\n")
    reason, opened = spawn_approval_reason(preview, tool=tool), openable_text(preview)
    logger.info(
        "Workflow start awaiting approval (request_id=%s, session=%s)",
        request_id,
        session_key or "<unowned>",
    )
    parked = _ParkedStart(
        session_key=session_key,
        tool=tool,
        fingerprint=fingerprint,
        decision=asyncio.ensure_future(
            _decide(ask, request_id, reason, opened, session_key, tool, state, arrival)
        ),
    )
    _PARKED[request_id] = parked
    _forget(request_id, parked)
    return await _collect(request_id, session_key, tool, fingerprint, body, first=True)
