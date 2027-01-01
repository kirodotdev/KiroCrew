"""The gateway half of ``memory_rate``: ``POST /api/memory/rate``.

A strict internal path: its only caller is the ``memory_rate`` tool, with the
internal secret, for the caller's own session. A rating is a memory write, so it
passes the gates ``POST /api/lessons`` passes, in the same order and with the same
refusal codes: the session must be recognised, a restricted (incognito or
temporary) session is refused, the config switches that stop memory writes refuse
it, and an agent whose ``task`` profile denies ``capabilities.memory_writes`` is
refused. The tool itself asks ``capabilities.memory_writes`` before it posts.

The rating lands in the store this session's ``memory_recall`` reads
(``resolve_lesson_memory_store``), never one the caller names. Bound through
``mcp_routes._deferred`` so the gateway boot path never imports it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import memory_verdicts
from kiro_crew._sqlite_compat import sqlite3

from ._shared import (
    _store_unavailable,
    read_bounded_json,
    resolve_lesson_memory_store,
    vector_memory_for_store,
)

logger = logging.getLogger(__name__)

_OPERATION = "memory_rate"
#: The longest id or ``replaced_by`` accepted: a pinned label around a 512-character id.
_ID_MAX = 600


def _bad(error: str, code: str) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=400)


async def _write_refusal(request: web.Request, state: Any, session_key: str) -> web.Response | None:
    """The refusal ``POST /api/lessons`` gives this caller for a memory write, or None."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.memory_sections import memory_writes_off_key
    from kiro_crew.dashboard.handlers import cron
    from kiro_crew.history import is_incognito_transcript

    if session_key == "dashboard:ui":
        # A person's own dashboard never rates (RFC section 7, guard 4).
        return web.json_response(
            {"error": "memory_rate is an agent's tool.", "code": "agent_only"}, status=403
        )
    refusal = await cron._recognize_session(
        state,
        session_key,
        _OPERATION,
        blocks_persisted_mode=is_incognito_transcript,
        memory_route=True,
        memory_write=True,
    )
    if refusal is not None:
        return refusal
    if cron._is_restricted_session(state, request):
        cron._sel().log_api_access(
            caller=session_key,
            operation=_OPERATION,
            outcome="denied",
            source="dashboard",
            resources="restricted_session_block",
            error="Memory writes are not allowed in this session mode.",
        )
        return web.json_response(
            {
                "error": "Memory writes are not allowed in this session mode.",
                "code": "restricted_session",
            },
            status=403,
        )
    writes_off = memory_writes_off_key((await asyncio.to_thread(KiroCrewConfig.load)).memory)
    if writes_off is not None:
        code = (
            "persistence_disabled"
            if writes_off == "memory.persistence_enabled"
            else "writes_disabled"
        )
        cron._sel().log_api_access(
            caller=session_key,
            operation=_OPERATION,
            outcome="denied",
            source="dashboard",
            resources=code,
            error=f"Persistent memory writes are disabled ({writes_off}).",
        )
        return web.json_response(
            {
                "error": "Nothing was rated: persistent memory writes are disabled "
                f"({writes_off} is false).",
                "code": code,
            },
            status=403,
        )
    return await cron._agent_memory_writes_refusal(state, session_key, _OPERATION)


async def api_memory_rate(request: web.Request) -> web.Response:
    """Record one ``memory_rate`` verdict for the caller's own session."""
    state = request.app["state"]
    session_key = request.headers.get("X-Session-Key", "").strip()
    if request.get("internal_auth") is not True:
        return web.json_response(
            {"error": "memory_rate is an agent's tool.", "code": "agent_only"}, status=403
        )
    body, error = await read_bounded_json(request)
    if error is not None:
        return error
    assert body is not None  # read_bounded_json returns (dict, None) on success
    raw_id, verdict, replaced_by = body.get("id"), body.get("verdict"), body.get("replaced_by")
    if not isinstance(raw_id, str) or not raw_id.strip() or len(raw_id) > _ID_MAX:
        return _bad("id must name one memory, as recall shows it.", "id_invalid")
    if verdict not in memory_verdicts.VERDICTS:
        return _bad("verdict must be helped or wrong.", "verdict_invalid")
    if replaced_by is not None:
        if verdict != memory_verdicts.WRONG:
            return _bad("replaced_by goes only with wrong.", "replaced_by_invalid")
        if not isinstance(replaced_by, str) or len(replaced_by) > _ID_MAX:
            return _bad("replaced_by must name one memory.", "replaced_by_invalid")
    refusal = await _write_refusal(request, state, session_key)
    if refusal is not None:
        return refusal
    try:
        name, refusal = await resolve_lesson_memory_store(request, state, _OPERATION)
    except (ValueError, OSError):
        return _store_unavailable("")
    if refusal is not None:
        return refusal
    from kiro_crew.memory_provider import chokepoints as _memory_provider

    route = await asyncio.to_thread(_memory_provider.session_route, name, session_key or None)
    if route.replaces:
        # Every recalled row came from the provider; none is in a Crew store.
        return web.json_response({"outcome": memory_verdicts.NOT_FOUND})
    try:
        tier = await vector_memory_for_store(state, name)
        if tier is None:
            return _store_unavailable(name)
        # The store's version key is made here, on the first rating that passed the
        # write gates; until then recall shows ids without a version.
        await asyncio.to_thread(memory_verdicts.ensure_key, tier)
        answer = await asyncio.to_thread(
            memory_verdicts.rate, tier, raw_id.strip(), verdict, replaced_by
        )
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc) and "busy" not in str(exc):
            logger.warning("memory_rate: store %r not rated: %s", name, type(exc).__name__)
            return _store_unavailable(name)
        # Another process held the write lock past the busy timeout; nothing was written.
        return web.json_response(
            {
                "error": "The memory store is busy; nothing was rated. Try again.",
                "code": "store_busy",
            },
            status=503,
        )
    except (ValueError, OSError, sqlite3.Error) as exc:
        # Nothing was written: the transaction rolled back.
        logger.warning("memory_rate: store %r not rated: %s", name, type(exc).__name__)
        return _store_unavailable(name)
    return web.json_response(answer)
