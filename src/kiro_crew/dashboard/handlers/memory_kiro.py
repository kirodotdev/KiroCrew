"""``/api/memory/kiro``: the person's Kiro memories, read through the engine that holds them.

The read half of the RFC in https://github.com/kirodotdev/KiroCrew/pull/50392 (Phase 1). Three
routes, all GET, all for the machine owner only:

| Route | Sends |
|---|---|
| ``GET /api/memory/kiro`` | ``_kiro/memory/list`` |
| ``GET /api/memory/kiro/items/{id}`` | ``_kiro/memory/get`` |
| ``GET /api/memory/kiro/sync`` | ``_kiro/memory/getSyncStatus`` |

The caller gates run first, so a caller who is not the owner at this machine gets the
403 and learns nothing about the switch, the sign-in or the engine:

1. the host owner's own dashboard session (never a Shared Crew teammate, an app or an
   agent's internal secret);
2. the local operator at this machine (``Provenance.LOCAL_OPERATOR``): never a caller
   the Kiro relay handed over, a tailnet caller, or one the middleware did not name.

Then the gates that decide whether the source exists. Each refusal answers
``{"available": false, "reason": ...}`` and sends the engine nothing:

3. the Kiro Memory switch (``agent.orchestrator_memory``) is on;
4. nobody but the local operator can reach this Crew (``kas_memory.crew_reachable_by_others``,
   which counts an unreadable sharing state as shared);
5. the stored Kiro sign-in has not lapsed (``kas_bundle.crew_sign_in_lapsed``). This is a
   fast refusal only: that helper answers False when it cannot tell. The proof of a
   sign-in is gate 6;
6. a live, owner-stamped KAS runtime can be borrowed (``kiro_memory_engine.borrow``),
   which proves the engine is local KAS and runs under the account signed in now (it
   needs a nonempty live fingerprint equal to the process's stamp). None is ever
   started.

Every answer passes the memory redactor, keys of data-keyed maps included.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import kiro_memory_engine as engine

logger = logging.getLogger("kiro_crew.dashboard.handlers.memory_kiro")

#: The engine's own limits (``_kiro/memory/list`` in the pinned engine).
MAX_QUERY_CHARS = 200
MAX_PAGE = 100
#: An id or cursor longer than this is not one the engine issued.
MAX_TOKEN_CHARS = 4096
MEMORY_TYPES = frozenset({"USER_PREFERENCE", "SEMANTIC", "UNKNOWN"})
SORTS = frozenset({"createdAt", "updatedAt"})
DIRECTIONS = frozenset({"asc", "desc"})


def _audit(request: web.Request, operation: str, outcome: str, reason: str = "") -> None:
    """One SEL row for a refused caller, naming the subject the request claimed, as
    ``source_providers._audit_source_api`` does. A successful read writes none, as the
    other memory reads do (``memory_edit.api_memory_records``, ``memory_provider``'s item
    list): they audit refusals and writes, not reads."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=str(request.get("user") or "anonymous"),
            operation=f"memory.kiro.{operation}",
            outcome=outcome,
            source="dashboard",
            error=reason,
        )
    except Exception:  # noqa: BLE001 - an audit hiccup never fails the request
        logger.debug("kiro memory audit failed", exc_info=True)


def _caller_refusal(request: web.Request, operation: str) -> None:
    """Raise the owner refusal unless the host owner, unrelayed, is asking."""
    from kiro_crew.dashboard.handlers._shared import _owner_denial_response
    from kiro_crew.dashboard.handlers.source_providers import is_host_owner_dashboard_request
    from kiro_crew.shared_crew.contracts import Provenance
    from kiro_crew.shared_crew.decisions import request_principal

    # ``internal_auth`` is refused here as well as by the owner test: an agent's
    # internal secret never reads the owner's Kiro memories.
    owner = request.get("internal_auth") is not True and is_host_owner_dashboard_request(request)
    if owner:
        try:
            # Positive: the local operator at this machine, never a relayed, tailnet or
            # unknown caller that happens to carry the owner's subject.
            local = request_principal(request).provenance is Provenance.LOCAL_OPERATOR
        except Exception:  # noqa: BLE001 - an unreadable principal is not the local operator
            local = False
        if local:
            return
    _audit(request, operation, "denied")
    denied = _owner_denial_response(request, "Only the owner may use this route.")
    refusal = web.HTTPUnauthorized if denied.status == 401 else web.HTTPForbidden
    raise refusal(text=denied.text, content_type="application/json")


def _unavailable(reason: str) -> web.Response:
    return web.json_response({"available": False, "reason": reason})


def _source_refusal() -> str:
    """The first source gate that refuses, as a reason, or ``""``. Blocking (config reads)."""
    from kiro_crew.agent_sdk import kas_bundle, kas_memory
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        if KiroCrewConfig.load().agent.orchestrator_memory is not True:
            return "switch_off"
    except Exception:  # noqa: BLE001 - an unreadable config does not turn the source on
        return "switch_off"
    try:
        if kas_memory.crew_reachable_by_others():
            return "shared"
    except Exception:  # noqa: BLE001 - an unreadable sharing state counts as shared
        return "shared"
    try:
        if kas_bundle.crew_sign_in_lapsed():
            return "signed_out"
    except Exception:  # noqa: BLE001 - an unreadable sign-in does not open the source
        return "signed_out"
    return ""


