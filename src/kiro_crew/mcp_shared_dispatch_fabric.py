"""The runtime fabric's half of the stdio dispatch loop (:mod:`kiro_crew.mcp_shared_dispatch`):
loaded only with the switch on.

The loop reads the switch once, when it starts, and with it on builds one
:class:`LoopFabric`. Each place where the fabric changes the loop is one call on it:
calls offloaded whole onto the step pool, ``tools/list`` answered on its own pool, a
session's tool rules read there too while its calls wait, the buffered queue taken a
person's call first and bounded in wait, the bigger bounds, and the parked calls serviced
through the ask watch, in per-session order and ranked. With the switch off the loop never
imports this module and runs main's body.
"""

from __future__ import annotations

import bisect
import concurrent.futures
import functools
import logging
import math
import time
import types
from typing import Any, Callable

from kiro_crew import mcp_shared_wire  # its ``respond`` read per call: the facade patches it
from kiro_crew import mcp_shared_calls, mcp_shared_listing, mcp_shared_policy_fabric
from kiro_crew.mcp_caller import (
    CURRENT_CALL_META,
    SESSION_ENDED_NOTIFICATION,
    CallerContext,
    tenant_nonce_from_meta,
)
from kiro_crew.mcp_frame_bytes import WIRE_BYTES
from kiro_crew.mcp_shared_calls import DeferredTool, _DeferredEntry
from kiro_crew.mcp_shared_calls_fabric import (
    FABRIC_DEFERRED_PARKED_MAX,
    FABRIC_PENDING_CALLS_MAX,
    OFFLOAD_STEP_WORKERS,
    OnStepPool,
    RankedStepPool,
)
from kiro_crew.mcp_shared_dispatch_queue import _answer_waited_too_long, _take_next_call
from kiro_crew.mcp_shared_policy import ToolPolicy
from kiro_crew.validation_parts.wire_envelopes import JSONRPC_INTERNAL_ERROR

logger = logging.getLogger("kiro_crew.mcp_shared")

#: Threads answering ``tools/list`` for a server that offloads its calls, and reading the
#: tool rules a call waits for: their own pool, so long calls never hold a list or a read,
#: and no gateway read holds the read loop.
LIST_STEP_WORKERS = 16

#: ``tools/list`` requests that wait for or run on those threads. Each is one session's
#: start or reconnect, so the bound sits past any fleet one gateway runs, as the pending
#: queue's does; one past it is answered busy, and its caller may ask again.
LIST_PENDING_MAX = 16384

#: Wire bytes (each frame's length as read) one backend's queue and parked table hold:
#: 2 frames = 128 MiB. Not resident memory: Python holds about 27 times the wire bytes
#: for container-dense arguments (measured 27.1), about 3.4 GB at the bound.
FABRIC_HELD_ARGS_BYTES_MAX = 2 * mcp_shared_wire.MAX_CONTENT_LENGTH_BYTES


def _size(held: Any) -> int:
    """Wire bytes, an int from 0 to a frame and its header; a carried frame keeps a client's."""
    ok = type(held) is int and held >= 0
    return min(held, mcp_shared_wire.MAX_CONTENT_LENGTH_BYTES + 1024) if ok else 0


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


class RulesRead(DeferredTool):
    """One call that waits for its session's tool rules, which are read off the read loop.

    ``LoopFabric._serve_unread`` runs the read and then sends the call on.
    """

    def __init__(self, caller: CallerContext, params: dict[str, Any]) -> None:
        self.caller = caller
        self.params = params
        self.policy: ToolPolicy | None = None  # set by the read
        self.held_bytes = _size(getattr(params.get("arguments"), "wire_bytes", 0))

    def due_at(self) -> float:
        return math.inf

    def step(self) -> None:
        self.policy = mcp_shared_policy_fabric.session_rules(self.caller)


