"""An answered decision card as its chat row keeps it, and what of it is sent.

The row on disk holds the card whole (:func:`answered_face`). A long page is left out of
every chat read and frame (:func:`without_held_page`), so opening a chat costs the same
whatever its cards show; the page asks for it when the person opens it
(:func:`api_chat_slot_answered_card_page`).

Imported by the chat's own read path at boot, so it never imports the card store.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Iterator
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.chat_utils_injected_rows import (
    DECISION_CARD_FACE_META_KEY,
    DECISION_CARD_ID_META_KEY,
    queue_card_meta,
)
from kiro_crew.dashboard.decision_cards_gate import (
    DECLINED_ANSWER_ID,
    LONG_PARTS,
    TYPED_ANSWER_ID,
    page_reply,
)
from kiro_crew.dashboard.decision_cards_kept import KEPT_KEY

logger = logging.getLogger(__name__)

#: A page longer than this (UTF-8 bytes) is not sent with the chat.
INLINE_PAGE_MAX = 16 * 1024
#: On a sent face: the card has a page that was left out.
PAGE_HELD_KEY = "page_held"
#: What a card's record holds and the card does not show: the store's own marks, and
#: ``later_send``, which cards had once. Everything else is kept, so a part a card gains is too.
NOT_SHOWN = frozenset(
    {
        "card_id",
        "open_id",
        "slot",
        "session_key",
        "transcript",
        "owner_kind",
        "kind",
        "status",
        "created",
        "expires",
        "reopen",
        KEPT_KEY,
        "after",
        "later_send",
    }
)
#: Rows read on each side of where a row's time points: rows saved together share one.
_AROUND = 20


def answered_face(rec: dict[str, Any], answer_id: str, text: str = "") -> dict[str, Any]:
    """*rec* as its answer's row keeps it: what the card showed, and which answer was picked.

    The answers' ``send`` texts stay out: an answer sends its label. *text* is kept only as
    the owner typed it. A card the owner would not answer keeps its question alone: the chat
    shows one line for it.
    """
    if answer_id == DECLINED_ANSWER_ID:
        named = {"title": rec["title"], "owner_name": rec.get("owner_name") or ""}
        return {**named, "answers": [], "chosen": answer_id}
    face = {k: copy.deepcopy(v) for k, v in rec.items() if v and k not in NOT_SHOWN}
    face["owner_name"] = rec.get("owner_name") or ""
    face["answers"] = [
        {k: v for k, v in answer.items() if v and k != "send"} for answer in face["answers"]
    ]
    face["chosen"] = answer_id
    if answer_id == TYPED_ANSWER_ID:
        face["reply"] = text
    return face


def _face_of(meta: object) -> dict[str, Any] | None:
    face = meta.get(DECISION_CARD_FACE_META_KEY) if isinstance(meta, dict) else None
    return face if isinstance(face, dict) else None


def _texts(part: object) -> Iterator[str]:
    """The strings of a page part: the page itself, or its backdrop and pictures."""
    if isinstance(part, str):
        yield part
    elif isinstance(part, dict):
        for value in part.values():
            yield from _texts(value)


def without_held_page(meta: dict[str, Any]) -> dict[str, Any]:
    """*meta* as a chat read or frame sends it: a long page is named, not carried."""
    left = INLINE_PAGE_MAX
    face = _face_of(meta) or {}
    for text in _texts({k: face.get(k) for k in LONG_PARTS}):
        # A character is at least one byte, so a long page is told without encoding it.
        left -= len(text) if len(text) > left else len(text.encode("utf-8", "replace"))
        if left < 0:
            return without_page(meta)
    return meta


def without_page(meta: dict[str, Any]) -> dict[str, Any]:
    """*meta* without its card's page and pictures, long or short; its face says it has them."""
    face = _face_of(meta)
    if face is None or not any(face.get(k) for k in LONG_PARTS):
        return meta
    rest = {k: v for k, v in face.items() if k not in LONG_PARTS}
    rest[PAGE_HELD_KEY] = True
    return {**meta, DECISION_CARD_FACE_META_KEY: rest}


