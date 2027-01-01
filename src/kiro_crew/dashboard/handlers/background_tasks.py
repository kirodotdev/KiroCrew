"""``/api/chat/slots/{slot}/background-tasks``: a chat's background tasks and their actions.

Five routes: the list, cancel one task, cancel every running task at once, move a
running tool call to the background, and read a job's output. Each one checks that the caller may reach the slot (the owner check and
an installed app's slot scope, as every slot route does), and each action is offered
only where the record's backend has it (``agent_sdk.background_tasks.BACKEND_ACTIONS``).
Output lines pass the tool-output redactor and fail closed. The output read is a
proxied poll of KAS's ``_kiro/job/output``, capped per slot (:data:`_OUTPUT_RATE`).

Contract: ``docs/request-for-change/rfc-crew-background-jobs.md`` (Revision 2).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from aiohttp import web

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk.background_job_contract import started_with_jobs
from kiro_crew.dashboard import background_stop_notices as stop_notices
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard.background_job_leftovers import mark_cancel_rows

logger = logging.getLogger(__name__)

#: Output reads per second per slot past which the route answers 429.
_OUTPUT_RATE = 2
_OUTPUT_LINES_DEFAULT = 100
_OUTPUT_LINES_MAX = 1000
#: Lines read before the ones asked for, so a credential that starts above the asked
#: window (a PEM key) is redacted whole before the window is cut from it.
_OUTPUT_CONTEXT_LINES = 200
_PEM_MARKER = re.compile(r"-----(BEGIN|END) [A-Z0-9 ]+-----")
#: KAS's own bounds on one ``_kiro/job/output`` answer: lines, and the log tail read.
_KAS_OUTPUT_LINES_MAX = 1000
_KAS_OUTPUT_BYTES = 128 * 1024
#: A full line of an armoured key's body: base64 only.
_KEY_BODY = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")
#: Any line inside an armoured block: blank, a header (``Version:``, ``DEK-Info:``),
#: base64 of any length (the last one is short), or the ``=xxxx`` checksum.
_ARMOR_LINE = re.compile(r"|[A-Za-z][A-Za-z0-9-]*: .*|[A-Za-z0-9+/]+={0,2}|=[A-Za-z0-9+/]{4}")
#: How long a move or an output read waits for KAS.
_ACTION_TIMEOUT_SECS = 30.0
#: How long a person's Cancel waits for KAS's answer before answering anyway.
_CANCEL_TIMEOUT_SECS = 60.0

_UNAVAILABLE_FLOOR = (
    "Background jobs need a Kiro Agent engine that has them (kiro-cli 3.11.0 or later)."
)
_UNAVAILABLE_SESSION = "This chat started with background jobs off; a new chat has them."
#: Only what this branch knows: the dashboard offers no job controls here now. No
#: cause (a Bot thread before its first turn reads this too, though it gets jobs),
#: nothing about the list (restored jobs are listed beside it), and no time.
_UNAVAILABLE_CHAT = "Background job controls are not available for this chat right now."


def _error(message: str, status: int, code: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


async def _slot_or_denied(request: web.Request, operation: str) -> tuple[Any, web.Response | None]:
    from kiro_crew.dashboard.chat_handlers import (
        deny_app_slot_session_access,
        require_owner_for_dashboard_caller,
        slot_not_found,
    )

    denied = await require_owner_for_dashboard_caller(request, operation)
    if denied is not None:
        return None, denied
    state = request.app["state"]
    name = request.match_info["slot"]
    slot = state._slots.get(name)
    if not slot:
        return None, slot_not_found()
    denied = deny_app_slot_session_access(request.get("app", ""), slot, name, operation)
    if denied is not None:
        return None, denied
    return slot, None


def _provider(state: Any, slot: Any) -> Any:
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    try:
        return state.sessions.get_provider(effective_session_key(slot))
    except Exception:  # noqa: BLE001 -- no live session
        return None


def _bot_slot(slot: Any) -> bool:
    from kiro_crew.dashboard.background_tasks import is_bot_slot

    return is_bot_slot(slot)


async def _gets_jobs(request: web.Request, slot: Any) -> tuple[bool, web.Response | None]:
    """:func:`bt.chat_gets_jobs` for *slot*, off the loop: it reads the session's binding.

    The one rule every kind is read by (``bt.chat_kind``): a channel-born slot on a
    native Slack thread's own session (``bt.CHAT_SLACK_THREAD``) is a kind jobs are
    for, as the session start reads it.

    The read awaits, so the slot the request was admitted for is checked again after
    it: a slot closed (or reopened under its key) or rebound meanwhile answers
    ``slot_not_found``, and nothing of the new session is read for this request.
    """
    from kiro_crew.dashboard.chat_handlers import slot_not_found
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    key = effective_session_key(slot)
    gets = await asyncio.to_thread(bt.chat_gets_jobs, key, getattr(slot, "agent", "") or "")
    state = request.app["state"]
    if state._slots.get(request.match_info["slot"]) is not slot or (
        effective_session_key(slot) != key
    ):
        return False, slot_not_found()
    return gets, None


def _availability(
    state: Any, slot: Any, provider: Any, gets_jobs: bool
) -> tuple[bool, str | None, str | None, str]:
    """``(enabled, unavailable_reason, backend, session_id)`` for *slot* now.

    *gets_jobs* is :func:`_gets_jobs`, read by the caller before this runs on the loop.
    """
    session_id, backend = bt.provider_session(provider)
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    # A chat whose session start stated jobs on is one they are for: a Bot's thread
    # names its Bot on the slot, not the conductor agent its session runs.
    if (
        not gets_jobs
        and not started_with_jobs(effective_session_key(slot))
        and not (_bot_slot(slot) and bt.provider_jobs_on(provider))
    ):
        return False, _UNAVAILABLE_CHAT, backend or None, session_id
    if backend == bt.BACKEND_KAS and bt.provider_engine_has_jobs(provider) is False:
        return False, _UNAVAILABLE_FLOOR, backend, session_id
    if backend == bt.BACKEND_KAS and not bt.provider_jobs_on(provider):
        # The session's own start decided it (``acp.kas_background_jobs``), not the
        # config now: a chat started with jobs off keeps them off.
        return False, _UNAVAILABLE_SESSION, backend, session_id
    if backend not in bt.BACKEND_ACTIONS:
        return False, None, backend or None, session_id
    return True, None, backend, session_id


async def api_background_tasks(request: web.Request) -> web.Response:
    """GET: the chat's background tasks, what its backend lets it do, and the wake pause."""
    slot, denied = await _slot_or_denied(request, "background_tasks_list")
    if denied is not None:
        return denied
    state = request.app["state"]
    # Read first: the binding read awaits, and the provider is read on the loop after.
    gets_jobs, gone = await _gets_jobs(request, slot)
    if gone is not None:
        return gone
    provider = _provider(state, slot)
    enabled, reason, backend, session_id = _availability(state, slot, provider, gets_jobs)
    if enabled:
        dash_bt.watch(state, slot, provider)
    actions = bt.BACKEND_ACTIONS.get(backend or "", bt.NO_ACTIONS) if enabled else bt.NO_ACTIONS
    tasks = [t.to_wire(slot.key) for t in bt.STORE.tasks(session_id)] if enabled else []
    listed = enabled
    omitted = 0
    # The jobs a gateway stop interrupted: no session of this process holds them,
    # so they are listed (ended, ``outcome_unknown``) whatever the chat runs now.
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    shown = {t["id"] for t in tasks}
    key = effective_session_key(slot)
    # Their engine is gone, so nothing can stop them or read their output.
    tasks += [
        {**t.to_wire(slot.key), "can_cancel": False, "can_read_output": False}
        for t in bt.STORE.interrupted(key)
        if t.id not in shown
    ]
    # How many more of them the kept bound left out (the chat's restart notice
    # counts them all).
    omitted = bt.STORE.interrupted_omitted(key)
    # The dashboard drops the whole list while ``enabled`` is false, so a chat
    # with interrupted rows lists them before its next session; ``actions``
    # stays the live session's, so nothing can act on them.
    listed = listed or bool(tasks)
    return web.json_response(
        {
            "slot": slot.key,
            "enabled": listed,
            "unavailable_reason": reason,
            "backend": backend,
            "actions": actions.to_wire(),
            "wake_paused_until": dash_bt.wake_paused_until(state, slot.key) if enabled else None,
            "tasks": tasks,
            "interrupted_omitted": omitted,
        }
    )


