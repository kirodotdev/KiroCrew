"""Whether a decision card's answer reached its Bot: the evidence a ``sending`` card settles on.

:mod:`kiro_crew.dashboard.decision_cards` reads it before it finishes a ``sending``
card (:func:`~kiro_crew.dashboard.decision_cards.settle_sending`) and before it takes a
second answer to a card an old store copy brought back open. A send for a card the chat
already has an answer to is told so here (:func:`answered`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_FACE_META_KEY as CARD_FACE_META_KEY,
)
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


#: What the Bot reads when the owner will not answer (``DECLINED_ANSWER_ID``). The gateway's own
#: words, whatever the send says, so a Bot that has not read the rule still does not take it as a yes.
DECLINED_WORDS = (
    "Not answered: the owner will not answer this question. This is not a yes and not your "
    "recommended answer. Do not do the step that needed it, do not ask it again, and go on "
    "with the rest."
)


def answer_words(rec: dict[str, Any], answer_id: Any, said: Any) -> str:
    """The words *answer_id* sends: what its button reads, or the owner's own typed ones.

    *said* is the send's ``message``. ``""`` when *rec* has no such answer. A card stored with
    other words to send (``send``) sends its button's all the same.
    """
    from kiro_crew.dashboard.decision_cards_gate import DECLINED_ANSWER_ID, TYPED_ANSWER_ID

    if answer_id == TYPED_ANSWER_ID:
        return said if isinstance(said, str) else ""
    if answer_id == DECLINED_ANSWER_ID:
        return DECLINED_WORDS
    return next((a["label"] for a in rec["answers"] if a["id"] == answer_id), "")


def _sent_texts(rec: dict[str, Any]) -> frozenset[str]:
    """Every text an answer to *rec* is stored as: its tag, then one answer's words.

    ``send`` is what a card's answers sent before they sent their buttons' words: such an
    answer may be on disk with its card still ``sending``.

    The queue's drain redacts the whole text once more, and the tag's round brackets can
    make the mark of a value already redacted in a link read as a new one: both forms count.
    """
    from kiro_crew.dashboard.card_send import card_turn_text
    from kiro_crew.dashboard.chat_delivery import queued_text_for_display
    from kiro_crew.decision_cards_tag import decision_turn_tag

    tag = decision_turn_tag(str(rec.get("title") or ""))
    words = [a.get(k) for a in rec.get("answers") or [] for k in ("label", "send")]
    words.append(DECLINED_WORDS)
    sent = [card_turn_text(w, tag) for w in words if isinstance(w, str) and w]
    return frozenset(sent + [queued_text_for_display(t, user_origin=False) for t in sent])


def _words_from_the_page(meta: dict[str, Any]) -> bool:
    """Whether the gateway stamped the row *meta* belongs to as an answer whose words the
    page named, so the card cannot know them: a typed reply."""
    from kiro_crew.dashboard.decision_cards_gate import TYPED_ANSWER_ID

    face = meta.get(CARD_FACE_META_KEY)
    return isinstance(face, dict) and face.get("chosen") == TYPED_ANSWER_ID


#: How much of a transcript's end :func:`_last_rows` reads: more than one answer whose card
#: has the longest page takes.
_LAST_BYTES = 1024 * 1024


def _last_rows(path: Path) -> list[Any]:
    """The rows in the last :data:`_LAST_BYTES` of the transcript at *path*, newest first.

    Stops at a line that does not parse: the full read answers for what is before it.
    """
    try:
        with path.open("rb") as fh:
            start = max(0, fh.seek(0, os.SEEK_END) - _LAST_BYTES)
            fh.seek(start)
            lines = fh.read(_LAST_BYTES).split(b"\n")
    except FileNotFoundError:
        return []
    rows: list[Any] = []
    # The first piece is a cut line, or the file's metadata.
    for raw in reversed(lines[1:]):
        if raw.strip():
            try:
                row = json.loads(raw)
            except ValueError:
                break
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _answer_on_disk(
    log: Any,
    history_key: str,
    card_id: str,
    since: float,
    open_id: str | None = None,
    *,
    texts: frozenset[str] | None = None,
    after: str = "",
    read_mid: str = "",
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
    so a row whose words changed on the way (an edit) does not settle it. A reply the
    owner typed is known by its mark instead (:func:`_words_from_the_page`).
    ``None`` matches on the ids alone.

    *after* is the ``mid`` of a row that was in the thread before the answer
    (:func:`newest_user_mid`): the read stops there, so it costs the rows since the press
    (since the card opened, for one never pressed) and not days of them. The time bound serves a card with none, or whose row an edit or
    a rewind took away.

    *read_mid* is the row of a steer that this process saw a turn read (:func:`_read_row`):
    it counts although the file may still have it as it was before.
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
                and (_reached_the_turn(meta) or (read_mid and meta.get("mid") == read_mid))
                and (texts is None or row.get("content") in texts or _words_from_the_page(meta))
            ):
                return True
            if _row_epoch(row) < since or (
                after and isinstance(meta, dict) and meta.get("mid") == after
            ):
                return False
        return None

    if after:
        # Nearly always among the last rows: no index of the whole file is needed for it.
        near = consume(_last_rows(log._path(history_key)))
        if near is not None:
            return near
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


def newest_user_mid(slot: Any) -> str:
    """The ``mid`` of the newest person's row *slot* holds, or ``""``.

    A user row only: a reply still being written may be stored after the answer. A longer
    one than the gateway mints is not used: the store keeps room for a short one.
    """
    for row in reversed(slot.messages if slot is not None else ()):
        meta = row.get("meta")
        if row.get("role") == "user" and isinstance(meta, dict) and meta.get("mid"):
            mid = json.dumps(meta["mid"])
            return meta["mid"] if isinstance(meta["mid"], str) and len(mid) <= 64 else ""
    return ""


def _read_row(slot: Any, card_id: str, open_id: Any) -> str:
    """The ``mid`` of the steered row *slot* holds that a turn read as this open's answer."""
    for row in reversed(slot.loaded_messages() if slot is not None else ()):
        meta = row.get("meta")
        if (
            isinstance(meta, dict)
            and meta.get(CARD_ID_META_KEY) == card_id
            and meta.get(CARD_OPEN_META_KEY) == open_id
            and meta.get("steer") is True
            and _reached_the_turn(meta)
        ):
            return str(meta.get("mid") or "")
    return ""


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
            after=str(rec.get("after") or ""),
            read_mid=_read_row(slot, rec["card_id"], rec.get("open_id")),
        )
    except Exception:
        logger.warning("decision card %s: thread unreadable", rec["card_id"], exc_info=True)
        return None


