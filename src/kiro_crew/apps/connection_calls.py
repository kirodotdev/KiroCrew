"""Connection calls: the gateway calls an approved Connection tool for an app, with Crew's sign-in.

An app names the tools it needs in ``permissions.connectionCalls``
(``apps/connection_call_grants.py``) and the owner approves them as a staged grant.
Two callers reach :func:`call_connection_tool`:

* ``POST /api/apps/{name}/connections/{slug}/call`` (``apps/connection_call_routes.py``):
  the app's backend with its own app token;
* ``await ctx.connection_call(slug, tool, arguments)`` (``apps/context.py``): the
  app's in-gateway hooks.

The order is fixed, and a refusal at any step sends nothing to the vendor:

1. ``<slug>/<tool>`` in ``app_connection_calls(app)``: exact set membership;
2. the arguments are a JSON object within :data:`MAX_REQUEST_BYTES` and
   :data:`MAX_INPUT_DEPTH`;
3. at most :data:`MAX_IN_FLIGHT` calls of one app run at once;
4. Crew holds this Connection's sign-in (``crew_oauth.custody_on`` and
   ``crew_oauth.holds_grant``);
5. the governance ceiling's ``mcp`` scope admits ``@<slug>/<tool>`` for the app;
6. the MCP session: ``initialize``, ``tools/list`` (the tool must exist, and the
   arguments must satisfy its ``inputSchema``), then ``tools/call``.

**Endpoint.** The call goes only to the Connection's registry ``mcp_url``, the
resource Crew's sign-in was issued for (RFC 8707). HTTPS only, redirects never
followed. The app chooses no host, path or header.

**Credential.** ``crew_oauth.usable_grant(slug)``, refreshed single-flight there. A
vendor 401 renews the refused revision once (``refused=``; a pair another call renewed
since is sent as it is) and runs the session once more; there
is no other retry, because whether a tool may run twice is unknown. Each approval
names the grant it was given for, and each token read (the first and the renewal)
returns the id of the grant that token belongs to: unless the approval names that
grant, the call refuses (``connection_grant_changed``) before the token is sent.

The token never leaves this process: it is in no log line, no error, no answer and
no audit row. Vendor error text passed back is redacted first.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from kiro_crew.apps.call_json import answer_size, compact_json, parse_reply
from kiro_crew.apps.connection_call_grants import (
    app_connection_calls,
    connection_call_bindings,
    declared_connection_calls,
    entry,
    is_connection_slug,
    is_tool_name,
)
from kiro_crew.apps.kiro_operations import kiro_app_enabled
from kiro_crew.apps.sent_redaction import remove_sent, sent_removed_text
from kiro_crew.http_proxy import ProxyUnavailable, resolve_proxy

logger = logging.getLogger(__name__)

#: Largest JSON request body read from a caller.
MAX_REQUEST_BYTES = 1024 * 1024
#: Deepest nesting of the arguments.
MAX_INPUT_DEPTH = 32
#: Largest vendor reply read, per message.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
#: Seconds one call may take end to end, the whole MCP session included.
TIMEOUT_S = 60.0
#: Calls of one app that may run at once.
MAX_IN_FLIGHT = 8
#: Longest vendor error message passed back to the app.
MAX_ERROR_MESSAGE = 300
#: Seconds a Connection's tool list is reused before it is read again.
TOOLS_CACHE_S = 300.0
#: Most ``tools/list`` pages read for one Connection.
MAX_TOOL_PAGES = 10
SIGN_IN_HINT = "Connect it in Settings → Connections."

_CLIENT_INFO = {"name": "kirocrew-app-connection-call", "version": "1"}
_CHUNK = 64 * 1024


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


# ---------------------------------------------------------------------------
# Endpoint, sign-in and governance: the seams a test replaces
# ---------------------------------------------------------------------------


def connection_endpoint(slug: str) -> str:
    """The registry ``mcp_url`` of *slug*. Raises when it is missing or not HTTPS."""
    from kiro_crew.connections.registry import get_provider  # noqa: PLC0415

    provider = get_provider(slug)
    url = str(provider.get("mcp_url") or "") if provider is not None else ""
    if not url.startswith("https://"):
        raise ConnectionCallError(
            409, "connection_unavailable", "This Connection has no MCP server Crew can call."
        )
    return url


def _sign_in_state(slug: str) -> str:
    """``"ok"``, ``"unavailable"`` (Crew does not hold this sign-in) or ``"sign_in"``. Blocking."""
    from kiro_crew.connections import crew_oauth  # noqa: PLC0415

    if crew_oauth.is_custom_key(slug) or not crew_oauth.custody_on(slug):
        return "unavailable"
    # ``None`` (the vault could not be read) is no known absence: the token read decides.
    return "sign_in" if crew_oauth.holds_grant(slug) is False else "ok"


async def _access_token(slug: str, refused: str | None) -> tuple[str, str | None, str]:
    """The access token to send, the id of its grant and its vault revision, from one pair.

    *refused* is the revision the vendor answered 401 for: it is renewed only while it
    is still the stored one, so a pair another call renewed since is sent as it is.
    """
    from kiro_crew.connections import crew_oauth  # noqa: PLC0415

    try:
        tokens, revision = await crew_oauth.usable_grant(slug, refused=refused)
        return tokens.access, tokens.grant, revision
    except crew_oauth.CrewOAuthError as exc:
        if exc.code == "client_not_configured":
            raise ConnectionCallError(
                409,
                "connection_unavailable",
                "The OAuth app for this Connection is not configured. "
                "Set it in Settings → Connections.",
            ) from None
        if exc.code == "needs_auth":
            # The grant the vendor or its token endpoint refused, as the proxy marks it,
            # so the app's page reads it as not connected and links to Connect.
            await _note_dead(slug, exc.revision if refused is None or exc.rejected else refused)
            raise ConnectionCallError(
                409, "connection_sign_in_required", f"Not connected. {SIGN_IN_HINT}"
            ) from None
        # The grant is neither absent nor refused, so signing in is not the fix.
        # An entry that never opens needs a new one, which only the person can make.
        then = (
            " If this keeps happening, disconnect it in Settings → Connections and connect again."
        )
        raise ConnectionCallError(
            502,
            "connection_unreachable",
            f"The sign-in could not be read or renewed ({exc.code}). Try again."
            + (then if exc.code == "grant_unreadable" else ""),
        ) from None


async def _note_dead(slug: str, revision: str | None) -> None:
    """Remember *slug*'s grant at *revision* as refused, and refresh its row."""
    from kiro_crew.dashboard.connect_card_raise import mark_dead_grant  # noqa: PLC0415

    await mark_dead_grant(slug, revision)


