"""Switch a remote server's sharing back on (the Sharing page's switch, on).

A sibling of :mod:`kiro_crew.dashboard.handlers.mcp_gateway_stubs`, whose set-stub route
hands a remote server's ``stub: true`` here. It is not one of the ``mcp`` facade's
owners: the names it reads from them are looked up when it runs.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.config.loader import _resolve_stub_overrides
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.dashboard.handlers.mcp")


async def drop_remote_opt_out(request: web.Request, name: str) -> web.Response:
    """Switch sharing back on for the remote server *name*.

    A remote server has no launch to approve, so there is no approval step: the switch
    only drops the operator's opt-out (``stub_overrides[name] = false``), which the
    shared session and the Sharing rows both read. New chats pick it up at once."""
    from kiro_crew.config.loader import (
        ConfigReadError,
        ConfigWriteRefused,
        config_path,
        update_config_locked,
    )
    from kiro_crew.dashboard.handlers import mcp as facade
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    _MCP_GATEWAY_APPLY_LOCK = facade._MCP_GATEWAY_APPLY_LOCK
    _local_overlay_section = facade._local_overlay_section
    _overlay_shadowed_keys = facade._overlay_shadowed_keys
    _offload_config_write = facade._offload_config_write

    on: dict[str, Any] = {}
    async with _MCP_GATEWAY_APPLY_LOCK:
        overlay = await asyncio.to_thread(_local_overlay_section)
        if _overlay_shadowed_keys(overlay, ("stub_overrides",)):
            return web.json_response(
                {
                    "error": (
                        "config.local.json defines mcp_gateway.stub_overrides, which "
                        "overrides config.json. Edit that file instead."
                    ),
                    "code": "overlay_owns_stub_servers",
                },
                status=409,
            )

        def _mutate(data: dict) -> dict | None:
            section = data.setdefault("mcp_gateway", {})
            if not isinstance(section, dict):
                return None
            on["sharing_on"] = bool(
                overlay["enabled"] if "enabled" in overlay else section.get("enabled", True)
            )
            overrides = dict(_resolve_stub_overrides(section))
            if name not in overrides:
                return None  # nothing to drop: no write
            del overrides[name]
            if overrides:
                section["stub_overrides"] = {n: overrides[n] for n in sorted(overrides)}
            else:
                section.pop("stub_overrides", None)
            return data

        try:
            async with _get_config_lock():
                await _offload_config_write(update_config_locked, config_path(), mutate=_mutate)
        except ConfigReadError:
            return web.json_response(
                {"error": "config.json is corrupt", "code": "config_corrupt"}, status=500
            )
        except ConfigWriteRefused as exc:
            return web.json_response({"error": str(exc), "code": exc.code}, status=400)
        except OSError as exc:
            logger.warning("mcp config lock failed: %s", exc)
            return web.json_response(
                {"error": "could not lock config.json", "code": "config_lock_failed"},
                status=503,
            )
    sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation="mcp_gateway_set_stub",
        outcome="ok",
        source="dashboard",
        resources=f"name={name} stub=True remote=True",
    )
    return web.json_response(
        {
            "ok": True,
            "name": name,
            "stub": True,
            "sharing_on": on.get("sharing_on", True),
            "applied": True,
            "restart_required": False,
        }
    )
