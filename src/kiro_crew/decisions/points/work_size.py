"""``work.size``: does this request have parts that can run at the same time?

A session that gets a request decides whether to hand parts of it out (to
sub-agents, or to a conductor's workers) and how many. The shipped behaviour is that
the agent sizes the request by itself, under the rule that stands above every request
(``context_assembly.sizing.SIZE_FIRST_GUIDANCE``). This point asks the decision model
for the size first, and a clear answer becomes one line above the request
(``sizing.size_line``).

A first read, never an action
-----------------------------
Nothing is started, refused or capped on this answer. The model reads the words of
the request and none of the work behind them, so the line tells the agent to look at
the work and to go by what it finds. How MANY parts there are is left to the agent
for the same reason: a request seldom says it, and a 4B model named the right number
for 3 of 12 requests it had rightly called several parts.

Two bars, and silence between them
----------------------------------
:data:`SPLIT_MIN_P` and :data:`WHOLE_MAX_P` bound the probability of "several parts".
Between them the model is not sure, and an unsure line would pull the agent one way for
no reason, so there is none. Both are CONSTANTS rather than settings: they are the
meaning of the answer.

Which turns are asked about
---------------------------
Every turn with words that somebody wrote as a request and that can hand part of it out:
a chat message, a cron job's prompt, a webhook, a task's step, a conductor's or a Bot's
message, a worker's seed (``sizing`` picks them). A sub-agent's task is not:
it is one argument of a tool call, which is a consent scope of its own
(``tool_args``), and it is one part of a split already made.

A person waits for it a moment at most
--------------------------------------
The answer is waited for before the message is sent, and a person in front of the chat
waits with it. So a turn that may have one is held for at most :data:`PERSON_WAIT_SECS`, and
a model that declares a slower typical answer is not asked at all on it: the wait would buy
nothing. Where nobody waits (a job, a worker's seed) any model is asked, for as long as its
own budget.

Each wait keeps one of the threads every message is built on (``run_in_embed_pool``), so at
most :data:`WAITS_AT_ONCE` turns wait at the same time, whoever sent them. The agent sizes
the others, as it does without a model.

Everything is a refusal back to the agent's own judgement
---------------------------------------------------------
:func:`estimate` returns ``None`` when the seam is off, the session is not sampled,
the message is too short to size, the model is too slow for a person who waits, enough
turns wait already, the answer is unsure, the call failed or its time ran out.
A caller needs no try/except and no feature check of its own.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import threading
from typing import Any, Callable, Iterator, Mapping, Sequence

from kiro_crew import decisions as core
from kiro_crew.decision_thresholds import PICK_P_MIN
from kiro_crew.decisions.gate import capabilities
from kiro_crew.decisions.points import (
    build_history,
    clip_message,
    history_budget,
    prior_turns,
    runs_a_loop,
    wait_budget,
)
from kiro_crew.decisions.types import Answer, Choice, Question
from kiro_crew.subagent_persistence import SUBAGENT_CONVERSATION_PREFIX

logger = logging.getLogger(__name__)

POINT = "work.size"

#: The question's id, and therefore the key the answer arrives under.
QUESTION_ID = "size"

#: The three sizes, in the order the question offers them. Only the last one splits.
SMALL = "small"
ONE_LINE = "one line"
PARTS = "several parts"
SIZES: tuple[str, ...] = (SMALL, ONE_LINE, PARTS)

#: One sentence per size, sent as part of the question. They describe the WORK and name
#: no helper and no number of them: how the work is handed out is the agent's to decide.
SIZE_DESCRIPTIONS: dict[str, str] = {
    SMALL: (
        "A question, a lookup, a command or two to run, or a small change: done in a "
        "few minutes."
    ),
    ONE_LINE: (
        "Longer work that one person does step by step, where each step needs the one "
        "before: one bug to find and fix, one feature or function, one document, one "
        "release."
    ),
    PARTS: (
        "Longer work made of separate jobs that different people could do at the same "
        "time, each for several minutes, without waiting for each other or editing the "
        "same file: several documents, modules, topics or unrelated bugs."
    ),
}

#: What :func:`estimate` answers with: hand the parts out together, or do not split.
SPLIT = "split"
WHOLE = "whole"

#: At or above this probability of :data:`PARTS`, the request reads as several parts. It is
#: the bar every Choice pick has to carry.
SPLIT_MIN_P = PICK_P_MIN
#: At or below this one it reads as one piece of work.
WHOLE_MAX_P = 0.15

MAX_MESSAGE_CHARS = 2000

#: A shorter message ("ok", "go ahead", "继续") says nothing about the size of the work
#: it approves, so it is not worth a request.
MIN_MESSAGE_CHARS = 12

#: Scheduling slack added to the provider budget, as ``skills.select`` adds it.
WAIT_MARGIN_SECS = 0.5
#: Floor and ceiling on the wait, whatever the config says. The ceiling is the slowest
#: local preset's own budget with the slack.
MIN_WAIT_SECS = 0.25
MAX_WAIT_SECS = 5.5
#: The ceiling where a person may wait, and the slowest typical answer
#: (``Capabilities.latency_ms``) that is worth asking for then.
PERSON_WAIT_SECS = 1.5
#: How many turns may wait for an answer at the same time: the one that a local server, which
#: takes one request at a time, is answering, and the next in its line.
WAITS_AT_ONCE = 2
_WAITS = threading.BoundedSemaphore(WAITS_AT_ONCE)


def estimate(
    text: str,
    *,
    session_key: str | None,
    loop: asyncio.AbstractEventLoop | None,
    person_waits: bool,
    history_source: Callable[[], Sequence[Mapping[str, Any]]] | None = None,
) -> str | None:
    """:data:`SPLIT`, :data:`WHOLE`, or ``None`` to leave the size to the agent.

    Runs on the CALLER's thread, which in production is an executor worker
    (``ContextBuilder.build_message``), and waits for a coroutine on *loop* for a bounded
    time. It refuses when that loop cannot run it or when this thread runs a loop of its
    own. *history_source* is called only when the history budget is above 0.

    A wait that runs out cancels the future and its answer is never read again, so a late
    one cannot change the message that was built without it.
    """
    try:
        if loop is None or loop.is_closed() or not loop.is_running() or runs_a_loop():
            return None
        if not _worth_asking(text, session_key):
            return None
        if not core.is_enabled(POINT, session_key=session_key):
            return None
        if person_waits and not _answers_while_a_person_waits():
            return None
        with _may_wait() as allowed:
            if not allowed:
                return None
            budget = history_budget()
            history = prior_turns(history_source) if budget > 0 else []
            coro = ask(text, session_key=session_key, history=history, history_budget_chars=budget)
            try:
                future = asyncio.run_coroutine_threadsafe(coro, loop)
            except BaseException:
                # Never scheduled, so nothing else closes it.
                coro.close()
                raise
            try:
                return future.result(
                    timeout=wait_budget(
                        margin=WAIT_MARGIN_SECS,
                        floor=MIN_WAIT_SECS,
                        ceiling=PERSON_WAIT_SECS if person_waits else MAX_WAIT_SECS,
                    )
                )
            except (concurrent.futures.TimeoutError, concurrent.futures.CancelledError):
                future.cancel()
                return None
    except Exception:
        # This sits on the path that builds every message: it may cost an estimate and
        # must never cost a turn.
        logger.debug("work.size: leaving the size to the agent", exc_info=True)
        return None


async def ask(
    text: str,
    *,
    session_key: str | None = None,
    history: Sequence[Mapping[str, Any]] | None = None,
    history_budget_chars: int | None = None,
) -> str | None:
    """Ask the decision model for the size of *text*. Runs on the event loop."""
    trace: dict[str, Any] = {}
    rows = build_history(history, text, history_budget_chars=history_budget_chars, trace=trace)
    answers = await core.decide(
        POINT,
        build_state(text, rows),
        questions(),
        session_key=session_key,
        extra=trace,
        unclipped=text,
    )
    return read_answer(answers)


def _worth_asking(text: str, session_key: str | None) -> bool:
    """Whether *text* can be sized and may be sent: not a sub-agent's task, not a word or two."""
    if not session_key or session_key.startswith(SUBAGENT_CONVERSATION_PREFIX):
        return False
    return len(text.strip()) >= MIN_MESSAGE_CHARS