def governance_denial(app: str, slug: str, tool: str) -> str | None:
    """Why the governance ceiling and the app's profile refuse ``@<slug>/<tool>``; else None.

    The ceiling this process composed at boot, intersected with the profile bound to
    the app, if any, in the ``mcp`` scope, as ``mcp_gateway.app_call`` judges an
    app-originated tool call. Any evaluation error denies. Blocking.
    """
    try:
        from kiro_crew.platform.context import current_context  # noqa: PLC0415
        from kiro_crew.platform.governance import resolve  # noqa: PLC0415
        from kiro_crew.platform.governance_profiles import resolve_active_scope  # noqa: PLC0415

        ceiling = current_context().governance
        profile = resolve_active_scope("", app=app)
        if ceiling is None and profile is None:
            return None
        decision = resolve(ceiling, profile, "mcp", f"@{slug}/{tool}")
        return None if decision.permitted else f"blocked by governance policy: {decision.reason}"
    except Exception as exc:  # noqa: BLE001 - an evaluation error denies
        logger.warning("connection call governance evaluation failed; denying: %s", exc)
        return "governance evaluation failed"


@dataclass(frozen=True)
class Seams:
    """What one call reads from outside this module. Tests pass their own."""

    endpoint: Callable[[str], str] = connection_endpoint
    sign_in_state: Callable[[str], str] = _sign_in_state
    access_token: Callable[[str, str | None], Awaitable[tuple[str, str | None, str]]] = (
        _access_token
    )
    note_dead: Callable[[str, str | None], Awaitable[None]] = _note_dead
    governance_denial: Callable[[str, str, str], str | None] = governance_denial


DEFAULT_SEAMS = Seams()


# ---------------------------------------------------------------------------
# Input and redaction
# ---------------------------------------------------------------------------


def _depth_ok(value: Any, depth: int = 0) -> bool:
    if depth > MAX_INPUT_DEPTH:
        return False
    if isinstance(value, dict):
        return all(_depth_ok(v, depth + 1) for v in value.values())
    if isinstance(value, list):
        return all(_depth_ok(v, depth + 1) for v in value)
    return True


