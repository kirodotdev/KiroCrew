"""The stdio MCP server KAS runs for a remote server the gateway shares across runtimes.

Started by :mod:`kiro_crew.kas_env_shim` from a launch snapshot that names a
``share``. It is :class:`kiro_crew.kas_http_bridge.Bridge` with one change: every
message goes to the gateway (``/api/remote-mcp-share``), which relays it over the one
upstream session it keeps for that server (:mod:`kiro_crew.mcp_gateway.remote_share`)
and adds the bearer there.

Only the gateway holds the sign-in. This process holds no token, runs no
``headersHelper`` and reads no login file: the share snapshot carries no helper, and
there is no fallback to a per-runtime bridge. A runtime that cannot reach the
gateway (an enforced harness's credential mask hides the internal secret), or that the
gateway does not admit, answers each request with that reason instead.

The peer must be this user's recorded gateway before any byte is sent (the owner-only
dashboard Unix socket on POSIX, verified loopback TCP on Windows), as for a Crew-owned
Connection bridge (:mod:`kiro_crew.kas_connection_bridge`).

One of these runs per engine process per server, so it imports only leaf modules.
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import urllib.error
from typing import Any

from kiro_crew.kas_http_bridge import Bridge, _request_ids

SHARE_PATH = "/api/remote-mcp-share"
#: Same names as in ``mcp_gateway.remote_share``; spelled here so the bridge does
#: not import the gateway module.
SHARE_HEADER = "X-Crew-Share"
SHARE_TOKEN_HEADER = "X-Crew-Share-Token"
REFUSAL_HEADER = "X-Crew-Share-Refusal"
ACCOUNT_CHANGED_CODE = "account_changed"

_GATEWAY_REFUSED = "was refused by Kiro Crew"


class ShareBridge(Bridge):
    """A :class:`Bridge` whose far end is the gateway's shared session."""

    #: The gateway speaks Streamable HTTP only, so its answer is the one to relay.
    falls_back_to_sse = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._answered = threading.local()

    @property
    def resends_after_renewal(self) -> bool:  # type: ignore[override]
        """Whether the request just answered 404 is sent again on the new session.

        Not when the gateway ended its session because the signed-in account changed:
        the new session is the new account's, and a call made under the old one is never
        replayed there. Read right after the answer, on the thread that got it."""
        return not getattr(self._answered, "account_changed", False)

    def _signed_headers(self) -> dict[str, str]:
        # Name this runtime's session, behind its own session token, as a Connection
        # bridge does: a gateway that refuses sessionless internal calls admits it then.
        # Read on every request, never kept: a warm-pool claim re-points the token's
        # mapping to the claiming chat while this process keeps running.
        from kiro_crew.session_token_sig import session_key_from_env_token, session_token_header

        headers = super()._signed_headers()
        token = session_token_header()
        session = session_key_from_env_token()
        if token and session:
            headers.update(token)
            headers["X-Session-Key"] = session
        return headers

    def _http_error_reason(self, exc: urllib.error.HTTPError, sent: bytes | None = None) -> str:
        # Only an answer the gateway marked as its own is Kiro Crew's; any other
        # status is the remote server's, reported as the direct bridge reports it.
        self._answered.account_changed = False
        if not (exc.headers and exc.headers.get(REFUSAL_HEADER)):
            return super()._http_error_reason(exc, sent)
        try:
            body = json.loads(exc.read() or b"{}")
            detail = body.get("error")
            self._answered.account_changed = body.get("code") == ACCOUNT_CHANGED_CODE
        except (ValueError, AttributeError, OSError, RecursionError, http.client.HTTPException):
            detail = None
        if isinstance(detail, str) and detail:
            return f"{_GATEWAY_REFUSED}: {detail[:200]}"
        return f"{_GATEWAY_REFUSED} (HTTP {exc.code})"


class UnreachableShare(Bridge):
    """A shared server this runtime cannot reach: every request is answered with why.

    It sends nothing anywhere and runs no helper; the sign-in stays the gateway's."""

    def send(self, line: bytes) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            return
        ids = _request_ids(msg)
        if ids:
            self._fail(
                ids,
                "is shared by the Kiro Crew gateway, which this runtime cannot reach"
                " (no internal secret here); it holds no sign-in of its own",
            )


def build_bridge(doc: dict[str, Any], *, server: str, out: Any, err: Any) -> Bridge:
    """The bridge a verified ``share`` snapshot describes."""
    from kiro_crew.config.loader_locations import read_local_secret

    port = int(doc["port"])
    secret = read_local_secret(port)
    if not secret:
        return UnreachableShare(str(doc.get("url") or ""), {}, server=server, out=out, err=err)
    from kiro_crew.kas_connection_bridge import _GatewayOpener

    headers = {
        "X-Internal-Secret": secret,
        SHARE_HEADER: str(doc["share"]),
        SHARE_TOKEN_HEADER: str(doc["share_token"]),
    }
    return ShareBridge(
        f"http://127.0.0.1:{port}{SHARE_PATH}",
        headers,
        server=server,
        out=out,
        err=err,
        opener=_GatewayOpener(port),  # type: ignore[arg-type]
    )


def run_share_bridge(doc: dict[str, Any], *, server: str) -> int:
    """Serve the engine on this process's stdio; the exit status."""
    bridge = build_bridge(doc, server=server, out=sys.stdout.buffer, err=sys.stderr)
    return bridge.serve(sys.stdin.buffer)
