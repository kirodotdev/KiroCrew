"""The host owner's waiting questions without a dashboard: list, read, answer.

Handlers for ``GET /v1/crew/owner/questions``, ``GET /v1/crew/owner/questions/{question_id}``
and ``POST /v1/crew/owner/questions/{question_id}/answer``, served only through
:func:`kiro_crew.dashboard.crew_api_owner.owner_route` and only to the host owner: a
Shared Crew teammate, an app credential and an internal caller get 403 ``owner_only``.

A question is a question card a tool call blocks on (``choice``), or an MCP server's
form (``form``) or link (``link``); ``crew_api_question_index`` keeps them. An answer
goes through the resolver the dashboard's own card uses, so the first valid answer wins
whichever side it came from, and a later one gets 409 with how the question ended.

A question of a chat ``GET /v1/crew/chats`` does not list to the owner is not in the
list, and its id answers 404 as an unknown one does. No response, log line or audit row
holds an answer. A link is in the two GET answers and only while the question waits, and
every answer of these routes is ``Cache-Control: no-store``.

One ``GET`` whose answer holds the whole pending list, with no ``chat`` and no ``after``,
lets a question card open with no dashboard open for the 60 seconds after that answer
was sent (:class:`_WholeList`, ``crew_api_question_index.owner_read_covers``). No other
read or stream does. An answer holds at most :data:`LIMIT_MAX` questions, so while more
wait no read counts; they are read page by page and answered as always.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final

from aiohttp import web

from kiro_crew.agent_sdk.elicitation import (
    ELICITATION_ACCEPT,
    ELICITATION_ACTIONS,
    ElicitationContentError,
)
from kiro_crew.dashboard import crew_api_question_index as questions
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.elicitation_answer import (
    ELICITATION_BODY_MAX_BYTES,
    ElicitationNotPending,
    settle_elicitation,
)
from kiro_crew.dashboard.handlers._shared import read_bounded_json

logger = logging.getLogger(__name__)

LIST_OPERATION: Final = "crew_api.questions.list"
READ_OPERATION: Final = "crew_api.questions.read"
ANSWER_OPERATION: Final = "crew_api.questions.answer"

LIMIT_DEFAULT: Final = 20
LIMIT_MAX: Final = 100

_Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class _Refused(Exception):
    """An answer the question cannot take: a 400's code and message."""


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status)


def _unknown() -> web.Response:
    return _error(404, "not_found", "no such question")


def _unavailable() -> web.Response:
    return _error(503, "instance_unavailable", "the questions cannot be read right now")


def _question(question: questions.Question, chat: str) -> dict[str, Any]:
    """*question* in the contract's ``OwnerQuestion`` shape."""
    return {
        "id": question.id,
        "object": "question",
        "kind": question.kind,
        "state": question.state,
        "ended_reason": question.ended_reason,
        "chat": chat,
        "created_at": question.created_at,
        "expires_at": question.expires_at,
        "ended_at": question.ended_at,
        # Empty once it ended: its text, fields and link are not kept.
        **question.view,
    }


async def _owner_chats(state: Any) -> Any:
    """What says which chats the owner is shown, or ``None`` when it cannot be read."""
    if getattr(getattr(state, "sessions", None), "final_drain_started", False) is True:
        return None
    try:
        return await questions.owner_chats(state)
    except Exception as exc:  # noqa: BLE001 - answered 503
        logger.warning("Owner question chats not read: %s", type(exc).__name__)
        return None


class _WholeList(web.Response):
    """The answer that holds every waiting question: ``web.json_response`` of *body*,
    which counts as the owner's read once all of it was handed to the connection. When
    the client left before that, or the write failed, nothing is recorded."""

    def __init__(self, request: web.Request, body: dict[str, Any]) -> None:
        super().__init__(text=json.dumps(body), content_type="application/json")
        self._read_by = request

    async def write_eof(self, data: bytes = b"") -> None:
        transport = self._read_by.transport
        if transport is not None:
            # The write returns only once no byte is left in the transport's buffer.
            transport.set_write_buffer_limits(high=0)
        try:
            await super().write_eof(data)
        finally:
            if transport is not None:
                transport.set_write_buffer_limits()
        questions.note_owner_read(self._read_by.app["state"], self._read_by.transport)


