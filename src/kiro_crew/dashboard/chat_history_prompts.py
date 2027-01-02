"""One chat's last sent prompts, for the composer's ↑/↓ recall.

``GET /api/chat/slots/{slot}/history/prompts`` walks the slot's transcript from
the newest row back, one indexed page at a time, and returns the user's last
prompts however many agent and tool rows sit between them. The composer opens
a chat with only its newest rows loaded, so without this read a long agent run
leaves ↑ with nothing to recall.

Each prompt carries the id the composer's ``metaId`` gives the same row, so the
composer can merge this list with the prompts of the rows it has loaded without
showing one twice. A per-slot route: the slot-ownership checkpoint decides an
app caller (owner app only), and the dashboard's own auth admits the person.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import archived_prefix
from kiro_crew.dashboard.chat_history_search import (
    SCAN_PAGE_ROWS,
    _bad,
    _floor,
    _int,
    _read_settled,
    _slot_or_refusal,
)
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.chat_utils_display import _prepare_messages
from kiro_crew.dashboard.chat_utils_injected_rows import DECISION_CARD_ID_META_KEY
from kiro_crew.dashboard.display_floor import clip_to_floor
from kiro_crew.dashboard.prompt_above import PROMPT_ABOVE_SCAN_ROWS
from kiro_crew.dashboard.slot_ownership import is_member_thread
from kiro_crew.dashboard.system_notices import is_speech_row
from kiro_crew.history import TranscriptWithheld
from kiro_crew.history_projection import TranscriptPage, TranscriptRevisionChanged

logger = logging.getLogger(__name__)

#: Prompts per reply, by default and at most.
DEFAULT_PROMPTS = 20
MAX_PROMPTS = 50


def prompt_id(row: dict) -> str | None:
    """The id the composer's ``metaId`` (``composerPromptHistory.ts``) gives *row*."""
    meta = row.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    ts = row.get("ts")
    send_id = meta.get("sendId")
    if isinstance(send_id, str) and send_id:
        return send_id
    client_ts = meta.get("clientTs")
    if isinstance(client_ts, str) and client_ts:
        return f"ts:{client_ts}" if client_ts == ts else client_ts
    mid = meta.get("mid")
    if isinstance(mid, str) and mid:
        return mid
    if isinstance(ts, str) and ts:
        return f"ts:{ts}"
    return None


def _prompt(row: dict) -> dict | None:
    """A displayed user row as a recall entry, or None for one with no text."""
    text = row.get("content")
    if not isinstance(text, str) or not text:
        return None
    item: dict[str, Any] = {"text": text}
    rid = prompt_id(row)
    if rid:
        item["id"] = rid
    meta = row.get("meta")
    pastes = meta.get("pastes") if isinstance(meta, dict) else None
    if isinstance(pastes, list) and pastes:
        item["pastes"] = pastes
    return item


def _user_rows(rows: list, speech_only: bool) -> list[dict]:
    """The user rows of a page; with *speech_only*, only those a bot chat draws."""
    # A decision card's answer is the gateway's words, never the owner's to recall.
    return [
        m
        for m in rows
        if isinstance(m, dict)
        and m.get("role") == "user"
        and not (m.get("meta") or {}).get(DECISION_CARD_ID_META_KEY)
        and (
            not speech_only
            or is_speech_row("user", m.get("content"), m.get("meta"), variants=m.get("variants"))
        )
    ]


def read_prompts(
    log: Any,
    key: str,
    *,
    limit: int,
    floor: str = "",
    workspace: str | None = None,
    speech_only: bool = False,
) -> list[dict]:
    """*key*'s last *limit* user prompts, oldest first; blocking file IO, off the loop.

    Consecutive identical prompts are one entry, with the oldest row's id and
    pastes, as ``promptHistoryFromMessages`` collapses them. Looks no further
    back than ``PROMPT_ABOVE_SCAN_ROWS`` rows, nor behind a cron tab's display
    *floor*. *speech_only* keeps only the user rows a bot chat draws.

    The walk reads the live files first, and walks again over the corpus slot detail pages
    (each member's archived rows, then its live rows), read through the derivation seam,
    when the live rows may not hold the answer (:func:`_rotated_corpus`), so every prompt
    the chat shows can be recalled. A chat whose transcript withholds derivation recalls
    its live rows' prompts.
    """
    walk = functools.partial(
        _walk, key=key, limit=limit, floor=floor, workspace=workspace, speech_only=speech_only
    )
    newest_first, open_head = walk(log)
    # *limit* entries are not settled: the oldest one's run of identical
    # prompts can go on into the archive, and its id is that run's oldest.
    corpus = _rotated_corpus(log, key, short=open_head and len(newest_first) <= limit)
    if corpus is not None:
        newest_first, _ = walk(_CorpusPages(corpus))
    return list(reversed(newest_first[:limit]))


