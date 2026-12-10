"""The person's surface routes: create, read, write and delete a surface.

Owner-only cookie auth, the gate every state-changing artifact route uses. An
internal-secret caller (an agent's MCP server) is refused here even when the
transport admitted it: the entry types this door writes (who conducts the surface,
what agents may change) are the person's alone, and the agent half has its own door,
:mod:`kiro_crew.dashboard.handlers.surface_agent`.

* ``POST   /api/surfaces``                 ``{"artifact", "name"?, "adopt"?}`` -> the new record.
  ``adopt`` names the artifact's companion chat: on a canvas it becomes the
  surface's conductor, tagged once and named by the unit in the same request.
* ``GET    /api/surfaces/{surface_id}``    -> the record
* ``POST   /api/surfaces/{surface_id}/entries`` ``{"type", "data"}`` -> the record
* ``DELETE /api/surfaces/{surface_id}``
* ``GET    /api/artifacts/{slug}/surfaces`` -> the artifact's live surfaces

Every entry this door writes is stamped ``src: "dashboard"``. A conductor entry must
name a conversation whose ``surface_tag`` already points at this surface: the tag and
the entry together are what lets the conversation's tools act on the surface, so
neither half is accepted alone.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from aiohttp import web

from kiro_crew.crew_log.entry_types import SURFACE_CONDUCTOR_SET_TYPE
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.surfaces import store as surfaces
from kiro_crew.surfaces.tag import SURFACE_ID_RE

#: The largest request body this door reads.
MAX_BODY_BYTES = 64 * 1024


def _deny(status: int, code: str, error: str) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


def _from(exc: surfaces.SurfaceError) -> web.Response:
    return _deny(exc.status, exc.code, str(exc))


async def _gate(request: web.Request, operation: str) -> web.Response | None:
    if request.get("internal_auth") is True:
        return _deny(403, "person_only", "this route is the person's; agents use their tools")
    return await require_owner_dashboard_request(request, operation)


async def _body(request: web.Request) -> "dict[str, Any] | web.Response":
    if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
        return _deny(413, "body_too_large", f"the body is limited to {MAX_BODY_BYTES} bytes")
    try:
        raw = await request.content.read(MAX_BODY_BYTES + 1)
    except Exception:
        return _deny(400, "invalid_json", "invalid JSON body")
    if len(raw) > MAX_BODY_BYTES:
        return _deny(413, "body_too_large", f"the body is limited to {MAX_BODY_BYTES} bytes")
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return _deny(400, "invalid_json", "invalid JSON body")
    if not isinstance(body, dict):
        return _deny(400, "invalid_json", "the body must be a JSON object")
    return body


def _surface_id(request: web.Request) -> "str | web.Response":
    surface_id = request.match_info.get("surface_id", "")
    if not SURFACE_ID_RE.match(surface_id):
        return _deny(404, "surface_not_found", "no such surface")
    return surface_id


def _store() -> Any:
    from kiro_crew.artifacts import get_default_store

    return get_default_store()


async def api_surface_create(request: web.Request) -> web.Response:
    """POST /api/surfaces -- a new surface over an artifact."""
    denied = await _gate(request, "surfaces.create")
    if denied is not None:
        return denied
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    slug = body.get("artifact")
    if not isinstance(slug, str) or not slug:
        return _deny(400, "artifact_required", "'artifact' must name an artifact slug")
    adopt = body.get("adopt")
    slot: Any = None
    if adopt is not None:
        slot, refused = _adoptable(request, adopt, slug)
        if refused is not None:
            return refused
        if await asyncio.to_thread(_adapter_of, slug) not in ADOPTING_ADAPTERS:
            return _deny(400, "adopt_refused", "only a canvas surface adopts its companion chat")
    try:
        record = await asyncio.to_thread(surfaces.create, _store(), slug, name=body.get("name"))
    except surfaces.SurfaceError as exc:
        return _from(exc)
    if slot is not None and isinstance(adopt, str):
        adopted = await _adopt(request, slot, adopt, record.id)
        if isinstance(adopted, web.Response):
            return adopted
        record = adopted
    return web.json_response({"ok": True, "surface": record.to_dict()}, status=201)


#: The adapters whose surface takes over the artifact's companion chat as its
#: conductor. Every other kind keeps the companion chat as it is.
ADOPTING_ADAPTERS = frozenset({"canvas"})


def _adapter_of(slug: str) -> str:
    """The adapter a surface over *slug* would read it with; ``""`` for no such artifact."""
    try:
        return surfaces.adapter_for_kind(_store().get(slug).kind)
    except Exception:
        return ""


def _adoptable(request: web.Request, adopt: Any, slug: str) -> "tuple[Any, web.Response | None]":
    """The companion slot *adopt* names, or why it cannot become this artifact's conductor."""
    if not isinstance(adopt, str) or not adopt:
        return None, _deny(400, "adopt_refused", "'adopt' must name a conversation")
    state = request.app.get("state")
    slot = state.get_slot(adopt) if state is not None else None
    if slot is None:
        return None, _deny(400, "adopt_refused", "no such conversation")
    if getattr(slot, "_app", None):
        return None, _deny(400, "adopt_refused", "an app's conversation cannot conduct a surface")
    if getattr(slot, "_artifact", "") != slug:
        return None, _deny(400, "adopt_refused", "that conversation is not this artifact's chat")
    if _conducts_a_listed_surface(adopt, slot, slug):
        return None, _deny(409, "already_on_surface", "that conversation is already on a surface")
    return slot, None


