"""``POST /v1/crew/memory/recall``: search the user's Global memory.

The machine owner recalls, and so does an app credential whose grant holds the
entitlements ``memory.read`` and ``memory.global``, the scope ``memory:read`` and the
Global memory switch (``memory_global``) the owner turned on when they approved.
``owner_route`` judges an app credential by the route's row in
``crew_api_scopes.ROUTES`` before this handler runs, entitlements first, so an app
without one is 403 ``entitlement_required`` naming it and one without the scope is 403
``insufficient_scope``. This handler then reads the switch from the grant's record on
every call: off, it is 403 ``insufficient_scope``.

Only Global memory is opened (the store named ``""``), never a Bot's. The recall is
the one the dashboard's ``/api/memory/recall`` runs on that store (``tier.recall`` on
the embed pool, under the recall deadline), with no session, project, decision hook or
use count, and inside ``memory_usage.untracked()``, so no episode's
``last_accessed_at`` is stamped: an app's read is not the agent using a memory. Each
row is one of the recall's facts or episodes, best first: ``text`` through the memory
redactor, ``source`` the kind alone (the stored source can name a chat), and
``score``. Lessons, notebook pages and a memory provider's rows are not returned.

The query travels in the body, never the URL, and is neither logged nor written to the
audit row. A recall changes nothing the app can see, so ``Idempotency-Key`` is not read.
"""

from __future__ import annotations

import asyncio
import functools
import itertools
import json
import logging
import math
from typing import Any, Final

from aiohttp import web

from kiro_crew import memory_usage, memory_v2
from kiro_crew.dashboard import crew_api_memory_terms as terms
from kiro_crew.dashboard import local_authorization
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY, LAST_CHECK_KEY
from kiro_crew.dashboard.handlers._shared import (
    _redact_memory_field,
    strip_control_characters,
    vector_memory_for_store,
)
from kiro_crew.decisions.scan_text import UnreadDepthError, escape_layers
from kiro_crew.executors import run_in_embed_pool, run_with_recall_deadline
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/memory/recall"
ROUTE_KEY: Final = ("POST", PATH)
OPERATION: Final = "crew_api.memory.recall"
#: Global memory: the store every chat with no Bot uses. A Bot's store is never named.
GLOBAL_STORE: Final = ""

#: The contract's ``RecallRequest``: ``query`` up to 2,000 characters and ``limit`` 1
#: to 10, 5 when left out.
QUERY_MAX: Final = 2000
LIMIT_MIN: Final = 1
LIMIT_MAX: Final = 10
LIMIT_DEFAULT: Final = 5
#: 25 KiB: room for the longest query with every character written as the JSON escape
#: of a surrogate pair (12 bytes, 24,000 in all), and for the rest of the object.
BODY_MAX: Final = 25 * 1024
#: The recall's character budget, the one the dashboard's recall route passes.
RECALL_CAP: Final = 3000
_FIELDS: Final = frozenset({"query", "limit"})
#: What stands in a row for a body that is not certified.
_WITHHELD: Final = "[REDACTED: withheld memory]"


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


def _score(row: dict[str, Any]) -> float:
    """The recall's own score of *row*, 0 when it gives none."""
    evidence = row.get("retrieval")
    for value in (
        evidence.get("score") if isinstance(evidence, dict) else None,
        row.get("score"),
        evidence.get("cosine") if isinstance(evidence, dict) else None,
    ):
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            return float(value)
    return 0.0


def _certified_memory_text(text: str) -> str:
    """Return *text* unchanged only when it and every decoded layer are certified."""
    # Bound work on untrusted escape nesting; keep the row but not an unchecked body.
    layers = itertools.chain((text,), escape_layers(text, memory_v2.decode_json_escapes, 64))
    try:
        for layer, decoded in enumerate(layers):
            # Certify exactly what leaves: stripping an original control character can
            # create an escape that was absent from the chain checked here.
            # Later layers may drop decoded `\b` or `\f` in benign paths and regexes.
            expected = text if layer == 0 else strip_control_characters(decoded)
            if _redact_memory_field(decoded) != expected:
                return _WITHHELD
    except UnreadDepthError:
        return _WITHHELD
    return text


