"""``POST /v1/crew/knowledge/search``: search the user's knowledge library.

The machine owner searches it, and so does an app credential whose grant holds the
entitlement ``knowledge.read`` and the scope ``knowledge:read``. ``owner_route``
judges an app credential by the route's row in ``crew_api_scopes.ROUTES`` before
this handler runs, entitlement first, so an app without the entitlement is 403
``entitlement_required`` and one without the scope is 403 ``insufficient_scope``.

The query travels in the body, never the URL, and is neither logged nor written
to the audit row. The search is the dashboard's own
(``handlers.knowledge_agent_context.ranked_results``), over the same library and
with archived items left out. Each row carries only ``title``, ``snippet``,
``score`` and ``source_id``, each text passed through the knowledge redactor. A
search changes nothing, so ``Idempotency-Key`` is not read.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.handlers.knowledge import ranked_results
from kiro_crew.knowledge import audience as knowledge_audience
from kiro_crew.knowledge.ingestion import _redact
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/knowledge/search"
ROUTE_KEY: Final = ("POST", PATH)
OPERATION: Final = "crew_api.knowledge.search"

#: The contract's ``KnowledgeSearchRequest``: ``query`` up to 2,000 characters and
#: ``limit`` 1 to 10, 5 when left out.
QUERY_MAX: Final = 2000
LIMIT_MIN: Final = 1
LIMIT_MAX: Final = 10
LIMIT_DEFAULT: Final = 5
#: 25 KiB: room for the longest query with every character written as the JSON
#: escape of a surrogate pair (12 bytes, 24,000 in all), and for the rest of the object.
BODY_MAX: Final = 25 * 1024
#: The longest ``snippet``, the length the dashboard's own result card shows.
SNIPPET_MAX: Final = 200
_FIELDS: Final = frozenset({"query", "limit"})


class _Invalid(Exception):
    """The body is not one the contract allows."""


def _parsed(raw: bytes) -> tuple[str, int]:
    """The query and limit the body *raw* asks for. Raises :class:`_Invalid`."""
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise _Invalid("the body must be JSON") from exc
    if not isinstance(body, dict):
        raise _Invalid("the body must be a JSON object")
    if set(body) - _FIELDS:
        raise _Invalid("the body takes query and limit only")
    query = body.get("query")
    if not isinstance(query, str) or not query.strip():
        raise _Invalid("query must be a non-empty string")
    if len(query) > QUERY_MAX:
        raise _Invalid(f"query must be at most {QUERY_MAX} characters")
    limit = body.get("limit", LIMIT_DEFAULT)
    # bool is an int in Python and not an integer in JSON Schema.
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise _Invalid(f"limit must be an integer from {LIMIT_MIN} to {LIMIT_MAX}")
    if not LIMIT_MIN <= limit <= LIMIT_MAX:
        raise _Invalid(f"limit must be an integer from {LIMIT_MIN} to {LIMIT_MAX}")
    return query.strip(), limit


def _row(result: dict[str, Any]) -> dict[str, Any]:
    """One ``KnowledgeResult`` row from a ranked search row."""
    snippet = _redact(result.get("summary")) or _redact(result.get("content")) or ""
    score = result.get("score")
    return {
        "title": _redact(result.get("title")) or "(untitled)",
        "snippet": snippet[:SNIPPET_MAX],
        "score": float(score) if isinstance(score, (int, float)) else 0.0,
        "source_id": str(result.get("source") or result.get("source_id") or ""),
    }


async def _audit(request: web.Request, resources: str, error: str = "") -> None:
    """One audit row: ``denied`` with *error*, else ``allowed``. Never the query."""
    caller = str(request.get("user") or "unknown")

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=OPERATION,
            outcome="denied" if error else "allowed",
            source="crew_api",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", OPERATION)


async def _refused(request: web.Request, status: int, code: str, message: str) -> web.Response:
    await _audit(request, f"status={status}", code)
    return contract_error(status, code, message, request_id_for(request))


async def _search(request: web.Request) -> web.Response:
    credential = request.get(CREDENTIAL_KEY)
    if credential is None:
        # Not a verified app credential: the caller must be the machine owner.
        denied = await _host_owner_refusal(request, OPERATION)
        if denied is not None:
            return denied
    grant = str(credential.grant_id) if credential is not None else "-"
    length = request.content_length
    if length is None:
        return await _refused(request, 400, "invalid_request", "the body must carry its length")
    if length > BODY_MAX:
        return await _refused(request, 413, "payload_too_large", "the body is too large")
    raw = await request.read()
    if len(raw) > BODY_MAX:
        return await _refused(request, 413, "payload_too_large", "the body is too large")
    try:
        query, limit = _parsed(raw)
    except _Invalid as invalid:
        return await _refused(request, 400, "invalid_request", str(invalid))
    try:
        # An app credential is not a bot: it searches Global sources only.
        reader = knowledge_audience.OWNER if credential is None else knowledge_audience.GLOBAL_ONLY
        results = await ranked_results(request, query, limit, reader=reader)
        rows = [_row(r) for r in results[:limit]]
    except Exception as exc:
        # The exception's type only: its text or traceback could repeat the query.
        logger.warning("Crew API knowledge search failed: %s", type(exc).__name__)
        return await _refused(
            request, 503, "instance_unavailable", "the knowledge library is unavailable"
        )
    await _audit(request, f"grant={grant} results={len(rows)}")
    return web.json_response({"results": rows})


#: Registered with its own key as ``app_route``, as the Bot and artifact routes are.
api_knowledge_search = owner_route(_search, OPERATION, app_route=ROUTE_KEY)
