"""Task runner API handlers — start, cancel, plan, refine, from-chat, to-chat."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import git_coord
from kiro_crew.chat_names import ClearedName
from kiro_crew.config.fields import _coerce_bool
from kiro_crew.constants import DENY_CAUSE_SURFACE_POLICY
from kiro_crew.credential_cut import cut_head
from kiro_crew.dashboard import sandboxed_internal_caller as _sandboxed
from kiro_crew.dashboard.chat_utils import TEXT_INJECTED_META_KEY
from kiro_crew.dashboard.handlers._shared import (
    _run_of_key,
    internal_memory_scope,
    read_bounded_json,
    require_owner_for_dashboard_caller,
)
from kiro_crew.dashboard.host_sandbox_refusal import plan_error_text
from kiro_crew.dashboard.inbox_settle import settle_paused_run
from kiro_crew.dashboard.request_priority import owner_start_priority
from kiro_crew.dashboard.slot_ownership import (
    APP_ISOLATION_SOURCE,
    TASK_REVIEW_SLOT_PREFIX,
    _record_isolation_denial,
    task_review_session_key,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.task_run_notices import runs_the_bell_leads_to
from kiro_crew.execution_context import ExecutionContext, bind_session_execution
from kiro_crew.hooks import FileTooLargeError, validate_file_path
from kiro_crew.llm_helpers import RefusalHopText, _steer_host_deny, unfinished_turn_error
from kiro_crew.messaging.driver import strip_steering_markers
from kiro_crew.security import (
    is_sensitive_path,
    is_sensitive_resolved_path,
    redact_credentials,
    redact_exfiltration_urls,
)
from kiro_crew.session_directive import strip_quoted_markers
from kiro_crew.shared_crew.turn_gate import TurnRefused
from kiro_crew.start_priority import StartPriority
from kiro_crew.task_planner import plan_to_yaml
from kiro_crew.taskrunner import WorkflowInitializing
from kiro_crew.taskrunner_switch import task_runner_off
from kiro_crew.workflow_memory import capture_admission_execution

if TYPE_CHECKING:
    from kiro_crew.taskrunner import TaskRunner

logger = logging.getLogger(__name__)


async def _taskrunner_request_origin(
    request: web.Request, operation: str = "taskrunner"
) -> tuple[str, web.Response | None]:
    """The session an internal request names, once its transport attests it.

    A named session nothing attests is refused 409 ``member_identity_unavailable``
    (``internal_memory_scope``), so no run is filed under another chat. A caller
    naming none (the host CLI) gets ``""``, a run with no origin, as before.
    """
    if request.get("internal_auth") is not True:
        return "", None
    session = request.headers.get("X-Session-Key", "")
    _, refusal = await internal_memory_scope(request, operation, claimed_session=session or None)
    return ("", refusal) if refusal is not None else (session, None)


async def _foreign_run_refusal(request: web.Request, reference: object) -> web.Response | None:
    """Refuse a sandboxed internal caller on a run another session started.

    *reference* is the run id or name the route takes; the one origin every run it
    names was registered with (``_register_run_origin``) must be the caller's
    attested session. An unknown run, or a name two origins share, has no owner.
    """
    runner = request.app["state"].task_runner
    if runner is None or not await _sandboxed.is_sandboxed_internal_caller(request):
        return None
    runs = runner._runs
    named = (
        [reference]
        if reference in runs
        else [r.task_id for r in runs.values() if r.name == reference]
    )
    origins = {runner._run_session_keys.get(task_id, "") for task_id in named}
    refusal = await _sandboxed.own_target_refusal(request, *(origins if len(origins) == 1 else ()))
    if refusal is None:
        request[_OWN_RUN_SESSION] = await _sandboxed.attested_session(request)
    return refusal


#: The session a sandboxed caller was admitted as by :func:`_foreign_run_refusal`.
_OWN_RUN_SESSION = "taskrunner.own_run_session"


async def _run_gone_refusal(request: web.Request, task_id: str) -> web.Response | None:
    """Synchronously, right before the act: 404 when the admitted run is gone or changed hands.

    A route that awaits between its check and its act (a body read, an admission)
    would otherwise reach the runner's name lookup, which can pick another run.
    """
    session = request.get(_OWN_RUN_SESSION)
    if session is None:
        return None
    runner = request.app["state"].task_runner
    if task_id in runner._runs and _sandboxed.owns_target(
        session, runner._run_session_keys.get(task_id, "")
    ):
        return None
    # The ownership check recorded ``allowed``; this recheck's refusal gets its own row.
    await _sandboxed.audit(request, session, "the run is gone or no longer the caller's own")
    return web.json_response({"error": "not found", "code": "task_not_found"}, status=404)


async def _foreign_refine_refusal(request: web.Request) -> web.Response | None:
    """Refuse a sandboxed internal caller on a refine another session started.

    A refine replaced while the caller is verified is refused 409, so the handler,
    which acts without awaiting after this, acts on the refine that was judged.
    """
    state = request.app["state"]
    # Captured before the first await, so the pair judged is the pair acted on.
    task, origin = getattr(state, "_refine_task", None), getattr(state, "_refine_origin", "")
    if not await _sandboxed.is_sandboxed_internal_caller(request):
        return None
    if (refusal := await _sandboxed.own_target_refusal(request, origin)) is not None:
        return refusal
    if state._refine_task is not task or state._refine_origin != origin:
        session = await _sandboxed.attested_session(request)
        await _sandboxed.audit(request, session, "the refine changed", outcome="error")
        return web.json_response(
            {"error": "the refine changed; ask again", "code": "refine_changed"}, status=409
        )
    return None


def _canonical_task_reference(runner: TaskRunner, reference: str, *, first: bool = False) -> str:
    runs = runner._runs
    if reference in runs:
        return reference
    matches = [run for run in runs.values() if run.name == reference]
    return matches[0 if first else -1].task_id if matches else reference


#: ``DashboardState`` attribute mapping a run completion to the key of the chat slot
#: opened for it, or to an ``asyncio.Event`` while that slot is being opened.
_RESULT_SLOTS_ATTR = "_task_result_slots"
_RESULT_SLOTS_MAX = 512


#: The ask the plan chat opens with, ahead of the plan, so the agent's first turn
#: helps refine the plan before it runs instead of summarizing or starting it.
PLAN_CHAT_ASK = "Review this plan and suggest improvements before it runs."


#: Statuses a run passes through on its way to the one it settles on during cleanup.
_SETTLING_STATUS = {"cancelling": "cancelled", "pausing": "paused"}


def _completion_identity(run, branch: str) -> tuple[str, float, str, str]:
    """One run attempt in one state: executing, resuming and retrying each stamp a new start.

    The status separates a click while the run is still going from a click on its
    outcome, so the outcome's results and prompt reach a chat of their own. A
    status the run settles out of during cleanup counts as the one it settles on.
    The finish time is not part of it: the runner announces a completion and then
    stamps the finish time again once its sessions are cleaned up, so a click on
    either side of that cleanup is still the same attempt.
    """
    status = _SETTLING_STATUS.get(run.status, run.status)
    return (run.task_id, run.started_at, status, branch)


async def _open_result_slot(state: DashboardState, task_id: str, execution):
    """A new slot continuing the run's exact execution, or a plain chat without one."""
    if execution is None:
        return state.get_or_create_slot()
    token = uuid.uuid4().hex
    # Minted together: the slot ownership checkpoint reads this link as the tab's
    # own session (``slot_ownership.own_session_key``), so its owner app keeps it.
    session_key = task_review_session_key(task_id, token)
    await asyncio.to_thread(bind_session_execution, session_key, execution)
    slot = state.get_or_create_slot(
        ClearedName(f"{TASK_REVIEW_SLOT_PREFIX}{token}"),
        linked_session_key=session_key,
        memory_mode=execution.memory_mode,
    )
    slot.memory_store = execution.store.legacy_name
    slot.memory_mode = execution.memory_mode
    slot.agent = execution.selection_name or execution.template_id
    slot._app = execution.app
    return slot


async def _task_result_slot(request: web.Request, state: DashboardState, task_id: str, branch: str):
    """The chat slot continuing one completion of *task_id*, and whether it is new.

    A run attempt in one state (the run's start time and status) opens one slot per
    *branch*: ``review``, or ``plan:`` and a digest of the plan summary, so an edited
    plan opens a slot of its own. While that slot is open every call returns it
    with ``False``, so a repeated click lands on the conversation already working in
    the run's directory instead of starting a second agent there. A retry's or a
    resume's new start time opens a new slot, as does the run reaching its outcome
    after a click while it was going, and a call after the slot was closed.
    """
    run = state.task_runner._runs.get(task_id) if state.task_runner else None
    if run is None:
        return state.get_or_create_slot(), True
    slots = getattr(state, _RESULT_SLOTS_ATTR, None)
    if slots is None:
        slots = OrderedDict()
        setattr(state, _RESULT_SLOTS_ATTR, slots)
    identity = _completion_identity(run, branch)
    while isinstance(entry := slots.get(identity), asyncio.Event):
        # Another call is opening this completion's slot; its outcome decides this one.
        await entry.wait()
    live = state.get_slot(entry) if entry else None
    if live is not None:
        return live, False
    opening = asyncio.Event()
    slots[identity] = opening
    try:
        slot = await _open_result_slot(state, task_id, run.execution_context)
        slots[identity] = slot.key
    except BaseException:
        slots.pop(identity, None)
        raise
    finally:
        opening.set()
    slots.move_to_end(identity)
    while len(slots) > _RESULT_SLOTS_MAX:
        slots.popitem(last=False)
    return slot, True


