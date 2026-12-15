"""The owner's Crew data, refused to a session a Slack shared user drives.

With Slack shared access on (``slack.shared_access``) a shared user's turn runs as
the owner, and the Crew tools the agent runs without asking would read and change
the owner's wider data for them. While a session is marked as driven by a shared
user (``slack.turn_requester.shared_session_marked``), the gateway answers that
session's calls of those tools with 403 and one sentence the agent can relay:

* the owner's other conversations: ``list_sessions``, ``search_chat_history`` and
  ``get_chat_session``. They read the transcripts in their own process, so each asks
  :data:`HISTORY_ACCESS_PATH` first and stops on this refusal;
* saved memory and lessons: ``memory_recall`` and the ``learn_*`` tools;
* artifacts, runs and schedules: the ``artifact_*`` tools and ``deploy_artifact``,
  the ``workflow_*`` and ``spawn_*`` tools, ``task_run``, and every cron tool
  (judged by name in ``POST /api/crons/tools``, :func:`shared_turn_cron_tool_refusal`).

Only an internally authenticated request is judged, by the session it names
(``X-Session-Key``) and the session its verified session token names; either one
marked refuses it. A browser request is never judged, so the owner's dashboard is
never refused. Every other route, and every unmarked session, passes untouched.

Built like the Dashboard card's delegation gate (``dashboard/card_send.py``): an
arrival layer records the marks before anything awaits, so a mark the owner's next
turn clears mid-request cannot admit a request that arrived while it was set.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.card_send import _CRON_TOOLS_ROUTE, _api_segments, _matches_shape
from kiro_crew.sel import sel
from kiro_crew.slack.turn_requester import (
    SHARED_TURN_REFUSAL,
    SHARED_TURN_REFUSED_CODE,
    any_session_marked,
    marked_sessions,
    session_mark_key,
    shared_session_marked,
)

logger = logging.getLogger(__name__)

#: The route the three conversation tools ask before they read any transcript.
HISTORY_ACCESS_PATH = "/api/sessions/history-access"

_Shape = tuple[str | None, ...]

#: Every route whose first segment is one of these belongs to the listed tools alone.
_OWNER_DATA_AREAS = frozenset({"artifacts", "artifact-folders", "workflows"})

#: The other routes the listed tools call, by method (``"*"`` = any method). Each shape
#: is the path's segments after ``/api/``; ``None`` stands for any one non-empty
#: segment (an id).
_OWNER_DATA_ROUTES: dict[str, frozenset[_Shape]] = {
    "*": frozenset({("lessons",), ("crew-sessions", None)}),
    "GET": frozenset(
        {
            ("memory", "recall"),
            ("spawn",),
            ("spawn", None),
            ("spawn", None, "resume"),
        }
    ),
    "POST": frozenset(
        {
            ("sessions", "history-access"),
            ("sessions", "summarize"),
            ("deploy", "deploy"),
            ("taskrunner",),
            ("spawn",),
            *(
                ("spawn", None, verb)
                for verb in ("continue", "steer", "release", "release-deferred")
            ),
        }
    ),
    # ``spawn_stop``; no tool a shared turn keeps deletes under ``/api/spawn``.
    "DELETE": frozenset({("spawn", None)}),
}
#: ``GET /api/spawn/<name>`` routes that are not a run's id: tools outside the list
#: (``resource_status``, the session memory block) read them.
_SPAWN_READS_KEPT = frozenset({"adaptive", "lanes", "session-memory"})


def is_owner_data_route(method: str, path: str) -> bool:
    """Whether *method* *path* is a route only the refused tools call."""
    method = "GET" if method == "HEAD" else method
    segments = _api_segments(path)
    if not segments:
        return False
    if segments[0] in _OWNER_DATA_AREAS:
        return True
    if (
        method == "GET"
        and len(segments) == 2
        and segments[0] == "spawn"
        and segments[1] in _SPAWN_READS_KEPT
    ):
        return False
    return _matches_shape(segments, _OWNER_DATA_ROUTES["*"]) or _matches_shape(
        segments, _OWNER_DATA_ROUTES.get(method, frozenset())
    )


#: Request key: the marked sessions when the request ARRIVED.
_MARKED_AT_ARRIVAL = "kirocrew_shared_turn_marks_at_arrival"


@web.middleware
async def shared_turn_arrival_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Record, before anything awaits, which sessions are marked as the request arrives.

    The owner's next turn can clear a mark while a request the shared turn sent is
    still on its way through auth. Every refusal reads :func:`_marked_for`, so that
    request stays refused. Taken only for a request a refusal can judge (an
    owner-data route or the cron tools route), so no other request copies the set
    or, while the record is unreadable, retries its read.
    """
    if _judged_route(request.method, request.path):
        request[_MARKED_AT_ARRIVAL] = marked_sessions()
    return await handler(request)


