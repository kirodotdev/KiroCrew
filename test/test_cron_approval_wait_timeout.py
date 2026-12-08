"""A cron run its deadline ends while a call waits for approval reads as timed out.

The interactive approver answered ``False`` when its wait was cancelled, so the run's
own deadline let the turn go on as if the call were refused, and its row read "none
of 1 tool call(s) ran". The cron sites pass ``on_host_decision``, so the cancelled
wait raises, and ``fields.approval_wait_marker`` names the waiting call, which
``_execute_with_timeout`` puts in the timeout line.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator
from unittest.mock import patch

import pytest

from kiro_crew import cron as cron_seams
from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.cron_service.fields import _AWAITING_TITLE_CAP, approval_wait_marker
from kiro_crew.testing.wait import finished


def _job(**overrides: object) -> CronJob:
    fields: dict[str, object] = dict(
        id="aw1",
        name="approval-wait",
        message="Run the command sleep 300 and then say done.",
        schedule=CronSchedule(kind="every", every_secs=3600),
    )
    fields.update(overrides)
    return CronJob(**fields)  # type: ignore[arg-type]


def _call(title: str = "sleep 300") -> SimpleNamespace:
    return SimpleNamespace(title=title, request_id="r1")


class _UnansweredApprover:
    """Waits for an answer nobody gives, and raises its cancellation.

    The shape of ``DashboardState.request_approval`` for a caller that passes
    ``on_host_decision``, as both cron sites do.
    """

    def __init__(self) -> None:
        self.waiting = asyncio.Event()

    async def __call__(self, _event: object) -> bool:
        self.waiting.set()
        await asyncio.Event().wait()
        return True


@contextlib.contextmanager
def _no_allowances() -> Iterator[None]:
    """The run's deadline is its own ``timeout_secs``, with no allowance on top."""
    with contextlib.ExitStack() as stack:
        for name in ("_pool_queue_allowance", "_gate_budget_allowance", "_vet_allowance"):
            stack.enter_context(patch.object(cron_seams, name, lambda job: 0))
        yield


def test_a_deadline_during_an_approval_wait_reads_as_timed_out(tmp_path: Path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = _job(timeout_secs=1)  # flake-ok: the deadline is the value under test

    async def turn(run: CronJob) -> None:
        await approval_wait_marker(run, _UnansweredApprover())(_call())

    svc._on_job = turn
    with _no_allowances():
        asyncio.run(finished(svc._execute_with_timeout(job), "the job's own deadline"))

    assert (job.last_status, job.last_error) == (
        "error",
        "Timed out after 1s while sleep 300 was waiting for approval",
    )


def test_a_deadline_with_no_approval_wait_keeps_the_plain_timeout_line(tmp_path: Path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = _job(timeout_secs=1)  # flake-ok: the deadline is the value under test
    # A mark the previous run left behind is not this run's.
    job.awaiting_approval = "sleep 300"

    async def never_finishes(_run: CronJob) -> None:
        await asyncio.Event().wait()

    svc._on_job = never_finishes
    with _no_allowances():
        asyncio.run(finished(svc._execute_with_timeout(job), "the job's own deadline"))

    assert job.last_error == "Timed out after 1s"


def test_a_cancelled_wait_raises_and_keeps_the_mark() -> None:
    job = _job()

    async def scenario() -> None:
        approver = _UnansweredApprover()
        task = asyncio.ensure_future(approval_wait_marker(job, approver)(_call()))
        await finished(approver.waiting.wait(), "the approver's wait")
        assert job.awaiting_approval == "sleep 300"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await finished(task, "the cancelled wait")

    asyncio.run(scenario())
    assert job.awaiting_approval == "sleep 300"


def test_an_approver_that_raises_its_cancellation_keeps_the_mark() -> None:
    """The Slack leg's wait lets the cancellation through instead of answering."""
    job = _job()

    async def approver(_event: object) -> bool:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(finished(approval_wait_marker(job, approver)(_call()), "the cancelled leg"))
    assert job.awaiting_approval == "sleep 300"


@pytest.mark.parametrize("answer", [True, False])
def test_an_answer_clears_the_mark_and_is_returned(answer: bool) -> None:
    job = _job()
    seen: list[str] = []

    async def approver(_event: object) -> bool:
        seen.append(job.awaiting_approval)
        return answer

    result = asyncio.run(finished(approval_wait_marker(job, approver)(_call()), "the answer"))

    assert result is answer
    assert seen == ["sleep 300"]
    assert job.awaiting_approval == ""


def test_an_approver_error_clears_the_mark() -> None:
    job = _job()

    async def approver(_event: object) -> bool:
        raise RuntimeError("no surface")

    with pytest.raises(RuntimeError, match="no surface"):
        asyncio.run(finished(approval_wait_marker(job, approver)(_call()), "the failing approver"))
    assert job.awaiting_approval == ""


def test_the_mark_is_capped_and_names_an_untitled_call() -> None:
    job = _job()
    seen: list[str] = []

    async def approver(_event: object) -> bool:
        seen.append(job.awaiting_approval)
        return True

    asyncio.run(finished(approval_wait_marker(job, approver)(_call("x" * 1000)), "a long title"))
    asyncio.run(finished(approval_wait_marker(job, approver)(_call("")), "an untitled call"))

    assert len(seen[0]) <= _AWAITING_TITLE_CAP
    assert seen[1] == "a tool call"
