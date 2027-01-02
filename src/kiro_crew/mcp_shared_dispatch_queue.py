"""The tool-call queue of the stdio dispatch loop: which buffered call runs next, and the
answer a buffered call gets when it waited past the server's bound.

Split out of ``kiro_crew.mcp_shared_dispatch``; ``kiro_crew.mcp_shared`` stays the import
path and the patch target: every name here is reached as ``kiro_crew.mcp_shared.<name>``,
and a patch through that facade reaches this module (``kiro_crew._facade_mirror``).
Nothing here imports the facade. The loop passes in what these read of its own state.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from kiro_crew import mcp_shared_wire  # its ``respond`` read per call: the facade patches it

if TYPE_CHECKING:
    from kiro_crew.mcp_caller import CallerContext


def _answer_waited_too_long(
    req: dict[str, Any],
    waited: float,
    _cancelled_ids: set,
    _sel_audit: Callable[..., None],
    _req_caller_key: Callable[[dict[str, Any]], str],
) -> bool:
    """Answer a buffered call that waited past the bound busy; ``False`` when it
    was cancelled meanwhile, which the ordinary dispatch path handles."""
    req_id = req.get("id")
    params = req.get("params")
    params = params if isinstance(params, dict) else {}
    if req_id is None or str(req_id) in _cancelled_ids:
        return False
    _sel_audit("rejected_busy", params.get("name", ""), req_id, _req_caller_key(params))
    mcp_shared_wire.respond(
        req_id,
        None,
        error={
            "code": -32000,
            "message": (
                f"Server busy: this call waited {int(waited)} s for the tool "
                "worker, past the limit; retry"
            ),
        },
    )
    return True


def _take_next_call(
    _pending_calls: Any,
    _req_caller: Callable[[dict[str, Any]], "CallerContext | None"],
    _ranks: dict[int, int],
) -> tuple[dict[str, Any], float]:
    """The queued call to run next, with when it was received: a person's, then a conductor's, then any; oldest first.

    One backend serves every session of the gateway, so a person's call
    (memory, ``send_message``) otherwise waited behind every worker call
    queued before it (1000-worker run). *_pending_calls* is the loop's own queue,
    and the chosen call is deleted from it. *_ranks* keeps each queued call's rank by
    ``id(call)``, so its caller block is parsed once however long it waits: the gateway
    writes the origin into the frame, and nothing edits a queued frame. The caller drops
    a rank when its call leaves the queue. With the runtime fabric off: the oldest,
    main's arrival order.
    """
    from kiro_crew.edition_locks import runtime_fabric_on
    from kiro_crew.mcp_caller import ORIGINS

    if not runtime_fabric_on():
        return _pending_calls.popleft()

    best_index, best_rank = 0, len(ORIGINS)
    for index, (queued, _received_at) in enumerate(_pending_calls):
        rank = _ranks.get(id(queued))
        if rank is None:
            params = queued.get("params") if isinstance(queued, dict) else None
            ctx = _req_caller(params) if isinstance(params, dict) else None
            origin = ctx.origin if ctx is not None else ""
            rank = ORIGINS.index(origin) if origin in ORIGINS else len(ORIGINS)
            _ranks[id(queued)] = rank
        if rank < best_rank:
            best_index, best_rank = index, rank
            if rank == 0:
                break
    chosen = _pending_calls[best_index]
    del _pending_calls[best_index]
    return chosen