def _sel():
    """Late-binding _sel() for test monkeypatch compatibility."""
    import kiro_crew.dashboard.handlers as _pkg  # noqa: F811

    return _pkg.sel()


async def _task_runner_disabled() -> web.Response | None:
    """409 while Task Runner is turned off (``taskrunner.enabled``, or the ``apps`` policy).

    The code stays ``app_disabled``, the answer every start gave while Task Runner was
    an app, so a client reading it needs no change.
    """
    if (refusal := await asyncio.to_thread(task_runner_off)) is None:
        return None
    return web.json_response({"error": refusal, "code": "app_disabled"}, status=409)


async def _gate_auto_approve(
    request: web.Request, requested: bool, claimed_source, endpoint: str
) -> bool:
    """Provenance gate for per-run auto-approve, shared by every launch endpoint.

    Per-run trust is a human-at-the-dashboard decision, so it is honored ONLY for a
    dashboard-context request — ``request["app"] == ""`` (set by
    ``token_auth_middleware`` for the dashboard itself) and not admitted through
    the internal secret (``request["internal_auth"]``), which blocks an
    app/proxy-embedded caller from minting trust even while claiming
    ``source: "dashboard"``. When a caller declares a ``source`` (the start
    endpoint), it must be the literal ``"dashboard"`` (checked on the raw claimed
    value so an omitted/unknown source cannot inherit trust via coercion). The
    grant decision is SEL-audited (claimed-vs-resolved source + request app), so a
    machine grant cannot masquerade as a human one without a trace. Residual: a raw
    token-holder is indistinguishable from the dashboard UI (gateway trust model is
    "token == user"); a sub-principal auth model is a platform-level follow-up.

    ``claimed_source=None`` means the endpoint carries no source claim (e.g.
    ``/execute`` operates on an existing run) — only the app-context check applies.
    """
    request_app = request.get("app", "")
    granted = requested
    # A caller admitted by ``X-Internal-Secret`` carries no ``app`` claim, so it
    # would read as the dashboard; it is a machine caller and never grants trust.
    if requested and (
        request_app != ""
        or request.get("internal_auth") is True
        or (claimed_source is not None and claimed_source != "dashboard")
    ):
        granted = False
    if requested:
        try:
            # Offloaded to a worker thread: critical=True writes SYNCHRONOUSLY and
            # RAISES on a sink failure (so an unwritable/full SEL store reaches the
            # except below and fails the grant closed — the default critical=False
            # only queues the write and would swallow an async failure). Running
            # that synchronous flush inline would block the gateway event loop
            # (no-blocking-call-on-event-loop), so it is awaited via to_thread:
            # off the loop, yet the await still propagates a write failure here.
            # The whole call — INCLUDING the _sel() lookup (which may lazily
            # initialize the log) — runs in the worker so nothing touches the loop.
            await asyncio.to_thread(
                lambda: _sel().log_tool_invocation(
                    session_key="dashboard",
                    source="taskrunner",
                    tool_name="auto_approve_grant",
                    outcome="granted" if granted else "denied",
                    metadata={
                        "endpoint": endpoint,
                        "claimed_source": str(claimed_source),
                        "request_app": str(request_app),
                    },
                    critical=True,
                )
            )
        except Exception:
            # The audit write is a fallible side-effect. Contain it HERE so the
            # invariant holds for EVERY caller (current and future) rather than
            # relying on each endpoint to remember to wrap the gate in try/except
            # (CWE-755 — an unsanitized traceback would otherwise escape as a
            # 500). Fail closed: a grant we could not audit is downgraded to
            # denied, never silently honored.
            logger.exception(
                "auto_approve grant audit-write failed for endpoint=%s; failing closed",
                endpoint,
            )
            return False
    return granted


def _not_own_agent() -> web.Response:
    """The answer to an app caller that names an agent it may not run."""
    return web.json_response(
        {
            "error": "an app may name only its own agents, by their declared name; a begun run keeps its own",
            "code": "not_own_agent",
        },
        status=403,
    )


def _kept_agent(runner: Any, task_id: str) -> str | None:
    """The agent execute leaves on a run that has begun, by the runner's own test; else ``None``."""
    run = runner._runs.get(task_id)
    return None if run is None or run.status == "planned" else str(run.agent or "")


def _own_filed_stem(app: str, agent: str) -> bool:
    """Whether *agent* is the ``<app>--<name>`` stem the app bridge filed an agent of *app* under.

    The only name of a spec that declares none: the session resolver picks its file by stem.
    Own only when *app*'s manifest lists the stem, read where registration reads it, and the
    resolver picks ``<agent>.json`` in the user agents folder. Blocking; a fault is not own.
    """
    from kiro_crew.agent import session_agent_spec_path
    from kiro_crew.apps.manager import app_dir
    from kiro_crew.apps.manager_lookup import _declared_agents
    from kiro_crew.config.paths import kiro_agents_dir

    try:
        declared = _declared_agents(app_dir(app)) if agent.startswith(f"{app}--") else None
        if declared is None or agent not in declared[2]:
            return False
        path = session_agent_spec_path(agent)
        return (
            path is not None
            and path.parent.resolve() == kiro_agents_dir().resolve()
            and path.name == f"{agent}.json"
        )
    except Exception:  # noqa: BLE001 - a proof that cannot run is not the app's own agent
        logger.warning("%s: filed agent stem unresolved; not own", app, exc_info=True)
        return False


def _foreign_agent_reason(
    agent: object, app: str, operation: str, kept: str | None = None, defer_allow: bool = False
) -> str:
    """Why *app* may not name *agent*, or ``""`` for one of its own. Blocking; fails closed.

    *kept* is :func:`_kept_agent`'s answer on execute: a run that has begun keeps its
    agent, so a name it would not run is refused too.
    The proof is the one ``ctx.turns`` holds a turn to (``_not_own_denial``): the
    resolver a step session starts from (``agent.spec_pins`` applied) must pick the
    file the app bridge wrote for this app and this name. The agents roster is not
    asked: it keeps one row per name, so it cannot say which file a pin chose.
    A name that proof refuses is still own as that file's stem (:func:`_own_filed_stem`).
    Either answer files its :func:`_agent_row` here, the allow unless *defer_allow*.
    """
    from kiro_crew.apps.agent_turn_sdk import _not_own_denial

    if isinstance(agent, str):
        reason = _not_own_denial(app, agent) or ""
        if reason and _own_filed_stem(app, agent):
            reason = ""
        if not reason and kept not in (None, agent):
            reason = f"app {app!r} named {agent!r} on a run that keeps agent {kept!r}"
    else:
        reason = f"app {app!r} named an agent that is not a string"
    if reason or not defer_allow:
        _agent_row(app, operation, agent, reason)
    return reason


def _agent_row(app: str, operation: str, agent: object, refusal: str = "") -> None:
    """One app-isolation SEL row for *app*'s named agent. Blocking; a log fault changes no answer."""
    if refusal:
        _record_isolation_denial(app, operation, "agent=", refusal)
        return
    try:
        _sel().log_api_access(
            caller=app,
            operation=operation,
            outcome="allowed",
            source=APP_ISOLATION_SOURCE,
            resources=f"agent={agent}",
        )
    except Exception:  # noqa: BLE001 - a log fault must not refuse the app's own agent
        logger.warning("failed to record an app-isolation allow", exc_info=True)


async def _foreign_agent_refusal(
    request: web.Request, agent: object, endpoint: str, kept: str | None = None
) -> web.Response | None:
    """403 for an app caller that names an agent that is not one of its own.

    The proof (:func:`_foreign_agent_reason`) reads the agents directory, so it runs off
    the loop. Not judged: a request that names no agent (absent, ``null`` or ``""``), the
    owner's dashboard (``request["app"] == ""``) and an internal caller with no app claim.
    """
    app = request.get("app")
    if not app or agent is None or agent == "":
        return None
    operation = f"taskrunner.{endpoint}"
    # Execute files its one row itself, when the request ends (``api_taskrunner_execute_plan``).
    defer = endpoint == "execute"
    check = asyncio.ensure_future(
        asyncio.to_thread(_foreign_agent_reason, agent, app, operation, kept, defer)
    )
    try:
        reason = await asyncio.shield(check)
    except asyncio.CancelledError:  # the check ends, and an allow still files its deferred row
        await _drain_worker(check)
        if defer and not check.exception() and not check.result():
            await _file_agent_row(app, operation, agent)
        raise
    return _not_own_agent() if reason else None


async def _file_agent_row(app: str, operation: str, agent: object, refusal: str = "") -> None:
    """:func:`_agent_row` off the loop. A cancel never drops the write: it waits, then goes on."""
    worker = asyncio.ensure_future(asyncio.to_thread(_agent_row, app, operation, agent, refusal))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        await _drain_worker(worker)
        raise


# ── Task Runner ──


