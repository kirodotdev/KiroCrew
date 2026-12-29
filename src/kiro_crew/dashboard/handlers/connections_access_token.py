"""``/api/connections/{slug}/access-token``: connect a card with a token, or stop using it.

The token rules (which provider, what shape, where it lives, who reads it) are
:mod:`kiro_crew.connections.access_token`; this module is the owner gate and the
order of the writes.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.connections import access_token as tokens
from kiro_crew.connections.registry import Provider, get_provider, is_visible
from kiro_crew.dashboard.handlers import mcp as _mcp
from kiro_crew.extension_governance import extension_install_denied
from kiro_crew.mcp_discovery import SCOPE_KIROCREW
from kiro_crew.mcp_server_policy import refusals
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)


def _policy_refusal(provider: Provider) -> str:
    """Why the organization's policy refuses this connection's server, or ``""``. Blocking.

    Asked by name (``mcp``) and by address (``mcp_servers``), as an add on the MCP page is.
    """
    denied = extension_install_denied("mcp", provider["slug"])
    if denied:
        return f"Blocked by your organization's policy: {denied}"
    entry = {"url": provider["mcp_url"]}
    return refusals({provider["slug"]: entry}, audit_as="connection_access_token", new=True).get(
        provider["slug"], ""
    )


class _EntryConflict(Exception):
    """A server of the provider's name exists that this card does not own."""


def _refused(error: str, code: str, status: int) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


def _provider(request: web.Request) -> Provider | web.Response:
    """The provider ``{slug}`` names, or the refusal to send."""
    slug = str(request.match_info.get("slug") or "").strip().lower()
    provider = get_provider(slug) if slug else None
    if provider is None or not is_visible(provider):
        return _refused("unknown provider", "unknown_provider", 400)
    if not tokens.supports_access_token(provider):
        return _refused(
            f"{provider['name']} cannot be connected with an access token", "not_supported", 400
        )
    return provider


def _audit(request: web.Request, operation: str, outcome: str, resources: str) -> None:
    """One audit row: the provider and what happened, never the token."""
    sel().log_api_access(
        caller=str(request.get("user") or "dashboard"),
        operation=f"connections_access_token_{operation}",
        outcome=outcome,
        source="dashboard",
        resources=resources,
    )


def _own_entry(provider: Provider, servers: Any) -> tuple[str | None, dict[str, Any] | None]:
    """The card's entry in Kiro Crew's own store, as ``(raw key, entry)``. Blocking.

    Raises :class:`_EntryConflict` when the name is taken by a server at another
    address, or by one in a file Kiro Crew does not own: replacing the first would
    lose a server the user made, and adding beside the second would shadow it. The
    second rule is the one ``POST /api/mcp/custom`` applies to every new name.
    """
    slug = str(provider["slug"])
    try:
        key = _mcp._config_key_for(servers, slug)
    except _mcp.AmbiguousServerKey as exc:
        raise _EntryConflict from exc
    if key is None:
        if _mcp._find_server_spec_anywhere(slug) is not None:
            raise _EntryConflict
        return None, None
    entry = servers[key]
    if not isinstance(entry, dict) or entry.get("url") != provider["mcp_url"]:
        raise _EntryConflict
    return key, entry


def _check_entry_free(provider: Provider) -> None:
    """Raise when the entry could not be written, before the token is sent anywhere. Blocking."""
    store = _mcp._kirocrew_mcp_json()
    _mcp._refuse_commented_config(store)
    data = _mcp._load_config_for_update(store)
    if data is None:
        raise OSError("the Kiro Crew mcp.json cannot be read")
    _own_entry(provider, data["mcpServers"])


def _write_token_entry(provider: Provider) -> None:
    """Write the entry that refers to the stored token. Blocking; under the MCP lock."""
    store = _mcp._kirocrew_mcp_json()
    _mcp._refuse_commented_config(store)
    data = _mcp._load_config_for_update(store)
    if data is None:
        raise OSError("the Kiro Crew mcp.json cannot be read")
    servers = data["mcpServers"]
    key, existing = _own_entry(provider, servers)
    if key is not None:
        del servers[key]
    servers[str(provider["slug"])] = tokens.token_entry(provider, existing)
    _mcp._atomic_write(store, data)


