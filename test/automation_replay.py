"""Replay helper (tests only): what today's cron service fires from a store over N days.

Event-routing plan, Phase 0 (§3.3 "Replay"). A later phase moves scheduling onto a
new core; its gate is that the new core fires the same jobs at the same times as
today's code for the same store. This helper gives TODAY's answer by running the
product itself on a virtual clock, not a model of it: :func:`replay_crons` loads a
copy of a ``crons.json`` with a real ``CronService`` (its own store read, legacy
migrations and per-record isolation), then repeatedly moves the clock by the delay
the service's own timer arms (``_effective_delay``, at most its 30 s poll) and runs
one real timer tick (``_on_timer``): the due test, the run claim, ``_execute``,
``close_run`` and the result merge are the service's. The job callback stands for
the gateway: it records the fire and succeeds at once. Runs take no virtual time,
since concurrent runs would otherwise share one clock; how a run's length moves the
next one is pinned by ``test_char_cron_interval_anchor.py``. The jitter wait is
skipped (``_sleep_out_jitter``), so rows are nominal due times. *host_timezone*
stands in for the source machine's zone, for jobs that follow their host.

It works on a private copy, so the caller's file is never written; the service's
history and audit rows land in the per-test data home. A store the service refuses,
or a window with more fires than :data:`MAX_FIRES`, raises :class:`ReplayError`
instead of answering in part. AutoNudge is not replayed here: its restart and cycle
rules are pinned on the real service by ``test_char_autonudge_defer_timeline.py``
and ``test_char_stores_read_in_place.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import shutil
import sys
import tempfile
import time as _real_time
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

#: Most fires one replay may produce across every job.
MAX_FIRES = 50_000
#: Zero-delay ticks that run nothing, in a row, before the replay calls the timer stuck.
MAX_STALLED_TICKS = 1_000


class ReplayError(Exception):
    """The replay cannot give a complete answer for this input."""


@dataclass(frozen=True, order=True)
class Fire:
    """One fire: when, which source, which job, and what kind of schedule."""

    ts: float
    source: str
    subject_id: str
    kind: str


def _check_window(start: float, end: float) -> None:
    if not (math.isfinite(start) and math.isfinite(end)) or end < start:
        raise ReplayError(f"the window [{start!r}, {end!r}) is not a forward range")


@contextlib.contextmanager
def _pinned_host_zone(host_tz_mod: Any, zone: str) -> Iterator[None]:
    """Answer the source host's zone where a ``local`` job asks for the host's.

    Without it a job that follows its host (``timezone: local``, or no zone and no
    configured default) would run in the zone of the machine doing the replay.
    """
    if not zone:
        yield
        return
    with (
        mock.patch.object(host_tz_mod, "published_host_timezone", lambda: zone),
        mock.patch.object(host_tz_mod, "refresh_host_timezone", lambda: zone),
    ):
        yield


@contextlib.contextmanager
def _virtual_time(clock: Any, prefixes: tuple[str, ...]) -> Iterator[None]:
    """Point every loaded module under *prefixes* that holds the ``time`` module at *clock*."""
    stand_in = clock.as_time_module()
    with contextlib.ExitStack() as stack:
        for name, module in list(sys.modules.items()):
            if not isinstance(module, types.ModuleType) or not name.startswith(prefixes):
                continue
            if getattr(module, "time", None) is _real_time:
                stack.enter_context(mock.patch.object(module, "time", stand_in))
        yield


async def replay_crons_async(
    store_copy: Path, start: float, end: float, *, host_timezone: str = ""
) -> list[Fire]:
    """:func:`replay_crons` for a caller already on an event loop."""
    _check_window(start, end)
    if not store_copy.is_file():
        raise ReplayError(f"no cron store at {store_copy}")
    import kiro_crew.cron as cron_mod
    from kiro_crew import host_timezone as host_tz_mod
    from kiro_crew.cron import CronJob, CronService
    from kiro_crew.cron_service.schedule import is_local_timezone, is_valid_timezone
    from kiro_crew.cron_service.store import _CRONS_FILE
    from kiro_crew.testing.clock import ManualClock

    if host_timezone and (is_local_timezone(host_timezone) or not is_valid_timezone(host_timezone)):
        # ``local`` is a job's "follow the host" setting, not a zone a host can have.
        raise ReplayError(f"host timezone {host_timezone!r} is not an IANA zone name")

    fires: list[Fire] = []
    clock = ManualClock(start=start)

    async def on_job(job: CronJob) -> None:
        fires.append(Fire(clock.time(), "cron", job.id, job.schedule.kind))
        job.last_status, job.last_error = "ok", ""

    async def no_jitter_wait(_seconds: float) -> None:
        return None

    admitted = types.SimpleNamespace(admitted=True, reason="")
    with tempfile.TemporaryDirectory() as private:
        target = Path(private) / _CRONS_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(store_copy, target)
        with (
            _virtual_time(clock, ("kiro_crew.cron",)),
            mock.patch.object(cron_mod, "_sleep_out_jitter", no_jitter_wait),
            mock.patch.object(cron_mod, "admission_check", lambda *a, **k: admitted),
            _pinned_host_zone(host_tz_mod, host_timezone),
        ):
            svc = CronService(base_dir=Path(private), on_job=on_job)
            await svc.start()
            try:
                svc._arm_timer = lambda: None  # type: ignore[method-assign]
                timer, svc._timer_task = svc._timer_task, None
                if timer is not None:
                    timer.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await timer
                # Routing part ``scheduler`` on: the armed wait is a deadline on the
                # shared clock instead of a task. The replay drives the timer itself.
                shared_clock = getattr(svc, "deadline_clock", None)
                if shared_clock is not None:
                    from kiro_crew.cron_service.service.wake_timer import CRON_TIMER_ID

                    shared_clock.cancel(CRON_TIMER_ID)
                if svc._load_failed:
                    raise ReplayError("the cron service cannot read this store")
                stalled = 0
                while True:
                    # The delay the service's own timer arms (capped at its 30 s poll).
                    delay = svc._effective_delay()
                    if clock.time() + delay >= end:
                        break
                    clock.advance(max(delay, 0.0))
                    before = len(fires)
                    await svc._on_timer()
                    for claim in list(svc._claims.values()):
                        if claim.task is not None:
                            await claim.task
                    if len(fires) > MAX_FIRES:
                        raise ReplayError(
                            f"more than {MAX_FIRES} fires in the window; replay a shorter one"
                        )
                    # A zero-delay tick that ran nothing did not move the clock.
                    stalled = stalled + 1 if delay <= 0 and len(fires) == before else 0
                    if stalled > MAX_STALLED_TICKS:
                        raise ReplayError("the cron timer stopped advancing the clock")
            finally:
                await svc.stop()
    return sorted(f for f in fires if f.ts < end)


def replay_crons(
    store_copy: Path, start: float, end: float, *, host_timezone: str = ""
) -> list[Fire]:
    """The fires the real cron service makes from the store at *store_copy* in ``[start, end)``.

    *host_timezone* is the source machine's zone, for the jobs that follow their host;
    empty leaves them on the zone of the machine doing the replay.
    """
    return asyncio.run(replay_crons_async(store_copy, start, end, host_timezone=host_timezone))
