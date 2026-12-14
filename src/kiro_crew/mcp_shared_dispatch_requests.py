"""What the stdio dispatch loop reads off a request: its tool and its approval id.

``_tool_call_name`` and ``_approved_tool_call_id`` read a ``tools/call``'s tool and the
harness ``toolCallId`` it was approved under.

Split out of ``kiro_crew.mcp_shared_dispatch``; every name here is still reached as
``kiro_crew.mcp_shared.<name>`` and as ``kiro_crew.mcp_shared_dispatch.<name>``, and a
patch through the ``mcp_shared`` facade reaches this module (``kiro_crew._facade_mirror``).
Nothing here imports the facade.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.mcp_caller import CallerContext

#: JSON-RPC 2.0 "method not found". Spelled here, not imported from
#: ``kiro_crew.acp.types``: importing that module runs the ``kiro_crew.acp``
#: package, which pulls the whole ACP client into every stdio MCP server.
JSONRPC_METHOD_NOT_FOUND = -32601


def _tool_call_name(params: dict[str, Any]) -> str | None:
    """The tool a ``tools/call`` names, or ``None`` when it names none usable."""
    name = params.get("name")
    return name if isinstance(name, str) and name else None


def _approved_tool_call_id(params: dict[str, Any], caller: "CallerContext | None") -> str:
    """The harness ACP ``toolCallId`` a ``tools/call`` was approved under, or ``""``.

    The gateway-authored caller block wins; the request's own
    ``_meta.progressToken`` (the same value, before the gateway promoted it) is
    the fallback for the non-pooled topology, where no block is injected.
    """
    if caller is not None and caller.tool_call_id:
        return caller.tool_call_id
    meta = params.get("_meta")
    token = meta.get("progressToken") if isinstance(meta, dict) else None
    if isinstance(token, bool) or not isinstance(token, (str, int)):
        return ""
    return str(token)