def _remove_token_entry(slug: str) -> bool:
    """Remove the entry while it still uses the token. Blocking; under the MCP lock.

    ``False`` when the card has since been connected another way: only the token goes.
    """
    store = _mcp._kirocrew_mcp_json()
    data = _mcp._load_config_for_update(store)
    if data is None:
        raise OSError("the Kiro Crew mcp.json cannot be read")
    entry = _mcp._config_entry_for(data["mcpServers"], slug)
    if not tokens.uses_access_token(slug, entry):
        return False
    _mcp._refuse_commented_config(store)
    # The caller deletes the token next, so a removal that did not happen is an error.
    done = _mcp._purge_server_config(slug, scopes=(SCOPE_KIROCREW,))
    if done.get(SCOPE_KIROCREW) != "removed":
        raise OSError("the entry could not be removed from the Kiro Crew mcp.json")
    return True


async def _rebuild(what: str) -> bool:
    from kiro_crew.dashboard.handlers._shared import rebuild_agent_spec

    return await asyncio.to_thread(rebuild_agent_spec, what)


async def _save(provider: Provider, token: str) -> bool:
    """Store the token and the entry that refers to it; whether the agent spec followed.

    The token goes first, because an entry whose token is not there yet would send
    the reference as written. A failed entry write puts the vault back as it was.
    """
    from kiro_crew.connections.mint import cancel_mint
    from kiro_crew.dashboard.handlers.connections import _restorable_secret, _rollback_secret

    slug = str(provider["slug"])
    name = tokens.access_token_name(slug)
    async with tokens.MUTATION:
        vault = await asyncio.to_thread(tokens.open_vault)
        previous = await asyncio.to_thread(_restorable_secret, vault, name)
        await vault.set(name, token)
        try:
            async with _mcp._get_mcp_lock():
                await _mcp._offload_config_write(_write_token_entry, provider)
        except Exception:
            await _rollback_secret(vault, name, slug=slug, written=token, previous=previous)
            raise
        # A sign-in still waiting has nothing left to do, and its result would be
        # read as this connection's.
        await cancel_mint(slug)
        return await _rebuild("an access token save")


