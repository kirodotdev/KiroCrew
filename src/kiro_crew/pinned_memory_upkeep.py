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
of left-out pins changes.

The context reading drives warn and last. A chat whose backend reports no reading
counts its turns since the last compaction instead (:data:`FALLBACK_TURNS`).

Each fill's reminders, pin changes and the block's size are kept for the
``pinned_memory`` tool's ``list`` answer, so the agent can read them without
reading any file.

shortcut: the state lives in this process, so a gateway restart starts every chat
on a fresh fill and drops the earlier fills' counts; keep it in the transcript's
metadata line if those counts need to outlive a restart.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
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
#: Finished fills kept per chat, newest last.
_FILLS_KEPT: Final = 10
#: Reminders kept per fill, newest last; the older ones are counted.
_REMINDERS_KEPT: Final = 20
#: Chats kept; the one used longest ago goes first.
_CHATS_KEPT: Final = 2000
#: Only these keys can hold pins (``pinned_memory.chat_binding``).
_PINNABLE_PREFIX: Final = "dashboard:"


@dataclass
class _Fill:
    started: float
    reminders: list[tuple[str, float | None]] = field(default_factory=list)
    #: Reminders given this fill beyond the ones kept.
    omitted: int = 0
    pinned: int = 0
    unpinned: int = 0


@dataclass
class _Chat:
    fill: _Fill
    done: list[_Fill] = field(default_factory=list)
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
    #: The highest reading this fill.
    peak: float | None = None
    #: Whether the context was re-sent since the last reading.
    resent: bool = False


_lock = threading.Lock()
_chats: OrderedDict[str, _Chat] = OrderedDict()


def _chat(key: str) -> _Chat:
    """*key*'s state, made on first use; the caller holds the lock."""
    chat = _chats.get(key)
    if chat is None:
        chat = _chats[key] = _Chat(_Fill(time.time()))
        while len(_chats) > _CHATS_KEPT:
            _chats.popitem(last=False)
    else:
        _chats.move_to_end(key)
    return chat


def _new_fill(chat: _Chat) -> None:
    """End the context fill; the size stages follow the pins, not the context."""
    chat.done = [*chat.done, chat.fill][-_FILLS_KEPT:]
    chat.fill = _Fill(time.time())
    chat.turns = 0
    chat.fired = set()
    chat.peak = None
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

    *pct* is ``None`` when the backend has no reading. A new fill starts on a reading
    back below the warn point after a stage fired (a compaction this module was not
    told of), or on the first reading after a context re-send that is lower than the
    fill's highest (a compaction; a rules edit or a resume does not lower it).
    """
    if not key.startswith(_PINNABLE_PREFIX):
        return
    with _lock:
        chat = _chat(key)
        chat.turns += 1
        chat.had_reading = pct is not None
        if pct is not None:
            shrunk = chat.resent and chat.peak is not None and pct < chat.peak
            if shrunk or (chat.fired and pct < compact_at - warn_margin):
                _new_fill(chat)
            chat.resent = False
            chat.peak = pct if chat.peak is None else max(chat.peak, pct)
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
        if chat is None or not chat.pending:
            return ""
        stage = next(s for s in _PRIORITY if s in chat.pending)
        value = chat.pending[stage]
        chat.pending = {}
        if stage == STAGE_OVER:
            chat.full_given = True
        reading = value if stage in (STAGE_WARN, STAGE_LAST) else None
        chat.fill.reminders.append((stage, reading))
        if len(chat.fill.reminders) > _REMINDERS_KEPT:
            del chat.fill.reminders[0]
            chat.fill.omitted += 1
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
    reading next drops below the fill's highest, or under the warn point, so a rules
    edit at 62% is not counted as a compaction. A chat without one ends it here, the
    only signal it has.
    """
    with _lock:
        chat = _chats.get(key)
        if chat is None:
            return
        chat.told = False
        if chat.had_reading:
            chat.resent = True
        else:
            _new_fill(chat)


def pin_changed(key: str, *, pinned: bool) -> None:
    """Count one pin or unpin of *key* in its current fill."""
    if not key.startswith(_PINNABLE_PREFIX):
        return
    with _lock:
        chat = _chat(key)
        if pinned:
            chat.fill.pinned += 1
        else:
            chat.fill.unpinned += 1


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
        if chat.told:
            return False
        chat.told = True
        return True


def _fill_json(fill: _Fill) -> dict[str, Any]:
    return {
        "started": fill.started,
        "reminders": [{"stage": s, "context_pct": p} for s, p in fill.reminders],
        "omitted": fill.omitted,
        "pinned": fill.pinned,
        "unpinned": fill.unpinned,
    }


def summary(key: str) -> dict[str, Any]:
    """*key*'s block size, its current fill and the finished ones kept, newest first."""
    with _lock:
        chat = _chats.get(key)
        if chat is None:
            return {"chars": None, "current": None, "earlier": []}
        return {
            "chars": chat.chars,
            "current": _fill_json(chat.fill),
            "earlier": [_fill_json(f) for f in reversed(chat.done)],
        }


def reset_for_tests() -> None:
    with _lock:
        _chats.clear()
