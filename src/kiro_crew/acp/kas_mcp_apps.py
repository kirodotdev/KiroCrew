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
* :meth:`AppChannel.ask_route` takes the ``_kiro/mcp/elicitation`` a view's call
  raises off the session queue, which no turn may be reading, and hands it to the
  card's route; :class:`AppAsk` answers it, and :class:`AskHold` stops the bound
  of the card's calls from running while a person is asked or signs in.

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

from kiro_crew.acp.elicitation import (
    ELICITATION_ACCEPT,
    ELICITATION_ACTIONS,
    ELICITATION_CANCEL,
    ELICITATION_DECLINE,
    ElicitationParseError,
    ElicitationRequest,
    elicitation_reply,
    parse_elicitation_request,
    validate_form_content,
)
from kiro_crew.acp.types import (
    EVENT_ELICITATION_REQUEST,
    METHOD_KAS_MCP_ELICITATION,
    AcpEvent,
    JsonRpcMessage,
)
from kiro_crew.edition_locks import runtime_fabric_on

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

#: How long after a view call's start (or its last closed ask) a sign-in its
#: server starts still extends the call's bound: a 401 can come up to one bound
#: (40 s) in, the engine then waits at most five minutes for the sign-in, and a
#: margin.
SIGN_IN_WAIT_CAP_SECS = 360.0
#: How often a waiting view call checks whether its server's sign-in is open.
SIGN_IN_POLL_SECS = 1.0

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


def is_error_result(result: Any) -> bool:
    """Whether a server's own answer to a tool call says that it failed. The engine reports the
    call itself as completed then."""
    return isinstance(result, dict) and result.get("isError") is True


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
    return not is_error_result(app.result)


#: What a card's elicitation is handed to: called on the reader loop, so it must
#: not block, and must see the request answered.
AskRoute = Callable[[JsonRpcMessage], None]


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
        if method == METHOD_KAS_MCP_CALL_TOOL and runtime_fabric_on():
            # A sign-in this call meets is shown in this chat (``turn_holder``).
            from kiro_crew.acp import kas_mcp_open_calls_fabric

            kas_mcp_open_calls_fabric.note_view_call(
                self.runtime, self.session_id, params["serverName"], future
            )
        return future

    def ask_route(self, app_tool_call_id: str, make: Callable[[], AskRoute]) -> AskRoute:
        """The route of the elicitations naming *app_tool_call_id*, made by *make* if none.

        KAS names a view's call's elicitation by the card's tool call id, and asks
        only while one call is in flight on the server's connection (otherwise it
        cancels the ask itself). The reader loop hands a matching request to the
        route instead of queueing it (:func:`take_app_ask`), so the ask is
        answered whether or not a turn reads the session. Every call of one card
        shares its route, because the ask does not say which call raised it.
        """
        routes: dict[tuple[str, str], AskRoute] = self.runtime._mcp_app_ask_routes
        key = (self.session_id, app_tool_call_id)
        route = routes.get(key)
        if route is None:
            route = routes[key] = make()
        return route

    def drop_ask_route(self, app_tool_call_id: str, route: AskRoute) -> None:
        """Stop handing asks to *route*, once the card's last call ended."""
        routes: dict[tuple[str, str], AskRoute] = self.runtime._mcp_app_ask_routes
        key = (self.session_id, app_tool_call_id)
        if routes.get(key) is route:
            del routes[key]

    def signing_in(self, server_name: str) -> bool:
        """Whether a mid-session sign-in of *server_name* is open on this session."""
        # Here, not at module scope: ``_dispatch`` imports this module first.
        from kiro_crew.acp import kas_mcp_lazy_sign_in

        return kas_mcp_lazy_sign_in.flow_open(self.runtime, self.session_id, server_name)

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


