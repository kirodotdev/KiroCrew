"""The runtime fabric's half of the stdio dispatch loop (:mod:`kiro_crew.mcp_shared_dispatch`):
loaded only with the switch on.

The loop reads the switch once, when it starts, and with it on builds one
:class:`LoopFabric`. Each place where the fabric changes the loop is one call on it:
calls offloaded whole onto the step pool, ``tools/list`` answered on its own pool, the
buffered queue taken a person's call first and bounded in wait, the bigger bounds, and
the parked calls serviced through the ask watch, in per-session order and ranked. With
the switch off the loop never imports this module and runs main's body.
"""

from __future__ import annotations

import functools
import logging
import time
import types
from typing import Any, Callable

from kiro_crew import mcp_shared_wire  # its ``respond`` read per call: the facade patches it
from kiro_crew import mcp_shared_calls
from kiro_crew.mcp_shared_calls import DeferredTool
from kiro_crew.mcp_shared_calls_fabric import (
    FABRIC_DEFERRED_PARKED_MAX,
    FABRIC_PENDING_CALLS_MAX,
    OFFLOAD_STEP_WORKERS,
    WIRE_BYTES,
    OnStepPool,
    RankedStepPool,
)
from kiro_crew.mcp_shared_dispatch_queue import _answer_waited_too_long, _take_next_call
from kiro_crew.validation_parts.wire_envelopes import JSONRPC_INTERNAL_ERROR

logger = logging.getLogger("kiro_crew.mcp_shared")

#: Threads answering ``tools/list`` for a server that offloads its calls: its own pool, so
#: long calls never hold a list and a list's gateway reads never hold the read loop.
LIST_STEP_WORKERS = 16

#: Wire bytes (each frame's length as read) one backend's queue and parked table hold:
#: 2 frames = 128 MiB. Not resident memory: Python holds about 27 times the wire bytes
#: for container-dense arguments (measured 27.1), about 3.4 GB at the bound.
FABRIC_HELD_ARGS_BYTES_MAX = 2 * mcp_shared_wire.MAX_CONTENT_LENGTH_BYTES


def _size(held: Any) -> int:
    """Wire bytes, an int from 0 to a frame and its header; a carried frame keeps a client's."""
    ok = type(held) is int and held >= 0
    return min(held, mcp_shared_wire.MAX_CONTENT_LENGTH_BYTES + 1024) if ok else 0


class _Counted:
    """A stdin whose ``buffer`` counts what ``_read_message`` reads (it reads no other)."""

    def __init__(self, stdin: Any) -> None:
        self.buffer, self.raw, self.n = self, stdin.buffer, 0

    def readline(self, *a: Any) -> bytes:
        return self._count(self.raw.readline(*a))

    def read(self, *a: Any) -> bytes:
        return self._count(self.raw.read(*a))

    def _count(self, data: bytes) -> bytes:
        self.n += len(data)
        return data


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


