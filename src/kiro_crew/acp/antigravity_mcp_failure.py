"""Google Antigravity's turn that ends because one MCP server of the session did not load.

Antigravity creates the session with every server of its array, and loads them when the
first prompt builds its executor. One server that does not load (a refused sign-in, a
process that exits) ends that turn and every later one. Measured on 1.4.4 and 1.5.2 with a
remote server that answers 401: the prompt gets one ``agent_message_chunk`` and then
``end_turn``, with no JSON-RPC error::

    The MCP server 'figma' failed to initialize: calling "initialize": sending
    "initialize": Unauthorized. Fix the MCP server, or remove it from your configuration
    and start a new session, to continue.

Shown as it arrives, that text is an ordinary reply that points at Antigravity's own
configuration. :func:`raise_if_turn_ends_on_it` fails the turn instead, with an error
that names the server and the MCP Servers page.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.acp.client_timeouts import _READ_TIMEOUT
from kiro_crew.acp.mcp_session_report import ERROR_CAP, NAME_CAP, sanitize_sink_text
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import JsonRpcMessage

if TYPE_CHECKING:
    from kiro_crew.acp.client import AcpClient

#: Antigravity's whole text for a server that did not load, as one chunk, in three parts:
#: the server's name and the reason come between them.
_PREFIX = "The MCP server '"
_BETWEEN = "' failed to initialize: "
_SUFFIX = (
    ". Fix the MCP server, or remove it from your configuration and start a new session, "
    "to continue."
)


def _failed_server(msg: JsonRpcMessage) -> tuple[str, str] | None:
    """The server and reason *msg* reports as not loaded, or ``None``."""
    if msg.method != "session/update" or not isinstance(msg.params, dict):
        return None
    update = msg.params.get("update")
    if not isinstance(update, dict) or update.get("sessionUpdate") != "agent_message_chunk":
        return None
    content = update.get("content")
    text = content.get("text") if isinstance(content, dict) else None
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not (text.startswith(_PREFIX) and text.endswith(_SUFFIX)):
        return None
    server, between, reason = text[len(_PREFIX) : -len(_SUFFIX)].partition(_BETWEEN)
    return (server, reason) if between and server else None


def _ends_turn(msg: JsonRpcMessage, req_id: int) -> bool:
    return (
        msg.id == req_id
        and isinstance(msg.result, dict)
        and msg.result.get("stopReason") == "end_turn"
    )


def failed_to_load_message(server: str, reason: str) -> str:
    """The chat's error for *server*, which did not load for *reason*."""
    return (
        f"Google Antigravity ended the turn because the MCP server {server} did not start "
        f"({reason}). Fix it or turn it off on the MCP Servers page, then start a new chat."
    )


async def raise_if_turn_ends_on_it(
    client: AcpClient, msg: JsonRpcMessage, req_id: int, remaining: float
) -> None:
    """Fail the turn when *msg* is Antigravity's report of a server that did not load and
    the prompt's ``end_turn`` follows it.

    Reads one frame ahead. Any other next frame goes back to the front of the buffer and
    *msg* is delivered as the reply it may be, so model text that quotes the sentence is
    not failed. Not retried: the next turn loads the same server.
    """
    failed = _failed_server(msg)
    if failed is None:
        return
    after = await client._read_message(timeout=min(remaining, _READ_TIMEOUT))
    if after is None:
        return
    if not _ends_turn(after, req_id):
        client._buffer.appendleft(after)
        return
    client._process_message(after, req_id)  # the prompt is answered
    server = sanitize_sink_text(failed[0], NAME_CAP)
    reason = sanitize_sink_text(failed[1], ERROR_CAP)
    raise AcpError(failed_to_load_message(server, reason), transient=False, user_worded=True)