def _argument_bytes(arguments: Any) -> int:
    """The size of *arguments*, a JSON object within the bounds; else ConnectionCallError."""
    if not isinstance(arguments, dict):
        raise ConnectionCallError(400, "invalid_json", "The arguments must be a JSON object.")
    if not _depth_ok(arguments):
        raise ConnectionCallError(413, "body_too_large", "The arguments are nested too deep.")
    try:
        size = len(compact_json(arguments))
    except (TypeError, ValueError):
        raise ConnectionCallError(
            400, "invalid_json", "The arguments must be plain JSON."
        ) from None
    if size > MAX_REQUEST_BYTES:
        raise ConnectionCallError(413, "body_too_large", "The arguments are too large.")
    return size


def check_arguments(arguments: Any) -> dict[str, Any]:
    """*arguments* when they are a JSON object within the bounds; else ConnectionCallError."""
    _argument_bytes(arguments)
    checked: dict[str, Any] = arguments
    return checked


def parse_call_body(raw: bytes) -> tuple[str, dict[str, Any]]:
    """A request body as ``(tool, arguments)``. Raises ConnectionCallError."""
    if len(raw) > MAX_REQUEST_BYTES:
        raise ConnectionCallError(413, "body_too_large", "The request is too large.")
    try:
        payload = json.loads(raw) if raw else None
    except RecursionError:
        raise ConnectionCallError(
            413, "body_too_large", "The request is nested too deep."
        ) from None
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get("tool"), str):
        raise ConnectionCallError(
            400, "invalid_json", 'The request must be a JSON object with "tool" and "arguments".'
        )
    arguments = payload.get("arguments", {})
    return payload["tool"], check_arguments(arguments)


# ---------------------------------------------------------------------------
# The MCP session
# ---------------------------------------------------------------------------


class _Unauthorized(Exception):
    """The vendor answered 401: the session is retried once with a renewed token."""


def _bad_reply(what: str) -> ConnectionCallError:
    return ConnectionCallError(502, "connection_bad_reply", f"The Connection's reply {what}.")


def _finite(message: dict[str, Any], finite: bool) -> dict[str, Any]:
    if not finite:
        raise _bad_reply("holds a number JSON cannot carry")
    return message


def _sse_message(buffer: bytes, want_id: int) -> tuple[dict[str, Any] | None, bytes]:
    """The JSON-RPC message with *want_id* among the complete events in *buffer*, and the rest."""
    text_events = buffer.replace(b"\r\n", b"\n").split(b"\n\n")
    rest = text_events.pop()  # the last piece may be an unfinished event
    for raw in text_events:
        data = b"\n".join(
            line[5:].lstrip(b" ") for line in raw.split(b"\n") if line.startswith(b"data:")
        )
        if not data:
            continue
        try:
            message, finite = parse_reply(data)
        except RecursionError:
            raise _bad_reply("is nested too deep") from None
        except ValueError:
            continue  # a non-JSON event is not the answer
        if isinstance(message, dict) and message.get("id") == want_id:
            return _finite(message, finite), b""
    return None, rest


async def _read_reply(resp: aiohttp.ClientResponse, want_id: int) -> dict[str, Any]:
    """The JSON-RPC answer to request *want_id*, from a JSON or an event-stream body."""
    declared = resp.content_length
    if declared is not None and declared > MAX_RESPONSE_BYTES:
        raise _bad_reply("is too large")
    stream = "text/event-stream" in (resp.headers.get("Content-Type") or "").lower()
    raw = bytearray()
    pending = b""
    async for chunk in resp.content.iter_chunked(_CHUNK):
        raw += chunk
        if len(raw) > MAX_RESPONSE_BYTES:
            raise _bad_reply("is too large")
        if stream:
            # A stream may stay open after its answer, so it is read up to the answer.
            message, pending = _sse_message(pending + chunk, want_id)
            if message is not None:
                return message
    if stream:
        message, _ = _sse_message(pending + b"\n\n", want_id)
        if message is None:
            raise _bad_reply("held no answer")
        return message
    try:
        message, finite = parse_reply(bytes(raw))
    except RecursionError:
        raise _bad_reply("is nested too deep") from None
    except ValueError:
        raise _bad_reply("is not JSON-RPC") from None
    if not isinstance(message, dict) or message.get("id") != want_id:
        raise _bad_reply("is not JSON-RPC")
    return _finite(message, finite)


