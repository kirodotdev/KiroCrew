"""MCP Apps for the MCP servers the KAS engine connects itself.

Kiro Crew renders an MCP App (SEP-1865) on two paths. A server Crew injects into a
session as a gateway stub keeps the gateway path: gatewayd fetches the ``ui://``
resource, writes a spool record and puts a marker in the result text
(:mod:`kiro_crew.mcp_gateway.backend_mcp_apps`). A server KAS starts and connects
itself (one the agent's own config, a Power or a sub-agent declares) has no gateway
in its connection, so KAS does the MCP half and this module is Crew's side of it:

* :func:`with_mcp_apps` declares ``_meta.kiro.mcpApps`` at ``initialize``. KAS then
  declares the ``io.modelcontextprotocol/ui`` extension to its servers and names an
  app on a finished tool call as ``_meta.kiro.mcpApp``.
* :func:`parse_mcp_app` reads that record off the terminal ``tool_call_update``.
* :func:`owns_render` decides which path renders one tool call.
* :func:`fetch_ui_resource` reads the view's HTML through ``_kiro/mcp/getResource``.
* :func:`call_tool` sends a view's ``tools/call`` through ``_kiro/mcp/callTool``,
  and cancels it with ``_kiro/mcp/cancelCallTool`` when the caller gives up.

KAS runs no permission rule, prompt or tool hook for a view's call; its own gates
(``app`` visibility, the card's own server, an unchanged server identity, a cap of
16 calls in flight) answer it, and a refusal is ``-32602`` naming the gate in
``data.gate``.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The client capability, under ``clientCapabilities._meta.kiro``.
MCP_APPS_CAPABILITY = "mcpApps"
#: The view MIME type Crew renders: the MCP Apps HTML profile.
MCP_APPS_MIME_TYPES = ("text/html;profile=mcp-app",)

METHOD_KAS_MCP_GET_RESOURCE = "_kiro/mcp/getResource"
METHOD_KAS_MCP_CALL_TOOL = "_kiro/mcp/callTool"
METHOD_KAS_MCP_CANCEL_CALL_TOOL = "_kiro/mcp/cancelCallTool"

#: Waits before each retry of a failed ``_kiro/mcp/getResource``: five retries
#: after the first attempt, 500 ms doubling to 8 s, 15.5 s in all.
FETCH_RETRY_DELAYS_SECS = (0.5, 1.0, 2.0, 4.0, 8.0)
#: Bound on one ``_kiro/mcp/getResource`` attempt, the gateway's own fetch deadline.
FETCH_ATTEMPT_TIMEOUT_SECS = 10.0
#: Bound on the whole fetch, retries included. The fetch runs before the tool
#: result is shown, as the gateway's does, so a server that keeps failing costs the
#: turn this long and no more.
FETCH_DEADLINE_SECS = 20.0

#: Bound on the ``_kiro/mcp/cancelCallTool`` sent for an abandoned call.
CANCEL_TIMEOUT_SECS = 5.0

_UI_SCHEME = "ui://"
_NAME_MAX = 256
_URI_MAX = 2048


def with_mcp_apps(capabilities: dict[str, Any]) -> dict[str, Any]:
    """A copy of *capabilities* that also declares ``_meta.kiro.mcpApps``.

    A copy, never the argument: the harness hands out a module constant, and
    mutating it would turn the declaration on for every later spawn.
    """
    caps = copy.deepcopy(capabilities)
    caps.setdefault("_meta", {}).setdefault("kiro", {})[MCP_APPS_CAPABILITY] = {
        "mimeTypes": list(MCP_APPS_MIME_TYPES)
    }
    return caps


@dataclass(frozen=True)
class KasMcpApp:
    """One ``_meta.kiro.mcpApp`` record: the app a finished KAS tool call names."""

    server_name: str
    tool_name: str
    resource_uri: str
    #: The server's ``CallToolResult``, or ``None`` when KAS left it out
    #: (``resultOmitted``) to keep the update under its size limit.
    result: dict[str, Any] | None


def _bounded_name(value: Any) -> str:
    return value if isinstance(value, str) and 0 < len(value) <= _NAME_MAX else ""


def parse_mcp_app(update: dict[str, Any]) -> dict[str, Any] | None:
    """The ``_meta.kiro.mcpApp`` object of a ``tool_call_update``, or ``None``.

    Only the shape is checked here, so the event carries what KAS sent; the
    render path reads it with :func:`app_from_meta`. KAS builds the record from
    its own config, so a server cannot name another server or tool in it.
    """
    meta = update.get("_meta")
    kiro = meta.get("kiro") if isinstance(meta, dict) else None
    app = kiro.get("mcpApp") if isinstance(kiro, dict) else None
    return app if isinstance(app, dict) else None


def app_from_meta(meta: Any) -> KasMcpApp | None:
    """Read an ``mcpApp`` record, or ``None`` when it cannot name a renderable view."""
    if not isinstance(meta, dict):
        return None
    server = _bounded_name(meta.get("serverName"))
    tool = _bounded_name(meta.get("toolName"))
    uri = meta.get("resourceUri")
    if not server or not tool or not isinstance(uri, str):
        return None
    if not uri.startswith(_UI_SCHEME) or len(uri) > _URI_MAX:
        return None
    result = meta.get("result")
    return KasMcpApp(server, tool, uri, result if isinstance(result, dict) else None)


def owns_render(app: KasMcpApp, *, gateway_marker: bool, gateway_stubs: frozenset[str]) -> bool:
    """Whether the KAS path renders this tool call's app.

    A gateway marker in the result text means gatewayd already produced the
    render, so the gateway path owns it and the KAS record is not rendered too.
    A server the session reaches through a gateway stub is the gateway's: with no
    marker its gateway fetch failed, and the gateway path shows the text, as it
    always has. A failed tool call renders no app on either path.
    """
    if gateway_marker or app.server_name in gateway_stubs:
        return False
    return not (app.result is not None and app.result.get("isError") is True)


@dataclass(frozen=True)
class AppChannel:
    """One KAS session an MCP App view reaches its server through."""

    runtime: Any
    session_id: str

    async def send(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        """One request, its answer awaited off the session queue and bounded."""
        answer: dict[str, Any] = await self.runtime._send_and_await(method, params, timeout=timeout)
        return answer

    async def send_for_answer(
        self, method: str, params: dict[str, Any]
    ) -> "asyncio.Future[dict[str, Any]]":
        """One request, with the future of its answer for the caller to bound."""
        future: asyncio.Future[dict[str, Any]] = await self.runtime.send_request_for_answer(
            method, params
        )
        return future

    def gateway_stub_names(self) -> frozenset[str]:
        """The servers this session reaches through gateway stubs (:func:`gateway_stub_names`)."""
        reports = getattr(self.runtime, "_session_mcp_reports", None) or {}
        report = reports.get(self.session_id)
        names = getattr(report, "gateway_stub_names", None)
        return names if isinstance(names, frozenset) else frozenset()


def gateway_stub_names(servers: Any) -> frozenset[str]:
    """The names in a session's ``mcpServers`` wire array whose entry is a gateway stub.

    The engine starts every entry of that array itself, the agent's own servers
    included; a stub is the one whose process is Crew's broker stub, recognized by
    the ``--target-command`` it hands gatewayd. An entry that cannot be read is
    not a stub.
    """
    from kiro_crew.mcp_gateway.rewriter_launch import _wrapped_target

    names: set[str] = set()
    for entry in servers if isinstance(servers, list) else ():
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            continue
        try:
            wrapped = _wrapped_target(entry) is not None
        except (TypeError, ValueError):
            wrapped = False
        if wrapped:
            names.add(entry["name"])
    return frozenset(names)


def app_channel(runtime: Any, session_id: str) -> AppChannel | None:
    """The channel to *session_id* on *runtime*, or None when its spawn declared no MCP Apps."""
    if getattr(runtime, "_mcp_apps_declared", False) is not True or getattr(runtime, "_dead", True):
        return None
    if not session_id:
        return None
    return AppChannel(runtime, session_id)


def rpc_error_of(exc: BaseException) -> dict[str, Any] | None:
    """The JSON-RPC ``error`` object an engine answered a request with, or None."""
    frame = getattr(exc, "rpc_error", None)
    error = frame.get("error") if isinstance(frame, dict) else None
    if not isinstance(error, dict) and isinstance(frame, dict) and "code" in frame:
        error = frame
    if not isinstance(error, dict) or not isinstance(error.get("code"), int):
        return None
    out: dict[str, Any] = {"code": error["code"], "message": str(error.get("message") or "")}
    if isinstance(error.get("data"), dict):
        out["data"] = error["data"]
    return out


class FetchFailed(Exception):
    """The view's HTML could not be read, after every retry the deadline allowed."""