@contextlib.contextmanager
def _may_wait() -> Iterator[bool]:
    """Whether this turn is one of the :data:`WAITS_AT_ONCE` that may wait, while it does."""
    allowed = _WAITS.acquire(blocking=False)
    try:
        yield allowed
    finally:
        if allowed:
            _WAITS.release()


def _answers_while_a_person_waits() -> bool:
    """Whether the provider's declared typical answer fits :data:`PERSON_WAIT_SECS`."""
    caps = capabilities()
    return caps is None or caps.latency_ms <= PERSON_WAIT_SECS * 1000


def questions() -> list[Question]:
    """The one question, with each size's description as its option's rubric."""
    return [
        Choice(
            QUESTION_ID,
            "What kind of work does this request ask for?",
            options=list(SIZES),
            criteria=dict(SIZE_DESCRIPTIONS),
        )
    ]


def build_state(text: str, history_rows: Sequence[Mapping[str, str]] = ()) -> dict[str, Any]:
    """The state sent: this message, and ``history`` only when there are prior turns."""
    state: dict[str, Any] = {"message": clip_message(text, MAX_MESSAGE_CHARS)}
    if history_rows:
        state["history"] = [dict(row) for row in history_rows]
    return state


def read_answer(answers: Any) -> str | None:
    """What *answers* says about the size, or ``None`` when it is unsure or unusable."""
    if not isinstance(answers, dict):
        return None
    answer = answers.get(QUESTION_ID)
    if not isinstance(answer, Answer) or answer.value not in SIZES:
        return None
    p = _p_parts(answer)
    if p >= SPLIT_MIN_P:
        return SPLIT
    if p <= WHOLE_MAX_P:
        return WHOLE
    return None


def _p_parts(answer: Answer) -> float:
    """The probability of :data:`PARTS`.

    Read off the whole distribution, because two of the three sizes mean "do not split"
    and share its rest. A provider that gives none leaves the chosen option's own number.
    When that option is another one, :data:`PARTS` has at most what it leaves over, and
    never more than the option that was chosen over it.
    """
    if answer.probabilities is not None and len(answer.probabilities) == len(SIZES):
        return float(answer.probabilities[SIZES.index(PARTS)])
    chosen = float(answer.p)
    return chosen if answer.value == PARTS else min(chosen, 1.0 - chosen)