async def api_taskrunner_status(request: web.Request) -> web.Response:
    """GET /api/taskrunner — current task runner status."""
    # Each run's task bodies and lessons are the owner's, as its plan is.
    denied = await require_owner_for_dashboard_caller(request, "taskrunner.status")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"running": False, "available": False})
    data = state.task_runner.status()
    origin, refusal = await _taskrunner_request_origin(request)
    if refusal is not None:
        return refusal
    visible_sources = {"text", "spec", "file", "chat", "dashboard", "mcp", "yaml"}
    asked_about = runs_the_bell_leads_to(state, data["runs"])
    data["runs"] = [
        r
        for r in data["runs"]
        if r.get("source") in visible_sources or r.get("task_id") in asked_about
    ]
    if await _sandboxed.is_sandboxed_internal_caller(request):
        own = await _sandboxed.attested_session(request)
        origins = state.task_runner._run_session_keys
        data["runs"] = [
            r
            for r in data["runs"]
            if _sandboxed.owns_target(own, origins.get(r.get("task_id"), ""))
        ]
        await _sandboxed.audit(
            request,
            own,
            outcome="allowed",
            operation="taskrunner.status",
            resources=f"runs={len(data['runs'])}",
        )
        # The top-level agent is the latest run's; here, the latest run it can see.
        # The registry keeps runs oldest first, as ``current_run`` reads them.
        data["agent"] = data["runs"][-1].get("agent", "") if data["runs"] else ""
    data["running"] = any(row.get("running") for row in data["runs"])
    for run in data["runs"]:
        if run.get("error"):
            run["error"] = redact_exfiltration_urls(run["error"])[0]
            run["error"] = redact_credentials(run["error"])[0]
        for step in run.get("task_details", []):
            for field in ("title", "description", "result", "error"):
                if step.get(field):
                    step[field] = redact_exfiltration_urls(step[field])[0]
                    step[field] = redact_credentials(step[field])[0]
        if run.get("lessons_learned"):
            # lessons_learned is list[str] of LLM-generated text — redact each
            # element (same untrusted-string class as the fields above).
            run["lessons_learned"] = [
                redact_credentials(redact_exfiltration_urls(lesson)[0])[0]
                for lesson in run["lessons_learned"]
            ]
    data["available"] = True
    # Pre-fill value for the UI's per-run workspace-folder selector: the
    # configured workspace_dir if set, else the default per-run base directory.
    # str-coerced so the payload always JSON-serializes.
    _ws = state.task_runner._workspace_dir
    data["default_workspace_dir"] = str(_ws) if _ws else str(state.task_runner._work_dir)
    return web.json_response(data)


def _validate_spec_path(raw: str) -> tuple[str | None, str]:
    """Resolve and validate a caller-supplied spec path off the event loop.

    Returns ``(resolved_path, "")`` on success, or ``(None, code)`` where
    ``code`` is the machine-readable failure identifier the handler maps to
    its error response (``invalid_spec_path`` or ``access_denied``).

    Canonicalization goes through :func:`hooks.validate_file_path`, the same
    gate the dashboard's file I/O uses: it screens a Windows UNC path AND a
    local reparse point whose target is a UNC share (a link that launders the
    probe past a lexical UNC check) BEFORE any ``realpath``/``stat`` follows it,
    so a caller-supplied spec can never make the gateway authenticate outbound
    to an attacker-named SMB host.

    ``validate_file_path`` folds every rejection -- unrepresentable, UNC/link
    laundered, and sensitive -- into ``None``.  A sensitive credential path must
    keep answering ``access_denied`` (403) rather than ``invalid_spec_path``
    (400), so a rejection is re-classified against a LINK-FREE lexical
    sensitivity check on the anchored spelling: it never resolves a link, so it
    cannot itself open the SMB connection the screen just refused, and a
    non-sensitive rejection (the laundered/UNC case) stays ``invalid_spec_path``.
    """
    canonical = validate_file_path(raw)
    if canonical is None:
        anchored = os.path.abspath(os.path.expanduser(raw))
        if is_sensitive_resolved_path(anchored, follow_expansions=False):
            return None, "access_denied"
        return None, "invalid_spec_path"
    if ".." in Path(raw).parts or not Path(canonical).is_file():
        return None, "invalid_spec_path"
    if is_sensitive_path(canonical):
        return None, "access_denied"
    return canonical, ""


def _write_inline_spec(work_dir: str | Path, content: str) -> Path:
    """Materialize an inline spec. Blocking; call from a worker thread."""
    fpath = Path(work_dir) / f"TASK_{uuid.uuid4().hex[:8]}.md"
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_text(content, encoding="utf-8")
    return fpath


def _make_plan_dir(work_dir: Path) -> tuple[str, Path]:
    """Claim a fresh plan directory. Blocking; call from a worker thread."""
    while True:
        new_id = f"plan_{uuid.uuid4().hex[:8]}"
        task_dir = work_dir / new_id
        try:
            task_dir.mkdir(parents=True, exist_ok=False)
            return new_id, task_dir
        except FileExistsError:
            continue


async def _drain_worker(worker: asyncio.Task) -> None:
    """Wait for an already-dispatched worker across repeated cancellation.

    Cancelling ``asyncio.to_thread`` never stops its thread.  An owned file or
    directory could otherwise appear after the handler has lost the path needed
    to remove it.  Callers drain first, inspect the worker result, clean up, and
    only then propagate cancellation.
    """
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            continue
        except Exception:
            break


async def _remove_owned_path(path: Path, *, directory: bool = False) -> None:
    """Remove a handler-owned path off-loop and settle the worker on cancel."""
    operation = path.rmdir if directory else lambda: path.unlink(missing_ok=True)
    worker = asyncio.create_task(asyncio.to_thread(operation))
    try:
        await asyncio.shield(worker)
    except asyncio.CancelledError:
        await _drain_worker(worker)
        raise


async def _materialize_inline_spec(work_dir: str | Path, content: str) -> Path:
    """Write an inline spec without letting cancellation orphan the result."""
    worker = asyncio.create_task(asyncio.to_thread(_write_inline_spec, work_dir, content))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError as cancelled:
        await _drain_worker(worker)
        try:
            fpath = worker.result()
        except Exception:
            pass
        else:
            try:
                await _remove_owned_path(fpath)
            except asyncio.CancelledError:
                pass
            except OSError:
                logger.warning("failed to remove cancelled inline spec %s", fpath, exc_info=True)
        raise cancelled


def _spec_retained_by_run(state: DashboardState, spec_path: Path) -> bool:
    """True when a registered run still references *spec_path* as its spec.

    ``start_background`` can be cancelled AFTER it registered the run
    placeholder (its internal rollback covers only the persistence hop), in
    which case the run — and the dashboard surface reading it — legitimately
    owns the spec file now: deleting it would corrupt a retained run. Ownership
    of a handler-created spec transfers the moment any run records its path.
    """
    runner = state.task_runner
    if runner is None:
        return False
    target = str(spec_path)
    return any(run.spec_path == target for run in runner._runs.values())


async def _claim_plan_dir(work_dir: Path) -> tuple[str, Path]:
    """Claim a plan directory without letting cancellation orphan the result."""
    worker = asyncio.create_task(asyncio.to_thread(_make_plan_dir, work_dir))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError as cancelled:
        await _drain_worker(worker)
        try:
            _new_id, task_dir = worker.result()
        except Exception:
            # The claim failed, so there is no directory to remove.
            pass
        else:
            try:
                await _remove_owned_path(task_dir, directory=True)
            except asyncio.CancelledError:
                pass
            except OSError:
                logger.warning(
                    "failed to remove cancelled chat plan directory %s",
                    task_dir,
                    exc_info=True,
                )
        raise cancelled


class _RunNotLinked(Exception):
    """The admitted record could not take the run's id, so the run must not start."""


def _not_linked_response() -> web.Response:
    from kiro_crew.shared_crew.admission_gate import Admission

    return Admission(None, "rejected", store_unavailable=True).refusal_response()


async def _link_existing_run(run_admission: Any, task_id: str) -> web.Response | None:
    """Link a resumed run's id before the runner sets it running; a refusal if it cannot."""
    from kiro_crew.shared_crew.admission_run_link import link_run

    if await link_run(run_admission, task_id):
        return None
    await run_admission.abandon()
    return _not_linked_response()


