"""The owner's Crew data, refused to a session a Slack shared user drives.

With Slack shared access on (``slack.shared_access``) a shared user's turn runs as
the owner, and the Crew tools the agent runs without asking would read and change
the owner's wider data for them. While a session is marked as driven by a shared
user (``slack.turn_requester.shared_session_marked``), the gateway answers that
session's calls of those tools with 403 and one sentence the agent can relay:

* the owner's other conversations: ``list_sessions``, ``search_chat_history`` and
  ``get_chat_session``. They read the transcripts in their own process, so each asks
  :data:`HISTORY_ACCESS_PATH` first and stops on this refusal. The desktop agent's
  ``sessions_overview``, ``sessions_find`` and ``open_in_app`` answer from their own
  routes, so those are refused by path, and so are its ``screen_draw`` and
  ``screen_clear``, which draw on the owner's screen;
* saved memory and lessons: ``memory_recall``, ``memory_rate`` and the ``learn_*`` tools. A session
  only ``member`` people drove keeps the look-up, the lesson list and, in a turn a
  member's own message opened, the lesson save (:data:`_MEMBER_ROUTES`);
* artifacts, runs and schedules: the ``artifact_*`` tools and ``deploy_artifact``,
  the ``workflow_*`` and ``spawn_*`` tools, ``task_run``, and every cron tool
  (judged by name in ``POST /api/crons/tools``, :func:`shared_turn_cron_tool_refusal`).

Only an internally authenticated request is judged, by the session it names
(``X-Session-Key``) and the session its verified session token names; either one
marked refuses it. A browser request is never judged, so the owner's dashboard is
never refused. Every other route, and every unmarked session, passes untouched.

A native Slack session whose background job's wake turn runs now is judged the
same way (``agent_sdk.background_tasks.BackgroundTaskStore.unattended_wake_keys``): no
message opened that turn, so it reads no owner data whoever started the job. The
mark is the engine's own turn boundary, kept across a session's MCP reload; a
session with jobs off, and every dashboard chat, never carries it.

Built like the Dashboard card's delegation gate (``dashboard/card_send.py``): an
arrival layer records the marks before anything awaits, so a mark the owner's next
turn clears mid-request cannot admit a request that arrived while it was set.

The memory tools of a conversation that others read (a group's on some channels) are
answered here first, by their own rule: ``dashboard/shared_conversation.py``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.card_send import _CRON_TOOLS_ROUTE, _api_segments, _matches_shape
from kiro_crew.dashboard.shared_conversation import (
    history_read_answer,
    memory_read_answer,
    without_stored_lesson_text,
)
from kiro_crew.sel import sel
from kiro_crew.slack.turn_requester import (
    SHARED_TURN_REFUSAL,
    SHARED_TURN_REFUSED_CODE,
    marked_sessions,
    marked_sessions_in_memory,
    running_turn_member,
    session_all_members,
    session_mark_key,
    shared_session_marked,
    shared_session_marked_in_memory,
)

logger = logging.getLogger(__name__)

#: The route the three conversation tools ask before they read any transcript.
HISTORY_ACCESS_PATH = "/api/sessions/history-access"

_Shape = tuple[str | None, ...]

#: Every route whose first segment is one of these belongs to the listed tools alone.
_OWNER_DATA_AREAS = frozenset(
    {
        "artifacts",
        "artifact-folders",
        "workflows",
        "desktop-agent-sessions",
        "desktop-agent-screen",
        "knowledge",
    }
)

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
            # ``memory_rate`` writes a verdict on the owner's memory; no role keeps it.
            ("memory", "rate"),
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
#: Request key: the sessions a job's wake turn ran on when the request ARRIVED.
_WAKES_AT_ARRIVAL = "kirocrew_shared_turn_wakes_at_arrival"


def _unattended_wakes() -> frozenset[str] | None:
    """The native Slack sessions a job's wake turn runs on now; None when unreadable."""
    try:
        from kiro_crew.agent_sdk.background_tasks import STORE

        return STORE.unattended_wake_keys()
    except Exception:  # noqa: BLE001 -- the caller fails closed
        logger.warning("unattended wake turns unreadable; refusing", exc_info=True)
        return None


#: The owner-data routes a marked session keeps while every person who drove it is a
#: ``member`` (``slack.turn_requester.session_all_members``): the memory look-up, the
#: lesson list and the lesson save. Change and remove stay refused for every role.
_MEMBER_ROUTES = frozenset(
    {("GET", ("memory", "recall")), ("GET", ("lessons",)), ("POST", ("lessons",))}
)
#: Request key: ``(person key, person)`` of the member a lesson save from a marked
#: session is written for. Set by :func:`shared_turn_owner_data_middleware` alone.
MEMBER_WRITER = "kirocrew_shared_turn_member_writer"