def _judged_route(method: str, path: str) -> bool:
    """Whether a refusal judges *method* *path*: an owner-data route or the cron tools."""
    if method == "POST" and _api_segments(path) in (_CRON_TOOLS_ROUTE, ("slack", "permissions")):
        return True
    return is_owner_data_route(method, path)


def _marked_for(request: Any, session_key: str) -> bool:
    """Whether *session_key* is marked now, or was when *request* arrived."""
    if not session_key:
        return False
    if shared_session_marked(session_key):
        return True
    arrived = request.get(_MARKED_AT_ARRIVAL)
    return isinstance(arrived, frozenset) and session_mark_key(session_key) in arrived


async def _caller_marked(request: web.Request) -> bool:
    """Whether the session this internal request comes from is marked.

    The declared ``X-Session-Key`` can only add a refusal, so it is read as it is;
    the session a verified ``X-Session-Token`` names is read too.
    """
    if _marked_for(request, request.headers.get("X-Session-Key", "").strip()):
        return True
    token = request.headers.get("X-Session-Token", "")
    if not token or not (any_session_marked() or request.get(_MARKED_AT_ARRIVAL)):
        # Nothing is marked, so no session the token could name is: skip its read.
        return False
    from kiro_crew.session_token_sig import verify_session_token

    return _marked_for(request, await asyncio.to_thread(verify_session_token, token))


def _refusal(request: web.Request, tool: str = "") -> web.Response:
    """The 403, with its security-event audit row."""
    try:
        sel().log_api_access(
            caller=request.headers.get("X-Session-Key", "").strip() or request.remote or "",
            operation=f"{request.method} {request.path}",
            outcome="denied",
            source="slack_shared_access",
            resources=f"tool={tool}" if tool else request.path,
            error=SHARED_TURN_REFUSED_CODE,
        )
    except Exception:  # an audit failure must not turn a refusal into a 500
        logger.debug("shared turn refusal audit failed", exc_info=True)
    return web.json_response(
        {"error": SHARED_TURN_REFUSAL, "code": SHARED_TURN_REFUSED_CODE}, status=403
    )


@web.middleware
async def shared_turn_owner_data_middleware(
    request: web.Request, handler: Any
) -> web.StreamResponse:
    """Refuse an owner-data route called from a session a shared user drives.

    Inner to token auth, whose ``internal_auth`` it reads. A browser request, a
    request from an unmarked session and every other route pass untouched.
    """
    if (
        request.get("internal_auth") is True
        and is_owner_data_route(request.method, request.path)
        and await _caller_marked(request)
    ):
        return _refusal(request)
    return await handler(request)


def shared_turn_cron_tool_refusal(
    request: web.Request, session_key: str, tool_name: str
) -> web.Response | None:
    """The 403 for cron tool *tool_name* from a marked session, or ``None``.

    ``POST /api/crons/tools`` calls this with the tool name it validated and the
    session it verified. Every cron tool reads or changes the owner's schedules.
    """
    if not _marked_for(request, session_key):
        return None
    return _refusal(request, tool_name)


async def api_history_access(request: web.Request) -> web.Response:
    """``POST /api/sessions/history-access``: the conversation tools may read history.

    Internal callers only (``server_internal_paths``). A marked session never gets
    here: :func:`shared_turn_owner_data_middleware` answers it first.
    """
    return web.json_response({"ok": True})