def _conducts_a_listed_surface(slot_key: str, slot: Any, slug: str) -> bool:
    """Whether a surface this artifact still lists names *slot* as its conductor.

    A tag alone is not enough to refuse: a chat outlives a deleted artifact, and the
    next artifact minted with the same slug takes it as its companion. That chat's
    tag then names a surface nobody lists any more, which grants nothing, so the
    chat may be tagged again.
    """
    from kiro_crew.surfaces.ownership import surface_owning

    owning = surface_owning(slot_key, slot)
    if owning is None:
        return False
    try:
        return owning in _store().get(slug).surfaces
    except Exception:  # noqa: BLE001 - no artifact to list it: refused further on
        return False


async def _adopt_into(
    request: web.Request, surface_id: str, conversation: Any
) -> web.Response | None:
    """Tag *conversation* for the existing surface *surface_id*, or say why not.

    A slot already tagged for this same surface passes untouched, so a retry after a
    lost answer is harmless.
    """
    try:
        record = await asyncio.to_thread(surfaces.read, surface_id)
    except surfaces.SurfaceError as exc:
        return _from(exc)
    target = record.target or {}
    if target.get("adapter") not in ADOPTING_ADAPTERS:
        return _deny(400, "adopt_refused", "only a canvas surface adopts its companion chat")
    state = request.app.get("state")
    slot = (
        state.get_slot(conversation)
        if state is not None and isinstance(conversation, str)
        else None
    )
    if slot is not None and (getattr(slot, "_surface_tag", None) or {}).get("id") == surface_id:
        return None
    slot, refused = _adoptable(request, conversation, str(target.get("artifact") or ""))
    if refused is not None:
        return refused
    _tag(request, slot, surface_id)
    return None


def _tag(request: web.Request, slot: Any, surface_id: str) -> None:
    from kiro_crew.surfaces.tag import surface_tag

    slot._surface_tag = surface_tag({"id": surface_id})
    slot._dirty = True
    state = request.app.get("state")
    if state is not None:
        state.push_slots_update()


async def _adopt(
    request: web.Request, slot: Any, slot_key: str, surface_id: str
) -> "Any | web.Response":
    """Tag *slot* for the surface once, then name it as the conductor.

    The tag is written first: a crash before the entry leaves a tag the unit does not
    name back, which grants nothing, and the page adopts again on its next message.
    """
    _tag(request, slot, surface_id)
    data = {"conversation": slot_key, "agent": getattr(slot, "agent", "") or "kirocrew"}
    try:
        return await asyncio.to_thread(
            surfaces.append,
            surface_id,
            SURFACE_CONDUCTOR_SET_TYPE,
            data,
            src="dashboard",
            allowed=surfaces.PERSON_TYPES,
        )
    except surfaces.SurfaceError as exc:
        return _from(exc)


