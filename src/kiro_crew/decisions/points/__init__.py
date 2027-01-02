"""Business adapters for the Jev decision seam.

``skills.select`` picks the skill a message loads: an exact offered key selects
one, an explicit no-skill answer selects none, and a refusal keeps trigger
matching. ``message.steer`` decides whether a message sent into a RUNNING turn
steers it or queues for the next one, and a refusal takes the steer path the
composer has always defaulted to. ``model.route`` answers how hard a chat turn is
and maps that tier to a model id, and a refusal keeps the model the session was
already on. ``memory.recall`` decides which of the memories vector similarity
recalled are worth their place in the prompt, and a refusal injects the similarity
top-k unchanged. ``work.size`` answers whether a request has parts that can run at
the same time, and a refusal leaves the agent to size it alone. Each adapter's
refusal is the shipped behaviour, never a third outcome.

The core package owns transport, sampling and diagnostic logging.

What lives HERE rather than in one adapter is the prior-conversation read, because
``skills.select`` and ``model.route`` send the same thing under the same ceiling:
the budget comes from ``gate.history_budget_chars`` (the smaller of the config and
the keystone), the rows come from a caller-supplied callable so an unsampled turn
pays for no transcript read, and only ``user`` / ``assistant`` text is ever
projected. A second copy of that walk in the second adapter would be a second
place for the budget to be spent differently, which is the one property the
keystone ceiling exists to make checkable.

:func:`as_text` is here for the same reason at a smaller scale: every function in
this package that coerces an UNTYPED payload before a redactor can scan it --
today ``compaction_keep.redacted`` and ``memory_recall.scrubbed`` -- calls it, and
a second spelling of that coercion would be a second answer to what ``None``
sends.

:func:`runs_a_loop` and :func:`wait_budget` are here because every point that is asked from a
worker thread, or that bounds a run of requests, waits by the same rule.

Nothing here imports an adapter: the shared helpers are below the points, so a
broken adapter cannot make another one unimportable.
"""

from __future__ import annotations

import asyncio
import logging
import math
from typing import Any, Callable, Mapping, Sequence

from kiro_crew import decisions as core
from kiro_crew.credential_cut import MARK, cut_head, cut_tail, without_unread_keys
from kiro_crew.decisions.gate import MAX_UNCLIPPED_SCAN_CHARS
from kiro_crew.decisions.scan_text import readable

logger = logging.getLogger(__name__)

# Skill keys and memory ids must remain exact when passed back to the loader or
# matched against a search result. Drop a key exceeding this bound rather than
# truncating it into a different identifier.
MAX_KEY_CHARS = 120

#: How many prior transcript rows a point will even look at, before the CHAR
#: budget is applied. The budget is what bounds egress; this bounds the READ, so
#: a long conversation cannot turn one decision into a full-file scan. It is the
#: value the caller passes to ``conversation_log.recent``, which serves a slice
#: this small from a tail read rather than a whole-file parse.
MAX_HISTORY_MESSAGES = 20

#: The two roles a prior turn may carry. Tool output is not conversation and is
#: not sent: it is the largest and least selective text in a transcript, and it
#: routinely quotes files the message itself never mentioned.
HISTORY_ROLES = frozenset({"user", "assistant"})

#: Of a message cut to its cap, the share kept from its start; the rest is its end. A
#: message that opens with a paste (a log, a diff) puts the ask after it, and a cut that
#: keeps only the start sends the paste and drops the ask.
MESSAGE_HEAD_SHARE = 0.75

#: Stands between the start and the end of a cut message, so the model reads that text
#: was left out there. The same join ``compaction_keep.head_tail`` puts in a turn.
MESSAGE_JOIN = " " + MARK + " "