class _Session:
    """One MCP session against one endpoint with one token. Holds the token; ``repr`` does not."""

    def __init__(
        self, http: aiohttp.ClientSession, url: str, token: str, proxy: str | None
    ) -> None:
        self._http = http
        self._url = url
        self._token = token
        self._proxy = proxy
        self._headers: dict[str, str] = {}
        self._next_id = 0
        self.last_status: int | str = "-"

    def __repr__(self) -> str:
        return "<connection call session>"

    async def _send(self, method: str, params: dict[str, Any], *, notify: bool = False) -> Any:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self._next_id += 1
            body["id"] = self._next_id
        headers = {
            **self._headers,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {self._token}",
        }
        try:
            async with self._http.post(
                self._url,
                data=compact_json(body),
                headers=headers,
                allow_redirects=False,
                proxy=self._proxy,
            ) as resp:
                self.last_status = resp.status
                if resp.status == 401:
                    raise _Unauthorized
                if notify:
                    if not 200 <= resp.status < 300:
                        raise _http_error(resp.status)
                    return None
                if resp.status != 200:
                    raise _http_error(resp.status)
                if method == "initialize" and resp.headers.get("Mcp-Session-Id"):
                    self._headers["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]
                return await _read_reply(resp, body["id"])
        except aiohttp.ClientError as exc:
            # The type only: the message can carry the URL or a header.
            raise ConnectionCallError(
                502,
                "connection_unreachable",
                f"The Connection could not be reached ({type(exc).__name__}).",
            ) from None
        except ValueError as exc:
            # A header value with a newline is refused; the value is the credential.
            raise ConnectionCallError(
                502,
                "connection_unreachable",
                f"The Connection request could not be built ({type(exc).__name__}).",
            ) from None

    async def start(self) -> None:
        from kiro_crew.mcp_discovery import (  # noqa: PLC0415
            MCP_CLIENT_PROTOCOL_VERSION,
            downgrade_protocol_version,
            negotiated_protocol_version,
        )

        version = MCP_CLIENT_PROTOCOL_VERSION
        params = {"protocolVersion": version, "capabilities": {}, "clientInfo": _CLIENT_INFO}
        reply = await self._send("initialize", params)
        if fallback := downgrade_protocol_version(reply, version):
            version = fallback
            reply = await self._send("initialize", {**params, "protocolVersion": version})
        _result(reply, self._token)
        self._headers["MCP-Protocol-Version"] = negotiated_protocol_version(reply, version)
        await self._send("notifications/initialized", {}, notify=True)

    async def list_tools(self) -> tuple[dict[str, Any], bool]:
        """Every tool's ``inputSchema`` by name, and whether the list is whole.

        ``nextCursor`` is followed :data:`MAX_TOOL_PAGES` pages at most; a list still
        continuing past them is partial, so a tool missing from it is not known absent.
        """
        tools: dict[str, Any] = {}
        cursor: str | None = None
        for _ in range(MAX_TOOL_PAGES):
            reply = await self._send("tools/list", {"cursor": cursor} if cursor else {})
            result = _result(reply, self._token)
            listed = result.get("tools")
            if not isinstance(listed, list):
                raise _bad_reply("held no tool list")
            for tool in listed:
                if isinstance(tool, dict) and isinstance(tool.get("name"), str):
                    tools[tool["name"]] = tool.get("inputSchema")
            nxt = result.get("nextCursor")
            if not isinstance(nxt, str) or not nxt:
                return tools, True
            cursor = nxt
        return tools, False

    async def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        reply = await self._send("tools/call", {"name": tool, "arguments": arguments})
        result = _result(reply, self._token)
        return {k: result[k] for k in ("content", "structuredContent", "isError") if k in result}


def _http_error(status: int) -> ConnectionCallError:
    if status == 403:
        # The sign-in is valid; the account lacks access, so signing in again is no fix.
        return ConnectionCallError(
            403,
            "connection_permission_denied",
            "The provider refused this call for the signed-in account. "
            "Check that account's access to this tool.",
            upstream={"status": status, "type": "", "message": ""},
        )
    return ConnectionCallError(
        502,
        "connection_call_failed",
        f"The Connection answered HTTP {status}.",
        upstream={"status": status, "type": "", "message": ""},
    )


def _result(reply: Any, token: str) -> dict[str, Any]:
    """The ``result`` object of a JSON-RPC answer; a vendor error raises ``connection_call_failed``."""
    if not isinstance(reply, dict):
        raise _bad_reply("is not JSON-RPC")
    error = reply.get("error")
    if isinstance(error, dict):
        from kiro_crew.security.text_redaction import redact_and_truncate  # noqa: PLC0415

        message = redact_and_truncate(
            sent_removed_text(error.get("message"), (token,)), MAX_ERROR_MESSAGE
        )
        code = error.get("code")
        kind = (
            redact_and_truncate(sent_removed_text(str(code), (token,)), MAX_ERROR_MESSAGE)[:64]
            if code is not None
            else ""
        )
        raise ConnectionCallError(
            502,
            "connection_call_failed",
            message or "The Connection answered an error.",
            upstream={
                "status": 200,
                "type": kind,
                "message": message,
            },
        )
    result = reply.get("result")
    if not isinstance(result, dict):
        raise _bad_reply("held no result")
    return result


# ---------------------------------------------------------------------------
# The call
# ---------------------------------------------------------------------------


#: ``slug -> (read at, grant id, {tool name: inputSchema}, whole)``: when the list was
#: read, the grant it was read with, the tools, and whether the list was whole. A cached
#: list only spares a round trip: the approval and the governance check are read fresh
#: on every call.
_tools_cache: dict[str, tuple[float, str, dict[str, Any], bool]] = {}
_in_flight: dict[str, int] = {}


def audit_connection_call(
    app: str, slug: str, tool: str, caller: str, outcome: str, error: str = ""
) -> None:
    """One SEL row for a Connection call decision: who asked, the app, the tool, the outcome.

    The slug and tool can come from a caller's path or body, so a value that is not
    a valid name is recorded as ``<invalid>`` rather than written into the trail.
    """
    if not is_connection_slug(slug):
        slug = "<invalid>"
    if not is_tool_name(tool):
        tool = "<invalid>"
    try:
        from kiro_crew.sel import sel  # noqa: PLC0415

        sel().log_api_access(
            caller=f"app:{app}",
            operation="connection_call",
            outcome=outcome,
            source="apps",
            resources=(
                f"caller={caller} connection={slug} tool={tool} "
                f"grant=connectionCalls:{entry(slug, tool)}"
            ),
            error=error,
        )
    except Exception as exc:  # noqa: BLE001 - the audit never changes the outcome
        # Loud: a call with no row is a gap in the trail the operator must see.
        logger.error("connection call audit row was not written (%s)", type(exc).__name__)


async def _refuse_unapproved(app: str, slug: str, tool: str) -> ConnectionCallError:
    if not await asyncio.to_thread(kiro_app_enabled, app):
        return ConnectionCallError(403, "app_disabled", "This app is not enabled.")
    declared = await asyncio.to_thread(declared_connection_calls, app)
    if entry(slug, tool) in declared:
        return ConnectionCallError(
            403,
            "connection_call_not_approved",
            f"The owner has not approved {tool!r} on {slug!r} for this app.",
        )
    return ConnectionCallError(
        404, "unknown_connection_call", "This app declares no such Connection tool."
    )


async def _session_call(
    url: str,
    token: str,
    grant: str,
    slug: str,
    tool: str,
    arguments: dict[str, Any],
    proxy: str | None,
) -> tuple[dict[str, Any], int | str]:
    from kiro_crew.validation import ValidationError, validate_mcp_tool_arguments  # noqa: PLC0415

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None)) as http:
        session = _Session(http, url, token, proxy)
        await session.start()
        cached = _tools_cache.get(slug)
        # A list read with another grant (another account) is never reused.
        if (
            cached is not None
            and cached[1] == grant
            and time.monotonic() - cached[0] < TOOLS_CACHE_S
        ):
            tools, whole = cached[2], cached[3]
        else:
            tools, whole = await session.list_tools()
            _tools_cache[slug] = (time.monotonic(), grant, tools, whole)
        if tool not in tools:
            if not whole:
                raise ConnectionCallError(
                    502,
                    "connection_tool_list_truncated",
                    f"The Connection lists more than {MAX_TOOL_PAGES} pages of tools, "
                    "and this tool was not on the pages read.",
                )
            raise ConnectionCallError(
                404, "connection_tool_missing", "The Connection's server offers no such tool."
            )
        try:
            # Off the loop: a schema ``pattern`` is matched in a bounded subprocess.
            await asyncio.to_thread(validate_mcp_tool_arguments, arguments, tools[tool])
        except ValidationError as exc:
            raise ConnectionCallError(
                400, "connection_invalid_arguments", f"The arguments do not fit the tool: {exc}"
            ) from None
        # shortcut: one MCP session per call, never closed with DELETE; keep one warm
        # per sign-in if the per-call handshake proves too slow (RFC open question 3).
        return await session.call(tool, arguments), session.last_status


