"""The ``/api/connected-servers`` routes: connect this gateway to Kiro Crew Servers.

Every route is the owner's, straight from the owner's dashboard (a desktop
window, a browser on this machine, or a phone's browser on a gateway reached
over the network), never through the Kiro relay. A build that locks the
``tunnel`` control (LTS) answers 404 ``CONNECTED_SERVERS_OFF``, as the relay
viewer does. Every answer is ``Cache-Control: no-store`` and none carries a
token, a code or the verifier.

* ``GET /api/connected-servers``: the connected servers from config, and whether
  each holds a sign-in. No network.
* ``POST /api/connected-servers/probe`` ``{url}``: is it a Kiro Crew
  Server, and what does it call itself (its ``/api/v1/info``).
* ``POST /api/connected-servers/connect`` ``{url, origin?}``: start a connect
  (:mod:`kiro_crew.connected_servers.flows`). The answer is the server's
  ``/connect`` address to open in the person's browser and the flow's
  ``state``. ``origin`` is the dashboard's own address; when it is loopback the
  server sends the code back to this gateway's callback there, else (a remote
  gateway, a phone) the server shows a code to paste instead.
* ``GET /api/connected-servers/callback`` ``?code&state`` (or ``?error&state``):
  where the server sends the browser back. Served without a dashboard token
  (``token_auth_paths.CONNECTED_SERVER_CALLBACK_PATH``): the system browser the
  desktop app opens holds none, and a pending flow's ``state`` is the only
  admission. It finishes the connect and answers a styled page that says what happened.
* ``POST /api/connected-servers/connect/finish`` ``{state, code}``: the same
  finish for a pasted code. Both exchange the code with the flow's verifier,
  keep the token in the vault and the server in config, and spend the flow
  either way.
* ``GET /api/connected-servers/connect/status`` ``?state``: how a connect ended
  (``pending``, ``connected``, ``failed``, ``expired``), which the dialog that
  started it polls while the person signs in elsewhere.
* ``DELETE /api/connected-servers/{server_id}``: stop running the server's work
  on this computer (:mod:`.connected_server_desktop_runner`), revoke the token on
  the server (best effort) and forget the server here.

A server lends this gateway its runner pools (:mod:`.connected_server_runners`) and
signs the person in; it hosts no Kiro, so nothing here lists or opens one.
"""

from __future__ import annotations

import asyncio
import logging
import re
from contextvars import copy_context
from typing import Any, Callable, Optional, TypeVar
from urllib.parse import urlencode, urlsplit

from aiohttp import web

from kiro_crew.connected_servers.flows import Flow, Flows
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.edition_locks import local_enable_locked
from kiro_crew.executors import relay_viewer_executor

logger = logging.getLogger(__name__)

OFF_CODE = "CONNECTED_SERVERS_OFF"
OOB_REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"
#: What the server's consent page calls this gateway.
CLIENT_NAME_MAX_CHARS = 64
_NO_STORE = {"Cache-Control": "no-store"}
_SERVER_ID_RE = re.compile(r"ps-[0-9a-f]{12}")
_STATUS = {
    "INVALID_URL": 400,
    "INVALID_REQUEST": 400,
    "FLOW_EXPIRED": 409,
    "TOO_MANY_SERVERS": 409,
    "NOT_CONNECTED": 409,
    "SIGNED_OUT": 409,
    "UNREACHABLE": 502,
    "NOT_A_SERVER": 502,
    "SERVER_ERROR": 502,
    "NOT_FOUND": 404,
    "NOT_SAVED": 500,
}
#: The server's own lower-case refusals, in this surface's upper-case codes. Any
#: other server code is upper-cased as it is.
_SERVER_CODES = {
    "invalid_grant": "INVALID_CODE",
}
_T = TypeVar("_T")
#: This dashboard's connects in progress. They live on the app, so no module
#: state outlives the app that served the connect.
FLOWS_KEY = web.AppKey("connected_server_flows", Flows)


def _ok(body: dict[str, Any]) -> web.Response:
    return web.json_response(body, headers=_NO_STORE)


def _error(error: str, code: str, status: Optional[int] = None) -> web.Response:
    return web.json_response(
        {"error": error, "code": code},
        status=status or _STATUS.get(code, 400),
        headers=_NO_STORE,
    )