async def list_questions(request: web.Request) -> web.Response:
    """Questions in one state (``pending`` when none is named), oldest first. Serves
    ``HEAD`` too, whose answer holds no list."""
    if (denied := await _host_owner_refusal(request, LIST_OPERATION)) is not None:
        return denied
    query = request.query
    wanted = query.get("state", questions.PENDING)
    raw_limit = query.get("limit", str(LIMIT_DEFAULT))
    if wanted not in questions.STATES:
        return _error(400, "invalid_request", f"state must be one of {', '.join(questions.STATES)}")
    if len(raw_limit) > len(str(LIMIT_MAX)) or not (
        raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= LIMIT_MAX
    ):
        return _error(400, "invalid_request", f"limit must be 1 to {LIMIT_MAX}")
    state, chat = request.app["state"], query.get("chat")
    chats = await _owner_chats(state)
    if chats is None:
        return _unavailable()
    rows = []
    seen: dict[str, Any] = {}
    for question in questions.gateway_question_index(state).questions():
        if question.state != wanted:
            continue
        mine = questions.visible_chat(state, chats, question, seen)
        if mine is not None and chat in (None, mine):
            rows.append(_question(question, mine))
    if "after" in query:
        ids = [row["id"] for row in rows]
        if query["after"] not in ids:
            return _error(400, "invalid_request", "after names no question in this list")
        rows = rows[ids.index(query["after"]) + 1 :]
    limit = int(raw_limit)
    data = rows[:limit]
    has_more = len(rows) > limit
    body = {
        "object": "list",
        "data": data,
        "first_id": data[0]["id"] if data else None,
        "last_id": data[-1]["id"] if data else None,
        "has_more": has_more,
    }
    whole = wanted == questions.PENDING and chat is None and "after" not in query and not has_more
    if whole and request.method == "GET":
        return _WholeList(request, body)
    return web.json_response(body)


async def read_question(request: web.Request) -> web.Response:
    """One question by its ``que_`` id, in whatever state it is."""
    if (denied := await _host_owner_refusal(request, READ_OPERATION)) is not None:
        return denied
    state = request.app["state"]
    chats = await _owner_chats(state)
    if chats is None:
        return _unavailable()
    question = questions.gateway_question_index(state).get(request.match_info["question_id"])
    chat = questions.visible_chat(state, chats, question) if question is not None else None
    if question is None or chat is None:
        return _unknown()
    return web.json_response(_question(question, chat))


def _choice_answers(question: questions.Question, answers: Any) -> dict[str, str]:
    """*answers* keyed by each question's text, as the card's own resolver takes them.

    Every question needs one, as the dashboard's card asks. The refusals name a
    question's id and never a value.
    """
    from kiro_crew.agent_sdk import fits_tool_result
    from kiro_crew.session_directive import MAX_TOOL_RESULT_CHARS
    from kiro_crew.validation_parts.ask_question_card import (
        _ASK_MAX_ANSWER_LEN,
        format_ask_answers,
    )

    asked = {row["id"]: row["question"] for row in question.view["questions"]}
    if not isinstance(answers, dict) or not set(answers) <= set(asked):
        raise _Refused(
            "invalid_answer", f"answers must be an object with the keys {', '.join(asked)}"
        )
    out: dict[str, str] = {}
    for name, text in asked.items():
        value = answers.get(name)
        if not isinstance(value, str) or not value.strip():
            raise _Refused("invalid_answer", f"{name} needs a text answer")
        if len(value) > _ASK_MAX_ANSWER_LEN:
            raise _Refused("invalid_answer", f"{name} exceeds {_ASK_MAX_ANSWER_LEN} characters")
        out[text] = value
    if not fits_tool_result(format_ask_answers(out.items()), MAX_TOOL_RESULT_CHARS):
        raise _Refused(
            "invalid_answer", f"the answers together exceed {MAX_TOOL_RESULT_CHARS} characters"
        )
    return out