class _Judged(dict[str, Any]):
    """A waited call's ``params`` with what its session's read answered.

    It rides on the call because not every answer is kept for the session, and as an
    attribute because no client can send one.
    """

    policy: ToolPolicy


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
        #: ``id(request)`` -> the wire bytes a buffered call holds.
        self.pending_bytes: dict[int, int] = {}
        #: ``id(request)`` -> its place in the queue, read once (``_take_next_call``).
        self.pending_ranks: dict[int, int] = {}
        self.pending_total = 0
        self.deferred = deferred  # parked table. shortcut: _cap sums it; keep a total if slow
        self.step_pool: RankedStepPool | None = None
        self._list_pool: RankedStepPool | None = None
        #: The lists on that pool, one token each: the read loop adds, a pool thread
        #: takes off (each call is one step under the GIL).
        self._lists: set[object] = set()
        #: The sessions (connection numbers) with a call parked as a :class:`RulesRead`.
        self._unread: set[str] = set()
        #: The parked-ask watch (``mcp_ask_watch``), made with the first parked call.
        self._ask_watch: Any = None
        #: Set at EOF: a call parked past its whole-call step takes no further step.
        self.client_gone = False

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
        inner = call_tool_fn
        if not self.offload_calls:
            return inner

        def offloaded(name: str, args: dict[str, Any]) -> "str | DeferredTool":
            meta = CURRENT_CALL_META.get()  # the tool thread has it; a pool thread does not

            def run() -> "str | DeferredTool":
                held = CURRENT_CALL_META.set(meta)
                try:
                    return inner(name, args)
                finally:
                    CURRENT_CALL_META.reset(held)

            return OnStepPool(run, _size(getattr(args, "wire_bytes", 0)))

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

        pool = self._read_pool()
        if pool is not None:
            rank = step_rank(types.SimpleNamespace(caller_ctx=caller))
            if len(self._lists) >= LIST_PENDING_MAX:
                logger.warning(
                    "%s: %d tools/list wait; one refused", self.server_name, LIST_PENDING_MAX
                )
                message = "Server busy: too many tools/list requests are waiting; retry"
                mcp_shared_wire.respond(req_id, None, error={"code": -32000, "message": message})
                return
            token = object()
            self._lists.add(token)
            queued = pool.submit(answer, req_id, caller, rank=rank)
            queued.add_done_callback(lambda _: self._lists.discard(token))
            return
        answer(req_id, caller)

    def _read_pool(self) -> RankedStepPool | None:
        """The pool a server that offloads lists and reads tool rules on, made on first use;
        ``None`` for one that does not, and without threads for it."""
        if self.offload_calls and self._list_pool is None:
            try:
                self._list_pool = RankedStepPool(LIST_STEP_WORKERS, f"{self.server_name}-list")
            except Exception:  # noqa: BLE001 - no threads: on the read loop, as main
                logger.warning("%s: no list pool; listing on the read loop", self.server_name)
        return self._list_pool

    # -- whose tool rules ------------------------------------------------------------

    def call_policy(
        self,
        req_id: Any,
        params: dict[str, Any],
        caller: CallerContext | None,
        received_at: float,
        *,
        applies_policy: bool,
    ) -> ToolPolicy | None:
        """The policy that judges one call; ``None`` when the call is parked until its
        session's rules are read.

        The read waits up to 5 s for the gateway; on the read loop it would hold every other
        session's call, list and ping, once for each session the gateway is slow to answer.
        """
        if isinstance(params, _Judged):
            return params.policy
        if applies_policy and caller is not None and caller.tenant_nonce and req_id is not None:
            number = caller.tenant_nonce
            # An earlier call of the session still waits: this one runs after it.
            policy = None if number in self._unread else mcp_shared_policy_fabric.known(caller)
            if policy is not None:
                return policy
            read = RulesRead(caller, params)
            if self._read_pool() is not None and len(self.deferred) < self.parked_max(read):
                self._unread.add(number)
                self.deferred[str(req_id)] = _DeferredEntry(
                    req_id, params["name"], caller, number, read, received_at=received_at
                )
                return None
        return mcp_shared_listing.caller_tool_policy(caller, applies_policy=applies_policy)

    def _serve_unread(
        self,
        key: str,
        entry: Any,
        unread: set[str],
        pending: Any,
        harvest: Callable[[str, Any], Any],
        run_step: Callable[[Any], Any],
        wake: Callable[..., None],
    ) -> None:
        """One pass over a call parked for its session's rules: start the read, or once they
        are read move the call to the tool queue, in the place its arrival gives it.

        *unread* gathers the sessions that still wait. A session reads once at a time and its
        calls leave in the order they came, so a later one takes the rules the first one read,
        or asks itself when they were not kept.
        """
        read, number = entry.deferred, entry.tenant_nonce
        if entry.stepping is not None and harvest(key, entry):
            return  # cancelled while it read, or the read raised and was answered
        if entry.stepping is None and read.policy is None and number not in unread:
            read.policy = mcp_shared_policy_fabric.known(read.caller)
            if read.policy is None:
                pool = self._read_pool()
                assert pool is not None  # the call parked because there is one
                entry.step_queued = time.monotonic()
                entry.stepping = pool.submit(run_step, entry, rank=step_rank(entry))
                entry.stepping.add_done_callback(wake)
        if entry.stepping is not None or number in unread:
            unread.add(number)
            return
        del self.deferred[key]
        judged = _Judged(read.params)
        judged.policy = read.policy
        req = {"jsonrpc": "2.0", "id": entry.req_id, "method": "tools/call", "params": judged}
        req[WIRE_BYTES] = read.held_bytes
        place = bisect.bisect_right(pending, entry.received_at, key=lambda queued: queued[1])
        pending.insert(place, (req, entry.received_at))
        self.note_pending(req)

    def session_ended(self, method: str, req_id: Any, params: dict[str, Any]) -> bool:
        """Drop an ended session's tool rules; whether this message was that notice. A
        request of its name is not one and gets its answer. The gateway writes the number
        into every frame it forwards, so a client can end its own session's only."""
        if method != SESSION_ENDED_NOTIFICATION or req_id is not None:
            return False
        mcp_shared_policy_fabric.session_ended(tenant_nonce_from_meta(params.get("_meta")))
        return True

    # -- the buffered queue ----------------------------------------------------------

    def note_pending(self, req: Any) -> None:
        self.pending_bytes[id(req)] = _size(req.get(WIRE_BYTES, 0))
        self.pending_total += self.pending_bytes[id(req)]

    def forget_pending(self, req: Any) -> None:
        self.pending_ranks.pop(id(req), None)
        self.pending_total -= self.pending_bytes.pop(id(req), 0)

    def take_next(
        self,
        pending: Any,
        req_caller: Callable[..., Any],
        cancelled_ids: set,
        sel_audit: Callable[..., None],
        req_caller_key: Callable[..., str],
    ) -> "tuple[dict[str, Any] | None, float]":
        """The buffered call to run next (a person's, then a conductor's, then any, oldest
        first) and when it was received; no call when it waited past the server's bound and
        was answered busy."""
        req, received_at = _take_next_call(pending, req_caller, self.pending_ranks)
        self.forget_pending(req)
        waited = time.monotonic() - received_at
        # Waits as long as its caller does (a cancel drops it), unless the server
        # bounds it (``pending_wait_max_secs``).
        if (
            self.pending_wait_max_secs is not None
            and waited > self.pending_wait_max_secs
            and isinstance(req, dict)
            and _answer_waited_too_long(req, waited, cancelled_ids, sel_audit, req_caller_key)
        ):
            return None, received_at
        return req, received_at

    # -- the parked calls ------------------------------------------------------------

    def service_deferred(
        self,
        *,
        deferred: dict[str, Any],
        pending: Any,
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
        if self.client_gone:
            deferred = {key: entry for key, entry in deferred.items() if _orders(entry)}
        now = time.monotonic()
        if self._ask_watch is None and deferred:
            # Imported on the first parked call, not before a server lists its tools.
            from kiro_crew.mcp_ask_watch import AskWatch

            self._ask_watch = AskWatch(rank=step_rank, wake=wake)
        # A session's offloaded calls run in the order they came, as on one tool
        # thread: one still in its whole-call step holds the same session's later
        # ones back (``deferred`` keeps arrival order). Other sessions do not wait.
        busy_sessions: set[str] = set()
        unread: set[str] = set()
        pool_stuck, _held = self._stuck(now)
        for key, entry in list(deferred.items()):
            try:
                if isinstance(entry.deferred, RulesRead):
                    self._serve_unread(key, entry, unread, pending, harvest, run_step, wake)
                    continue
                if entry.stepping is not None:
                    harvest(key, entry)
                    if key in deferred and _orders(entry):
                        busy_sessions.add(entry.session_key)
                        if not entry.step_started and not pool_stuck:
                            # Still waiting for a pool thread: the wait is the queue's,
                            # as for a call queued behind main's one worker, which the
                            # in-flight report names. Holding a thread is still bounded.
                            entry.step_queued = now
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
        self._unread = unread
        if self._ask_watch is not None:
            self._ask_watch.service(deferred, self.step_pool)

    def _stuck(self, now: float) -> tuple[bool, set[str]]:
        """What no waiting call can get past: whether every pool thread is held by a stuck
        step, and the sessions whose running call is stuck. A call that waits behind either
        is not progressing: the client keeps no slot of a cancelled call, so where those are
        the stuck ones, only the calls behind them can recycle the backend."""
        stuck = [
            entry
            for entry in self.deferred.values()
            if entry.stepping is not None and entry.step_started and not entry.progressing(now)
        ]
        held = {entry.session_key for entry in stuck if _orders(entry)}
        return len(stuck) >= self.step_workers, held

    def progressing_ids(self, now: float) -> list[Any]:
        """The parked calls the in-flight report names: main's, except a whole call not
        submitted yet that waits behind what is stuck (:meth:`_stuck`)."""
        pool_stuck, held = self._stuck(now)
        return [
            entry.req_id
            for entry in self.deferred.values()
            if entry.progressing(now)
            and not (
                entry.stepping is None
                and _orders(entry)
                and (pool_stuck or entry.session_key in held)
            )
        ]

    def finish_at_eof(
        self, deferred: dict[str, Any], harvest: Callable[[str, Any], Any], join_secs: float
    ) -> None:
        """Wait up to *join_secs* for the calls running whole on the pool and answer them,
        as the loop waits for the one on its worker thread; name each still running."""
        whole = {k: e for k, e in deferred.items() if _orders(e) and e.stepping is not None}
        if whole:
            concurrent.futures.wait([e.stepping for e in whole.values()], timeout=join_secs)
        for key, entry in whole.items():
            harvest(key, entry)
            if entry.stepping is not None:
                logger.warning(
                    "stdio EOF: tool call abandoned; tool=%s age_s=%.1f join_s=%.1f",
                    entry.tool_name,
                    time.monotonic() - (entry.step_started or entry.step_queued),
                    join_secs,
                )

    def shutdown(self) -> None:
        for pool in (self.step_pool, self._list_pool):
            if pool is not None:
                pool.shutdown()
