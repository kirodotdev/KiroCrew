"""``memory.recall`` — which recalled memories are worth returning?

The agent recalls memory on demand, through the ``memory_recall`` tool: the tool
calls ``GET /api/memory/recall``, the route calls ``VectorMemoryStore.recall``, and
that searches episodes by vector similarity, drops what falls under the
length-aware cosine gate, and bounds the survivors to a char budget. Similarity is
the only judgement made — a memory that is ABOUT the same words as the question is
returned whether or not it answers it, and every returned episode is paid for out
of the tool's response budget and then out of the model's window.

This point asks the oracle the second question, per candidate: keep this one, or
drop it. Jev's kept set is what the tool returns.

Two halves, deliberately split by thread
----------------------------------------
:func:`kept_memories` is synchronous and runs on the caller's thread — the recall
route reaches ``VectorMemoryStore.recall`` through ``run_in_embed_pool``, a thread
executor. The redaction of each snippet, the consent read and the outcome row all
happen on that worker thread, never on the event loop that serves the gateway.
Only the ``decide`` await is submitted to the loop, and the caller waits for a
bounded budget. Same shape, same reason, as ``points/skills_select.py``.

A SECOND consent, because this is a new category
------------------------------------------------
A recalled memory is not the text the main switch describes. That consent is
recorded against a message excerpt — text the owner just typed — and skill
descriptions, which this build shipped. A recalled memory is text the AGENT wrote
down turns or days ago, about work the owner was not reviewing when they flipped
the switch. So the keystone records a scope of its own, ``memory_text``
(``consent.consented_memory_text``), default FALSE, and
``gate.POINT_EGRESS_SCOPES`` refuses this point without it — which means an
install consented before the scope existed is INERT here rather than
retroactively signed up. The refusal arrives as ``core.is_enabled`` answering
False, so it costs no redaction and writes no row, exactly like an unsampled
call: the three cheap refusals touch no disk by design.

Everything is a REFUSAL back to the baseline
--------------------------------------------
:func:`kept_memories` returns ``None`` for "return exactly what the recall found"
— the point is off, this session is not sampled, this is not an owner dashboard
call, the candidate list is empty, the answer is unusable, the transport failed,
the budget expired, or there is no usable loop. It returns a LIST only for a real
answer, and that list may legitimately be empty: "none of these answer the
question" is an answer, not a failure.

Only a SUBSET, never a re-ranking and never a widening
------------------------------------------------------
The candidates are exactly the rows the recall already chose, in the order it
chose them, and the answer can only remove some of them. Two reasons. The order
is the ranker's, and a keep/drop answer says nothing about order, so reordering
on it would discard a judgement for one that was never made. And widening would
mean offering rows the relevance gate or the char budget already refused, which
is a different question — is this relevant at all, does it fit — asked of a model
holding neither the embeddings nor the budget. The store enforces both bounds
itself: the hook is handed the rows its ``fit`` walk selected, and
``_kept_episodes`` discards an answer naming anything else.

Both arms, every sampled call
-----------------------------
The baseline arm is the candidate list itself, so knowing what the recall would
have returned costs nothing. Jev's kept set is what the tool returns; the baseline
is recorded beside it with ``agree``, the mean keep probability and the characters
Jev's narrowing removed. There is no shadow mode: the arm that is returned is
always Jev's.

The accounting, once
--------------------
Four different things shorten a recall, and the receipt names one of them. Each
number below means exactly this, everywhere -- in the row, in the publish, in the
strip's copy -- and nothing else:

``candidates`` -- OFFERED. The rows this point put in front of the oracle: the ones
the store's ``fit`` walk had already selected, capped at :data:`MAX_CANDIDATES` (or
:data:`LOCAL_MAX_CANDIDATES` on this machine) and screened for a usable id. A row
the screen dropped is still in ``baseline_keys``, because the baseline is what the
recall would have returned rather than what was asked about.

``baseline_keys`` -- what the recall returns WITHOUT this point. The candidate list
itself.

``jev_keys`` -- KEPT BY JEV. The memories Jev's answer kept, in the search's order,
plus every row it was never offered (``unasked_keys`` names those). The DECISION's
own output, before anything downstream touches it. It is not the set that shipped,
and it must not be quietly narrowed into one: a receipt whose kept count silently
absorbed a later removal is what makes the numbers stop adding up.

``unasked_keys`` -- NOT ASKED. The rows of ``baseline_keys`` the screen never
offered, so they are in ``jev_keys`` without Jev having chosen them. ``jev_keys``
minus these is what Jev's answer itself kept; a receipt that skipped the
subtraction would credit Jev with rows it never saw.

``bounded_omitted`` -- DROPPED BY BOUNDING. How many of ``jev_keys`` the response
budget then removed (``memory_recall.bound_recall_payload`` clips the largest text
and drops whole rows off the tail). The set the caller received is ``jev_keys``
minus these, so the two numbers together state what shipped and each stays
attributable to whoever did it. Absent rather than ``0`` when the budget removed
nothing.

``chars_saved`` -- characters of memory text JEV'S NARROWING removed, and nothing
else's. Both arms are measured by :func:`injected_chars` on the SAME rows at the
SAME moment -- before redaction, before bounding -- so the scrubber's substitutions
and the budget's clipping are absent from the difference by construction rather
than subtracted by hand. REMOVED BY REDACTION is therefore a quantity this receipt
deliberately does not carry: it is the same scrubbing applied to whatever ships, it
is no part of what Jev decided, and a figure that folded it in would credit the
scrubber's work to the judge.

One writer
----------
:func:`commit_receipt` is the ONLY thing that writes or publishes a receipt, and it
takes the completed payload as an argument. That is the structural half of the rule
above: a caller cannot reach the writer without the finished response in hand, and
the writer -- not the caller -- checks that the request is still live. Three
separate call sites have leaked a receipt for a recall the caller never got, each
time because the check sat beside the call instead of inside it.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import importlib
import logging
import math
import time
import uuid
from typing import Any, Callable, Mapping, Sequence, TypeVar

from kiro_crew import decisions as core
from kiro_crew.credential_cut import MARK, cut_head
from kiro_crew.decisions import gate as _gate
from kiro_crew.decisions import log as _log
from kiro_crew.decisions import prompt_budget as _budget
from kiro_crew.decisions.local_models import is_loopback_endpoint
from kiro_crew.decisions.points import (
    MAX_KEY_CHARS,
    as_text,
    clip_message,
    message_at,
    runs_a_loop,
    trim_plan,
)
from kiro_crew.decisions.points import wait_budget as _shared_wait_budget
from kiro_crew.decisions.scan_text import UNREAD, redact_readings
from kiro_crew.decisions.types import Answer, Choice, Question

logger = logging.getLogger(__name__)

POINT = "memory.recall"

#: One recalled-memory row, as whatever mapping type the caller holds.
#:
#: A TypeVar rather than a plain ``Mapping[str, Any]`` because this point returns a
#: SUBSET OF THE SAME OBJECTS it was handed -- the identity contract
#: ``vector_memory._kept_episodes`` judges membership on. Saying ``Mapping`` would
#: throw that away and hand a ``list[dict]`` caller back something it could not put
#: where its own rows go, which is exactly the seam the store's ``keep=`` parameter
#: is. So the bound travels with the value: a store passing ``list[dict]`` gets
#: ``list[dict]``, and the type now states what the docstrings promise.
RowT = TypeVar("RowT", bound=Mapping[str, Any])

#: Cap on how many recalled memories are described to the oracle, unless the endpoint
#: is on this machine (:data:`LOCAL_MAX_CANDIDATES`). One question per candidate, so
#: this bounds the request's question count as well as its size. The shipped
#: ``memory.episodic_max_results`` is well under it; a configuration that raised it far
#: higher would have the tail left off the menu and returned unjudged.
MAX_CANDIDATES = 20

#: Cap on the menu when the decision endpoint is on this machine
#: (:func:`~kiro_crew.decisions.local_models.is_loopback_endpoint`). A local server
#: reads every memory once per question, so its time grows with the square of the
#: menu: Plumb-4B on 4 CPU threads took 2.7 s for 2 memories, 8 s for 4 and 27 s for 8,
#: against the preset's 5 s wait. A row past the cap is kept, never dropped.
LOCAL_MAX_CANDIDATES = 2

#: The message excerpt that leaves the machine, same bound ``skills.select`` and
#: ``message.steer`` apply, so one owner reviewed one number.
MAX_MESSAGE_CHARS = 2000

#: How much of each memory is described. A snippet, not the memory: the question
#: is whether this row is worth its place in the block, and the opening of a
#: fragment is what answers it. Applied AFTER redaction — see :func:`scrubbed`.
MAX_SNIPPET_CHARS = 200

#: Snippet lengths a trimmed request steps through, longest LAST, before its
#: message is cut (``prompt_budget.fit_prompt``). Every candidate keeps its question, so a
#: trimmed request still judges the whole menu.
SNIPPET_RUNGS = (50, 100, MAX_SNIPPET_CHARS)

#: The two answers one candidate may carry, as one two-option ``Choice``; the
#: probability the threshold is applied to is the one the provider reports for
#: the chosen option.
KEEP_OPTION = "keep"
DROP_OPTION = "drop"
KEEP_OPTIONS = [KEEP_OPTION, DROP_OPTION]

#: Keep probability at or above which a memory reaches the prompt. A CONSTANT, not
#: a setting: it is the meaning of the answer rather than a knob, and a
#: configurable threshold would be a second, undocumented way to turn the point
#: into a no-op (1.0 drops everything) without turning the seam off.
KEEP_THRESHOLD = 0.5

#: Scheduling slack, used for both ends of the same thing. Added to the provider
#: budget, because the coroutine is submitted to a loop that may be mid-task; and
#: withheld from the enclosing deadline in :func:`_remaining_budget`, because the
#: recall still has to come back, be bounded and be serialized after the judge
#: answers. One quantity, so there is no second number to keep in step.
WAIT_MARGIN_SECS = 0.5
MIN_WAIT_SECS = 0.25
#: The ceiling on the wait where NO enclosing deadline is in force, and a belt on a
#: hand-edited provider timeout. Inside the recall route the wait comes from
#: :func:`_remaining_budget` instead: ``GET /api/memory/recall`` is bounded at
#: ``executors.RECALL_TIMEOUT_SECS`` (9 s) and the search runs before the judge, so
#: only the time actually left keeps the tool from answering with an ERROR instead of
#: the memories it found. Pinned by
#: ``test_decisions_memory_recall.py::TestTheWaitFitsInsideTheRoute``.
MAX_WAIT_SECS = 7.0

#: The module H2 owns and this one only ever READS: an outcome published here
#: reaches the dashboard through it. Resolved by name at call time inside a
#: ``try``/``except ImportError`` so a build without it is a no-op rather than an
#: import error on a hot path.
OUTCOMES_MODULE = "kiro_crew.decisions.outcomes"
PUBLISH_ATTR = "publish"


def kept_memories(
    candidates: Sequence[RowT],
    text: str,
    *,
    session_key: str | None = None,
    loop: asyncio.AbstractEventLoop | None = None,
    owner_turn: bool = False,
    still_watched: Callable[[], bool] | None = None,
    pending: list[tuple[dict[str, Any], int]] | None = None,
    store: str | None = None,
) -> list[RowT] | None:
    """The memories the oracle would keep, or ``None`` to return all of *candidates*.

    Runs on the CALLER's thread, which in production is an executor worker. The
    order below is the contract:

    1. this is not an owner dashboard call — refuse, before anything else. The
       CALLER decides this (``handlers/memory_member._memory_recall_keep``, gated
       on ``session_surface.dashboard_surfaced_keys()`` and an open owner dashboard
       socket): the receipt rides a reply someone is looking at, so a cron,
       sub-agent, integration or closed tab is never asked about. A channel-born
       session with its dashboard tab open does qualify;
    2. no usable loop, or this thread is running one — refuse. Waiting on a
       future from the loop's own thread would deadlock the loop;
    3. there are no candidates — refuse. An empty block is what both arms
       produce, so there is nothing to decide;
    4. the point is not enabled for this session — refuse, before any redaction.
       That covers the ``memory_text`` consent scope as well as the switch and the
       sampling bucket, because the gate funnels all three through one keystone
       read;
    5. screen and redact the candidate rows on THIS thread;
    6. submit one round to *loop* and wait ONCE for the whole turn's budget;
    7. record both arms and publish the outcome, still on THIS thread.

    The returned list holds the CANDIDATE ROWS THEMSELVES -- the same objects, not
    copies -- in candidate order, so the caller returns the rows it already had rather
    than re-resolving keys, and so the store's identity-based membership check accepts
    them (see :func:`surviving_rows`).

    A budget expiry cancels the future and returns ``None``. ``cancel()`` cannot
    stop a coroutine that already started, so the guarantee is the stronger one
    available: the result is never read again, so a late answer cannot alter the
    response that was assembled without it -- and it leaves no outcome row either,
    because nothing is appended to *pending* on that path.

    *pending* receives ``(outcome, latency_ms)`` for a decision that was made. It is
    the caller's list and the caller commits it (:func:`commit_receipt`); passing
    ``None`` makes this function decide and record NOTHING, which is what a caller
    that only wants the subset should pass.

    *pending* is EMPTIED first, so it holds this call's outcome or none. ``recall`` may
    run the search twice (a moved embedding space reruns it keyword-only), and a stale
    outcome from the discarded run must not be committed.
    """
    try:
        if pending is not None:
            # Before the first refusal, so EVERY path below inherits the invariant.
            pending.clear()
        if not owner_turn:
            return None
        # Re-read HERE, not where the hook was built. *owner_turn* was decided on the
        # event loop before the search began; this runs later, on the worker thread the
        # search is on, and the thing it asserts can stop being true in between -- the
        # owner closes the tab and the slot leaves the published set. That gap is the
        # difference between sending recalled memory and not sending it, which is the
        # one direction an egress gate must not get wrong. An absent predicate means the
        # caller has nothing further to assert, not that the answer is yes.
        if still_watched is not None and not still_watched():
            logger.debug("memory.recall: the surface went away before the question")
            return None
        # Closed, or not running: such a loop will never run the coroutine, so
        # waiting on that future would spend the whole budget on a certain
        # refusal.
        if loop is None or loop.is_closed() or not loop.is_running():
            return None
        if runs_a_loop():
            return None
        rows = list(candidates or [])
        if not rows:
            return None
        if not core.is_enabled(POINT, session_key=session_key):
            return None
        screened = screen_candidates(rows)
        if not screened:
            return None
        wait = _wait_budget()
        # The enclosing request has no time left to lend, so there is nothing to ask
        # for: any answer would arrive after the route had already given up. Refused
        # on exactly the terms every other failure here takes -- return None, and the
        # caller injects the similarity result unnarrowed. It also appends nothing to
        # `pending`, so the turn leaves no receipt for a decision never made.
        if wait <= 0:
            logger.debug("memory.recall: no budget left on the enclosing request")
            return None
        turn_id = uuid.uuid4().hex[:16]
        trace: dict[str, Any] = {}
        started = time.monotonic()
        coro = keep_decision(
            text,
            screened,
            session_key=session_key,
            turn_id=turn_id,
            deadline=started + wait,
            still_watched=still_watched,
            trace=trace,
        )
        try:
            future = asyncio.run_coroutine_threadsafe(coro, loop)
        except BaseException:
            # A coroutine that never got scheduled has to be closed HERE.
            # Dropping it unscheduled emits "coroutine was never awaited" from
            # whichever unrelated test later triggers the GC.
            coro.close()
            raise
        try:
            keys = future.result(timeout=wait)
        except (concurrent.futures.TimeoutError, concurrent.futures.CancelledError):
            future.cancel()
            return None
        if keys is None:
            return None
        injected = surviving_rows(rows, screened, keys)
        # HELD, not written. The caller commits it once the recall this decision shaped
        # has actually come back -- see :func:`commit_receipt`. Writing here would record
        # a subset that was never returned whenever the store discards its own result:
        # ``_recall_once`` validates the embedding generation AFTER applying this hook,
        # and answers a moved generation by running the whole recall again.
        if pending is not None:
            offered = {row["key"] for row in screened}
            pending.append(
                (
                    build_outcome(
                        baseline=rows,
                        injected=injected,
                        unasked=[row for row in rows if key_of(row) not in offered],
                        trace=trace,
                        store=store,
                    ),
                    int((time.monotonic() - started) * 1000),
                )
            )
        return injected
    except Exception:
        # Every failure keeps the shipped recall. This sits on the path that
        # assembles a session's prompt, so the seam may cost an observation and
        # must never cost a turn.
        logger.debug("memory.recall: keeping the similarity top-k", exc_info=True)
        return None


async def keep_decision(
    text: str,
    candidates: Sequence[dict[str, str]],
    *,
    session_key: str | None = None,
    turn_id: str | None = None,
    deadline: float | None = None,
    still_watched: Callable[[], bool] | None = None,
    trace: dict[str, Any] | None = None,
) -> list[str] | None:
    """The keys the oracle keeps, or ``None`` to keep the baseline. Runs on the loop.

    One request with one keep/drop question PER candidate: an answer about one
    memory says nothing about another, and a subset encoded as one string could
    not be checked against a domain.

    *deadline* is a ``time.monotonic()`` reading checked BEFORE the call, and the
    time left before it (rounded down to whole seconds when a local model
    answers and it is a second or more but under the provider timeout) is the
    call's ``max_wait_s``: a call started past it is one whose answer the
    caller does not wait for.

    *still_watched* is read on the line before ``core.decide`` because that call
    IS the egress of the owner's remembered notes. Earlier checks only save work;
    the tab can close while the search runs. ``None`` asserts nothing further.

    *candidates* are SCREENED rows (``{key, snippet}`` from :func:`screen_candidates`),
    already capped, key-screened and redacted, and not re-screened here. A store
    row carries ``id`` instead of ``key``, so it cannot pass for a screened row.

    *trace* receives the outcome row's fields (turn id, menu size, excerpt cost,
    mean keep probability).
    """
    rows = list(candidates)
    if not rows:
        return None
    turn = turn_id or uuid.uuid4().hex[:16]
    extra: dict[str, Any] = {
        "turn_id": turn,
        "candidates": len(rows),
        "message_chars": message_chars(text),
    }
    if trace is not None:
        trace.update(extra)
        trace["p"] = None
    if deadline is not None and time.monotonic() >= deadline:
        logger.debug("memory.recall: the call would start past the deadline")
        return None
    plan = trim_plan(0, MAX_MESSAGE_CHARS, menu=len(SNIPPET_RUNGS), menu_floor=1)
    state, questions, rung = _budget.fit_prompt(
        lambda i: (
            build_state(
                message_at(text, plan[i][2], MAX_MESSAGE_CHARS),
                rows if i == 0 else _clipped(rows, SNIPPET_RUNGS[plan[i][1] - 1]),
            ),
            build_questions(rows),
        ),
        len(plan),
        max_wait_s=_budget.rounded_wait(None if deadline is None else deadline - time.monotonic()),
    )
    if rung:
        extra["prompt_trim"] = rung
        extra["message_chars"] = message_chars(message_at(text, plan[rung][2], MAX_MESSAGE_CHARS))
        if trace is not None:
            trace.update(extra)
    # The LAST line before the network call, deliberately: the state above is built
    # and redacted locally and costs nothing if this refuses, while everything after
    # this line has already left.
    if still_watched is not None and not still_watched():
        logger.debug("memory.recall: the surface went away before the call")
        return None
    left = _budget.rounded_wait(None if deadline is None else deadline - time.monotonic())
    if left is not None and left <= 0:
        logger.debug("memory.recall: the call would start past the deadline")
        return None
    answers = await core.decide(
        POINT,
        state,
        questions,
        session_key=session_key,
        extra=extra,
        max_wait_s=left,
        unclipped=text,
    )
    keys = read_answer(answers, rows)
    if keys is None:
        return None
    if trace is not None:
        trace["p"] = mean_keep_probability(answers, rows)
    return keys


def _clipped(rows: Sequence[Mapping[str, str]], limit: int) -> list[dict[str, str]]:
    """*rows* with each snippet cut to *limit* characters, or to the next rung that
    leaves something readable of it."""
    return [
        {
            "key": as_text(row.get("key")),
            "snippet": _readable_head(as_text(row.get("snippet")), limit),
        }
        for row in rows
    ]


def _readable_head(snippet: str, limit: int) -> str:
    for size in (size for size in SNIPPET_RUNGS if size >= limit):
        cut = cut_head(snippet, size)
        if _readable(cut):
            return cut
    return snippet


def _readable(snippet: str) -> bool:
    return snippet != MARK and bool(snippet.replace(UNREAD, "").strip())


def question_id(index: int) -> str:
    """The wire id of the question about candidate *index*.

    An ORDINAL, never the memory's own id. Question ids are dictionary keys in the
    request body, so a memory id would put a store identifier on the wire for no
    gain — the caller already holds the list, and the position is what maps an
    answer back to a row.
    """
    return f"m{index}"


def memory_label(index: int) -> str:
    """The name candidate *index* goes by on the wire, in its question and in its state row.

    One label on both sides, so the model can tell which row a question asks about.
    The episode id stays off the wire for the reason :func:`question_id` gives.
    """
    return f"Memory {index + 1}"


def build_questions(rows: Sequence[Mapping[str, str]]) -> list[Question]:
    """One keep/drop question per screened candidate, in candidate order."""
    return [
        Choice(
            question_id(index),
            f"{memory_label(index)} is offered to this turn's prompt. "
            f"Answer {KEEP_OPTION} if it helps with this message, "
            f"{DROP_OPTION} if it is not worth its place in the prompt.",
            options=list(KEEP_OPTIONS),
        )
        for index, _row in enumerate(rows)
    ]


def scrubbed(text: object, limit: int) -> str:
    """*text* as at most *limit* characters with credentials and exfiltration URLs replaced.

    Uses the redactors, not the gate's scanner: the gate REFUSES a credential, and
    one old memory quoting an env file would then stop the point firing on that
    store for good. Replacing the match keeps the question answerable.

    A memory can quote JSON text, so it is also read with its escapes undone
    (``scan_text.redact_readings``). It runs under ``redaction_switch.always_scan``: the
    decision model is not the owner, so a caller inside a chat turn's seam gets the same
    result.

    Clipped AFTER redaction: clipping first can cut a secret into a fragment no
    redactor matches. A HEAD clip, since a memory's opening says what it is about.
    The clip is ``credential_cut.cut_head``, which never halves a key: the redactors
    leave some that only the gate's scan reads (a scoped vendor key whose body its own
    row's shape declines).

    Never raises: a failed redactor yields ``""``, never unredacted text.
    """
    raw = as_text(text)
    if not raw or limit <= 0:
        return ""
    try:
        from kiro_crew.security import redact
        from kiro_crew.security.redaction_switch import always_scan

        with always_scan():
            cleaned = redact_readings(raw, lambda value: redact(value))
    except Exception:
        # A scan that did not complete cannot clear text for the wire. Dropping
        # the snippet is a worse question, not a worse outcome: the gate would
        # refuse the request anyway, and this keeps the refusal free of a call.
        logger.debug("memory.recall: redaction failed; dropping the snippet", exc_info=True)
        return ""
    return cut_head(cleaned, limit)


def key_of(row: Mapping[str, Any]) -> str:
    """A candidate row's identity, or ``""`` when it has none.

    The store's own episode id. Never synthesised from the text: the key is what
    the answer is matched back on, and two rows sharing a derived key would make
    one answer apply to both.
    """
    key = row.get("id", "")
    return key if isinstance(key, str) else ""


def screen_candidates(candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """The rows that may be sent: capped, key-screened, redacted and clipped.

    The cap is :data:`LOCAL_MAX_CANDIDATES` when the decision endpoint is on this
    machine and :data:`MAX_CANDIDATES` otherwise. A row with no id, an over-long id
    or a duplicate id is DROPPED rather than repaired: the id is what maps an answer
    back to a memory, so a row that cannot carry one cannot be decided about, and it
    stays in the baseline block exactly as it is today. So does a row whose text the clip
    leaves nothing of (one long run with no space, or one escaped too deep to read).
    """
    local = is_loopback_endpoint(_gate.configured_endpoint())
    cap = LOCAL_MAX_CANDIDATES if local else MAX_CANDIDATES
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for candidate in list(candidates)[:cap]:
        if not isinstance(candidate, Mapping):
            continue
        key = key_of(candidate)
        if not key or len(key) > MAX_KEY_CHARS or key in seen:
            continue
        seen.add(key)
        snippet = scrubbed(candidate.get("text", ""), MAX_SNIPPET_CHARS)
        if not _readable(snippet):
            # Nothing of it can be sent, so nothing is asked and the memory is kept.
            continue
        rows.append({"key": key, "snippet": snippet})
    return rows


def surviving_rows(
    candidates: Sequence[RowT],
    screened: Sequence[Mapping[str, str]],
    kept_keys: Sequence[str],
) -> list[RowT]:
    """The candidate rows that reach the prompt, in candidate order.

    A row survives when Jev KEPT it (its key is in *kept_keys*) or was never
    OFFERED it (absent from *screened*: past the cap :func:`screen_candidates`
    applied, or its id refused). Only an answer naming an offered row may drop it;
    absence from the answer is not "Jev said no".

    Rows come back BY IDENTITY, never copied: ``vector_memory._kept_episodes``
    tests membership with ``id()`` (equal dicts can be distinct episodes), so a
    copy would make the store silently discard every decision.
    """
    offered = {str(row.get("key", "")) for row in screened}
    kept = set(kept_keys)
    return [row for row in candidates if key_of(row) not in offered or key_of(row) in kept]


def message_excerpt(text: str) -> str:
    """The part of *text* that actually leaves the machine, after the cap.

    One function so the count on the outcome record and the string in the request
    cannot disagree: :func:`build_state` sends this and :func:`message_chars`
    measures the same call.
    """
    return clip_message(text, MAX_MESSAGE_CHARS)


def message_chars(text: str) -> int:
    """Characters of *text* that were sent, which is the excerpt's own length."""
    return len(message_excerpt(text))