async def _live_task(
    request: web.Request, operation: str, action: str
) -> tuple[Any, Any, Any, web.Response | None]:
    """``(slot, provider, task)`` for an action on ``{task_id}``, or the refusal."""
    slot, denied = await _slot_or_denied(request, operation)
    if denied is not None:
        return None, None, None, denied
    state = request.app["state"]
    # Read first: the binding read awaits, and the provider is read on the loop after.
    gets_jobs, gone = await _gets_jobs(request, slot)
    if gone is not None:
        return None, None, None, gone
    provider = _provider(state, slot)
    enabled, _reason, backend, session_id = _availability(state, slot, provider, gets_jobs)
    if not enabled:
        return (
            None,
            None,
            None,
            _error("Background jobs are off for this chat.", 409, "background_jobs_off"),
        )
    if not session_id:
        return None, None, None, _error("This chat has no running session.", 503, "no_session")
    task = bt.STORE.get(session_id, request.match_info["task_id"])
    if task is None:
        return (
            None,
            None,
            None,
            _error("No such background task in this chat.", 404, "task_not_found"),
        )
    actions = bt.BACKEND_ACTIONS.get(task.backend, bt.NO_ACTIONS)
    if not getattr(actions, action):
        return (
            None,
            None,
            None,
            _error("This chat's engine cannot do that for a task.", 409, "action_unsupported"),
        )
    return slot, provider, task, None