async def _token_for_approved(
    app: str, slug: str, tool: str, seams: Seams, sent: list[str], refused: str | None
) -> tuple[str, str, str]:
    """A token to send, read with its grant id, and refused unless approved for that grant.

    The owner's approval of ``<slug>/<tool>`` names the grant it was given for
    (``connection_call_grants.connection_call_bindings``). The token and the id come
    from one stored pair (``crew_oauth.usable_grant``), so a sign-in replaced or
    ended at any moment before this read either hands back the old grant, whose
    approval still matches, or the new one, which no approval names yet.
    """
    token, grant, revision = await seams.access_token(slug, refused)
    sent.append(token)
    name = entry(slug, tool)
    approved = await asyncio.to_thread(app_connection_calls, app)
    bound = await asyncio.to_thread(connection_call_bindings, app)
    if not grant or name not in approved or bound.get(name) != grant:
        raise _Refused(
            ConnectionCallError(
                409,
                "connection_grant_changed",
                "The sign-in for this Connection changed; approve the tool again on the "
                "app's page.",
            ),
            "grant changed",
        )
    return token, grant, revision


async def _run(
    app: str, slug: str, tool: str, arguments: dict[str, Any], seams: Seams, sent: list[str]
) -> tuple[dict[str, Any], int | str]:
    """The MCP session, renewed once on a 401. Every token it uses is appended to *sent*."""
    url = seams.endpoint(slug)
    # Once per call and off the loop: reading the OS proxy settings can resolve names.
    try:
        proxy = await asyncio.to_thread(resolve_proxy, url)
    except ProxyUnavailable:
        # A transport failure like any other; the proxy's own address stays out of it.
        raise ConnectionCallError(
            502,
            "connection_unreachable",
            "The Connection could not be reached through the configured proxy.",
        ) from None
    token, grant, revision = await _token_for_approved(app, slug, tool, seams, sent, None)
    try:
        return await _session_call(url, token, grant, slug, tool, arguments, proxy)
    except _Unauthorized:
        _tools_cache.pop(slug, None)
    token, grant, renewed = await _token_for_approved(app, slug, tool, seams, sent, revision)
    try:
        return await _session_call(url, token, grant, slug, tool, arguments, proxy)
    except _Unauthorized:
        await seams.note_dead(slug, renewed)
        raise ConnectionCallError(
            409,
            "connection_sign_in_required",
            f"The provider refused the renewed sign-in. {SIGN_IN_HINT}",
        ) from None


