"""The boot-path wiring of the patrol-turn write refusal: inert until a turn loads it.

Both middleware chains install :func:`patrol_handoff_middleware`. It imports nothing:
until a turn has imported :mod:`kiro_crew.conductor_patrol_model`, no patrol turn can
be running, so every request goes straight on. Once that module is loaded, its
``handoff_middleware`` judges the request.
"""

from __future__ import annotations

import sys
from typing import Any

from aiohttp import web


@web.middleware  # type: ignore[misc]
async def patrol_handoff_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    """Hand *request* to ``conductor_patrol_model.handoff_middleware`` once that is loaded."""
    patrol = sys.modules.get("kiro_crew.conductor_patrol_model")
    if patrol is None:
        return await handler(request)  # type: ignore[no-any-return]
    return await patrol.handoff_middleware(request, handler)  # type: ignore[no-any-return]
