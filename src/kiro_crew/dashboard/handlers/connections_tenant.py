"""Save this install's tenant for a per-tenant Connections card.

``PUT /api/connections/tenants/{slug}`` takes what the user typed or pasted into
the card's address field, keeps only the one host label it names under the
vendor's own domain (:func:`kiro_crew.connections.registry.normalize_tenant`),
and stores that label in ``config.json`` under ``connections.tenants.<slug>``.
The card then writes its MCP entry with the ``mcp_url`` this answers and starts
the usual mint, which reads the same address back from the registry.

Owner-only: the label decides which host every later sign-in and tool call for
this card goes to. Refused while a server named after the card points at a
different address, so changing the address never leaves a grant and an entry
behind on the old host: the user disconnects first.
"""

from __future__ import annotations

import asyncio
import logging
import re

from aiohttp import web

from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# Longer than any address a person pastes, short enough to bound the work.
_MAX_INPUT_LEN = 2048
INVALID_TENANT_ERROR = "enter the address of your own account at this provider"


def _error(error: str, code: str, status: int) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


def _other_address_in_use(slug: str, mcp_url: str) -> bool:
    """Whether a configured server named ``slug`` points somewhere else. Blocking."""
    from kiro_crew.connections.status import card_url
    from kiro_crew.mcp_discovery import list_servers

    return any(
        server.name == slug and bool(server.url) and card_url(server.url) != card_url(mcp_url)
        for server in list_servers()
    )


async def api_connections_tenant_put(request: web.Request) -> web.Response:
    """PUT /api/connections/tenants/{slug} — body ``{"tenant": str}``.

    Answers ``{"ok": true, "slug", "tenant", "mcp_url"}``. 400 ``invalid_tenant``
    for anything that is not an address on the vendor's domain (one generic
    message, the card shows its own line), 409 ``tenant_in_use`` while the card's
    server points at another address.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "connections_tenant_put")
    if owner_denied is not None:
        return owner_denied

    from kiro_crew.connections.registry import (
        get_provider,
        is_tenant_templated,
        normalize_tenant,
        resolve_mcp_url,
    )

    slug = str(request.match_info.get("slug") or "").strip().lower()
    provider = get_provider(slug) if len(slug) <= 64 and _SLUG_RE.fullmatch(slug) else None
    if provider is None or not is_tenant_templated(provider):
        return _error("unknown per-tenant provider", "unknown_provider", 400)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 -- a malformed body is a client error
        return _error("body must be JSON", "invalid_body", 400)
    raw = body.get("tenant") if isinstance(body, dict) else None
    if not isinstance(raw, str) or len(raw) > _MAX_INPUT_LEN:
        return _error(INVALID_TENANT_ERROR, "invalid_tenant", 400)
    tenant = normalize_tenant(provider, raw)
    mcp_url = resolve_mcp_url(provider, tenant) if tenant else None
    if tenant is None or mcp_url is None:
        return _error(INVALID_TENANT_ERROR, "invalid_tenant", 400)

    if await asyncio.to_thread(_other_address_in_use, slug, mcp_url):
        return web.json_response(
            {
                "error": "disconnect this provider before changing its address",
                "code": "tenant_in_use",
                "slug": slug,
            },
            status=409,
        )

    from kiro_crew.config.loader import PendingEditBlocksSave, update_config_locked
    from kiro_crew.connections.tenants import set_tenant_in_config
    from kiro_crew.dashboard.chat_utils import run_config_write

    try:
        await run_config_write(
            update_config_locked, mutate=lambda cfg: set_tenant_in_config(cfg, slug, tenant)
        )
    except PendingEditBlocksSave:
        # A pending config.json change: the dashboard chain answers it 409.
        raise
    except Exception:  # noqa: BLE001 -- reported to the caller
        logger.warning("tenant write failed for %s", slug, exc_info=True)
        return _error("could not write config.json", "config_write_failed", 500)

    from kiro_crew.connections.mint import cancel_mint
    from kiro_crew.connections.tenants import remember_tenant

    # The Connect that follows reads the address before the config watcher has
    # reloaded the file it was just written to.
    remember_tenant(slug, tenant)
    try:
        # A premint warmed for the previous address must not answer this one.
        await cancel_mint(slug)
    except Exception:  # noqa: BLE001 -- best effort; the TTL reaps a stray row
        logger.warning("cancel_mint failed after a tenant change for %s", slug, exc_info=True)

    sel().log_api_access(
        caller=str(request.get("user") or "dashboard"),
        operation="connections_tenant_put",
        outcome="completed",
        resources=f"provider:{slug}",
    )
    return web.json_response({"ok": True, "slug": slug, "tenant": tenant, "mcp_url": mcp_url})