async def api_surface_get(request: web.Request) -> web.Response:
    """GET /api/surfaces/{surface_id} -- the surface record."""
    denied = await _gate(request, "surfaces.read")
    if denied is not None:
        return denied
    surface_id = _surface_id(request)
    if isinstance(surface_id, web.Response):
        return surface_id
    try:
        record = await asyncio.to_thread(surfaces.read, surface_id)
    except surfaces.SurfaceError as exc:
        return _from(exc)
    return web.json_response({"surface": record.to_dict()})


def _tag_refusal(request: web.Request, surface_id: str, entry_type: str, data: Any) -> str:
    """Why the conversation an entry names cannot be bound, or ``""`` when it can."""
    if entry_type != SURFACE_CONDUCTOR_SET_TYPE:
        return ""
    conversation = data.get("conversation") if isinstance(data, dict) else None
    if not isinstance(conversation, str) or not conversation:
        return "the entry must name a conversation"
    state = request.app.get("state")
    slot = state.get_slot(conversation) if state is not None else None
    if slot is None:
        return "no such conversation"
    tag = getattr(slot, "_surface_tag", None) or {}
    if tag.get("id") != surface_id:
        return "that conversation was not started for this surface"
    return ""


async def api_surface_append(request: web.Request) -> web.Response:
    """POST /api/surfaces/{surface_id}/entries -- one entry the person writes."""
    denied = await _gate(request, "surfaces.append")
    if denied is not None:
        return denied
    surface_id = _surface_id(request)
    if isinstance(surface_id, web.Response):
        return surface_id
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    entry_type, data = body.get("type"), body.get("data")
    if not isinstance(entry_type, str) or not isinstance(data, dict):
        return _deny(400, "bad_entry", "send {'type': <entry type>, 'data': {...}}")
    if body.get("adopt") is True and entry_type == SURFACE_CONDUCTOR_SET_TYPE:
        # A surface that exists already (a section was protected first) adopting the
        # artifact's companion chat: the same checks and the same once-only tag.
        adopted = await _adopt_into(request, surface_id, data.get("conversation"))
        if adopted is not None:
            return adopted
    refusal = _tag_refusal(request, surface_id, entry_type, data)
    if refusal:
        return _deny(409, "conversation_not_tagged", refusal)
    try:
        record = await asyncio.to_thread(
            surfaces.append,
            surface_id,
            entry_type,
            data,
            src="dashboard",
            allowed=surfaces.PERSON_TYPES,
        )
    except surfaces.SurfaceError as exc:
        return _from(exc)
    return web.json_response({"ok": True, "surface": record.to_dict()})


async def api_surface_delete(request: web.Request) -> web.Response:
    """DELETE /api/surfaces/{surface_id} -- remove the surface and its unit."""
    denied = await _gate(request, "surfaces.delete")
    if denied is not None:
        return denied
    surface_id = _surface_id(request)
    if isinstance(surface_id, web.Response):
        return surface_id
    try:
        await asyncio.to_thread(surfaces.delete, _store(), surface_id)
    except surfaces.SurfaceError as exc:
        return _from(exc)
    return web.json_response({"ok": True})


async def api_artifact_surfaces(request: web.Request) -> web.Response:
    """GET /api/artifacts/{slug}/surfaces -- the artifact's live surfaces.

    An id whose unit is gone is dropped from the artifact as part of the read, which
    is what opening an artifact does with a surface that no longer exists.
    """
    denied = await _gate(request, "surfaces.list")
    if denied is not None:
        return denied
    slug = request.match_info.get("slug", "")
    try:
        live = await asyncio.to_thread(surfaces.live_surfaces, _store(), slug)
    except surfaces.SurfaceError as exc:
        return _from(exc)
    return web.json_response({"surfaces": [record.to_dict() for record in live]})