def given_answer(
    slot: Any, card_id: Any, open_id: Any, *, settled: bool = False
) -> dict[str, Any] | None:
    """The answer *slot* took to this open of the card, wherever it stands in the chat.

    Its queue entry, its steer no turn has read yet, or its row: each names the card
    (``decision_cards_gate.mark_row``). The answered face it carries; ``None`` when the
    chat holds none.

    With *settled* the store does not hold this open, so the row of a steer no turn read
    is no answer: a dropped one leaves that row, and the card opened again for it.
    """
    if slot is None or not card_id or not open_id:
        return None
    waiting = [entry.get("meta") for entry in slot._queue]
    waiting += slot._steer_attachment_meta.values()
    rows = [row.get("meta") for row in reversed(slot.messages) if row.get("role") == "user"]
    for at, meta in enumerate(waiting + rows):
        if (
            isinstance(meta, dict)
            and meta.get(CARD_ID_META_KEY) == card_id
            and meta.get(CARD_OPEN_META_KEY) == open_id
            and (at < len(waiting) or not settled or _reached_the_turn(meta))
        ):
            face = meta.get(CARD_FACE_META_KEY)
            return face if isinstance(face, dict) else {}
    return None


def answered(
    request: web.Request,
    slot: Any,
    claimed: tuple[Any, Any, Any],
    given: dict[str, Any],
    typed: Any = "",
) -> web.Response:
    """What a send for an answered card gets: a yes for the answer the chat already has.

    A page whose first send was taken and whose response was lost sends the same answer
    again: it is told so, and nothing is sent twice. Another answer is refused, other
    *typed* words included.
    """
    from kiro_crew.dashboard.decision_cards_gate import ANSWER_ORIGIN, TYPED_ANSWER_ID

    same = bool(given.get("chosen")) and given.get("chosen") == claimed[1]
    if same and (claimed[1] != TYPED_ANSWER_ID or given.get("reply") == typed):
        from kiro_crew.dashboard import card_send

        card_send._audit(request, slot, None, source=ANSWER_ORIGIN)
        return web.json_response({"ok": True, "already": True})
    from kiro_crew.dashboard.decision_cards import _refuse

    return _refuse(request, slot, 409, "decision_card_answered", "this card was already answered")
