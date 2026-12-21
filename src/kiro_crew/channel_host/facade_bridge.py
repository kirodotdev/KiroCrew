"""The bot facade's relay: what a bot's tool call carries before it reaches a channel server.

``connect`` relays the bot session's MCP traffic to its channel server with
:class:`kiro_crew.kas_http_bridge.Bridge`. This subclass adds the two checks the
built-in channels make on every outbound post, so a chat app served this way is
held to the same rules:

* The ``channels`` policy is asked for the entry's ``channel_type`` on every
  ``tools/call``, so a deny added while the gateway runs stops the bot's posts
  without a restart; the call is answered with an error and nothing is sent.
* Every string argument of a ``tools/call`` passes
  :func:`kiro_crew.security.exfil.redact_exfiltration_urls_then_credentials`, the
  scrub the built-in channel posts get, so a credential or an exfiltration URL the
  model writes is not published to the chat.

Every request carries the bot's key, and the facade read the server's URL once: a
server that exits leaves its port to whatever binds it next. So each connection
writes nothing until the server that accepted it is this OS user's, read from that
connection's own server end (``platform_compat.loopback_peer_is_this_users``), never
from whatever listens on the port by then; otherwise the request fails as
unreachable and the key is not sent.

A bot that skips the facade and talks to the server with its own key is outside
this relay; the OS sandbox is the boundary for that, as for any local MCP server.
"""

from __future__ import annotations

import http.client
import json
import urllib.request
from collections.abc import Callable
from typing import Any

from kiro_crew.kas_http_bridge import Bridge


class _ThisUsersConnection(http.client.HTTPConnection):
    """A connection that sends nothing unless the server that accepted it is this user's."""

    def connect(self) -> None:
        from kiro_crew.platform_compat import loopback_peer_is_this_users

        super().connect()
        try:
            ours = loopback_peer_is_this_users(self.sock.getsockname(), self.sock.getpeername())
        except OSError:  # reset before it could be read
            ours = None
        if ours is not True:
            self.close()
            raise OSError("the server it reached is not run by this user")


class _ThisUsersHandler(urllib.request.HTTPHandler):
    #: Ahead of the opener's own ``HTTPHandler``, which would answer the same URLs.
    handler_order = urllib.request.HTTPHandler.handler_order - 1

    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_ThisUsersConnection, req)


def _scrub(value: Any, redact: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_scrub(v, redact) for v in value]
    if isinstance(value, dict):
        return {k: _scrub(v, redact) for k, v in value.items()}
    return value


class ChannelBridge(Bridge):
    """A :class:`Bridge` that vets and scrubs each ``tools/call`` before relaying it."""

    def __init__(
        self,
        *args: Any,
        permitted: Callable[[], bool],
        redact: Callable[[str], str],
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._opener.add_handler(_ThisUsersHandler())
        self._permitted = permitted
        self._redact = redact

    def send(self, line: bytes) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            super().send(line)  # the base relay reports a line that is not JSON
            return
        if isinstance(msg, dict) and msg.get("method") == "tools/call":
            if not self._permitted():
                if "id" in msg:
                    self._fail([msg["id"]], "is denied by the channels policy")
                return
            params = msg.get("params")
            if isinstance(params, dict) and isinstance(params.get("arguments"), dict):
                params["arguments"] = _scrub(params["arguments"], self._redact)
                line = json.dumps(msg).encode("utf-8")
        super().send(line)