async def api_taskrunner_start(request: web.Request) -> web.Response:
    """POST /api/taskrunner — start a task from a spec file path or inline content.

    Body: ``{"spec": "path/to/file.md"}`` or ``{"spec": "__inline__:# Task content..."}``
    Inline specs are written to a temp file in the work directory.
    Every step gets the memory group unless the body sends ``"include_memory":
    false``. ``"memory_default": true`` (sent only by the model's ``task_run``
    when the call named no include_memory) lets ``agent.subagent_memory`` decide.
    """
    from kiro_crew.messaging import owner_grants

    # Read before the first await, as ``api_spawn`` reads it; it only takes grants away.
    withheld = owner_grants.dispatch_withheld(
        request.app["state"], request.headers.get("X-Session-Key", ""), run_of_key=_run_of_key
    )
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.start")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    origin, refusal = await _taskrunner_request_origin(request)
    if refusal is not None:
        return refusal
    execution = await capture_admission_execution(
        state.task_runner._ctx, origin, capture_fn=state.task_runner._capture_execution
    )
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    foreign = await _foreign_agent_refusal(request, body.get("agent", ""), "start")
    if foreign is not None:
        return foreign
    spec_path = body.get("spec", "")
    if not spec_path:
        return web.json_response({"error": "spec path required"}, status=400)
    if not isinstance(spec_path, str):
        return web.json_response(
            {"error": "spec must be a string", "code": "invalid_field_type"}, status=400
        )

    # Validate non-inline paths against traversal, then forward the *validated*
    # resolved path (not the raw input) to the sink below so the guard and the
    # use share one value — no gap where spec_path could differ from what was
    # checked, and the containment guard is visible to static analysis.
    if not spec_path.startswith("__inline__:"):
        validated, failure = await asyncio.to_thread(_validate_spec_path, spec_path)
        if validated is None:
            if failure == "access_denied":
                return web.json_response(
                    {"error": "access denied", "code": "access_denied"}, status=403
                )
            return web.json_response(
                {"error": "invalid spec path", "code": "invalid_spec_path"}, status=400
            )
        spec_path = validated

    # Checked before the inline spec is written, so a refusal leaves nothing behind.
    if (disabled := await _task_runner_disabled()) is not None:
        return disabled

    # Fair admission (Shared Crew): a background run starts now or is refused,
    # before the inline spec is written so a refusal leaves nothing behind.
    from kiro_crew.shared_crew.admission import OperationKind
    from kiro_crew.shared_crew.admission_entry import admit_background_run, taskrunner_probe
    from kiro_crew.shared_crew.admission_run_link import link_run
    from kiro_crew.shared_crew.containment import principal_scope

    # Only an explicit false withholds memory; absent, null or any other value keeps it.
    include_memory = body.get("include_memory") is not False
    memory_default = body.get("memory_default") is True
    runner = state.task_runner
    run_admission = await admit_background_run(
        request,
        operation=OperationKind.TASK,
        session_key=origin,
        probe=taskrunner_probe(runner),
        cancel=lambda task_id: runner.cancel(task_id, exact=True),
        body=(
            spec_path,
            body.get("agent", ""),
            body.get("name", ""),
            body.get("workspace_dir", ""),
            body.get("source"),
            body.get("auto_approve") is True,
            include_memory,
            memory_default,
        ),
    )
    if run_admission.rejected:
        return run_admission.refusal_response()
    if run_admission.replayed:
        from kiro_crew.shared_crew.admission_entry import background_replay_response

        return background_replay_response(run_admission, execution_key="task_id")
    run_principal = None if run_admission.work is None else run_admission.work.budget_key

    # Handle inline spec content
    created_spec: Path | None = None
    inline_content: str | None = None
    try:
        if spec_path.startswith("__inline__:"):
            content = spec_path[len("__inline__:") :]
            if not content.strip():
                await run_admission.abandon()
                return web.json_response({"error": "empty spec content"}, status=400)
            work_dir = state.task_runner._work_dir
            if execution.memory_mode == "persistent":
                # The write goes through the shielded helper so a cancelled request
                # cannot orphan a half-written spec in the work dir.
                created_spec = await _materialize_inline_spec(work_dir, content)
                fpath = created_spec
            else:
                # A restricted run keeps the body in memory and must leave no
                # TASK_*.md behind; the unwritten path identifies its spec.
                inline_content = content
                fpath = Path(work_dir) / f"TASK_{uuid.uuid4().hex[:8]}.md"
            spec_path = str(fpath)

        agent = body.get("agent", "")
        task_name = body.get("name", "")
        workspace_dir = body.get("workspace_dir", "")
        allowed_sources = {"dashboard", "text", "spec", "file", "chat", "mcp", "cron", "yaml"}
        claimed_source = body.get("source")
        source = claimed_source if claimed_source in allowed_sources else "dashboard"
        # Deny-by-default (`is True`) + shared provenance gate (dashboard-context only).
        auto_approve = await _gate_auto_approve(
            request, body.get("auto_approve") is True, claimed_source, endpoint="start"
        )
        # The runner persists the run before ``attach_child``, and resumes a run
        # it finds running after a restart: the record names the id first.
        run_id = "" if run_principal is None else str(runner.mint_task_id(spec_path))
        if run_id and not await link_run(run_admission, run_id):
            raise _RunNotLinked
        with principal_scope(run_principal), owner_grants.dispatching(withheld):
            task_id = await state.task_runner.start_background(
                spec_path,
                agent=agent,
                name=task_name,
                source=source,
                workspace_dir=workspace_dir,
                auto_approve=auto_approve,
                session_key=origin,
                execution_context=execution,
                include_memory=include_memory,
                memory_default=memory_default,
                **({"input_content": inline_content} if inline_content is not None else {}),
                **({"task_id": run_id} if run_id else {}),
            )
    except BaseException as exc:
        await run_admission.abandon()
        # The handler owns the temp file ONLY when it created it AND no run
        # retains it: a rejected start must not strand TASK_*.md orphans in
        # the work dir, an external spec the caller passed by path must never
        # be deleted, and a spec a registered run still references must never
        # be deleted either — ``start_background`` cancelled after admission
        # retains the run placeholder (its rollback covers only the
        # persistence hop), so ownership has transferred to the run.
        # ``BaseException`` (mirroring the from_chat rollback below) so a
        # request cancelled during ``start_background`` also cleans up — the
        # spec-write hop is shielded, so the very next await is the one that
        # can leak, and this cleanup covers it.
        # Cleanup is best-effort — its failure must not replace the startup
        # error the client is about to receive.
        if created_spec is not None and not _spec_retained_by_run(state, created_spec):
            try:
                await _remove_owned_path(created_spec)
            except asyncio.CancelledError:
                # The removal worker was drained to completion; the pending
                # cancellation is re-delivered by the raise below / next await.
                pass
            except OSError:
                logger.warning(
                    "failed to remove inline spec %s after a rejected start",
                    created_spec,
                    exc_info=True,
                )
        if not isinstance(exc, Exception):
            raise  # CancelledError and friends: propagate after cleanup.
        if isinstance(exc, _RunNotLinked):
            return _not_linked_response()
        if isinstance(exc, WorkflowInitializing):
            return web.json_response({"error": str(exc), "code": exc.code}, status=503)
        return web.json_response({"error": str(exc)}, status=400)
    # The run's workers use ``taskrunner:<id>:...`` keys, which inherit this binding.
    await run_admission.attach_child(
        str(task_id), session_key=origin, also=(f"taskrunner:{task_id}",)
    )
    return web.json_response({"ok": True, "spec": spec_path, "task_id": task_id})


async def api_taskrunner_cancel(request: web.Request) -> web.Response:
    """POST /api/taskrunner/cancel — cancel a specific or all running tasks."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.cancel")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    body, body_err = await read_bounded_json(request, allow_absent=True)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    task_id = body.get("task_id")
    if task_id is not None and not isinstance(task_id, str):
        return web.json_response(
            {"error": "task_id must be a string", "code": "invalid_task_id"}, status=400
        )
    exact = request.get("internal_auth") is True
    if exact and task_id and task_id not in state.task_runner._runs:
        return web.json_response(
            {"error": "Use the task's canonical ID.", "code": "task_scope_denied"}, status=404
        )
    if task_id and (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    if not task_id and request.get("internal_auth") is True:
        _, refusal = await _taskrunner_request_origin(request)
        if refusal is not None:
            return refusal
        return web.json_response(
            {"error": "task_id required", "code": "task_scope_denied"}, status=403
        )
    if exact:
        state.task_runner.cancel(task_id, exact=True)
    else:
        state.task_runner.cancel(task_id)
    return web.json_response({"ok": True})


async def api_taskrunner_pause(request: web.Request) -> web.Response:
    """POST /api/taskrunner/{task_id}/pause — pause a running task (resumable via execute)."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.pause")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    task_id = _canonical_task_reference(
        state.task_runner, request.match_info["task_id"], first=True
    )
    # The canonical id, so the run judged is the run paused: a rename while the
    # caller is verified cannot point the name at another run.
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    runner = state.task_runner
    if (gone := await _run_gone_refusal(request, task_id)) is not None:
        return gone
    run = runner._runs.get(task_id)
    if not run:
        matches = [r for r in runner._runs.values() if r.name == task_id]
        run = matches[0] if matches else None
    if not run:
        _sel().log_tool_invocation(
            session_key="api",
            source="dashboard",
            tool_name="taskrunner_pause",
            outcome="error",
            resources=task_id,
            metadata={"reason": "not found"},
        )
        return web.json_response({"error": "not found"}, status=404)
    if run.status != "running":
        _sel().log_tool_invocation(
            session_key="api",
            source="dashboard",
            tool_name="taskrunner_pause",
            outcome="denied",
            resources=run.task_id,
            metadata={"reason": f"status={run.status}"},
        )
        return web.json_response({"error": f"cannot pause (status={run.status})"}, status=409)
    runner.pause(run.task_id)
    _sel().log_tool_invocation(
        session_key="api",
        source="dashboard",
        tool_name="taskrunner_pause",
        outcome="success",
        resources=run.task_id,
    )
    return web.json_response({"ok": True, "message": "Paused — use execute to resume"})