async def _borrowed(request: web.Request, operation: str) -> engine.Borrowed | web.Response:
    """The caller gates, then the source gates; a borrowed runtime or the refusal to send."""
    _caller_refusal(request, operation)
    reason = await asyncio.to_thread(_source_refusal)
    if reason:
        return _unavailable(reason)
    borrowed = await engine.borrow(request.app["state"].sessions)
    if borrowed is None:
        return _unavailable("no_engine")
    return borrowed


def _bad(message: str) -> web.Response:
    return web.json_response({"error": message, "code": "invalid_kiro_memory_request"}, status=400)


def _filters(query: Any) -> set[str]:
    """The query's own keys. Authentication keeps its token in the query; it is not a filter."""
    return set(query) - {"token"}


def _list_params(query: Any) -> dict[str, Any] | str:
    """The engine's list params from the page's query, or an error message."""
    params: dict[str, Any] = {}
    allowed = {"q", "limit", "cursor", "type", "scope", "sort", "order"}
    if _filters(query) - allowed:
        return "Unknown filter."
    if "q" in query:
        q = query["q"].strip()
        if len(q) > MAX_QUERY_CHARS:
            return f"Search is at most {MAX_QUERY_CHARS} characters."
        if q:
            params["query"] = q
    try:
        limit = int(query.get("limit", str(MAX_PAGE)))
    except ValueError:
        return "Page size must be a number."
    if not 1 <= limit <= MAX_PAGE:
        return f"Page size must be 1 to {MAX_PAGE}."
    params["limit"] = limit
    if "cursor" in query:
        cursor = query["cursor"]
        if not cursor or len(cursor) > MAX_TOKEN_CHARS:
            return "Invalid page cursor."
        params["cursor"] = cursor
    types = query.getall("type", [])
    if any(t not in MEMORY_TYPES for t in types):
        return "Unknown memory type."
    if types:
        params["memoryTypes"] = list(dict.fromkeys(types))
    scopes = query.getall("scope", [])
    if any(not s or len(s) > MAX_TOKEN_CHARS for s in scopes):
        return "Invalid scope."
    if scopes:
        params["scopes"] = list(dict.fromkeys(scopes))
    if "sort" in query:
        if query["sort"] not in SORTS:
            return "Unknown sort."
        params["sort"] = query["sort"]
    if "order" in query:
        if query["order"] not in DIRECTIONS:
            return "Order must be asc or desc."
        params["sortDirection"] = query["order"]
    return params


def _redacted(body: dict[str, Any]) -> dict[str, Any]:
    """*body* through the memory redactor, keys included.

    The redactor rewrites values, never keys, and ``counts.byScope`` (and any other map
    the engine keys by data) is keyed by scope name. A key the redaction would change is
    dropped, as ``memory_edit._redacted_facets`` drops a facet value.
    """
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    return _redact_memory_field(_without_redactable_keys(body))


def _without_redactable_keys(value: Any) -> Any:
    """*value* with every dict key the memory redactor would change dropped, at any depth."""
    from kiro_crew.dashboard.handlers._shared import _redact_memory_field

    if isinstance(value, list):
        return [_without_redactable_keys(v) for v in value]
    if not isinstance(value, dict):
        return value
    return {
        k: _without_redactable_keys(v)
        for k, v in value.items()
        if not isinstance(k, str) or _redact_memory_field(k) == k
    }


async def _answer(
    borrowed: engine.Borrowed, operation: str, method: str, params: dict[str, Any]
) -> web.Response:
    try:
        result = await engine.send(borrowed, method, params)
    except engine.EngineUnavailable as exc:
        return _unavailable(exc.reason)
    # ``available`` is set last, so no engine field can replace it.
    return web.json_response({**_redacted(result), "available": True})


async def api_memory_kiro_list(request: web.Request) -> web.Response:
    """GET /api/memory/kiro: one page of the person's Kiro memories."""
    borrowed = await _borrowed(request, "list")
    if isinstance(borrowed, web.Response):
        return borrowed
    params = _list_params(request.query)
    if isinstance(params, str):
        return _bad(params)
    return await _answer(borrowed, "list", "_kiro/memory/list", params)


async def api_memory_kiro_item(request: web.Request) -> web.Response:
    """GET /api/memory/kiro/items/{id}: one memory in full."""
    borrowed = await _borrowed(request, "get")
    if isinstance(borrowed, web.Response):
        return borrowed
    memory_id = request.match_info.get("id", "")
    if not memory_id or len(memory_id) > MAX_TOKEN_CHARS or _filters(request.query):
        return _bad("Invalid memory id.")
    return await _answer(borrowed, "get", "_kiro/memory/get", {"id": memory_id})


async def api_memory_kiro_sync(request: web.Request) -> web.Response:
    """GET /api/memory/kiro/sync: whether the memories are in sync with the account."""
    borrowed = await _borrowed(request, "sync")
    if isinstance(borrowed, web.Response):
        return borrowed
    if _filters(request.query):
        return _bad("This route takes no query.")
    return await _answer(borrowed, "sync", "_kiro/memory/getSyncStatus", {})