def rows(result: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    """The ``RecallResult`` rows of a recall *result*: its facts and episodes, best
    first, at most *limit*. Nothing else in *result* is read."""
    retrieval = result.get("retrieval")
    retrieval = retrieval if isinstance(retrieval, dict) else {}
    found: list[dict[str, Any]] = []
    for kind, field, text_key in (("fact", "facts", "snippet"), ("episode", "episodes", "text")):
        for row in retrieval.get(field) or ():
            text = row.get(text_key) if isinstance(row, dict) else None
            if isinstance(text, str) and text:
                # shortcut: recall evidence omits the full stored text; withhold a
                # cut body until recall can supply complete text for redaction.
                if row.get(f"{text_key}_truncated"):
                    text = "[REDACTED: truncated memory]"
                else:
                    text = _certified_memory_text(text)
                found.append({"text": text, "source": kind, "score": _score(row)})
    # Stable: rows of equal score keep the recall's order, facts first.
    found.sort(key=lambda row: row["score"], reverse=True)
    return found[:limit]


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


async def _switch_on(grant_id: str) -> bool:
    """Whether grant *grant_id*'s Global memory switch is on now; off when unreadable."""
    try:
        return await asyncio.to_thread(
            lambda: local_authorization.gateway_local_authorization().memory_global(grant_id)
        )
    except Exception:
        logger.warning("Crew API memory recall could not read a grant's switch")
        return False


async def _recall(request: web.Request, query: str) -> dict[str, Any]:
    """The Global store's recall of *query*. Raises when the store cannot answer."""
    tier = await vector_memory_for_store(request.app["state"], GLOBAL_STORE)
    if tier is None:
        raise LookupError("Global memory has no vector tier")
    # Entered before the submit: the embed pool copies this context into its thread.
    with memory_usage.untracked():
        return await run_in_embed_pool(tier.recall, query, cap=RECALL_CAP)


async def _switch_refusal(request: web.Request, grant_id: str) -> web.Response | None:
    """The refusal of grant *grant_id* while its switch is off, else ``None``."""
    if await _switch_on(grant_id):
        return None
    return await _refused(
        request,
        403,
        "insufficient_scope",
        f"this grant's {terms.SWITCH} switch is off; the owner turns it on at consent",
    )


async def _recall_route(request: web.Request) -> web.Response:
    credential = request.get(CREDENTIAL_KEY)
    if credential is None:
        # Not a verified app credential: the caller must be the machine owner.
        denied = await _host_owner_refusal(request, OPERATION)
        if denied is not None:
            return denied
    elif (refused := await _switch_refusal(request, str(credential.grant_id))) is not None:
        return refused
    else:
        # It may be turned off while the body comes or the store is searched.
        request[LAST_CHECK_KEY] = functools.partial(
            _switch_refusal, request, str(credential.grant_id)
        )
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
        found = rows(await run_with_recall_deadline(_recall(request, query)), limit)
    except Exception as exc:
        # The exception's type only: its text or traceback could repeat the query.
        logger.warning("Crew API memory recall failed: %s", type(exc).__name__)
        return await _refused(request, 503, "instance_unavailable", "Global memory is unavailable")
    if credential is not None:
        # Before the row that says the results were given.
        refused = await _switch_refusal(request, str(credential.grant_id))
        if refused is not None:
            request.pop(LAST_CHECK_KEY)  # this answer is that check's own
            return refused
    await _audit(request, f"grant={grant} results={len(found)}")
    return web.json_response({"results": found})


#: Registered with its own key as ``app_route``, as the knowledge search is.
api_memory_recall = owner_route(_recall_route, OPERATION, app_route=ROUTE_KEY)
