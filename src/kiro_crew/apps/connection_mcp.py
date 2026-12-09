"""The MCP exchange behind a Connection call: one session, one ``tools/call``, bounded.

``apps/connection_calls.py`` decides WHETHER an app's call may go out; this module
makes it. Over the Streamable HTTP transport (offering ``MCP_CLIENT_PROTOCOL_VERSION`` and
stepping down on a ``-32602``, as every Kiro Crew client does), one call is:

1. ``initialize``, then ``notifications/initialized``, relaying ``Mcp-Session-Id``
   and the negotiated ``MCP-Protocol-Version``;
2. ``tools/list`` (followed through ``nextCursor``, at most :data:`MAX_TOOL_PAGES`
   pages) unless the tool's ``inputSchema`` is cached: each Connection's list is
   cached for :data:`TOOLS_TTL_S` seconds;
3. the caller's ``validate`` checks the arguments against that schema. A cached
   schema is checked before anything is sent;
4. ``tools/call``, whose JSON-RPC answer is returned as the ``CallToolResult``;
5. ``DELETE`` of the session, best effort, in the background once the answer is
   decided, so it can never delay or replace that answer.

A reply is JSON or an event stream; a stream is read only up to the JSON-RPC
response with the request's ``id``. Every reply is at most :data:`MAX_RESPONSE_BYTES`,
checked on ``Content-Length`` and on the bytes read. No redirect is followed.

A ``401`` anywhere means the vendor refused the bearer, so no tool ran: the caller's
*token_for* is asked once more with ``force=True`` and the exchange starts again.
Nothing else is retried, since a tool's idempotency is unknown.

The bearer lives in the request headers only. It is in no error, log line or
answer. Everything the vendor wrote that reaches the app passes one credential pass
(:func:`_redact_for_app`): every token this call sent is replaced, then the active
credential policy runs over the whole text (``app_redaction.redacted_for_app``). That
covers every string of the tool's result (:func:`scrub_result`, off the event loop),
whose structure and ``isError`` are kept, and the vendor's error text, which is cut
to :data:`MAX_ERROR_MESSAGE` characters only after the pass. Text the pass cannot run
on is withheld, never handed over. A transport error names its type only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from kiro_crew.http_proxy import resolve_proxy

logger = logging.getLogger(__name__)

#: Largest reply read for one request.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
#: How long one Connection's ``tools/list`` answer is reused.
TOOLS_TTL_S = 300.0
#: Most ``tools/list`` pages followed.
MAX_TOOL_PAGES = 10
#: Longest vendor error message passed back to the app.
MAX_ERROR_MESSAGE = 300
#: Seconds the best-effort session ``DELETE`` may take.
CLOSE_TIMEOUT_S = 5.0
SIGN_IN_HINT = "Connect it in Settings › Connections."

_CLIENT_INFO = {"name": "kirocrew-app-connection-call", "version": "1"}
_CHUNK = 64 * 1024
_ERROR_BODY_BYTES = 4096

#: ``(force) -> bearer``: the Connection's access token, renewed when *force*.
TokenFor = Callable[[bool], Awaitable[str]]
#: ``(arguments, inputSchema)``: raises :class:`ConnectionCallError` when they do not fit.
Validate = Callable[[dict[str, Any], Any], None]


class ConnectionCallError(Exception):
    """A call that did not succeed. ``code`` and ``status`` are the route's error body.

    ``upstream`` carries the vendor's own status, error type and message when the
    vendor answered an error. Nothing here holds a credential.
    """

    def __init__(
        self, status: int, code: str, message: str, *, upstream: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.upstream = upstream

    def body(self) -> dict[str, Any]:
        """``{"error": <message>, "code": <code>, "upstream": <vendor error or None>}``."""
        return {"error": self.message, "code": self.code, "upstream": self.upstream}


class _Refused(Exception):
    """The vendor answered 401: it refused the bearer, so nothing ran."""


def _bad_reply(what: str) -> ConnectionCallError:
    return ConnectionCallError(502, "connection_bad_reply", what)


# ---------------------------------------------------------------------------
# The tools/list cache
# ---------------------------------------------------------------------------

#: slug -> (expires at, on :func:`_now`; tool name -> its ``inputSchema``).
_tools_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _now() -> float:
    return time.monotonic()


def cached_schema(slug: str, tool: str) -> tuple[bool, Any]:
    """``(True, inputSchema)`` when *slug*'s fresh cached list names *tool*, else ``(False, None)``."""
    held = _tools_cache.get(slug)
    if held is None or held[0] <= _now():
        _tools_cache.pop(slug, None)
        return False, None
    if tool not in held[1]:
        return False, None
    return True, held[1][tool]