def lacks_page(meta: object) -> bool:
    """Whether *meta*'s card has a page that is not on it (:func:`without_page`)."""
    face = _face_of(meta)
    return (
        face is not None
        and bool(face.get(PAGE_HELD_KEY))
        and not any(face.get(k) for k in LONG_PARTS)
    )


def with_page(meta: dict[str, Any], rec: dict[str, Any]) -> dict[str, Any]:
    """*meta* with its card's page and pictures back from the record *rec*; with ``{}`` the
    card says nothing of a page."""
    rest = {k: v for k, v in (_face_of(meta) or {}).items() if k != PAGE_HELD_KEY}
    rest.update({k: rec[k] for k in LONG_PARTS if rec.get(k)})
    return {**meta, DECISION_CARD_FACE_META_KEY: rest}


def frame_card_meta(meta: object) -> dict[str, Any]:
    """The card marks a queue frame, a steer frame and the queue listing carry.

    A Bot's chat draws a waiting answer as the row it becomes, from these alone.

    Redacted as a reload's are: a queue entry restored from disk is data.
    """
    marks: dict[str, Any] = dict(queue_card_meta(meta))
    face = _face_of(meta)
    if not marks or face is None:
        return marks
    from kiro_crew.dashboard.chat_utils_display import _redact_meta_for_role

    sent = without_held_page({DECISION_CARD_FACE_META_KEY: face})
    return {**marks, **_redact_meta_for_role("user", sent)}


def chosen_label(meta: object) -> str:
    """The label of the answer that was picked, or ``""``: the row's text has its words only."""
    face = _face_of(meta)
    answers = face.get("answers") if face else None
    if face is None or not isinstance(answers, list):
        return ""
    for answer in answers:
        if isinstance(answer, dict) and answer.get("id") == face.get("chosen"):
            label = answer.get("label")
            return label if isinstance(label, str) else ""
    return ""


def _page_in(rows: list[dict[str, Any]], card_id: str, mid: str) -> dict[str, Any] | None:
    """The page of *card_id* on row *mid* (its newest answer when *mid* is ``""``), as
    ``page_reply`` says it: ``{}`` when it has none, ``None`` when *rows* do not hold that row.
    """
    for row in reversed(rows):
        meta = row.get("meta") if isinstance(row, dict) else None
        if queue_card_meta(meta).get(DECISION_CARD_ID_META_KEY) != card_id:
            continue
        if isinstance(meta, dict) and (not mid or meta.get("mid") == mid):
            return page_reply(_face_of(meta) or {})
    return None


def _index_at(log: Any, key: str, at: float) -> int | None:
    """The first row saved at *at* or later, found by halving; ``None`` when it cannot be."""
    from kiro_crew.dashboard.chat_history_search import _row_epoch

    low, high = 0, log.read_messages_chained_page(key, limit=0).total
    while low < high:
        middle = (low + high) // 2
        rows = log.read_messages_chained_page(key, limit=1, before=middle + 1).messages
        when = _row_epoch(rows[0].get("ts")) if rows and isinstance(rows[0], dict) else None
        if when is None:
            return None
        if when < at:
            low = middle + 1
        else:
            high = middle
    return low


def _read_page(
    log: Any, key: str, *, card_id: str, mid: str, at: float | None, floor: str
) -> dict[str, Any] | None:
    """:func:`_page_in` over the transcript, near *at*; blocking IO."""
    from kiro_crew.dashboard.chat_history_search import read_around

    index = _index_at(log, key, at) if at is not None else None
    if index is None:
        index = log.read_messages_chained_page(key, limit=0).total
    read = read_around(
        log, key, start=max(0, index - _AROUND), end=index + _AROUND, floor=floor, mid=mid
    )
    return None if read is None else _page_in(read["rows"], card_id, mid)