async def api_taskrunner_delete(request: web.Request) -> web.Response:
    """DELETE /api/taskrunner/{task_id} — remove a finished run."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.delete")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    task_id = request.match_info["task_id"]
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    run = state.task_runner._runs.get(task_id)
    if not run:
        return web.json_response({"error": "not found"}, status=404)
    if run.status in ("running", "cancelling"):
        return web.json_response({"error": "cancel first"}, status=409)
    try:
        await state.task_runner.delete_run(task_id)
    except WorkflowInitializing as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=503)
    return web.json_response({"ok": True})


def parse_run_name(value: object) -> tuple[str | None, str | None]:
    """Return ``(value.strip(), None)`` for a string run name, else ``(None, error)``.

    The trimmed name may be empty; each caller keeps its own rule for that.
    """
    if not isinstance(value, str):
        return None, "name must be a string"
    return value.strip(), None


async def api_taskrunner_rename(request: web.Request) -> web.Response:
    """PATCH /api/taskrunner/{task_id}/name — rename a task run."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.rename")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    task_id = request.match_info["task_id"]
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    run = state.task_runner._runs.get(task_id)
    if not run:
        return web.json_response({"error": "not found"}, status=404)
    data, data_err = await read_bounded_json(request)
    if data_err is not None:
        return data_err
    assert data is not None  # read_bounded_json returns (dict, None) on success
    name, name_err = parse_run_name(data.get("name", ""))
    if name is None:
        return web.json_response({"error": name_err, "code": "invalid_name"}, status=400)
    if not name:
        return web.json_response({"error": "name required"}, status=400)
    run.name = name
    await state.task_runner._apersist_runs()
    return web.json_response({"ok": True, "name": name})


async def api_taskrunner_update_task(request: web.Request) -> web.Response:
    """PATCH /api/taskrunner/{task_id}/tasks/{index} — edit a pending task in-place."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.update_task")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    task_id = _canonical_task_reference(state.task_runner, request.match_info["task_id"])
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    try:
        index = int(request.match_info["index"])
    except ValueError:
        return web.json_response({"error": "invalid index"}, status=400)
    data, data_err = await read_bounded_json(request, max_bytes=None)
    if data_err is not None:
        return data_err
    assert data is not None  # read_bounded_json returns (dict, None) on success
    if (gone := await _run_gone_refusal(request, task_id)) is not None:
        return gone
    try:
        result = await state.task_runner.update_task(task_id, index, data)
        # SEL audit for all task field changes
        _sel().log_tool_invocation(
            session_key="dashboard",
            agent="user",
            source="taskrunner_update_task",
            tool_name="update_task",
            tool_kind="write",
            outcome="success",
            metadata={"task_id": task_id, "index": index, "fields": list(data.keys())},
        )
        return web.json_response({"ok": True, **result})
    except WorkflowInitializing as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=503)
    except ValueError as exc:
        _sel().log_tool_invocation(
            session_key="dashboard",
            agent="user",
            source="taskrunner_update_task",
            tool_name="update_task",
            tool_kind="write",
            outcome="denied",
            metadata={"task_id": task_id, "index": index, "error": str(exc)},
        )
        return web.json_response({"error": str(exc)}, status=409)


async def _admit_existing_run(
    request: web.Request, state: DashboardState, task_id: str, *, action: str, body: object
) -> Any:
    """Fair admission (Shared Crew) for a run that resumes executing steps.

    Same contract as ``/start``: the run starts now or is refused, and the
    caller attaches the run id once the runner accepted it or abandons the slot.
    """
    from kiro_crew.shared_crew.admission import OperationKind
    from kiro_crew.shared_crew.admission_entry import admit_background_run, taskrunner_probe

    runner = state.task_runner
    assert runner is not None  # the callers refused a gateway without one
    return await admit_background_run(
        request,
        operation=OperationKind.TASK,
        session_key=f"taskrunner:{task_id}",
        probe=taskrunner_probe(runner),
        cancel=lambda run_id: runner.cancel(run_id, exact=True),
        body=(action, body),
    )


async def api_taskrunner_retry(request: web.Request) -> web.Response:
    """POST /api/taskrunner/{task_id}/retry — retry from a specific step."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.retry")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    if (disabled := await _task_runner_disabled()) is not None:
        return disabled
    task_id = _canonical_task_reference(state.task_runner, request.match_info["task_id"])
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    body, body_err = await read_bounded_json(request, allow_absent=True)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    from_step = body.get("from_step", 1)
    run_admission = await _admit_existing_run(
        request, state, task_id, action="retry", body=(from_step,)
    )
    if run_admission.rejected:
        return run_admission.refusal_response()
    if run_admission.replayed:
        from kiro_crew.shared_crew.admission_entry import background_replay_response

        return background_replay_response(run_admission, execution_key="task_id")
    from kiro_crew.shared_crew.containment import principal_scope

    run_principal = None if run_admission.work is None else run_admission.work.budget_key
    if (refused := await _link_existing_run(run_admission, str(task_id))) is not None:
        return refused
    if (gone := await _run_gone_refusal(request, task_id)) is not None:
        await run_admission.abandon()
        return gone
    try:
        with principal_scope(run_principal):
            await state.task_runner.retry_from_task(task_id, from_step)
    except WorkflowInitializing as exc:
        await run_admission.abandon()
        return web.json_response({"error": str(exc), "code": exc.code}, status=503)
    except ValueError as exc:
        await run_admission.abandon()
        return web.json_response({"error": str(exc)}, status=400)
    except BaseException:
        await run_admission.abandon()
        raise
    settle_paused_run(state, str(task_id))
    await run_admission.attach_child(str(task_id), session_key=f"taskrunner:{task_id}")
    return web.json_response({"ok": True, "task_id": task_id})


async def api_taskrunner_plan_context(request: web.Request) -> web.Response:
    """GET /api/taskrunner/{task_id}/plan-context — return a planned run's plan text."""
    denied = await require_owner_for_dashboard_caller(request, "taskrunner.plan_context")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    task_id = request.match_info["task_id"]
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    run = state.task_runner._runs.get(task_id)
    if not run or run.status != "planned":
        return web.json_response({"error": "not found or not planned"}, status=404)
    context = state.task_runner.plan_to_chat_context(task_id)
    return web.json_response({"ok": True, "context": context, "task_id": task_id})


async def api_taskrunner_export_yaml(request: web.Request) -> web.Response:
    """GET /api/taskrunner/{task_id}/plan.yaml — download the run's plan as a YAML workflow.

    Serializes the run's tasks to the ``agents:`` schema so the file round-trips
    back through the "From YAML" import path.
    """
    denied = await require_owner_for_dashboard_caller(request, "taskrunner.plan_yaml")
    if denied is not None:
        return denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    task_id = request.match_info["task_id"]
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    run = state.task_runner._runs.get(task_id)
    if not run:
        # Generic 404 — do not reflect the requested id or reveal existence.
        return web.json_response({"error": "not found"}, status=404)
    if not run.tasks:
        return web.json_response({"error": "no plan to export"}, status=409)

    try:
        yaml_text = plan_to_yaml(run.tasks)
    except Exception:
        # Generic message; details stay in server logs (no stack trace to client).
        logger.exception("plan_to_yaml failed for task_id=%s", task_id)
        return web.json_response({"error": "failed to export plan"}, status=500)
    # Plan titles/descriptions are LLM/user-authored text — redact before download,
    # mirroring the status endpoint's treatment of the same fields.
    yaml_text = redact_exfiltration_urls(yaml_text)[0]
    yaml_text = redact_credentials(yaml_text)[0]
    # Sanitize the run name into a safe download filename (prevents header injection
    # / path chars leaking into Content-Disposition). Collapse any run of dots so a
    # traversal-looking ".." cannot survive the allowlist (which permits a single '.').
    # run.name is LLM-generated (auto_name) — apply BOTH redactors (matching the
    # yaml_text body above) before sanitizing: credential/URL fragments are
    # alphanumeric and would otherwise survive the allowlist into the header.
    raw_name = redact_exfiltration_urls(run.name or run.task_id)[0]
    raw_name = redact_credentials(raw_name)[0]
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name)
    safe_name = re.sub(r"\.{2,}", "_", safe_name).strip("._-") or "plan"
    return web.Response(
        text=yaml_text,
        content_type="application/x-yaml",  # explicit type — mitigates MIME sniffing
        charset="utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.yaml"'},
    )


