"""Probe only (never merged): per-phase wall and thread CPU of one search, and counts."""

from __future__ import annotations

import time

#: Phase -> ms (wall), and phase + ".cpu" -> ms (thread CPU), for the current call.
PROBE: dict[str, float] = {}
#: Name -> count for the current call.
COUNTS: dict[str, int] = {}
#: Name -> any JSON value for the current call (probe step 2: memo bytes, result keys).
EXTRA: dict[str, object] = {}


def now() -> tuple[float, float]:
    return time.perf_counter(), time.thread_time()


def mark(name: str, start: tuple[float, float]) -> None:
    wall, cpu = now()
    PROBE[name] = PROBE.get(name, 0.0) + (wall - start[0]) * 1e3
    PROBE[name + ".cpu"] = PROBE.get(name + ".cpu", 0.0) + (cpu - start[1]) * 1e3


def count(name: str, n: int = 1) -> None:
    COUNTS[name] = COUNTS.get(name, 0) + n
