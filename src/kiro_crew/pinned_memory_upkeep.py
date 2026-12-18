"""Remind a chat's agent to tend its pinned memory as the context and the pins fill.

A compaction keeps a chat's pinned memory and drops most of the rest, but nothing
asked the agent to pin before that happened, or to tidy the pins once they grew.
With ``memory.pinned_memory`` on, a chat's agent gets one line on its next turn at
these points; nothing extra runs, and nothing is shown to the person:

- **warn**: the context reaches the warn point, one ``CONTEXT_WARN_MARGIN_PCT``
  below the chat's compaction point (60% by default);
- **last**: halfway from there to the compaction point (65% by default);
- **full**: the pinned memories reach :data:`FULL_SHARE` of the 30,000 characters
  one block sends (``pinned_memory.HARD_CHARS``);
- **over**: they pass it, so the size guard leaves the oldest pins out of the next
  send; the line names them.

warn and last fire at most once per fill, and a compaction starts a new fill. full
fires once each time the pins rise to the share again, and over each time the set
of left-out pins changes. A line in a prompt the backend did not keep is given again
(:func:`settle`); a build that outlives its stopped turn gives none (:func:`building`).

The context reading drives warn and last. A chat whose backend reports no reading
counts its turns in a row without one instead (:data:`FALLBACK_TURNS`).

The block's size at the last measure is kept for the ``pinned_memory`` tool's
``list`` answer.

shortcut: the state lives in this process, so a gateway restart starts every chat
on a fresh fill; keep it in the transcript's metadata line if a fill needs to
outlive a restart.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Final

logger = logging.getLogger(__name__)

STAGE_WARN: Final = "warn"
STAGE_LAST: Final = "last"
STAGE_FULL: Final = "full"
STAGE_OVER: Final = "over"
#: Which armed reminder wins when two are due on one turn.
_PRIORITY: Final = (STAGE_OVER, STAGE_FULL, STAGE_LAST, STAGE_WARN)
#: Turns since the last compaction at which a chat with no context reading is taken
#: to be at each context stage.
FALLBACK_TURNS: Final = {STAGE_WARN: 40, STAGE_LAST: 60}
#: The share of ``HARD_CHARS`` at which the agent is asked to tidy. 24,000 of 30,000
#: leaves 6,000 characters, about 13 pins of the ~450 characters seen in real use, so
#: the agent has several turns to tidy before anything is left out; and one pass that
#: merges overlaps and shortens long pins frees about a fifth, which brings the set
#: back under this share instead of asking again on the next pin.
FULL_SHARE: Final = 0.8
_PREFIX: Final = "[Kiro Crew pinned memory] "
#: The line each stage gives. Agent-facing: one plain sentence.
_LINES: Final = {
    STAGE_WARN: (
        "This chat's context is filling up and will be compacted soon: pin what this "
        "chat must keep, unpin what no longer applies, and update your notes if you "
        "keep any."
    ),
    STAGE_FULL: (
        "This chat's pins are near the {total:,} characters one block sends, so tidy "
        "them now: merge pins that overlap, rewrite long ones shorter, and unpin what "
        "no longer applies."
    ),
    STAGE_OVER: (
        "This chat's pins are over the {total:,} characters one block sends, so these "
        "({names}) stay pinned but are left out of the next send until you tidy: merge "
        "pins that overlap, rewrite long ones shorter, and unpin what no longer "
        "applies."
    ),
}
_LINES[STAGE_LAST] = _LINES[STAGE_WARN]
#: Left-out pins the over line names; the rest are counted.
_NAMED: Final = 10
#: Chats kept; the one used longest ago goes first.
_CHATS_KEPT: Final = 2000
#: Only these keys can hold pins (``pinned_memory.chat_binding``).
_PINNABLE_PREFIX: Final = "dashboard:"


@dataclass
class _Chat:
    turns: int = 0
    #: Context stages given this fill.
    fired: set[str] = field(default_factory=set)
    #: Armed reminders by stage, with the reading or the left-out ids they carry.
    pending: dict[str, Any] = field(default_factory=dict)
    #: The block's size at the last measure, and whether full was given since the
    #: pins last dropped under the share.
    chars: int | None = None
    full_given: bool = False
    #: The left-out ids the last over line named.
    left_out: tuple[str, ...] = ()
    #: Whether an agent prompt this process built for the chat carried the
    #: ``pinned_memory`` line (``context_assembly.sections.PINNED_MEMORY_LINE``).
    told: bool = False
    #: Whether the last turn had a context reading.
    had_reading: bool = False
    #: What the current turn's build gave that :func:`settle` has not settled yet: the
    #: reminder's ``(stage, value, full_given before it)``, and whether the intro was.
    given: tuple[str, Any, bool] | None = None
    intro_given: bool = False
    #: The build :func:`building` opened last that :func:`settle` has not closed.
    build: object | None = None


_lock = threading.Lock()
_chats: OrderedDict[str, _Chat] = OrderedDict()
#: The build running in this context, which a pool thread sees in the context it copies.
_open_build: ContextVar[object | None] = ContextVar("pinned_upkeep_build", default=None)


def _chat(key: str) -> _Chat:
    """*key*'s state, made on first use; the caller holds the lock."""
    chat = _chats.get(key)
    if chat is None:
        chat = _chats[key] = _Chat()
        while len(_chats) > _CHATS_KEPT:
            _chats.popitem(last=False)
    else:
        _chats.move_to_end(key)
    return chat