async def api_taskrunner_to_chat(request: web.Request) -> web.Response:
    """POST /api/taskrunner/{task_id}/to-chat — open task results in a chat slot."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.to_chat")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    task_id = request.match_info["task_id"]
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    run = state.task_runner._runs.get(task_id)
    if not run:
        return web.json_response({"error": "not found"}, status=404)

    # Handle planned runs — send to chat for optimization
    if run.status == "planned":
        summary = state.task_runner.plan_to_chat_context(task_id)
        # Editing the plan's steps leaves the run's start time and status unchanged,
        # so the plan chat is keyed on the summary it sends: an edited plan opens a
        # new chat with the current plan, and an unchanged one returns the open chat.
        plan_digest = hashlib.sha256(summary.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        slot, fresh = await _task_result_slot(request, state, task_id, f"plan:{plan_digest}")
        if not fresh:
            return web.json_response({"ok": True, "slot": slot.key, "task_id": task_id})
        slot.title = f"Plan: {run.task_id}"
        # Pinned as a reload restores a saved title, so the end of the first turn
        # does not hand the name to the auto-titler, whose fallback echoes the summary.
        slot._titled = True
        slot._title_origin = "user"
        message = f"{PLAN_CHAT_ASK}\n\n{summary}"
        slot.append("user", message, "msg msg-u", meta={TEXT_INJECTED_META_KEY: True})
        from kiro_crew.dashboard.chat import _run_chat  # noqa: F811

        # The summary is composed by the task runner, not typed by anyone, so the
        # session ledger records the gateway as the actor rather than the user, and
        # it goes out as context, so a picture it names stays a path. The row keeps
        # the mark, so a regenerate re-runs it as context too.
        task = asyncio.create_task(
            _run_chat(
                state,
                slot,
                message,
                _directive_user_origin=False,
                _turn_actor="gateway",
                _text_injected=True,
            )
        )
        slot.task = task
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
        state.push_slots_update()
        return web.json_response({"ok": True, "slot": slot.key, "task_id": task_id})

    # Build task summary for chat context
    from kiro_crew.taskrunner import TaskStatus  # noqa: F811

    spec_name = (
        Path(run.spec_path).stem if not run.spec_path.startswith("__inline__:") else run.task_id
    )
    lines = [f"# Task Review: {spec_name}\n"]
    lines.append(f"**Status**: {run.status} | **Steps**: {len(run.tasks)}\n")
    # A git run works in its own worktree, which the run removes as it ends
    # (``git_coord.finalize``). Once it is gone, the work
    # is on the run's branch in the repository the worktree came from.
    worktree_gone = bool(
        run.worktree_path and run.branch_name and run.repo_root
    ) and not await git_coord.workspace_is_valid(run)
    if worktree_gone:
        lines.append(f"**Repository**: `{run.repo_root}`")
    elif run.work_dir:
        lines.append(f"**Work dir**: `{run.work_dir}`")
    if run.branch_name:
        lines.append(f"**Branch**: `{run.branch_name}`\n")
    lines.append("## Original Spec\n")
    spec_text = run.spec_content or run.original_input
    lines.append(cut_head(spec_text, 3000) if spec_text else "(no spec)")
    lines.append("\n## Step Results\n")
    for s in run.tasks:
        if s.status == TaskStatus.PASSED:
            icon = "Done:"
        elif s.status == TaskStatus.FAILED:
            icon = "Error:"
        elif s.status in (TaskStatus.IN_PROGRESS, TaskStatus.REVIEWING):
            icon = "Running:"
        else:
            icon = "Skipped:"
        lines.append(f"{icon} **Step {s.index}: {s.title}**")
        if s.error:
            lines.append(f"  Error: {cut_head(s.error, 300)}")
    if run.error:
        lines.append(f"\n## Task Error\n{run.error}")
    if run.lessons_learned:
        lines.append("\n## Lessons Learned")
        for lesson in run.lessons_learned:
            lines.append(f"- {lesson}")

    # Status-specific prompt
    # A failed step a revised plan replaced (``superseded``) is not what the run
    # ended on: its line above keeps its error, and the revised steps decide.
    failed_steps = [s for s in run.tasks if s.status == TaskStatus.FAILED and not s.superseded]
    # The repository's checkout is not on the run's branch, so the agent is told
    # where the work is instead of being sent to edit that checkout.
    on_branch = (
        f"The run's work is on branch `{run.branch_name}` in `{run.repo_root}`, which "
        "is not checked out there: work in a separate worktree of that branch, never "
        "in that checkout, and remove that worktree when done so the run can be retried."
    )
    if run.status == "completed" and not failed_steps:
        if worktree_gone:
            lines.append(
                f"\n---\nThis task completed successfully. {on_branch} Review its "
                "changes and verify everything works as expected. "
                "Check for edge cases, missing tests, or improvements."
            )
        else:
            lines.append(
                "\n---\nThis task completed successfully. Review the changes in "
                f"`{run.work_dir}` and verify everything works as expected. "
                "Check for edge cases, missing tests, or improvements. "
                "If anything needs fixing, make the changes directly."
            )
    elif failed_steps:
        titles = ", ".join(f"Step {s.index}" for s in failed_steps)
        progress = (
            f"{on_branch} The branch has the partial progress from passed steps."
            if worktree_gone
            else "The work dir and git branch have the partial progress from passed steps."
        )
        lines.append(
            f"\n---\nThis task failed at {titles}. Read the errors above, "
            f"diagnose the root cause, and fix the issues. {progress}"
        )
    elif worktree_gone:
        lines.append(
            f"\n---\nReview this task run. {on_branch} Check the results, "
            "fix any issues, or continue the work."
        )
    else:
        lines.append(
            "\n---\nReview this task run. Check the results, "
            "fix any issues, or continue the work."
        )
    summary = "\n".join(lines)

    slot, fresh = await _task_result_slot(request, state, task_id, "review")
    if not fresh:
        # The open review tab already holds this summary and its turn.
        return web.json_response({"ok": True, "slot": slot.key})
    slot.title = f"Review: {spec_name}"
    # Pinned like the plan chat's name above.
    slot._titled = True
    slot._title_origin = "user"
    slot.append("user", summary, "msg msg-u", meta={TEXT_INJECTED_META_KEY: True})

    # Auto-trigger LLM response so user doesn't have to send a message
    from kiro_crew.dashboard.chat import _run_chat  # noqa: F811

    # Runner-composed text, so the ledger records the gateway rather than a user,
    # and it goes out as context, as the plan summary does.
    task = asyncio.create_task(
        _run_chat(
            state,
            slot,
            summary,
            _directive_user_origin=False,
            _turn_actor="gateway",
            _text_injected=True,
        )
    )
    slot.task = task
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)

    state.push_slots_update()
    return web.json_response({"ok": True, "slot": slot.key})


async def api_taskrunner_plan(request: web.Request) -> web.Response:
    """POST /api/taskrunner/plan — decompose input into a plan without executing.

    ``"include_memory": false`` plans and later runs every step without the memory
    group, as on ``api_taskrunner_start``.
    """
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.plan")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    origin, refusal = await _taskrunner_request_origin(request)
    if refusal is not None:
        return refusal
    execution = await capture_admission_execution(
        state.task_runner._ctx, origin, capture_fn=state.task_runner._capture_execution
    )
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    input_text = body.get("input", "")
    source = body.get("source", "text")
    spec_path = body.get("spec", "")
    agent = body.get("agent", "")
    workspace_dir = body.get("workspace_dir", "")
    if (foreign := await _foreign_agent_refusal(request, agent, "plan")) is not None:
        return foreign
    if source == "file":
        validated, failure = await asyncio.to_thread(_validate_spec_path, spec_path)
        if validated is None:
            if failure == "access_denied":
                return web.json_response(
                    {"error": "access denied", "code": "access_denied"}, status=403
                )
            return web.json_response(
                {"error": "invalid spec path", "code": "invalid_spec_path"}, status=400
            )
        spec_path = validated
    if (disabled := await _task_runner_disabled()) is not None:
        return disabled
    try:
        plan_coro = state.task_runner.plan(
            input_text=input_text,
            source=source,
            spec_path=spec_path,
            agent=agent,
            workspace_dir=workspace_dir,
            session_key=origin,
            execution_context=execution,
            # The owner pressed Plan and watches the banner; an app token does not.
            start_priority=owner_start_priority(request),
            # Only an explicit false withholds memory, as on start.
            include_memory=body.get("include_memory") is not False,
        )
        state.task_runner._plan_task = asyncio.current_task()
        # Shared Crew fair admission for the planning model call, charged to the
        # person who pressed Plan; a refusal answers 429 with the limit named.
        from kiro_crew.shared_crew.admission import OperationKind
        from kiro_crew.shared_crew.admission_gate import actor_budget
        from kiro_crew.shared_crew.turn_gate import run_admitted_or_raise

        run = await run_admitted_or_raise(
            plan_coro,
            session_key=origin,
            text=str(input_text or ""),
            budget_key=actor_budget(request),
            operation=OperationKind.TASK,
        )
    except TurnRefused as exc:
        return web.json_response({"error": str(exc), "code": "plan_not_admitted"}, status=429)
    except WorkflowInitializing as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=503)
    except asyncio.CancelledError:
        return web.json_response({"error": "Planning was cancelled."}, status=400)
    except (FileNotFoundError, PermissionError, FileTooLargeError, ValueError) as exc:
        # The caller's to see, not a 500; host detail goes to the machine owner alone.
        return web.json_response({"error": plan_error_text(request, exc)}, status=400)
    finally:
        state.task_runner._plan_task = None
    return web.json_response(
        {
            "ok": True,
            "task_id": run.task_id,
            "steps": [
                {
                    "index": s.index,
                    "title": redact_credentials(redact_exfiltration_urls(s.title or "")[0])[0],
                    "description": redact_credentials(
                        redact_exfiltration_urls(s.description or "")[0]
                    )[0],
                    "depends_on": s.depends_on,
                    "requires_approval": s.requires_approval,
                    "force_approval": s.force_approval,
                }
                for s in run.tasks
            ],
            "groups": [
                [s.index for s in group]
                for group in state.task_runner._group_parallel_tasks(run.tasks, set())
            ],
        }
    )


async def api_taskrunner_plan_cancel(request: web.Request) -> web.Response:
    """POST /api/taskrunner/plan/cancel — cancel running plan decomposition."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.plan_cancel")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if request.get("internal_auth") is True:
        _, refusal = await _taskrunner_request_origin(request)
        if refusal is not None:
            return refusal
        return web.json_response(
            {
                "error": "Shared planning cancellation requires the owner dashboard.",
                "code": "task_scope_denied",
            },
            status=403,
        )
    if state.task_runner:
        state.task_runner.cancel_plan()
    return web.json_response({"ok": True})