def _code_of(exc: Any) -> str:
    """The code a :class:`~kiro_crew.connected_servers.client.ServerRefused` answers with."""
    code = str(exc.code)
    return code if code in _STATUS else _SERVER_CODES.get(code, code.upper())


def _refused(exc: Any) -> web.Response:
    """A :class:`~kiro_crew.connected_servers.client.ServerRefused` as an answer."""
    if exc.code in _STATUS:
        return _error(str(exc), exc.code)
    # The server's own refusal (invalid_grant, token_limit, not_found...).
    status = exc.status if isinstance(exc.status, int) and 400 <= exc.status < 500 else 502
    return _error(str(exc), _code_of(exc), status)


async def _off_loop(func: Callable[..., _T], /, *args: Any) -> _T:
    return await asyncio.get_running_loop().run_in_executor(
        relay_viewer_executor(), copy_context().run, func, *args
    )


def install(app: web.Application) -> None:
    """Give *app* the table of connects in progress its routes share."""
    app[FLOWS_KEY] = Flows()


def flows(request: web.Request) -> Flows:
    """The connects in progress of the app serving *request*."""
    return request.app[FLOWS_KEY]


async def _gate(request: web.Request, operation: str) -> Optional[web.Response]:
    """``None`` when the owner's own dashboard asks, in a build that allows it."""
    if local_enable_locked("tunnel"):
        return _error("Kiro Crew Servers are turned off in this build.", OFF_CODE, 404)
    from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller

    if published_relay_caller(request) is not None:
        return _error("Not available through the relay.", "relay_local_credential", 403)
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        denied.headers.update(_NO_STORE)
    return denied


async def _body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - any unreadable body is the same bad request
        return {}
    return body if isinstance(body, dict) else {}


def _server_url(raw: Any) -> Optional[str]:
    from kiro_crew.config.sections_connected_servers import normalize_server_url

    if isinstance(raw, str) and "://" not in raw.strip() and raw.strip():
        # A typed host name: https is the only scheme a real server speaks.
        raw = "https://" + raw.strip()
    return normalize_server_url(raw)


def _client_name() -> str:
    import socket

    host = (socket.gethostname() or "").split(".")[0].strip()
    name = f"Kiro Crew on {host}" if host else "Kiro Crew"
    return name[:CLIENT_NAME_MAX_CHARS]


def _client_platform() -> str:
    """This computer's operating system as a connect names it, or "" for another."""
    import sys

    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux" if sys.platform.startswith("linux") else ""


def _loopback_redirect(raw: Any) -> str:
    """This gateway's callback at *raw* when *raw* is a loopback dashboard origin,
    else the paste-a-code value. Only the origin is taken: the path is always the
    callback's, so no other page of the dashboard ever receives a code."""
    from kiro_crew.dashboard.token_auth_paths import CONNECTED_SERVER_CALLBACK_PATH
    from kiro_crew.relay_client.protocol import is_loopback_host

    if not isinstance(raw, str) or len(raw) > 512:
        return OOB_REDIRECT_URI
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return OOB_REDIRECT_URI
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not is_loopback_host(host) or parts.username:
        return OOB_REDIRECT_URI
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return f"{parts.scheme}://{netloc}{CONNECTED_SERVER_CALLBACK_PATH}"


# -- the routes ------------------------------------------------------------------------


async def api_connected_servers(request: web.Request) -> web.Response:
    """GET /api/connected-servers: the connected servers; no network."""
    denied = await _gate(request, "connected_servers.read")
    if denied is not None:
        return denied
    from kiro_crew.connected_servers import store

    def read() -> list[dict[str, Any]]:
        rows = []
        for row in store.servers():
            conn = store.connection(row["id"])
            rows.append(
                {
                    **row,
                    "signedIn": conn is not None,
                    "member": (
                        {"name": conn.member_name, "email": conn.member_email} if conn else None
                    ),
                }
            )
        return rows

    return _ok({"servers": await _off_loop(read)})


