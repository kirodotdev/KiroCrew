"""A dashboard card's reply, sent as a turn into the crewmate's own thread.

A crewmate's Dashboard tab runs agent-written HTML in a sandboxed frame. The frame
posts ``{type: 'kirocrew-dashboard:send', text}`` to the host, the host calls
``POST /api/chat`` with ``origin: "dashboard_card"``, and :func:`card_send_refusal`
decides here whether that call may go through. A refusal is not an error for the
reader: the host falls back to putting the text in the chat box, which is what the
older ``act`` message always did.

What the server enforces, because the frame cannot be trusted to:

* the caller is the owner's own dashboard (never an app token or a bare internal key);
* the target is an EXISTING crewmate DM thread whose binding matches. The page names
  no target; the host names its own tab's thread, and the server re-checks it;
* the crewmate's ``dashboard_card_send`` setting is on;
* the text obeys the same rules the host applied (trimmed, at most
  :data:`CARD_MAX_CHARS`, no control characters except a newline);
* the thread is idle, with nothing queued, no sub-agent hold, and NO open decision.
  An open tool approval, permission prompt or question card is refused outright. A
  user row retires a question card and a turn start sweeps unresolved permissions,
  so a card turn that got through would count as an answer to something the person
  never saw. Approvals themselves resolve only through their own id-keyed routes,
  which a chat turn cannot reach, so refusing here is what keeps the two apart;
* at most one send per :data:`CARD_MIN_INTERVAL_SECS` per thread.

A decision card's answer (``decision_cards_gate.answer_send_refusal``) takes every
check but the last two: on a thread that is not idle it is steered into the running
turn or queued for the next one, as the owner's composer send is
(``decision_cards_busy``), never as an answer to an open decision. Only that answer
gets this; a Dashboard page's send is refused on a busy thread as above.

The turn that does run carries :data:`CARD_TURN_PREFIX` in its text, so the person
sees it in the transcript and the agent reads it, and it is NOT given a person's
authority over session directives. A first word of ``/new`` or ``/clear`` is not a
command either, because the prefix is the first word.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import TYPE_CHECKING, Any

import yarl
from aiohttp import web

from kiro_crew import remote_turn
from kiro_crew.dashboard import crew_api_app_turn, remote_woken
from kiro_crew.dashboard.prompt_above import PROMPT_ABOVE_SCAN_ROWS, newest_durable_prompt_before

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import _ChatSlot
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: The ``origin`` a ``POST /api/chat`` body names to claim card origin. Any other
#: value is treated as no claim at all.
CARD_ORIGIN = "dashboard_card"

#: Row-meta key marking a user row as card-sent. Reserved: a caller's own ``meta``
#: cannot write it (see ``RESERVED_ROW_META_KEYS``).
CARD_ORIGIN_META_KEY = "cardOrigin"

#: First words of the text the agent receives and the transcript shows.
CARD_TURN_PREFIX = "[Dashboard card] "

#: Same bound as the host's ``actText`` (``ACT_MAX_CHARS`` in the frame component).
CARD_MAX_CHARS = 600

#: One send per thread per this many seconds.
CARD_MIN_INTERVAL_SECS = 3.0


def _has_control(text: str) -> bool:
    """Whether *text* holds a control character other than a newline (C0 or DEL)."""
    return any((ord(ch) < 0x20 and ch != "\n") or ord(ch) == 0x7F for ch in text)


#: Most threads tracked at once; the oldest entries are dropped past it.
_MAX_TRACKED_SLOTS = 256
#: Most rows a slot remembers as an untrusted sender's (:func:`note_sender_row`).
_MAX_SENDER_ROWS = 512

_lock = threading.Lock()
_last_send: dict[str, float] = {}

#: Session key -> how many card turns are running on it right now. In-process and
#: written only by :func:`card_turn` (the exit guard of ``_run_chat``), so nothing
#: that rewrites a session's approval policy can clear it. The spawn gate reads it.
_running_card_turns: dict[str, int] = {}
#: Session key -> how many of those are an outside sender's, which hold the card mark but
#: are no page's (:func:`page_turn_running`).
_running_sender_turns: dict[str, int] = {}


class card_turn:
    """Marks *session_key* as running a card's turn for the length of a ``with`` block.

    Counted, because the ``/prompts get`` branch runs a nested turn on the same
    session inside the outer one. *outside_sender* says the words are an untrusted chat
    app sender's, whose turn holds the same mark (``session_deliver.Origin.untrusted``).
    """

    def __init__(self, session_key: str, *, outside_sender: bool = False) -> None:
        self._key = session_key
        self._counts = [_running_card_turns]
        if outside_sender:
            self._counts.append(_running_sender_turns)

    def __enter__(self) -> None:
        with _lock:
            for running in self._counts:
                running[self._key] = running.get(self._key, 0) + 1

    def __exit__(self, *_exc: object) -> None:
        with _lock:
            for running in self._counts:
                left = running.get(self._key, 0) - 1
                if left > 0:
                    running[self._key] = left
                else:
                    running.pop(self._key, None)


#: The routes through which a running turn hands work to something that is NOT that turn:
#: another session (create, fork, send, broadcast, continue, retry, revive, run-queued),
#: a workflow run, a task run, a cron job, a nudge loop, a monitor or a resource
#: subscription. Each starts a turn or an agent that reads the thread's trust, or one that
#: nobody marked as a card's. Three start none: set-note puts its text into the session's
#: next turn, and adopt and handoff change which session manages another, and so who may
#: start its turns later. Sub-agents are refused by the spawn gate itself
#: (``subagent_manager/admission/gate.py``).
#:
#: Each shape is the path's segments after ``/api/``; ``None`` stands for any one
#: non-empty segment (an id).
_DELEGATION_ROUTES: frozenset[tuple[str | None, ...]] = frozenset(
    {
        *(
            ("session-control", verb)
            for verb in (
                "create",
                "fork",
                "send",
                "broadcast",
                "continue",
                "retry",
                "revive",
                "run-queued",
                "set-note",
                "adopt",
                "handoff",
            )
        ),
        ("workflows", "run"),
        ("workflows", "run_intent"),
        ("workflows", "definitions", None, "run"),
        ("workflows", "runs", None, "promote"),
        ("workflows", "runs", None, "rerun"),
        ("crons",),
        ("crons", None),
        ("crons", None, "run"),
        ("crons", None, "enable"),
        ("crons", None, "secrets"),
        ("spawn", None, "steer"),
        ("spawn", None, "retry"),
        ("spawn", None, "continue"),
        ("autonudge",),
        ("autonudge", None),
        ("autonudge", None, "fire"),
        ("monitors",),
        ("monitors", None),
        ("monitors", None, "restart"),
        ("resource-subscriptions",),
        ("webhook-connections",),
        ("webhook-connections", "rotate"),
    }
)
_DELEGATION_METHODS = frozenset({"POST", "PUT", "PATCH"})
#: The task runner is refused as a whole prefix (plan, from-chat, execute, retry, task
#: edits and start are all ways to start or steer a run), except the routes that only
#: stop one.
_TASKRUNNER_PREFIX = "/api/taskrunner"
_TASKRUNNER_STOPS: frozenset[tuple[str | None, ...]] = frozenset(
    {
        ("taskrunner", "cancel"),
        ("taskrunner", "plan", "cancel"),
        ("taskrunner", None, "pause"),
    }
)


def _api_segments(path: str) -> tuple[str, ...] | None:
    """*path*'s segments after ``/api/``, one trailing empty segment dropped."""
    if not path.startswith("/api/"):
        return None
    # encoded=True: *path* is taken as-is (no decoding, no query/fragment split).
    segments = list(yarl.URL.build(path=path, encoded=True).parts[2:])
    if segments[-1] == "":
        segments.pop()
    return tuple(segments)


