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
import logging
from typing import Any

from aiohttp import web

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
from kiro_crew.dashboard.display_floor import clip_to_floor
from kiro_crew.dashboard.prompt_above import PROMPT_ABOVE_SCAN_ROWS
from kiro_crew.dashboard.slot_ownership import is_member_thread
from kiro_crew.dashboard.system_notices import is_speech_row
from kiro_crew.history_projection import TranscriptRevisionChanged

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
    return [
        m
        for m in rows
        if isinstance(m, dict)
        and m.get("role") == "user"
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
    pastes, as ``promptHistoryFromMessages`` collapses them. Reads at most
    ``PROMPT_ABOVE_SCAN_ROWS`` rows, and nothing behind a cron tab's display
    *floor*. *speech_only* keeps only the user rows a bot chat draws.
    """
    cursor = log.read_messages_chained_page(key, limit=0).total
    budget = PROMPT_ABOVE_SCAN_ROWS
    scanned = 0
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
    return list(reversed(newest_first[:limit]))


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
