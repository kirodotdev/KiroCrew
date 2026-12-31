"""Agent-question HTTP API — question-card state, and the blocking ask round-trip.

Cards come in two kinds and these routes serve both. A card carrying an
``ask_id`` has a server-side wait behind it; a card carrying a ``card_id`` is
stateless and blocks nothing. The MCP ``ask_question`` tool produces the
BLOCKING kind through the ``/api/agent-ask/*`` routes at the bottom of this
module (see :func:`kiro_crew.mcp_tools.control.ask_question`): the tool call
holds until the user responds and the answers return as its tool result.

``POST /api/agent-ask/open`` / ``/{ask_id}/wait`` / ``/{ask_id}/withdraw``
    Machine routes for the tool. Strict internal paths whose caller is the
    attested session key; the card goes to that session's own slot.

``POST /api/ask-question``
    Opens a blocking ask addressed by body ``session_key``: validates the
    payload, broadcasts a ``question_card`` with an ``ask_id`` to the owning
    slot's dashboard clients, and holds the request open until the user answers
    or the window elapses. Owner-only; no in-tree caller uses it now.

``POST /api/ask-question/{ask_id}/answer``
    Called by the dashboard when the user submits or dismisses a blocking card
    of either origin. Resolves the wait.

``GET /api/ask-question/pending``
    Read-only rehydration after a reload or websocket reconnect, since
    ``question_card`` is a one-shot broadcast. Returns pending cards plus recent
    blocking-card terminal reasons.

``POST /api/ask-question/dismiss``
    Retires a STATELESS card's pending state. It cannot resolve a blocking wait.

The blocking half mirrors the tool-approval round-trip in
:meth:`kiro_crew.dashboard.state.DashboardState.request_approval` — the
difference is that the resolution value is the user's answer map rather than an
allow/deny boolean, and the card is addressed to a single slot.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from typing import Any

from aiohttp import web

from kiro_crew.agent_sdk import fits_tool_result
from kiro_crew.dashboard.app_token_refusal import app_token_refusal
from kiro_crew.dashboard.body_numbers import body_int
from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request
from kiro_crew.dashboard.slot_ownership import own_session_key
from kiro_crew.dashboard.state import DashboardState, _displaying_slot
from kiro_crew.member_memory_auth import session_key_is_attested
from kiro_crew.sel import sel
from kiro_crew.session_directive import MAX_TOOL_RESULT_CHARS
from kiro_crew.validation import (
    _ASK_MAX_ANSWER_LEN,
    _ASK_MAX_QUESTION_LEN,
    _ASK_MAX_QUESTIONS,
    ASK_WAIT_SLICE_SECS,
    ValidationError,
    format_ask_answers,
    validate_ask_brief,
    validate_ask_user_question,
)

logger = logging.getLogger(__name__)
_ASK_ID_RE = re.compile(r"[0-9a-f]{32}")
#: Reasons a composer send may give when it retires a blocking card unanswered.
_ASK_SEND_REASONS = frozenset({"composer", "queued"})


def _slot_key_from_session(state: Any, session_key: str) -> str:
    """The slot key of the open tab showing *session_key*, or ``""`` if none.

    The question card is addressed by slot key — what the frontend compares
    against ``activeSlot`` — while MCP callers hold a session key. The tab is
    looked up (``_displaying_slot``), never derived from the key: a channel-born
    conversation runs under its own channel key while its tab is open, so
    ``slack:<ts>`` must resolve to the ``slack_<ts>`` the frontend matches, and a
    Task Runner result chat (``task-review-<token>``) and a workflow result tab
    (``workflow-<run>``) are named apart from the key their turns run on.
    """
    slot = _displaying_slot(state, session_key)
    return slot.key if slot is not None else ""


def _runs_on_its_own_session(state: Any, slot_key: str, session_key: str) -> bool:
    """Whether *session_key* is the session the gateway minted for the tab *slot_key*.

    True for a Task Runner result chat, the one tab whose own session is not a
    ``dashboard:`` key (``slot_ownership.own_session_key``). False for a tab linked
    to a conversation that began elsewhere, a channel's thread or a cron job.
    """
    slot = (getattr(state, "_slots", None) or {}).get(slot_key) if slot_key else None
    return slot is not None and own_session_key(slot) == session_key


def _deny_app_token(request: web.Request, operation: str) -> web.Response | None:
    """Refuse app tokens on these MCP-only endpoints. Returns 403 or None.

    The middleware's ``_enforce_app_scope`` only checks that the *route* is in
    the calling app's manifest ``permissions.api`` allowlist — it does not check
    slot ownership. Without this gate, an app that lists ``/api/ask-question``
    in its manifest would pass scope enforcement and could then target ANY
    slot, including the owner's: broadcast a crafted question card and read the
    user's typed answer straight out of its own blocked HTTP response. That is
    cross-slot phishing plus answer exfiltration, so these endpoints are
    owner-only rather than ownership-scoped.

    Denying app tokens outright also removes the need to bind each pending
    ``ask_id`` to an originating app: with only dashboard-user tokens accepted,
    the parties that can answer are the owner and the Shared Crew collaborators
    the card is addressed to (``_deny_non_collaborator``).

    Callers are the dashboard UI answering or dismissing a card, so no
    legitimate caller is an app.
    """
    app_name = request.get("app", "")
    if not app_name:
        return None
    try:
        sel().log_api_access(
            caller=app_name,
            operation=operation,
            outcome="denied",
            source="app_isolation",
            resources="/api/ask-question",
            error="app tokens are not permitted on agent-question endpoints",
        )
    except Exception:
        logger.warning("SEL audit failed for app-token denial", exc_info=True)
    return app_token_refusal(
        "use the owner-wide /api/ask-question routes",
        "Question cards are answered in the dashboard. An app reads and answers the "
        "cards of a session it owns through the /api/chat/slots/{slot}/question routes, "
        "which need permissions.sessionApproval and a permissions.api entry that covers "
        "them.",
    )


def _deny_non_owner(request: web.Request, operation: str) -> web.Response | None:
    """Require the dashboard owner on these endpoints. Returns 403 or None.

    Denying app tokens is not sufficient. A dashboard session token is also
    minted for every *allowed Slack user* (``!dashboard``), and that token has
    an empty app identity, so it clears ``_deny_app_token`` while belonging to
    someone who is not the owner. Such a caller could address a card at any
    slot — phishing the owner with crafted options and then reading the typed
    answer out of its own blocked response — or resolve a card the owner is
    still looking at, feeding the agent an answer the owner never gave.

    ``is_owner_dashboard_request`` is reused rather than re-derived so there is
    one definition of "owner" in the dashboard: an exact match against the
    configured ``owner_id``, or a signed local bootstrap subject when no owner
    is configured. That matches the identity the ``ask_question`` MCP tool
    itself carries, since its token is minted as ``owner_id or "local-app"``.
    """
    from kiro_crew.dashboard.handlers._shared import _owner_denial_response

    if is_owner_dashboard_request(request):
        return None
    # Domain-specific audit kept here rather than delegated to
    # ``require_owner_dashboard_request``: this record carries the endpoint as
    # ``resources`` plus an ``error`` reason, which the shared helper's generic
    # ``non_owner_block`` record does not. Only the denial TAIL (stale-session
    # relabel + 403) is shared -- see ``_owner_denial_response``.
    try:
        sel().log_api_access(
            caller=str(request.get("user") or "anonymous"),
            operation=operation,
            outcome="denied",
            source="dashboard",
            resources="/api/ask-question",
            error="agent-question endpoints are owner-only",
        )
    except Exception:
        logger.warning("SEL audit failed for non-owner denial", exc_info=True)
    # Deny decision made above; only the response label changes for a signed
    # pre-owner bootstrap subject (see stale_owner_session_response).
    return _owner_denial_response(request, "forbidden", "owner_only")


#: The refusal a Crew Mode worker's ``ask_question`` gets: its conductor answers it.
CREW_WORKER_ASK_CODE = "crew_worker_asks_conductor"
CREW_WORKER_ASK_ERROR = (
    "You are a conductor mode worker, so you do not ask the person directly: your "
    "conductor answers your questions. Call work_report with status 'question' "
    "(reason 'needs_human' when only the person can decide) and say what you need "
    "in the summary. Your conductor answers, or asks the person in its own chat, "
    "and its answer reaches you as a user message. Then stop and wait for it."
)

#: The same instruction when the worker's conductor tab is closed. The worker
#: still reports to it (owner decision: a worker never puts a question in front of
#: the person), and learns why no answer comes yet: the question waits on the
#: ledger, and the worker's own pane tells the person to reopen the conductor.
CREW_WORKER_ASK_CLOSED_ERROR = (
    "You are a conductor mode worker, so you do not ask the person directly. Your "
    "conductor's tab is closed right now. Call work_report with status 'question' "
    "(reason 'needs_human' when only the person can decide) and say what you need "
    "in the summary; your conductor reads it when the person reopens it, and its "
    "answer reaches you as a user message. Then stop and wait for it."
)


def _crew_worker_refusal(state: Any, slot_key: str, session_key: str) -> web.Response | None:
    """A 409 for a Crew Mode worker's question card, else ``None``. No I/O.

    A worker never puts a live question card in front of the person: its question
    goes to its conductor as a ledger ``question`` report (which wakes the
    conductor), and the conductor alone asks the person. A root and a plain chat
    still ask. Fails open on a fault: a broken stamp read must not silence a
    plain chat's question. Inert (``None`` for every session) until
    ``crew_mode.APPROVAL_ROUTING_LIVE`` is on, which the Crew panel part turns on.
    """
    try:
        from kiro_crew import crew_mode
        from kiro_crew.dashboard.session_control_parts.crew_filing import _frame_parents

        if not crew_mode.APPROVAL_ROUTING_LIVE:
            return None
        # The lineage the slot frame reads: the session tree's edges (an adoption
        # moves a worker, a release lets it go) over the birth stamps, so a released
        # or adopted session is judged the way the sidebar shows it.
        crew_root, _is_root = crew_mode.live_stamps(
            state._slots, _frame_parents(state), settled=crew_mode.lineage_is_settled()
        ).get(slot_key, ("", False))
    except Exception:
        logger.debug("ask_question: could not tell whether %s is a worker", slot_key, exc_info=True)
        return None
    if not crew_root:
        return None
    try:
        sel().log_tool_invocation(
            session_key=session_key,
            source="dashboard",
            tool_name="ask_question",
            outcome="denied",
            request_id=CREW_WORKER_ASK_CODE,
        )
    except Exception:
        logger.warning("SEL audit failed for a worker's ask_question", exc_info=True)
    live_root = crew_root in getattr(state, "_slots", {})
    return web.json_response(
        {
            "error": CREW_WORKER_ASK_ERROR if live_root else CREW_WORKER_ASK_CLOSED_ERROR,
            "code": "crew_worker_asks_conductor",
            "conductor_open": live_root,
        },
        status=409,
    )


def _deny_non_collaborator(request: web.Request, operation: str) -> web.Response | None:
    """Require the owner or a Shared Crew collaborator. Returns 403 or None.

    Reading, answering and dismissing a question card is a collaboration right:
    every collaborator sees the card and the first valid answer wins through the
    shared decision registry. ``collaborators.is_collaborator_request`` admits the
    owner (``is_owner_dashboard_request``) and a dashboard session whose verified
    actor a membership boundary admitted (an allowlisted tailnet login behind
    serve, or an enterprise assertion). Every caller the owner gate refuses for
    another reason, a Slack-allowlist dashboard token among them, is refused here
    exactly as before.
    """
    from kiro_crew.shared_crew.collaborators import is_collaborator_request

    if is_collaborator_request(request):
        return None
    return _deny_non_owner(request, operation)


async def api_ask_question(request: web.Request) -> web.Response:
    """POST /api/ask-question — show a question card and block for the answer.

    Body: ``{session_key, questions: [...], timeout_secs?}``

    Responds ``{"status": "answered", "answers": {...}}`` once the user submits,
    or ``{"status": "timeout"}`` when the window elapses / the card is dismissed.
    """
    state: DashboardState = request.app["state"]
    deny = _deny_app_token(request, "ask_question")
    if deny is not None:
        return deny
    deny = _deny_non_owner(request, "ask_question")
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        # Valid JSON is not necessarily an object: `[]`, `null` and bare scalars
        # all parse, then blow up on `.get()` as a 500 instead of a 400.
        return web.json_response(
            {"error": "body must be a JSON object", "code": "invalid_body"}, status=400
        )

    session_key = str(body.get("session_key") or "")
    if not session_key:
        return web.json_response(
            {"error": "session_key is required", "code": "missing_session_key"},
            status=400,
        )
    slot_key = _slot_key_from_session(state, session_key)
    # Refuse to address a slot that does not exist: otherwise the caller blocks
    # for the full window on a card no client will ever render. An empty slot key
    # is the same dead end — the conversation has no open tab to render into.
    if not slot_key or slot_key not in state._slots:
        return web.json_response(
            {
                "error": f"unknown slot for {session_key!r} — no dashboard session to ask",
                "code": "slot_not_found",
            },
            status=404,
        )

    refused = _crew_worker_refusal(state, slot_key, session_key)
    if refused is not None:
        return refused

    try:
        questions = validate_ask_user_question(body)
    except ValidationError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_questions"}, status=400)
    brief = validate_ask_brief(body)

    try:
        timeout_secs = body_int(body.get("timeout_secs") or state._QUESTION_TIMEOUT_DEFAULT)
    except (TypeError, ValueError):
        return web.json_response(
            {"error": "timeout_secs must be an integer", "code": "invalid_field_type"},
            status=400,
        )

    ask_id = uuid.uuid4().hex
    try:
        sel().log_tool_invocation(
            session_key=session_key,
            source="dashboard",
            tool_name="ask_question",
            outcome="invoked",
            request_id=ask_id,
        )
    except Exception:
        logger.warning("SEL audit failed for ask_question", exc_info=True)

    try:
        answers = await state.request_question(
            ask_id=ask_id,
            slot_key=slot_key,
            questions=questions,
            timeout=timeout_secs,
            **({"brief": brief} if brief else {}),
        )
    except ValueError as exc:
        # Raised when redaction collapses two questions into the same key, which
        # is only detectable after the redaction pass — so it surfaces here as a
        # 400 rather than from validate_ask_user_question.
        return web.json_response({"error": str(exc), "code": "duplicate_question_key"}, status=400)
    if answers is None:
        return web.json_response({"status": "timeout", "ask_id": ask_id})
    _answer_reaches_turn(state, session_key)
    return web.json_response({"status": "answered", "ask_id": ask_id, "answers": answers})


def _answer_reaches_turn(state: Any, session_key: str) -> None:
    """Someone answered the turn's question card: those words now reach the turn.

    The answer goes back to the model as tool output, so a linked turn a shared
    Slack user opened now carries someone else's words too, and its approval cards
    go back to the owner alone (``slack.turn_requester``).
    """
    from kiro_crew.slack.turn_requester import forget_turn_requester

    slot = (getattr(state, "_slots", None) or {}).get(_slot_key_from_session(state, session_key))
    if slot is not None:
        forget_turn_requester(slot)


def pending_question_cards(state: DashboardState, slot_key: str | None = None) -> list[dict]:
    """Every question card still awaiting an answer, or only *slot_key*'s.

    The one listing behind ``GET /api/ask-question/pending`` (every slot, owner
    only) and ``GET /api/chat/slots/{slot}/question`` (one slot, for its owner
    app), so both describe a card the same way.
    """
    out: list[dict] = [
        {
            "ask_id": ask_id,
            "slot": p.get("slot", ""),
            "questions": p.get("questions", []),
            # The card's brief rides with it, as on its ``question_card`` frame.
            **({"brief": p["brief"]} if p.get("brief") else {}),
            "ts": p.get("ts", 0),
        }
        for ask_id, p in state._pending_questions.items()
        if slot_key is None or p.get("slot", "") == slot_key
    ]
    for key, slot in list((getattr(state, "_slots", None) or {}).items()):
        if slot_key is not None and key != slot_key:
            continue
        for card_id, rec in list((getattr(slot, "_question_pending", None) or {}).items()):
            # Blocking entries are already listed above, from the authoritative
            # wait registry; a record with no stored questions has nothing to
            # render, so it is a status-only marker and is skipped rather than
            # emitted as an empty card.
            if rec.get("blocking") or not rec.get("questions"):
                continue
            out.append(
                {
                    "card_id": card_id,
                    "slot": key,
                    "questions": rec.get("questions", []),
                    # Rides with the card so a reload routes the answer the way
                    # the live frame did (steer for a native mid-turn card).
                    "native": bool(rec.get("native")),
                    "ts": rec.get("ts", 0),
                }
            )
    return out


async def api_ask_question_pending(request: web.Request) -> web.Response:
    """GET /api/ask-question/pending — question cards still awaiting an answer.

    ``question_card`` is a one-shot broadcast, so a client that reloads or
    reconnects after it fired has no card on screen while the agent is still
    waiting — the question is invisible. This is the rehydration source,
    mirroring ``GET /api/approvals`` for tool approvals (the frontend re-syncs
    both on websocket open).

    Both kinds are listed, distinguished by which identity they carry:

    * a BLOCKING ask carries ``ask_id`` — its payload lives in
      ``_pending_questions`` for as long as the parked wait does;
    * a STATELESS card carries ``card_id`` — its redacted payload is kept on the
      slot's needs-input record. Without it a reloaded tab would show the
      session's "needs your answer" status with no card to answer, and no way to
      dismiss it (the client no longer knows the ``card_id``) — a stuck state
      that only sending a message could clear.

    Open to the owner and every collaborator (``_deny_non_collaborator``): the
    payload is the question text addressed to whoever shares the session.
    """
    state: DashboardState = request.app["state"]
    deny = _deny_app_token(request, "ask_question_pending")
    if deny is not None:
        return deny
    deny = _deny_non_collaborator(request, "ask_question_pending")
    if deny is not None:
        return deny
    out = pending_question_cards(state)
    return web.json_response(
        {
            "pending": out,
            "resolved": state.recent_question_resolutions(),
        }
    )


async def api_ask_question_dismiss(request: web.Request) -> web.Response:
    """POST /api/ask-question/dismiss — retire a stateless card's status.

    Body: ``{slot, card_id}`` — the slot key and the card identity the
    ``question_card`` payload carries. Deliberately not a session key: a
    channel-born conversation's session key and its slot key differ, and the
    client holds only the slot. ``card_id`` is required because a dismissal is a
    round-trip: the card can be replaced by a newer ask before the request lands,
    and a slot-only clear would retire the NEW card's status, leaving it
    unanswered with nothing to say so.

    A stateless card (no ``ask_id``) blocks nothing, so dismissing it was purely
    a client-side removal — and the slot's ``needs_input`` status, which the
    sidebar and the sessions board read, would go on claiming the agent is
    waiting on an answer until the next message landed. This is the dismiss half
    of that record; the answer half retires through the ordinary user message the
    card's submit sends.

    Open to the owner and every collaborator (``_deny_non_collaborator``): any of
    them may retire a card they all see.
    """
    state: DashboardState = request.app["state"]
    deny = _deny_app_token(request, "ask_question_dismiss")
    if deny is not None:
        return deny
    deny = _deny_non_collaborator(request, "ask_question_dismiss")
    if deny is not None:
        return deny
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": "invalid_body"}, status=400
        )
    slot_key = str(body.get("slot") or "")
    if not slot_key:
        return web.json_response({"error": "slot is required", "code": "missing_slot"}, status=400)
    card_id = str(body.get("card_id") or "")
    if not card_id:
        return web.json_response(
            {"error": "card_id is required", "code": "missing_card_id"}, status=400
        )
    # Only the stateless record is dismissible here. A blocking ask owns its own
    # lifecycle through the answer endpoint, and clearing its status from this
    # route would report a session as unblocked while its tool call is still
    # parked on the wait. A stale card_id, an unknown slot and an already-retired
    # record all land here too: from this route's point of view they are one
    # answer — there is nothing of yours left to dismiss.
    if not state.clear_question_pending(slot_key, blocking=False, card_id=card_id):
        return web.json_response(
            {
                "error": "no pending question card for that slot and card_id",
                "code": "question_card_not_found",
            },
            status=404,
        )
    return web.json_response({"ok": True})


def _is_step_card(pending: Any, answers: dict[str, str]) -> bool:
    """Whether *answers* answer a browser step's card (``browser_card_ask``), by its question.

    That card shows a whole script, so its question is longer than an agent's may be. The
    ``browser`` tool reads the choice alone, so none of it reaches a tool result.
    """
    from kiro_crew.dashboard.crew_api_question_index import _approves_a_step

    questions = (pending.get("questions") if isinstance(pending, dict) else None) or []
    return _approves_a_step(questions) and set(answers) == {q.get("question") for q in questions}


def _parse_answer_body(
    body: dict,
    pending: Any = None,
) -> "tuple[dict[str, str] | None, str | None] | web.Response":
    """The ``(answers, reason)`` an answer body asks for, or the 400 refusing it.

    Shared by ``POST /api/ask-question/{ask_id}/answer`` and the app-facing
    ``POST /api/chat/slots/{slot}/question/answer`` so both bound and coerce an
    answer the same way. *pending* is the card it is for (:func:`_is_step_card`).
    """
    reason: str | None = None
    if body.get("dismissed"):
        answers: dict[str, str] | None = None
        # A composer send that retires a waiting card (resolveAskAfterSend) says
        # whether its message follows now ("composer") or pops at turn end
        # ("queued"), so the agent neither reads the question as declined nor
        # waits for a message that has not arrived yet.
        raw_reason = body.get("reason")
        reason = (
            raw_reason
            if isinstance(raw_reason, str) and raw_reason in _ASK_SEND_REASONS
            else "dismissed"
        )
    else:
        raw = body.get("answers")
        if not isinstance(raw, dict) or not raw:
            return web.json_response(
                {"error": "answers must be a non-empty object", "code": "invalid_answers"},
                status=400,
            )
        if len(raw) > _ASK_MAX_QUESTIONS:
            return web.json_response(
                {
                    "error": f"at most {_ASK_MAX_QUESTIONS} answers",
                    "code": "too_many_answers",
                },
                status=400,
            )
        # Keys and values are echoed back to the agent as tool output, so they
        # are coerced to str (a nested object cannot smuggle structure into the
        # transcript) and bounded.
        #
        # REJECT rather than truncate. Silently slicing resolves the wait and
        # clears the card, so the agent proceeds on input the user cannot see was
        # cut and has no way to resend — the answer is simply wrong. A 400 leaves
        # the card up (the frontend only clears on success or a 404), so the user
        # can shorten and retry.
        answers = {str(k): str(v) for k, v in raw.items()}
        step_card = _is_step_card(pending, answers)
        for k, v in answers.items():
            if len(k) > _ASK_MAX_QUESTION_LEN and not step_card:
                return web.json_response(
                    {
                        "error": f"question key exceeds {_ASK_MAX_QUESTION_LEN} characters",
                        "code": "question_key_too_long",
                    },
                    status=400,
                )
            if len(v) > _ASK_MAX_ANSWER_LEN:
                return web.json_response(
                    {
                        "error": (
                            f"answer exceeds {_ASK_MAX_ANSWER_LEN} characters "
                            "— shorten it and submit again"
                        ),
                        "code": "answer_too_long",
                    },
                    status=400,
                )
        if not step_card and not fits_tool_result(
            format_ask_answers(answers.items()), MAX_TOOL_RESULT_CHARS
        ):
            # The tool row keeps only MAX_TOOL_RESULT_CHARS after redaction, so a bigger set would land cut.
            return web.json_response(
                {
                    "error": (
                        f"answers together exceed {MAX_TOOL_RESULT_CHARS} characters "
                        "— shorten them and submit again"
                    ),
                    "code": "answers_too_long",
                },
                status=400,
            )

    return answers, reason


def _resolve_or_not_found(
    state: DashboardState,
    ask_id: str,
    answers: dict[str, str] | None,
    reason: str | None,
    *,
    request: web.Request | None = None,
    body: dict | None = None,
) -> web.Response:
    """Resolve *ask_id* and answer ``{"ok": true}``, or the 404 for a gone ask.

    With *request* (the browser answer route), the verified responder and the
    body's ``response_id`` ride into the resolution through the shared decision
    registry, so two collaborators answering at once settle it once.
    """
    responder = None
    response_id = ""
    if request is not None:
        from kiro_crew.shared_crew import decisions as shared_decisions

        response_id, response_id_ok = shared_decisions.read_response_id(body or {})
        if not response_id_ok:
            return web.json_response(
                {"error": "invalid response_id", "code": "invalid_response_id"}, status=400
            )
        responder = shared_decisions.request_principal(request)
    if not state.resolve_question(
        ask_id, answers, reason=reason, responder=responder, response_id=response_id
    ):
        if request is not None:
            # A different answer that lost the race is audited as the conflict.
            late = shared_decisions.decisions_for(state)
            decision_id = shared_decisions.question_decision_id(ask_id)
            settled = shared_decisions.lost_race_reply(
                (
                    late.classify_late(
                        decision_id, response_id, shared_decisions.request_principal(request)
                    )
                    if response_id
                    else late.classify(decision_id, response_id)
                ),
                response_id,
            )
            if settled is not None:
                return shared_decisions.respond(settled)
        recorded_reason = state.recent_question_resolutions().get(ask_id)
        if recorded_reason:
            return web.json_response(
                {
                    "error": "no pending question with that id (already answered or expired)",
                    "code": "question_not_found",
                    "reason": recorded_reason,
                },
                status=404,
            )
        return web.json_response(
            {
                "error": "no pending question with that id (already answered or expired)",
                "code": "question_not_found",
            },
            status=404,
        )
    return web.json_response({"ok": True})


async def api_ask_question_answer(request: web.Request) -> web.Response:
    """POST /api/ask-question/{ask_id}/answer — resolve a pending question.

    Body: ``{answers: {question: answer}}``, or ``{"dismissed": true}`` to
    unblock the caller with no answer.
    """
    state: DashboardState = request.app["state"]
    deny = _deny_app_token(request, "ask_question_answer")
    if deny is not None:
        return deny
    deny = _deny_non_collaborator(request, "ask_question_answer")
    if deny is not None:
        return deny
    ask_id = request.match_info["ask_id"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": "invalid_body"}, status=400
        )
    parsed = _parse_answer_body(body, state._pending_questions.get(ask_id))
    if isinstance(parsed, web.Response):
        return parsed
    answers, reason = parsed
    return _resolve_or_not_found(state, ask_id, answers, reason, request=request, body=body)


# ── Agent asks: the blocking MCP ``ask_question`` ─────────────────────────────
#
# ``POST /api/agent-ask/open``, ``/api/agent-ask/{ask_id}/wait`` and
# ``/api/agent-ask/{ask_id}/withdraw`` are MACHINE endpoints: their only caller
# is the ``ask_question`` tool in an MCP subprocess, so they are STRICT internal
# paths (X-Internal-Secret, no cookie fall-through; see server.py). They sit under
# their own prefix because the strict list is prefix-matched and the browser
# half of ``/api/ask-question`` must stay reachable by the dashboard.
#
# Identity is the attested session key, never a body field: the card goes to
# the slot of the session that is making the call, and a wait or withdraw for an
# ask another session opened is refused as not found. A sub-agent resolves its
# own key and has no dashboard slot, so it can never address its parent's tab.


def _claimed_session(request: web.Request) -> str:
    """The session key the caller names, before :func:`_attested_session` vouches for it."""
    return request.headers.get("X-Session-Key", "").strip()


async def _attested_session(request: web.Request) -> str | None:
    """The caller's session key when this transport can vouch for it, else None."""
    if request.get("internal_auth") is not True:
        return None
    session_key = _claimed_session(request)
    if not session_key:
        return None
    # Attestation reads key files, so it runs off the event loop.
    if not await asyncio.to_thread(session_key_is_attested, request, session_key):
        return None
    return session_key