def _matches_shape(segments: tuple[str, ...], shapes: frozenset[tuple[str | None, ...]]) -> bool:
    """Whether *segments* fits one of *shapes* (``None`` = any one non-empty segment)."""
    return any(
        len(shape) == len(segments)
        and all(seg and (want is None or want == seg) for want, seg in zip(shape, segments))
        for shape in shapes
    )


#: The cron MCP tools route. Every cron tool shares it, so it is judged by the validated
#: tool name in its handler (:func:`card_turn_cron_tool_refusal`), not by its path.
_CRON_TOOLS_ROUTE = ("crons", "tools")
#: The cron tools a card turn may still call: they read or stop schedules and start
#: nothing. Any other tool, including one added later, is refused.
_CARD_TURN_CRON_TOOLS = frozenset({"cron_list", "cron_pause", "cron_remove", "cron_remove_all"})


def is_delegation_route(method: str, path: str) -> bool:
    """Whether *method* *path* is one of the routes a card turn may not delegate through."""
    if method not in _DELEGATION_METHODS:
        return False
    segments = _api_segments(path)
    if segments is None or segments == _CRON_TOOLS_ROUTE:
        return False
    if path == _TASKRUNNER_PREFIX or path.startswith(_TASKRUNNER_PREFIX + "/"):
        return not _matches_shape(segments, _TASKRUNNER_STOPS)
    return _matches_shape(segments, _DELEGATION_ROUTES)


