"""The person's page reporting what it measured on a diagram board after the agent wrote.

* ``POST /api/surfaces/{surface_id}/tidy``
  ``{"token": <content token measured>, "fixes": [{"id", "h"}], "glitches": [...]}``

Owner-only cookie auth, like the rest of the person's surface routes, and refused to an
internal-secret caller. The report is about the version the page measured: when the
board has changed since, nothing is applied (409). Fixes are applied as one more step
of the board agent's, through the step engine and the surface's access rules
(:mod:`kiro_crew.surfaces.canvas_tidy`), and the findings wait for the agent's next
canvas call.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers.surfaces import _body, _deny, _from, _gate, _surface_id
from kiro_crew.surfaces import store as surfaces

logger = logging.getLogger(__name__)


class _Stop(Exception):
    def __init__(self, status: int, code: str, error: str) -> None:
        super().__init__(error)
        self.response = _deny(status, code, error)


def _tidy(surface_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Apply the page's report to the surface's canvas. Off the event loop."""
    from kiro_crew.artifacts import ArtifactConflictError, ArtifactNotFoundError, get_default_store
    from kiro_crew.surfaces import canvas_diagram, canvas_ops, canvas_pins, canvas_tidy

    try:
        fixes, glitches = canvas_tidy.clean_report(body)
    except canvas_tidy.ReportError as exc:
        raise _Stop(400, "bad_report", str(exc)) from exc
    token = body.get("token")
    if not isinstance(token, str) or not token:
        raise _Stop(400, "bad_report", "token names the version the page measured")
    record = surfaces.read(surface_id)
    target = record.target or {}
    slug = target.get("artifact")
    if target.get("adapter") != "canvas" or not isinstance(slug, str):
        raise _Stop(409, "not_a_canvas", "this surface's target is not a canvas")
    store = get_default_store()
    try:
        art = store.get(slug)
    except ArtifactNotFoundError as exc:
        raise _Stop(404, "target_missing", "the surface's canvas is gone") from exc
    if art.content_token != token:
        raise _Stop(409, "canvas_changed", "the board changed after it was measured")
    try:
        doc = canvas_ops.parse(art.content)
    except ValueError as exc:
        raise _Stop(409, "unreadable_canvas", str(exc)) from exc
    if not canvas_diagram.is_diagram_board(doc):
        raise _Stop(409, "not_a_diagram", "only a diagram board is tidied by its page")
    out, fixed = canvas_tidy.apply_fixes(
        doc,
        fixes,
        record.access_default,
        list(record.access_rules.values()),
        canvas_pins.pinned(slug),
        glitches,
    )
    version = art.version
    if fixed:
        conductor = (record.conductor or {}).get("conversation")
        try:
            saved = store.update(
                slug,
                content=canvas_ops.serialize(out),
                actor="agent",
                session_id=conductor if isinstance(conductor, str) else None,
                snapshot=True,
                expected_token=token,
            )
        except ArtifactConflictError as exc:
            raise _Stop(409, "canvas_changed", "the board changed after it was measured") from exc
        version = saved.version
    canvas_tidy.record(slug, canvas_tidy.Report(version, fixed, glitches))
    return {"slug": slug, "version": version, "fixed": fixed, "changed": bool(fixed)}


async def api_surface_tidy(request: web.Request) -> web.Response:
    """POST /api/surfaces/{surface_id}/tidy -- the page's measure of a diagram board."""
    from kiro_crew.dashboard.handlers.artifacts import _notify_artifact_update

    denied = await _gate(request, "surfaces.tidy")
    if denied is not None:
        return denied
    surface_id = _surface_id(request)
    if isinstance(surface_id, web.Response):
        return surface_id
    body = await _body(request)
    if isinstance(body, web.Response):
        return body
    try:
        result = await asyncio.to_thread(_tidy, surface_id, body)
    except _Stop as exc:
        return exc.response
    except surfaces.SurfaceError as exc:
        return _from(exc)
    if result["changed"]:
        _notify_artifact_update(request.app.get("state"), result["slug"], result["version"])
    return web.json_response({"ok": True, "version": result["version"], "fixed": result["fixed"]})
