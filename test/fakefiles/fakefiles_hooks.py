"""Fault injection and an injectable clock for the fake backup target.

A hook is plain data the fake consults at named points, so a test states "die after 2
packs" or "write while the copy is paused" without patching the fake.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone


class SimulatedKill(BaseException):
    """Stands in for SIGKILL inside one process: nothing after the raise runs.

    A ``BaseException`` so no ``except Exception`` in the code under test can swallow it.
    """


class FixedClock:
    """A clock a test moves by hand; the fake reads it for leases and the daily window."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, **delta: float) -> None:
        self._now += timedelta(**delta)

    def set(self, when: datetime) -> None:
        self._now = when


@dataclass
class FaultHooks:
    """What a test wants to go wrong, and what it wants to observe."""

    #: Raise :class:`SimulatedKill` once this many packs have landed (T8).
    kill_after_n_packs: int | None = None
    #: Named points at which :meth:`crash_point` raises :class:`SimulatedKill` (T27).
    crash_between_steps: set[str] = field(default_factory=set)
    #: ``point -> callback``, run when the code under test reaches that point (T12).
    interleave_writer: dict[str, Callable[[], None]] = field(default_factory=dict)
    #: Mutations that make the contract test go red; each names a defect the test must catch.
    skip_sha256_check: bool = False
    refuse_open_run_begin: bool = False

    def crash_point(self, name: str) -> None:
        if name in self.crash_between_steps:
            raise SimulatedKill(name)

    def pause_point(self, name: str) -> None:
        callback = self.interleave_writer.get(name)
        if callback is not None:
            callback()