def take_app_ask(runtime: Any, session_id: str, msg: JsonRpcMessage) -> bool:
    """Hand *msg* to the view call that raised it; True when it was taken.

    The reader loop offers each request on a registered session's queue here
    first. Only a KAS ``_kiro/mcp/elicitation`` whose ``toolCallId`` an open
    :meth:`AppChannel.ask_route` names is taken. A route that raises leaves the
    request to the queue, which is where it went before.
    """
    if msg.id is None or msg.method != METHOD_KAS_MCP_ELICITATION:
        return False
    params = msg.params if isinstance(msg.params, dict) else {}
    tool_call_id = params.get("toolCallId")
    if not isinstance(tool_call_id, str) or not tool_call_id:
        return False
    route = getattr(runtime, "_mcp_app_ask_routes", {}).get((session_id, tool_call_id))
    if route is None:
        return False
    try:
        route(msg)
    except Exception:  # noqa: BLE001 -- a display hook never breaks the reader
        logger.warning("mcp-apps: a view call's ask was not taken; it is queued", exc_info=True)
        return False
    return True


def forget_app_asks(runtime: Any, session_id: str) -> None:
    """Drop the ask routes of a session that left its runtime."""
    routes = getattr(runtime, "_mcp_app_ask_routes", None)
    if isinstance(routes, dict):
        for key in [key for key in routes if key[0] == session_id]:
            del routes[key]


class AppAsk:
    """A view call's elicitation, answered once on its engine connection.

    The dashboard's elicitation card answers through :meth:`answer_elicitation`,
    as it answers a turn's ask through the session handle. The ask is not the
    handle's: a turn boundary cancels the handle's open asks, and a view's call
    is not part of any turn.
    """

    def __init__(self, runtime: Any, request: ElicitationRequest) -> None:
        self._runtime = runtime
        self.request = request
        self._answered = False

    @property
    def answered(self) -> bool:
        """Whether an answer was sent."""
        return self._answered

    def event(self) -> AcpEvent:
        """The ask as the event a turn yields for one (``_handle_elicitation_request``)."""
        request = self.request
        return AcpEvent(
            kind=EVENT_ELICITATION_REQUEST,
            request_id=request.request_id,
            tool_call_id=request.tool_call_id,
            title=request.message,
            elicitation=request.as_dict(),
        )

    async def answer_elicitation(
        self,
        request_id: str | int,
        action: str,
        content: dict[str, Any] | None = None,
        *,
        person: bool = True,
    ) -> bool:
        """Send *action* for this ask; False when it was already answered.

        An accepted form's *content* is checked against the requested fields
        first and raises ``ElicitationContentError`` without sending, as the
        handle's answer does.
        """
        if action not in ELICITATION_ACTIONS:
            raise ValueError(f"unknown elicitation action {action!r}")
        if self._answered or request_id != self.request.request_id:
            return False
        request = self.request
        if action == ELICITATION_ACCEPT and request.is_form:
            payload = elicitation_reply(
                request.method, action, validate_form_content(request, content)
            )
        else:
            payload = elicitation_reply(request.method, action, person=person)
        self._answered = True
        await self._runtime.send_response(self.request.request_id, payload)
        return True


async def cancel_unopened_ask(runtime: Any, msg: JsonRpcMessage) -> None:
    """Answer ``cancel`` to an ask whose call ended before any card took it."""
    if msg.id is not None:
        await runtime.send_response(
            msg.id, elicitation_reply(msg.method, ELICITATION_CANCEL, person=False)
        )


async def open_app_ask(runtime: Any, msg: JsonRpcMessage) -> AppAsk | None:
    """The ask *msg* puts, or None once a request no card can draw was declined.

    ``decline``, not a JSON-RPC error, for the reason the session handle gives
    (:func:`~kiro_crew.acp.session_handle_elicitation._handle_elicitation_request`):
    the server should hear that the person was not asked.
    """
    try:
        return AppAsk(runtime, parse_elicitation_request(msg))
    except ElicitationParseError as exc:
        logger.warning("mcp-apps: declining a view call's ask this client cannot render (%s)", exc)
    if msg.id is not None:
        await runtime.send_response(
            msg.id, elicitation_reply(msg.method, ELICITATION_DECLINE, person=False)
        )
    return None