def build_state(text: str, rows: Sequence[Mapping[str, str]]) -> dict[str, Any]:
    """The state sent to the oracle: this message and the recalled candidates.

    Nothing else. There is no ``history`` key: the candidates ARE prior
    conversation, already chosen by relevance to this message, so spending the
    consented history ceiling on a second, unranked copy of the same transcript
    would make the question worse and the egress larger.

    Each row's ``key`` is its :func:`memory_label`, the name its question uses, so
    *rows* must be in the order and count :func:`build_questions` is given. The
    episode id in the screened row is not sent.
    """
    return {
        "message": message_excerpt(text),
        "candidates": [
            {"key": memory_label(index), "snippet": str(row.get("snippet", ""))}
            for index, row in enumerate(rows)
        ],
    }


def keep_probability(answer: object) -> float | None:
    """The probability this answer assigns to KEEPING, or ``None``.

    The provider reports the probability of the option it CHOSE, so a ``drop``
    answer's probability is read as its complement. Without that, a confident drop
    (``drop`` at 0.95) and a confident keep (``keep`` at 0.95) would both clear a
    threshold on the raw number, and every candidate would be kept.
    """
    if not isinstance(answer, Answer):
        return None
    if not isinstance(answer.p, (int, float)) or isinstance(answer.p, bool):
        return None
    p = float(answer.p)
    if not math.isfinite(p) or not 0.0 <= p <= 1.0:
        return None
    if answer.value == KEEP_OPTION:
        return p
    if answer.value == DROP_OPTION:
        return 1.0 - p
    return None