class _Refused(Exception):
    """A refusal before the session: audited as ``denied`` with *reason*, raised as *error*."""

    def __init__(self, error: ConnectionCallError, reason: str) -> None:
        super().__init__(reason)
        self.error = error
        self.reason = reason


async def call_connection_tool(
    app: str,
    slug: str,
    tool: str,
    arguments: Any,
    *,
    caller: str,
    seams: Seams | None = None,
) -> dict[str, Any]:
    """Call *tool* on Connection *slug* for *app*; the tool's ``CallToolResult``.

    *caller* names who asked (``backend``, ``owner`` or ``hook``) for the audit row.
    Raises :class:`ConnectionCallError`; nothing reaches the vendor unless every check
    before the session passed. A tool's own ``isError: true`` is a result, not an error.

    This is the single exit of every call: each way out writes exactly one audit row
    here, and every token the call sent is removed from the answer and the error.
    """
    sent: list[str] = []
    failure: ConnectionCallError | None = None
    try:
        result = await _call(app, slug, tool, arguments, seams or DEFAULT_SEAMS, sent)
    except _Refused as refused:
        audit_connection_call(app, slug, tool, caller, "denied", refused.reason)
        failure = _redacted_error(refused.error, sent)
    except ConnectionCallError as exc:
        # A timeout after the request went out may have run the tool at the vendor.
        detail = f"{exc.code} (outcome unknown)" if exc.status == 504 else exc.code
        audit_connection_call(app, slug, tool, caller, "error", detail)
        failure = _redacted_error(exc, sent)
    except asyncio.CancelledError:
        audit_connection_call(app, slug, tool, caller, "cancelled", "outcome unknown")
        sent.clear()
        raise
    except Exception as exc:
        # The type only, in the row and in the error: an unexpected error's message is
        # neither ours to record nor safe to hand the app, which gets a coded error.
        audit_connection_call(app, slug, tool, caller, "error", type(exc).__name__)
        failure = ConnectionCallError(
            500,
            "connection_call_internal_error",
            f"The Connection call failed inside Kiro Crew ({type(exc).__name__}).",
        )
    if failure is not None:
        # Raised here, outside the handlers, so the original error (whose frames hold
        # the token) is not attached as its context.
        sent.clear()
        raise failure
    sent.clear()
    audit_connection_call(app, slug, tool, caller, "success")
    return result