class LoopFabric:
    """One dispatch loop's fabric state: its pools, its ask watch, its buffered waits.

    The loop builds it from three ``run_mcp_stdio_loop`` keywords, read only with the
    runtime fabric on; off the loop is main's.

    *step_workers* is how many threads run parked calls' steps (default
    ``DEFERRED_STEP_WORKERS``): a server whose every call parks (``kirocrew-work``)
    sizes it for the callers it serves at once.

    A buffered call waits for the worker as long as its caller does: the caller's
    ``notifications/cancelled`` drops it. *pending_wait_max_secs* bounds that wait
    for a server whose calls hold something with a life of its own
    (``kirocrew-secrets``' approved grant); past it the call is answered busy.

    *offload_calls* runs every call whole on the step pool
    (``mcp_shared_calls_fabric.OnStepPool``, ``OFFLOAD_STEP_WORKERS`` threads unless
    *step_workers* says otherwise), for a backend shared by every session: one long
    call then holds one pool thread, not the tool thread every other session's call
    waits for.
    """

    def __init__(
        self,
        server_name: str,
        *,
        step_workers: int | None,
        pending_wait_max_secs: float | None,
        offload_calls: bool,
        deferred: dict[str, Any],
    ) -> None:
        self.server_name = server_name
        self.offload_calls = offload_calls
        if offload_calls and step_workers is None:
            step_workers = OFFLOAD_STEP_WORKERS
        # Read from its owner when the loop starts: the ``mcp_shared`` facade patches it there.
        self.step_workers = step_workers or mcp_shared_calls.DEFERRED_STEP_WORKERS
        self.pending_wait_max_secs = pending_wait_max_secs
        #: ``id(request)`` -> when it was buffered (for the wait bound) and its wire bytes.
        self.pending_since: dict[int, tuple[float, int]] = {}
        self.pending_total = 0
        self.deferred = deferred  # parked table. shortcut: _cap sums it; keep a total if slow
        self._read = mcp_shared_wire._read_message
        mcp_shared_wire._read_message = self._sized_read  # every frame, pump included
        self.step_pool: RankedStepPool | None = None
        self._list_pool: RankedStepPool | None = None
        #: The parked-ask watch (``mcp_ask_watch``), made with the first parked call.
        self._ask_watch: Any = None

    def _sized_read(self, stdin: Any) -> Any:
        """One frame, carrying its wire bytes under ``WIRE_BYTES`` (set after the parse):
        on the request, and on an offloaded call's ``arguments``, which ``wrap_call`` takes."""
        counted = _Counted(stdin)
        msg = self._read(counted)
        if isinstance(msg, dict):
            msg[WIRE_BYTES] = counted.n
            params = msg.get("params")
            if (
                self.offload_calls
                and msg.get("method") == "tools/call"
                and isinstance(params, dict)
            ):
                if params.get("arguments") is None:  # main reads both as a fresh {}
                    params["arguments"] = {}
                if isinstance(params["arguments"], dict):
                    params["arguments"][WIRE_BYTES] = counted.n
        return msg

    def _cap(self, cap: int, size: int) -> int:
        """*cap*, or 0 (refused as full) past ``FABRIC_HELD_ARGS_BYTES_MAX`` held bytes."""
        parked = sum(getattr(e.deferred, "held_bytes", 0) for e in self.deferred.values())
        return 0 if self.pending_total + parked + size > FABRIC_HELD_ARGS_BYTES_MAX else cap

    def pending_max(self, req: Any) -> int:
        return self._cap(FABRIC_PENDING_CALLS_MAX, _size(req.get(WIRE_BYTES, 0)))

    def parked_max(self, boxed: Any) -> int:
        return self._cap(FABRIC_DEFERRED_PARKED_MAX, getattr(boxed, "held_bytes", 0))

    # -- calls and lists -------------------------------------------------------------

    def wrap_call(self, call_tool_fn: Callable[..., Any]) -> Callable[..., Any]:
        """Every call off the one tool thread (``OnStepPool``) when the server offloads:
        one shared backend serves every session, so a call that held the thread held
        them all."""
        if not self.offload_calls:
            return call_tool_fn
        inner = call_tool_fn

        def offloaded(name: str, args: dict[str, Any]) -> "str | DeferredTool":
            return OnStepPool(lambda: inner(name, args), _size(args.pop(WIRE_BYTES, 0)))

        return offloaded

    def answer_list(
        self,
        req_id: Any,
        caller: Any,
        list_for: Callable[[Any], Any],
        internal_error: Callable[[str, Any], None],
    ) -> None:
        """Answer one ``tools/list``, on the list pool when the server offloads (a
        person's first), else inline; a list that raises is answered Internal error."""

        def answer(req_id: Any, caller: Any) -> None:
            try:
                tools = list_for(caller)
            except Exception:  # noqa: BLE001 - one list must not end the loop or a pool thread
                internal_error("tools/list", req_id)
                return
            mcp_shared_wire.respond(req_id, {"tools": tools})

        if self.offload_calls:
            if self._list_pool is None:
                try:
                    self._list_pool = RankedStepPool(LIST_STEP_WORKERS, f"{self.server_name}-list")
                except Exception:  # noqa: BLE001 - no threads: list inline, as before
                    logger.warning("%s: no list pool; listing on the read loop", self.server_name)
            if self._list_pool is not None:
                rank = step_rank(types.SimpleNamespace(caller_ctx=caller))
                self._list_pool.submit(answer, req_id, caller, rank=rank)
                return
        answer(req_id, caller)

    # -- the buffered queue ----------------------------------------------------------

    def note_pending(self, req: Any) -> None:
        self.pending_since[id(req)] = (time.monotonic(), _size(req.get(WIRE_BYTES, 0)))
        self.pending_total += self.pending_since[id(req)][1]

    def forget_pending(self, req: Any) -> float | None:
        since, size = self.pending_since.pop(id(req), (None, 0))
        self.pending_total -= size
        return since

    def take_next(
        self,
        pending: Any,
        req_caller: Callable[..., Any],
        cancelled_ids: set,
        sel_audit: Callable[..., None],
        req_caller_key: Callable[..., str],
    ) -> "dict[str, Any] | None":
        """The buffered call to run next (a person's, then a conductor's, then any, oldest
        first), or ``None`` when it waited past the server's bound and was answered busy."""
        req = _take_next_call(pending, req_caller)
        since = self.forget_pending(req)
        waited = time.monotonic() - since if since is not None else 0.0
        # Waits as long as its caller does (a cancel drops it), unless the server
        # bounds it (``pending_wait_max_secs``).
        if (
            self.pending_wait_max_secs is not None
            and waited > self.pending_wait_max_secs
            and isinstance(req, dict)
            and _answer_waited_too_long(req, waited, cancelled_ids, sel_audit, req_caller_key)
        ):
            return None
        return req

    # -- the parked calls ------------------------------------------------------------

    def service_deferred(
        self,
        *,
        deferred: dict[str, Any],
        cancelled_ids: set,
        harvest: Callable[[str, Any], Any],
        run_step: Callable[[Any], Any],
        wake: Callable[..., None],
        abandon_or_refuse: Callable[..., None],
        refuse_pool_start: Callable[..., Any],
    ) -> None:
        """The loop's ``_service_deferred`` with the fabric on: the ask watch covers the
        parked asks, a session's offloaded calls run in the order they came, and steps
        are ranked on the pool."""
        now = time.monotonic()
        if self._ask_watch is None and deferred:
            # Imported on the first parked call, not before a server lists its tools.
            from kiro_crew.mcp_ask_watch import AskWatch

            self._ask_watch = AskWatch(rank=step_rank, wake=wake)
        # A session's offloaded calls run in the order they came, as on one tool
        # thread: one still in its whole-call step holds the same session's later
        # ones back (``deferred`` keeps arrival order). Other sessions do not wait.
        busy_sessions: set[str] = set()
        for key, entry in list(deferred.items()):
            try:
                if entry.stepping is not None:
                    harvest(key, entry)
                    if key in deferred and _orders(entry):
                        busy_sessions.add(entry.session_key)
                    continue
                if _orders(entry):
                    if entry.session_key in busy_sessions:
                        continue
                    busy_sessions.add(entry.session_key)
                if (
                    self.step_pool is not None
                    and self._ask_watch is not None
                    and self._ask_watch.covers(key, entry)
                ):
                    continue
                if entry.deferred.due_at() > now:
                    continue
                if self.step_pool is None:
                    try:
                        self.step_pool = RankedStepPool(
                            self.step_workers, f"{self.server_name}-deferred"
                        )
                    except Exception as exc:  # noqa: BLE001 - one call must not end the server
                        # As main's loop: this call fails, the loop lives on, and the
                        # pool is tried again on the next due step.
                        del deferred[key]
                        cancelled_ids.discard(key)
                        abandon_or_refuse(entry, functools.partial(refuse_pool_start, entry, exc))
                        continue
                entry.step_queued = now
                entry.step_started = 0.0  # queued; run_step stamps the start
                entry.stepping = self.step_pool.submit(run_step, entry, rank=step_rank(entry))
                # A finished step is harvested at once, not at the next tick.
                entry.stepping.add_done_callback(wake)
            except Exception:  # noqa: BLE001 - one parked call must not end the server
                logger.exception(
                    "%s: servicing parked request %s failed; the loop continues",
                    self.server_name,
                    entry.req_id,
                )
                if deferred.pop(key, None) is not None:
                    cancelled_ids.discard(key)
                    if entry.stepping is not None:
                        entry.stepping.cancel()
                    mcp_shared_wire.respond(
                        entry.req_id,
                        None,
                        error={"code": JSONRPC_INTERNAL_ERROR, "message": "Internal error"},
                    )
        if self._ask_watch is not None:
            self._ask_watch.service(deferred, self.step_pool)

    def shutdown(self) -> None:
        if mcp_shared_wire._read_message == self._sized_read:
            mcp_shared_wire._read_message = self._read
        for pool in (self.step_pool, self._list_pool):
            if pool is not None:
                pool.shutdown()