def remember_tools(slug: str, tools: dict[str, Any]) -> None:
    """Cache *slug*'s tool list for :data:`TOOLS_TTL_S` seconds."""
    _tools_cache[slug] = (_now() + TOOLS_TTL_S, dict(tools))


def forget_tools(slug: str | None = None) -> None:
    """Drop *slug*'s cached list, or every list."""
    if slug is None:
        _tools_cache.clear()
    else:
        _tools_cache.pop(slug, None)


# ---------------------------------------------------------------------------
# Reading a reply
# ---------------------------------------------------------------------------


#: Deepest nesting of a tool result handed to the app.
MAX_RESULT_DEPTH = 64
#: What stands in for vendor text the credential pass could not run on.
WITHHELD = "[withheld: could not be checked for credentials]"


def _redact_for_app(text: str, sent: list[str]) -> str:
    """*text* with every token this call sent replaced, then the app credential pass.

    The exact values sent go first: a bare token matches no secret pattern. Then the
    active credential policy runs over the whole text (``app_redaction.redacted_for_app``,
    which raises when the host cannot compose its policy).
    """
    from kiro_crew.apps.app_redaction import redacted_for_app  # noqa: PLC0415

    for value in sent:
        if value:
            text = text.replace(value, "[REDACTED]")
    return redacted_for_app(text)


def shorten(text: Any, sent: list[str]) -> str:
    """Vendor error text for the app: credentials removed over the whole text, then cut."""
    if not isinstance(text, str):
        return ""
    try:
        # Redacted before the cut, so a secret the cut would split is still recognized.
        return _redact_for_app(text, sent)[:MAX_ERROR_MESSAGE]
    except Exception:  # noqa: BLE001 - text that cannot be checked is not handed over
        return WITHHELD


