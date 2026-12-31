"""The pictures of a canvas artifact: upload one and fetch it back.

- ``POST /api/artifacts/{slug}/assets``: the request body is the picture's raw bytes.
  Answers the stored name and the path a canvas document refers to it by.
- ``GET /api/artifacts/{slug}/assets/{name}``: the picture, with the type found from its
  bytes. A name is the SHA-256 of the bytes, so the answer never changes.

Storage, the size limit and the sweep that removes unused pictures live in
:mod:`kiro_crew.artifacts_canvas_assets`.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.artifacts import ArtifactError, ArtifactNotFoundError, get_default_store
from kiro_crew.artifacts_canvas_assets import MAX_CANVAS_ASSET_BYTES
from kiro_crew.dashboard.handlers._shared import (
    _is_restricted_session,
    read_capped_body,
    require_owner_for_dashboard_caller,
)
from kiro_crew.dashboard.handlers.artifacts_parts.route_plumbing import (
    _audit,
    _err,
    _json_response,
    _non_owner_refusal,
    _run_off_loop,
    logger,
)


async def api_canvas_asset_upload(request: web.Request) -> web.Response:
    owner_denied = await _non_owner_refusal(request, "artifacts.canvas_asset_upload")
    if owner_denied is not None:
        return owner_denied
    slug = request.match_info.get("slug", "")
    state = request.app.get("state")
    if state is None or _is_restricted_session(state, request):
        _audit(
            tool="canvas_asset_upload",
            request=request,
            outcome="denied",
            error="restricted session" if state is not None else "missing dashboard state",
            extra={"slug": slug},
        )
        return _err("restricted session cannot add images to artifacts", status=403)
    data = await read_capped_body(request, MAX_CANVAS_ASSET_BYTES)
    if data is None:
        return _err(f"image exceeds {MAX_CANVAS_ASSET_BYTES} bytes", status=413)
    store = get_default_store()
    try:
        stored = await _run_off_loop(lambda: store.add_canvas_asset(slug, data))
    except ArtifactNotFoundError as exc:
        return _err(str(exc), status=404)
    except ArtifactError as exc:
        _audit(
            tool="canvas_asset_upload",
            request=request,
            outcome="denied",
            error=str(exc),
            extra={"slug": slug},
        )
        return _err(str(exc))
    except OSError as exc:
        logger.warning("canvas image write failed for %s: %s", slug, exc)
        return _err("could not store image", status=500)
    _audit(
        tool="canvas_asset_upload",
        request=request,
        outcome="ok",
        extra={"slug": slug, "name": stored["name"], "bytes": len(data)},
    )
    return _json_response(stored)


async def api_canvas_asset_read(request: web.Request) -> web.Response:
    denied = await require_owner_for_dashboard_caller(request, "artifacts.canvas_asset_read")
    if denied is not None:
        return denied
    slug = request.match_info.get("slug", "")
    name = request.match_info.get("name", "")
    store = get_default_store()
    try:
        data, mime = await _run_off_loop(lambda: store.read_canvas_asset(slug, name))
    except ArtifactNotFoundError as exc:
        return _err(str(exc), status=404)
    except ArtifactError as exc:
        return _err(str(exc))
    except OSError as exc:
        logger.warning("canvas image read failed for %s: %s", slug, exc)
        return _err("could not read image", status=500)
    return web.Response(
        body=data,
        content_type=mime,
        headers={
            # ``private``: behind token auth, so a shared cache must not keep a copy.
            # The name is the bytes' hash, so the browser may keep it for good.
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )
