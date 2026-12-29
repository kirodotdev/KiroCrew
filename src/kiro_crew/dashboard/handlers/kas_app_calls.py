"""``POST /api/mcp-apps/call`` for an app the KAS engine produced (``origin: "kas"``).

A gateway record's call is relayed to gatewayd, which authorizes it
(:mod:`kiro_crew.mcp_gateway.app_call`). A KAS record's server is connected by
the engine, not the gateway, so the dashboard authorizes the call itself and
sends it to the engine as ``_kiro/mcp/callTool``:

1. **Capability** -- the callback secret is compared, constant-time, with the
   record's own, as ``/api/mcp-apps/message`` does (the session binding was
   checked by the caller, ``_gate_app_capability_request``).
2. **Governance** -- Crew's ceiling and the producing agent's profile on the
   canonical ``@server/tool``, by the gateway's own ``_governance_denial``, with no
   prompt. The ceiling is the one this process composed at boot (a
   companion-bundled one included), which gatewayd cannot see. Without it a view could call a tool the ceiling denies, since KAS
   applies no permission rule to a view's call.
3. **The session** -- the record's engine session must be the one its chat runs
   now. When it is not (the agent is not running, or it restarted under a new
   session), the call is refused with a message the app can show; the session is
   not resumed for it.
4. **The engine's gates** -- ``app`` visibility, the card's own server, an
   unchanged server identity and 16 calls in flight. A refusal (-32602 with
   ``data.gate``) goes back to the app as the JSON-RPC error it is.

A call the dashboard stops waiting for is cancelled on the engine
(``kas_mcp_apps.call_tool``). Every decision leaves an SEL record.

An MCP elicitation the server raises during the call reaches no turn: KAS names
it by the card's tool call id, and the reader loop hands it here
(``AppChannel.ask_route``) instead of queueing it. It is drawn as the chat's
ordinary elicitation card and answered through the same route
(``chat_turn/elicitation_prompt.py``), bounded by the chat's approval window, and
cancelled when the card's last open call ends first (:class:`_CardAsks`). While it
is open the calls' own bound does not run (``kas_mcp_apps.AskHold``).
"""

from __future__ import annotations

import asyncio
import contextvars
import hmac
import logging
from collections.abc import Callable
from typing import Any, cast

from aiohttp import web

from kiro_crew.agent_sdk import kas_mcp_apps
from kiro_crew.agent_sdk.elicitation import ELICITATION_CANCEL, ELICITATION_DECLINE
from kiro_crew.dashboard.chat_utils import dashboard_slot_key
from kiro_crew.sel import SecurityEventLog

logger = logging.getLogger(__name__)

#: Bound on one view's call, inside the frame's own HTTP budget.
KAS_CALL_TIMEOUT_SECS = 40.0

AGENT_NOT_RUNNING_MESSAGE = (
    "This chat's agent isn't running. Send a message in the chat to resume it, then try again."
)

_OPERATION = "mcp-apps.call"

#: The SEL reason of an ask cancelled because its view's call ended first.
ASK_CALL_ENDED = "app_call_ended"


def _audit(outcome: str, caller: str, spool_id: str, server: str, tool: str, reason: str) -> None:
    try:
        SecurityEventLog().log_api_access(
            caller=caller or "unknown",
            operation=_OPERATION,
            outcome=outcome,
            source="dashboard",
            resources=f"spool_id={spool_id} origin=kas server={server} tool={tool} reason={reason}",
        )
    except Exception:  # pragma: no cover -- audit must never break the handler
        logger.debug("SEL audit for a KAS app call failed", exc_info=True)


def _audit_ask(session_key: str, agent: str, request_id: Any, outcome: str, reason: str) -> None:
    """SEL record for a decision on a view call's ask taken before any card existed."""
    try:
        from kiro_crew.dashboard.chat_runner import ELICITATION_AUDIT_TOOL
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=session_key,
            agent=agent or "kirocrew",
            source="dashboard",
            tool_name=ELICITATION_AUDIT_TOOL,
            outcome=outcome,
            request_id=request_id if isinstance(request_id, (str, int)) else "",
            metadata={"reason": reason, "initiator": "app"},
        )
    except Exception:  # pragma: no cover -- audit must never break the handler
        logger.debug("SEL audit for a KAS app call's ask failed", exc_info=True)


def _clear_turn_budget() -> None:
    """Clear the turn deadline and limit in the current context (``turn_dispatch._bounded_turn``)."""
    from kiro_crew.dashboard.turn_dispatch import _TURN_DEADLINE
    from kiro_crew.turn_limit import TURN_LIMIT_SECS

    _TURN_DEADLINE.set(None)
    TURN_LIMIT_SECS.set(None)