class _CorpusPages:
    """``read_messages_chained_page`` over a corpus already read into memory."""

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def read_messages_chained_page(
        self, key: str, *, limit: int, before: int | None = None
    ) -> TranscriptPage:
        total = len(self._rows)
        end = total if before is None else max(0, min(before, total))
        start = max(0, end - limit)
        return TranscriptPage(self._rows[start:end], total, start, start > 0, ())


def _rotated_corpus(log: Any, key: str, *, short: bool) -> list[dict] | None:
    """*key*'s slot detail paging corpus, through the derivation seam, when the live rows'
    prompts may not be the answer: the live walk came up *short* at their first row with
    archived rows above it, or a later chain member rotated, whose archived rows sit
    between live files. ``None`` otherwise, and when the seam withholds the transcript or
    the archive cannot be read: the live rows' prompts are then the answer.
    """
    try:
        if not (short or log.chain_mid_rotation(key)) or archived_prefix.count(log, key) == 0:
            return None
        rows: list[dict]
        rows, _chain = log.derive_messages_chained_full_with_keys(key)
    except TranscriptWithheld:
        logger.debug("prompt history for %s recalls the live rows: derivation withheld", key)
        return None
    except OSError:
        logger.warning("prompt history for %s could not read the archive", key, exc_info=True)
        return None
    return rows


def _walk(
    log: Any,
    key: str,
    *,
    limit: int,
    floor: str,
    workspace: str | None,
    speech_only: bool,
) -> tuple[list[dict], bool]:
    """The newest-first entries :func:`read_prompts` keeps from *log*'s pages.

    Also whether the walk read back to the first row with budget left and no
    display floor met: older rows, had the pages held any, would have been read.
    """
    cursor = log.read_messages_chained_page(key, limit=0).total
    budget = PROMPT_ABOVE_SCAN_ROWS
    scanned = 0
    floor_reached = False
    newest_first: list[dict] = []
    # One entry past *limit*: the oldest kept entry's run of identical prompts
    # is then known to have ended, so it carries that run's oldest id.
    while cursor > 0 and scanned < budget and len(newest_first) <= limit:
        # Not pinned to a revision: rows are appended, so an index read stays
        # the row it was while the chat writes. shortcut: a rotation during the
        # walk can skew one reply; the next read is right again.
        page = log.read_messages_chained_page(
            key, limit=min(SCAN_PAGE_ROWS, cursor, budget - scanned), before=cursor
        )
        rows, start, floor_reached = page.messages, page.next_before, False
        if floor:
            rows, start, floor_reached = clip_to_floor(rows, start, floor)
        scanned += len(page.messages)
        users = _user_rows(rows, speech_only)
        shown = _prepare_messages(users, False, live_child="", workspace=workspace)
        for row in reversed(shown):
            item = _prompt(row)
            if item is None:
                continue
            if newest_first and newest_first[-1]["text"] == item["text"]:
                newest_first[-1] = item
            else:
                newest_first.append(item)
        cursor = 0 if floor_reached or not page.messages else start
    if cursor > 0 and len(newest_first) <= limit:
        logger.debug(
            "prompt history for %s stopped at the row budget: %d rows scanned, %d prompts",
            key,
            scanned,
            len(newest_first),
        )
    return newest_first, cursor == 0 and not floor_reached and scanned < budget


async def api_chat_slot_history_prompts(request: web.Request) -> web.Response:
    """GET /api/chat/slots/{slot}/history/prompts — the last sent prompts, oldest first.

    Query param ``limit``: prompts wanted (default ``DEFAULT_PROMPTS``, at most
    ``MAX_PROMPTS``). Returns ``{prompts: [{text, id?, pastes?}]}``: the text a
    user row shows, the id the composer's ``metaId`` gives that row, and its
    ``meta.pastes``. Read only.
    """
    found = _slot_or_refusal(request, "chat.slot_history_prompts")
    if isinstance(found, web.Response):
        return found
    slot, state = found
    limit = _int(request.query.get("limit"))
    if not isinstance(limit, int) and limit is not None:
        return _bad("invalid_query_params", "limit must be a whole number")
    wanted = max(1, min(limit if isinstance(limit, int) else DEFAULT_PROMPTS, MAX_PROMPTS))
    key = slot_history_key(slot)
    floor = await _floor(state, key)
    try:
        prompts = await asyncio.to_thread(
            _read_settled,
            read_prompts,
            state.conversation_log,
            key,
            limit=wanted,
            floor=floor,
            workspace=slot.workspace,
            speech_only=is_member_thread(slot),
        )
    except (OSError, TranscriptRevisionChanged):
        logger.warning("prompt history read failed for %s", key, exc_info=True)
        return web.json_response(
            {"error": "could not read this chat's history", "code": "history_unreadable"},
            status=503,
        )
    return web.json_response({"prompts": prompts})


__all__ = [
    "DEFAULT_PROMPTS",
    "MAX_PROMPTS",
    "api_chat_slot_history_prompts",
    "prompt_id",
    "read_prompts",
]
