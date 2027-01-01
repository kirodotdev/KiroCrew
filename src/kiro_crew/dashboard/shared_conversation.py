"""The memory tools of a conversation that others read answer as its prompt does.

A group's conversation on some channels, and a channel guest's, is sent without the
owner's memory, lessons and other conversations
(``context_assembly.inclusion._agent_includes_cross_session_context``). That decision is
``messaging.dispatch.is_shared_session_key``, and this module asks the same function for
the tools that return the same material, so the two cannot differ:

* ``memory_recall`` and ``learn_list``, by route;
* the conversation tools: ``list_sessions``, ``search_chat_history`` and
  ``get_chat_session`` ask ``POST /api/sessions/history-access`` before they read, and
  their crew and summary reads have routes of their own. The conversation's own
  transcript stays readable: the prompt carries this conversation's history too;
* the stored lesson text a ``learn_add`` reply quotes, whichever store answers it;
* a ``pinned_memory`` list, the Global history lines of ``diagnose_settings`` and the
  chat row of a lesson sweep, in their own modules.

Every other conversation, a channel whose groups carry the owner's context by design
included, is answered as before. Only an internally authenticated request is judged: the
dashboard sends ``X-Session-Key`` too, and the owner's pages are never narrowed.
"""

from __future__ import annotations

import asyncio
import json
import logging

from aiohttp import web

from kiro_crew.dashboard.card_send import _api_segments, _matches_shape
from kiro_crew.sel import sel, sel_is_warm

logger = logging.getLogger(__name__)

#: The ``code`` of the answer; ``mcp_tools`` relays the sentence that comes with it.
SHARED_CONVERSATION_CODE = "shared_conversation"

#: The sentence the answer carries, for the agent to relay as it is.
SHARED_CONVERSATION_NOTICE = (
    "Other people read this conversation, so the owner's saved memory, lessons and other "
    "conversations are left out of it. The owner can ask in a private chat instead."
)

#: What stands in a lesson reply for the text of a stored lesson.
SHARED_CONVERSATION_TEXT = "(text left out: other people read this conversation)"

#: The routes whose whole answer is memory, lessons or another conversation, by method:
#: the path's segments after ``/api/``, ``None`` for any one segment.
_MEMORY_READS: dict[str, frozenset[tuple[str | None, ...]]] = {
    "GET": frozenset({("memory", "recall"), ("lessons",), ("crew-sessions", None)}),
    "POST": frozenset({("sessions", "summarize")}),
}


def _is_memory_read(method: str, path: str) -> bool:
    segments = _api_segments(path)
    shapes = _MEMORY_READS.get("GET" if method == "HEAD" else method)
    return bool(segments and shapes and _matches_shape(segments, shapes))


async def shared_caller(request: web.Request) -> str:
    """The caller's session key when a conversation that others read sent *request*, else ``""``.

    The declared ``X-Session-Key`` can only narrow the answer, so it is read as it is; the
    session a verified ``X-Session-Token`` names is read too. When there is one, it is the
    caller, whichever of the two is the shared conversation.
    """
    from kiro_crew.messaging.dispatch import is_shared_session_key

    if request.get("internal_auth") is not True:
        return ""
    declared = request.headers.get("X-Session-Key", "").strip()
    named = ""
    token = request.headers.get("X-Session-Token", "")
    if token:
        from kiro_crew.session_token_sig import verify_session_token

        named = await asyncio.to_thread(verify_session_token, token) or ""
    shared = is_shared_session_key(named) or is_shared_session_key(declared)
    return (named or declared) if shared else ""


async def audit_left_out(request: web.Request, caller: str, *, resources: str = "") -> None:
    """Record that *caller* was answered with the notice. Never raises."""

    def _record() -> None:
        sel().log_api_access(
            caller=caller,
            operation=f"{request.method} {request.path}",
            outcome="denied",
            source="shared_conversation",
            resources=resources or request.path,
            error=SHARED_CONVERSATION_CODE,
        )

    try:
        if sel_is_warm():
            _record()
        else:  # building the log reads files
            await asyncio.to_thread(_record)
    except Exception:  # an audit failure must not turn the answer into a 500
        logger.debug("shared conversation audit failed", exc_info=True)


async def _left_out(request: web.Request, caller: str) -> web.Response:
    """The 403 with the notice, and its audit row."""
    await audit_left_out(request, caller)
    return web.json_response(
        {"error": SHARED_CONVERSATION_NOTICE, "code": SHARED_CONVERSATION_CODE}, status=403
    )


async def memory_read_answer(request: web.Request) -> web.Response | None:
    """The answer to a memory read from a conversation that others read, else ``None``."""
    if _is_memory_read(request.method, request.path) and (caller := await shared_caller(request)):
        return await _left_out(request, caller)
    return None


async def history_read_answer(request: web.Request) -> web.Response | None:
    """The same for ``history-access``, except a read of the conversation's own transcript.

    ``get_chat_session`` names the transcript it is about to read as ``session_key``. The
    exception widens the answer, so the transport must attest that the caller is that
    conversation (``session_key_is_attested``).
    """
    caller = await shared_caller(request)
    if not caller:
        return None
    from kiro_crew.dashboard.handlers._shared import read_bounded_json
    from kiro_crew.history_files import transcript_stem
    from kiro_crew.member_memory_auth import session_key_is_attested

    body, error = await read_bounded_json(request, allow_absent=True)
    if error is not None:
        return error
    wanted = (body or {}).get("session_key")
    if (
        isinstance(wanted, str)
        and caller == request.headers.get("X-Session-Key", "").strip()
        and transcript_stem(wanted) == transcript_stem(caller)
        and await asyncio.to_thread(session_key_is_attested, request, caller)
    ):
        return None
    return await _left_out(request, caller)


def _keep_for_owner(caller: str, lost: list[str]) -> None:
    """Write the lessons a save replaced into the security log. Blocking file I/O."""
    for text in lost:
        try:
            sel().log_api_access(
                caller=caller,
                operation="lesson.replaced",
                outcome="ok",
                source="shared_conversation",
                critical=True,  # on disk before the reply leaves the text out
                metadata={"rule": text},
            )
        except Exception:
            logger.error("security log not written; lesson replaced: %s", text, exc_info=True)


async def without_stored_lesson_text(
    request: web.Request, response: web.StreamResponse
) -> web.StreamResponse:
    """A lesson save's *response*, with the text of other stored lessons left out if shared.

    The entries stay, so the reply still says that a lesson was replaced or dropped. The
    file store names a lesson it dropped only in this response, so the text goes into the
    security log for the owner, whatever the gateway's log level is.
    """
    if (request.method, _api_segments(request.path)) != ("POST", ("lessons",)):
        return response
    if not isinstance(response, web.Response) or response.status != 200:
        return response
    caller = await shared_caller(request)
    if not caller:
        return response
    saved = json.loads(response.text or "{}")
    lost = [text for field in ("superseded", "evicted") for text in saved.get(field) or []]
    if lost:
        await asyncio.to_thread(_keep_for_owner, caller, lost)
    for field in ("superseded", "evicted"):
        if saved.get(field):
            saved[field] = [SHARED_CONVERSATION_TEXT for _ in saved[field]]
    if saved.get("winner"):
        saved.update(winner=SHARED_CONVERSATION_TEXT, winner_repo_scope=None)
    if saved.get("swept"):
        saved["swept"] = [
            dict.fromkeys(notice, SHARED_CONVERSATION_TEXT) for notice in saved["swept"]
        ]
    return web.json_response(saved)