@web.middleware
async def card_turn_delegation_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Refuse a delegation route called from inside a Dashboard card's turn.

    A tool call a card turn makes reaches the gateway as an internal request that names
    its session in ``X-Session-Key``. While that session runs a card turn
    (:class:`card_turn`), the routes in :data:`_DELEGATION_ROUTES` answer 403: what they
    start would read the thread's trust or run as a turn nobody marked as a card's.
    Every other request, and every request from a session that runs no card turn,
    passes untouched. Written to the SEL like every other card decision. A turn of the
    owner's remote credential is refused the same routes, also once it has ended, and so
    is the session of an app's grant.
    """
    if request.get("internal_auth") is True and is_delegation_route(request.method, request.path):
        caller = request.headers.get("X-Session-Key", "").strip()
        refusal = _delegation_refusal(request, caller)
        if refusal is not None:
            return refusal
    return await handler(request)


def _stays_in_the_tree(path: str) -> bool:
    """Whether what *path* starts ends with a woken Bot's credential: a session it controls,
    which ``authorize_target`` holds to its own workers, or a sub-agent."""
    return (_api_segments(path) or ("",))[0] in ("session-control", "spawn")


def _delegation_refusal(request: web.Request, session_key: str) -> web.Response | None:
    """The audited 403 when *session_key* runs a card's turn, is a remote credential's
    (:mod:`kiro_crew.remote_turn`) or belongs to an app's grant
    (:func:`crew_api_app_turn.grant_of_request`)."""
    if card_turn_seen(request, session_key):
        code, who = "card_turn_delegation_refused", "a turn started by a Dashboard card"
    elif remote_turn.is_turn(session_key):
        code, who = remote_turn.CODE, "a remote credential's turn"
    elif not _stays_in_the_tree(request.path) and remote_woken.limited(
        request.app["state"], session_key
    ):
        code, who = remote_turn.CODE, "a Bot that a remote credential woke"
    elif crew_api_app_turn.grant_of_request(request):
        code, who = "app_turn_delegation_refused", "a turn started by an app"
    else:
        return None
    refusal = _refuse(403, code, f"{who} cannot hand work to another session or job")
    _audit(request, None, refusal)
    return refusal


def card_turn_queue_refusal(
    request: web.Request, session_key: str, action: str
) -> web.Response | None:
    """The 403 for session-control queue *action* called from a card or remote turn or a
    grant's session, or ``None``.

    Listing and moving share ``POST /api/session-control/queue``, so its handler asks
    here with the action the body names. Listing passes this check; a remote turn is then
    refused by ``authorize_target``. Moving a message decides what another session runs
    next, so it is refused here, and so is any action added later.
    """
    if action == "list":
        return None
    return _delegation_refusal(request, session_key)


def card_turn_cron_tool_refusal(
    request: web.Request, session_key: str, tool_name: str
) -> web.Response | None:
    """The 403 for cron tool *tool_name* called from a card or remote turn or a grant's
    session, or ``None``.

    ``POST /api/crons/tools`` calls this with the tool name it already validated and
    the session it already verified. Reads and stops pass; a tool that schedules,
    runs or re-arms work is refused like any other delegation route.
    """
    if tool_name in _CARD_TURN_CRON_TOOLS:
        return None
    return _delegation_refusal(request, session_key)


def older_request_is_card(conv_log: ConversationLog, key: str, before: int) -> bool | None:
    """Whether the newest request among *key*'s saved rows ``[0, before)`` is a card's.

    For a window a long turn has pushed its request out of. BLOCKING. None when no request
    is found within ``PROMPT_ABOVE_SCAN_ROWS`` rows.
    """
    found = newest_durable_prompt_before(conv_log, key, before, budget=PROMPT_ABOVE_SCAN_ROWS)
    return None if found is None else (found[1].get("meta") or {}).get(CARD_ORIGIN_META_KEY) is True


def card_turn_running(session_key: str) -> bool:
    """Whether a Dashboard card's turn is running on *session_key* right now."""
    with _lock:
        return _running_card_turns.get(session_key, 0) > 0


