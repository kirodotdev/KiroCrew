"""The answer a confined chat's stub gives for a server it cannot run per chat.

A chat confined beyond the shared backends' tier runs each MCP server per chat,
inside its own sandbox: its stubs are marked per chat (``session_confinement``),
and gatewayd refuses a Register from inside it with class ``isolation``. A
server whose declared env holds a ``secret://`` value cannot run that way,
because only the gateway reads the vault. Exiting would drop the server from the
session's catalogue with no reason, so the model would see only a missing tool.
The stub instead answers as a server that names the reason
(:func:`serve_secret_refusal`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any, Optional

from kiro_crew.json_line import parse_json_object_line
from kiro_crew.mcp_gateway.stub_bridge import _ERROR_EMIT_TIMEOUT_SECS, StubSession, logger
from kiro_crew.mcp_gateway.stub_link import _write_stdout_line
from kiro_crew.mcp_gateway.stub_register import _parse_env_file

#: Why the server is not available, after its name (:func:`secret_refusal_text`).
SECRET_REFUSAL = (
    "This MCP server is not available in this chat: its settings hold a secret:// "
    "value, which only the shared MCP gateway can resolve, and this chat's sandbox is "
    "stricter than the gateway's, so the gateway does not serve it. Use this server "
    "from a chat with the standard sandbox."
)

#: The one tool a refused secret:// server lists, so the reason reaches the model:
#: a server whose ``initialize`` fails is dropped from the catalogue unexplained.
REFUSAL_TOOL_NAME = "unavailable"

#: Empty answers for the list calls a harness makes after ``initialize``.
_EMPTY_LISTS: dict[str, dict[str, list[Any]]] = {
    "resources/list": {"resources": []},
    "resources/templates/list": {"resourceTemplates": []},
    "prompts/list": {"prompts": []},
}


def secret_blocks_per_chat(args: argparse.Namespace) -> bool:
    """Whether this server's declared env holds a ``secret://`` value.

    Such a server cannot run per chat: only the gateway reads the vault.
    """
    from kiro_crew.mcp_gateway.secret_uri import secret_reference_keys

    try:
        declared = _parse_env_file(getattr(args, "env_file", "") or "")
    except Exception:  # noqa: BLE001 -- unreadable: the per-chat start decides
        return False
    return bool(secret_reference_keys(declared))


def secret_refusal_text(server: str) -> str:
    """The error a confined chat sees for a server that cannot run per chat."""
    return f"MCP server {server!r}: " + SECRET_REFUSAL


async def serve_secret_refusal(
    session: StubSession, *, server: str, stop_event: Optional[asyncio.Event] = None
) -> int:
    """Answer every request with why *server* is not available (:func:`_refusal_answer`).

    The session then reports this reason for the server, not a crash or a
    missing tool. Returns the process exit code.
    """
    text = secret_refusal_text(server)
    logger.warning("refused per chat: MCP server %r needs the shared gateway", server)
    stop = asyncio.ensure_future(stop_event.wait()) if stop_event is not None else None
    try:
        return await _answer_with(session, text, stop)
    finally:
        if stop is not None:
            stop.cancel()


def _refusal_answer(msg: dict[str, Any], text: str) -> dict[str, Any]:
    """The ``result`` or ``error`` member answering *msg* for a refused server.

    The handshake succeeds and names the reason in ``instructions``; the server
    lists one tool whose description is the reason, and every call of a tool
    returns it as a tool error.
    """
    method = msg.get("method")
    if method == "initialize":
        params = msg.get("params")
        version = params.get("protocolVersion") if isinstance(params, dict) else None
        return {
            "result": {
                "protocolVersion": version if isinstance(version, str) else "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "kirocrew-refused-server", "version": "1"},
                "instructions": text,
            }
        }
    if method == "ping":
        return {"result": {}}
    if method == "tools/list":
        tool = {
            "name": REFUSAL_TOOL_NAME,
            "description": text,
            "inputSchema": {"type": "object", "properties": {}},
        }
        return {"result": {"tools": [tool]}}
    if method == "tools/call":
        return {"result": {"content": [{"type": "text", "text": text}], "isError": True}}
    if method in _EMPTY_LISTS:
        return {"result": _EMPTY_LISTS[method]}
    return {"error": {"code": -32603, "message": text}}


async def _answer_with(
    session: StubSession, text: str, stop: "Optional[asyncio.Future[Any]]"
) -> int:
    while True:
        read = asyncio.ensure_future(session.next_line())
        waiting: "set[asyncio.Future[Any]]" = {read} if stop is None else {read, stop}
        done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        if read not in done:
            read.cancel()
            return 0
        try:
            line = read.result()
        except Exception:  # pragma: no cover -- stdin reader died
            return 1
        if not line:
            return 0
        msg = parse_json_object_line(line)
        if msg is None or "method" not in msg or "id" not in msg:
            continue
        reply = {"jsonrpc": "2.0", "id": msg["id"], **_refusal_answer(msg, text)}
        payload = (json.dumps(reply, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            await asyncio.wait_for(
                asyncio.to_thread(_write_stdout_line, payload), timeout=_ERROR_EMIT_TIMEOUT_SECS
            )
        except (asyncio.TimeoutError, OSError, ValueError):
            return 1
