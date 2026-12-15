"""POST /api/autonudge/{loop_id}/perpetual: the owner's Perpetual switch.

Thin HTTP mapping over :func:`kiro_crew.autonudge_perpetual_authz.authorize_and_set_perpetual`,
which owns the rules, the grant record and the audit. The route is owner-only: an
app token is refused, and no agent tool names it, so a crewmate cannot press its
own switch.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.autonudge import get_instance as _autonudge_get
from kiro_crew.autonudge_perpetual_authz import authorize_and_set_perpetual, perpetual_state
from kiro_crew.dashboard.handlers.autonudge import (
    _audit_monitor_access,
    _monitor_error,
    _request_app,
    _require_monitor_owner,
)

logger = logging.getLogger(__name__)


async def api_autonudge_perpetual(request: web.Request) -> web.Response:
    """Turn Perpetual mode on or off for one crewmate loop; body ``{"enabled": bool}``."""
    app = _request_app(request)
    if app:
        await _audit_monitor_access(
            request,
            "autonudge_perpetual",
            "denied",
            error=f"app:{app} perpetual switch is owner-only",
        )
        return _monitor_error(
            "Perpetual mode is the owner's switch", "dashboard_owner_required", status=403
        )
    denied = await _require_monitor_owner(request, "autonudge_perpetual")
    if denied is not None:
        return denied
    try:
        body: Any = await request.json()
    except ValueError:
        return _monitor_error("body must be JSON", "invalid_body")
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        return _monitor_error("enabled must be true or false", "invalid_body")
    loop, error, status = await authorize_and_set_perpetual(
        svc=_autonudge_get(),
        loop_id=request.match_info["loop_id"],
        enabled=body["enabled"],
        source="dashboard",
        caller=request.remote or "",
    )
    if error:
        return _monitor_error(error, "perpetual_refused", status=status)
    state = await asyncio.to_thread(perpetual_state, loop) if loop else "none"
    return web.json_response({"ok": True, "perpetual": state})