def _settle(state: Any, request: web.Request, question: questions.Question, body: dict) -> bool:
    """Answer *question*, if it still waits. No await, so the question checked is the
    question answered. Raises :class:`_Refused` and leaves it waiting."""
    action = body["action"]
    if question.kind == questions.CHOICE:
        from kiro_crew.shared_crew.decisions import request_principal

        answers = None
        if action == ELICITATION_ACCEPT:
            answers = _choice_answers(question, body.get("answers"))
        return state.resolve_question(
            question.request_id,
            answers,
            reason=None if answers is not None else "dismissed",
            responder=request_principal(request),
        )
    slot = state._slots.get(question.slot_key)
    if slot is None:
        return False
    try:
        settle_elicitation(
            state, slot, question.request_id, question.mid, action, body.get("content")
        )
    except ElicitationNotPending:
        return False
    except ElicitationContentError as exc:
        raise _Refused("invalid_answer", str(exc)) from None
    return True


def _check_body(body: dict[str, Any], kind: str) -> None:
    """Refuse a body whose action or keys do not fit a question of *kind*."""
    action = body.get("action")
    if not isinstance(action, str) or action not in ELICITATION_ACTIONS:
        raise _Refused("invalid_request", "action must be accept, decline or cancel")
    takes = {"action"}
    if action == ELICITATION_ACCEPT:
        takes |= {questions.CHOICE: {"answers"}, questions.FORM: {"content"}}.get(kind, set())
    if not set(body) <= takes:
        raise _Refused(
            "invalid_request", f"{action} on a {kind} question takes {', '.join(sorted(takes))}"
        )
    if "content" in body and not isinstance(body["content"], dict):
        raise _Refused("invalid_request", "content must be an object")


async def answer_question(request: web.Request) -> web.Response:
    """Answer one waiting question. The first valid answer wins."""
    if (denied := await _host_owner_refusal(request, ANSWER_OPERATION)) is not None:
        return denied
    body, refused = await read_bounded_json(request, max_bytes=ELICITATION_BODY_MAX_BYTES)
    if refused is not None:
        if refused.status == 400:
            return _error(400, "invalid_request", "the body must be a JSON object")
        return refused  # 413 or 415, with its code
    assert body is not None
    state = request.app["state"]
    chats = await _owner_chats(state)
    if chats is None:
        return _unavailable()
    # From here to the answer nothing awaits.
    question = questions.gateway_question_index(state).get(request.match_info["question_id"])
    chat = questions.visible_chat(state, chats, question) if question is not None else None
    if question is None or chat is None:
        return _unknown()
    settled, error = False, ""
    response: web.Response | None = None
    if question.state == questions.PENDING:
        try:
            _check_body(body, question.kind)
            settled = _settle(state, request, question, body)
        except _Refused as exc:
            error, message = exc.args
            response = _error(400, error, message)
    if settled:
        response = web.json_response(_question(question, chat))
    elif response is None:
        error = "question_already_resolved"
        extra = {"state": question.state}
        if question.ended_reason is not None:
            extra["ended_reason"] = question.ended_reason
        response = contract_error(
            409, error, "this question no longer waits", request_id_for(request), extra=extra
        )
    await _audit(request, question.id, question.state if settled else "denied", error)
    return response


async def _audit(request: web.Request, question_id: str, outcome: str, error: str) -> None:
    caller = str(request["user"])

    def write() -> None:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation=ANSWER_OPERATION,
            outcome=outcome,
            source="crew-api",
            resources=f"question={question_id}",
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("Owner question API audit failed")


def _no_store(handler: _Handler) -> _Handler:
    @functools.wraps(handler)
    async def served(request: web.Request) -> web.StreamResponse:
        response = await handler(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    # What a caller unwraps is the route's own check, as on every other Owner route.
    served.__wrapped__ = getattr(handler, "__wrapped__")  # type: ignore[attr-defined]
    return served


api_list_questions = _no_store(owner_route(list_questions, LIST_OPERATION))
api_read_question = _no_store(owner_route(read_question, READ_OPERATION))
api_answer_question = _no_store(owner_route(answer_question, ANSWER_OPERATION))