def note_sender_row(slot: Any, row: dict[str, Any] | None) -> None:
    """Remember that an untrusted sender's words opened the turn of *row*, for a Continue or a
    Regenerate of it (:func:`is_sender_row`).

    In *slot*'s memory, by the row's ``mid``, and never on the row: its file is
    agent-editable. After a restart the row's turn is held to what a page's may do.
    """
    mid = ((row or {}).get("meta") or {}).get("mid")
    if not mid:
        return
    slot._sender_rows[mid] = None
    while len(slot._sender_rows) > _MAX_SENDER_ROWS:
        del slot._sender_rows[next(iter(slot._sender_rows))]


def is_sender_row(slot: Any, row: dict[str, Any]) -> bool:
    """Whether the card mark of *row* is an untrusted sender's, no page's."""
    return (row.get("meta") or {}).get("mid") in getattr(slot, "_sender_rows", ())


def page_turn_running(session_key: str) -> bool:
    """Whether a turn that holds the card mark and is no outside sender's runs on *session_key*.

    A Dashboard card's own, or a local app grant's. What refuses a turn that hands work on
    reads :func:`card_turn_running`; this is for what an untrusted sender's turn may do.
    """
    with _lock:
        return _running_card_turns.get(session_key, 0) > _running_sender_turns.get(session_key, 0)


#: Request key: whether the session the request names in ``X-Session-Key`` was running
#: a card turn when the request ARRIVED (:func:`card_turn_arrival_middleware`).
CARD_TURN_AT_ARRIVAL = "kirocrew_card_turn_at_arrival"


@web.middleware
async def card_turn_arrival_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Record, before anything awaits, whether the caller's session runs a card turn.

    The card mark is released the moment the turn stops, but a request that turn sent
    can still be on its way through awaits (auth reads, the spawn handler's agent
    warm-up). Every card refusal reads :func:`card_turn_seen`, so stopping a card turn
    cannot turn its in-flight request into an unmarked one. The header only ever adds
    a refusal (it names the session whose mark is read), so trusting it here, before
    auth, can refuse a caller's own request and never admit one.
    """
    caller = request.headers.get("X-Session-Key", "").strip()
    request[CARD_TURN_AT_ARRIVAL] = card_turn_running(caller)
    return await handler(request)


def card_turn_seen(request: Any, session_key: str) -> bool:
    """Whether *session_key* runs a card turn now, or did when *request* arrived from it."""
    if not session_key:
        return False
    if card_turn_running(session_key):
        return True
    try:
        arrived = request.get(CARD_TURN_AT_ARRIVAL) is True
    except Exception:
        return False
    return arrived and request.headers.get("X-Session-Key", "").strip() == session_key


def claims_card_origin(body: dict) -> bool:
    """Whether a ``POST /api/chat`` body claims card origin."""
    return body.get("origin") == CARD_ORIGIN


def valid_card_text(text: str) -> bool:
    """The host's ``actText`` rules, re-applied on the server."""
    from kiro_crew.validation import strip_hidden_unicode

    if len(text) > CARD_MAX_CHARS:  # before the sanitizer: it is quadratic on long mark runs
        return False

    # Text that is only hidden characters would run as an empty tagged turn.
    shown = strip_hidden_unicode(text).strip()
    return bool(shown) and not _has_control(text)


def card_turn_text(text: str, prefix: str = CARD_TURN_PREFIX) -> str:
    """The text a card-sent turn carries: the tag, then the page's words.

    The words come from a page, not from the person's keyboard, so they get the
    redaction any non-human origin gets (credential-shaped runs and exfiltration
    URLs), once, before the tag is added. The row is stored and served as a user
    row, which is otherwise exempt.

    Hidden characters (zero-width, BOM, bidi controls, TAG characters) are
    stripped first, so redaction sees the cleaned text and a split credential
    still matches.

    shortcut: emoji TAG flags (England, Scotland, Wales) show as a plain black
    flag, as on every other sanitized path. A future carve-out may keep only the
    exact RGI flag sequences ``gbeng``, ``gbsct`` and ``gbwls``, never a TAG
    range (TAG characters spell hidden ASCII a model reads), and it belongs in
    the shared sanitizer, not here.
    """
    from kiro_crew.dashboard.chat_handlers import queued_text_for_display
    from kiro_crew.validation import strip_hidden_unicode

    return prefix + queued_text_for_display(strip_hidden_unicode(text), user_origin=False)