async def api_connections_access_token_post(request: web.Request) -> web.Response:
    """POST /api/connections/{slug}/access-token — connect with a personal access token.

    Body: ``{"token": "<token>"}``. The provider is asked whether it accepts the
    token before anything is stored, so a refused one changes nothing here. The
    answer never repeats the token.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "connections_access_token_post")
    if denied is not None:
        return denied
    provider = _provider(request)
    if isinstance(provider, web.Response):
        return provider
    slug, label = str(provider["slug"]), str(provider["name"])
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 -- a malformed body is a client error
        return _refused("body must be JSON", "invalid_body", 400)
    token = tokens.validate_access_token(body.get("token") if isinstance(body, dict) else None)
    if token is None:
        return _refused("this is not an access token", "invalid_token", 400)
    blocked = await asyncio.to_thread(_policy_refusal, provider)
    if blocked:
        _audit(request, "post", "denied", f"provider:{slug} reason=blocked_by_policy")
        return _refused(blocked, "blocked_by_policy", 403)
    replaced = await asyncio.to_thread(_holds_token, slug)
    try:
        await asyncio.to_thread(_check_entry_free, provider)
        verdict = await tokens.check_access_token(provider, token)
        if verdict != "ok":
            _audit(request, "post", "denied", f"provider:{slug} reason={verdict}")
            if verdict == "invalid_token":
                return _refused(f"{label} did not accept this token", "invalid_token", 400)
            return _refused(f"{label} could not be reached to check the token", "unreachable", 502)
        # Shielded: a tab that goes away must not leave the token without its entry.
        rewritten = await asyncio.shield(_save(provider, token))
    except _EntryConflict:
        _audit(request, "post", "denied", f"provider:{slug} reason=entry_conflict")
        return _refused(
            f"an MCP server named {slug} already exists; remove or rename it first",
            "entry_conflict",
            409,
        )
    except (OSError, ValueError):  # ValueError: the vault or mcp.json does not read
        logger.warning("the PAT entry for %s could not be written", slug, exc_info=True)
        _audit(request, "post", "error", f"provider:{slug} reason=save_failed")
        return _refused("the token could not be saved", "save_failed", 500)
    if rewritten:
        from kiro_crew.dashboard.handlers import mcp_custom

        mounted = await asyncio.to_thread(mcp_custom._loaded_by_new_sessions, [slug])
        mcp_custom._tell_running_sessions(request, mounted)
    # A token saved over another (Change token) leaves the old one in the copies; a
    # first token has no old copy to take out.
    left = await drop_old_token_copies(request.app.get("state")) if replaced else False
    _audit(request, "post", "ok", f"provider:{slug}")
    return web.json_response(
        {
            "ok": True,
            "slug": slug,
            "agent_spec_rewritten": rewritten,
            "gateway_restart_required": left,
        }
    )


async def drop_old_token_copies(state: Any) -> bool:
    """Take an old access token out of the gateway's copies once it changed or went.

    The running broker writes its agent overlays again, and every engine waiting in
    the warm pool, started with the old token, is shut down so no new chat gets it
    (a start in flight is refused at its enqueue, ``retire_stale_credentials``).
    When the refresh did not apply, engines started later still read the old copy.
    Returns
    True when an overlay may still hold the old token until the next gateway start.
    An open chat keeps its own copy until it is closed.
    """
    from kiro_crew.mcp_gateway.overlay_refresh import rewrite_after_token_change

    left = await rewrite_after_token_change()
    sessions = getattr(state, "sessions", None)
    if sessions is None:
        return left
    try:
        stale = await sessions.retire_stale_credentials()
    except Exception:  # noqa: BLE001 -- the token change itself already landed
        logger.warning("could not drain the warm pool after a token change", exc_info=True)
        return left
    for provider in stale:
        # Each shutdown is bounded and falls back to a hard kill inside the pool.
        task = asyncio.create_task(
            sessions._discard_pool_provider(provider, "Warm pool token change")
        )
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)
    if stale and not left:
        sessions._schedule_replenish()
    return left


def _holds_token(slug: str) -> bool:
    """Whether the vault holds a token for *slug*; an unreadable vault counts as one. Blocking."""
    try:
        return tokens.open_vault().get(tokens.access_token_name(slug)) is not None
    except Exception:  # noqa: BLE001 -- fail closed: then the copies are rewritten
        return True


async def _remove(slug: str) -> tuple[bool, bool]:
    """Remove the entry, then the token: ``(token removed, agent spec followed)``."""
    async with tokens.MUTATION:
        async with _mcp._get_mcp_lock():
            removed_entry = await _mcp._offload_config_write(_remove_token_entry, slug)
        removed = await tokens.forget_access_token(slug)
        if not removed_entry and not removed:
            return False, True
        return removed, await _rebuild("an access token removal")


async def api_connections_access_token_delete(request: web.Request) -> web.Response:
    """DELETE /api/connections/{slug}/access-token — stop using the stored token.

    Removes the token from the vault and the entry that referred to it. The token
    stays valid at the provider until it is revoked there. Asking again when nothing
    is stored is fine and answers the same.
    """
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, "connections_access_token_delete")
    if denied is not None:
        return denied
    provider = _provider(request)
    if isinstance(provider, web.Response):
        return provider
    slug = str(provider["slug"])
    try:
        removed, rewritten = await asyncio.shield(_remove(slug))
    except (OSError, ValueError):
        logger.warning("the PAT for %s could not be removed", slug, exc_info=True)
        _audit(request, "delete", "error", f"provider:{slug}")
        return _refused("the token could not be removed", "save_failed", 500)
    # A chat that is open must not keep the signed-in server past this answer.
    _mcp._mark_live_sessions(request)
    left = await drop_old_token_copies(request.app.get("state")) if removed else False
    _audit(request, "delete", "ok", f"provider:{slug} removed={removed}")
    return web.json_response(
        {
            "ok": True,
            "slug": slug,
            "agent_spec_rewritten": rewritten,
            "gateway_restart_required": left,
        }
    )
