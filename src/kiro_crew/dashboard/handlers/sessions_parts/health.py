"""``GET /api/sessions/health``: which sessions are stalled, waiting, recovering or queued.

Holds the process's one cached verdict, its refresh gate and its single-flight lock.
:func:`refresh_session_health` is shared by the route and the refresh loop in
``dashboard/ws.py``; the verdict itself is computed in ``dashboard/session_health.py``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from aiohttp import web

from kiro_crew.dashboard.handlers._shared import guard_owner_surface_routes
from kiro_crew.loop_lock import LoopBoundLock

# The family logs under the facade's name, which log filters and caplog assertions key on.
logger = logging.getLogger("kiro_crew.dashboard.handlers.sessions")

_health_cache: dict[str, Any] = {}
_health_cache_ts: float = 0.0
_health_lock = LoopBoundLock()
_HEALTH_REFRESH_SECS = 15


def _empty_health_payload() -> dict[str, Any]:
    """The payload shape when nothing has been computed yet (or the compute failed)."""
    return {
        "stalled": {},
        "slots": {},
        "waiting": [],
        "recovering": [],
        "queued": {"available": False, "count": 0, "oldest_wait_secs": 0.0, "by_state": {}},
        "effective_caps": {},
        "degrade_reason": None,
        "counts": {"running": 0, "queued": 0, "waiting": 0, "recovering": 0, "stalled": 0},
    }


async def refresh_session_health(state: Any) -> dict[str, Any]:
    """Recompute the cached session-health verdict, and signal a change.

    The one owner of both the cache and :data:`session_health.SESSION_HEALTH_EVENT`.
    ``GET /api/sessions/health`` calls it to serve a request; the WS driver
    (``dashboard/ws.py``) calls it on a timer so a verdict that moves with the
    CLOCK -- a turn crossing the stall threshold, a queue draining -- is noticed
    while nobody is polling. Both share the ``_HEALTH_REFRESH_SECS`` gate and the
    single-flight lock, so N callers still cost at most one computation per
    interval.

    Returns the cached payload. Never raises: a failed computation logs, marks the
    attempt so it is not retried per request, and leaves the previous value (or
    the empty shape) in place.

    Must be awaited ON the loop: the state snapshot walks live slot objects and
    the signal touches WebSocket clients.
    """
    global _health_cache, _health_cache_ts
    now = time.monotonic()
    if now - _health_cache_ts > _HEALTH_REFRESH_SECS:
        async with _health_lock:
            # Re-check after acquiring lock (another request may have refreshed)
            if time.monotonic() - _health_cache_ts > _HEALTH_REFRESH_SECS:
                try:
                    from kiro_crew.dashboard import session_health

                    # ``state`` is a MagicMock in much of the suite: a missing
                    # ``state`` yields an empty snapshot, and a store that is not
                    # a real TaskStore fails its first read inside the
                    # computation and reads as "unavailable" -- never an error.
                    taskq = getattr(getattr(state, "subagents", None), "_taskq", None)
                    snapshot = session_health.snapshot_state(state)
                    computed = await asyncio.to_thread(
                        session_health.compute_session_health,
                        None,
                        taskq=taskq,
                        monitor=None,
                        snapshot=snapshot,
                    )
                    _health_cache = computed
                    _health_cache_ts = time.monotonic()
                    # Back on the loop: publish only when the VERDICT moved, so a
                    # subscriber that cannot read this endpoint still learns when
                    # to refresh what it can read. Signal only -- no session data.
                    session_health.publish_health_change(state, computed)
                except Exception:
                    logger.warning("session_health computation failed", exc_info=True)
                    _health_cache_ts = time.monotonic()
    payload = _empty_health_payload()
    if isinstance(_health_cache, dict):
        payload.update(_health_cache)
    return payload


async def api_sessions_health(request: web.Request) -> web.Response:
    """GET /api/sessions/health — structured session health.

    ``{stalled, slots, waiting, recovering, queued, effective_caps,
    degrade_reason, counts, ...}`` from task rows + slot state + ACP handle
    liveness (``dashboard/session_health.py``); the log scan is a secondary
    evidence source only. ``stalled`` keeps its pre-structured shape
    (``{slot_key: {reason, since_ts, ...}}``) so an older client still reads it.

    The slot snapshot is taken ON the loop (it walks live slot objects), the
    classification, store read and log tail run off it. Cached for
    ``_HEALTH_REFRESH_SECS`` so a busy dashboard cannot turn this into a
    per-request SQLite + file scan. The computation itself lives in
    :func:`refresh_session_health`, shared with the WS refresh driver.
    """
    state = request.app.get("state") if hasattr(request.app, "get") else None
    return web.json_response(await refresh_session_health(state))


guard_owner_surface_routes(
    globals(),
    prefix="api_session",
    member_scoped=frozenset(),
)
