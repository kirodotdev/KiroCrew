"""Probing a remote MCP server that speaks the older HTTP+SSE transport.

Such a server refuses the ``initialize`` POST that Streamable HTTP starts with, and
answers over a stream: a GET opens it, its first event (``endpoint``) names the
address to POST to, and each reply comes back as a ``message`` event. kiro-cli falls
back to it the way the MCP specification describes, so a server that works in a chat
must not read as one that cannot be reached. ``_probe_remote``
(:mod:`kiro_crew.mcp_discovery_remote`) uses this only after such a refusal, on the
session it already pinned to the vetted address (or through the proxy).

Everything the server sends is untrusted: the address in ``endpoint`` must have the
configured url's own origin, redirects are not followed, and the stream is bounded in
time and in size.
"""

from __future__ import annotations

import asyncio
import codecs
import json
import zlib
from collections import OrderedDict
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from types import MappingProxyType
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp

#: The statuses with which a server refuses a POST it has no route for. The
#: specification names "400, 404 or 405" as the ones to try the older transport on.
SSE_FALLBACK_STATUSES = frozenset({400, 404, 405})
#: How long the stream may take to name its address. A Streamable HTTP server may
#: answer the same GET with a stream that never does.
ENDPOINT_WAIT_SECS = 5.0
#: The most one stream may send before the probe gives up on it.
MAX_STREAM_CHARS = 8_000_000
#: The most a compressed answer grows by before its size is looked at again.
_INFLATE_STEP_BYTES = 1_000_000
#: Tells zlib to read the gzip or the zlib header, whichever the answer has.
_ANY_ZLIB_HEADER = zlib.MAX_WBITS | 32

_DEFAULT_PORTS = {"http": 80, "https": 443}


class SseStreamError(Exception):
    """The stream ended, or sent something the probe does not accept."""


#: Whether the last status check of an address had to use this transport, latest last.
#: ``acp.mcp_relay_launch`` reads it for a harness that cannot find that out itself.
_CHECKED_URLS: OrderedDict[str, bool] = OrderedDict()
_CHECKED_URLS_MAX = 256


def note_transport(url: str, *, sse: bool) -> None:
    """Remember which transport the server at *url* answered a status check over."""
    _CHECKED_URLS.pop(url, None)
    _CHECKED_URLS[url] = sse
    while len(_CHECKED_URLS) > _CHECKED_URLS_MAX:
        _CHECKED_URLS.popitem(last=False)


def speaks_only_sse(url: str) -> bool | None:
    """Whether the server at *url* speaks only this transport; ``None`` when unchecked."""
    return _CHECKED_URLS.get(url)


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or _DEFAULT_PORTS.get(parts.scheme)


def message_url(stream_url: str, endpoint: str) -> str:
    """The address *endpoint* names, or raise when it leaves the configured origin.

    The credential headers go to this address, so another host never gets them.
    """
    url = urljoin(stream_url, endpoint.strip())
    try:
        same = _origin(url) == _origin(stream_url)
    except ValueError:
        same = False
    if not same:
        raise SseStreamError("the server named a message address on another host")
    return url


async def answer_chunks(resp: aiohttp.ClientResponse) -> AsyncIterator[bytes]:
    """The answer's bytes, uncompressed, at most a bounded piece at a time.

    The probe's sessions leave a body compressed (``auto_decompress=False``): aiohttp
    may expand a whole network read at once, a thousand times its size, before a
    reader can count it. The probe asks for no compression, so this is for a server
    that compresses anyway.
    """
    coding = resp.headers.get("Content-Encoding", "").strip().lower()
    if coding in ("", "identity"):
        async for chunk in resp.content.iter_any():
            yield chunk
        return
    if coding not in ("gzip", "x-gzip", "deflate"):
        raise SseStreamError("the server compressed its answer in a way that was not asked for")
    inflate = zlib.decompressobj(wbits=_ANY_ZLIB_HEADER)
    async for chunk in resp.content.iter_any():
        while chunk:
            if inflate.eof:
                # A decoder keeps whatever follows its end. A gzip answer may go on with
                # another member, which gets its own; anything after deflate is not data.
                if coding == "deflate":
                    return
                inflate = zlib.decompressobj(wbits=_ANY_ZLIB_HEADER)
            yield inflate.decompress(chunk, _INFLATE_STEP_BYTES)
            chunk = inflate.unused_data if inflate.eof else inflate.unconsumed_tail
    yield inflate.flush()


async def _events(resp: aiohttp.ClientResponse) -> AsyncIterator[tuple[str, str]]:
    """Each ``(event, data)`` of the stream, in order."""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    buffer, size, event, data = "", 0, "message", []  # type: str, int, str, list[str]
    async for chunk in answer_chunks(resp):
        text = decoder.decode(chunk)
        size += len(text)
        if size > MAX_STREAM_CHARS:
            raise SseStreamError("the server's stream is too large")
        buffer += text
        *lines, buffer = buffer.split("\n")
        for raw in lines:
            line = raw.rstrip("\r")
            if not line:
                if data:
                    yield event, "\n".join(data)
                event, data = "message", []
                continue
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                event = value
            elif field == "data":
                data.append(value)


class SseChannel:
    """One open stream and the address its server takes messages on."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        headers: Mapping[str, str],
        events: AsyncIterator[tuple[str, str]],
        request_options: Mapping[str, Any] = MappingProxyType({}),
    ) -> None:
        self._session = session
        self._url = url
        self._headers = {**headers, "Content-Type": "application/json"}
        self._events = events
        self._request_options = request_options

    async def notify(self, body: Mapping[str, Any]) -> None:
        async with self._session.post(
            self._url,
            json=body,
            headers=self._headers,
            allow_redirects=False,
            **self._request_options,
        ) as resp:
            if not 200 <= resp.status < 300:
                raise SseStreamError(f"HTTP {resp.status}")

    async def request(self, body: Mapping[str, Any]) -> dict[str, Any]:
        """Send *body* and return the reply that carries its id."""
        await self.notify(body)
        async for event, data in self._events:
            if event != "message":
                continue
            try:
                reply = json.loads(data)
            except ValueError:
                continue
            if isinstance(reply, dict) and reply.get("id") == body["id"] and "method" not in reply:
                return reply
        raise SseStreamError("the server closed its stream before it answered")


@asynccontextmanager
async def open_sse_channel(
    streams: aiohttp.ClientSession,
    messages: aiohttp.ClientSession,
    url: str,
    headers: Mapping[str, str],
    request_options: Mapping[str, Any] = MappingProxyType({}),
) -> AsyncIterator[SseChannel | aiohttp.ClientResponse | None]:
    """The channel at *url*, or ``None`` when no older-transport server answers there.

    *streams* opens the stream and *messages* sends to it: the stream holds its
    connection for as long as the channel is used. *request_options* go with every
    request (``RemoteRoute.request_options``: the proxy).

    A server may ask for a sign-in only where its stream opens, so a ``401`` or ``403``
    is handed back as the response it is.
    """
    get_headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
    get_headers["Accept"] = "text/event-stream"
    async with streams.get(
        url, headers=get_headers, allow_redirects=False, **request_options
    ) as resp:
        if resp.status in (401, 403):
            yield resp
            return
        if resp.status != 200 or resp.content_type != "text/event-stream":
            yield None
            return
        events = _events(resp)
        try:
            async with asyncio.timeout(ENDPOINT_WAIT_SECS):
                event, data = await anext(events)
        except (TimeoutError, StopAsyncIteration):
            yield None
            return
        if event != "endpoint":
            yield None
            return
        yield SseChannel(messages, message_url(url, data), headers, events, request_options)
