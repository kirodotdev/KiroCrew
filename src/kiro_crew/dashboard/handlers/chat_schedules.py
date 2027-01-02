"""``/api/chat-schedules/slot/{slot_key}``: the schedules a chat's agent set for it, for the
nudge popover.

The agent sets them with the ``schedule`` tool (``handlers/automation.py``) and they live in
Scheduling (``scheduling.chat_wakes.ChatWakes``). These routes list one open chat's schedules
and run, pause, resume or remove one of them. They make no schedule and change no text or
time: a schedule's grant is signed over both, so that needs an answer on which right a
dashboard change carries.

Every route has the owner gate of its ``/api/autonudge/*`` and ``/api/monitors/*``
neighbours (``_require_owner_or_own_app_slot``): the dashboard owner, or an app token for its
own slot. A job id acts only when it is a schedule of the chat named in the path.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import body_not_object_error
from kiro_crew.dashboard.handlers.autonudge import (
    _loop_source,
    _require_owner_or_own_app_slot,
)
from kiro_crew.dashboard.slot_ownership import slot_not_found
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation

logger = logging.getLogger(__name__)


def _error(message: str, code: str, status: int) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _kind(job: Any) -> str:
    """``once`` for a one-time schedule, ``quiet`` for a quiet-time one, ``repeat`` else."""
    from kiro_crew.scheduling.chat_wakes import quiet_every

    if job.schedule.kind == "at":
        return "once"
    return "quiet" if quiet_every(job) is not None else "repeat"


def _row(wakes: ChatWakes, listed: dict[str, Any]) -> dict[str, Any] | None:
    """One schedule as the popover reads it, or None once its job is gone."""
    assert wakes.cron is not None
    job = wakes.cron.get_job(listed["id"])
    if job is None:
        return None
    return {
        "id": job.id,
        "kind": _kind(job),
        "text": listed["text"],
        "at_ts": job.schedule.at_ts if job.schedule.kind == "at" else None,
        "every_secs": job.schedule.every_secs if job.schedule.kind == "every" else None,
        "cron_expr": job.schedule.cron_expr or None,
        "next_ts": listed["next"],
        "active": bool(job.enabled),
        "paused_by_user": bool(job.user_paused),
        "running": wakes.cron.is_running(job.id),
        "last_run_ts": job.last_run_ts,
        # Only whether the last run failed: its error text is the engine's English.
        "failed": job.last_status == "error",
        # A wake-up of it was sent and has not ended: a removal does not take it back.
        "pending": bool(wakes.pending.row(job.id).pending) if wakes.pending is not None else False,
    }


async def _rows(wakes: ChatWakes, chat: Conversation) -> list[dict[str, Any]]:
    from kiro_crew.scheduling.api import listed as listed_of
    from kiro_crew.scheduling.local_port import LocalScheduling

    listed = await listed_of(LocalScheduling(wakes), to=chat.inbox)
    return [row for row in (_row(wakes, item) for item in listed) if row is not None]


async def _resolve(
    request: web.Request, operation: str
) -> tuple[ChatWakes | None, Conversation | None, web.Response | None]:
    """The gate, then the gateway's schedules and the chat of the path's slot."""
    from kiro_crew.scheduling.chat_wakes import conversation_of

    slot_key = request.match_info["slot_key"]
    denied = await _require_owner_or_own_app_slot(request, operation, slot_key)
    if denied is not None:
        return None, None, denied
    state = request.app["state"]
    slot = state.get_slot(slot_key)
    if slot is None:
        return None, None, slot_not_found()
    wakes = getattr(state, "_wakes", None)
    # A chat whose transcript is not saved yet has no schedule: one finds only a saved chat.
    chat = conversation_of(slot) if wakes is not None else None
    return wakes, chat, None


async def _audit(
    request: web.Request, operation: str, outcome: str, job_id: str, error: str = ""
) -> None:
    """Best-effort record of an outcome that started no turn. Off the loop: ``sel()`` may
    set the log up, which reads and writes files."""
    session_key = request.match_info["slot_key"]
    source = _loop_source(request)
    metadata = {"schedule_id": job_id, "caller": request.remote or "", "error": error}

    def write() -> None:
        sel().log_tool_invocation(
            session_key=session_key,
            source=source,
            tool_name=operation,
            outcome=outcome,
            metadata=metadata,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # noqa: BLE001 - an audit must not change the answer
        logger.warning("chat schedules: %s audit failed", operation, exc_info=True)


def _actor(request: web.Request) -> str:
    """Who removed a schedule, for the job store's audit: an app token's ``app:<name>``,
    else the signed-in person, else the dashboard."""
    source = _loop_source(request)
    if source != "dashboard":
        return source
    user = request.get("user")
    return user if isinstance(user, str) and user else "dashboard"


async def _owned(
    request: web.Request, operation: str
) -> tuple[ChatWakes | None, Conversation | None, dict[str, Any] | None, web.Response | None]:
    """The gate, then the schedule of the path, which must be the chat's own."""
    wakes, chat, denied = await _resolve(request, operation)
    if denied is not None:
        return None, None, None, denied
    job_id = request.match_info["job_id"]
    if wakes is None:
        await _audit(request, operation, "denied", job_id, "chat_schedules_off")
        return (
            None,
            None,
            None,
            _error("Schedules for this chat are off on this Kiro Crew.", "chat_schedules_off", 503),
        )
    row = None
    if chat is not None and wakes.cron is not None:
        row = next((item for item in await _rows(wakes, chat) if item["id"] == job_id), None)
    if row is None:
        await _audit(request, operation, "denied", job_id, "chat_schedule_not_found")
        return None, None, None, _error("schedule not found", "chat_schedule_not_found", 404)
    return wakes, chat, row, None