async def api_taskrunner_update_plan(request: web.Request) -> web.Response:
    """PUT /api/taskrunner/{task_id}/plan — update steps on a planned run."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.update_plan")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    task_id = request.match_info["task_id"]
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    steps = body.get("steps", [])
    try:
        run = await state.task_runner.update_plan(task_id, steps)
    except WorkflowInitializing as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=503)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(
        {
            "ok": True,
            "steps": [
                {
                    "index": s.index,
                    "title": redact_credentials(redact_exfiltration_urls(s.title or "")[0])[0],
                    "description": redact_credentials(
                        redact_exfiltration_urls(s.description or "")[0]
                    )[0],
                    "depends_on": s.depends_on,
                    "requires_approval": s.requires_approval,
                    "force_approval": s.force_approval,
                }
                for s in run.tasks
            ],
            "groups": [
                [s.index for s in group]
                for group in state.task_runner._group_parallel_tasks(run.tasks, set())
            ],
        }
    )


async def api_taskrunner_execute_plan(request: web.Request) -> web.Response:
    """POST /api/taskrunner/{task_id}/execute — execute a planned run."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.execute")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    if (disabled := await _task_runner_disabled()) is not None:
        return disabled
    task_id = request.match_info["task_id"]
    if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
        return foreign
    body, body_err = await read_bounded_json(request, allow_absent=True)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    agent = body.get("agent", "")
    kept = _kept_agent(state.task_runner, task_id) if request.get("app") and agent else None
    if (foreign := await _foreign_agent_refusal(request, agent, "execute", kept)) is not None:
        return foreign
    from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused

    # An app's named agent passed the check. ONE app-isolation row is filed for the request, in the
    # ``finally``, whatever way it ends: the denial when the runner refused the agent, else the allow.
    named: dict[str, Any] = {"app_agent": agent} if request.get("app") and agent else {}
    verdict: list[str] = []
    try:
        return await _execute_checked(request, state, task_id, body, agent, named, verdict)
    except AgentTurnRefused:  # the run began after the first read above
        return _not_own_agent()
    finally:
        if named:
            await _file_agent_row(request["app"], "taskrunner.execute", agent, "".join(verdict))


async def _execute_checked(
    request: web.Request, state: Any, task_id: str, body: Any, agent: Any, named: Any, verdict: Any
) -> web.Response:
    """The execute route after its ownership check; *named* is the runner's ``app_agent``, if any."""
    # bool("false") is True: the shared reader maps the usual spellings, and any
    # other value keeps the plain ``bool()`` truth test.
    fresh = body.get("fresh", False)
    fresh = _coerce_bool(fresh, bool(fresh))
    workspace_dir = body.get("workspace_dir", "")
    # Same provenance gate as /start: an app/proxy-embedded caller cannot mint
    # trust on the resume/execute path either (no source claim here — the run
    # already exists — so only the dashboard-context check applies). The gate
    # contains its own fallible audit write (fails closed to auto_approve=False),
    # so no CWE-755 try/except is needed at the call site — the invariant lives
    # in the gate, not here.
    auto_approve = await _gate_auto_approve(
        request, body.get("auto_approve") is True, None, endpoint="execute"
    )
    run_admission = await _admit_existing_run(
        request,
        state,
        task_id,
        action="execute",
        body=(agent, fresh, workspace_dir, auto_approve),
    )
    if run_admission.rejected:
        return run_admission.refusal_response()
    if run_admission.replayed:
        from kiro_crew.shared_crew.admission_entry import background_replay_response

        return background_replay_response(run_admission, execution_key="task_id")
    from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused
    from kiro_crew.shared_crew.containment import principal_scope

    run_principal = None if run_admission.work is None else run_admission.work.budget_key
    # The run's canonical id: the probe looks a run up by it, not by its name.
    run_id = _canonical_task_reference(state.task_runner, task_id)
    if (refused := await _link_existing_run(run_admission, run_id)) is not None:
        return refused
    try:
        with principal_scope(run_principal):
            await state.task_runner.execute_plan(
                task_id,
                agent=agent,
                fresh=fresh,
                workspace_dir=workspace_dir,
                auto_approve=auto_approve,
                **named,
            )
    except AgentTurnRefused as exc:  # recorded before the cleanup, which a cancel can cut short
        verdict.append(str(exc))
        await run_admission.abandon()
        raise
    except WorkflowInitializing as exc:
        await run_admission.abandon()
        return web.json_response({"error": str(exc), "code": exc.code}, status=503)
    except ValueError as exc:
        await run_admission.abandon()
        return web.json_response({"error": str(exc)}, status=400)
    except BaseException:
        await run_admission.abandon()
        raise
    settle_paused_run(state, run_id)
    await run_admission.attach_child(run_id, session_key=f"taskrunner:{run_id}")
    return web.json_response({"ok": True, "task_id": task_id})


