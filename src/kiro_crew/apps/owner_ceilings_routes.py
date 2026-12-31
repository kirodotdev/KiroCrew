"""The owner's routes for an app's owner-only ceiling files (``apps/owner_ceilings.py``).

``GET /api/apps/{name}/owner-ceilings``
    Every ceiling the installed app's ``app.json`` declares (``ownerCeilings``): its
    declaration, its ``state`` (``ok``, ``absent``, ``unreadable``, ``corrupt``,
    ``outside_shape`` or ``refused``), its ``revision`` and, in a state a save may go
    over, its ``values``.

``PUT /api/apps/{name}/owner-ceilings/{file}`` with ``{"values": {...}, "revision": "..."}``
    The owner's save of one declared ceiling. Answers the new view.

Both are the owner's dashboard only, the read included, because the values are the
owner's and the app reads its file itself: 403 for an app token (the app's own
included, though the path sits in its namespace), for an internal caller (an agent's
MCP tools and kiro-cli) and for any session the owner gate does not admit. Every
refusal and every write leaves one Security Event Log row; the write's ``allowed`` row
is written fail-closed before the file is published, so no save lands unrecorded.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from aiohttp import web

from kiro_crew.apps import owner_ceilings
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: The largest save body read: a ceiling's values.
MAX_BODY_BYTES = 256 * 1024

_READ_OPERATION = "apps.owner_ceilings.read"
_WRITE_OPERATION = "apps.owner_ceilings.write"

_STATUS_FOR_CODE = {
    "owner_ceiling_invalid": 400,
    "owner_ceiling_changed": 409,
    "owner_ceiling_unreadable": 409,
    "owner_ceiling_corrupt": 409,
    "owner_ceiling_outside_shape": 409,
    "owner_ceiling_too_large": 413,
}


def _audit(
    request: web.Request,
    operation: str,
    outcome: str,
    resources: str,
    error: str = "",
    *,
    critical: bool = False,
) -> None:
    """One SEL row. Only a ``critical`` row raises when it cannot be written."""
    try:
        sel().log_api_access(
            caller=str(request.get("app") or request.get("user") or "unknown"),
            operation=operation,
            outcome=outcome,
            source="app_routes",
            resources=resources,
            error=error,
            critical=critical,
        )
    except Exception:
        if critical:
            raise
        logger.debug("SEL audit for an app's owner ceiling failed", exc_info=True)


def _refused(code: str, error: str, status: int) -> web.Response:
    return web.json_response({"code": code, "error": error}, status=status)


async def _owner_refusal(request: web.Request, operation: str) -> web.Response | None:
    """A 403 unless the caller is the owner's own dashboard session."""
    if request.get("app"):
        _audit(request, operation, "denied", request.path, "app token")
        return _refused("app_token_forbidden", "only the owner may see or change this", 403)
    if request.get("internal_auth") is True:
        _audit(request, operation, "denied", request.path, "internal caller")
        return _refused("dashboard_session_required", "only the owner may see or change this", 403)
    from kiro_crew.dashboard.handlers._shared import (  # noqa: PLC0415
        require_owner_dashboard_request,
    )

    return await require_owner_dashboard_request(request, operation)


def _declarations(name: str) -> list[dict[str, Any]] | None:
    """The installed app's declared ceilings, or ``None`` when no manifest reads."""
    from kiro_crew.apps.manager import get_app_manifest  # noqa: PLC0415

    manifest = get_app_manifest(name)
    if manifest is None:
        return None
    return list(manifest.ownerCeilings)


def _read_all(name: str) -> dict[str, Any] | None:
    declarations = _declarations(name)
    if declarations is None:
        return None
    return {
        "ceilings": [
            owner_ceilings.read_ceiling(name, declaration).to_dict() for declaration in declarations
        ]
    }


async def handle_read_ceilings(request: web.Request) -> web.Response:
    """``GET /api/apps/{name}/owner-ceilings``: every declared ceiling and its values."""
    denied = await _owner_refusal(request, _READ_OPERATION)
    if denied is not None:
        return denied
    name = request.match_info["name"]
    body = await asyncio.to_thread(_read_all, name)
    if body is None:
        _audit(request, _READ_OPERATION, "denied", f"name={name!r}", "app_not_installed")
        return _refused("app_not_installed", "app is not installed", 404)
    for ceiling in body["ceilings"]:
        if ceiling["state"] == owner_ceilings.STATE_REFUSED:
            resources = f"name={name!r} file={ceiling['file']!r}"
            _audit(request, _READ_OPERATION, "denied", resources, ceiling.get("error", ""))
    return web.json_response(body)


async def handle_write_ceiling(request: web.Request) -> web.Response:
    """``PUT /api/apps/{name}/owner-ceilings/{file}``: the owner saves one ceiling."""
    denied = await _owner_refusal(request, _WRITE_OPERATION)
    if denied is not None:
        return denied
    name, file = request.match_info["name"], request.match_info["file"]
    resources = f"name={name!r} file={file!r}"

    def refuse(code: str, error: str, status: int) -> web.Response:
        _audit(request, _WRITE_OPERATION, "denied", resources, code)
        return _refused(code, error, status)

    from kiro_crew.dashboard.handlers._shared import read_capped_body  # noqa: PLC0415

    raw = await read_capped_body(request, MAX_BODY_BYTES)
    if raw is None:
        return refuse("body_too_large", "the request is too large", 413)
    try:
        payload = json.loads(raw.decode(request.charset or "utf-8"))
    except (LookupError, RecursionError, ValueError):
        return refuse("bad_request", "the body must be JSON", 400)
    if not isinstance(payload, dict):
        return refuse("bad_request", "the body must be a JSON object", 400)
    declarations = await asyncio.to_thread(_declarations, name)
    if declarations is None:
        return refuse("app_not_installed", "app is not installed", 404)
    declaration = next((d for d in declarations if d["file"] == file), None)
    if declaration is None:
        return refuse("owner_ceiling_not_declared", "the app declares no such ceiling", 404)

    def before_publish(keys: list[str]) -> None:
        _audit(
            request,
            _WRITE_OPERATION,
            "allowed",
            f"{resources} keys={keys!r}",
            critical=True,
        )

    try:
        view = await asyncio.to_thread(
            owner_ceilings.write_ceiling,
            name,
            declaration,
            payload.get("values"),
            payload.get("revision"),
            before_publish=before_publish,
        )
    except owner_ceilings.CeilingWriteRefused as exc:
        return refuse(exc.code, str(exc), _STATUS_FOR_CODE.get(exc.code, 403))
    except Exception:
        logger.warning("could not save an app's owner ceiling", exc_info=True)
        _audit(request, _WRITE_OPERATION, "failed", resources, "owner_ceiling_not_saved")
        return _refused("owner_ceiling_not_saved", "the setting was not saved", 500)
    return web.json_response(view.to_dict())


def register_owner_ceiling_routes(app: web.Application) -> None:
    """Mount both routes; called before the app route registry's catch-all."""
    app.router.add_get("/api/apps/{name}/owner-ceilings", handle_read_ceilings)
    app.router.add_put("/api/apps/{name}/owner-ceilings/{file}", handle_write_ceiling)


__all__ = ["handle_read_ceilings", "handle_write_ceiling", "register_owner_ceiling_routes"]