@contextmanager
def building(key: str) -> Iterator[None]:
    """Open a turn's build for *key*; once :func:`settle` closes it (a Stop while the
    prompt is built), it gives no intro or line, since that prompt is never sent."""
    token = object()
    if key.startswith(_PINNABLE_PREFIX):
        with _lock:
            _chat(key).build = token
    reset = _open_build.set(token)
    try:
        yield
    finally:
        _open_build.reset(reset)


def _closed(chat: _Chat) -> bool:
    """Whether the build running here was settled or replaced; the caller holds the lock."""
    token = _open_build.get()
    return token is not None and chat.build is not token


def _new_fill(chat: _Chat) -> None:
    """End the context fill; the size stages follow the pins, not the context."""
    chat.turns = 0
    chat.fired = set()
    chat.pending.pop(STAGE_WARN, None)
    chat.pending.pop(STAGE_LAST, None)


def stage_for(pct: float | None, compact_at: float, warn_margin: float, turns: int) -> str | None:
    """The context stage a turn ends at: by the reading when there is one, else by *turns*."""
    if pct is None:
        if turns >= FALLBACK_TURNS[STAGE_LAST]:
            return STAGE_LAST
        return STAGE_WARN if turns >= FALLBACK_TURNS[STAGE_WARN] else None
    warn_at = compact_at - warn_margin
    if warn_at <= 0:
        return None
    if pct >= warn_at + warn_margin / 2:
        return STAGE_LAST
    return STAGE_WARN if pct >= warn_at else None


def observe(key: str, pct: float | None, compact_at: float, warn_margin: float) -> None:
    """Record the reading a turn of *key* ended at; arm the stage it reached once.

    *pct* is ``None`` when the backend has no reading. A reading back below the warn
    point after a stage fired means a compaction this module was not told of, so a
    new fill starts.
    """
    if not key.startswith(_PINNABLE_PREFIX):
        return
    with _lock:
        chat = _chat(key)
        # The turn fallback counts only turns in a row with no reading, so a chat
        # that has readings is not told it is filling up after one turn without.
        chat.turns = chat.turns + 1 if pct is None else 0
        chat.had_reading = pct is not None
        if pct is not None and chat.fired and pct < compact_at - warn_margin:
            _new_fill(chat)
        stage = stage_for(pct, compact_at, warn_margin, chat.turns)
        if stage is None or stage in chat.fired:
            return
        # A chat that reaches the last stage first gets that one reminder only.
        chat.fired |= {STAGE_WARN, stage}
        chat.pending.pop(STAGE_WARN, None)
        chat.pending[stage] = pct


def measured(key: str, chars: int, left_out: Sequence[str], total: int) -> None:
    """Record the pinned block's size *chars* against *total*, and the pins it leaves out.

    *left_out* are the ids the size guard leaves out of a send, in pin order.
    """
    if not key.startswith(_PINNABLE_PREFIX):
        return
    with _lock:
        chat = _chat(key)
        chat.chars = chars
        ids = tuple(left_out)
        if ids:
            if ids != chat.left_out:
                chat.pending[STAGE_OVER] = (ids, total)
        else:
            chat.pending.pop(STAGE_OVER, None)
        chat.left_out = ids
        if chars < FULL_SHARE * total:
            chat.full_given = False
            chat.pending.pop(STAGE_FULL, None)
        elif not chat.full_given and not ids:
            chat.full_given = True
            chat.pending[STAGE_FULL] = total


