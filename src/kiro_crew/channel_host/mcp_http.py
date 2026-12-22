"""A small MCP client over Streamable HTTP, for the host's own calls to a channel server.

Only what the events shim needs: ``initialize`` (advertising the SEP-3415 events
extension and keeping the server's capabilities), ``notifications/initialized``,
``tools/call`` and any other request through :meth:`McpHttpClient.request`
(``events/list``, ``events/poll``). The server is one this host started on loopback, so the URL
is ours, redirects are refused and no header leaves this machine. The port can
still change hands when the server exits, so each new connection writes nothing
until the server that accepted it is this OS user's, read from that connection's
own server end (``platform_compat.loopback_peer_is_this_users``); otherwise the
request fails and the key is not sent.
"""

from __future__ import annotations

import asyncio
import json
import types
from typing import TYPE_CHECKING, Any

import aiohttp

from kiro_crew.mcp_discovery_remote import _read_jsonrpc_response

if TYPE_CHECKING:
    from aiohttp.client_proto import ResponseHandler
    from aiohttp.tracing import Trace

#: A handshake revision the pinned server SDK accepts with plain ``initialize``.
PROTOCOL_VERSION = "2025-06-18"
_SESSION_HEADER = "Mcp-Session-Id"
#: The SEP-3415 events extension, advertised in ``initialize`` (as the stdio client does).
EVENTS_EXTENSION = "io.modelcontextprotocol/events"
#: The revision whose stateless ``server/discover`` carries ``capabilities.extensions``;
#: the pinned server SDK leaves extensions out of a 2025 ``initialize`` answer.
MODERN_PROTOCOL_VERSION = "2026-07-28"
_CLIENT_INFO = {"name": "kirocrew-channel-host", "version": "1"}
_CLIENT_CAPS: dict[str, Any] = {"extensions": {EVENTS_EXTENSION: {}}}


class ChannelServerError(Exception):
    """The server could not be reached, or answered with an error."""


class ChannelServerUnreachable(ChannelServerError):
    """The request did not get an answer: the connection failed or broke (a
    restart), it timed out, or the server answered with an HTTP error."""


class _ThisUsersConnector(aiohttp.TCPConnector):
    """A connector whose new connections carry nothing until their server is this user's."""

    async def _create_connection(
        self, req: aiohttp.ClientRequest, traces: list[Trace], timeout: aiohttp.ClientTimeout
    ) -> ResponseHandler:
        from kiro_crew.platform_compat import loopback_peer_is_this_users

        proto = await super()._create_connection(req, traces, timeout)
        ours: bool | None = None
        try:
            sock = None if proto.transport is None else proto.transport.get_extra_info("socket")
            if sock is not None:
                ours = await asyncio.to_thread(
                    loopback_peer_is_this_users, sock.getsockname(), sock.getpeername()
                )
        except OSError:  # reset before it could be read
            ours = None
        except BaseException:
            proto.close()
            raise
        if ours is not True:
            proto.close()
            raise aiohttp.ClientConnectionError("the server it reached is not run by this user")
        return proto


class McpHttpClient:
    def __init__(self, url: str, key: str):
        self.url = url
        self._headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        self._session: aiohttp.ClientSession | None = None
        self._id = 0
        #: The server's ``initialize`` capabilities; empty until connected.
        self.capabilities: dict[str, Any] = {}

    async def __aenter__(self) -> "McpHttpClient":
        self._session = aiohttp.ClientSession(connector=_ThisUsersConnector())
        try:
            await self._initialize()
        except BaseException:
            await self._session.close()
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: types.TracebackType | None,
    ) -> None:
        if self._session is not None:
            await self._session.close()

    async def _post(
        self, body: dict[str, Any], timeout: float, headers: dict[str, str] | None = None
    ) -> dict[str, Any] | None:
        """POST one message on this connection's session, or, with *headers*, as a
        stateless request that neither sends nor adopts a session id."""
        assert self._session is not None
        try:
            async with self._session.post(
                self.url,
                json=body,
                headers=self._headers if headers is None else headers,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status == 202:
                    return None
                if resp.status != 200:
                    raise ChannelServerUnreachable(f"HTTP {resp.status}")
                if headers is None and _SESSION_HEADER in resp.headers:
                    self._headers[_SESSION_HEADER] = resp.headers[_SESSION_HEADER]
                return await _read_jsonrpc_response(resp)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ChannelServerUnreachable(type(exc).__name__) from exc
        except ValueError as exc:
            raise ChannelServerError(type(exc).__name__) from exc

    async def _request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        self._id += 1
        answer = await self._post(
            {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}, timeout
        )
        if not answer or "error" in answer or not isinstance(answer.get("result"), dict):
            err = (answer or {}).get("error") or {}
            raise ChannelServerError(str(err.get("message", "no result"))[:200])
        return dict(answer["result"])

    async def request(
        self, method: str, params: dict[str, Any], timeout: float = 30
    ) -> dict[str, Any]:
        """One JSON-RPC request; an error answer raises :class:`ChannelServerError`."""
        return await self._request(method, params, timeout)

    async def discover(self, timeout: float = 30) -> dict[str, Any]:
        """The server's capabilities from a stateless ``server/discover`` (the MCP revision that adds it).

        A request of its own beside this connection's 2025 session, which it leaves
        untouched; the bearer is the connection's. A server of an older revision
        answers an error, raised as :class:`ChannelServerError`.
        """
        self._id += 1
        headers = {
            k: v
            for k, v in self._headers.items()
            if k not in (_SESSION_HEADER, "MCP-Protocol-Version")
        }
        headers.update(
            {"MCP-Protocol-Version": MODERN_PROTOCOL_VERSION, "Mcp-Method": "server/discover"}
        )
        envelope = {
            "io.modelcontextprotocol/protocolVersion": MODERN_PROTOCOL_VERSION,
            "io.modelcontextprotocol/clientCapabilities": _CLIENT_CAPS,
            "io.modelcontextprotocol/clientInfo": _CLIENT_INFO,
        }
        body = {
            "jsonrpc": "2.0",
            "id": self._id,
            "method": "server/discover",
            "params": {"_meta": envelope},
        }
        answer = await self._post(body, timeout, headers=headers)
        result = (answer or {}).get("result")
        if not answer or "error" in answer or not isinstance(result, dict):
            raise ChannelServerError("server/discover: no result")
        caps = result.get("capabilities")
        return dict(caps) if isinstance(caps, dict) else {}

    async def _initialize(self) -> None:
        result = await self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": _CLIENT_CAPS,
                "clientInfo": _CLIENT_INFO,
            },
            30,
        )
        caps = result.get("capabilities")
        self.capabilities = dict(caps) if isinstance(caps, dict) else {}
        self._headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, 30)

    async def call_tool(
        self, name: str, arguments: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        """The tool's JSON result; a tool error raises :class:`ChannelServerError`."""
        result = await self._request("tools/call", {"name": name, "arguments": arguments}, timeout)
        content = result.get("content") or [{}]
        text = str(content[0].get("text", "")) if isinstance(content[0], dict) else ""
        if result.get("isError"):
            raise ChannelServerError(text[:200] or "tool error")
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise ChannelServerError("tool result is not JSON") from exc
        if not isinstance(value, dict):
            raise ChannelServerError("tool result is not an object")
        return value