async def api_chat_schedules_get(request: web.Request) -> web.Response:
    """GET /api/chat-schedules/slot/{slot_key}: ``{enabled, schedules}``, the next one first.

    ``enabled`` is False on a gateway with no chat inbox, where no schedule can exist."""
    wakes, chat, denied = await _resolve(request, "chat_schedules_get")
    if denied is not None:
        return denied
    if wakes is None:
        return web.json_response({"enabled": False, "schedules": []})
    rows = await _rows(wakes, chat) if chat is not None else []
    return web.json_response({"enabled": True, "schedules": rows})


async def api_chat_schedule_update(request: web.Request) -> web.Response:
    """PATCH /api/chat-schedules/slot/{slot_key}/{job_id}: body ``{active}`` pauses
    (``false``) or resumes (``true``) the schedule. Nothing else of it changes."""
    from kiro_crew.cron import CronTurnOnRefused
    from kiro_crew.cron_service.store import CronStoreBusy

    operation = "chat_schedule_update"
    wakes, chat, row, denied = await _owned(request, operation)
    if denied is not None:
        return denied
    assert wakes is not None and wakes.cron is not None and chat is not None and row is not None
    try:
        body = await request.json()
    except Exception:
        return _error("invalid JSON", "invalid_json", 400)
    if (not_object := body_not_object_error(body)) is not None:
        return not_object
    active = body.get("active")
    if not isinstance(active, bool) or set(body) != {"active"}:
        return _error("the body must be {active: true or false}", "invalid_body", 400)
    job_id = row["id"]
    try:
        changed = await wakes.cron.enable_job_async(job_id, active)
    except CronStoreBusy:
        await _audit(request, operation, "denied", job_id, "store_busy")
        return _error("The schedule store is busy. Try again.", "store_busy", 503)
    except CronTurnOnRefused as exc:
        await _audit(request, operation, "denied", job_id, "turn_on_refused")
        return _error(str(exc), "turn_on_refused", 409)
    if not changed:
        await _audit(request, operation, "denied", job_id, "chat_schedule_not_found")
        return _error("schedule not found", "chat_schedule_not_found", 404)
    await _audit(request, operation, "success", job_id, "resumed" if active else "paused")
    fresh = next((item for item in await _rows(wakes, chat) if item["id"] == job_id), None)
    return web.json_response({"ok": True, "schedule": fresh})


async def api_chat_schedule_run(request: web.Request) -> web.Response:
    """POST /api/chat-schedules/slot/{slot_key}/{job_id}/run: wake the chat with this
    schedule's text now, as its own time would.

    The run is the schedule engine's manual run, so it sends the same signed wake-up, with
    the right its grant holds and no more, and the chat's policy is checked at the send. A
    paused schedule is refused, as Run now on a paused goal loop is. A run starts an agent
    turn, so it is audit-or-deny: no record, no run."""
    from kiro_crew.cron_service.service.run_registry import RUN_REFUSED_RUNNING

    operation = "chat_schedule_run"
    wakes, _chat, row, denied = await _owned(request, operation)
    if denied is not None:
        return denied
    assert wakes is not None and wakes.cron is not None and row is not None
    job_id = row["id"]
    if not row["active"]:
        await _audit(request, operation, "denied", job_id, "chat_schedule_paused")
        return _error("This schedule is paused. Resume it first.", "chat_schedule_paused", 409)
    slot_key = request.match_info["slot_key"]
    source = _loop_source(request)
    try:
        await asyncio.to_thread(
            lambda: sel().log_tool_invocation(
                session_key=slot_key,
                source=source,
                tool_name=operation,
                outcome="invoked",
                critical=True,
                metadata={"schedule_id": job_id, "caller": request.remote or ""},
            )
        )
    except Exception:
        logger.error("chat schedule run denied: SEL audit unavailable", exc_info=True)
        return _error(
            "The audit log is unavailable. Fix the audit store, then try again.",
            "audit_unavailable",
            503,
        )
    refusal: list[str] = []
    if not wakes.cron.trigger_run(job_id, refusal=refusal):
        reason = refusal[0] if refusal else ""
        await _audit(request, operation, "denied", job_id, reason or "refused")
        if reason == RUN_REFUSED_RUNNING:
            return _error("This schedule is running now.", "chat_schedule_running", 409)
        return _error("Kiro Crew is restarting. Try again.", "shutting_down", 503)
    await _audit(request, operation, "success", job_id)
    return web.json_response({"ok": True})


async def api_chat_schedule_delete(request: web.Request) -> web.Response:
    """DELETE /api/chat-schedules/slot/{slot_key}/{job_id}: stop and remove the schedule,
    as the ``cancel`` tool does (``SchedulingPort.delete``)."""
    from kiro_crew.cron_service.store import CronStoreBusy
    from kiro_crew.scheduling.local_port import LocalScheduling

    operation = "chat_schedule_delete"
    wakes, chat, row, denied = await _owned(request, operation)
    if denied is not None:
        return denied
    assert wakes is not None and chat is not None and row is not None
    job_id = row["id"]
    try:
        gone = await LocalScheduling(wakes).delete(
            to=chat.inbox, id=job_id, actor=_actor(request), source="dashboard"
        )
    except CronStoreBusy:
        await _audit(request, operation, "denied", job_id, "store_busy")
        return _error("The schedule store is busy. Try again.", "store_busy", 503)
    if not gone:
        await _audit(request, operation, "denied", job_id, "chat_schedule_not_found")
        return _error("schedule not found", "chat_schedule_not_found", 404)
    await _audit(request, operation, "success", job_id)
    return web.json_response({"ok": True})