def _refuse(
    status: int, code: str, error: str, *, retry_after: float | None = None
) -> web.Response:
    headers = {"Retry-After": str(max(1, int(retry_after + 0.999)))} if retry_after else None
    return web.json_response({"error": error, "code": code}, status=status, headers=headers)


def has_open_decision(state: Any, slot: "_ChatSlot") -> bool:
    """A tool approval, permission prompt, question card or parked question is open on *slot*."""
    from kiro_crew.dashboard.responsive_chat import pending_interaction

    return bool(
        pending_interaction(slot)
        or any(p.get("slot") == slot.key for p in state._pending_questions.values())
    )


def pending_decision_refusal(
    request: web.Request, state: Any, slot: "_ChatSlot", *, source: str = CARD_ORIGIN
) -> web.Response | None:
    """The refusal for a card send that finds a decision open AFTER the gate admitted it.

    ``card_send_refusal`` looked once; the handler then awaits (the member config, the
    binding), and a typed turn can start and end in a question in between. Appending the
    card's row would retire that question as if the card answered it. Written to the SEL
    like every other decision; does not claim the rate limit again.
    """
    if not has_open_decision(state, slot):
        return None
    refusal = _refuse(
        409, "card_send_pending_decision", "this thread is waiting on an approval or a question"
    )
    _audit(request, slot, refusal, source=source)
    return refusal


def busy_refusal(
    request: web.Request, slot: "_ChatSlot | None", *, source: str = CARD_ORIGIN
) -> web.Response:
    """The refusal for a card send that finds its thread busy (and its SEL record)."""
    refusal = _refuse(409, "card_send_slot_busy", "this thread is busy")
    _audit(request, slot, refusal, source=source)
    return refusal


def _thread_is_idle(state: Any, slot: "_ChatSlot") -> bool:
    """Nothing running, reserved, queued or held for sub-agents on *slot*."""
    from kiro_crew.dashboard.chat_handlers import (
        effective_session_key,
        subagents_hold_user_messages,
    )

    if slot.turn_running or slot._turn_admission_reserved or slot._queue:
        return False
    return not subagents_hold_user_messages(state, effective_session_key(slot))


def claim_send_slot(slot_key: str, *, now: float | None = None) -> float:
    """Record a send on *slot_key*; return 0.0 if it may go, else seconds to wait."""
    now = time.monotonic() if now is None else now
    with _lock:
        last = _last_send.get(slot_key)
        if last is not None and now - last < CARD_MIN_INTERVAL_SECS:
            return CARD_MIN_INTERVAL_SECS - (now - last)
        _last_send[slot_key] = now
        if len(_last_send) > _MAX_TRACKED_SLOTS:
            for key in sorted(_last_send, key=_last_send.__getitem__)[
                : len(_last_send) - _MAX_TRACKED_SLOTS
            ]:
                del _last_send[key]
    return 0.0


def _reset_rate_limit_for_tests() -> None:
    with _lock:
        _last_send.clear()


def _audit(
    request: web.Request,
    slot: "_ChatSlot | None",
    refusal: web.Response | None,
    *,
    source: str = CARD_ORIGIN,
) -> None:
    """One SEL record per card-send decision, like every other ``chat_send`` denial.

    *source* names the send's origin: a decision card's answer is logged as one, so it
    is never read as a send from a Bot's Dashboard page.
    """
    from kiro_crew.dashboard.chat_handlers import sel

    code = ""
    if refusal is not None:
        try:
            code = str(json.loads(refusal.body or b"{}").get("code", ""))  # type: ignore[arg-type]
        except (ValueError, AttributeError):
            code = "refused"
    try:
        sel().log_api_access(
            caller=request.remote or "",
            operation="chat_send",
            outcome="denied" if refusal is not None else "allowed",
            source=source,
            resources=f"slot={slot.key if slot is not None else ''}",
            error=code,
        )
    except Exception:  # an audit failure must not turn a decision into a 500
        logger.debug("card send audit failed", exc_info=True)


