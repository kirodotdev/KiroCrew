"""Liveness and teardown of a ``Backend``.

The heartbeat ping and the two-condition wedge detector, the warning that names a death the
backend reached on its own, the terminal backend-gone broadcast that answers every waiter, the
recycle decision for a departing stub's in-flight work, the idle recycle, and shutdown.

Each function here whose first parameter is ``self`` is a ``Backend`` method: the class
binds it by name, so it reads and writes the backend's own state on the instance, and a
patch of the method on the class or on an instance reaches every caller.

Instance fields written: ``_dead_reason``, ``_gateway_ending``, ``_gone_broadcast``,
``_gone_replay_uris``, ``_init_pending``, ``_init_state``, ``_lease_awaiting_grant``,
``_lease_awaiting_release``, ``_lease_pending_riders``, ``_lease_release_waiters``,
``_lease_replacement_subscribes``, ``_pending_requests``, ``_stderr_task``,
``_stdout_task``, ``_warned_slow_ids``, ``quarantined``.

Instance fields read: ``_apps_tasks``, ``_inbox_lock``, ``_init_done_event``,
``_last_ping_response_mono``, ``_shutdown_lock``, ``_stderr_tail``, ``_stub_inboxes``,
``launch_argv``, ``pool_key``, ``process``, ``refcount``, ``reports_inflight``, ``start_id``,
``stdin``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import TYPE_CHECKING, Any, Mapping, Optional

from kiro_crew import platform_compat
from kiro_crew.constants import SUBAGENT_TIMEOUT_SECS
from kiro_crew.mcp_gateway import resolve_once as _resolve_once
from kiro_crew.mcp_gateway.backend_leases import _RESOURCES_SUBSCRIBE_METHOD
from kiro_crew.mcp_gateway.backend_log import logger
from kiro_crew.mcp_gateway.backend_mcp_apps import _APPS_STUB_SENTINEL
from kiro_crew.mcp_gateway.backend_stubs import _EVENTS_STREAM_METHOD
from kiro_crew.mcp_gateway.backend_wire import (
    _STDERR_TAIL_LINES,
    BackendGone,
    _PendingRequest,
    _write_json_line,
)
from kiro_crew.process_identity import failure_name, with_kill_failure
from kiro_crew.sel import SecurityEventLog

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway.backend import Backend


# Reserved JSON-RPC id for gateway-internal liveness pings.
# A positive integer well inside the JSON-RPC safe-integer range (2**53-1) so
# backends that round-trip ids through a float Number type cannot truncate it,
# and trivially distinct from forwarded request ids which are
# ``"gw-<pid>-<n>"`` strings. Responses bearing this id are swallowed in
# :meth:`Backend._route_backend_line` and never delivered to a stub.
HEARTBEAT_PING_ID = 0x6D63_6862  # 1835100258 ("mchb")

# An in-flight request is considered *potentially* wedged if outstanding longer
# than this. However, shared backends (kirocrew-core) host legitimately long
# tools: ``wait`` (60-1800s) and ``spawn_sub_agents`` (blocking). A backend is
# only recycled when BOTH the oldest pending request exceeds this age AND the
# backend has not responded to a heartbeat ping within PING_STALE_SECS — a
# backend that answers pings is slow, not wedged.
#
# Exceeding this threshold alone must not force an immediate recycle: that
# would kill a high-refcount kirocrew-core backend that is still answering
# fresh pings.
HEARTBEAT_TIMEOUT_SECS = 300.0

# A backend's ping response is considered stale if no ping response has arrived
# within 2.5x the gatewayd heartbeat sweep interval (60s). This ensures at
# least 2 full sweep cycles pass before concluding the backend is unresponsive.
PING_STALE_SECS = 150.0

# Absolute ceiling: recycle regardless of ping freshness. Protects against a
# pathological case where the tool itself is stuck but the MCP server's read
# loop still services ping requests.
#
# It has to sit ABOVE the longest LEGITIMATE in-flight request, or it stops
# being a wedge detector and becomes a deadline: a blocking ``spawn_sub_agents``
# is in flight for as long as its slowest member runs, so a ceiling at or below
# the subagent deadline recycles the backend under a caller whose work is
# healthy, reporting ``backend gone`` while the subagent keeps running detached
# and its result is stranded. The subagent deadline is therefore the binding
# term (``wait``'s 1800s max is well under it), plus a 5-minute margin. An
# operator who raises ``agent.subagent_timeout_secs`` past the default re-opens
# that gap; the load-time clamp bounds how far.
HARD_WEDGE_CEILING_SECS = float(SUBAGENT_TIMEOUT_SECS + 300)

# The ceiling for a backend that REPORTS its in-flight progress
# (``mcp_shared.INFLIGHT_CAPABILITY_KEY``): every call that legitimately runs
# for a long time there is deferred and refreshes its own age every
# ``INFLIGHT_REPORT_SECS``, so an age this old on such a backend is a call that
# stopped progressing -- a worker call hung for a quarter of an hour, which no
# shipped tool does on purpose (the longest synchronous one bounds itself at
# 210s). Recycling then is the self-heal the 3h ceiling above cannot give.
PROGRESS_WEDGE_CEILING_SECS = 900.0

# How long the warning that names a backend's own exit waits for the rest of
# its stderr. The pipe closes with the process but not in step with stdout, so
# the last lines, where a traceback names its cause, can still be unread when
# the death is seen. Bounded because a forked child can hold the pipe open.
_STDERR_DRAIN_WAIT_SECS = 0.5

# Pause between drains of an exited root's tree. A failure after shutdown's timeout
# schedules no retry, so the stop can outlast that timeout by one pause and one pass.
_EXITED_TREE_RETRY_SECS = 0.05


def _is_heartbeat_id(msg_id: Any) -> bool:
    """True if ``msg_id`` is the reserved heartbeat ping id (int or its
    string form, since some backends stringify response ids)."""
    return msg_id == HEARTBEAT_PING_ID or str(msg_id) == str(HEARTBEAT_PING_ID)


#: The newer MCP protocol's change stream: a client keeps this one request open
#: for its whole session, so neither its age nor its abandonment is tool work.
_LISTEN_METHOD = "subscriptions/listen"
#: The requests that are streams, not work: never aged, waited for or recycled on.
_STREAM_METHODS = frozenset({_LISTEN_METHOD, _EVENTS_STREAM_METHOD})

#: Requests a departing stub may abandon without the backend being recycled:
#: a ping and the read-only listings run no tool work, so there is nothing a
#: best-effort cancel could fail to stop. The newer MCP protocol's
#: ``server/discover`` handshake and ``subscriptions/listen`` stream are the
#: same kind: a client and backend that negotiate that protocol keep a listen
#: open for the whole session, so every disconnect leaves one in flight.
#: ``initialize`` is not listed because it is never pending under a stub's own
#: uuid: the upstream handshake is forwarded under the ``__init__`` sentinel.
#: See ``has_recyclable_in_flight``.
_RECYCLE_EXEMPT_METHODS = frozenset(
    {
        "ping",
        "tools/list",
        "prompts/list",
        "resources/list",
        "resources/templates/list",
        "server/discover",
        *_STREAM_METHODS,
    }
)


def has_recyclable_in_flight(pending: Mapping[str, Any], stub_uuid: str) -> bool:
    """Whether ``stub_uuid`` owns in-flight work that justifies a recycle.

    ``pending`` is a backend's ``_pending_requests``. Scope B kills a backend
    whose last stub left with work in flight, because the cancel notification
    is best-effort and abandoned tool work must not keep running. A ping or a
    listing request has no such work: killing the backend for one throws away
    a backend that just finished starting, and the client's retry pays a fresh
    spawn behind every other queued backend. Those requests are
    cancelled like any other, but the backend stays pooled for the retry.
    """
    return any(
        getattr(p, "stub_uuid", None) == stub_uuid
        and getattr(p, "method", "") not in _RECYCLE_EXEMPT_METHODS
        for p in pending.values()
    )


async def _report_backend_exit(self: Backend, reason: str) -> None:
    """Record ``reason`` for a death the backend reached on its own, answer every
    waiter with it, and name the death once at WARNING with the last lines the
    server wrote to its stderr.

    ``_pump_stderr`` logs each stderr line only at DEBUG, and every reason the
    gateway can build from the process alone is a return code or a closed pipe,
    so without this line a dead backend leaves no cause behind at the daemon's
    log level. These places see the process go while no reason is recorded and
    the gateway is not ending it (``_gateway_ending``): the stdout pump's end;
    the heartbeat's reaped check; ``shutdown`` finding the process already
    reaped, which is how an eviction meets a backend whose stdout a helper it
    spawned keeps open; and the first-``initialize`` deadline and the respawn
    prime's timeout finding it reaped, as when the server dies inside the
    handshake while such a helper holds its stdout. A death the gateway causes
    records its reason first, or comes after ``_gateway_ending`` is set, and is
    not named.

    The tail is ``agent_sdk.published_stderr_tail`` of the kept lines, the SDK's
    rule for a child's stderr tail, judged by ``acp.stderr_tail.safe_stderr_tail``:
    the lines are judged joined and with the breaks removed, so a secret wrapped
    across lines is seen whole, and the tail is withheld whole when either
    spelling holds a secret. Otherwise every kept line is logged, so the ring's
    bound (``_STDERR_TAIL_LINES`` lines of at most ``_STDERR_TAIL_LINE_MAX``
    characters) bounds the line. It goes to the daemon's log only, never into
    ``_dead_reason``: the ``backend gone`` error carrying that reason is sent to
    every stub attached to a pooled backend, and what the server printed can hold
    another session's request.
    """
    self._dead_reason = reason
    try:
        # Every waiter is answered first: a teardown can cancel the wait below,
        # as ``shutdown`` does when it cancels the stdout pump running this.
        await self._broadcast_backend_gone(reason)
        task = self._stderr_task
        if task is not None and not task.done():
            await asyncio.wait({task}, timeout=_STDERR_DRAIN_WAIT_SECS)
    finally:
        # Function-local, so this owner binds no SDK name the facade would then
        # have to mirror.
        from kiro_crew.agent_sdk import published_stderr_tail

        # Written even when cancelled: this is the only line that names the death.
        logger.warning(
            "backend pid=%s pool=%s gone: %s; last stderr: %s %s",
            self.pid,
            self.pool_key.human_readable(),
            reason,
            published_stderr_tail(self._stderr_tail, " | ", _STDERR_TAIL_LINES) or "none",
            self.lifecycle_fields(
                "backend_gone",
                "process_exit" if self.process.returncode is not None else "transport_closed",
            ),
        )


async def _broadcast_backend_gone(self: Backend, reason: str) -> None:
    """Send a synthetic JSON-RPC error to every attached stub before
    closing. Preserves the existing correlation between in-flight ids
    and stubs: each pending request gets its own error reply.
    """
    from kiro_crew.mcp_gateway import (
        backend_caller_scope as _scope_hooks,  # lazy: the facade binds no new name
    )

    # Idempotent: reachable near-simultaneously from the stdout-pump
    # finally, _heartbeat_once, _fail_oversize_request and the init-fail
    # paths. Without this guard each invocation snapshots pending/init and
    # double-delivers error replies to every stub. The check+set has no
    # await between the two statements, so it is atomic on the event loop.
    if self._gone_broadcast:
        return
    self._gone_broadcast = True
    # The backend is terminal from here, so the first-handshake timer has
    # nothing left to close. Disarming is a no-op when the deadline itself
    # drove this broadcast.
    self._cancel_init_deadline()
    # Fast-fail any in-flight prime_initialize() waiter. If the backend
    # dies mid-handshake (stdout EOF before it answered initialize),
    # neither _on_upstream_initialize nor _fail_init fires, so a
    # transparent-respawn primer awaiting _init_done_event would otherwise
    # block for the full timeout before raising BackendGone. Mark init
    # failed and wake the waiter immediately.
    if self._init_state == "in_flight":
        self._init_state = "failed"
        self._dead_reason = self._dead_reason or reason
        self._init_done_event.set()
    # Serialized calls never written to the server get no error: each stub's
    # connection takes them back and runs them once on the replacement. Staged
    # before the first await below: a stub whose next frame meets this backend
    # gone respawns at once, and finds only what is staged by then.
    unsent = _scope_hooks.hold_unsent(self)
    kept = {
        fid
        for fid, pending in list(self._pending_requests.items())
        if fid in unsent and _scope_hooks.keep_for_resend(self, pending.stub_uuid, unsent[fid])
    }
    async with self._inbox_lock:
        inboxes = dict(self._stub_inboxes)
    from kiro_crew.edition_locks import runtime_fabric_on  # noqa: PLC0415 -- no name to mirror

    fabric = runtime_fabric_on()
    if fabric:
        left: set[str] = set()  # stubs whose connect goes to the next daemon
    for fid, pending in list(self._pending_requests.items()):
        if pending.stub_uuid == _APPS_STUB_SENTINEL:
            # Wake a parked ui:// fetch immediately so its coroutine falls
            # back to delivering the original response rather than blocking
            # for the full resources/read timeout after the backend died.
            fut = pending.apps_future
            if fut is not None and not fut.done():
                fut.set_exception(BackendGone(f"backend gone: {reason}"))
            continue
        if fabric:
            from kiro_crew.mcp_gateway import gatewayd_fabric  # noqa: PLC0415 -- on only

            asked = "initialize" if pending.stub_uuid == "__init__" else pending.method
            if gatewayd_fabric.leaves_to_next_daemon(asked):
                init = pending.stub_uuid == "__init__"
                left.update([u for u, _ in self._init_pending] if init else [pending.stub_uuid])
                continue
        if pending.stub_uuid == "__init__":
            # Each queued initialize waiter gets its own rejection so
            # the originating stub sees an error against its own id.
            for stub_uuid, original_id in self._init_pending:
                inbox = inboxes.get(stub_uuid)
                if inbox is None:
                    continue
                err = {
                    "jsonrpc": "2.0",
                    "id": original_id,
                    "error": {"code": -32000, "message": f"backend gone: {reason}"},
                }
                await self._enqueue_to_stub(
                    stub_uuid,
                    inbox,
                    (json.dumps(err, separators=(",", ":")) + "\n").encode("utf-8"),
                )
            continue
        inbox = inboxes.get(pending.stub_uuid)
        if inbox is None:
            continue
        if fid in kept:
            continue
        err = {
            "jsonrpc": "2.0",
            "id": pending.original_id,
            "error": {"code": -32000, "message": f"backend gone: {reason}"},
        }
        await self._enqueue_to_stub(
            pending.stub_uuid,
            inbox,
            (json.dumps(err, separators=(",", ":")) + "\n").encode("utf-8"),
        )
    if fabric and left and all(task.done() for task in self._apps_tasks):
        # An empty payload closes the connection, behind the errors above; else the stop's
        # drain waits its full bound for answers that cannot come. An app fetch still open
        # has a real result to deliver, so then the drain ends the connection.
        for stub_uuid in left & inboxes.keys():
            await self._enqueue_to_stub(stub_uuid, inboxes[stub_uuid], b"")
    # Preserve replay-target URIs BEFORE the clear: an in-flight replay
    # is the only record of its URI (routing commits on grant), and this
    # backend dying is exactly the case where the grant never arrives.
    # The next respawn's ``resource_subscription_uris`` capture reads
    # these; a rekey-evicted replay has ``replay_stub == ""`` and is
    # correctly NOT preserved (the old owner's URI must not follow the
    # rekeyed stub).
    for pending in self._pending_requests.values():
        if (
            pending.replay_stub
            and pending.method == _RESOURCES_SUBSCRIBE_METHOD
            and pending.resource_uri
        ):
            self._gone_replay_uris.setdefault(pending.replay_stub, set()).add(pending.resource_uri)
    self._pending_requests.clear()
    _scope_hooks.wake_resenders(self)
    self._init_pending.clear()
    # Parked lease work is NOT in ``_pending_requests``: a rider waiting
    # on an in-flight grant, a replacement subscribe parked behind a
    # release, and an unsubscribe waiting on a release verdict each hold
    # a client request id that only a backend response would settle —
    # and no response is coming. Answer each with the same synthetic
    # error so no client id hangs forever (a replay parking carries no
    # id and drops silently), then clear the lease coordination state:
    # it gates writes onto a wire that is gone. The routing
    # table ``_resource_subscriptions`` is deliberately KEPT — the
    # transparent respawn reads it to replay live subscriptions onto the
    # replacement backend. A full-inbox detach during these replies can
    # re-enter teardown paths; the tables were already cleared above the
    # replies, so re-entry finds them empty.
    parked: list[tuple[str, Any]] = []
    for table in (
        self._lease_pending_riders,
        self._lease_replacement_subscribes,
        self._lease_release_waiters,
    ):
        for entries in table.values():
            parked.extend(entries)
        table.clear()
    self._lease_awaiting_grant.clear()
    self._lease_awaiting_release.clear()
    for parked_uuid, parked_id in parked:
        if parked_id is None:
            continue
        inbox = inboxes.get(parked_uuid)
        if inbox is None:
            continue
        err = {
            "jsonrpc": "2.0",
            "id": parked_id,
            "error": {"code": -32000, "message": f"backend gone: {reason}"},
        }
        await self._enqueue_to_stub(
            parked_uuid,
            inbox,
            (json.dumps(err, separators=(",", ":")) + "\n").encode("utf-8"),
        )


async def _heartbeat_once(self: Backend, now: float) -> str:
    """Classify backend liveness for one heartbeat tick and recover a
    wedged backend in place.

    Returns one of:

    * ``"gone"``   -- the OS has already reaped the subprocess
      (``process.returncode is not None``), a liveness ping write hit
      a broken pipe, or a backend with nothing in flight has a closing
      stdin. Marked dead; every request still waiting gets a synthetic
      error via :meth:`_broadcast_backend_gone`.
    * ``"idle"``   -- no stubs attached (``refcount == 0``). LEFT ALONE:
      the idle-sweep owns eviction of these on its own timer. Recycling
      idle-but-healthy backends here would over-reap them, killing
      backends the idle sweep keeps.
    * ``"wedged"`` -- a stub is attached AND BOTH: (1) an in-flight request
      exceeds :data:`HEARTBEAT_TIMEOUT_SECS`, AND (2) no ping response has
      arrived within :data:`PING_STALE_SECS` (backend unresponsive). OR the
      hard ceiling :data:`HARD_WEDGE_CEILING_SECS` is exceeded regardless
      of ping freshness. Shared backends (kirocrew-core) host long tools
      like ``wait`` (60-1800s) and ``spawn_sub_agents``; recycling them on
      request age alone kills healthy-but-slow backends.
    * ``"alive"``  -- everything else. While a request is in flight a
      best-effort JSON-RPC ``ping`` is written under the reserved
      :data:`HEARTBEAT_PING_ID`; the response is swallowed in
      :meth:`_route_backend_line`. A failed ping write (broken pipe) is
      itself a liveness failure and downgrades to ``"gone"``. A backend
      with nothing in flight and an open stdin is sent nothing.
    """
    # 1. Process already reaped by the OS.
    if self.process.returncode is not None:
        reason = self._dead_reason
        if reason is None:
            reason = f"process exited rc={self.process.returncode}"
            if self._gateway_ending:
                # The gateway is ending the process: its own death.
                self._dead_reason = reason
            else:
                await self._report_backend_exit(reason)
        await self._broadcast_backend_gone(reason)
        return "gone"

    # 2. No consumers -- leave idle backends to the idle-sweep.
    if self.refcount == 0:
        return "idle"

    # 3. Wedge detection: two-condition rule + hard ceiling.
    oldest_age = 0.0
    oldest_any_age = 0.0
    oldest_fid: Optional[str] = None
    oldest_pending: Optional[_PendingRequest] = None
    for fid, pending in self._pending_requests.items():
        # A request the backend reported as still progressing is aged from
        # that report: a parked ``wait`` is old, not stuck. "Reported" is
        # the stamp being set, not it being the later of the two: a
        # monotonic clock can read small (Windows counts from boot), so a
        # start stamp can legitimately be below an unset 0.0.
        since_ms = pending.t_progress_ms or pending.t_start_ms
        age = now - (since_ms / 1000.0)
        # The backend answers a cancelled call with no response, so its
        # slot ages forever: it must not reach the hard ceiling on a
        # healthy backend, but it still says a request is outstanding, so
        # with pings also stopped the two-condition rule recycles as it
        # would for any other old request. It stays in the table for
        # attribution and the last-stub recycle (Scope B). An open listen is
        # skipped the same way: it is the stream a client keeps for its
        # whole session, not work that can get stuck.
        oldest_any_age = max(oldest_any_age, age)
        if pending.cancelled or pending.method in _STREAM_METHODS:
            continue
        if age > oldest_age:
            oldest_age = age
            oldest_fid = fid
            oldest_pending = pending

    if self._pending_requests and oldest_any_age >= HEARTBEAT_TIMEOUT_SECS:
        ping_age = now - self._last_ping_response_mono
        ping_stale = ping_age >= PING_STALE_SECS

        # Hard ceiling: recycle regardless of ping freshness (pathological).
        # A backend that reports progress has refreshed every healthy
        # long call's age above (parked and still-queued calls alike), so
        # it is held to the short ceiling.
        ceiling = PROGRESS_WEDGE_CEILING_SECS if self.reports_inflight else HARD_WEDGE_CEILING_SECS
        if oldest_age >= ceiling:
            self._dead_reason = (
                f"wedged: in-flight request outstanding {oldest_age:.1f}s "
                f">= {ceiling:.0f}s hard ceiling "
                f"(ping_age={ping_age:.1f}s)"
            )
            logger.warning(
                "backend pid=%s pool=%s %s; recycling %s",
                self.pid,
                self.pool_key.human_readable(),
                self._dead_reason,
                self.lifecycle_fields("backend_gone", "deadline"),
            )
            await self._broadcast_backend_gone(self._dead_reason)
            return "wedged"

        # Two-condition: old request + stale ping -> wedged
        if ping_stale:
            self._dead_reason = (
                f"wedged: in-flight request outstanding {oldest_any_age:.1f}s "
                f">= {HEARTBEAT_TIMEOUT_SECS:.0f}s timeout AND "
                f"ping stale {ping_age:.1f}s >= {PING_STALE_SECS:.0f}s"
            )
            logger.warning(
                "backend pid=%s pool=%s %s; recycling %s",
                self.pid,
                self.pool_key.human_readable(),
                self._dead_reason,
                self.lifecycle_fields("backend_gone", "deadline"),
            )
            await self._broadcast_backend_gone(self._dead_reason)
            return "wedged"

        # Old request + fresh pings: backend responsive but tool slow.
        # Log once per request id, don't recycle. The skipped entries can be
        # the only old ones, so the warned request must be old itself.
        if (
            oldest_fid
            and oldest_age >= HEARTBEAT_TIMEOUT_SECS
            and oldest_fid not in self._warned_slow_ids
        ):
            self._warned_slow_ids.add(oldest_fid)
            logger.warning(
                "slow in-flight request %.1fs (method=%s, stub=%s, fid=%s) "
                "but backend pid=%s responsive (ping_age=%.1fs); not recycling",
                oldest_age,
                oldest_pending.method if oldest_pending else "?",
                oldest_pending.stub_uuid if oldest_pending else "?",
                oldest_fid,
                self.pid,
                ping_age,
            )

    # Prune warned ids for completed requests
    if self._warned_slow_ids:
        self._warned_slow_ids &= set(self._pending_requests.keys())

    # 4. Alive: probe with a reserved-id ping, only while a request is in
    # flight (the wedge rule above reads the reply only then). An idle backend
    # gets no traffic: a server that answers an expired sign-in by starting a
    # new one would otherwise do it on every sweep. A closed stdin is read off
    # the transport, with nothing written.
    if not self._pending_requests:
        if self.stdin.is_closing():
            self._dead_reason = "heartbeat found stdin closed"
            await self._broadcast_backend_gone(self._dead_reason)
            return "gone"
        return "alive"
    try:
        await _write_json_line(
            self.stdin,
            {"jsonrpc": "2.0", "id": HEARTBEAT_PING_ID, "method": "ping"},
        )
    except (BrokenPipeError, ConnectionResetError) as exc:
        self._dead_reason = f"heartbeat ping write failed: {exc}"
        await self._broadcast_backend_gone(self._dead_reason)
        return "gone"
    return "alive"


async def _cancel_background_tasks(self: Backend) -> None:
    """Cancel and await the stdout + stderr pump tasks.

    The stderr pump must be awaited on shutdown; left fire-and-forget it
    keeps running and leaks its stderr pipe fd whenever the
    process outlives SIGKILL — across LRU-eviction churn this exhausts fds.
    """
    # Disarmed rather than awaited: teardown is reachable from inside the
    # deadline's own coroutine (it calls shutdown), and awaiting the
    # current task would deadlock. _cancel_init_deadline skips that case.
    self._cancel_init_deadline()
    for attr in ("_stdout_task", "_stderr_task"):
        task = getattr(self, attr)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            setattr(self, attr, None)


async def _wait_root_exit(process: asyncio.subprocess.Process, timeout: float) -> None:
    """Wait for the root's return code; ``asyncio.TimeoutError`` if there is none in time.

    ``process.wait()`` alone can also wait for the pipes, which a helper may hold open.
    So on POSIX no kill by pid follows for a root that has exited: its pid may be a
    stranger's by then. On Windows such a helper must reach the tree kill.
    """
    if platform_compat.IS_WINDOWS:
        await asyncio.wait_for(process.wait(), timeout=timeout)
        return
    deadline = time.monotonic() + timeout
    waiter = asyncio.ensure_future(process.wait())
    try:
        while process.returncode is None and not waiter.done():
            left = deadline - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError
            await asyncio.wait({waiter}, timeout=min(left, _EXITED_TREE_RETRY_SECS))
        if process.returncode is None:
            waiter.result()
    finally:
        waiter.cancel()


def _exited_root_group(backend: Backend) -> Optional[int]:
    """The POSIX process group *backend*'s exited root left members in, else None.

    ``spawn_backend`` starts the root in a session of its own, so its pid is the
    group's id, and the kernel does not reuse a pid while a group carries it. A live
    process under the reaped root's pid therefore means the group emptied and the
    number is someone else's now. ``start_id`` is not asked for: a launcher that
    exits at once can be reaped before the spawn reads one. A group of zombies
    only, which a container whose init reaps nothing keeps, is empty.

    On Linux a standing group is read from all of /proc, so a coroutine calls this,
    and :func:`_kill_exited_group`, through ``asyncio.to_thread``.
    """
    if platform_compat.IS_WINDOWS or backend.process.returncode is None:
        return None
    pid = backend.process.pid
    if platform_compat.pid_exists(pid):
        return None
    for _scan in range(2):  # one scan misses a server whose launcher forks it and exits meanwhile
        if not platform_compat.pgroup_exists(pid):
            return None
        # None off Linux, where pgroup_exists has already told zombies apart.
        if platform_compat.linux_pgroup_members(pid) != {}:
            return pid
    return None


def _kill_exited_group(backend: Backend) -> bool:
    """SIGKILL and audit what *backend*'s exited root left in its group.

    The group's number is never signalled: once the group empties, the kernel may
    give it to a stranger between any check and a ``killpg``. The members are found
    by the ``KIROCREW_SPAWN_INSTANCE`` of this spawn, and each is signalled through
    a pidfd alone (``signal_orphaned_spawn_group``). That vouch is Linux-only; on
    other hosts, and for a member that dropped the token or whose pidfd is refused,
    nothing is signalled and the kill is audited as failed.

    True when a signal was sent and nothing is left running.
    """
    pgid = _exited_root_group(backend)
    if pgid is None:
        return False
    killed: dict[int, Optional[str]] = {}
    for _pass in range(2):  # the kill's own scan can miss a handed-over server too
        vouched, signalled = _resolve_once._kill_group_until_empty(
            pgid, backend.backend_generation_id, pinned_only=True
        )
        killed.update(signalled)
        left = _exited_root_group(backend) is not None
        if vouched or not left:
            break
    if not killed and not left:
        return False  # emptied since the check
    failure = "members not vouched for, or not stopped, were left running" if left else ""
    logger.warning(
        "backend pid=%s exited and left processes in its group: %s",
        pgid,
        failure or "killed",
    )
    try:
        SecurityEventLog().log_api_access(
            caller="gatewayd",
            operation="mcp-gateway.backend-exited-group-kill",
            outcome="failed" if left else "killed",
            source="gateway",
            resources=f"pgid={pgid} server={backend.pool_key.server_name}",
            error=failure,
        )
    except Exception:  # pragma: no cover — audit must never break teardown
        logger.debug("SEL audit for exited backend group kill failed", exc_info=True)
    return not left


async def _end_exited_group(backend: Backend, deadline: float) -> None:
    """Give what the exited root left until *deadline*, then SIGKILL it.

    The caller has closed stdin: a wrapped server that inherited it leaves on the EOF.
    """
    if await asyncio.to_thread(_exited_root_group, backend) is None:
        return
    while time.monotonic() < deadline:
        await asyncio.sleep(_EXITED_TREE_RETRY_SECS)
        if await asyncio.to_thread(_exited_root_group, backend) is None:
            return
    await asyncio.to_thread(_kill_exited_group, backend)


async def recycle_if_idle(self: Backend) -> bool:
    """Kill this backend if refcount == 0 (Scope B fallback).

    The kill is immediate; the *respawn* is lazy — the next pool
    ``get_or_create`` for this key sees a dead entry and spawns fresh.
    Returns True if the backend was killed. Called after cancel
    notifications when the last stub disconnects and the backend may
    still be executing cancelled work (race window before backend
    processes the cancel notification).
    """
    if self.refcount > 0:
        # Co-tenants still attached — quarantine instead of killing
        self.quarantined = True
        logger.info(
            "backend pid=%s quarantined: has %d remaining co-tenants, " "will recycle when drained",
            self.pid,
            self.refcount,
        )
        return False
    if self.process.returncode is not None and not platform_compat.IS_WINDOWS:
        # The root is gone, but the server it wrapped or a helper may still run the
        # cancelled work. The death stays the backend's own, so no reason is
        # recorded here: whoever sees it next names it. Only here is there an await
        # before the kill: a live backend could gain a stub during one.
        with contextlib.suppress(Exception):
            self.stdin.close()
        return await asyncio.to_thread(_kill_exited_group, self)
    # No consumers left — hard kill the backend process
    if self.is_alive:
        pid = self.process.pid
        # Tree-scoped kill via platform_compat, not os.killpg/os.getpgid:
        # those names do not exist on Windows, and the old `except
        # (ProcessLookupError, OSError)` here did NOT catch the resulting
        # AttributeError, so this raised out of recycle_if_idle instead of
        # degrading. Windows also ignores spawn's start_new_session=True
        # (it is `unused_start_new_session` in CPython's Windows
        # _execute_child), so there is no process group there to signal at
        # all — kill_process_tree covers both (killpg / taskkill /T) and
        # already enforces the pid <= 1, pgid <= 1 and own-process-group
        # refusals this call site would otherwise hand-roll.
        # The _async variant is mandatory from a coroutine: the Windows branch
        # spawns taskkill with a 5s timeout, which would stall the daemon's
        # loop. On POSIX it dispatches inline to the sync helper, so
        # os.killpg/os.getpgid monkeypatching still intercepts.
        recycled = True
        # What the fallback below could not do, named for the record and the
        # audit -- never swallowed. A refused or failed signal here left the
        # process alive while the audit said ``killed``: the same suppressed-
        # failure shape the sub-agent and cron reapers record as ``failed``.
        kill_failed: str | None = None
        # Marked before the kill: the Windows kill yields (taskkill runs in an
        # executor), so the stdout pump can see the death before the reason
        # below is recorded.
        self._gateway_ending = True
        try:
            await platform_compat.kill_process_tree_async(pid, platform_compat.SIGKILL)
        except ValueError:
            # Refused pid (non-int, or <= 1 which is a killpg broadcast).
            recycled = False
            self._gateway_ending = False
        except (ProcessLookupError, PermissionError, OSError):
            # Tree already gone or not signalable — fall back to a
            # pid-scoped kill, as this call site did before.
            try:
                await platform_compat.kill_pid_async(pid, platform_compat.SIGKILL)
            except ProcessLookupError:
                # Gone before the signal landed: that IS the kill.
                pass
            except (PermissionError, OSError, ValueError) as exc:
                kill_failed = failure_name(exc)
        if recycled:
            self._dead_reason = "recycled after last stub detached with in-flight work"
            if kill_failed is None:
                logger.info(
                    "backend pid=%s recycled (killed): last stub detached with " "in-flight work",
                    pid,
                )
            else:
                # The pool drops the backend either way (no consumer is left
                # to serve); the reason it carries and the audit row say the
                # process was NOT killed, in the two supervisors' spelling.
                self._dead_reason = with_kill_failure(self._dead_reason, kill_failed)
                logger.warning(
                    "backend pid=%s recycled but its process was not killed: %s",
                    pid,
                    kill_failed,
                )
            try:
                _warn_wsl_survivor(self.process.pid, self.launch_argv)
            except Exception:  # a log line must never cut a stop short
                logger.debug("wsl survivor warning failed", exc_info=True)
            # SEL audit: SIGKILLing a pooled backend is a security-relevant
            # action — record it in the HMAC-chained event log regardless
            # of which path (abort frame or plain disconnect) got us here.
            try:
                SecurityEventLog().log_api_access(
                    caller="gatewayd",
                    operation="mcp-gateway.backend-recycle-kill",
                    # Never ``killed`` for a process the signal left alive.
                    outcome="killed" if kill_failed is None else "failed",
                    source="gateway",
                    resources=f"pid={pid} server={self.pool_key.server_name}",
                    error=self._dead_reason,
                )
            except Exception:  # pragma: no cover — audit must never break recycle
                logger.debug("SEL audit for backend recycle kill failed", exc_info=True)
            return True
    return False


def _wsl_distribution(argv: tuple[str, ...]) -> str:
    """The distribution ``wsl.exe``'s own options pick (``-d``, ``--distribution-id``,
    ``--system``), else ``""`` for the default one.

    Reading stops at ``--``, ``-e``, ``--exec`` or the first bare word: past those
    the args are the Linux command's, whose ``-d`` is not a distribution.
    """
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg in ("-d", "--distribution"):
            return argv[i + 1] if i + 1 < len(argv) else ""
        if arg == "--distribution-id":
            return f"id {argv[i + 1]}" if i + 1 < len(argv) else ""
        if arg == "--system":
            return "system"
        if arg in ("-u", "--user", "--cd", "--shell-type"):
            i += 2
        elif arg.startswith("-") and arg not in ("--", "-e", "--exec"):
            i += 1
        else:
            return ""
    return ""


def _warn_wsl_survivor(pid: int, argv: tuple[str, ...]) -> None:
    """Say that a stop aimed at a ``wsl.exe`` backend may have left its Linux server running.

    The Linux server runs under the distribution's init, so ``taskkill /T`` and
    ``TerminateProcess`` never reach it: a server that ignores stdin EOF and
    SIGHUP keeps running. The gateway holds no Linux-side handle to end it. The
    args are left out of the line: they can carry a credential.
    """
    # Same test as ``doctor_deadpath._runs_in_wsl``, spelled here: that module is not
    # loaded in the daemon, and a late import after the kill can raise mid-stop. No
    # ``ntpath`` import either: the facade re-exports this module's bindings.
    name = argv[0].replace("\\", "/").rsplit("/", 1)[-1] if argv else ""
    if name.casefold().removesuffix(".exe") != "wsl":
        return
    logger.warning(
        "backend pid=%s was a wsl.exe launch (distribution=%s): the stop acted on the "
        "Windows launcher, so a Linux server that ignores stdin EOF and SIGHUP may "
        "still be running inside the distribution",
        pid,
        _wsl_distribution(argv) or "default",
    )


async def shutdown(self: Backend, timeout: float = 5.0) -> None:
    """Close stdin, wait for the process to exit, escalate to SIGKILL
    after ``timeout`` seconds. What an exited root left in its process group
    gets the same EOF, deadline and SIGKILL. Idempotent and safe to call from
    multiple call-sites concurrently (``_shutdown_lock``).
    """
    async with self._shutdown_lock:
        if self.process.returncode is not None:
            try:
                if self._dead_reason is None and not self._gateway_ending:
                    # Reaped while nothing saw it go, as when a helper the
                    # server spawned keeps its stdout open: the backend's own
                    # death. An eviction drops the backend right after this,
                    # before the heartbeat could name it.
                    await self._report_backend_exit(f"exit rc={self.process.returncode}")
                if not platform_compat.IS_WINDOWS:
                    # Group or not: a server in its own session may read this stdin.
                    with contextlib.suppress(Exception):
                        self.stdin.close()
                    await _end_exited_group(self, time.monotonic() + timeout)
                if platform_compat.IS_WINDOWS and self.start_id is not None:
                    # Windows has no process group to outlive the root, so the
                    # children it left (npx's cmd.exe and node) are reached only
                    # from the root's process object, which asyncio still holds
                    # while they keep a pipe open. Pinned to start_id, so a
                    # reused pid is never signalled. POSIX: _end_exited_group.
                    deadline = time.monotonic() + timeout
                    while True:
                        try:
                            drained = await asyncio.to_thread(
                                platform_compat.kill_process_tree_pinned,
                                self.process.pid,
                                self.start_id,
                                platform_compat.SIGKILL,
                            )
                        except (OSError, ValueError) as exc:
                            # OSError: a tree the drain could not confirm gone;
                            # ValueError: one of its pid or handle checks refused.
                            # A failed pass keeps its pinned handles, so the next
                            # call on this identity resumes from them.
                            failure = str(exc)
                        else:
                            # False with no pin pending: an unverified root, left
                            # untouched. With one: retiring its tracking raised.
                            if drained or not platform_compat.windows_tree_cleanup_pending(
                                self.process.pid, self.start_id
                            ):
                                break
                            failure = "the tree ended but retiring its tracking failed"
                        if time.monotonic() >= deadline:
                            logger.warning(
                                "backend pid=%s exited; cleaning up the processes it left "
                                "did not complete: %s",
                                self.process.pid,
                                failure,
                            )
                            break
                        await asyncio.sleep(_EXITED_TREE_RETRY_SECS)
            finally:
                await self._cancel_background_tasks()
            return
        # Marked before stdin closes, and kept when this is cancelled: the
        # server exits on that EOF whether or not anything still waits here.
        self._gateway_ending = True
        deadline = time.monotonic() + timeout
        try:
            self.stdin.close()
        except Exception:  # pragma: no cover — stdin may already be closed
            pass
        try:
            await _wait_root_exit(self.process, timeout)
        except asyncio.TimeoutError:
            logger.warning(
                "backend pid=%s did not exit within %.1fs after stdin close; "
                "escalating to SIGKILL %s",
                self.process.pid,
                timeout,
                self.lifecycle_fields("forced_exit", "deadline"),
            )
            # Kill the whole process TREE, not just the launcher PID:
            # on POSIX spawn uses start_new_session=True, so the backend is
            # a session/group leader with worker children, and
            # process.kill() SIGKILLs only the launcher, reparenting its
            # workers to init where they leak under LRU-eviction churn.
            # Via platform_compat rather than os.killpg(os.getpgid(...)):
            # neither name exists on Windows, and the except clause below
            # does not catch AttributeError — so on Windows this raised out
            # of shutdown() and the process.kill() fallback never ran,
            # leaving the backend alive. The _async variant is required
            # (test_mcp_gateway_backend_coverage_process_lifecycle.py::
            # test_timeout_escalates_to_tree_kill awaits it; Windows
            # taskkill would otherwise block this loop).
            try:
                await platform_compat.kill_process_tree_async(
                    self.process.pid, platform_compat.SIGKILL
                )
            except (ProcessLookupError, PermissionError, OSError, ValueError):
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
            try:
                _warn_wsl_survivor(self.process.pid, self.launch_argv)
            except Exception:  # a log line must never cut a stop short
                logger.debug("wsl survivor warning failed", exc_info=True)
            try:
                await _wait_root_exit(self.process, 2.0)
            except asyncio.TimeoutError:
                logger.error(
                    "backend pid=%s survived SIGKILL (uninterruptible sleep?)",
                    self.process.pid,
                )
        await _end_exited_group(self, deadline)
        await self._cancel_background_tasks()
        if self._dead_reason is None:
            self._dead_reason = f"shutdown rc={self.process.returncode}"
    # Deliberately NO temp sweep here: the launcher's exit is not proof
    # its process TREE is gone (a wrapper launcher exits while its server
    # child lives on and keeps using the dir). The single deletion
    # authority is backend_tmp.sweep_all_backend_tmp, which requires the
    # recorded owner to be dead AND the directory to be idle.