def read_answer(answers: Any, rows: Sequence[Mapping[str, str]]) -> list[str] | None:
    """The keys to keep, or ``None`` to keep the baseline.

    EVERY offered candidate must carry a readable answer. A partial reading is a
    refusal, not a partial application: a missing answer is indistinguishable from
    "drop it", so applying the rest would silently drop a memory nobody decided
    about. An empty list is a real answer — "none of these are worth the prompt".
    """
    if not isinstance(answers, dict):
        return None
    kept: list[str] = []
    for index, row in enumerate(rows):
        p = keep_probability(answers.get(question_id(index)))
        if p is None:
            return None
        if p >= KEEP_THRESHOLD:
            kept.append(str(row.get("key", "")))
    return kept


def mean_keep_probability(answers: Any, rows: Sequence[Mapping[str, str]]) -> float | None:
    """The mean keep probability over the offered candidates, or ``None``.

    A summary, and named as one: there is no single confidence for a request that
    asked twenty questions, and the strip has one number to print. Read only
    after :func:`read_answer` has returned a list, so every answer is known
    readable.
    """
    values = [keep_probability(answers.get(question_id(index))) for index, _row in enumerate(rows)]
    usable = [value for value in values if value is not None]
    if not usable:
        return None
    return sum(usable) / len(usable)