def clip_message(text: str | None, limit: int) -> str:
    """*text* in at most *limit* characters: itself when it fits, else its start and its
    end with :data:`MESSAGE_JOIN` between them.

    Both cuts are ``credential_cut``'s, so neither keeps part of a key: the start is
    ``cut_head`` and the end ``cut_tail``. The end gets whatever room the start leaves,
    so a start cut short before a key gives its room to the end. A *limit* with no room
    for the join keeps the start alone.

    A run escaped too deep to read is left out first (``scan_text.readable``), so neither
    cut can end inside one.

    ``cut_tail`` reads all the text it is given. A message longer than the gate reads
    (``gate.MAX_UNCLIPPED_SCAN_CHARS``) is refused unsent, so only that much of its end is
    read.
    """
    text = readable(text or "")
    if len(text) <= limit:
        return text
    if limit <= len(MESSAGE_JOIN):
        return cut_head(text, limit)
    room = min(int(limit * MESSAGE_HEAD_SHARE), limit - len(MESSAGE_JOIN))
    head = cut_head(text, room).removesuffix(MARK)
    end = text[-MAX_UNCLIPPED_SCAN_CHARS:]
    return head + MESSAGE_JOIN + cut_tail(end, limit - len(head) - len(MESSAGE_JOIN))


#: The shortest excerpt of the current message a trimmed request still sends. A
#: request this short that still outlasts the wait is left to the gate's skip.
MIN_MESSAGE_CHARS = 250


def trim_plan(
    history_rows: int, message_chars: int, *, menu: int = 0, menu_floor: int = 1
) -> list[tuple[int, int, int]]:
    """``(history rows, menu rows, message chars)`` kept at each rung, least trimmed first.

    The order a point gives up its request in when a local model's measured cost
    says the whole of it outlasts the wait (``prompt_budget.fit_prompt``): prior turns
    first, oldest first, because the message alone is what the shipped default
    sends; then the menu's tail, which is its lowest-scoring rows, down to
    *menu_floor*; then the message, halved and last cut to :data:`MIN_MESSAGE_CHARS`.
    *history_rows* is a count of rows held newest first, so keeping ``k`` keeps
    the newest ``k``. Rung 0 is the request untrimmed.
    """
    menu = max(0, menu)
    floor = min(menu, max(0, menu_floor))
    plan = [(kept, menu, message_chars) for kept in range(max(0, history_rows), -1, -1)]
    plan += [(0, rows, message_chars) for rows in range(menu - 1, floor - 1, -1)]
    size = message_chars
    while size // 2 >= MIN_MESSAGE_CHARS:
        size //= 2
        plan.append((0, floor, size))
    if size > MIN_MESSAGE_CHARS:
        plan.append((0, floor, MIN_MESSAGE_CHARS))
    return plan


def message_at(text: str, chars: int, whole: int) -> str:
    """*text* as a rung that keeps *chars* of it sends it.

    *text* itself at *whole* or more, so rung 0 is the point's own clip. A shorter
    rung is :func:`clip_message`, which never sends part of a key.
    """
    return text if chars >= whole else clip_message(text, chars)


def history_chars(rows: Sequence[Mapping[str, Any]]) -> int:
    """Characters of prior-turn text in *rows*, the ``history_chars`` a row records."""
    return sum(len(str(row.get("text", ""))) for row in rows)


def as_text(text: object) -> str:
    """*text* as a string, with ``None`` reading as empty rather than ``"None"``.

    Every function in this package that hands an UNTYPED payload to a redactor
    calls this -- today ``compaction_keep.redacted`` and ``memory_recall.scrubbed``,
    each annotating its text ``object`` because a provider payload or a tool input
    is whatever the caller had. A bare
    ``str()`` would turn an absent field into the four characters ``None`` and put
    them on the wire.

    ``message_steer.redacted`` cleans text the same way and is deliberately NOT a
    caller: it annotates ``str``, because its own walk drops a row whose content
    is not a string before any of it reaches a redactor.

    A ``str`` is returned unchanged rather than re-stringified, so a ``str``
    subclass survives the call as itself.
    """
    if isinstance(text, str):
        return text
    if text is None:
        return ""
    return str(text)