async def _cancel_jobs(
    request: web.Request, provider: Any, params: dict[str, Any], tasks: list[bt.BackgroundTask]
) -> dict[str, Any] | None:
    """KAS's answer to the cancel of *tasks* that *params* asks for, or None with no session.

    The model is told first when a person asked, so the turn the job's end starts reads it,
    and told again of a job the engine did not stop, or whose stop it did not confirm.
    Raises :class:`bt.JobCallError`.
    """
    person = stop_notices.asked_by_person(request)
    if person:
        await stop_notices.tell_model_person_stop(provider, tasks)
    answer = None
    try:
        answer = await bt.provider_job_call(
            provider, bt.METHOD_JOB_CANCEL, params, _CANCEL_TIMEOUT_SECS
        )
    finally:
        if person and answer is None:
            await stop_notices.tell_model_still_runs(provider, [t.id for t in tasks])
    if person and answer is not None:
        # From the answer, not *tasks*: a job may have started since those were read.
        unconfirmed = [r["job_id"] for r in _cancel_results(answer) if not r["confirmed"]]
        await stop_notices.tell_model_still_runs(provider, unconfirmed, accepted=True)
    return answer


async def api_background_task_cancel(request: web.Request) -> web.Response:
    """POST: ask the engine to stop one task; the end arrives on the live channel."""
    _slot, provider, task, denied = await _live_task(request, "background_task_cancel", "cancel")
    if denied is not None:
        return denied
    if task.status != bt.STATUS_RUNNING:
        return _error("That task is not running.", 409, "task_not_running")
    try:
        answer = await _cancel_jobs(request, provider, {"jobId": task.id}, [task])
    except bt.JobCallError as exc:
        if exc.timed_out:
            # Named, so the dashboard can say the engine never confirmed the stop.
            return web.json_response(
                {"task_id": task.id, "results": [], "timed_out": True}, status=202
            )
        return _error(exc.message, 502, "engine_refused")
    if answer is None:
        return _error("This chat has no running session.", 503, "no_session")
    results = await mark_cancel_rows(provider, _cancel_results(answer))
    return web.json_response({"task_id": task.id, "results": results}, status=202)


