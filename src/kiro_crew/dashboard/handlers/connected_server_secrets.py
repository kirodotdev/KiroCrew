"""Your secrets on a connected Kiro Crew Server, from this computer and its chats.

A chat on a server's runners starts with the secrets the person keeps there
(``kirocrew_server.member_secrets``): a GitHub token, an AWS profile, a variable
or a file. Two ways in:

* The dashboard, for the owner like every ``/api/connected-servers`` route
  (:func:`.connected_servers._gate`): ``GET`` and ``POST
  /api/connected-servers/{server_id}/secrets``, ``PATCH`` and ``DELETE
  .../secrets/{secret_id}``. The bodies are the server's own.
* ``POST /api/connected-servers/chat-secrets``, the ``server_secrets`` tool's leg:
  MCP-only (``server_internal_paths``), for the caller's attested session, under
  the same switches as ``runner_run`` (:mod:`.connected_server_runners`). A chat
  someone else can write to (one on a messaging channel) is refused.

The server never answers a value, so neither does anything here, and an audit
row names the secret and the action only.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Optional

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.dashboard.handlers.connected_server_harness_sign_ins import _signed_in
from kiro_crew.dashboard.handlers.connected_servers import _body, _error, _ok, _refused

_SECRET_ID_RE = re.compile(r"s-[a-z2-7]{1,64}")
ACTIONS = ("list", "save", "on", "off", "remove")
#: What the agent reads back of each secret: no id, no time, no hint of a value.
_TOLD = ("name", "kind", "mount", "fields", "available_as")


async def api_server_secrets_get(request: web.Request) -> web.Response:
    """GET: the secrets the server keeps for you, without their values."""
    from kiro_crew.connected_servers import client, secrets_client

    row, token, refused = await _signed_in(request, "connected_servers.secrets.read")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    try:
        return _ok({"secrets": await secrets_client.list_secrets(row["url"], token)})
    except client.ServerRefused as exc:
        return _refused(exc)


async def api_server_secrets_post(request: web.Request) -> web.Response:
    """POST: keep a new secret on the server."""
    from kiro_crew.connected_servers import client, secrets_client

    row, token, refused = await _signed_in(request, "connected_servers.secrets.write")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    body = await _body(request)
    try:
        return _ok({"secret": await secrets_client.create_secret(row["url"], token, body)})
    except client.ServerRefused as exc:
        return _refused(exc)


def _secret_id(request: web.Request) -> Optional[str]:
    secret_id = request.match_info.get("secret_id", "")
    return secret_id if _SECRET_ID_RE.fullmatch(secret_id) else None


async def api_server_secret_patch(request: web.Request) -> web.Response:
    """PATCH: rename a secret, change its fields, or turn it on or off."""
    from kiro_crew.connected_servers import client, secrets_client

    row, token, refused = await _signed_in(request, "connected_servers.secrets.write")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    secret_id = _secret_id(request)
    if secret_id is None:
        return _error("No such secret.", "NOT_FOUND")
    body = await _body(request)
    try:
        secret = await secrets_client.update_secret(row["url"], token, secret_id, body)
    except client.ServerRefused as exc:
        return _refused(exc)
    return _ok({"secret": secret})


async def api_server_secret_delete(request: web.Request) -> web.Response:
    """DELETE: forget a secret on the server."""
    from kiro_crew.connected_servers import client, secrets_client

    row, token, refused = await _signed_in(request, "connected_servers.secrets.write")
    if refused is not None or row is None:
        return refused or _error("No such server.", "NOT_FOUND")
    secret_id = _secret_id(request)
    if secret_id is None:
        return _error("No such secret.", "NOT_FOUND")
    try:
        await secrets_client.delete_secret(row["url"], token, secret_id)
    except client.ServerRefused as exc:
        return _refused(exc)
    return _ok({"removed": True})


# -- the server_secrets tool ---------------------------------------------------------------


def _others_can_write(session_key: str) -> bool:
    """Whether someone other than the owner can put words in this chat."""
    from kiro_crew.messaging.link import is_channel_session_key
    from kiro_crew.slack.turn_requester import shared_session_marked

    return is_channel_session_key(session_key) or shared_session_marked(session_key)


def _audit(session_key: str, server: str, action: str, name: str, outcome: str) -> None:
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller=f"session:{session_key}"[:120],
        operation="connected_servers.chat_secrets",
        outcome=outcome,
        resources=f"server={server} action={action} name={name or '-'}",
    )


def _told(secret: dict[str, Any]) -> dict[str, Any]:
    return {key: secret.get(key) for key in _TOLD}


async def _act(url: str, token: str, action: str, name: str, body: dict[str, Any]) -> Any:
    """What the tool answers, or ``(message, code, status)`` when there is nothing to act on."""
    from kiro_crew.connected_servers import secrets_client

    kept = await secrets_client.list_secrets(url, token)
    if action == "list":
        return {"secrets": [_told(s) for s in kept]}
    found = next((s for s in kept if str(s.get("name")).casefold() == name.casefold()), None)
    if action == "save":
        kind, fields = body.get("kind"), body.get("fields")
        if found is None:
            made = {"name": name, "kind": kind, "fields": fields}
            return {"saved": _told(await secrets_client.create_secret(url, token, made))}
        if kind is not None and kind != found.get("kind"):
            return f"{name} is a {found.get('kind')} secret; use another name.", "KIND_DIFFERS", 409
        changed = await secrets_client.update_secret(url, token, found["id"], {"fields": fields})
        return {"saved": _told(changed)}
    if found is None:
        names = ", ".join(str(s.get("name")) for s in kept) or "none"
        return f"No secret named {name}; kept: {names}.", "NOT_FOUND", 404
    if action == "remove":
        await secrets_client.delete_secret(url, token, found["id"])
        return {"removed": found["name"]}
    changed = await secrets_client.update_secret(url, token, found["id"], {"mount": action == "on"})
    return {"saved": _told(changed)}


async def api_chat_secrets(request: web.Request) -> web.Response:
    from kiro_crew.connected_servers.client import ServerRefused
    from kiro_crew.dashboard.handlers import connected_server_runners as tools

    session_key, refused = await tools._caller(request)
    if refused is not None:
        return refused
    if await asyncio.to_thread(_others_can_write, session_key):
        return tools._error(
            "Other people can write in this chat, so it cannot manage secrets. Use a chat in the "
            "app, or Settings > Session Environments.",
            "SHARED_CHAT",
            403,
        )
    raw, error = await read_bounded_json(request)
    if error is not None:
        return error
    body = raw or {}
    action = body.get("action")
    name = " ".join(body["name"].split()) if isinstance(body.get("name"), str) else ""
    if action not in ACTIONS:
        return tools._error(f"action is one of {', '.join(ACTIONS)}", "invalid_request", 400)
    if action != "list" and not name:
        return tools._error("name the secret", "invalid_request", 400)
    if action == "save" and not (isinstance(body.get("fields"), dict) and body["fields"]):
        return tools._error("save needs fields", "invalid_request", 400)
    row, token, refused = await tools._server(body)
    if refused is not None:
        return refused
    try:
        done = await _act(row["url"], token, action, name, body)
    except ServerRefused as exc:
        await asyncio.to_thread(_audit, session_key, row["name"], action, name, "refused")
        return tools._refused(exc)
    if isinstance(done, tuple):
        return tools._error(*done)
    await asyncio.to_thread(_audit, session_key, row["name"], action, name, "ok")
    return tools._answer({"server": row["name"], **done})


def install(app: web.Application) -> None:
    base = "/api/connected-servers/{server_id}/secrets"
    app.router.add_get(base, api_server_secrets_get)
    app.router.add_post(base, api_server_secrets_post)
    app.router.add_patch(base + "/{secret_id}", api_server_secret_patch)
    app.router.add_delete(base + "/{secret_id}", api_server_secret_delete)


__all__ = [
    "api_chat_secrets",
    "api_server_secret_delete",
    "api_server_secret_patch",
    "api_server_secrets_get",
    "api_server_secrets_post",
    "install",
]
