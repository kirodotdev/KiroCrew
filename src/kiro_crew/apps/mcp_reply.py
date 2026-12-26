"""The one reader of what an MCP server sends back on a request's POST.

MCP Streamable HTTP lets a server answer a request with one JSON body or with an event
stream, and send its own requests and notifications on that stream before the answer.
Both forms come here as messages and are told apart by one rule:

* a message with a ``method`` is the server's own and never our answer, whatever its id:
  a server counts its ids separately, so its ``ping`` can carry the id we wait for;
* a message without one is our answer when it carries our id, or when it is an error with
  no id (a server that could not read the id; one request waits per POST).

A server's request is handed to *on_request* and never delays the answer. Nothing here
sends: a stream that ends early is :class:`BadReply`, and the request is not repeated,
because whether the tool ran is unknown.

shortcut: a broken stream is not resumed with ``Last-Event-ID``; add that GET when a
Connection is seen to close its streams early and offer the event ids for it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import aiohttp

from kiro_crew.apps.call_json import answer_size, parse_reply

#: Largest reply read: one JSON body, or everything on a stream up to the answer.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_CHUNK = 64 * 1024
_BOM = b"\xef\xbb\xbf"


class BadReply(Exception):
    """The reply cannot be used; the text finishes "The Connection's reply …"."""


def _event_data(event: bytes) -> bytes:
    """The ``data`` lines of one event, joined; empty for a comment or a priming event."""
    lines = event.removeprefix(_BOM).split(b"\n")
    return b"\n".join(ln[5:].removeprefix(b" ") for ln in lines if ln.startswith(b"data:"))


async def _payloads(resp: aiohttp.ClientResponse, stream: bool) -> AsyncIterator[bytes]:
    """The body, or each event's data as it arrives (the last one even without its blank line)."""
    if (resp.content_length or 0) > MAX_RESPONSE_BYTES:
        raise BadReply("is too large")
    read = 0
    buffer = bytearray()
    after_cr = False
    async for chunk in resp.content.iter_chunked(_CHUNK):
        read += len(chunk)
        if read > MAX_RESPONSE_BYTES:
            raise BadReply("is too large")
        if not stream:
            buffer += chunk
            continue
        # A line ends with CRLF, LF or CR, and a CRLF can be split over two chunks.
        if after_cr and chunk.startswith(b"\n"):
            chunk = chunk[1:]
        after_cr = chunk.endswith(b"\r")
        searched = max(0, len(buffer) - 1)
        buffer += chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        start = 0
        while (end := buffer.find(b"\n\n", max(start, searched))) >= 0:
            yield _event_data(bytes(buffer[start:end]))
            start = end + 2
        del buffer[:start]
    yield _event_data(bytes(buffer)) if stream else bytes(buffer)


def _is_answer(message: dict[str, Any], want_id: int) -> bool:
    got = message.get("id")
    if got is None:
        return isinstance(message.get("error"), dict)
    # Some servers send a number id back as text; one request waits, so it is still ours.
    return not isinstance(got, bool) and (got == want_id or got == str(want_id))


async def read_answer(
    resp: aiohttp.ClientResponse, want_id: int, on_request: Callable[[dict[str, Any]], None]
) -> dict[str, Any]:
    """The JSON-RPC answer to request *want_id*; raises :class:`BadReply`.

    A stream can stay open after its answer, so it is read up to the answer only.
    *on_request* gets each request of the server and must not block.
    """
    stream = "text/event-stream" in (resp.headers.get("Content-Type") or "").lower()
    async for payload in _payloads(resp, stream):
        if stream and not payload.strip():
            continue
        try:
            value, finite = parse_reply(payload)
        except RecursionError:
            raise BadReply("is nested too deep") from None
        except ValueError:
            if stream:
                continue  # an event that is not JSON is not the answer
            raise BadReply("is not JSON-RPC") from None
        # An array is a batch, which a server on an older protocol version may send.
        for message in value if isinstance(value, list) else [value]:
            if not isinstance(message, dict):
                continue
            if message.get("method") is not None:
                if isinstance(message.get("id"), (int, str)):
                    on_request(message)
            elif _is_answer(message, want_id):
                if not finite:
                    # The number may be in another message of the batch.
                    try:
                        answer_size(message)
                    except (ValueError, RecursionError):
                        raise BadReply("holds a number JSON cannot carry") from None
                return message
    raise BadReply("held no answer")


#: What MCP requires in each kind of content block; a kind not listed passes with its ``type``.
_BLOCK_FIELDS: dict[str, dict[str, type]] = {
    "text": {"text": str},
    "image": {"data": str, "mimeType": str},
    "audio": {"data": str, "mimeType": str},
    "resource": {"resource": dict},
    "resource_link": {"uri": str, "name": str},
}


def _is_block(block: Any) -> bool:
    if not isinstance(block, dict) or not isinstance(block.get("type"), str):
        return False
    fields = _BLOCK_FIELDS.get(block["type"], {})
    if not all(isinstance(block.get(name), kind) for name, kind in fields.items()):
        return False
    if block["type"] != "resource":
        return True
    held = block["resource"]
    return isinstance(held.get("uri"), str) and any(
        isinstance(held.get(name), str) for name in ("text", "blob")
    )


def tool_result(result: dict[str, Any]) -> dict[str, Any]:
    """The ``CallToolResult`` fields of *result*; raises :class:`BadReply` when one is malformed.

    ``content`` is always in the answer. MCP requires it, but servers leave it out beside
    ``structuredContent`` and MCP's own TypeScript SDK reads that as an empty list, so it is here too.
    """
    out = {k: result[k] for k in ("content", "structuredContent", "isError") if k in result}
    if not isinstance(out.get("structuredContent", {}), dict):
        raise BadReply("held structured content that is not an object")
    if not isinstance(out.get("isError", False), bool):
        raise BadReply("held an error mark that is not true or false")
    if "structuredContent" in out:
        out.setdefault("content", [])
    content = out.get("content")
    if not isinstance(content, list) or not all(map(_is_block, content)):
        raise BadReply("held no valid content list")
    return out


def answer_to(request: dict[str, Any]) -> dict[str, Any]:
    """What we answer a server's *request*: a ping is alive, anything else is not offered."""
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
    if request.get("method") == "ping":
        return {**reply, "result": {}}
    return {**reply, "error": {"code": -32601, "message": "Method not found"}}


__all__ = ["MAX_RESPONSE_BYTES", "BadReply", "answer_to", "read_answer", "tool_result"]