async def api_background_task_cancel_all(request: web.Request) -> web.Response:
    """POST ``{wake?}``: stop every running job of the chat in one call, and the wake.

    KAS's ``_kiro/job/cancel`` with ``all: true`` stops each job running when it
    arrives, so a job that started after the dashboard's last list read is stopped
    too. The ends arrive on the live channel, as for one job's Stop.

    With ``wake: true`` it also stops the turn the agent started for a finished
    task, when that is the turn running now (:func:`_stop_wake`); an engine that
    cannot cancel a job then only stops that turn.
    """
    from kiro_crew.dashboard.chat_handlers import read_bounded_json

    slot, denied = await _slot_or_denied(request, "background_task_cancel_all")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request, max_bytes=4096, allow_absent=True)
    if body_err is not None:
        return body_err
    wake = isinstance(body, dict) and body.get("wake") is True
    state = request.app["state"]
    # Read first: the binding read awaits, and the provider is read on the loop after.
    gets_jobs, gone = await _gets_jobs(request, slot)
    if gone is not None:
        return gone
    provider = _provider(state, slot)
    enabled, _reason, backend, session_id = _availability(state, slot, provider, gets_jobs)
    if not enabled:
        return _error("Background jobs are off for this chat.", 409, "background_jobs_off")
    can_cancel = bt.BACKEND_ACTIONS.get(backend or "", bt.NO_ACTIONS).cancel
    if not can_cancel and not wake:
        return _error("This chat's engine cannot do that for a task.", 409, "action_unsupported")
    if can_cancel and not session_id:
        return _error("This chat has no running session.", 503, "no_session")
    out: dict[str, Any] = {"results": []}
    # The agent's turn is stopped first, without waiting on the engine's job
    # answer (up to a minute): what the person pressed takes effect at once.
    stopping = asyncio.ensure_future(_stop_wake(request, state, slot, backend)) if wake else None
    failed: web.Response | None = None
    try:
        if can_cancel:
            try:
                answer = await _cancel_jobs(
                    request, provider, {"all": True}, bt.STORE.running(session_id)
                )
            except bt.JobCallError as exc:
                if exc.timed_out:
                    out["timed_out"] = True
                else:
                    failed = _error(exc.message, 502, "engine_refused")
            else:
                if answer is None:
                    failed = _error("This chat has no running session.", 503, "no_session")
                else:
                    out["results"] = await mark_cancel_rows(provider, _cancel_results(answer))
    finally:
        if stopping is not None:
            out["wake_stopped"] = await stopping
    return failed if failed is not None else web.json_response(out, status=202)


async def _stop_wake(request: web.Request, state: Any, slot: Any, backend: str | None) -> bool:
    """Stop *slot*'s turn when the agent started it; whether one was stopped.

    Checked with no await before the stop takes it, so a person's queued prompt
    that took over once the agent's turn ended is left alone. Never escalates: a
    second Stop while the first is pending is not a hard kill here, so the chat's
    queue is kept (the composer's Stop stays the way to force one). A person's
    stop holds the turn's sub-agent reports, and a Bot thread's next wake, as the
    chat's Stop does. On KAS only a job's wake counts, not another turn the agent
    started (``slot._turn_kas_wake_sid``).
    """
    if request.get("app", "") or not slot.running or slot._turn_agent_started is not True:
        return False
    if backend == bt.BACKEND_KAS and not getattr(slot, "_turn_kas_wake_sid", ""):
        return False
    from kiro_crew.dashboard.chat_handlers import _cancel_target, stop_slot_turn_for_person

    answer = await stop_slot_turn_for_person(
        state,
        slot,
        person=True,
        cancel_key=_cancel_target(slot),
        source="dashboard:background_tasks",
        escalate=False,
    )
    return (
        answer.get("ok") is True
        and not answer.get("already_stopping")
        and not answer.get("compacting")
    )


def _cancel_results(answer: dict[str, Any]) -> list[dict[str, Any]]:
    rows = answer.get("results") if isinstance(answer.get("results"), list) else answer.get("jobs")
    out: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        job_id = bt.plain_id(row.get("jobId"))
        if job_id is None:
            continue
        out.append(
            {
                "job_id": job_id,
                "was_running": row.get("wasRunning") is True,
                "confirmed": row.get("confirmed") is True,
            }
        )
    return out


_MOVE_OUTCOMES = frozenset({"moved", "ended", "not_movable", "move_failed"})


