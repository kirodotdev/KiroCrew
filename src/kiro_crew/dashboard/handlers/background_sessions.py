"""``GET /api/background-sessions``: the owner's list of the sessions cron jobs opened in the background.

Such a session shows in no other list and may run with Trust, so the Schedule page
draws this one. Rows come only from the gateway's birth records, newest first and
bounded: no transcript can add a row or hide one, and a row whose transcript is gone
stays. Only the owner reads it (``background_sessions.read`` in ``OWNER_RULES``).
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from kiro_crew.background_session_birth import Birth, births
from kiro_crew.cron import cron_job_id_from_session_key
from kiro_crew.dashboard import background_slots
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

#: At most this many rows are loaded.
LIMIT = 50

_DASHBOARD_PREFIX = "dashboard:"


def _approval_mode(slot: Any) -> str:
    """``yolo``, ``trust``, ``trust_reads`` or ``normal``: what answers this chat's calls now."""
    from kiro_crew.dashboard.slot_projection import chat_yolo_remaining
    from kiro_crew.safety_override import safety_override

    if chat_yolo_remaining(slot) != 0 or safety_override().status().active:
        return "yolo"
    if slot._trust:
        return "trust"
    if slot._trust_reads:
        return "trust_reads"
    return "normal"


def _live_slot(state: Any, birth: Birth) -> Any:
    """The open background slot of *birth*'s transcript, else ``None``."""
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    if not birth.key.startswith(_DASHBOARD_PREFIX):
        return None
    slot = state._slots.get(birth.key[len(_DASHBOARD_PREFIX) :])
    if slot is None or not background_slots.is_background(slot):
        return None
    return slot if slot_history_key(slot) == birth.key else None


def _job(state: Any, birth: Birth) -> tuple[str, str]:
    job_id = cron_job_id_from_session_key(birth.job)
    crons = getattr(state, "crons", None)
    try:
        job = crons.get_job(job_id) if job_id and crons is not None else None
    except Exception:  # noqa: BLE001 -- a removed or unreadable job keeps its id
        job = None
    name = getattr(job, "name", "") if job is not None else ""
    return job_id, name if isinstance(name, str) else ""


def _saved(log: Any, rows: list[Birth]) -> dict[str, tuple[bool, str]]:
    """Each transcript's presence and saved title (file reads, so run in a thread)."""
    saved: dict[str, tuple[bool, str]] = {}
    for birth in rows:
        present = log is not None and log.has_log(birth.key)
        title = ""
        if present:
            try:
                raw = log.get_metadata(birth.key).get("title")
            except Exception:  # noqa: BLE001 -- an unreadable line has no title
                raw = None
            title = raw if isinstance(raw, str) else ""
        saved[birth.key] = (present, title)
    return saved


async def api_background_sessions(request: web.Request) -> web.Response:
    """GET: the background sessions cron jobs opened, newest first."""
    denied = await require_owner_dashboard_request(request, "background_sessions.read")
    if denied is not None:
        return denied
    from kiro_crew.dashboard.slot_projection import turn_in_flight

    state = request.app["state"]
    rows, more = await asyncio.to_thread(births, LIMIT)
    saved = await asyncio.to_thread(_saved, state.conversation_log, rows)
    sessions = []
    for birth in rows:
        slot = _live_slot(state, birth)
        present, title = saved[birth.key]
        job_id, job_name = _job(state, birth)
        sessions.append(
            {
                "key": (
                    birth.key[len(_DASHBOARD_PREFIX) :]
                    if birth.key.startswith(_DASHBOARD_PREFIX)
                    else birth.key
                ),
                "title": (getattr(slot, "title", "") or title) if slot is not None else title,
                "job_id": job_id,
                "job_name": job_name,
                "created_at": birth.created_at,
                "open": slot is not None,
                "running": slot is not None and turn_in_flight(slot),
                "mode": _approval_mode(slot) if slot is not None else None,
                "transcript": present or slot is not None,
            }
        )
    return web.json_response({"sessions": sessions, "limit": LIMIT, "more": more})