def injected_chars(rows: Sequence[Mapping[str, Any]]) -> int:
    """Characters *rows* contribute to the recall response.

    The memory texts, clipped the way the store clips them
    (``vector_memory.EPISODIC_BLOCK_TEXT_CHARS``, the bound its ``fit`` walk applies),
    which is the part of the response that scales with the decision. The ``[memory:id]``
    framing beside each line is not counted: it is a handful of characters per row and
    counting it would make this estimate depend on the formatter's punctuation.

    The import is function-local, and that is required rather than tidy:
    ``vector_memory`` imports this package's gate through the hook it is handed, so a
    module-scope import here closes the cycle. It is also the reason the rest of this
    module imports nothing from the store.
    """
    from kiro_crew.vector_memory import EPISODIC_BLOCK_TEXT_CHARS

    total = 0
    for row in rows:
        text = row.get("text", "")
        if isinstance(text, str):
            total += len(text[:EPISODIC_BLOCK_TEXT_CHARS])
    return total


def build_outcome(
    *,
    baseline: Sequence[Mapping[str, Any]],
    injected: Sequence[Mapping[str, Any]],
    trace: Mapping[str, Any],
    store: str | None = None,
    unasked: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Both arms of one turn as the fields the row and the publish hook share.

    ``store`` lets the strip's id popover look ids up in the right store; ``None``
    reads as the default store on the wire.

    *unasked* is the baseline rows the oracle was never offered; they become
    ``unasked_keys``, so a reader can tell them apart from what Jev kept.

    The lists are ``baseline_keys`` and ``jev_keys``, not ``baseline`` and ``jev``:
    the skill strip's reader keys on those two names and would render this record
    as a skill selection.

    ``agree`` is SET equality: an order difference is not a disagreement.

    A row with no readable id is left out of BOTH key lists (the strip's reader
    refuses an empty name, which would cost the whole receipt) but stays in both
    arms, so ``chars_saved`` stays exact.
    """
    baseline_keys = [key for key in (key_of(row) for row in baseline) if key]
    jev_keys = [key for key in (key_of(row) for row in injected) if key]
    # Both arms, from the same rows at the same moment: before redaction and before
    # bounding. That is what makes the difference attributable to the DECISION -- see
    # the accounting section in this module's docstring.
    baseline_chars = injected_chars(baseline)
    jev_chars = injected_chars(injected)
    return {
        "turn_id": trace.get("turn_id"),
        "store": store,
        "baseline_keys": baseline_keys,
        "jev_keys": jev_keys,
        "unasked_keys": [key for key in (key_of(row) for row in unasked) if key],
        "agree": set(baseline_keys) == set(jev_keys),
        "p": trace.get("p"),
        # Non-negative by construction: the point only ever removes, so a negative
        # saving would be a bug made visible rather than a measurement.
        "chars_saved": max(0, baseline_chars - jev_chars),
        # Both sides kept, so a reader of the row can check the subtraction and a
        # later pass cannot re-derive the saving against a different basis.
        "baseline_chars": baseline_chars,
        "jev_chars": jev_chars,
        "candidates": trace.get("candidates"),
        "message_chars": trace.get("message_chars"),
    }


def _bounded_omitted(outcome: Mapping[str, Any], delivered: Sequence[Mapping[str, Any]]) -> int:
    """How many of ``jev_keys`` the response budget removed after the decision.

    ``bound_recall_payload`` runs after the point and holds the response to a
    transport budget: it clips the largest text and, once there is no text left to
    clip, drops whole rows off the tail. Multibyte content reaches that budget on an
    ordinary query, because the same text is counted in the evidence, again in the
    model-facing context and again through JSON escaping.

    Counted rather than folded in. ``jev_keys`` stays the decision's own output and
    this is a second number beside it, so "Jev kept 3" and "1 did not fit" together
    say what shipped and each part stays attributable to whoever removed it. A kept
    count quietly narrowed to the delivered set is what stops the arithmetic closing.
    """
    shipped = {key for key in (key_of(row) for row in delivered) if key}
    return sum(1 for key in (outcome.get("jev_keys") or []) if key not in shipped)


def _request_abandoned() -> bool:
    """Has the request this decision ran inside already given up?

    Read HERE rather than at the call site, which is the whole point of the funnel.
    ``memory_recall_deadline`` bounds the recall route with ``asyncio.wait_for``, and
    a cancellation is delivered only where the coroutine yields -- the ``to_thread``
    hand-off that reaches this module. The work is on an executor thread by then and a
    running thread does not cancel, so an unguarded write lands a receipt for a recall
    the caller received as ``504 memory_recall_timeout``.

    ``None`` means no deadline is in force -- a caller outside the bounded route --
    which is live rather than abandoned.
    """
    from kiro_crew.embeddings import embedding_work

    work = embedding_work.get()
    return work is not None and work.expired()


def _publish(session_key: str | None, outcome: Mapping[str, Any]) -> bool:
    """Hand *outcome* to :data:`OUTCOMES_MODULE` if this build has one. Never raises.

    Private, and called from exactly one place. A publish reachable on its own is a
    second writer, and the receipt has one: see this module's docstring.

    Resolved by name at CALL time rather than imported at module scope, because the
    module is optional and a top-level import would make this point unimportable on a
    build without it. The row is passed exactly as it was written, so what the
    dashboard shows and what the log holds cannot drift into two descriptions of one
    turn.
    """
    try:
        try:
            module = importlib.import_module(OUTCOMES_MODULE)
        except ImportError:
            return False
        publish = getattr(module, PUBLISH_ATTR, None)
        if publish is None:
            return False
        publish(session_key, outcome)
        return True
    except Exception:
        logger.debug("memory.recall: could not publish the outcome", exc_info=True)
        return False


def commit_receipt(
    session_key: str | None,
    pending: Sequence[tuple[dict[str, Any], int]],
    *,
    payload: Mapping[str, Any],
) -> bool:
    """The ONE writer: record and publish the receipt for a COMPLETED recall.

    Never raises. Returns whether a row was written, for a test to assert on.

    *payload* is the final (redacted, bounded) response, so no caller can write a
    receipt without it. All guards live here rather than at call sites:

    * an empty *pending* is a refusal; nothing to write;
    * a *payload* with no ``retrieval`` was refused by the bounding walk;
    * :func:`_request_abandoned` reads the deadline the route's ``504`` comes from,
      so a receipt exists exactly when its response does.

    Only the LAST held entry is committed: it is the attempt whose result was
    returned.

    Write and publish failures never cost the recall its answer. The publish
    depends on the write (as in ``skills_select``): a strip without a durable row
    describes a decision no verdict could be filed against.

    :mod:`kiro_crew.decisions.outcomes` keeps one entry per (session, point), so
    the strip shows the turn's MOST RECENT recall; the log keeps a row per call.
    """
    if not pending:
        return False
    retrieval = payload.get("retrieval") if isinstance(payload, Mapping) else None
    if not isinstance(retrieval, Mapping):
        logger.debug("memory.recall: no delivered recall to describe; writing nothing")
        return False
    if _request_abandoned():
        logger.debug("memory.recall: the request was abandoned; writing nothing")
        return False
    outcome, latency_ms = pending[-1]
    delivered = list(retrieval.get("episodes") or [])
    row_fields = dict(outcome)
    omitted = _bounded_omitted(outcome, delivered)
    if omitted:
        row_fields["bounded_omitted"] = omitted
    try:
        row = _log.build_row(
            point=POINT,
            session_key=session_key,
            latency_ms=latency_ms,
            extra=row_fields,
        )
        written = _log.append(row)
    except Exception:
        logger.debug("memory.recall: could not record the outcome row", exc_info=True)
        return False
    if not written:
        logger.debug("memory.recall: outcome row was not written; not publishing it")
        return False
    _publish(session_key, row)
    return True


def keep_hook(
    text: str,
    *,
    session_key: str | None,
    loop: asyncio.AbstractEventLoop | None,
    owner_turn: bool,
    still_watched: Callable[[], bool] | None = None,
    pending: list[tuple[dict[str, Any], int]] | None = None,
    store: str | None = None,
) -> Callable[[list[dict]], list[dict] | None]:
    """A ``keep=`` callable for ``VectorMemoryStore.recall``.

    *store* is the name of the memory store this recall ran against. It is
    threaded onto the outcome so the strip's id popover resolves each id in the
    store it came from; ``None`` reads as the default store on the wire.

    The store owns the candidates and the response; this point owns the question. A
    callable is what keeps the two apart: the store hands over the rows it ranked and
    bounded, applies whatever comes back, and imports nothing from this package.

    *pending* is the caller's outcome list. The hook appends to it rather than recording,
    and the caller commits it with :func:`commit_receipt` once the recall has come back
    -- so a recall the store discards, or one the route never returns, leaves no row and
    no receipt.
    """

    def keep(candidates: list[dict]) -> list[dict] | None:
        return kept_memories(
            candidates,
            text,
            session_key=session_key,
            loop=loop,
            owner_turn=owner_turn,
            still_watched=still_watched,
            pending=pending,
            store=store,
        )

    return keep


def _remaining_budget() -> float:
    """Seconds left for the judge on the request this decision runs inside.

    ``math.inf`` when no deadline is in force (a caller outside the bounded route).

    The deadline is on the ``EmbeddingWork`` from ``run_with_recall_deadline``;
    ``run_in_embed_pool`` uses ``copy_context().run``, so this worker thread sees it.

    ``WAIT_MARGIN_SECS`` is held back for the store and route to finish and
    serialize; waiting to the deadline itself would still end in a ``504``.

    A cancelled work reads as no time left: the answer would reach nobody.
    """
    from kiro_crew.embeddings import embedding_work

    work = embedding_work.get()
    if work is None:
        return math.inf
    if work.cancelled.is_set():
        return 0.0
    return work.deadline - time.monotonic() - WAIT_MARGIN_SECS


def _wait_budget() -> float:
    """How long the caller's thread may wait. ``<= 0`` means "do not ask at all".

    The provider's own budget, clamped into a sane window, then held under the time
    REMAINING on the enclosing request. The remaining budget wins over every other
    bound here, including ``MIN_WAIT_SECS``: a floor that outlasted the deadline
    would be the same overrun in a smaller size.
    """
    budget = _shared_wait_budget(
        margin=WAIT_MARGIN_SECS, floor=MIN_WAIT_SECS, ceiling=MAX_WAIT_SECS
    )
    return min(budget, _remaining_budget())