def _denied(
    request: web.Request,
    operation: str,
    message: str,
    response: web.Response,
    *,
    session_key: str | None = None,
) -> web.Response:
    """Audit and return an agent-ask authorization or ownership denial."""
    try:
        sel().log_api_access(
            caller=session_key or str(request.get("user") or "anonymous"),
            operation=operation,
            outcome="denied",
            source="agent_ask",
            resources="/api/agent-ask",
            error=message,
        )
    except Exception:
        logger.warning("SEL audit failed for agent-ask denial", exc_info=True)
    return response


def _unattested(request: web.Request, operation: str) -> web.Response:
    """Refuse a caller whose session the transport cannot vouch for."""
    message = "caller session is not attested"
    return _denied(
        request,
        operation,
        message,
        web.json_response({"error": message, "code": "session_unattested"}, status=403),
    )


async def api_agent_ask_open(request: web.Request) -> web.Response:
    """POST /api/agent-ask/open — show a blocking card on the caller's own slot.

    Body: ``{questions: [...], ask_id?}``. Responds ``{ask_id, clients}``. A
    caller-chosen ``ask_id`` makes a retried open idempotent for its owner.
    ``clients: 0`` means no dashboard is attached; nothing stays open and the
    tool reports that no card could be shown. So does a question from a Bot's job
    wake, even when the wake was stopped and a typed turn opened while it waited.
    """
    from kiro_crew.dashboard.handlers.browser_card_ask import arrived_asking_nobody, note_arrival

    state: DashboardState = request.app["state"]
    # Before any await: the key is the one attestation reads, and the mark only refuses.
    note_arrival(state, _claimed_session(request), request)
    session_key = await _attested_session(request)
    if session_key is None:
        return _unattested(request, "agent_ask_open")
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "body must be a JSON object", "code": "invalid_body"}, status=400
        )
    slot_key = _slot_key_from_session(state, session_key)
    # A surfaced channel session answers to its channel, so the owner's card must not feed it.
    # A Task Runner result chat is the owner's own tab, on a session minted for it.
    if not (
        session_key.startswith("dashboard:")
        or _runs_on_its_own_session(state, slot_key, session_key)
    ):
        message = "only dashboard sessions can ask the owner"
        return _denied(
            request,
            "agent_ask_open",
            message,
            web.json_response({"error": message, "code": "not_dashboard_session"}, status=403),
            session_key=session_key,
        )
    if not slot_key or slot_key not in state._slots:
        return web.json_response(
            {"error": "no dashboard tab for this session", "code": "slot_not_found"},
            status=404,
        )
    refused = _crew_worker_refusal(state, slot_key, session_key)
    if refused is not None:
        return refused
    try:
        questions = validate_ask_user_question(body)
    except ValidationError as exc:
        return web.json_response({"error": str(exc), "code": "invalid_questions"}, status=400)
    requested = body.get("ask_id")
    if requested is None:
        ask_id = uuid.uuid4().hex
    elif isinstance(requested, str) and _ASK_ID_RE.fullmatch(requested):
        ask_id = requested
    else:
        return web.json_response(
            {"error": "ask_id must be 32 hex chars", "code": "invalid_ask_id"}, status=400
        )
    existing = state._agent_asks.get(ask_id)
    if existing is not None:
        # The ask is still registered, as when its owner retries an open whose reply was lost.
        # If its card has ended since, the outcome is kept for the tool's wait to collect.
        if existing["session_key"] != session_key:
            message = "ask_id in use"
            return _denied(
                request,
                "agent_ask_open",
                message,
                web.json_response({"error": message, "code": "ask_id_conflict"}, status=409),
                session_key=session_key,
            )
        return web.json_response({"ask_id": ask_id, "clients": 1})
    brief: dict[str, str] | None = None
    try:
        if arrived_asking_nobody(request):
            clients: int | None = 0
        else:
            brief = validate_ask_brief(body)
            # A card with no brief is opened exactly as it always was.
            clients = await state.open_agent_ask(
                ask_id, slot_key, session_key, questions, **({"brief": brief} if brief else {})
            )
    except ValueError as exc:
        return web.json_response({"error": str(exc), "code": "duplicate_question_key"}, status=400)
    try:
        if clients is None:
            outcome = "capacity"
        elif clients:
            outcome = "blocking"
        else:
            outcome = "no_client"
        sel().log_tool_invocation(
            session_key=session_key,
            source="mcp",
            tool_name="ask_question",
            outcome=outcome,
            request_id=ask_id,
        )
    except Exception:
        logger.warning("SEL audit failed for ask_question", exc_info=True)
    if clients is None:
        return web.json_response(
            {
                "error": "too many agent questions are already waiting",
                "code": "agent_ask_capacity",
            },
            status=429,
        )
    if clients:
        # The open card, as a note a chat app can carry (behind the
        # bridge_approvals preview); scheduled, never awaited.
        from kiro_crew.notifications.bridge_question_note import schedule_pending_question

        opened = state._agent_asks.get(ask_id) or {}
        slot = state._slots.get(slot_key)
        schedule_pending_question(
            state,
            ask_id=ask_id,
            slot_key=slot_key,
            session_key=session_key,
            questions=opened.get("questions") or questions,
            session_title=str(getattr(slot, "display_title", "") or ""),
            # The card's own copy, redacted whole when the card was stored, before the
            # note cuts it: a cut first could leave a credential too short to match.
            brief=(getattr(state, "_pending_questions", {}).get(ask_id) or {}).get("brief") or None,
            ttl_s=float(state._AGENT_ASK_WINDOW_DEFAULT),
        )
    return web.json_response({"ask_id": ask_id if clients else "", "clients": clients})