def _runner_put_elicitation() -> Any:
    """The chat runner's elicitation card, which only the runner may import."""
    from kiro_crew.dashboard.chat_runner import _put_elicitation

    return _put_elicitation


class _CardAsks:
    """The elicitations every open view call of one card raises (``AppChannel.ask_route``).

    One per card, not per call: KAS names the ask by the card's tool call id and
    not by the call, so a card with two calls open cannot tell which one asked.
    Every call of the card then waits on the same :class:`~kas_mcp_apps.AskHold`,
    and an ask is cancelled only when the card's last call ends. The card names
    the tool the view called while every open call is of one tool, and the server
    alone otherwise. The hold opens on the reader loop, before the ask's task runs, so
    a call bound running out in the same loop pass still sees the ask.
    """

    def __init__(self, state: Any, slot_key: str, session_key: str, channel: Any, server: str):
        self.state = state
        self.slot_key = slot_key
        self.session_key = session_key
        self.runtime = channel.runtime
        self.server = server
        self.hold = kas_mcp_apps.AskHold(lambda: channel.signing_in(server))
        #: The tool of each open call of the card.
        self.callers: list[str] = []
        self._tasks: set[asyncio.Task[None]] = set()
        #: The asks whose task has not started yet, by request id.
        self._unstarted: dict[Any, Any] = {}

    def __call__(self, msg: Any) -> None:
        self.hold.begin()
        self._unstarted[msg.id] = msg
        # This runs on the reader loop, whose context may carry the deadline of
        # the turn that spawned the runtime; the ask belongs to no turn, so its
        # approval window must not be cut by that deadline.
        context = contextvars.copy_context()
        context.run(_clear_turn_budget)
        task = context.run(asyncio.get_running_loop().create_task, self._ask(msg))
        self._tasks.add(task)
        task.add_done_callback(self._settled)

    def _settled(self, task: "asyncio.Task[None]") -> None:
        self.hold.end()
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.warning("mcp-apps: a KAS app call's ask failed", exc_info=task.exception())

    def _agent(self) -> str:
        return str(getattr(self.state._slots.get(self.slot_key), "agent", "") or "")

    async def _ask(self, msg: Any) -> None:
        """Put one elicitation to the person, and see it answered."""
        self._unstarted.pop(msg.id, None)
        slot = self.state._slots.get(self.slot_key)
        agent = self._agent()
        ask = await kas_mcp_apps.open_app_ask(self.runtime, msg)
        if ask is None:
            _audit_ask(self.session_key, agent, msg.id, ELICITATION_DECLINE, "unrenderable_request")
            return
        request_id = ask.request.request_id
        if slot is None:
            # No open chat can draw the card: the server hears nobody was asked.
            _audit_ask(self.session_key, agent, request_id, ELICITATION_CANCEL, "no_open_chat")
            await ask.answer_elicitation(request_id, ELICITATION_CANCEL, person=False)
            return
        tools = set(self.callers)
        identity = (self.server, tools.pop() if len(tools) == 1 else "")
        try:
            await _runner_put_elicitation()(
                self.state,
                slot,
                self.session_key,
                ask,
                ask.event(),
                identity,
                cancelled_reason=ASK_CALL_ENDED,
            )
        finally:
            if not ask.answered:
                # The card failed before its own answer; never leave the call waiting.
                _audit_ask(self.session_key, agent, request_id, ELICITATION_CANCEL, "card_failed")
                await ask.answer_elicitation(request_id, ELICITATION_CANCEL, person=False)

    async def close(self) -> None:
        """Cancel every ask still open: the card's last call ended."""
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        # A task cancelled before it ran never answered its ask.
        for request_id, msg in list(self._unstarted.items()):
            self._unstarted.pop(request_id, None)
            _audit_ask(
                self.session_key, self._agent(), request_id, ELICITATION_CANCEL, ASK_CALL_ENDED
            )
            try:
                await kas_mcp_apps.cancel_unopened_ask(self.runtime, msg)
            except Exception:  # noqa: BLE001 -- the engine may be gone with its call
                logger.info("mcp-apps: an unopened ask was not cancelled", exc_info=True)


def _refused(status: int, code: str, message: str, audit: Callable[[str], None]) -> web.Response:
    audit(code)
    return web.json_response({"error": message, "code": code}, status=status)


