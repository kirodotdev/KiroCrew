"""Whether a decision card's answer reached its Bot: the evidence a ``sending`` card settles on.

:mod:`kiro_crew.dashboard.decision_cards` reads it before it finishes a ``sending``
card (:func:`~kiro_crew.dashboard.decision_cards.settle_sending`) and before it takes a
second answer to a card an old store copy brought back open.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_ID_META_KEY as CARD_ID_META_KEY,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_OPEN_META_KEY as CARD_OPEN_META_KEY,
)

logger = logging.getLogger(__name__)


def _row_epoch(row: dict[str, Any]) -> float:
    """A transcript row's ``ts`` as epoch seconds; +inf when it has none that parses."""
    try:
        return datetime.fromisoformat(str(row.get("ts"))).timestamp()
    except (TypeError, ValueError):
        return float("inf")


#: The one ``steerState`` that proves the running turn read a steer
#: (``STEER_STATE_CONSUMED`` in ``dashboard.chat_delivery``, which a test pins this to).
_STEER_TAKEN = "consumed"


def _reached_the_turn(meta: dict[str, Any]) -> bool:
    """Whether the row *meta* belongs to was read by a turn: a turn's own prompt, or a
    steer the running turn consumed.

    A steer still ``written`` may never be read (a turn that ends first requeues it,
    and that entry's own row settles the card); a ``requeued``, ``superseded`` or
    ``retracted`` one was not read. Counting those would finish a card whose answer a
    later Cancel, Stop or sweep then drops, with no card left to answer again.
    """
    return meta.get("steer") is not True or meta.get("steerState") == _STEER_TAKEN


def _sent_texts(rec: dict[str, Any]) -> frozenset[str]:
    """Every text an answer to *rec* is stored as: its tag, then one answer's words."""
    from kiro_crew.dashboard.card_send import card_turn_text
    from kiro_crew.decision_cards_tag import decision_turn_tag

    tag = decision_turn_tag(str(rec.get("title") or ""))
    sends = [a.get("send") for a in rec.get("answers") or []] + [rec.get("later_send")]
    return frozenset(card_turn_text(s, tag) for s in sends if isinstance(s, str) and s)


def _answer_on_disk(
    log: Any,
    history_key: str,
    card_id: str,
    since: float,
    open_id: str | None = None,
    *,
    texts: frozenset[str] | None = None,
) -> bool:
    """Whether the transcript *history_key* on disk holds the user row answering *card_id*.

    Blocking: run off the loop. Reads newest first and stops at the first row older
    than *since* (the card's creation), so an old thread is not read whole. When the
    live files run out first, size rotation has archived rows since the card opened,
    and the answer may be among them: the archives are read too.

    A card with an ``open_id`` is told apart by it, not by time, so its cutoff is
    a card's lifetime earlier: a clock that stepped back after the card opened still
    finds the answer under the rows written after it.

    *texts* (:func:`_sent_texts`): the row must read as one of the card's own answers,
    so a row whose words changed on the way (an edit) does not settle it. ``None``
    matches on the ids alone.
    shortcut: a step back of more than ``CARD_TTL_SECS`` still misses it; record the
    answer row's position at reservation if that is ever seen.
    """
    if open_id:
        from kiro_crew.dashboard.decision_cards import CARD_TTL_SECS

        since -= CARD_TTL_SECS

    def consume(rows: Any) -> bool | None:
        """True: found. False: passed *since* without it. None: the rows ran out."""
        for row in rows:
            if not isinstance(row, dict):
                continue
            meta = row.get("meta")
            if (
                row.get("role") == "user"
                and isinstance(meta, dict)
                and meta.get(CARD_ID_META_KEY) == card_id
                # The open it answered: a card the Bot withdrew and opened again under
                # this id is a new one, and an answer to the old one (or a row that
                # names no open) does not settle it. A card with no open_id predates it.
                and meta.get(CARD_OPEN_META_KEY) == open_id
                and _reached_the_turn(meta)
                and (texts is None or row.get("content") in texts)
            ):
                return True
            if _row_epoch(row) < since:
                return False
        return None

    found = log.read_newest_first(history_key, consume, chained=True)
    if found:
        return True
    if log.chain_mid_rotation(history_key):
        # A later member of the chain rotated: its archive is newer than the members
        # before it, so the live files alone are not newest first. Read it all.
        return bool(consume(reversed(log.read_messages_chained_full(history_key))))
    if found is None:
        found = consume(reversed(log.read_rotated_messages_chained(history_key)))
    return bool(found)


async def _landed(state: Any, rec: dict[str, Any]) -> bool | None:
    """Whether *rec*'s answer row is durable in its thread's transcript.

    False when it is not there (or there is no transcript store); None when it cannot
    be told (an unreadable file). Either way a ``sending`` card stays and is read
    again; an answer is refused on None, since the first one may be on disk.
    A thread whose tab is not built (a restart deferred it) is read from disk too.
    """
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    log = getattr(state, "conversation_log", None)
    if log is None:
        return False
    slot = state.get_slot(rec["slot"])
    key = slot_history_key(slot) if slot is not None else str(rec.get("session_key") or "")
    if not key:
        return False
    try:
        # A second of slack for the row's ts, which is floored on the transcript's tail.
        return await asyncio.to_thread(
            _answer_on_disk,
            log,
            key,
            rec["card_id"],
            float(rec["created"]) - 1.0,
            rec.get("open_id"),
            texts=_sent_texts(rec),
        )
    except Exception:
        logger.warning("decision card %s: thread unreadable", rec["card_id"], exc_info=True)
        return None