def _redacted_error(exc: ConnectionCallError, sent: list[str]) -> ConnectionCallError:
    return ConnectionCallError(
        exc.status,
        exc.code,
        remove_sent(exc.message, sent),
        upstream=remove_sent(exc.upstream, sent),
    )


async def _call(
    app: str,
    slug: str,
    tool: str,
    arguments: Any,
    seams: Seams,
    sent: list[str],
) -> dict[str, Any]:
    """The checks and the session. Writes no audit row: :func:`call_connection_tool` does."""
    approved = await asyncio.to_thread(app_connection_calls, app)
    if not (is_connection_slug(slug) and is_tool_name(tool)) or entry(slug, tool) not in approved:
        raise _Refused(await _refuse_unapproved(app, slug, tool), "not approved")
    size_in = _argument_bytes(arguments)
    if _in_flight.get(app, 0) >= MAX_IN_FLIGHT:
        raise _Refused(
            ConnectionCallError(
                429, "too_many_calls", "Too many Connection calls are running for this app."
            ),
            "too many calls",
        )
    _in_flight[app] = _in_flight.get(app, 0) + 1
    started = time.monotonic()
    status: int | str = "-"
    size_out = 0
    try:
        state = await asyncio.to_thread(seams.sign_in_state, slug)
        if state == "unavailable":
            raise ConnectionCallError(
                409,
                "connection_unavailable",
                "Crew does not hold the sign-in for this Connection.",
            )
        if state != "ok":
            raise ConnectionCallError(
                409, "connection_sign_in_required", f"Not connected. {SIGN_IN_HINT}"
            )
        denial = await asyncio.to_thread(seams.governance_denial, app, slug, tool)
        if denial:
            raise ConnectionCallError(403, "connection_governance_denied", denial)
        try:
            result, status = await asyncio.wait_for(
                _run(app, slug, tool, arguments, seams, sent), timeout=TIMEOUT_S
            )
        except asyncio.TimeoutError:
            raise ConnectionCallError(
                504, "connection_unreachable", "The Connection did not answer in time."
            ) from None
        # Before success is recorded: an answer that cannot be handed on is a bad reply.
        try:
            result = remove_sent(result, sent)
            size_out = answer_size(result)
        except (ValueError, RecursionError):
            raise _bad_reply("cannot be written as JSON") from None
    finally:
        left = _in_flight.get(app, 1) - 1
        if left > 0:
            _in_flight[app] = left
        else:
            _in_flight.pop(app, None)
        logger.info(
            "connection call: app=%s connection=%s tool=%s status=%s ms=%d in=%d out=%d",
            app,
            slug,
            tool,
            status,
            int((time.monotonic() - started) * 1000),
            size_in,
            size_out,
        )
    return result


__all__ = [
    "DEFAULT_SEAMS",
    "MAX_INPUT_DEPTH",
    "MAX_IN_FLIGHT",
    "MAX_REQUEST_BYTES",
    "MAX_RESPONSE_BYTES",
    "SIGN_IN_HINT",
    "TIMEOUT_S",
    "ConnectionCallError",
    "Seams",
    "audit_connection_call",
    "call_connection_tool",
    "check_arguments",
    "connection_endpoint",
    "governance_denial",
    "parse_call_body",
]
