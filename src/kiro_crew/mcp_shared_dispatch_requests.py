"""What the stdio dispatch loop reads off a request: its tool, its approval id and its rank.

``step_rank`` places a parked call (and a ``tools/list`` on the list pool) by its caller's
origin, ``_orders`` tells which offloaded call holds its session's later calls back, and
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
from kiro_crew.mcp_shared_calls import OnStepPool

#: JSON-RPC 2.0 "method not found". Spelled here, not imported from
#: ``kiro_crew.acp.types``: importing that module runs the ``kiro_crew.acp``
#: package, which pulls the whole ACP client into every stdio MCP server.
JSONRPC_METHOD_NOT_FOUND = -32601


def step_rank(entry: Any) -> int:
    """A parked call's place in the step pool's queue: a person's, a conductor's, any.

    The same order the tool thread's queue takes (``_take_next_call``): with every
    call of a shared backend parked, the step pool's queue is where a person's call
    otherwise waited behind every worker call queued before it.
    """
    from kiro_crew.mcp_caller import ORIGINS

    ctx = getattr(entry, "caller_ctx", None)
    origin = getattr(ctx, "origin", "") if ctx is not None else ""
    return ORIGINS.index(origin) if origin in ORIGINS else len(ORIGINS)


def _orders(entry: Any) -> bool:
    """Whether *entry* is an offloaded call still in its whole-call step, which holds
    its session's later offloaded calls back.

    A call with no caller block (a directly launched server, which serves one
    session) has the empty key, and those calls order as one session too.
    """
    deferred = entry.deferred
    return isinstance(deferred, OnStepPool) and deferred.whole_call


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
