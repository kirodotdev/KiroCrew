"""Enter and remove an MCP server's OAuth client secret from its MCP Servers row.

``POST /api/mcp/client-secret`` ``{name, target, secret}`` stores the secret in
the gateway's MCP sign-in vault (:mod:`kiro_crew.mcp_client_secret_store`), and
``POST /api/mcp/client-secret/clear`` ``{name, target}`` removes it. Both are the
owner's alone. The server is named, never its url, client id or issuer: those are
read from the server's own config, so a request cannot store a secret for a client
the owner did not configure. ``target`` is the row's ``clientSecretTarget`` (a
digest of those three, not secret), so a request made from a row drawn before the
server's config changed is refused instead of landing on the new client. The secret travels in the JSON body only; it is never logged,
put in an audit record or an error, or sent back. A response says whether a
secret is stored, and that a new chat picks it up.

A saved secret reaches a Kiro Agent session (a chat or a Bot's) only while MCP
sign-in saving is on (``agent.kas_persist_mcp_sign_in``): with it off the engine
is offered no secret storage and takes no secret. Then the row says so, the
vault is not read for it, and a save is refused. A removal is always allowed.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers import mcp as _mcp
from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.mcp_cleanup import mcp_entry_installs_server
from kiro_crew.mcp_utils import mcp_server_alias

logger = logging.getLogger(__name__)

#: Request body cap: a name plus the store's longest secret, with room for JSON.
_MAX_BODY_BYTES = 16 * 1024

#: Why no session would read a saved secret (``clientSecretUnavailable`` on a row).
UNAVAILABLE_STORAGE_OFF = "storage_off"


def unavailable_reason() -> str | None:
    """Why no session would read a secret saved from a row, or ``None``. Blocking.

    ``storage_off``: MCP sign-in saving is off or its setting cannot be read, the
    same rule (``persistence_enabled``) that keeps a Kiro Agent engine from being
    offered secret storage, and so from taking any secret.
    """
    from kiro_crew.mcp_grant_kas import persistence_enabled

    return None if persistence_enabled() else UNAVAILABLE_STORAGE_OFF


def _label(name: str) -> str:
    """*name* as a log line may carry it: a config name is not ours to trust, so its
    control characters are escaped and it is cut to 80 characters."""
    return repr(name[:80])


def _target(name: str) -> tuple[str, str, str] | str | None:
    """``(url, client_id, issuer)`` of the configured remote server *name*, why naming
    it is refused, or ``None``.

    *name* is the row's name or, as ``POST /api/mcp/probe/{name}`` takes it, a raw
    key some scope file holds (``team/remote`` for the row ``team-remote``). A raw key
    is refused when its row folds several keys, or when its entry as the rebuild merges
    it names another OAuth client than its row: the agent config may hold a server of
    its own under the alias. An alias key no scope file installs a server under (the
    ``disabledTools`` a tool toggle writes) does not take the alias from the raw key.
    Blocking."""
    from kiro_crew.mcp_discovery import (  # circular import
        _load_mcp_json_by_source,
        _rebuild_merged_spec,
        _server_from_spec,
        list_servers,
    )

    servers = list_servers()
    exact = [s for s in servers if s.name == name]
    by_source = _load_mcp_json_by_source()
    keys = dict.fromkeys(key for scope in by_source.values() for key in scope)
    alias = mcp_server_alias(name)
    if alias != name and not any(
        mcp_entry_installs_server(scope.get(alias)) for scope in by_source.values()
    ):
        keys.pop(alias, None)
    try:
        matches = exact or _mcp._rows_for_config_key(servers, name, keys)
    except _mcp.AmbiguousServerKey as exc:
        return str(exc)
    for server in matches:
        if isinstance(server.url, str) and server.url and server.client_id:
            target = server.url, server.client_id, getattr(server, "oauth_issuer", "") or ""
            if not exact:
                own = _server_from_spec(name, _rebuild_merged_spec(name, by_source), "mcp.json")
                if (own.url, own.client_id, own.oauth_issuer) != target:
                    return f"server {name!r} is listed as {server.name!r}, another OAuth client"
            return target
    return None


async def _request(
    request: web.Request, op: str
) -> tuple[dict[str, Any], tuple[str, str, str], str] | web.Response:
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    denied = await require_owner_dashboard_request(request, op)
    if denied is not None:
        return denied
    body, err = await read_bounded_json(request, max_bytes=_MAX_BODY_BYTES)
    if err is not None:
        return err
    assert body is not None
    # Matched exactly: two servers may differ only by spacing.
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        return web.json_response({"error": "name is required", "code": "name_required"}, status=400)
    target = await asyncio.to_thread(_target, name)
    if isinstance(target, str):
        return web.json_response({"error": target, "code": "mcp_server_name_ambiguous"}, status=409)
    if target is None:
        return web.json_response(
            {
                "error": "no remote MCP server with an oauth.clientId has that name",
                "code": "not_a_preregistered_client",
            },
            status=404,
        )
    from kiro_crew.mcp_client_secret_store import target_id

    if body.get("target") != target_id(*target):
        return web.json_response(
            {
                "error": "the server's OAuth client changed since the page was drawn; reload it",
                "code": "target_changed",
            },
            status=409,
        )
    return body, target, name


async def api_mcp_client_secret_set(request: web.Request) -> web.Response:
    """POST /api/mcp/client-secret: store the client secret for the named server."""
    from kiro_crew import mcp_client_secret_store as store

    got = await _request(request, "mcp_client_secret_set")
    if isinstance(got, web.Response):
        return got
    body, (url, client_id, issuer), name = got
    secret = body.get("secret")
    if not isinstance(secret, str) or not secret or len(secret) > store.MAX_SECRET_CHARS:
        return web.json_response(
            {"error": "secret must be 1 to 4096 characters", "code": "secret_invalid"}, status=400
        )
    reason = await asyncio.to_thread(unavailable_reason)
    if reason is not None:
        return web.json_response(
            {
                "error": "no session would use a saved client secret",
                "code": "client_secret_unavailable",
                "reason": reason,
            },
            status=409,
        )
    try:
        await store.store(url, client_id, issuer, secret)
    except (OSError, ValueError) as exc:  # ValueError: a vault whose key is lost or wrong
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the server name and error class only, never the secret value
        logger.warning(
            "MCP server %s: client secret not stored (%s)", _label(name), type(exc).__name__
        )
        return web.json_response(
            {"error": "the MCP sign-in store could not be written", "code": "store_failed"},
            status=503,
        )
    logger.info("MCP server %s: client secret stored", _label(name))
    return web.json_response({"ok": True, "name": name, "clientSecret": "vault"})


async def api_mcp_client_secret_clear(request: web.Request) -> web.Response:
    """POST /api/mcp/client-secret/clear: remove the client secret for the named server."""
    from kiro_crew import mcp_client_secret_store as store

    got = await _request(request, "mcp_client_secret_clear")
    if isinstance(got, web.Response):
        return got
    _body, (url, client_id, issuer), name = got
    try:
        await store.clear(url, client_id, issuer)
    except (OSError, ValueError) as exc:  # ValueError: a vault whose key is lost or wrong
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the server name and error class only, never the secret value
        logger.warning(
            "MCP server %s: client secret not removed (%s)", _label(name), type(exc).__name__
        )
        return web.json_response(
            {"error": "the MCP sign-in store could not be written", "code": "store_failed"},
            status=503,
        )
    logger.info("MCP server %s: client secret removed", _label(name))
    return web.json_response({"ok": True, "name": name, "clientSecret": "none"})


def annotate_client_secret(rows: list[dict[str, Any]], servers: list[Any]) -> None:
    """Stamp ``clientSecret`` on each remote row with an ``oauth.clientId``. Blocking.

    ``"config"``: the server's own config names an ``oauth.clientSecret``, which
    wins. ``"vault"``: one was entered on the row. ``clientSecretTarget`` names the
    client (url, client id and issuer) for a save or removal from the row. ``"none"``: neither.
    ``"unavailable"``: no session would read a saved one, with the reason in
    ``clientSecretUnavailable`` (:func:`unavailable_reason`); the vault is not
    read. ``clientSecretRequired`` marks a ``client-credentials`` server, which
    cannot connect without a secret; any other client may be a public one that
    needs none. Rows without a client id get no field. Never a value.
    """
    from kiro_crew import mcp_client_secret_store as store

    by_name = {s.name: s for s in servers}
    targets = []
    for row in rows:
        row.pop("clientSecret", None)
        row.pop("clientSecretUnavailable", None)
        row.pop("clientSecretTarget", None)
        row.pop("clientSecretRequired", None)
        server = by_name.get(row.get("name"))
        url = getattr(server, "url", "")
        client_id = getattr(server, "client_id", "")
        if isinstance(url, str) and url and client_id:
            issuer = getattr(server, "oauth_issuer", "") or ""
            targets.append((row, server, url, client_id, issuer))
    if not targets:
        return
    reason = unavailable_reason()
    keys = None
    if reason is None:
        try:
            keys = store.stored_keys()
        except Exception as exc:  # noqa: BLE001 - a row annotation never fails the list
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure - logs the error class only, never the secret value
            logger.warning("MCP client secrets could not be listed (%s)", type(exc).__name__)
    for row, server, url, client_id, issuer in targets:
        row["clientSecretTarget"] = store.target_id(url, client_id, issuer)
        if getattr(server, "oauth_client_credentials", False):
            row["clientSecretRequired"] = True
        if getattr(server, "config_client_secret", False):
            row["clientSecret"] = "config"
        elif reason is not None:
            row["clientSecret"] = "unavailable"
            row["clientSecretUnavailable"] = reason
        elif keys is not None:
            row["clientSecret"] = (
                "vault" if store.is_stored(url, client_id, issuer, keys) else "none"
            )