async def api_agent_ask_wait(request: web.Request) -> web.Response:
    """POST /api/agent-ask/{ask_id}/wait — wait one fixed slice for the answer.

    No body. Responds ``{status: "pending"}`` or the final outcome
    ``{status, questions, answers}``; 404 once dropped or for another session.
    """
    state: DashboardState = request.app["state"]
    session_key = await _attested_session(request)
    if session_key is None:
        return _unattested(request, "agent_ask_wait")
    ask_id = request.match_info["ask_id"]
    ask = state._agent_asks.get(ask_id)
    outcome = await state.wait_agent_ask(ask_id, session_key, ASK_WAIT_SLICE_SECS)
    if outcome is None:
        if ask is not None and ask["session_key"] != session_key:
            message = "no such ask for this session"
            return _denied(
                request,
                "agent_ask_wait",
                message,
                web.json_response({"error": message, "code": "question_not_found"}, status=404),
                session_key=session_key,
            )
        return web.json_response(
            {"error": "no such ask for this session", "code": "question_not_found"},
            status=404,
        )
    if isinstance(outcome, dict) and outcome.get("status") == "answered":
        _answer_reaches_turn(state, session_key)
    return web.json_response(outcome)


async def api_agent_ask_withdraw(request: web.Request) -> web.Response:
    """POST /api/agent-ask/{ask_id}/withdraw — the tool call was cancelled."""
    state: DashboardState = request.app["state"]
    session_key = await _attested_session(request)
    if session_key is None:
        return _unattested(request, "agent_ask_withdraw")
    ask_id = request.match_info["ask_id"]
    ask = state._agent_asks.get(ask_id)
    if not state.withdraw_agent_ask(ask_id, session_key):
        if ask is not None and ask["session_key"] != session_key:
            message = "no such ask for this session"
            return _denied(
                request,
                "agent_ask_withdraw",
                message,
                web.json_response({"error": message, "code": "question_not_found"}, status=404),
                session_key=session_key,
            )
        return web.json_response(
            {"error": "no such ask for this session", "code": "question_not_found"},
            status=404,
        )
    return web.json_response({"ok": True})
