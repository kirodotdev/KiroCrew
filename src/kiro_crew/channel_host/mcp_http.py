"""A small MCP client over Streamable HTTP, for the host's own calls to a channel server.

Only what the events shim needs: ``initialize``, ``notifications/initialized``
and ``tools/call``, and on the ``MODERN_PROTOCOL`` era the SEP-3415 Events extension's
``events/stream`` (an SSE response read as it comes). The server is one this host started on loopback, so the URL
is ours, redirects are refused and no header leaves this machine. The port can
still change hands when the server exits, so each new connection writes nothing
until the server that accepted it is this OS user's, read from that connection's
own server end (``platform_compat.loopback_peer_is_this_users``); otherwise the
request fails and the key is not sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import types
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Any

import aiohttp

from kiro_crew.mcp_discovery_remote import _read_jsonrpc_response

if TYPE_CHECKING:
    from aiohttp.client_proto import ResponseHandler
    from aiohttp.tracing import Trace

#: A handshake revision the pinned server SDK accepts with plain ``initialize``.
PROTOCOL_VERSION = "2025-06-18"
_SESSION_HEADER = "Mcp-Session-Id"
#: The era the Events extension is advertised in (``server/discover``).
MODERN_PROTOCOL = "2026-07-28"
EVENTS_EXTENSION = "io.modelcontextprotocol/events"
_CLIENT_INFO = {"name": "kirocrew-channel-host", "version": "1"}
_ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": MODERN_PROTOCOL,
    "io.modelcontextprotocol/clientCapabilities": {"extensions": {EVENTS_EXTENSION: {}}},
    "io.modelcontextprotocol/clientInfo": _CLIENT_INFO,
}
#: The headers a modern request keeps from the connection's own.
_BASE_HEADERS = frozenset({"Authorization", "Accept", "Content-Type"})
#: The most bytes one SSE message may take; a longer one ends the stream.
SSE_MESSAGE_MAX = 4 * 1024 * 1024


async def _sse_messages(
    resp: aiohttp.ClientResponse, idle: Callable[[], float]
) -> AsyncIterator[dict[str, Any]]:
    """The JSON-RPC messages of an SSE response, each once its blank line arrives.

    The deadline runs from the last whole message, so bytes that make no message (an
    SSE comment, a frame cut short) do not keep a stalled stream alive."""
    loop = asyncio.get_running_loop()
    buf = b""
    data: list[bytes] = []
    last = loop.time()
    while True:
        left = idle() - (loop.time() - last)
        try:
            if left <= 0:
                raise asyncio.TimeoutError
            chunk = await asyncio.wait_for(resp.content.readany(), left)
        except asyncio.TimeoutError as exc:
            raise ChannelServerUnreachable("stream went quiet") from exc
        if not chunk:
            return  # closed, with or without a final result
        buf += chunk
        if len(buf) > SSE_MESSAGE_MAX:
            raise ChannelServerError("stream message too long")
        *lines, buf = buf.split(b"\n")
        for raw in lines:
            line = raw.rstrip(b"\r")
            if line.startswith(b"data:"):
                data.append(line[5:].lstrip(b" "))
                if sum(len(d) for d in data) > SSE_MESSAGE_MAX:
                    raise ChannelServerError("stream message too long")
            elif not line and data:
                text, data = b"\n".join(data), []
                try:
                    message = json.loads(text)
                except ValueError:
                    continue
                if isinstance(message, dict):
                    last = loop.time()
                    yield message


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

    async def _post(self, body: dict[str, Any], timeout: float) -> dict[str, Any] | None:
        assert self._session is not None
        try:
            async with self._session.post(
                self.url,
                json=body,
                headers=self._headers,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status == 202:
                    return None
                if resp.status != 200:
                    raise ChannelServerUnreachable(f"HTTP {resp.status}")
                if _SESSION_HEADER in resp.headers:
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

    async def _initialize(self) -> None:
        await self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "kirocrew-channel-host", "version": "1"},
            },
            30,
        )
        self._headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, 30)

    # -- the SEP-3415 Events extension, on the MODERN_PROTOCOL era ---------------

    def _modern_body(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        meta = {**(params.get("_meta") or {}), **_ENVELOPE}
        return {
            "jsonrpc": "2.0",
            "id": self._id,
            "method": method,
            "params": {**params, "_meta": meta},
        }

    def _modern_headers(self, method: str, params: dict[str, Any]) -> dict[str, str]:
        # A modern request stands alone: no session, the version and method as
        # headers, and on a named events request ``Mcp-Name`` (the extension's
        # routing rule; the server refuses a mismatch).
        headers = {k: v for k, v in self._headers.items() if k in _BASE_HEADERS}
        headers.update({"MCP-Protocol-Version": MODERN_PROTOCOL, "Mcp-Method": method})
        if method in ("events/poll", "events/stream"):
            headers["Mcp-Name"] = str(params.get("name", ""))
        return headers

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        """One request answered at once (``events/poll``, ``events/list``): its result,
        or :class:`ChannelServerError` for an error answer."""
        assert self._session is not None
        try:
            async with self._session.post(
                self.url,
                json=self._modern_body(method, params),
                headers=self._modern_headers(method, params),
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status != 200:
                    raise ChannelServerUnreachable(f"HTTP {resp.status}")
                answer = await _read_jsonrpc_response(resp)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ChannelServerUnreachable(type(exc).__name__) from exc
        except ValueError as exc:
            raise ChannelServerError(type(exc).__name__) from exc
        if not answer or "error" in answer or not isinstance(answer.get("result"), dict):
            err = (answer or {}).get("error") or {}
            raise ChannelServerError(str(err.get("message", "no result"))[:200])
        return dict(answer["result"])

    @contextlib.asynccontextmanager
    async def stream(
        self, method: str, params: dict[str, Any], idle: Callable[[], float]
    ) -> AsyncIterator[AsyncIterator[dict[str, Any]]]:
        """An ``events/stream`` request: each JSON-RPC message of its SSE response,
        as it comes. *idle* is the longest wait for the next message, in seconds
        (three heartbeats), read before each wait; past it the stream counts as dead.
        Leaving the block closes the connection, which ends the subscription."""
        assert self._session is not None
        body = self._modern_body(method, params)
        try:
            # The answer's headers within the idle bound too: a server that accepts
            # the connection and then stalls counts as dead, as a quiet stream does.
            resp = await asyncio.wait_for(
                self._session.post(
                    self.url,
                    json=body,
                    headers=self._modern_headers(method, params),
                    allow_redirects=False,
                    timeout=aiohttp.ClientTimeout(total=None, connect=30),
                ),
                idle(),
            )
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ChannelServerUnreachable(type(exc).__name__) from exc
        try:
            if resp.status != 200:
                raise ChannelServerUnreachable(f"HTTP {resp.status}")
            if not resp.headers.get("Content-Type", "").startswith("text/event-stream"):
                # An error before any event: a plain JSON answer.
                answer = await _read_jsonrpc_response(resp)
                err = (answer or {}).get("error") or {}
                raise ChannelServerError(str(err.get("message", "no stream"))[:200])
            yield _sse_messages(resp, idle)
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise ChannelServerUnreachable(type(exc).__name__) from exc
        finally:
            resp.close()

    async def call_tool(
        self, name: str, arguments: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        """The tool's JSON result; a tool error raises :class:`ChannelServerError`."""
        result = await self._request("tools/call", {"name": name, "arguments": arguments}, timeout)
        content = result.get("content") or [{}]
        text = str(content[0].get("text", "")) if isinstance(content[0], dict) else ""
        if result.get("isError"):
            # The MCP SDK puts "Error executing tool <name>: " before a tool's own
            # message; callers read the message itself ("no channel ...").
            text = text.removeprefix(f"Error executing tool {name}: ")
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