async def api_background_task_move(request: web.Request) -> web.Response:
    """POST ``{tool_call_id}``: move a running tool call to the background now."""
    from kiro_crew.dashboard.chat_handlers import read_bounded_json

    slot, denied = await _slot_or_denied(request, "background_task_move")
    if denied is not None:
        return denied
    body, body_err = await read_bounded_json(request, max_bytes=4096)
    if body_err is not None:
        return body_err
    tool_call_id = bt.plain_id((body or {}).get("tool_call_id"))
    if tool_call_id is None:
        return _error(
            "tool_call_id must be the id of a running tool call.", 400, "bad_tool_call_id"
        )
    state = request.app["state"]
    # Read first: the binding read awaits, and the provider is read on the loop after.
    gets_jobs, gone = await _gets_jobs(request, slot)
    if gone is not None:
        return gone
    provider = _provider(state, slot)
    enabled, _reason, backend, session_id = _availability(state, slot, provider, gets_jobs)
    if not enabled or not bt.BACKEND_ACTIONS.get(backend or "", bt.NO_ACTIONS).move:
        return _error(
            "This chat's engine cannot move a call to the background.", 409, "action_unsupported"
        )
    if not session_id:
        return _error("This chat has no running session.", 503, "no_session")
    try:
        answer = await bt.provider_job_call(
            provider, bt.METHOD_JOB_MOVE, {"toolCallId": tool_call_id}, _ACTION_TIMEOUT_SECS
        )
    except bt.JobCallError as exc:
        return _error(exc.message, 502, "engine_refused")
    if answer is None:
        return _error("This chat has no running session.", 503, "no_session")
    outcome = answer.get("outcome")
    if outcome not in _MOVE_OUTCOMES:
        return _error(
            "The engine gave an answer Kiro Crew does not know.", 502, "engine_answer_unknown"
        )
    task_id = bt.plain_id(answer.get("jobId")) if outcome == "moved" else None
    return web.json_response({"outcome": outcome, "task_id": task_id})


def _rate_ok(state: Any, slot_key: str) -> bool:
    """At most :data:`_OUTPUT_RATE` output reads per second per slot."""
    marks = getattr(state, "_background_output_reads", None)
    if not isinstance(marks, dict):
        marks = {}
        state._background_output_reads = marks
    now = time.monotonic()
    recent = [t for t in marks.get(slot_key, ()) if now - t < 1.0]
    if len(recent) >= _OUTPUT_RATE:
        marks[slot_key] = recent
        return False
    recent.append(now)
    marks[slot_key] = recent
    if len(marks) > 512:
        for key in [k for k, v in marks.items() if not v or now - v[-1] >= 1.0]:
            marks.pop(key, None)
    return True


def _lines_param(request: web.Request) -> int | None:
    raw = request.query.get("lines")
    if raw is None or raw == "":
        return _OUTPUT_LINES_DEFAULT
    if len(raw) > 4 or not raw.isascii() or not raw.isdigit():
        return None
    value = int(raw)
    return value if 1 <= value <= _OUTPUT_LINES_MAX else None


def redact_lines(lines: Any, *, from_start: bool = False) -> list[str]:
    """The lines through the tool-output redactor, whole; raises when it cannot run.

    Redacted as one text and split again, so a credential that spans lines (a PEM
    private key) is found by its markers as it would be in a tool result; a block
    the read cut is withheld (:func:`_without_cut_keys`). *from_start*: the lines
    are the job's whole output from its first line, so the read cut nothing above.
    """
    from kiro_crew.platform.context import redact_via_context

    if not isinstance(lines, list):
        return []
    # The newest lines, as KAS orders them (oldest first).
    kept = [
        line
        for line in lines[-(_OUTPUT_LINES_MAX + _OUTPUT_CONTEXT_LINES) :]
        if isinstance(line, str)
    ]
    if not kept:
        return []
    # The host's credential policy (a companion's patterns too), as every egress site.
    shown = redact_via_context("\n".join(kept)).split("\n")
    whole = from_start and len(kept) == len(lines)
    return _without_cut_keys(shown, from_start=whole)