def caller_refusal(request: web.Request) -> web.Response | None:
    """The 403 for a caller that is not the owner's own dashboard, or ``None``."""
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

    if request.get("app", "") or not is_owner_dashboard_request(request):
        return _refuse(
            403, "card_origin_not_allowed", "only the owner's dashboard can send as a card"
        )
    return None


def card_caller_refusal(request: web.Request) -> web.Response | None:
    """The refusal for a caller that may not send as a card at all, or ``None``.

    Judges the caller alone, so ``POST /api/chat`` runs it before it names, loads or
    reads the thread the body names: a refused caller gets one answer whatever state
    that thread is in. A refusal is written to the SEL; a pass is not, because
    :func:`card_send_refusal` still decides, and records, the whole send.
    """
    refusal = caller_refusal(request)
    if refusal is not None:
        _audit(request, None, refusal)
    return refusal


async def card_send_refusal(
    request: web.Request,
    state: Any,
    slot: "_ChatSlot | None",
    message: str,
    *,
    require_opt_in: bool = True,
    source: str = CARD_ORIGIN,
    busy_ok: bool = False,
    typed: bool = False,
) -> web.Response | None:
    """The refusal for a card-origin send, or ``None`` when it may go through.

    *slot* is the thread the body names, already looked up WITHOUT creating it.
    Runs before ``get_or_create_slot``, so a refused card send leaves no trace.
    Every decision, admitted or refused, is written to the SEL.

    *require_opt_in* False skips only the crewmate's ``dashboard_card_send`` switch:
    a decision card's buttons are drawn by the host from the card's own answers,
    not by a Bot's page (``decision_cards``). Every other check still runs.

    *busy_ok* True, also a decision card's answer only, skips the three checks of the
    thread's state (an open decision, a thread that is not idle, the per-thread rate):
    a busy answer is steered or queued the way the owner's composer send is
    (``decision_cards_busy``), and a card answers once, which bounds its sends. A
    Dashboard page's send keeps all three.

    *typed* True, a reply the owner typed on a decision card: it may be anything the
    composer takes, so it only must not be blank.
    """
    refusal = await _decide(
        request, state, slot, message, require_opt_in=require_opt_in, busy_ok=busy_ok, typed=typed
    )
    _audit(request, slot, refusal, source=source)
    return refusal


async def _decide(
    request: web.Request,
    state: Any,
    slot: "_ChatSlot | None",
    message: str,
    *,
    require_opt_in: bool = True,
    busy_ok: bool = False,
    typed: bool = False,
) -> web.Response | None:
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.members import DM_SLOT_KEY_PREFIX, DM_SLOT_MODE, read_dm_binding_for_slot

    if (refused := caller_refusal(request)) is not None:
        return refused
    if slot is None or slot.mode != DM_SLOT_MODE or not slot.key.startswith(DM_SLOT_KEY_PREFIX):
        return _refuse(
            403, "card_target_invalid", "a card can only send into a crewmate's own thread"
        )
    binding = await asyncio.to_thread(read_dm_binding_for_slot, slot.key)
    if binding is None or binding.get("member", "") != slot.agent:
        return _refuse(
            403, "card_target_invalid", "a card can only send into a crewmate's own thread"
        )
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    agent = cfg.agents.get(slot.agent)
    if agent is None and not require_opt_in:
        return _refuse(
            403, "card_target_invalid", "a card can only send into a crewmate's own thread"
        )
    # Off by default: absent or non-bool reads as off, so a crewmate that never
    # opted in refuses every card send and the host falls back to the composer.
    if require_opt_in and (
        agent is None or getattr(agent, "dashboard_card_send", False) is not True
    ):
        return _refuse(403, "card_send_off", "card sending is off for this crewmate")
    if not (message.strip() if typed else valid_card_text(message)):
        return _refuse(
            400, "card_text_invalid", "the card text is empty, too long or has control characters"
        )
    if busy_ok:
        return None
    if has_open_decision(state, slot):
        return _refuse(
            409, "card_send_pending_decision", "this thread is waiting on an approval or a question"
        )
    if not _thread_is_idle(state, slot):
        return _refuse(409, "card_send_slot_busy", "this thread is busy")
    wait = claim_send_slot(slot.key)
    if wait:
        return _refuse(429, "card_send_rate_limited", "too many card sends", retry_after=wait)
    return None