async def api_taskrunner_from_chat(request: web.Request) -> web.Response:
    """POST /api/taskrunner/from-chat — create or update a plan from chat-provided steps."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.from_chat")
    if owner_denied is not None:
        return owner_denied
    from kiro_crew.taskrunner import Project  # noqa: F811

    state: DashboardState = request.app["state"]
    if not state.task_runner:
        return web.json_response({"error": "task runner not available"}, status=400)
    origin, refusal = await _taskrunner_request_origin(request)
    if refusal is not None:
        return refusal
    execution = await capture_admission_execution(
        state.task_runner._ctx, origin, capture_fn=state.task_runner._capture_execution
    )
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    steps = body.get("steps", [])
    task_id = body.get("task_id", "")
    if not steps or not isinstance(steps, list):
        return web.json_response({"error": "steps array required"}, status=400)
    if (disabled := await _task_runner_disabled()) is not None:
        return disabled
    try:
        # This path allocates its own placeholder before calling update_plan.
        state.task_runner._require_workflow_ready()
        if task_id:
            if (foreign := await _foreign_run_refusal(request, task_id)) is not None:
                return foreign
            run = await state.task_runner.update_plan(task_id, steps)
        else:
            original_input = str(body.get("original_input", ""))
            from kiro_crew.taskrunner_parts.run_inputs import start_folder

            # Both are read before the directory is claimed: no wait lies between the
            # claim and the run's registration, so a cancel cannot leave the directory.
            origin_project = await start_folder(origin, "")
            name = await asyncio.to_thread(state.task_runner._auto_name, original_input)
            new_id, task_dir = await _claim_plan_dir(state.task_runner._work_dir)
            run = Project(
                spec_path="",
                spec_content="",
                original_input=original_input,
                source="chat",
                status="planned",
                task_id=new_id,
                work_dir=str(task_dir),
                name=name,
                execution_context=execution,
                origin_project=origin_project,
            )
            state.task_runner._runs[new_id] = run
            try:
                state.task_runner._register_run_origin(new_id, origin)
                await state.task_runner._bind_run_execution(run, f"taskrunner:{new_id}:runtime")
                await state.task_runner._workflow_begin(run)
                run = await state.task_runner.update_plan(new_id, steps)
            except BaseException:
                cleanup_task = asyncio.create_task(state.task_runner.delete_run(new_id))
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    await asyncio.shield(cleanup_task)
                finally:
                    try:
                        await _remove_owned_path(task_dir, directory=True)
                    except OSError:
                        logger.warning("Failed to remove rejected chat plan directory %s", task_dir)
                raise
    except WorkflowInitializing as exc:
        return web.json_response({"error": str(exc), "code": exc.code}, status=503)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response(
        {
            "ok": True,
            "task_id": run.task_id,
            "steps": [
                {
                    "index": s.index,
                    "title": redact_credentials(redact_exfiltration_urls(s.title or "")[0])[0],
                    "description": redact_credentials(
                        redact_exfiltration_urls(s.description or "")[0]
                    )[0],
                    "depends_on": s.depends_on,
                    "requires_approval": s.requires_approval,
                    "force_approval": s.force_approval,
                }
                for s in run.tasks
            ],
            "groups": [
                [s.index for s in group]
                for group in state.task_runner._group_parallel_tasks(run.tasks, set())
            ],
        }
    )


#: What the model is told when the task-refine turn refuses a tool call. The
#: refine SURFACE runs no tools -- it drafts the task spec from the request and
#: answers the user's questions with text -- so nothing about the call was
#: judged, and the reason says what this surface permits (nothing), which is
#: what the surface-policy notice tells the model to read.
_REFINE_DENY_REASON = (
    "the task refine turn runs no tools: it only drafts the task spec from the "
    "request and answers with text, so every tool call is refused here"
)

_REFINE_PROMPT = (
    "You are a task spec writer. Rewrite the user's request into a clear, structured task specification.\n\n"
    "Output ONLY the spec in this format — no preamble, no commentary:\n\n"
    "# Task: <title>\n\n"
    "## Goal\n<1-2 sentence summary of what needs to be done>\n\n"
    "## Requirements\n- <concrete bullet points — be specific about what, not how>\n\n"
    "## Acceptance Criteria\n- <how to verify it's done>\n\n"
    "Rules:\n"
    "- Be specific and actionable\n"
    "- Preserve all details from the user's request (URLs, file paths, names)\n"
    "- No filler, no tool calls, no questions\n\n"
    "User request:\n{input}"
)


async def _run_refine(
    state: DashboardState,
    user_input: str,
    execution: ExecutionContext | None = None,
    start_priority: StartPriority = StartPriority.BACKGROUND,
) -> None:
    """Background task: multi-turn LLM refine with tool access and Q&A."""
    import time as _time  # noqa: F811

    from kiro_crew.providers.base import (  # noqa: F811
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        EVENT_TEXT_CHUNK,
    )

    session_key = f"taskrunner:refine:{int(_time.time() * 1000)}"
    _last_push = 0.0
    state._refine_session_key = session_key
    state._refine_answer_future = None  # type: ignore[attr-defined]

    def _push(extra: dict | None = None) -> None:
        safe_text, _ = redact_exfiltration_urls(state._refine_text)
        safe_text, _ = redact_credentials(safe_text)
        d = {"status": "running", "text": safe_text, "error": ""}
        if extra:
            d.update(extra)
        state.broadcast_ws("refine", d)

    try:
        if execution is not None:
            await asyncio.to_thread(bind_session_execution, session_key, execution)
        prompt = _REFINE_PROMPT.format(input=user_input)
        state._refine_text = ""
        _push()
        client, _is_new, _resumed = await state.sessions.get_or_create(
            session_key, start_priority=start_priority
        )
        refusal = RefusalHopText()
        async for event in client.stream(prompt):
            state._refine_text = refusal.fold(event, state._refine_text)
            if event.kind == EVENT_TEXT_CHUNK:
                state._refine_text += event.text
                now = _time.monotonic()
                if now - _last_push > 0.25:
                    _last_push = now
                    _push()
            elif event.kind == EVENT_PERMISSION_REQUEST:
                # Audit FIRST (backend-security-controls: every denied tool
                # attempt is a Security Event Log row, and the steer and the
                # reject both await the ACP pipe, so a row sequenced after them
                # can be cancelled away), then tell the model in-band that the
                # HOST refused this (a rejected permission reaches it as
                # kiro-cli's "User denied tool execution"), then answer the
                # wire. The SURFACE refuses every call, so the notice says what
                # the refine turn permits, not a sanctioned alternative.
                _sel().log_tool_invocation(
                    session_key=session_key,
                    tool_name=getattr(event, "title", "") or "unknown",
                    outcome="denied",
                    source="taskrunner_refine",
                    request_id=str(event.request_id),
                )
                await _steer_host_deny(
                    client, event, _REFINE_DENY_REASON, cause=DENY_CAUSE_SURFACE_POLICY
                )
                await client.reject_tool(event.request_id)
            elif event.kind == EVENT_COMPLETE:
                # A refine the backend never finished, or cut at a limit, is not a
                # finished spec: the error branch below sets status "error", and the
                # partial text is still broadcast with it, so it reads as cut off.
                unfinished = unfinished_turn_error(event, state._refine_text, limits_fail=True)
                if unfinished is not None:
                    raise unfinished
                break

        _push()
        state._refine_status = "done"
    except asyncio.CancelledError:
        if _refine_owns_state(state):
            state._refine_status = "cancelled"
    except Exception as exc:
        logger.exception("Task refine error")
        if _refine_owns_state(state):
            state._refine_error = str(exc)
            state._refine_status = "error"
    finally:
        # kiro-cli's [STEERING steer-…] ack and a quoted directive marker line are
        # protocol: drop them before any await below. A refine already replaced
        # leaves the shared state to its replacement and only ends its own session.
        if _refine_owns_state(state):
            state._refine_text = strip_quoted_markers(strip_steering_markers(state._refine_text))
            state._refine_answer_future = None  # type: ignore[attr-defined]
            state._refine_session_key = ""  # type: ignore[attr-defined]
        try:
            state.sessions.release(session_key)
        except Exception:
            logger.exception("Refine session release failed: %s", session_key)
        try:
            await state.sessions.reset(session_key)
        except Exception:
            logger.exception("Refine session reset failed: %s", session_key)
        if _refine_owns_state(state):
            state._refine_task = None
            final_text, _ = redact_exfiltration_urls(state._refine_text)
            final_text, _ = redact_credentials(final_text)
            state.broadcast_ws(
                "refine",
                {
                    "status": state._refine_status,
                    "text": final_text,
                    "error": state._refine_error,
                },
            )
            state.push_refresh("taskrunner")


def _refine_owns_state(state: DashboardState) -> bool:
    """Whether the running refine still owns the shared refine fields: no replacement
    task was installed over it (a direct call, with no task recorded, owns them)."""
    task = getattr(state, "_refine_task", None)
    return task is None or task is asyncio.current_task()


async def api_taskrunner_refine(request: web.Request) -> web.Response:
    """POST /api/taskrunner/refine — start background spec generation from user input."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.refine")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    origin, refusal = await _taskrunner_request_origin(request, "taskrunner.refine")
    if refusal is not None:
        return refusal
    execution = (
        await capture_admission_execution(
            state.task_runner._ctx, origin, capture_fn=state.task_runner._capture_execution
        )
        if state.task_runner
        else None
    )
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    from kiro_crew.dashboard.handlers._shared import string_field_error

    user_input = body.get("input", "")
    if (not_string := string_field_error("input", user_input)) is not None:
        return not_string
    user_input = user_input.strip()
    if not user_input:
        return web.json_response({"error": "input is required"}, status=400)
    if (disabled := await _task_runner_disabled()) is not None:
        return disabled

    # Cancel any existing refine
    running = state._refine_task
    if running and not running.done():
        if (foreign := await _foreign_refine_refusal(request)) is not None:
            return foreign
        if state._refine_task is not running:
            # Replaced during the check, by any caller: one refine runs at a time.
            return web.json_response(
                {"error": "the refine changed; ask again", "code": "refine_changed"}, status=409
            )
        running.cancel()

    state._refine_text = ""
    state._refine_error = ""
    state._refine_status = "running"
    state._refine_input = user_input
    state._refine_origin = origin
    # The owner pressed Refine and watches it stream; an app token does not.
    task = asyncio.create_task(
        _run_refine(state, user_input, execution, owner_start_priority(request))
    )
    state._refine_task = task
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    return web.json_response({"ok": True})


async def api_taskrunner_refine_status(request: web.Request) -> web.Response:
    """GET /api/taskrunner/refine — poll refine progress."""
    denied = await require_owner_for_dashboard_caller(request, "taskrunner.refine_status")
    if denied is not None:
        return denied
    if (foreign := await _foreign_refine_refusal(request)) is not None:
        return foreign
    state: DashboardState = request.app["state"]
    return web.json_response(
        {
            "status": state._refine_status,
            "text": state._refine_text,
            "error": state._refine_error,
            "input": state._refine_input,
            "waiting": bool(getattr(state, "_refine_answer_future", None)),
        }
    )


async def api_taskrunner_refine_cancel(request: web.Request) -> web.Response:
    """POST /api/taskrunner/refine/cancel — cancel running refine."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.refine_cancel")
    if owner_denied is not None:
        return owner_denied
    if (foreign := await _foreign_refine_refusal(request)) is not None:
        return foreign
    state: DashboardState = request.app["state"]
    if state._refine_task and not state._refine_task.done():
        state._refine_task.cancel()
    return web.json_response({"ok": True})


async def api_taskrunner_refine_answer(request: web.Request) -> web.Response:
    """POST /api/taskrunner/refine/answer — answer a clarifying question."""
    owner_denied = await require_owner_for_dashboard_caller(request, "taskrunner.refine_answer")
    if owner_denied is not None:
        return owner_denied
    state: DashboardState = request.app["state"]
    body, body_err = await read_bounded_json(request, max_bytes=None)
    if body_err is not None:
        return body_err
    assert body is not None  # read_bounded_json returns (dict, None) on success
    from kiro_crew.dashboard.handlers._shared import string_field_error

    answer = body.get("answer", "")
    if (not_string := string_field_error("answer", answer)) is not None:
        return not_string
    answer = answer.strip()
    if not answer:
        return web.json_response({"error": "answer required"}, status=400)
    if (foreign := await _foreign_refine_refusal(request)) is not None:
        return foreign
    future = getattr(state, "_refine_answer_future", None)
    if not future or future.done():
        return web.json_response({"error": "no pending question"}, status=409)
    try:
        future.set_result(answer)
    except asyncio.InvalidStateError:
        return web.json_response({"error": "question already resolved"}, status=409)
    return web.json_response({"ok": True})
