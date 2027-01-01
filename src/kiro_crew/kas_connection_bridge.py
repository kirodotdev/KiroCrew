"""The stdio MCP server KAS runs for a Crew-owned Connection (``dashboard.feature_previews.crew_oauth``).

Started by :mod:`kiro_crew.kas_env_shim` from a launch snapshot that names a
``connection`` instead of a url. It is :class:`kiro_crew.kas_http_bridge.Bridge`
with two changes: every message goes to the gateway's Connection proxy
(``/api/connection-proxy``), never to the vendor, and each failed answer the
provider sent is marked as the provider's. This process holds no token and
no vendor url; the gateway adds the bearer
(:mod:`kiro_crew.connections.crew_oauth_proxy`).

Transport is the one ``kirocrew-secrets`` uses (:mod:`kiro_crew.mcp_secrets`), and
the answering peer must be this user's recorded gateway before any byte is sent.
On POSIX that is the owner-only dashboard Unix socket, with no TCP fallback. On
Windows, which has no Unix socket, it is loopback TCP, with the peer proven from
the kernel's table for this exact connection.

One of these runs per session per Connection, so it imports only leaf modules:
never the config loader, which composes the platform and plugin stack.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import re
import sys
import urllib.error
import urllib.request
from typing import Any

from kiro_crew.kas_http_bridge import Bridge, _request_ids
from kiro_crew.mcp_structured_text import with_structured_text

PROXY_PATH = "/api/connection-proxy"
#: Same name as ``crew_oauth_proxy.REFUSAL_HEADER``; spelled here so the bridge
#: does not import the gateway module.
REFUSAL_HEADER = "X-Crew-Proxy-Refusal"
#: Same name as ``crew_oauth_proxy.PROVIDER_HEADER``: the proxy relayed the provider's answer.
PROVIDER_HEADER = "X-Crew-Proxy-Provider"
#: How much of a provider's error body is read, and how long its quoted message may be.
_ERROR_BODY_MAX = 16 * 1024
_ERROR_TEXT_MAX = 300
#: A link that carries a query string, which may hold a code or a token.
_QUERY_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://\S*\?\S*")


def _provider_error_message(exc: urllib.error.HTTPError, sent: bytes | None) -> str:
    """The provider's own JSON-RPC ``error.message`` for the request *sent*, cleaned; or ``""``.

    Only a body that is one JSON-RPC error answering the one request in *sent*
    counts. The text is cut to one bounded line with no control or format
    characters and no double quotes, and a link with a query string is left out.
    """
    from kiro_crew.preview_text import clip_preview, drop_format_chars
    from kiro_crew.terminal_safe import normalize_for_scanning

    try:
        ids = _request_ids(json.loads(sent or b"null"))
        answer = json.loads(exc.read(_ERROR_BODY_MAX) or b"null")
    except (ValueError, OSError, AttributeError, RecursionError, http.client.HTTPException):
        # A body that is not JSON, nests past the parser, or was cut off.
        return ""
    if len(ids) != 1:
        return ""
    if not isinstance(answer, dict) or "id" not in answer:
        return ""
    rid = answer["id"]
    if type(rid) is not type(ids[0]) or rid != ids[0]:
        return ""
    error = answer.get("error")
    message = error.get("message") if isinstance(error, dict) else None
    if not isinstance(message, str):
        return ""
    text = " ".join(drop_format_chars(normalize_for_scanning(message)).split())
    text = _QUERY_URL_RE.sub("(link left out)", text)
    text = text.replace('"', "'").replace("\u201c", "'").replace("\u201d", "'")
    return clip_preview(text, _ERROR_TEXT_MAX)


def _with_provider_note(msg: Any, server: str) -> Any:
    """*msg* (one message or a batch) with each failed answer marked as the provider's.

    A result with ``isError: true`` gets one more text block, and a JSON-RPC
    ``error`` gets the note after its message, so the model can tell a server's
    own failure from Kiro Crew's. The provider's own text stays as it was sent.
    """
    note = f"(This error came from the MCP server {server!r}, not from Kiro Crew.)"
    items = msg if isinstance(msg, list) else [msg]
    marked: list[Any] = []
    for item in items:
        if isinstance(item, dict) and "method" not in item and "id" in item:
            result, error = item.get("result"), item.get("error")
            if isinstance(result, dict) and result.get("isError") is True:
                # Text first, as the engine would get it: the note is a text block
                # and would otherwise stop a payload only in ``structuredContent``.
                result = with_structured_text(result) or result
                content = result.get("content", [])
                if isinstance(content, list):
                    text = {"type": "text", "text": note}
                    item = {**item, "result": {**result, "content": [*content, text]}}
            elif isinstance(error, dict) and isinstance(error.get("message"), str):
                item = {**item, "error": {**error, "message": f"{error['message']} {note}"}}
        marked.append(item)
    return marked if isinstance(msg, list) else marked[0]


class _GatewayOpener:
    """``open(request, timeout)`` to this user's recorded gateway only."""

    def __init__(self, port: int) -> None:
        self._port = port

    def _verify_peer(self, sock: Any) -> None:
        from kiro_crew import cli_server_peer, platform_compat
        from kiro_crew.mcp_gateway.socketsec import PeerCredResult, check_peer_is_self

        if platform_compat.IS_WINDOWS:
            ok = (
                cli_server_peer._connected_peer_verdict(sock)
                is cli_server_peer._ConnectedPeerVerdict.MATCH
            )
        else:
            ok = check_peer_is_self(
                sock
            ) is PeerCredResult.MATCH and cli_server_peer._connected_unix_peer_is_recorded_gateway(
                sock, self._port
            )
        if not ok:
            # The gateway never sees this refusal, so it is audited here. A grant is
            # not: the proxy audits what it admits.
            with contextlib.suppress(Exception):
                cli_server_peer._audit_peer_denied(
                    "connection_bridge", self._port, "peer is not this user's recorded gateway"
                )
            # An OSError, so urllib wraps it as URLError and the bridge answers the
            # engine with an error instead of dying.
            raise PermissionError("the dashboard is not answered by this user's gateway")

    def open(self, request: urllib.request.Request, timeout: float) -> Any:
        from kiro_crew import platform_compat
        from kiro_crew.config.paths import config_dir
        from kiro_crew.dashboard.urls import dashboard_socket_name
        from kiro_crew.loopback_http import tcp_verified_urlopen, unix_socket_urlopen

        if platform_compat.IS_WINDOWS:
            return tcp_verified_urlopen(request, timeout, verify_peer=self._verify_peer)
        return unix_socket_urlopen(
            request,
            timeout,
            socket_path=config_dir() / dashboard_socket_name(self._port),
            verify_peer=self._verify_peer,
        )


