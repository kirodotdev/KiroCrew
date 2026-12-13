"""``kirocrew.crew_log.writer.buffered`` must count the entries a hung write still holds.

The gauge is documented as "the backlog number that distinguishes a stale board from a
wedged disk". It read ``WriterStats.buffered`` alone, and the writer takes a unit's whole
backlog OUT of the buffer when a pass claims it. So while one write hangs (a stalled
network home, a held file), every entry behind it in that batch is unwritten and the
gauge reads 0 -- the same blind spot the writer's own shutdown report was fixed for
(``test_crew_log_writer.py::test_a_bounded_shutdown_counts_the_batch_the_writer_already_claimed``).

Counts only: entries submitted, entries the gauge reports. The hung write waits on an
event the test sets; every wait is bounded by ``FALLBACK_TIMEOUT_SECS``.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import emit_runtime
from kiro_crew.crew_log.writer import CrewLogWriter, WriteJob, WriterLimits
from kiro_crew.metrics import crew_log_health as health
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

UNIT = "s-buffered-gauge"
BACKLOG = 40


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    handle = lg.CrewLog.create(lg.KIND_SESSION, UNIT, owner="default", agent="kirocrew")
    yield {UNIT: handle}


def _on_loop(fn):
    """Submit from a running loop, where the writer never writes inline."""

    async def _run():
        return fn()

    return asyncio.run(_run())


def test_the_gauge_counts_a_claimed_batch_behind_a_hung_write(home, monkeypatch):
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-buffered")
    writer = CrewLogWriter(
        home.get,
        executor=lambda: pool,
        limits=WriterLimits(batch_deadline_seconds=0.0),
        logger=logging.getLogger("test.buffered"),
    )
    monkeypatch.setattr(emit_runtime, "_writer_instance", writer)
    entered = threading.Event()
    release = threading.Event()
    gate = threading.Event()
    written: list[int] = []

    def _job(n: int) -> WriteJob:
        def run() -> None:
            if n == 0:
                entered.set()
                release.wait(FALLBACK_TIMEOUT_SECS)  # the hung write
            written.append(n)

        return WriteJob.append(run, f"step {n}")

    # The one lane is busy until the whole backlog is queued, so one pass claims it all.
    pool.submit(gate.wait, FALLBACK_TIMEOUT_SECS)
    try:
        _on_loop(lambda: [writer.submit(UNIT, _job(n)) for n in range(BACKLOG)])
        assert health.read_writer_buffered() == BACKLOG  # all buffered, nothing claimed yet
        gate.set()
        assert entered.wait(FALLBACK_TIMEOUT_SECS), "the writer never claimed the backlog"
        stats = writer.stats()
        # The writer itself knows: 0 buffered, BACKLOG - 1 claimed and unattempted.
        assert (stats.buffered, stats.claimed) == (0, BACKLOG - 1)
        # The gauge must not read "nothing held" while the entries behind the hung one wait.
        assert health.read_writer_buffered() == BACKLOG - 1
    finally:
        gate.set()
        release.set()
        assert writer.flush(timeout=FALLBACK_TIMEOUT_SECS)
        pool.shutdown(wait=True, cancel_futures=True)
    assert sorted(written) == list(range(BACKLOG))
    assert health.read_writer_buffered() == 0
