"""The organization sign-in row at the top of MCP Servers (KAS Enterprise-Managed Authorization).

* ``GET /api/mcp/org-sign-in``: the row. ``state`` is one of ``not_configured``,
  ``invalid_config``, ``signed_out``, ``signing_in`` (with ``oauthUrl`` once the
  link is ready), ``signed_in``, ``unavailable`` (MCP sign-in saving is off, so no
  engine would keep the sign-in); plus the ``issuer``, its ``host``, the ``name``,
  the ``clientId`` and, after a sign-in that did not finish, ``reason``.
* ``POST /api/mcp/org-sign-in/start``: start the sign-in on an engine of its own
  (:mod:`kiro_crew.connections.mint_kas_idp`); one per gateway.
* ``POST /api/mcp/org-sign-in/sign-out``: end a running sign-in and remove the
  saved one from the MCP sign-in vault.
* ``POST /api/mcp/org-sign-in/setup`` ``{issuer, clientId, name?}``: write the
  top-level ``identityProvider`` block of the Kiro-global ``mcp.json``, the file
  the engine reads it from, keeping the block's other fields while the issuer is
  unchanged. A changed issuer or client id is a different sign-in key, so the old
  sign-in is not reused.

All four are the owner's alone. Nothing here is secret: the issuer and client id
are public configuration, and the sign-in's tokens never leave the vault.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json

logger = logging.getLogger(__name__)


def _read_config() -> dict[str, str] | None | str:
    """The configured organization, None when absent, or ``"unreadable"``. Blocking."""
    from kiro_crew.connections.mint_kas_idp import read_config
    from kiro_crew.dashboard.handlers.mcp import _global_mcp_json, _load_config_or_reason

    loaded = _load_config_or_reason(_global_mcp_json())
    if isinstance(loaded, str):
        return "unreadable"
    return read_config(loaded)


def _status() -> dict[str, Any]:
    """The row's body. Blocking."""
    from kiro_crew.connections import mint_kas_idp
    from kiro_crew.mcp_grant_kas import persistence_enabled

    config = _read_config()
    if config is None:
        return {"state": "not_configured"}
    if isinstance(config, str) or "invalid" in config:
        return {"state": "invalid_config"}
    body: dict[str, Any] = {
        "issuer": config["issuer"],
        "host": urlsplit(config["issuer"]).hostname or "",
        "name": config["name"],
        "clientId": config["clientId"],
    }
    if not persistence_enabled():
        body["state"] = "unavailable"
        return body
    row = mint_kas_idp.row_view()
    if row["state"] in ("starting", "waiting"):
        body["state"] = "signing_in"
        if "oauthUrl" in row:
            body["oauthUrl"] = row["oauthUrl"]
        return body
    present = mint_kas_idp.session_presence(config)
    body["state"] = "signed_in" if present else "signed_out"
    if not present and row["state"] in ("failed", "expired"):
        body["reason"] = row.get("reason") or row["state"]
    return body


async def _owner(request: web.Request, op: str) -> web.Response | None:
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    return await require_owner_dashboard_request(request, op)


async def api_mcp_org_sign_in_status(request: web.Request) -> web.Response:
    """GET /api/mcp/org-sign-in: the organization sign-in row."""
    denied = await _owner(request, "mcp org sign-in status")
    if denied is not None:
        return denied
    return web.json_response(await asyncio.to_thread(_status))


async def api_mcp_org_sign_in_start(request: web.Request) -> web.Response:
    """POST /api/mcp/org-sign-in/start: start the organization sign-in."""
    from kiro_crew.connections import mint_kas_idp
    from kiro_crew.mcp_grant_kas import persistence_enabled

    denied = await _owner(request, "mcp org sign-in start")
    if denied is not None:
        return denied
    config = await asyncio.to_thread(_read_config)
    if not isinstance(config, dict) or "invalid" in config:
        return web.json_response(
            {"error": "no organization is set up", "code": "org_not_configured"}, status=409
        )
    if not await asyncio.to_thread(persistence_enabled):
        return web.json_response(
            {"error": "MCP sign-in saving is off", "code": "org_sign_in_unavailable"}, status=409
        )
    await mint_kas_idp.start(config)
    logger.info("Organization sign-in for MCP started from the MCP Servers page")
    return web.json_response(await asyncio.to_thread(_status))


async def api_mcp_org_sign_in_sign_out(request: web.Request) -> web.Response:
    """POST /api/mcp/org-sign-in/sign-out: end a sign-in and remove the saved one."""
    from kiro_crew.connections import mint_kas_idp

    denied = await _owner(request, "mcp org sign-out")
    if denied is not None:
        return denied
    await mint_kas_idp.cancel()
    config = await asyncio.to_thread(_read_config)
    if isinstance(config, dict) and "invalid" not in config:
        removed = await asyncio.to_thread(mint_kas_idp.forget_session, config)
        if removed is None:
            return web.json_response(
                {"error": "the sign-in could not be removed", "code": "org_sign_out_failed"},
                status=500,
            )
    logger.info("Organization sign-out for MCP from the MCP Servers page")
    return web.json_response(await asyncio.to_thread(_status))


def _merged_block(current: Any, issuer: str, client_id: str, name: Any) -> dict[str, Any]:
    """The ``identityProvider`` block setup writes: *current*'s other fields kept.

    A field the form does not show (the authorization or token endpoint, or one a
    newer client wrote) belongs to the issuer it was set for, so it is kept
    only while the issuer stays the same. An empty name removes the name.
    """
    kept = dict(current) if isinstance(current, dict) and current.get("issuer") == issuer else {}
    kept.update({"issuer": issuer, "clientId": client_id})
    if isinstance(name, str) and name.strip():
        kept["name"] = name.strip()
    else:
        kept.pop("name", None)
    return kept


async def api_mcp_org_sign_in_setup(request: web.Request) -> web.Response:
    """POST /api/mcp/org-sign-in/setup: write the ``identityProvider`` block."""
    from kiro_crew.connections import mint_kas_idp
    from kiro_crew.dashboard.handlers import mcp as _mcp

    denied = await _owner(request, "mcp org sign-in setup")
    if denied is not None:
        return denied
    body, err = await read_bounded_json(request)
    if err is not None:
        return err
    assert body is not None
    issuer, client_id, name = body.get("issuer"), body.get("clientId"), body.get("name")
    refusal = mint_kas_idp.validate_setup(issuer, client_id, name)
    if refusal:
        return web.json_response({"error": refusal, "code": refusal}, status=400)
    assert isinstance(issuer, str) and isinstance(client_id, str)
    async with _mcp._get_mcp_lock():
        loaded = await asyncio.to_thread(_mcp._load_config_or_refusal, _mcp._global_mcp_json())
        if isinstance(loaded, web.Response):
            return loaded
        loaded["identityProvider"] = _merged_block(
            loaded.get("identityProvider"), issuer.strip(), client_id.strip(), name
        )
        try:
            await _mcp._offload_config_write(_mcp._write_mcp_json, loaded)
        except web.HTTPException:
            raise
        except OSError:
            return _mcp._mcp_write_failed("mcp org sign-in setup")
    # A sign-in running for the old setup would save under the old key.
    await mint_kas_idp.cancel()
    logger.info("Organization for MCP sign-in set up from the MCP Servers page")
    return web.json_response(await asyncio.to_thread(_status))