def _is_whole_output(raw: Any, asked: int) -> bool:
    """Whether KAS's answer *raw* is a job's whole output from its first line.

    KAS returns the newest lines, at most 1000, from the last 128 KiB of the log. An
    answer under every one of those bounds (and under *asked*) cut nothing above it.
    """
    if not isinstance(raw, list) or len(raw) >= min(asked, _KAS_OUTPUT_LINES_MAX):
        return False
    size = sum(len(line.encode("utf-8", "replace")) + 1 for line in raw if isinstance(line, str))
    return size < _KAS_OUTPUT_BYTES // 2


def _without_cut_keys(lines: list[str], *, from_start: bool = False) -> list[str]:
    """*lines* less any part of a PEM block the read cut, which the redactor cannot see.

    A whole block keeps its markers around the redacted body. An END with no BEGIN
    above it drops every line above it; a BEGIN with no END below drops it and on.
    Unless the lines start at the output's first line (*from_start*), a leading
    run of armour lines that holds key body is dropped too.
    """
    start, open_at = 0, None
    for n, line in enumerate(lines):
        for marker in _PEM_MARKER.finditer(line):
            if marker.group(1) == "BEGIN":
                open_at = n if open_at is None else open_at
            elif open_at is None:
                start = n + 1
            else:
                open_at = None
    if not from_start and start == 0:
        # A read that starts inside a block sees no marker when the block runs past
        # the read. Every line of a block's inside is armour (headers, the blank
        # separator, base64), so a leading armour run holding key body goes whole.
        run, body = 0, False
        while run < len(lines) and run != open_at and _ARMOR_LINE.fullmatch(lines[run].strip()):
            body = body or bool(_KEY_BODY.fullmatch(lines[run].strip()))
            run += 1
        start = run if body else 0
    return lines[start:] if open_at is None else lines[start:open_at]


async def api_background_task_output(request: web.Request) -> web.Response:
    """GET ``?lines=N``: the newest output lines of one job, redacted. A poll: rate-capped."""
    slot, provider, task, denied = await _live_task(request, "background_task_output", "output")
    if denied is not None:
        return denied
    lines = _lines_param(request)
    if lines is None:
        return _error(
            f"lines must be a whole number from 1 to {_OUTPUT_LINES_MAX}.", 400, "bad_lines"
        )
    if not _rate_ok(request.app["state"], slot.key):
        return web.json_response(
            {"error": "Too many output reads; wait a second.", "code": "rate_limited"},
            status=429,
            headers={"Retry-After": "1"},
        )
    asked = lines + _OUTPUT_CONTEXT_LINES
    try:
        answer = await bt.provider_job_call(
            provider,
            bt.METHOD_JOB_OUTPUT,
            {"jobId": task.id, "lines": asked},
            _ACTION_TIMEOUT_SECS,
        )
    except bt.JobCallError as exc:
        return _error(exc.message, 502, "engine_refused")
    if answer is None:
        return _error("This chat has no running session.", 503, "no_session")
    try:
        # Redacted with the lines above the window, then cut to it. Fewer lines than
        # asked, with no gap, is the job's whole output: nothing above was cut.
        raw = answer.get("lines")
        whole = _is_whole_output(raw, asked) and answer.get("gap") is None
        shown = redact_lines(raw, from_start=whole)[-lines:]
    except Exception:  # noqa: BLE001 -- fail closed: no line leaves unredacted
        logger.warning("background job output: redaction failed; nothing shown", exc_info=True)
        return _error(
            "Kiro Crew could not check this output for secrets, so it is not shown.",
            502,
            "redaction_failed",
        )
    gap = answer.get("gap")
    at = gap.get("at") if isinstance(gap, dict) else None
    gap_out = {"at": at} if isinstance(at, int) and not isinstance(at, bool) and at >= 0 else None
    status = answer.get("status")
    return web.json_response(
        {
            "task_id": task.id,
            "status": status if status in bt.STATUSES else task.status,
            "lines": shown,
            "gap": gap_out,
        }
    )


__all__ = [
    "api_background_task_cancel",
    "api_background_task_cancel_all",
    "api_background_task_move",
    "api_background_task_output",
    "api_background_tasks",
    "redact_lines",
]
