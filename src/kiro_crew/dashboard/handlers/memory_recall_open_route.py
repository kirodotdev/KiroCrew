"""``GET /api/memory/recall?mode=open&id=<memory id>``: one memory and its source turns.

Reached only from :func:`memory_member.api_memory_recall`, after that route has
authenticated the caller, refused a temporary or read-blocked session and taken
the store from the caller's own session binding. This module adds no auth and
no store choice of its own; the source-session checks are in
:mod:`kiro_crew.memory_recall_open`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.memory_recall_open import NOTICE_NOTEBOOK, bound_turns, open_global, open_memory
from kiro_crew.platform import redact_via_context

from ._shared import _redact_memory_field, _store_unavailable, requesting_slot_project

#: Longest memory id accepted: a fact id is ``key:`` plus a key, an episode a uuid.
MAX_MEMORY_ID = 512

_STATUS = {"memory_not_found": 404, "transcript_busy": 503}


async def open_response(
    request: web.Request,
    state: Any,
    name: str,
    store_for: Callable[[Any, str], Awaitable[Any]],
) -> web.Response:
    """Answer ``open`` from the caller's store *name*, opened through *store_for*."""
    record_id = request.query.get("id", "").strip()
    if len(record_id) <= MAX_MEMORY_ID:
        from kiro_crew.memory_verdicts import split_version

        # The id as a recall line prints it, ``[memory:<id>@<version>]``, names the memory.
        record_id = split_version(record_id)[0]
        if record_id.startswith("[memory:") and record_id.endswith("]"):
            record_id = record_id[len("[memory:") : -1].strip()
    if not record_id or len(record_id) > MAX_MEMORY_ID:
        return web.json_response(
            {"error": "open needs the id of one memory.", "code": "invalid_memory_id"},
            status=400,
        )
    if record_id.startswith("markdown:"):
        return web.json_response({"notice": NOTICE_NOTEBOOK})
    # Everything that touches the store, answered as the search modes answer it.
    try:
        tier = await store_for(state, name)
        if tier is None:
            return _store_unavailable(name)
        session = request.headers.get("X-Session-Key", "")
        slot_project = requesting_slot_project(state, session)
        project = str(slot_project) if slot_project else None
        if getattr(tier, "algorithm_version", "") != "v2":
            payload = await asyncio.to_thread(open_global, tier, record_id, project)
        else:
            payload = await asyncio.to_thread(
                open_memory,
                getattr(state, "conversation_log", None),
                tier,
                name,
                record_id,
                session,
                project,
            )
    except (ValueError, OSError, sqlite3.Error):
        return _store_unavailable(name)
    code = str(payload.get("code", ""))
    if code in _STATUS:
        # A fixed sentence and its code: nothing of a memory or a turn is in it.
        return web.json_response({"error": payload["error"], "code": code}, status=_STATUS[code])
    return web.json_response(redacted_and_bounded(payload))


def redacted_and_bounded(payload: dict) -> dict:
    """*payload* as it leaves: redacted whole, then each turn cut to its bound.

    The text taken from a conversation (each turn, the quote and the source's title)
    also passes the redaction ``get_chat_session`` applies to the same text
    (``platform.redact_via_context``, through ``_redact_history_output``).
    """
    answer = _redact_memory_field(payload)
    for turn in answer.get("turns") or ():
        if isinstance(turn, dict) and isinstance(turn.get("text"), str):
            turn["text"] = redact_via_context(turn["text"])
    for part, field in (("memory", "quote"), ("source", "title")):
        holder = answer.get(part)
        if isinstance(holder, dict) and isinstance(holder.get(field), str):
            holder[field] = redact_via_context(holder[field])
    return bound_turns(answer)