def take(key: str) -> str:
    """The one reminder line for *key*'s next turn; ``""`` when none is armed.

    The most urgent armed stage is given and every other armed one is dropped: one
    line a turn, and each line already asks for everything the others would.
    """
    with _lock:
        chat = _chats.get(key)
        if chat is None or not chat.pending or _closed(chat):
            return ""
        stage = next(s for s in _PRIORITY if s in chat.pending)
        value = chat.pending[stage]
        chat.given = (stage, value, chat.full_given)
        chat.pending = {}
        if stage == STAGE_OVER:
            chat.full_given = True
    if stage == STAGE_OVER:
        ids, total = value
        names = ", ".join(ids[:_NAMED]) + (
            f" and {len(ids) - _NAMED} more" if len(ids) > _NAMED else ""
        )
        text = _LINES[stage].format(total=total, names=names)
    elif stage == STAGE_FULL:
        text = _LINES[stage].format(total=value)
    else:
        text = _LINES[stage]
    logger.info("pinned memory upkeep: reminded %s at the %s stage", key, stage)
    return _PREFIX + text


def drop(key: str) -> None:
    """Withhold *key*'s armed reminders: this turn cannot carry one.

    A dropped context stage is not spent: the next context reading arms it again if
    the condition still holds. A size reminder (full, over) stays armed for the next
    turn that can carry it, because no turn re-measures the pins; a pin, an unpin or a
    send that brings them back under the share clears it.
    """
    with _lock:
        chat = _chats.get(key)
        if chat is None:
            return
        for stage in (STAGE_WARN, STAGE_LAST):
            if stage in chat.pending:
                chat.fired.discard(stage)
        if STAGE_LAST in chat.pending:
            chat.fired.discard(STAGE_WARN)
        chat.pending.pop(STAGE_WARN, None)
        chat.pending.pop(STAGE_LAST, None)


def rebuilt(key: str) -> None:
    """*key*'s turn re-sends its context: after a compaction, a rules edit or a resume.

    The chat is told again: a prompt that carries the line marks it told in the same
    turn, and one that does not (a custom agent's) gets the intro on the next turn. A
    chat with a context reading keeps its fill, which :func:`observe` ends when the
    reading drops under the warn point, so a rules edit at 62% is not counted as a
    compaction. A chat without one ends it here, the only signal it has.
    """
    with _lock:
        chat = _chats.get(key)
        if chat is None:
            return
        chat.told = False
        if not chat.had_reading:
            _new_fill(chat)


def told(key: str) -> None:
    """An agent prompt for *key* carried the ``pinned_memory`` line."""
    if not key.startswith(_PINNABLE_PREFIX):
        return
    with _lock:
        _chat(key).told = True


def has_work(key: str) -> bool:
    """Whether *key*'s next turn has an intro or a reminder to give."""
    if not key.startswith(_PINNABLE_PREFIX):
        return False
    with _lock:
        chat = _chats.get(key)
        return chat is None or not chat.told or bool(chat.pending)


def intro_due(key: str) -> bool:
    """Whether *key*'s next turn carries the ``pinned_memory`` line, once.

    True for a chat no agent prompt built in this process told: one that started
    before the switch went on, or before this gateway started (its resumed prompt
    was built by an earlier process). The caller checks the switch is on.
    """
    if not key.startswith(_PINNABLE_PREFIX):
        return False
    with _lock:
        chat = _chat(key)
        if chat.told or _closed(chat):
            return False
        chat.told = True
        chat.intro_given = True
        return True


def settle(key: str, kept: bool) -> None:
    """Settle what this turn's build gave *key*: spent when the backend *kept* the prompt.

    A prompt the backend did not keep (the caller's verdict: a Stop, an error before
    any output, an empty answer that did no work) never reached the agent, so its intro
    is owed again and its reminder is armed again while its condition holds: the stage
    still fired in this fill, the same pins left out, or the pins still at the share.
    One whose condition ended since is not. Settling closes the turn's build.
    """
    with _lock:
        chat = _chats.get(key)
        if chat is None:
            return
        given, intro = chat.given, chat.intro_given
        chat.given, chat.intro_given, chat.build = None, False, None
        if kept:
            return
        if intro:
            chat.told = False
        if given is None:
            return
        stage, value, full_given = given
        if stage == STAGE_OVER:
            if chat.left_out == value[0]:
                chat.pending[STAGE_OVER] = value
                chat.full_given = full_given
        elif stage == STAGE_FULL:
            if chat.full_given and not chat.left_out:
                chat.pending.setdefault(STAGE_FULL, value)
        elif stage in chat.fired:
            chat.pending.setdefault(stage, value)


def block_chars(key: str) -> int | None:
    """*key*'s pinned block size at the last measure; ``None`` before the first."""
    with _lock:
        chat = _chats.get(key)
        return None if chat is None else chat.chars


def reset_for_tests() -> None:
    with _lock:
        _chats.clear()