def runs_a_loop() -> bool:
    """Whether the calling thread is itself running an event loop.

    Positive identity, not a probe of the target loop: blocking this thread on a
    cross-thread future is only safe when this thread has no loop of its own to
    starve, and that holds for the executor worker production actually uses.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def wait_budget(*, margin: float, floor: float, ceiling: float) -> float:
    """How long a point may wait: the provider's own budget plus *margin*, clamped.

    *floor* is the answer for a budget that cannot be read or is not finite. Never raises.
    """
    try:
        budget = float(core.timeout_secs()) + margin
    except Exception:
        logger.debug("decisions: provider budget unreadable", exc_info=True)
        return floor
    if not math.isfinite(budget):
        return floor
    return min(max(budget, floor), ceiling)


def history_budget() -> int:
    """``decisions.history_budget_chars`` under the keystone ceiling, or 0.

    0 is the fail-closed direction: it sends the message alone, which is exactly
    what the seam did before prior turns were part of any state.
    """
    try:
        return max(0, int(core.history_budget_chars()))
    except Exception:
        logger.debug("decisions: history budget unreadable", exc_info=True)
        return 0


def prior_turns(
    history_source: Callable[[], Sequence[Mapping[str, Any]]] | None,
) -> list[Mapping[str, Any]]:
    """The caller's prior turns, or an empty list. Never raises.

    Called only after the gates, so a transcript read is paid on the sampled
    turns and nowhere else. A source that raises reads as no history rather than
    as a failed decision: prior turns make the question better, they are not
    what makes it answerable.
    """
    if history_source is None:
        return []
    try:
        return list(history_source() or [])
    except Exception:
        logger.debug("decisions: prior turns unreadable", exc_info=True)
        return []


def build_history(
    history: Sequence[Mapping[str, Any]] | None,
    text: str = "",
    *,
    history_budget_chars: int | None = None,
    trace: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Prior turns as ``[{role, text}]``, newest FIRST, inside the char budget.

    Newest first because that is the order the budget spends in: the turn just
    before this message is the one worth a request, and the oldest reachable turn
    is the one a small budget should drop. Walking from the newest end is also
    what makes the truncation land on the LAST entry admitted rather than on the
    most useful one.

    Only ``user`` and ``assistant`` rows (:data:`HISTORY_ROLES`) are read, so no
    tool output leaves the machine. A row whose text equals *text* is skipped: the
    current turn may already be flushed to the transcript, and the caller drops it
    with ``exclude_last_n``, but a caller that does not must not send the message
    twice.

    *trace* receives ``history_chars`` (the characters actually admitted) and
    ``truncated`` (how many entries were clipped to fit -- at most one, since the
    clip stops the walk). Both are filled even when nothing is admitted, which
    is what makes "no history was reachable" a row that says ``history_chars=0``
    rather than a row missing a field.

    The clip is ``credential_cut.cut_head``: a user turn is stored unredacted, so a key
    in it is sent whole, and the gate refuses the request, or not at all. One the gate
    would not read behind the quotes of a JSON field (a command that starts the turn) is
    replaced (``without_unread_keys``).
    """
    budget = history_budget() if history_budget_chars is None else max(0, int(history_budget_chars))
    rows: list[dict[str, str]] = []
    spent = 0
    truncated = 0
    for entry in reversed(list(history or [])):
        if spent >= budget:
            break
        if not isinstance(entry, Mapping):
            continue
        role = str(entry.get("role", "") or "")
        if role not in HISTORY_ROLES:
            continue
        content = entry.get("content", "")
        if not isinstance(content, str) or not content:
            continue
        if content == text:
            continue
        room = budget - spent
        if len(content) > room:
            # The cut can end short of the budget (before a key), and the walk still
            # stops here, so no older turn is cut as well.
            rows.append({"role": role, "text": without_unread_keys(cut_head(content, room))})
            spent += len(rows[-1]["text"])
            truncated += 1
            break
        rows.append({"role": role, "text": without_unread_keys(content)})
        spent += len(rows[-1]["text"])
    if trace is not None:
        trace["history_chars"] = spent
        trace["truncated"] = truncated
    return rows