async def _with_pages(state: Any, queue: list[Any], card_id: str) -> list[Any]:
    """The entries of *queue*, *card_id*'s with the page its record holds when it lacks it."""
    waiting = list(queue)
    if not any(
        lacks_page(item.get("meta"))
        and queue_card_meta(item["meta"]).get(DECISION_CARD_ID_META_KEY) == card_id
        for item in waiting
    ):
        return waiting
    from kiro_crew.dashboard import decision_cards  # lazy: the boot never loads the store

    try:
        store = await decision_cards.ready(state)
    except decision_cards.CardError:
        return waiting
    return [{**item, "meta": decision_cards.page_back(store, item.get("meta"))} for item in waiting]


async def api_chat_slot_answered_card_page(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/answered-card/{card_id}/page?mid=&ts= — a page left out.

    Read only, for whoever may read this chat (``_slot_or_refusal``, as ``history/around``).
    *mid* and *ts* are the row's own id and time: the time finds it in a long chat without
    reading the chat. A waiting answer, or a row drawn as it left the queue, has no id yet:
    it is in the queue or among the rows in memory. One a restart brought back is in the
    queue without its page, which its card's record has. Returns ``{html, art, pictures}`` (what
    the card has of them), or ``404 answered_card_not_found``.
    """
    from kiro_crew.dashboard import archived_prefix
    from kiro_crew.dashboard.chat_history_search import (
        _floor,
        _read_settled,
        _row_epoch,
        _slot_or_refusal,
    )
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.chat_utils_display import _redact_value
    from kiro_crew.history_projection import TranscriptRevisionChanged

    found = _slot_or_refusal(request, "chat.slot_answered_card_page")
    if isinstance(found, web.Response):
        return found
    slot, state = found
    card_id = request.match_info["card_id"]
    mid = request.query.get("mid", "")
    key = slot_history_key(slot)
    floor = await _floor(state, key)
    # The rows the slot holds are the chat's newest, a just-answered card's among them.
    # A cron tab's hidden rows are told apart only by the read below.
    waiting = await _with_pages(state, slot._queue, card_id)
    page = None if floor else _page_in([*slot.loaded_messages(), *waiting], card_id, mid)
    if page is None and mid:
        log = archived_prefix.page_reader(state.conversation_log)
        at = _row_epoch(request.query.get("ts"))
        try:
            page = await asyncio.to_thread(
                _read_settled, _read_page, log, key, card_id=card_id, mid=mid, at=at, floor=floor
            )
        except (OSError, TranscriptRevisionChanged):
            logger.warning("answered card page read failed for %s", key, exc_info=True)
            return web.json_response(
                {"error": "could not read this chat's history", "code": "history_unreadable"},
                status=503,
            )
    if not page:
        return web.json_response(
            {"error": "no page for this message", "code": "answered_card_not_found"}, status=404
        )
    return web.json_response(await asyncio.to_thread(_redact_value, page))


async def api_chat_slot_card_picture(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/card-picture/{name} — a picture of an answered card.

    For whoever may read this chat (``_slot_or_refusal``), and only a picture an answer put in
    this chat's own attachments (``decision_card_images.keep_in_chat``).
    """
    from kiro_crew.chat_attachments import attachments_dir
    from kiro_crew.dashboard import decision_card_images
    from kiro_crew.dashboard.chat_history_search import _slot_or_refusal
    from kiro_crew.dashboard.chat_utils import slot_history_key

    found = _slot_or_refusal(request, "chat.slot_card_picture")
    if isinstance(found, web.Response):
        return found
    slot, state = found
    folder = None
    if state.conversation_log is not None:
        transcript = state.conversation_log._path(slot_history_key(slot))
        folder = attachments_dir(transcript.parent, transcript.stem)
    return await decision_card_images.reply(folder, request.match_info["name"])
