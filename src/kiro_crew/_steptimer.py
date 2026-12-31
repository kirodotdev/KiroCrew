"""Throwaway measurement: time each ``asyncio.to_thread`` step of one route, per request.

Active only when ``KC_STEP_LOG`` names a file. Each line is JSON:
``{"req": n, "step": name, "wait_ms": queue wait, "run_ms": time in the thread}``,
plus one ``TOTAL`` line per request. Never on main.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
import json
import os
import threading
import time

_PATH = os.environ.get("KC_STEP_LOG")
_REQ: contextvars.ContextVar[int] = contextvars.ContextVar("kc_step_req", default=-1)
_SEQ = itertools.count()
_LOCK = threading.Lock()


def _write(row: dict) -> None:
    if not _PATH:
        return
    with _LOCK, open(_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


async def _timed_to_thread(func, /, *args, **kwargs):
    name = getattr(func, "__qualname__", None) or getattr(func, "__name__", repr(func))
    queued = time.perf_counter()
    spent = {}

    def run():
        t0 = time.perf_counter()
        spent["wait"] = t0 - queued
        try:
            return func(*args, **kwargs)
        finally:
            spent["run"] = time.perf_counter() - t0

    if _REQ.get() < 0:
        return await _REAL_TO_THREAD(func, *args, **kwargs)
    try:
        return await _REAL_TO_THREAD(run)
    finally:
        _write(
            {
                "req": _REQ.get(),
                "step": name,
                "wait_ms": round(spent.get("wait", 0) * 1000, 2),
                "run_ms": round(spent.get("run", 0) * 1000, 2),
            }
        )


_REAL_TO_THREAD = asyncio.to_thread
if _PATH:
    asyncio.to_thread = _timed_to_thread  # type: ignore[assignment]


def wrap(handler):
    """Time *handler* whole, and tag every step it runs with one request number."""
    if not _PATH:
        return handler

    async def timed(request):
        token = _REQ.set(next(_SEQ))
        t0 = time.perf_counter()
        try:
            return await handler(request)
        finally:
            _write({"req": _REQ.get(), "step": "TOTAL", "wait_ms": 0, "run_ms": round((time.perf_counter() - t0) * 1000, 2)})
            _REQ.reset(token)

    timed.__name__ = handler.__name__
    timed.__qualname__ = handler.__qualname__
    timed.__module__ = handler.__module__
    return timed
