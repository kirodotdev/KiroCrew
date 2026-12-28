"""Owner-directed memory selection, preview and atomic editing."""

from __future__ import annotations

import asyncio
import secrets

from aiohttp import web
from multidict import MultiDict

from kiro_crew import memory_edit, memory_record_facets
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.validation import LESSON_LIST_OFFSET_MAX

from ._shared import (
    _admin_store,
    _audit,
    _redact_memory_field,
    _store_unavailable,
    read_bounded_json,
    require_owner_dashboard_request,
    vector_memory_for_store,
)
from .memory import _memory_write_gate


def _secret(state) -> bytes:
    # One process-local key invalidates previews on gateway restart. It holds no
    # selected content and is never shared with model or browser credentials.
    key = getattr(state, "_memory_edit_preview_key", None)
    if key is None:
        key = secrets.token_bytes(32)
        state._memory_edit_preview_key = key
    return key


# Every query parameter GET /api/memory/records reads; any other is refused.
_RECORD_PARAMS = {
    "store",
    "q",
    "kind",
    "limit",
    "offset",
    "token",
    "sort",
    "order",
    "facets",
    "ref",
    "conf_min",
    "conf_max",
    "since",
    "until",
    "date_field",
    "mode",
    "weak",
    "box",
    "box_layout",
    "box_kinds",
    *memory_record_facets.FACET_GROUPS,
}


def _error(exc: memory_edit.MemoryEditError) -> web.Response:
    return web.json_response({"error": str(exc), "code": exc.code}, status=exc.status)


#: Largest body ``POST /api/memory/records`` reads: a box per disc of the
#: largest store the graph draws (``memory_record_facets.MAX_DISC_BOXES``).
_RECORDS_BODY_BYTES = 256 * 1024


def _body_params(body: dict) -> MultiDict:
    """The record list's parameters from a JSON body, as its query string holds
    them: each a string or a list of strings (a repeated parameter), the box
    (``box``) a list of disc boxes, checked where the filters are."""
    params: MultiDict = MultiDict()
    for key, value in body.items():
        if key == "box":
            params.add(key, value)
        elif isinstance(value, str):
            params.add(key, value)
        elif isinstance(value, list) and all(isinstance(v, str) for v in value):
            for v in value:
                params.add(key, v)
        else:
            raise memory_edit.MemoryEditError("Invalid memory filter.")
    return params


async def api_memory_records(request: web.Request) -> web.Response:
    refusal = await require_owner_dashboard_request(request, "memory.records")
    if refusal is not None:
        return refusal
    # A graph box select names a box per disc it covers, more than a URL holds:
    # the same parameters then come as a JSON body (POST), the box as its list.
    body = None
    if request.method == "POST":
        body, refusal = await read_bounded_json(request, max_bytes=_RECORDS_BODY_BYTES)
        if refusal is not None:
            return refusal
    name, refusal = await _admin_store(request, "memory.records", body)
    if refusal is not None:
        return refusal
    try:
        # The body form is for a box select only; any other list goes by GET.
        if body is not None and "box" not in body:
            raise memory_edit.MemoryEditError("Invalid memory filter.")
        params = request.query if body is None else _body_params(body)
        # Authentication retains its token in the query; it is not a record filter.
        if set(params) - _RECORD_PARAMS:
            raise memory_edit.MemoryEditError("Invalid memory filter.")
        sort = params.get("sort") or None
        direction = params.get("order", "desc")
        if direction not in ("asc", "desc"):
            raise memory_edit.MemoryEditError("Order must be asc or desc.")
        want_facets = params.get("facets", "0")
        if want_facets not in ("0", "1"):
            raise memory_edit.MemoryEditError("Facets must be 0 or 1.")
        mode = params.get("mode", "words")
        if mode not in ("words", "meaning"):
            raise memory_edit.MemoryEditError("Mode must be words or meaning.")
        want_weak = params.get("weak", "0")
        if want_weak not in ("0", "1"):
            raise memory_edit.MemoryEditError("Weak must be 0 or 1.")
        filters: dict = {
            group: params.getall(group)
            for group in memory_record_facets.FACET_GROUPS
            if group in params
        }
        if "ref" in params:
            filters["ref"] = params.getall("ref")
        # A memory graph box selection: every record the graph places inside it.
        if "box" in params:
            filters["box"] = params["box"]
        if "box_kinds" in params:
            filters["box_kinds"] = params.getall("box_kinds")
        for bound in ("conf_min", "conf_max", "since", "until", "date_field", "box_layout"):
            if bound in params:
                filters[bound] = params[bound]
        query: dict = {key: params[key] for key in ("q", "kind") if key in params}
        if filters:
            query["filters"] = filters
        tier = await vector_memory_for_store(request.app["state"], name)
        if tier is None:
            return _store_unavailable(name)
        try:
            limit, offset = int(params.get("limit", "50")), int(params.get("offset", "0"))
        except ValueError:
            raise memory_edit.MemoryEditError("Page size and offset must be integers.") from None
        result = await asyncio.to_thread(
            memory_edit.list_records,
            tier,
            query,
            limit=limit,
            offset=offset,
            sort=sort,
            descending=direction == "desc",
            facets=want_facets == "1",
            meaning=mode == "meaning",
            weak=want_weak == "1",
            # The owner's list also shows a removed record that holds a pending proposal.
            reviewable=True,
        )
    except memory_edit.MemoryEditError as exc:
        return _error(exc)
    except (OSError, sqlite3.Error):
        return _store_unavailable(name)
    if "facets" in result:
        result["facets"] = _redacted_facets(result["facets"])
    return web.json_response(_redact_memory_field(result))


def _redacted_facets(facets: dict) -> dict:
    """Drop every facet value the memory redaction would change.

    The response redaction rewrites values, never keys, and a facet value is a
    key here. A redacted label would also not select its rows, so the
    bucket goes instead of showing a placeholder.
    """
    return {
        group: {
            value: count for value, count in counts.items() if _redact_memory_field(value) == value
        }
        for group, counts in facets.items()
    }


async def api_memory_records_refresh(request: web.Request) -> web.Response:
    refusal = await require_owner_dashboard_request(request, "memory.records.refresh")
    if refusal is not None:
        return refusal
    body, refusal = await read_bounded_json(request, max_bytes=512 * 1024)
    if refusal is not None:
        return refusal
    assert body is not None
    name, refusal = await _admin_store(request, "memory.records.refresh", body)
    if refusal is not None:
        return refusal
    try:
        tier = await vector_memory_for_store(request.app["state"], name)
        if tier is None:
            return _store_unavailable(name)
        result = await asyncio.to_thread(
            memory_edit.refresh_records,
            tier,
            body.get("items"),
            selection=body.get("selection"),
            reviewable=True,
        )
    except memory_edit.MemoryEditError as exc:
        return _error(exc)
    except (OSError, sqlite3.Error):
        return _store_unavailable(name)
    return web.json_response(_redact_memory_field(result))


async def api_memory_record_history(request: web.Request) -> web.Response:
    refusal = await require_owner_dashboard_request(request, "memory.records.history")
    if refusal is not None:
        return refusal
    name, refusal = await _admin_store(request, "memory.records.history")
    if refusal is not None:
        return refusal
    try:
        tier = await vector_memory_for_store(request.app["state"], name)
        if tier is None:
            return _store_unavailable(name)
        try:
            limit = int(request.query.get("limit", "25"))
            # Ceiling only, before ``record_history`` binds it as a SQLite
            # parameter (see ``clamp_query_offset``). The floor stays with the
            # library: it refuses a negative offset with a 400 of its own, and
            # this body echoes no offset, so folding one to 0 would hide it.
            offset = min(int(request.query.get("offset", "0")), LESSON_LIST_OFFSET_MAX)
        except ValueError:
            raise memory_edit.MemoryEditError("Page size and offset must be integers.") from None
        result = await asyncio.to_thread(
            memory_edit.record_history,
            tier,
            {"kind": request.query.get("kind"), "id": request.query.get("id")},
            limit=limit,
            offset=offset,
        )
    except memory_edit.MemoryEditError as exc:
        return _error(exc)
    except (OSError, sqlite3.Error):
        return _store_unavailable(name)
    return web.json_response(_redact_memory_field(result))


async def _bulk(request: web.Request, *, apply: bool) -> web.Response:
    operation = "memory.bulk.apply" if apply else "memory.bulk.preview"
    refusal = await require_owner_dashboard_request(request, operation)
    if refusal is not None:
        return refusal
    body, refusal = await read_bounded_json(request, max_bytes=512 * 1024)
    if refusal is not None:
        return refusal
    assert body is not None
    name, refusal = await _admin_store(request, operation, body)
    if refusal is not None:
        return refusal
    # Gated on the store the body names, which a provider can leave on Crew memory.
    refusal = await _memory_write_gate(request.app["state"], request, operation, store=name)
    if refusal is not None:
        return refusal
    try:
        state = request.app["state"]
        tier = await vector_memory_for_store(state, name)
        if tier is None:
            return _store_unavailable(name)
        secret = _secret(state)
        if apply:
            result = await asyncio.to_thread(
                memory_edit.apply_edit, tier, name, secret, body.get("preview_id")
            )
        else:
            result = await asyncio.to_thread(memory_edit.preview_edit, tier, name, secret, body)
    except memory_edit.MemoryEditError as exc:
        return _error(exc)
    except (OSError, sqlite3.Error):
        return _store_unavailable(name)
    if apply:
        await _audit(
            request, operation, "success", f"{name or 'default'}:{result['changed_count']}"
        )
    return web.json_response(_redact_memory_field(result))


async def api_memory_bulk_preview(request: web.Request) -> web.Response:
    return await _bulk(request, apply=False)


async def api_memory_bulk_apply(request: web.Request) -> web.Response:
    return await _bulk(request, apply=True)