def scrub_result(value: Any, sent: list[str], depth: int = 0) -> Any:
    """A tool result with the credential pass over every string in it. Blocking.

    The structure, numbers and flags (``isError``) are kept; every string, keys
    included, goes through :func:`_redact_for_app`. A result nested past
    :data:`MAX_RESULT_DEPTH` is refused, and one the pass cannot run on is withheld.
    """
    if depth > MAX_RESULT_DEPTH:
        raise _bad_reply("The Connection's answer is nested too deep.")
    if isinstance(value, str):
        try:
            return _redact_for_app(value, sent)
        except Exception:  # noqa: BLE001 - text that cannot be checked is not handed over
            raise ConnectionCallError(
                502,
                "connection_result_withheld",
                "The Connection's answer could not be checked for credentials, so it was "
                "withheld.",
            ) from None
    if isinstance(value, dict):
        return {
            scrub_result(k, sent, depth + 1): scrub_result(v, sent, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [scrub_result(v, sent, depth + 1) for v in value]
    return value


def _match(payload: Any, rid: int) -> dict[str, Any] | None:
    """The JSON-RPC response to request *rid* in *payload* (one message or a batch)."""
    for item in payload if isinstance(payload, list) else [payload]:
        if (
            isinstance(item, dict)
            and item.get("id") == rid
            and not isinstance(item.get("id"), bool)
            and ("result" in item or "error" in item)
        ):
            return item
    return None


def _event_message(event: bytes, rid: int) -> dict[str, Any] | None:
    """The response to *rid* one server-sent event carries, if it does."""
    lines = event.decode("utf-8", "replace").split("\n")
    data = "\n".join(ln[5:].removeprefix(" ") for ln in lines if ln.startswith("data:"))
    if not data.strip():
        return None
    try:
        return _match(json.loads(data), rid)
    except RecursionError:
        raise _bad_reply("The Connection's reply is not JSON-RPC.") from None
    except ValueError:
        return None


class _Counter:
    """Bytes read across one call, for the log line."""

    def __init__(self) -> None:
        self.read = 0
        self.status: int | str = "-"


async def _read_reply(resp: aiohttp.ClientResponse, rid: int, counter: _Counter) -> dict[str, Any]:
    declared = resp.content_length
    if declared is not None and declared > MAX_RESPONSE_BYTES:
        raise _bad_reply("The Connection's reply is too large.")
    size = 0
    if "text/event-stream" in resp.headers.get("Content-Type", "").lower():
        pending = b""
        async for chunk in resp.content.iter_any():
            size += len(chunk)
            counter.read += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise _bad_reply("The Connection's reply is too large.")
            pending = (pending + chunk).replace(b"\r\n", b"\n")
            *events, pending = pending.split(b"\n\n")
            for event in events:
                if (found := _event_message(event, rid)) is not None:
                    return found
        if pending.strip() and (found := _event_message(pending, rid)) is not None:
            return found
        raise _bad_reply("The Connection's reply ended before its answer.")
    raw = bytearray()
    async for chunk in resp.content.iter_chunked(_CHUNK):
        raw += chunk
        counter.read += len(chunk)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise _bad_reply("The Connection's reply is too large.")
    try:
        payload = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise _bad_reply("The Connection's reply is not JSON-RPC.") from None
    found = _match(payload, rid)
    if found is None:
        raise _bad_reply("The Connection's reply is not JSON-RPC.")
    return found


async def _error_text(resp: aiohttp.ClientResponse) -> str:
    """The start of an error body: a JSON-RPC or JSON ``message`` when it has one."""
    try:
        raw = await resp.content.read(_ERROR_BODY_BYTES)
    except (aiohttp.ClientError, ValueError):
        return ""
    text = raw.decode("utf-8", "replace")
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        return text
    error = doc.get("error") if isinstance(doc, dict) else None
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return str(error["message"])
    if isinstance(doc, dict) and isinstance(doc.get("message"), str):
        return str(doc["message"])
    return text


# ---------------------------------------------------------------------------
# One MCP session
# ---------------------------------------------------------------------------


class _Session:
    """One Streamable HTTP session to *url* with one bearer. ``repr`` shows no header."""

    def __init__(
        self, http: aiohttp.ClientSession, url: str, token: str, sent: list[str], counter: _Counter
    ) -> None:
        self._http = http
        self._url = url
        self._sent = sent
        self._counter = counter
        self._headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }
        self._id = 0

    def __repr__(self) -> str:
        return f"<connection MCP session {self._url}>"

    async def _post(self, body: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """POST one message; its JSON-RPC reply (``None`` for a notification) and session id."""
        rid = body.get("id")
        async with self._http.post(
            self._url,
            data=json.dumps(body, separators=(",", ":"), allow_nan=False).encode("utf-8"),
            headers=self._headers,
            allow_redirects=False,
            proxy=resolve_proxy(self._url),
        ) as resp:
            self._counter.status = resp.status
            if resp.status == 401:
                raise _Refused()
            ok = resp.status == 200 or (rid is None and 200 <= resp.status < 300)
            if not ok:
                message = shorten(await _error_text(resp), self._sent)
                raise ConnectionCallError(
                    502,
                    "connection_call_failed",
                    message or f"The Connection answered HTTP {resp.status}.",
                    upstream={"status": resp.status, "type": "http", "message": message},
                )
            session_id = resp.headers.get("Mcp-Session-Id")
            if not isinstance(rid, int):
                return None, session_id
            return await _read_reply(resp, rid, self._counter), session_id

    async def _rpc(self, method: str, params: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        reply, session_id = await self._post(body)
        if reply is None:
            raise _bad_reply("The Connection's reply is not JSON-RPC.")
        return reply, session_id

    def _result(self, reply: dict[str, Any]) -> dict[str, Any]:
        error = reply.get("error")
        if error is not None:
            error = error if isinstance(error, dict) else {}
            code = error.get("code")
            message = shorten(error.get("message"), self._sent)
            raise ConnectionCallError(
                502,
                "connection_call_failed",
                message or "The Connection answered an error.",
                upstream={
                    "status": self._counter.status,
                    "type": str(code) if isinstance(code, int) else "",
                    "message": message,
                },
            )
        result = reply.get("result")
        if not isinstance(result, dict):
            raise _bad_reply("The Connection's answer carries no result.")
        return result

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """One request's ``result``; a JSON-RPC error is :class:`ConnectionCallError`."""
        reply, _ = await self._rpc(method, params)
        return self._result(reply)

    async def initialize(self) -> None:
        # Deferred: the probe state is off the gateway's boot path.
        from kiro_crew.mcp_discovery_probe_state import (  # noqa: PLC0415
            MCP_CLIENT_PROTOCOL_VERSION,
            downgrade_protocol_version,
            negotiated_protocol_version,
        )

        def params(version: str) -> dict[str, Any]:
            return {"protocolVersion": version, "capabilities": {}, "clientInfo": _CLIENT_INFO}

        version = MCP_CLIENT_PROTOCOL_VERSION
        reply, session_id = await self._rpc("initialize", params(version))
        if fallback := downgrade_protocol_version(reply, version):
            version = fallback
            reply, session_id = await self._rpc("initialize", params(version))
        self._result(reply)
        self._headers["MCP-Protocol-Version"] = negotiated_protocol_version(reply, version)
        if session_id:
            self._headers["Mcp-Session-Id"] = session_id
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    async def list_tools(self) -> dict[str, Any]:
        """Tool name -> ``inputSchema``, across at most :data:`MAX_TOOL_PAGES` pages."""
        tools: dict[str, Any] = {}
        cursor: str | None = None
        for _ in range(MAX_TOOL_PAGES):
            result = await self.request("tools/list", {"cursor": cursor} if cursor else {})
            items = result.get("tools")
            if not isinstance(items, list):
                raise _bad_reply("The Connection's tool list is not a list.")
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    tools[item["name"]] = item.get("inputSchema")
            nxt = result.get("nextCursor")
            if not isinstance(nxt, str) or not nxt:
                break
            cursor = nxt
        return tools

    def close_later(self) -> None:
        """End the session in the background, best effort, outside the call's deadline.

        The answer is already decided when this runs: a slow or failed ``DELETE``
        must never turn a tool's result, which may have changed the person's data,
        into a timeout. The task gets its own HTTP session and
        :data:`CLOSE_TIMEOUT_S`, and is held in :data:`_closing` until it ends.
        """
        if "Mcp-Session-Id" not in self._headers:
            return
        task = asyncio.get_running_loop().create_task(
            _delete_session(self._url, dict(self._headers))
        )
        _closing.add(task)
        task.add_done_callback(_closing.discard)


#: Session ``DELETE`` tasks still running, so none is collected before it ends.
_closing: set[asyncio.Task[None]] = set()


async def _delete_session(url: str, headers: dict[str, str]) -> None:
    try:
        timeout = aiohttp.ClientTimeout(total=CLOSE_TIMEOUT_S)
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.delete(
                url, headers=headers, allow_redirects=False, proxy=resolve_proxy(url)
            ):
                pass
    except Exception:  # noqa: BLE001 - the answer is already decided
        logger.debug("connection call: the session DELETE failed", exc_info=False)


async def drain_closes() -> None:
    """Wait for every background session ``DELETE`` to end (tests, shutdown)."""
    while _closing:
        await asyncio.gather(*list(_closing), return_exceptions=True)


async def _exchange(
    session: _Session,
    slug: str,
    tool: str,
    arguments: dict[str, Any],
    validate: Validate,
    *,
    validated: bool,
) -> dict[str, Any]:
    await session.initialize()
    if not validated:
        tools = await session.list_tools()
        remember_tools(slug, tools)
        if tool not in tools:
            raise ConnectionCallError(
                404, "connection_tool_missing", f"The Connection offers no tool {tool!r}."
            )
        # Off the loop: a ``pattern`` check runs in a bounded subprocess.
        await asyncio.to_thread(validate, arguments, tools[tool])
    result = await session.request("tools/call", {"name": tool, "arguments": arguments})
    return result


async def call_tool(
    url: str,
    slug: str,
    tool: str,
    arguments: dict[str, Any],
    *,
    token_for: TokenFor,
    validate: Validate,
    timeout_s: float,
    stats: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call *tool* on the MCP server at *url*; its ``CallToolResult``. Raises ConnectionCallError.

    *stats*, when given, receives the vendor's last HTTP ``status`` and the bytes
    ``read``, for the caller's log line.
    """
    counter = _Counter()
    hit, schema = cached_schema(slug, tool)
    if hit:
        await asyncio.to_thread(validate, arguments, schema)
    sent: list[str] = []
    timeout = aiohttp.ClientTimeout(total=timeout_s, connect=min(10.0, timeout_s))
    try:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            for force in (False, True):
                token = await token_for(force)
                sent.append(token)
                session = _Session(http, url, token, sent, counter)
                try:
                    result = await _exchange(
                        session, slug, tool, arguments, validate, validated=hit
                    )
                    # Off the loop: the reply can be 8 MiB, and the pass reads all of it.
                    scrubbed: dict[str, Any] = await asyncio.to_thread(
                        scrub_result, result, list(sent)
                    )
                    return scrubbed
                except _Refused:
                    continue
                finally:
                    session.close_later()
    except ConnectionCallError:
        raise
    except asyncio.TimeoutError:
        raise ConnectionCallError(
            504, "connection_unreachable", "The Connection did not answer in time."
        ) from None
    except aiohttp.ClientError as exc:
        # The type only: the message can carry the URL or a header.
        raise ConnectionCallError(
            502,
            "connection_unreachable",
            f"The Connection could not be reached ({type(exc).__name__}).",
        ) from None
    except ValueError as exc:
        # A header value aiohttp refuses; the values are the bearer and the session id.
        raise ConnectionCallError(
            502,
            "connection_unreachable",
            f"The Connection request could not be built ({type(exc).__name__}).",
        ) from None
    except Exception as exc:  # noqa: BLE001 - any other failure still answers with a code
        # The type only: the message can quote vendor bytes or a header.
        raise ConnectionCallError(
            502,
            "connection_bad_reply",
            f"The Connection's reply could not be handled ({type(exc).__name__}).",
        ) from None
    finally:
        if stats is not None:
            stats["status"] = counter.status
            stats["read"] = counter.read
    raise ConnectionCallError(
        409,
        "connection_sign_in_required",
        f"The Connection refused the sign-in. {SIGN_IN_HINT}",
    )


__all__ = [
    "CLOSE_TIMEOUT_S",
    "MAX_ERROR_MESSAGE",
    "MAX_RESPONSE_BYTES",
    "MAX_TOOL_PAGES",
    "SIGN_IN_HINT",
    "TOOLS_TTL_S",
    "ConnectionCallError",
    "TokenFor",
    "Validate",
    "MAX_RESULT_DEPTH",
    "WITHHELD",
    "cached_schema",
    "call_tool",
    "drain_closes",
    "forget_tools",
    "remember_tools",
    "scrub_result",
    "shorten",
]
