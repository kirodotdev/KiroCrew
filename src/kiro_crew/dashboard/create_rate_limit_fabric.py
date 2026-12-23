"""The runtime fabric's create windows (:mod:`kiro_crew.dashboard.create_rate_limit`),
loaded only with the switch on: the session-create budget is the
``dashboard.session_create_rate`` setting (``0`` turns the window off), and a create
past the window waits for its place instead of being refused, up to
:data:`TOOL_CALL_WAIT_SECS` for one a tool call waits on.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from contextvars import ContextVar
from typing import Awaitable, Callable

from kiro_crew.dashboard.create_rate_limit import (
    _BUDGETS,
    MAX_SESSION_CREATES_PER_WINDOW,
    SESSION_CREATE,
    WINDOW_SECS,
    _buckets,
    _lock,
    allow_create,
    has_create_budget,
)
from kiro_crew.validation_parts.input_bounds import KIRO_CLI_MCP_TIMEOUT_MS


def budget(verb: str, default: int) -> int:
    """*verb*'s creates per window: the setting for a session create, else *default*."""
    return session_create_budget() if verb == SESSION_CREATE else default


def session_create_budget() -> int:
    """Session creates one caller may make per window; ``0`` means no window.

    ``dashboard.session_create_rate``, read from the config watcher's snapshot
    when one is armed and through the loader's cache otherwise, so a saved change
    applies to the next create. An unreadable config keeps
    :data:`MAX_SESSION_CREATES_PER_WINDOW`.
    """
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        snap = live.snapshot()
        raw = (snap if snap is not None else KiroCrewConfig.load()).dashboard.session_create_rate
    except Exception:  # noqa: BLE001 -- an unreadable config keeps the default
        return MAX_SESSION_CREATES_PER_WINDOW
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return MAX_SESSION_CREATES_PER_WINDOW
    return raw


def _next_free_at(verb: str, caller_key: str) -> float:
    """When *caller_key*'s oldest create in the window ages out (monotonic seconds)."""
    with _lock:
        bucket = _buckets.get((verb, caller_key))
        return (bucket[0] + WINDOW_SECS) if bucket else 0.0


#: The shortest wait between two looks at a full window.
_WAIT_STEP_SECS = 0.01
#: The longest one: a place a refused create gives back is taken within it.
_RECHECK_SECS = 1.0


class _Fifo:
    """One caller's FIFO and how many creates hold or wait on it."""

    __slots__ = ("lock", "count")

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.count = 0


#: One FIFO per caller for creates waiting on the window, so they are admitted in
#: the order they arrived. Keyed by loop as well as caller: an asyncio lock belongs
#: to the loop that first waits on it. An entry is dropped when its count is zero,
#: not when its lock is free: ``release`` frees it before the woken waiter takes it.
_waiters: dict[tuple[int, str, str], _Fifo] = {}
#: The window time the last :func:`wait_for_create` in this context appended, else None.
TOOK: "ContextVar[float | None]" = ContextVar("kiro_crew_create_took", default=None)


#: The most seconds :func:`wait_for_create` waits in this context, else no bound: set by
#: the ``session_create`` route, whose caller is a tool call the harness ends.
WAIT_AT_MOST: "ContextVar[float | None]" = ContextVar("kiro_crew_create_wait", default=None)
#: What that route waits: half of one MCP call, so the create and its reply fit the rest
#: and no session opens after its caller stopped listening.
TOOL_CALL_WAIT_SECS = KIRO_CLI_MCP_TIMEOUT_MS / 1000 / 2


def place_in_time(
    verb: str, caller_key: str, *, clock: Callable[[], float] = time.monotonic
) -> bool:
    """Whether *caller_key* has a place now or by the end of :data:`WAIT_AT_MOST`."""
    at_most = WAIT_AT_MOST.get()
    if at_most is None or has_create_budget(verb, caller_key, now=clock()):
        return True
    return _next_free_at(verb, caller_key) <= clock() + at_most


async def wait_for_create(
    verb: str,
    caller_key: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> bool:
    """Spend one of *caller_key*'s creates, waiting for the window instead of refusing.

    A create past the window waits, in arrival order, until the oldest create in
    the window ages out, so a runaway loop is slowed to the window's rate and an
    honest burst is never refused. The wait holds no session and no slot: nothing
    has been allocated yet. False for what :func:`allow_create` fails closed on (an
    unknown verb or an empty key), which no wait can change, and at once when the
    place would free later than :data:`WAIT_AT_MOST` allows.

    shortcut: the waiters are a per-caller FIFO, not a place in the gateway's
    model-turn queue; a create waits behind its own caller's creates only.
    """
    if verb not in _BUDGETS or not caller_key:
        return False
    at_most = WAIT_AT_MOST.get()
    give_up = math.inf if at_most is None else clock() + at_most
    if not place_in_time(verb, caller_key, clock=clock):
        return False  # not queued behind one that may wait longer (a workflow's)
    key = (id(asyncio.get_running_loop()), verb, caller_key)
    fifo = _waiters.setdefault(key, _Fifo())
    fifo.count += 1
    try:
        try:
            left = None if give_up == math.inf else at_most
            await asyncio.wait_for(fifo.lock.acquire(), left)
        except asyncio.TimeoutError:
            return False
        try:
            TOOK.set(None)
            while True:
                now = clock()
                if now > give_up:
                    return False
                with _lock:  # places at *now*; a window pass never drops one that new
                    held = _buckets.get((verb, caller_key), deque()).count(now)
                if allow_create(verb, caller_key, now=now):
                    break
                # The window counts a create made exactly WINDOW_SECS ago, so the
                # place frees just after that instant.
                free_in = _next_free_at(verb, caller_key) - clock()
                if clock() + free_in > give_up:
                    return False
                await sleep(min(_RECHECK_SECS, max(_WAIT_STEP_SECS, free_in)))
            with _lock:  # the window off appends nothing: then this call took no place
                took = _buckets.get((verb, caller_key), deque()).count(now) > held
                TOOK.set(now if took else None)
            return True
        finally:
            fifo.lock.release()
    finally:
        fifo.count -= 1
        if fifo.count == 0 and _waiters.get(key) is fifo:
            del _waiters[key]