class AskHold:
    """The asks open on one card's view calls, which pause the bound of each.

    The bound is on the engine's silence, not on a person: while an ask is open it
    does not run, and it starts again in full once the last one closes. Each ask
    is bounded by the dashboard's own approval window. *signing_in* answers
    whether the server's sign-in is open (KAS retries the call once it ends):
    while it is, the bound starts again from each check, so the retried call has
    a full bound after the sign-in ends. Only a sign-in seen open within
    :data:`SIGN_IN_WAIT_CAP_SECS` of the call's start or the last closed ask
    extends it.
    """

    def __init__(self, signing_in: Callable[[], bool] = lambda: False) -> None:
        self._open = 0
        #: Counts every :meth:`begin` and :meth:`end`, so a waiter can tell a
        #: change it has not seen from one it has.
        self.generation = 0
        self._waiters: list[asyncio.Future[None]] = []
        self.signing_in = signing_in

    @property
    def is_open(self) -> bool:
        """Whether a person is being asked."""
        return self._open > 0

    def begin(self) -> None:
        """One more ask is open."""
        self._open += 1
        self._notify()

    def end(self) -> None:
        """One ask closed."""
        self._open = max(0, self._open - 1)
        self._notify()

    def changed(self) -> "asyncio.Future[None]":
        """A future set by the next :meth:`begin` or :meth:`end`; :meth:`forget` it after."""
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiters.append(future)
        return future

    def forget(self, future: "asyncio.Future[None]") -> None:
        """Stop tracking a future :meth:`changed` returned."""
        if future in self._waiters:
            self._waiters.remove(future)
        future.cancel()

    def _notify(self) -> None:
        self.generation += 1
        waiters, self._waiters = self._waiters, []
        for future in waiters:
            if not future.done():
                future.set_result(None)


async def _await_answer(
    future: "asyncio.Future[dict[str, Any]]",
    timeout: float,
    hold: AskHold,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """*future*'s result, bounded by *timeout* of time no ask was open.

    Raises ``asyncio.TimeoutError`` when the bound runs out. *future* itself is
    never cancelled here. *clock* reads the time (the loop's by default).
    """
    clock = clock or asyncio.get_running_loop().time
    start = clock()
    deadline = start + timeout
    while not future.done():
        now = clock()
        if now < start + SIGN_IN_WAIT_CAP_SECS and hold.signing_in():
            # A person is signing in: the retried call gets a full bound after it.
            deadline = max(deadline, now + timeout)
        wait: float | None = None
        if not hold.is_open:
            wait = deadline - now
            if wait <= 0:
                raise asyncio.TimeoutError
            # A sign-in can start and end inside one bound: look again soon.
            wait = min(wait, SIGN_IN_POLL_SECS)
        seen = hold.generation
        watch = hold.changed()
        waiters: set[asyncio.Future[Any]] = {future, watch}
        try:
            await asyncio.wait(waiters, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
        finally:
            hold.forget(watch)
        if hold.generation != seen and not hold.is_open:
            # An ask closed: the engine has the full bound again, and a sign-in
            # it starts now has its whole cap.
            start = clock()
            deadline = start + timeout
    return future.result()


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
        # %r: the URI and the error text come from the server and may carry a newline.
        logger.info("mcp-apps: retrying getResource for %r in %.1fs: %r", uri, delay, error)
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
    hold: AskHold | None = None,
) -> dict[str, Any]:
    """Send one view's ``tools/call`` as ``_kiro/mcp/callTool`` and return its result.

    KAS sets no deadline on a view's call, and a call it waits on holds one of
    the session's 16 places, so a call Crew stops waiting for (the *timeout*
    passed, or the caller was cancelled) is cancelled on the engine with
    ``_kiro/mcp/cancelCallTool`` under its own ``callId`` before this returns.
    The *timeout* does not run while *hold* has an ask open (:class:`AskHold`).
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
        return await _await_answer(future, timeout, hold or AskHold())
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