async def api_connected_servers_probe(request: web.Request) -> web.Response:
    """POST /api/connected-servers/probe: what the server at ``url`` is."""
    denied = await _gate(request, "connected_servers.probe")
    if denied is not None:
        return denied
    from kiro_crew.config.sections_connected_servers import server_id_for
    from kiro_crew.connected_servers import client

    url = _server_url((await _body(request)).get("url"))
    if url is None:
        return _error("Enter the server's address, like https://shared.example.com.", "INVALID_URL")
    try:
        info = await client.fetch_info(url)
    except client.ServerRefused as exc:
        logger.info("Kiro Crew Servers: probe -> %s", exc.code)
        return _refused(exc)
    return _ok({"id": server_id_for(url), "server": info.to_public()})


async def api_connected_servers_connect(request: web.Request) -> web.Response:
    """POST /api/connected-servers/connect: start a connect; where to send the person."""
    denied = await _gate(request, "connected_servers.connect")
    if denied is not None:
        return denied
    from kiro_crew.connected_servers import client

    body = await _body(request)
    url = _server_url(body.get("url"))
    if url is None:
        return _error("Enter the server's address, like https://shared.example.com.", "INVALID_URL")
    try:
        info = await client.fetch_info(url)
    except client.ServerRefused as exc:
        return _refused(exc)
    redirect_uri = _loopback_redirect(body.get("origin"))
    flow = flows(request).start(url, info.product_name, redirect_uri)
    fields = {
        "client": _client_name(),
        "redirect_uri": redirect_uri,
        "state": flow.state,
        "code_challenge": flow.challenge,
        "code_challenge_method": "S256",
    }
    # The server shows it beside the token.
    platform = _client_platform()
    if platform:
        fields["platform"] = platform
    query = urlencode(fields)
    logger.info(
        "Kiro Crew Servers: connect started (%s)",
        "paste" if redirect_uri == OOB_REDIRECT_URI else "redirect",
    )
    return _ok(
        {
            "state": flow.state,
            "authorizeUrl": f"{url}/connect?{query}",
            "pasteCode": redirect_uri == OOB_REDIRECT_URI,
            "server": info.to_public(),
        }
    )


async def _finish(
    table: Flows, flow: Flow, code: str
) -> tuple[Optional[dict[str, Any]], Optional[web.Response]]:
    """Exchange *code* for *flow* and keep the sign-in: ``(server row, None)``, or
    ``(None, refusal)``. Either way the outcome is settled for the status poll.

    A token that is not kept is revoked on the server at once, and a reconnect
    revokes the token it replaces, so a server never holds a live token this
    gateway has forgotten.
    """
    from kiro_crew.config.sections_connected_servers import server_id_for
    from kiro_crew.connected_servers import client, store

    try:
        token = await client.exchange_code(flow.url, code, flow.verifier, flow.redirect_uri)
    except client.ServerRefused as exc:
        logger.info("Kiro Crew Servers: connect -> %s", exc.code)
        table.settle(flow.state, {"status": "failed", "error": str(exc), "code": _code_of(exc)})
        return None, _refused(exc)
    conn = store.Connection(
        token=token.secret,
        token_id=token.token_id,
        member_name=token.member_name,
        member_email=token.member_email,
    )
    previous = await _off_loop(store.connection, server_id_for(flow.url))
    try:
        saved = await _off_loop(store.save, flow.url, flow.name, conn)
    except Exception as exc:  # noqa: BLE001 - any failure to keep it ends the connect
        await _revoke_quietly(flow.url, token.secret, token.token_id)
        if isinstance(exc, store.TooManyServers):
            why, code = "Disconnect a server before adding another.", "TOO_MANY_SERVERS"
        else:
            logger.warning("Kiro Crew Servers: could not keep the sign-in (%s)", type(exc).__name__)
            why, code = "The sign-in could not be kept on this machine. Try again.", "NOT_SAVED"
        table.settle(flow.state, {"status": "failed", "error": why, "code": code})
        return None, _error(why, code)
    if previous is not None and previous.token_id != token.token_id:
        await _revoke_quietly(flow.url, previous.token, previous.token_id)
    logger.info("Kiro Crew Servers: connected %s", saved["id"])
    row: dict[str, Any] = {
        **saved,
        "signedIn": True,
        "member": {"name": token.member_name, "email": token.member_email},
    }
    table.settle(flow.state, {"status": "connected", "server": row})
    return row, None