class ConnectionBridge(Bridge):
    """A :class:`Bridge` whose far end is the gateway proxy."""

    #: The proxy speaks streamable HTTP only, so its refusal is the answer to relay.
    falls_back_to_sse = False
    #: The proxy's one-shot approval covers exactly one forwarded ``tools/call``,
    #: so a resent call would be refused and audited as a denial. The provider's
    #: 404 is reported, saying a new session was started; that session, whose
    #: ``initialize`` the proxy forwards ungated, serves the next approved call.
    resends_after_renewal = False

    def _relay_body(self, body: bytes, headers: Any = None) -> list[Any]:
        # Only an answer the proxy marked as relayed is the provider's. Any other
        # (its own refusal, or a gateway too old to mark) is passed on as it is.
        if headers is None or not headers.get(PROVIDER_HEADER):
            return super()._relay_body(body, headers)
        try:
            msg = json.loads(body)
        except ValueError:
            return []
        return self._emit(_with_provider_note(msg, self._server))

    def _http_error_reason(self, exc: urllib.error.HTTPError, sent: bytes | None = None) -> str:
        # Only an answer the proxy marked as its own refusal is Kiro Crew's; any
        # other status is the provider's. Its body is quoted only when it is the
        # provider's own JSON-RPC error for the request sent, the text a 200 error
        # answer already relays; anything else is never quoted.
        if not (exc.headers and exc.headers.get(REFUSAL_HEADER)):
            reason = f"answered HTTP {exc.code} from the provider"
            said = _provider_error_message(exc, sent)
            return f'{reason}, which said: "{said}"' if said else reason
        try:
            detail = json.loads(exc.read() or b"{}").get("error")
        except (ValueError, AttributeError, OSError, RecursionError, http.client.HTTPException):
            detail = None
        if isinstance(detail, str) and detail:
            return f"was refused by Kiro Crew: {detail[:200]}"
        return f"was refused by Kiro Crew (HTTP {exc.code})"


class _AgentSocketOpener:
    """``open(request, timeout)`` over the agent socket with this process's capability.

    For a bridge under an enforced harness's credential mask, which hides the
    internal secret and the gateway record from it: it redeemed the one-time pickup
    its element carried, and the listener must be the gateway pid that element named
    (:mod:`kiro_crew.agent_ipc_client`). Never falls back to the dashboard socket.
    """

    def __init__(self, port: int) -> None:
        self._port = port

    def open(self, request: urllib.request.Request, timeout: float) -> Any:
        from kiro_crew import agent_ipc_client

        capability, sock = agent_ipc_client.current_capability(lambda: self._port)
        if not capability:
            raise urllib.error.URLError("no agent-socket capability for this Connection bridge")
        return agent_ipc_client.open_with_capability(
            request, timeout, capability=capability, socket_path=sock
        )


def build_bridge(doc: dict[str, Any], *, server: str, out: Any, err: Any) -> ConnectionBridge:
    """The bridge a verified ``connection`` snapshot describes."""
    from kiro_crew import agent_ipc_client
    from kiro_crew.loopback_http import loopback_url_host

    port = int(doc["port"])
    headers = {
        "X-Crew-Bridge": str(doc["version"]),
        "X-Crew-Bridge-Token": str(doc["bridge_token"]),
    }
    opener: Any
    if agent_ipc_client.take_pickup():
        # Under the mask: the capability is the credential, and the gateway holds it
        # to the session it was issued for.
        agent_ipc_client.current_capability(lambda: port)
        headers["X-Session-Key"] = str(doc["session"])
        opener = _AgentSocketOpener(port)
    else:
        from kiro_crew.config.loader_locations import read_local_secret
        from kiro_crew.session_token_sig import session_key_from_env_token, session_token_header

        headers["X-Internal-Secret"] = read_local_secret(port)
        # The secret branch names the bridge's session only with this process's
        # session token beside it, and only when that token resolves to the same
        # session: the gateway accepts a declared key only behind an attestation.
        token = session_token_header()
        if token and doc.get("session") and session_key_from_env_token() == str(doc["session"]):
            headers.update(token)
            headers["X-Session-Key"] = str(doc["session"])
        opener = _GatewayOpener(port)
    return ConnectionBridge(
        f"http://{loopback_url_host(port)}:{port}{PROXY_PATH}",
        headers,
        server=server,
        out=out,
        err=err,
        opener=opener,
    )


def run_connection_bridge(doc: dict[str, Any], *, server: str) -> int:
    """Serve the engine on this process's stdio; the exit status."""
    bridge = build_bridge(doc, server=server, out=sys.stdout.buffer, err=sys.stderr)
    return bridge.serve(sys.stdin.buffer)