async def fetch_ui_resource(
    send: Callable[[str, dict[str, Any], float], Awaitable[dict[str, Any]]],
    *,
    session_id: str,
    server_name: str,
    uri: str,
    app_tool_call_id: str,
    parse: Callable[[list[Any]], Any],
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Any:
    """Read the view through ``_kiro/mcp/getResource`` and return ``parse(contents)``.

    *send* writes one request and returns its result, bounded by the timeout it
    is given. ``appToolCallId`` makes KAS read the resource from the server that
    answered that tool call, the one the view's calls will reach.

    A failed request is retried on :data:`FETCH_RETRY_DELAYS_SECS` while the
    whole fetch fits :data:`FETCH_DEADLINE_SECS`. A resource that arrives but
    does not parse (a wrong MIME type, bad base64) is not retried: the server
    answered, and asking again gets the same answer. Raises :class:`FetchFailed`.
    """
    params = {
        "sessionId": session_id,
        "serverName": server_name,
        "uri": uri,
        "appToolCallId": app_tool_call_id,
    }
    started = clock()
    delays = iter(FETCH_RETRY_DELAYS_SECS)
    while True:
        remaining = FETCH_DEADLINE_SECS - (clock() - started)
        try:
            answer = await send(
                METHOD_KAS_MCP_GET_RESOURCE,
                params,
                min(FETCH_ATTEMPT_TIMEOUT_SECS, max(remaining, 0.1)),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- retried, then reported
            error: Exception = exc
        else:
            contents = answer.get("contents") if isinstance(answer, dict) else None
            if not isinstance(contents, list) or not contents:
                error = FetchFailed("getResource returned no contents")
            else:
                try:
                    return parse(contents)
                except Exception as exc:  # noqa: BLE001 -- the server answered
                    raise FetchFailed(f"view resource refused: {exc}") from exc
        delay = next(delays, None)
        if delay is None or clock() - started + delay >= FETCH_DEADLINE_SECS:
            raise FetchFailed(f"view resource unreadable: {error}") from error
        logger.info("mcp-apps: retrying getResource for %s in %.1fs: %s", uri, delay, error)
        await sleep(delay)


async def call_tool(
    send_for_answer: Callable[[str, dict[str, Any]], Awaitable["asyncio.Future[dict[str, Any]]"]],
    send: Callable[[str, dict[str, Any], float], Awaitable[dict[str, Any]]],
    *,
    session_id: str,
    server_name: str,
    tool_name: str,
    arguments: dict[str, Any],
    app_tool_call_id: str,
    timeout: float,
) -> dict[str, Any]:
    """Send one view's ``tools/call`` as ``_kiro/mcp/callTool`` and return its result.

    KAS sets no deadline on a view's call, and a call it waits on holds one of
    the session's 16 places, so a call Crew stops waiting for (the *timeout*
    passed, or the caller was cancelled) is cancelled on the engine with
    ``_kiro/mcp/cancelCallTool`` under its own ``callId`` before this returns.
    The answer's error propagates as raised by *send_for_answer*'s future.
    """
    call_id = uuid.uuid4().hex
    params = {
        "sessionId": session_id,
        "serverName": server_name,
        "toolName": tool_name,
        "arguments": arguments,
        "appToolCallId": app_tool_call_id,
        "callId": call_id,
    }
    future = await send_for_answer(METHOD_KAS_MCP_CALL_TOOL, params)
    try:
        return await asyncio.wait_for(asyncio.shield(future), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        if not future.done():
            # The engine answers a cancelled call with -32800, which nobody reads now.
            future.add_done_callback(_consume)
            try:
                await send(
                    METHOD_KAS_MCP_CANCEL_CALL_TOOL,
                    {"sessionId": session_id, "callId": call_id},
                    CANCEL_TIMEOUT_SECS,
                )
            except Exception:  # noqa: BLE001 -- the call is abandoned either way
                logger.info("mcp-apps: cancelCallTool for %s failed", call_id, exc_info=True)
        raise


def _consume(future: "asyncio.Future[Any]") -> None:
    """Read an abandoned call's outcome, so asyncio does not report it as unretrieved."""
    if not future.cancelled():
        future.exception()