async def kas_app_call(
    request: web.Request,
    record: dict[str, Any],
    *,
    spool_id: str,
    callback_secret: Any,
    tool: str,
    arguments: dict[str, Any],
    caller_session: str,
    redact: Callable[[Any], Any],
) -> web.Response:
    """Authorize and send one view's ``tools/call`` for a KAS record; the HTTP reply."""
    server = str(record.get("server") or "")
    session_key = str(record.get("session_key") or "")
    kas_session_id = str(record.get("kas_session_id") or "")
    app_tool_call_id = str(record.get("app_tool_call_id") or "")

    def denied(reason: str) -> None:
        _audit("denied", caller_session, spool_id, server, tool, reason)

    record_secret = record.get("callback_secret")
    if (
        not isinstance(record_secret, str)
        or not record_secret
        or not isinstance(callback_secret, str)
        or not hmac.compare_digest(
            callback_secret.encode("utf-8", "surrogatepass"),
            record_secret.encode("utf-8", "surrogatepass"),
        )
    ):
        return _refused(403, "invalid_callback_secret", "invalid callback capability", denied)
    if not server or not session_key or not kas_session_id or not app_tool_call_id:
        return _refused(403, "incomplete_record", "app record has no route to its server", denied)

    from kiro_crew.mcp_gateway.app_call import _agent_for_call, _governance_denial
    from kiro_crew.platform.context import current_context

    agent = _agent_for_call(record)
    refusal: str | None = "the app record names no producing agent"
    if agent is not None:
        # This process composed the ceiling at boot, a companion-bundled one
        # included, so the call is judged against that, not only the file.
        ceiling = current_context().governance
        refusal = await asyncio.to_thread(
            lambda: _governance_denial(
                server, tool, session_key, agent=agent, composed_ceiling=ceiling
            )
        )
    if refusal:
        return _refused(403, "governance_denied", refusal, denied)

    state = request.app["state"]
    provider = state.sessions.get_provider(session_key) if state.sessions else None
    channel = getattr(provider, "kas_mcp_app_channel", lambda: None)() if provider else None
    if not isinstance(channel, kas_mcp_apps.AppChannel) or channel.session_id != kas_session_id:
        return _refused(409, "agent_not_running", AGENT_NOT_RUNNING_MESSAGE, denied)

    from kiro_crew.dashboard.state import _displaying_slot

    slot = _displaying_slot(state, session_key)
    slot_key = (
        slot.key
        if slot is not None
        else dashboard_slot_key(session_key) or session_key.removeprefix("dashboard:")
    )
    # The route is a _CardAsks: only this handler makes one for a card.
    asks = cast(
        _CardAsks,
        channel.ask_route(
            app_tool_call_id, lambda: _CardAsks(state, slot_key, session_key, channel, server)
        ),
    )
    asks.callers.append(tool)
    try:
        result = await kas_mcp_apps.call_tool(
            channel.send_for_answer,
            channel.send,
            session_id=kas_session_id,
            server_name=server,
            tool_name=tool,
            arguments=arguments,
            app_tool_call_id=app_tool_call_id,
            timeout=KAS_CALL_TIMEOUT_SECS,
            hold=asks.hold,
        )
    except asyncio.TimeoutError:
        return _refused(504, "agent_timeout", "the app's call timed out", denied)
    except asyncio.CancelledError:
        # The handler was cancelled (the gateway is stopping) after the call was
        # sent: the engine was told to cancel it; the attempt is still recorded.
        _audit("cancelled", caller_session, spool_id, server, tool, "request_cancelled")
        raise
    except Exception as exc:  # noqa: BLE001 -- answered to the app either way
        error = kas_mcp_apps.rpc_error_of(exc)
        if error is None:
            # No JSON-RPC answer: the process died or the write failed.
            # %r: the tool name is the app iframe's choice and may carry a newline.
            logger.info("mcp-apps: KAS app call for %r/%r failed: %r", server, tool, exc)
            return _refused(409, "agent_not_running", AGENT_NOT_RUNNING_MESSAGE, denied)
        gate = error.get("data", {}).get("gate") if isinstance(error.get("data"), dict) else None
        _audit(
            "denied" if gate else "error",
            caller_session,
            spool_id,
            server,
            tool,
            f"gate={gate}" if gate else f"code={error['code']}",
        )
        return web.json_response({"error": await asyncio.to_thread(redact, error)})
    finally:
        asks.callers.remove(tool)
        if not asks.callers:
            # An ask still open outlived the card's last call: it is cancelled.
            channel.drop_ask_route(app_tool_call_id, asks)
            await asks.close()
    _audit("success", caller_session, spool_id, server, tool, "ok")
    return web.json_response({"result": await asyncio.to_thread(redact, result)})
