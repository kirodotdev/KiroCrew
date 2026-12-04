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
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import Callable
from typing import Any

from aiohttp import web

from kiro_crew.agent_sdk import kas_mcp_apps
from kiro_crew.sel import SecurityEventLog

logger = logging.getLogger(__name__)

#: Bound on one view's call, inside the frame's own HTTP budget.
KAS_CALL_TIMEOUT_SECS = 40.0

#: What the app is told when its chat's agent is not running.
AGENT_NOT_RUNNING_MESSAGE = (
    "This chat's agent isn't running. Send a message in the chat to resume it, then try again."
)

_OPERATION = "mcp-apps.call"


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
            logger.info("mcp-apps: KAS app call for %s/%s failed: %s", server, tool, exc)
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
    _audit("success", caller_session, spool_id, server, tool, "ok")
    return web.json_response({"result": await asyncio.to_thread(redact, result)})
