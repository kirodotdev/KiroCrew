"""``message.steer`` -- does this mid-turn message change the work, or follow it?

A message typed while a turn is RUNNING can go two ways, and the shipped product
makes the sender choose: the composer's split send button defaults to STEER
(inject into the running turn, ``chat_delivery.steer_into_running_turn``) and the
sender may pick QUEUE instead (hold it for the next turn,
``chat_delivery.queue_for_next_turn``). The choice is a guess about text the
sender has not finished reading -- the agent is mid-reply -- and the wrong guess
costs real work: a steer that was meant as "and afterwards, also do X" cuts a
reply in half, and a queue that was meant as "stop, you are editing the wrong
file" arrives after the damage.

This point asks the oracle that one question and applies the answer. Both arms
already exist and neither is changed: the point only decides WHICH of the two
shipped paths a send takes.

Never behind the sender's back
-----------------------------
It runs only when the sender SELECTED it. The split send button carries a third
mode, ``Auto (decision model)``, drawn only while the seam is consented and the governance
ceiling permits it, and choosing it sends ``steer: "auto"`` instead of
``steer: true``. A manual Steer or Queue never reaches this module: that pick IS
the answer to the question this point asks.

The other conditions are the call site's (``chat_handlers.api_chat``): a turn is
running on the slot, and the send came from the dashboard's own authenticated
human rather than an app token, an integration or a cron. Consent and the
sampling bucket are ``decide``'s own gates.

A request sent with no answer QUEUES; every other refusal STEERS
----------------------------------------------------------------
When the gate called the provider and got no usable answer (a timeout, a provider
error, plain or ``provider:<word>``, an answer outside the two options:
:data:`NO_ANSWER_ERRORS` plus the ``provider:`` prefix),
:func:`steer_or_queue` returns :data:`CHOICE_QUEUE` with that ``error`` and no
``turn_id``, so no outcome row is written and no strip is stamped. A wrong queue
can be dismissed and sent again as a steer; a wrong steer cannot be taken back
once the running turn has read it.

It returns ``None`` when the seam is off, the session is not sampled, the gate
refused, scrubbed or failed to build the request before calling the provider, or
the provider refused it in one word (``refused:<word>``).
``None`` means "take the path a manual Steer would have taken", which is what the
composer's own default has always done. The caller needs no try/except.

The running turn's text is prior conversation, and is capped as such
-------------------------------------------------------------------
The one thing this question wants that ``skills.select`` never sends is what the
agent is doing RIGHT NOW: the running turn's own request, and the newest assistant
text and tool activity. That is conversation the sender did not type into this
send, so it is spent out of the SAME consented ceiling prior turns are
(``gate.history_budget_chars``: the smaller of what ``config.json`` asks for and
what the keystone recorded the owner reviewing). At the shipped default of 0 the
request therefore carries the new message alone and the decision is made on it --
which is still the question, because a mid-turn message usually says which of the
two it is -- and an owner who raises the ceiling buys the running turn's text,
newest first, request before activity.

There is no ``history`` key at all: prior turns have ENDED, the turn in progress
is what the question is about, and one ceiling spent on both would make the
context worse the further back it reached.

Runs on the event loop
----------------------
The caller is the HTTP handler's coroutine, so the ``decide`` await needs no
cross-thread hand-off: ``gate.decide`` bounds the provider call by
``timeout_secs`` and returns ``None`` on expiry. The ceiling read, the redaction
of the excerpts and the outcome row's append are pushed to threads, because this
coroutine runs on the loop that serves every other session.

The receipt rides the USER row
------------------------------
``skills.select`` publishes through :mod:`kiro_crew.decisions.outcomes`, which
hands ONE outcome per session to whatever finalizes the next ASSISTANT message.
This point deliberately does not: the decision is about the message being sent, so
its receipt belongs on that message's own row, and ``outcomes.consume`` POPS --
claiming that slot here would take the strip a ``skills.select`` turn had already
published and attach it to the wrong reply. So :func:`record_outcome` returns the
row it wrote and the caller stamps it onto the row it is about to append
(``meta.decisions_strip``), which is the same field and the same reader.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Mapping, Sequence

from kiro_crew import decisions as core
from kiro_crew.credential_cut import cut_tail
from kiro_crew.decisions import log as _log
from kiro_crew.decisions import points as _points
from kiro_crew.decisions import prompt_budget as _budget
from kiro_crew.decisions.gate import (
    ERROR_INVALID_RESULT,
    ERROR_PROVIDER,
    ERROR_PROVIDER_PREFIX,
    ERROR_TIMEOUT,
)
from kiro_crew.decisions.points import clip_message
from kiro_crew.decisions.pool import off_loop
from kiro_crew.decisions.scan_text import redact_readings
from kiro_crew.decisions.types import Answer, Choice, Question

logger = logging.getLogger(__name__)

POINT = "message.steer"

#: The question's id, and therefore the key the answer arrives under.
QUESTION_ID = "handling"

#: The two shipped paths, which are the question's CLOSED option domain: the gate
#: refuses an answer outside a question's declared options, so a provider
#: inventing a third reads as an invalid result rather than as a branch nobody
#: wrote.
CHOICE_STEER = "steer"
CHOICE_QUEUE = "queue"
CHOICES: tuple[str, ...] = (CHOICE_STEER, CHOICE_QUEUE)

#: What a refusal keeps, and what the outcome row records as the arm the product
#: would have taken without the seam. Named rather than spelled inline at three
#: sites: it is the composer's shipped default, and the row's own comparison arm.
BASELINE = CHOICE_STEER

NO_ANSWER_ERRORS = frozenset({ERROR_TIMEOUT, ERROR_PROVIDER, ERROR_INVALID_RESULT})

#: Characters of the new message sent with the question -- the SAME bound
#: ``skills.select`` applies, because it is the same kind of text answering a
#: question about the same turn, and two different excerpt sizes would mean the
#: consent text describes one of them.
MAX_MESSAGE_CHARS = 2000

#: Ceilings on the two halves of the running turn, applied ON TOP of the consented
#: budget they share. The budget is the authorization; these are the shape, so a
#: generous ceiling still cannot spend everything on one half.
MAX_RUNNING_MESSAGE_CHARS = 1000
MAX_ACTIVITY_CHARS = 1500

#: How many transcript rows the activity walk will even look at. The char budget
#: is what bounds egress; this bounds the READ, so a long-running turn that has
#: printed thousands of rows cannot turn one send into a whole-list scan.
MAX_ACTIVITY_ROWS = 40

#: Longest running request the redactors read. A longer one is left out of the
#: excerpt entirely (see :func:`running_turn_excerpts`).
MAX_REQUEST_SCAN_CHARS = MAX_RUNNING_MESSAGE_CHARS + 4096

#: Longest activity row the redactors read when it crosses the budget. A longer
#: one is skipped, never cut. Wider than the request's headroom because a row
#: carries tool output, and a multi-line PEM block must still fit.
MAX_ROW_SCAN_CHARS = MAX_ACTIVITY_CHARS + 8192

#: Rows the activity excerpt is built from. ``chunk`` is the live, unflushed text
#: of the reply in progress, which is exactly the part a sender is reacting to.
#:
#: ``thinking`` is NOT here: private reasoning is the largest and least reviewed
#: text a turn produces, and the question is answerable without it.
ACTIVITY_ROLES = frozenset({"assistant", "chunk", "tool"})

#: The row that ends the walk backwards. Everything after it belongs to the
#: running turn; the row itself is that turn's own request.
REQUEST_ROLE = "user"


def questions() -> list[Question]:
    """The one question, with both paths described in the prompt.

    ONE ``Choice``, because the answer is consumed: the send takes exactly one of
    the two paths, and a second question would be a second thing to reconcile
    with a single dispatch.

    The descriptions name the EFFECT on the work, never the button: the oracle is
    judging whether the new text corrects what is happening now or asks for
    something after it, and naming a UI control would invite it to guess at what
    the sender clicked instead.
    """
    return [
        Choice(
            QUESTION_ID,
            "A new message arrived while the assistant is still working on the "
            "previous one. Answer "
            f"{CHOICE_STEER} if it changes or corrects what the assistant is "
            "doing right now, so the work in progress should be interrupted with "
            f"it; answer {CHOICE_QUEUE} if it is a separate later request, so the "
            "work in progress should finish first and the new message run after "
            "it.",
            options=list(CHOICES),
        )
    ]


def turn_budget() -> int:
    """Characters of the RUNNING turn this decision may carry, or 0.

    The consented history ceiling (``gate.history_budget_chars``: the smaller of
    the config's ask and what the keystone recorded the owner reviewing), spent on
    the turn in progress instead of on turns that have ended. 0 whenever either
    side is unreadable, which is the shipped default and sends the new message
    alone.

    Filesystem IO (the keystone read), so a caller on the event loop hands it to a
    thread.
    """
    try:
        return max(0, int(core.history_budget_chars()))
    except Exception:
        logger.debug("message.steer: turn budget unreadable; sending no turn text")
        return 0


def redacted(text: str, limit: int) -> str:
    """*text* with credentials and exfiltration URLs removed, clipped to *limit*.

    The canonical redactors, not the gate's scrub: the gate REFUSES a whole request
    carrying a credential, but this excerpt is whatever the agent printed, so a reply
    quoting an env file would silently stop the decision. Cleaning keeps it
    available, and the gate still scans the cleaned result and refuses a miss.

    Text that quotes JSON is also read with its escapes undone
    (``scan_text.redact_readings``). It runs under ``redaction_switch.always_scan``: the
    decision model is not the owner, so a caller inside a chat turn's seam gets the same
    result.

    Redaction runs over the WHOLE text and the tail is taken AFTER it, never
    before: a cut placed inside a secret leaves a fragment neither redactor
    matches, and that fragment is what would go on the wire. The clip is a tail
    rather than a head because the newest text is the part the decision is about.
    Never raises: a redactor that fails yields nothing rather than unredacted
    text, which is the only safe direction for text about to leave the machine.

    The tail is ``credential_cut.cut_tail``: a key the redactors leave and only the gate
    reads (a bare ``sk-`` key) is kept whole or not at all.
    """
    if not text or limit <= 0:
        return ""
    try:
        from kiro_crew.security import redact_with_findings
        from kiro_crew.security.redaction_switch import always_scan

        with always_scan():
            cleaned = redact_readings(str(text), lambda value: redact_with_findings(value)[0])
    except Exception:
        logger.debug("message.steer: redaction failed; sending no turn text", exc_info=True)
        return ""
    return cut_tail(cleaned, limit)


def running_turn_excerpts(rows: Sequence[Mapping[str, Any]], budget: int) -> tuple[str, str]:
    """The running turn's ``(request, activity)`` excerpts, inside *budget*.

    A pure newest-first walk over the transcript tail that stops at the first
    :data:`REQUEST_ROLE` row: the running turn's request. Earlier rows belong to
    turns that have ended.

    *budget* (the consented :func:`turn_budget`) covers BOTH halves and goes to the
    request first, since the activity only makes sense against it. At 0 both are
    empty.

    Both halves are REDACTED and THEN clipped, so no cut can halve a secret.
    Never raises: an unreadable row is skipped, an unreadable list yields two
    empty strings.
    """
    if budget <= 0:
        return "", ""
    request = ""
    pieces: list[str] = []
    spent = 0
    activity_room = max(0, min(MAX_ACTIVITY_CHARS, budget))
    try:
        tail = list(rows or [])[-MAX_ACTIVITY_ROWS:]
    except Exception:
        logger.debug("message.steer: transcript tail unreadable", exc_info=True)
        return "", ""
    for entry in reversed(tail):
        if not isinstance(entry, Mapping):
            continue
        role = str(entry.get("role", "") or "")
        content = entry.get("content", "")
        if not isinstance(content, str) or not content:
            # A role-only row (a turn boundary, an empty flush) still ENDS the
            # walk when it is the request row: the boundary is what the role
            # means, not what the row carries.
            if role == REQUEST_ROLE:
                break
            continue
        if role == REQUEST_ROLE:
            request = content
            break
        if role not in ACTIVITY_ROLES or spent >= activity_room:
            continue
        # A row that fits is taken WHOLE. A row that CROSSES the budget goes through
        # :func:`redacted` FIRST, which cleans the whole row and then takes the tail,
        # so no cut can halve a secret into a fragment the redactors miss. That
        # ordering, not the cut, covers secrets spanning whitespace (a PEM body).
        room_left = activity_room - spent
        if len(content) > room_left:
            # Too long to scan in one bounded pass: skipped, for the reason the
            # request is dropped below.
            if len(content) > MAX_ROW_SCAN_CHARS:
                continue
            content = redacted(content, room_left)
        if not content:
            continue
        pieces.append(content)
        spent += len(content)
    pieces.reverse()
    # The REQUEST is served first out of the shared budget, then whatever is left
    # pays for the activity: the request is the shorter half and the one the
    # activity only makes sense against.
    #
    # An over-long request is DROPPED, never cut: any cut can strand a value from
    # the label its pattern anchors on, so failing closed is the only bound that
    # cannot leak. The redactors then never read more than this per request.
    if len(request) > MAX_REQUEST_SCAN_CHARS:
        request = ""
    request_text = redacted(request, min(MAX_RUNNING_MESSAGE_CHARS, budget))
    activity_text = redacted("\n".join(pieces), max(0, budget - len(request_text)))
    return request_text, activity_text


def build_state(
    text: str,
    *,
    running_message: str = "",
    activity: str = "",
) -> dict[str, Any]:
    """The state sent to the oracle: the new message, and what is happening now.

    ``running_turn`` is OMITTED when neither of its halves is known, and each half
    is omitted when it is empty, the same shape rule ``skills.select`` follows for
    ``history``: a key whose value is always present but sometimes empty tells a
    reader nothing the local row does not already say, and it changes the wire for
    every consented owner. At the shipped ceiling of 0 the request is therefore the
    new message alone.
    """
    state: dict[str, Any] = {"message": clip_message(text, MAX_MESSAGE_CHARS)}
    running: dict[str, Any] = {}
    if running_message:
        running["message"] = running_message
    if activity:
        running["activity"] = activity
    if running:
        state["running_turn"] = running
    return state


def read_choice(answers: Any) -> str:
    """The path the answer names, or ``""``. Identity is exact.

    The gate has already held the value against the declared options, so this is
    the second check rather than the only one -- and it is here because the caller
    branches on it: a near-miss spelling read as a steer would inject text the
    oracle asked to be queued.
    """
    if not isinstance(answers, dict):
        return ""
    answer = answers.get(QUESTION_ID)
    if not isinstance(answer, Answer):
        return ""
    value = answer.value
    return value if isinstance(value, str) and value in CHOICES else ""


def probability_of(answers: Any) -> float | None:
    """The answer's probability, or ``None``. Only read after :func:`read_choice`."""
    if not isinstance(answers, dict):
        return None
    answer = answers.get(QUESTION_ID)
    return answer.p if isinstance(answer, Answer) else None


def _trim_plan(running_message: str, activity: str) -> list[tuple[str, int, int]]:
    """``(running message, activity chars, message chars)`` at each rung, least trimmed
    first.

    The activity goes first, halved down to ``points.MIN_MESSAGE_CHARS`` with its
    newest text kept, then dropped, then the running turn's request, then the new
    message (``points.trim_plan``'s order and floor).
    """
    rungs = _points.trim_plan(0, MAX_MESSAGE_CHARS)
    plan: list[tuple[str, int, int]] = []
    size = len(activity)
    if size:
        plan.append((running_message, size, MAX_MESSAGE_CHARS))
        while size // 2 >= _points.MIN_MESSAGE_CHARS:
            size //= 2
            plan.append((running_message, size, MAX_MESSAGE_CHARS))
        if size > _points.MIN_MESSAGE_CHARS:
            plan.append((running_message, _points.MIN_MESSAGE_CHARS, MAX_MESSAGE_CHARS))
    plan.append((running_message, 0, MAX_MESSAGE_CHARS))
    if running_message:
        plan.append(("", 0, MAX_MESSAGE_CHARS))
    plan += [("", 0, chars) for _, _, chars in rungs[1:]]
    return plan


def _activity_at(activity: str, chars: int) -> str:
    return activity if chars >= len(activity) else cut_tail(activity, chars) if chars else ""


async def steer_or_queue(
    text: str,
    *,
    session_key: str | None = None,
    rows: Sequence[Mapping[str, Any]] = (),
    config: Any | None = None,
) -> dict[str, Any] | None:
    """Which path this send should take, or ``None`` to take the shipped default.

    Returns the outcome the caller applies and the strip renders:
    ``{turn_id, choice, p, latency_ms, baseline}``, ``choice`` in :data:`CHOICES`.
    No answer is ``None``, not :data:`BASELINE`, so a decision with a receipt stays
    distinct from nothing asked. A request the provider was called with that gave
    no answer is ``{choice: queue, error}`` instead, with no ``turn_id``, since
    nothing was decided (:data:`NO_ANSWER_ERRORS`, or any ``provider:<word>`` error).

    *rows* is the live transcript list: sliced and read off the loop, never
    written, so callers need not copy it.

    Never raises except :class:`asyncio.CancelledError`, which ``decide``
    propagates: cancellation is the request going away, not a decision failure.
    """
    turn_id = uuid.uuid4().hex[:16]
    # Bound before the try so the latency is always measurable, including when the
    # excerpt work itself was what took the time.
    started = time.monotonic()
    receipt: dict[str, Any] = {}
    try:
        # The ceiling FIRST, off the loop: it reads the keystone as well as the
        # config, and at the shipped default of 0 there is nothing for the walk
        # and the redaction to contribute.
        budget = await off_loop(turn_budget)
        if budget > 0:
            running_message, activity = await off_loop(running_turn_excerpts, rows, budget)
        else:
            running_message, activity = "", ""
        plan = _trim_plan(running_message, activity)
        state, asked, rung = _budget.fit_prompt(
            lambda i: (
                build_state(
                    _points.message_at(text, plan[i][2], MAX_MESSAGE_CHARS),
                    running_message=plan[i][0],
                    activity=_activity_at(activity, plan[i][1]),
                ),
                questions(),
            ),
            len(plan),
            config=config,
        )
        extra: dict[str, Any] = {
            "turn_id": turn_id,
            "turn_chars": len(plan[rung][0]) + len(_activity_at(activity, plan[rung][1])),
        }
        if rung:
            extra["prompt_trim"] = rung
        answers = await core.decide(
            POINT,
            state,
            asked,
            session_key=session_key,
            config=config,
            extra=extra,
            receipt=receipt,
            unclipped=text,
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        # This sits on the path that accepts a message into a busy slot, so the
        # seam may cost an observation and must never cost a send.
        logger.debug("message.steer: taking the shipped default", exc_info=True)
        return None
    latency_ms = int((time.monotonic() - started) * 1000)
    choice = read_choice(answers)
    if not choice:
        error = receipt.get("error")
        if receipt.get("sent") and (
            error in NO_ANSWER_ERRORS
            or (isinstance(error, str) and error.startswith(ERROR_PROVIDER_PREFIX))
        ):
            return {"choice": CHOICE_QUEUE, "error": error}
        return None
    return {
        "turn_id": turn_id,
        "choice": choice,
        "p": probability_of(answers),
        "latency_ms": latency_ms,
        "baseline": BASELINE,
    }


def build_outcome(decided: Mapping[str, Any]) -> dict[str, Any]:
    """The fields the outcome row and the strip share, off :func:`steer_or_queue`.

    ``latency_ms`` is deliberately NOT here: it is a core row field
    (:func:`~kiro_crew.decisions.log.build_row`), so the row carries it at top
    level and an ``extra`` naming it would be dropped.
    """
    return {
        "turn_id": decided.get("turn_id"),
        "choice": decided.get("choice"),
        "baseline": str(decided.get("baseline") or BASELINE),
        "p": decided.get("p"),
    }


def record_outcome(session_key: str | None, decided: Mapping[str, Any]) -> dict[str, Any] | None:
    """Write one outcome row for the decided send and RETURN it. Never raises.

    ``None`` means no row was written (the build raised, or ``append`` refused it)
    and the caller stamps nothing: the strip's thumbs POST this turn id, and a
    refused row leaves no decision to file a verdict against.

    Returned, not published through :mod:`kiro_crew.decisions.outcomes`: that
    registry's per-session slot belongs to the next assistant reply, and this
    receipt belongs to the user row the caller appends.

    Blocking filesystem IO; callers on the event loop use a thread.
    """
    try:
        row = _log.build_row(
            point=POINT,
            session_key=session_key,
            latency_ms=int(decided.get("latency_ms") or 0),
            extra=build_outcome(decided),
        )
        written = _log.append(row)
    except Exception:
        logger.debug("message.steer: could not record the outcome row", exc_info=True)
        return None
    if not written:
        logger.debug("message.steer: outcome row was not written; stamping nothing")
        return None
    return row