async def api_connected_servers_connect_finish(request: web.Request) -> web.Response:
    """POST /api/connected-servers/connect/finish: a pasted code, exchanged and kept."""
    denied = await _gate(request, "connected_servers.connect")
    if denied is not None:
        return denied
    body = await _body(request)
    code = body.get("code")
    if not isinstance(code, str) or not code.strip() or len(code) > 128:
        return _error("Enter the code the server showed.", "INVALID_REQUEST")
    flow = flows(request).spend(body.get("state"))
    if flow is None:
        return _error("This connect expired. Start again.", "FLOW_EXPIRED")
    row, refusal = await _finish(flows(request), flow, code.strip())
    if refusal is not None:
        return refusal
    return _ok({"server": row})


async def api_connected_servers_connect_status(request: web.Request) -> web.Response:
    """GET /api/connected-servers/connect/status?state=: how that connect ended."""
    denied = await _gate(request, "connected_servers.connect.read")
    if denied is not None:
        return denied
    return _ok(flows(request).outcome(request.query.get("state")))


async def _callback_page(kind: str, server: str = "", status: int = 200) -> web.Response:
    from kiro_crew.dashboard.handlers.connected_servers_callback_page import callback_page

    return await callback_page(kind, server, status=status, headers=_NO_STORE)


async def api_connected_servers_callback(request: web.Request) -> web.Response:
    """GET /api/connected-servers/callback: the server sends the browser back here.

    No dashboard token reaches it (``token_auth_paths.CONNECTED_SERVER_CALLBACK_PATH``):
    a pending flow's ``state``, compared in constant time and spent on first use,
    is the only admission, and the code is worth nothing without that flow's
    verifier, which never leaves this process. The page
    (:mod:`.connected_servers_callback_page`) is fixed text and the server's name
    from the flow, never request input.
    """
    if local_enable_locked("tunnel"):
        return _error("Kiro Crew Servers are turned off in this build.", OFF_CODE, 404)
    flow = flows(request).spend(request.query.get("state"))
    if flow is None:
        return await _callback_page("stale", status=400)
    if request.query.get("error"):
        why = "The request was declined on the server."
        flows(request).settle(
            flow.state, {"status": "failed", "error": why, "code": "ACCESS_DENIED"}
        )
        logger.info("Kiro Crew Servers: connect declined")
        return await _callback_page("denied", flow.name)
    code = request.query.get("code", "").strip()
    if not code or len(code) > 128:
        why = "The server sent no code."
        flows(request).settle(
            flow.state, {"status": "failed", "error": why, "code": "INVALID_REQUEST"}
        )
        return await _callback_page("failed", flow.name, status=400)
    row, _refusal = await _finish(flows(request), flow, code)
    return await _callback_page("connected" if row is not None else "failed", flow.name)


async def _revoke_quietly(url: str, token: str, token_id: str) -> bool:
    from kiro_crew.connected_servers import client

    if not token_id:
        return False
    try:
        await client.revoke_token(url, token, token_id)
    except client.ServerRefused as exc:
        logger.info("Kiro Crew Servers: revoke -> %s", exc.code)
        return False
    return True


async def api_connected_server_delete(request: web.Request) -> web.Response:
    """DELETE /api/connected-servers/{server_id}: revoke on the server, forget here."""
    denied = await _gate(request, "connected_servers.disconnect")
    if denied is not None:
        return denied
    from kiro_crew.connected_servers import store

    server_id = request.match_info.get("server_id", "")
    row = await _off_loop(store.server, server_id) if _SERVER_ID_RE.fullmatch(server_id) else None
    if row is None:
        return _error("No such server.", "NOT_FOUND")
    conn = await _off_loop(store.connection, server_id)
    # This computer stops running the server's work first, while the token still works.
    from kiro_crew.dashboard.handlers import connected_server_desktop_runner

    await connected_server_desktop_runner.leave(
        request.app, server_id, row["url"], conn.token if conn else ""
    )
    revoked = conn is not None and await _revoke_quietly(row["url"], conn.token, conn.token_id)
    from kiro_crew.connected_servers import idle

    await _off_loop(idle.forget, server_id)
    await _off_loop(store.remove, server_id)
    from kiro_crew.connected_servers import shares

    await _off_loop(shares.unlink_server, server_id)
    logger.info("Kiro Crew Servers: disconnected %s (revoked: %s)", server_id, revoked)
    return _ok({"ok": True, "revoked": revoked})