@web.middleware
async def shared_turn_arrival_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Record, before anything awaits, which sessions are marked as the request arrives.

    The owner's next turn can clear a mark while a request the shared turn sent is
    still on its way through auth. Every refusal reads :func:`_marked_for`, so that
    request stays refused. Taken only for a request a refusal can judge (an
    owner-data route or the cron tools route), so no other request copies the set
    or, while the record is unreadable, retries its read. A record not read yet is
    read on a worker thread; every later check here reads memory alone.
    """
    if _judged_route(request.method, request.path):
        marks = marked_sessions_in_memory()
        if marks is None:
            marks = await asyncio.to_thread(marked_sessions)
        request[_MARKED_AT_ARRIVAL] = marks
        request[_WAKES_AT_ARRIVAL] = _unattended_wakes()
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
    arrived = request.get(_MARKED_AT_ARRIVAL)
    # After the arrival layer the record was already read off the loop, so memory
    # answers. Without it nothing has read the record, and this read does.
    read = shared_session_marked if arrived is None else shared_session_marked_in_memory
    if read(session_key) or _wake_running_for(request, session_key):
        return True
    return isinstance(arrived, frozenset) and session_mark_key(session_key) in arrived


def _wake_running_for(request: Any, session_key: str) -> bool:
    """Whether a job's wake turn runs on native Slack *session_key*, now or at arrival.

    Unreadable reads as running for a native Slack session (fail closed); any other
    session is never one (``BackgroundTaskStore.unattended_wake_keys``).
    """
    from kiro_crew.messaging.link import canonical_key

    key = canonical_key(session_key)
    if not key.startswith("slack:"):
        return False
    for wakes in (_unattended_wakes(), request.get(_WAKES_AT_ARRIVAL, frozenset())):
        if wakes is None or key in wakes:
            return True
    return False


async def _marked_callers(request: web.Request) -> list[str]:
    """The marked sessions this internal request comes from (none: it is not judged).

    The declared ``X-Session-Key`` can only add a refusal, so it is read as it is;
    the session a verified ``X-Session-Token`` names is read too.
    """
    declared = request.headers.get("X-Session-Key", "").strip()
    marked = [declared] if _marked_for(request, declared) else []
    token = request.headers.get("X-Session-Token", "")
    if not token or not (
        marked_sessions_in_memory() != frozenset()
        or request.get(_MARKED_AT_ARRIVAL)
        or _unattended_wakes() != frozenset()
        or request.get(_WAKES_AT_ARRIVAL)
    ):
        # Nothing is marked, so no session the token could name is: skip its read.
        return marked
    from kiro_crew.session_token_sig import verify_session_token

    named = await asyncio.to_thread(verify_session_token, token)
    return marked + [named] if _marked_for(request, named) else marked


def _member_pass(method: str, path: str, marked: list[str], declared: str) -> tuple[bool, Any]:
    """Whether a member's session keeps *method* *path*, and a lesson save's writer.

    ``(True, None)`` for a memory look-up or the lesson list when every *marked*
    session is driven by members only. ``(True, (person key, person))`` for a lesson
    save when, besides that, one member's own message opened the turn running there.
    ``(False, None)`` for every other route and every unclear case, and for a request
    whose *declared* ``X-Session-Key`` is not one of the marked sessions: the routes
    read that header, and would take the request for the owner's. Reads the people
    record: run it off the event loop.
    """
    method = "GET" if method == "HEAD" else method
    if (method, _api_segments(path)) not in _MEMBER_ROUTES or declared not in marked:
        return False, None
    if not all(session_all_members(key) for key in marked):
        return False, None
    if method != "POST":
        return True, None
    writers = {running_turn_member(key) for key in marked}
    writer = writers.pop() if len(writers) == 1 else None
    return writer is not None, writer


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
    request from an unmarked session and every other route pass untouched. A marked
    session whose every sender is a ``member`` keeps :data:`_MEMBER_ROUTES`; its
    lesson save reaches the route with :data:`MEMBER_WRITER` set.
    """
    left_out = await memory_read_answer(request)
    if left_out is not None:
        return left_out
    if request.get("internal_auth") is True and is_owner_data_route(request.method, request.path):
        marked = await _marked_callers(request)
        if marked and any(_wake_running_for(request, key) for key in marked):
            # A job's wake turn runs there: no message opened it, so no member's
            # exception applies (a lesson save would be written in a member's name).
            return _refusal(request)
        if marked:
            try:
                declared = request.headers.get("X-Session-Key", "").strip()
                allowed, writer = await asyncio.to_thread(
                    _member_pass, request.method, request.path, marked, declared
                )
            except Exception:  # a role that cannot be read is a guest's
                logger.warning("shared turn role check failed; refusing", exc_info=True)
                allowed, writer = False, None
            if not allowed:
                return _refusal(request)
            if writer is not None:
                request[MEMBER_WRITER] = writer
    return await without_stored_lesson_text(request, await handler(request))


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
    here: :func:`shared_turn_owner_data_middleware` answers it first. A conversation
    that others read may read its own transcript alone (``shared_conversation``).
    """
    left_out = await history_read_answer(request)
    # Compared with None: a response object can be falsy on the oldest supported aiohttp.
    return web.json_response({"ok": True}) if left_out is None else left_out
