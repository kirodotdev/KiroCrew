"""A job the writer puts back in its unit's bucket keeps its place: ahead of every later job.

One test per path that puts a job back: a follow-on whose carrier lookup is given up on
alone (``writer_failures._given_up_alone``), a follow-on dropped with its batch, a follow-on
refused mid-pass, and a follow-on a job queues for its own unit, on the writer's pass and
under an inline claim (``CrewLogWriter._run_continuing``). Each lands two goal snapshots, the
first one submitted first, and asserts they reach the log in that order: the other order is
a projection showing the older goal.

Every writer here has NO executor: its passes run inside ``flush`` on the test's thread,
paced by an injected clock whose ``sleep`` moves it, and its log is a list. So the whole
retry schedule runs without waiting on a real clock, and the answer is the same on any host:
the flush budget is spent on that clock too.
"""

from __future__ import annotations

import asyncio
import errno
import logging
from collections.abc import Callable
from typing import Any

import pytest

from kiro_crew import crew_log as lg
from kiro_crew.crew_log.late_writes import CarrierUnreadable
from kiro_crew.crew_log.writer import (
    DEFAULT_LIMITS,
    CrewLogWriter,
    WarningBudget,
    WriteJob,
    WriterLimits,
)
from kiro_crew.testing.wait import default_timeout

UNIT = "acp-order-0001"
LOGGER = "kiro_crew.crew_log.writer"
FIRST = ("goal", "first")
SECOND = ("goal", "second")


class _Clock:
    """A monotonic clock that moves only when slept on."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(0.0, seconds)


class _Log:
    """The unit's log as a list: the writer appends only its own loss markers through it."""

    def __init__(self, written: "list[tuple[str, Any]]") -> None:
        self._written = written

    def append(self, entry_type: str, data: dict, **kwargs: Any) -> None:
        self._written.append((entry_type, data))


@pytest.fixture
def written() -> "list[tuple[str, Any]]":
    return []


@pytest.fixture
def writer(written) -> CrewLogWriter:
    clock = _Clock()
    logger = logging.getLogger(LOGGER)
    return CrewLogWriter(
        lambda unit: _Log(written),
        clock=clock,
        sleep=clock.sleep,
        limits=WriterLimits(),
        warnings=WarningBudget(logger, clock=clock),
        logger=logger,
    )


def _lands(written: "list[tuple[str, Any]]", entry: "tuple[str, str]") -> Callable[[], None]:
    return lambda: written.append(entry)


def _on_loop(fn: Callable[[], Any]) -> Any:
    """Run *fn* on a running event loop, where the writer queues a job and never writes it."""

    async def _run() -> Any:
        return fn()

    return asyncio.run(_run())


def test_a_follow_on_given_up_on_alone_lands_ahead_of_the_job_retained_behind_it(writer, written):
    """The first snapshot's lookup fails until its attempts are spent; the second waits."""
    tries = {"n": 0}

    def _first() -> None:
        tries["n"] += 1
        if tries["n"] <= DEFAULT_LIMITS.max_write_attempts:
            raise CarrierUnreadable("the store listing could not be read")
        written.append(FIRST)

    writer.submit(UNIT, WriteJob.follow_on(_first, "the first goal snapshot"))
    writer.submit(UNIT, WriteJob.follow_on(_lands(written, SECOND), "the second goal snapshot"))
    assert writer.flush(timeout=default_timeout())

    assert written == [FIRST, SECOND], "the requeued first snapshot landed behind the second"
    assert tries["n"] == DEFAULT_LIMITS.max_write_attempts + 1
    assert writer.stats().dropped == 0


def test_a_follow_on_dropped_with_its_batch_lands_ahead_of_a_job_queued_behind_it(writer, written):
    """The second snapshot is queued while the first one's last attempt runs."""
    tries = {"n": 0}

    def _first() -> None:
        tries["n"] += 1
        if tries["n"] == DEFAULT_LIMITS.max_write_attempts:
            _on_loop(
                lambda: writer.submit(
                    UNIT, WriteJob.append(_lands(written, SECOND), "the second goal snapshot")
                )
            )
        if tries["n"] <= DEFAULT_LIMITS.max_write_attempts:
            raise OSError(errno.EIO, "Input/output error")
        written.append(FIRST)

    writer.submit(UNIT, WriteJob.follow_on(_first, "the first goal snapshot"))
    assert writer.flush(timeout=default_timeout())

    assert written == [FIRST, SECOND], "the requeued first snapshot landed behind the second"
    assert writer.stats().dropped == 0


def test_a_follow_on_refused_mid_pass_lands_ahead_of_the_rest_of_its_batch(writer, written):
    """Refused once, its copy lands before the job the pass would have written next."""
    tries = {"n": 0}

    def _first() -> None:
        tries["n"] += 1
        if tries["n"] == 1:
            raise lg.CrewLogError("refused", code=lg.CODE_BAD_DATA)
        written.append(FIRST)

    writer.submit(UNIT, WriteJob.follow_on(_first, "the first goal snapshot"))
    writer.submit(UNIT, WriteJob.append(_lands(written, SECOND), "the second goal snapshot"))
    assert writer.flush(timeout=default_timeout())

    assert written == [FIRST, SECOND], "the refused first snapshot's copy landed behind the second"
    assert tries["n"] == 2


def test_a_follow_on_a_job_queues_for_its_own_unit_lands_where_the_job_was(writer, written):
    """A late write moving itself onto its slot's lane queues its entry for its own unit."""

    def _first() -> None:
        writer.submit(UNIT, WriteJob.follow_on(_lands(written, FIRST), "the first, moved"))

    writer.submit(UNIT, WriteJob.follow_on(_first, "the first goal snapshot"))
    writer.submit(UNIT, WriteJob.follow_on(_lands(written, SECOND), "the second goal snapshot"))
    assert writer.flush(timeout=default_timeout())

    assert written == [FIRST, SECOND], "the moved first snapshot landed behind the second"


def test_a_follow_on_an_inline_job_queues_for_its_own_unit_lands_ahead_of_a_later_job(
    writer, written
):
    """Under an inline claim, a job queued for the unit meanwhile still waits for it."""

    def _first() -> None:
        _on_loop(
            lambda: writer.submit(
                UNIT, WriteJob.append(_lands(written, SECOND), "the second goal snapshot")
            )
        )
        writer.submit(UNIT, WriteJob.follow_on(_lands(written, FIRST), "the first, moved"))

    assert writer.submit(UNIT, WriteJob.append(_first, "the first goal snapshot"))
    assert written == [], "the control: the inline job queued both and wrote neither"
    assert writer.flush(timeout=default_timeout())

    assert written == [FIRST, SECOND], "the moved first snapshot landed behind the second"
