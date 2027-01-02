"""Watch many parked agent asks with one long-poll, so their poll gap stays flat.

A parked ``ask_question`` (or browser card) that held one step-pool thread for a
whole ``ASK_WAIT_SLICE_SECS`` long-poll per step would put ``ceil(parked / 8) * 5``
seconds between two polls of one card on 8 threads: 40 s at 64 parked, 626 s at
1000. That gap is how long a person's answer waits, and past the dashboard's
120 s grace the card of a live call is withdrawn.

Here a dispatch loop keeps one :class:`AskWatch`. A parked call whose
:meth:`DeferredTool.watch` returns a handle is not stepped while it is watched:
the loop names it in one ``POST /api/agent-ask/watch`` that waits one slice for
any named card to end. A card that ended (or the gateway does not know) is woken,
and its own next step reads it at once (``peek``) on its own route, as its own
caller, so who may read an outcome is decided where it was before. One request
covers up to :data:`WATCH_CHUNK` cards and at most :data:`WATCH_JOBS` run at once,
so every parked card is polled every slice and an answer reaches its call within
about one slice, at any depth up to the parked table's bound.

A handle also asks for its own step every ``keepalive_secs``, which pings the
session keepalive the tool-stall watchdog reads; a quick peek, no slice held.
When a watch request fails (the route is missing, the gateway restarts) the loop
stops watching for :data:`WATCH_OFF_SECS`, logged once, and each call peeks its own
card once a slice instead: no step holds a thread for a slice, so the gap stays
about one slice at any depth and the backlog of a failure drains at once.
"""

from __future__ import annotations

import concurrent.futures
import logging
import time
from typing import Any, Callable

from kiro_crew.mcp_caller import set_current_caller, set_current_tenant_nonce

logger = logging.getLogger(__name__)

#: Cards one watch request names: the gateway route's own bound.
WATCH_CHUNK = 4096
#: Watch requests in flight at once, each holding one step-pool thread for a slice.
#: The pool reserves no thread for the quick steps; what they wait behind is
#: measured in ``test_mcp_ask_watch.py`` with the pool's other long steps running.
WATCH_JOBS = 4
#: How long the loop steps watched calls itself after a watch request fails.
WATCH_OFF_SECS = 30.0


def with_identity(entry: Any, fn: Callable[[], Any]) -> Any:
    """``fn()`` with *entry*'s caller identity installed, as its own step has it."""
    set_current_caller(entry.caller_ctx)
    set_current_tenant_nonce(entry.tenant_nonce)
    try:
        return fn()
    finally:
        set_current_caller(None)
        set_current_tenant_nonce("")


class AskWatch:
    """One dispatch loop's watched calls. Loop-local: no module state."""

    def __init__(
        self,
        *,
        rank: Callable[[Any], int],
        wake: Callable[[Any], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._rank = rank
        self._wake = wake
        self._clock = clock
        #: In-flight request -> the ``(table key, ask id, handle)`` rows it names.
        self._jobs: dict[concurrent.futures.Future, list[tuple[str, str, Any]]] = {}
        #: Keys some in-flight request names.
        self._watched: set[str] = set()
        #: Covered this tick and not yet named: key -> (ticket, handle, rank).
        self._waiting: dict[str, tuple[dict[str, str], Any, int]] = {}
        self._off_until = 0.0

    def covers(self, key: str, entry: Any) -> bool:
        """Whether *entry* waits on a watch instead of its own step this tick.

        While watching is off the call peeks its card once a slice on its own
        (``peek``, spaced by its ``next_due``); otherwise
        the call's ``watch_ticket`` sets ``peek``.
        """
        handle = entry.deferred.watch()
        if handle is None:
            return False
        if key in self._watched:
            return True
        if self._clock() < self._off_until:
            handle.peek = True
            return False
        ticket = with_identity(entry, handle.watch_ticket)
        if ticket is None:
            return False
        self._waiting[key] = (ticket, handle, self._rank(entry))
        return True

    def service(self, table: dict[str, Any], pool: Any) -> None:
        """Harvest finished watch requests, wake what ended, start new ones.
        Run after every :meth:`covers` of the tick."""
        for fut in [f for f in self._jobs if f.done()]:
            rows = self._jobs.pop(fut)
            self._watched.difference_update(row[0] for row in rows)
            try:
                reply = fut.result()
            except Exception:  # noqa: BLE001 - a failed watch only turns watching off
                reply = None
            if not isinstance(reply, dict) or not isinstance(reply.get("ready"), list):
                if self._clock() >= self._off_until:
                    # Once per off period; the reply's text is the gateway's and is
                    # not logged, only what kind of failure it was.
                    logger.warning(
                        "ask watch failed (%s) for %d card(s); each polls itself for %.0f s",
                        "no reply" if reply is None else "refused",
                        len(rows),
                        WATCH_OFF_SECS,
                    )
                self._off_until = self._clock() + WATCH_OFF_SECS
                continue
            ended = set(reply["ready"]) | set(reply.get("missing") or ())
            for key, ask_id, handle in rows:
                if ask_id in ended and key in table:
                    handle.wake()
        waiting = [(k, v) for k, v in self._waiting.items() if k in table]
        self._waiting.clear()
        if pool is None or self._clock() < self._off_until:
            return
        for start in range(0, len(waiting), WATCH_CHUNK):
            if len(self._jobs) >= WATCH_JOBS:
                break
            chunk = waiting[start : start + WATCH_CHUNK]
            handle = chunk[0][1][1]
            fut = pool.submit(
                handle.watch_many, [v[0] for _k, v in chunk], rank=min(v[2] for _k, v in chunk)
            )
            self._jobs[fut] = [(k, v[0]["ask_id"], v[1]) for k, v in chunk]
            self._watched.update(k for k, _v in chunk)
            fut.add_done_callback(self._wake)
