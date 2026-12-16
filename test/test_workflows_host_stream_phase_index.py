"""A host run whose stream is rebuilt keeps counting its phases from where it stopped.

``phase_started`` carries ``phase_index``, the phase's 1-based ordinal in the run
(``docs/system-specs/modules/workflows.md``, "Run event stream"). A host run's
stream is rebuilt from the stored journal when no stream is cached: in a new
process, or after the cached stream was dropped. ``seq`` already continues from
the journal; the ordinal has to continue as well, or one journal holds two
phases with the same ordinal. Real ``WorkflowService`` + ``WorkflowRunStore``
under ``tmp_path``; no gateway.
"""

from __future__ import annotations

import pytest
from test_workflows_service import FakeSessions

from kiro_crew.workflows.events import EventStream
from kiro_crew.workflows.service import WorkflowService
from kiro_crew.workflows.store import WorkflowRunStore


def _ordinals(service: WorkflowService, run_id: str) -> list[int]:
    events = service.result(run_id)["events"]
    return [e["data"]["phase_index"] for e in events if e["type"] == "phase_started"]


def _seqs(service: WorkflowService, run_id: str) -> list[int]:
    return [e["seq"] for e in service.result(run_id)["events"]]


async def _host_run(service: WorkflowService, *, driver: str = "taskrunner") -> str:
    return await service.begin_host_run(
        name="Plan",
        source_format="task-plan",
        task_id="task_1",
        driver=driver,
    )


@pytest.mark.asyncio
async def test_a_stream_rebuilt_after_a_restart_continues_the_ordinals(tmp_path) -> None:
    store = WorkflowRunStore(tmp_path / "store")
    original = WorkflowService(sessions=FakeSessions([]), store=store)
    run_id = await _host_run(original)
    await original.phase(run_id, "plan")
    await original.phase(run_id, "build")
    assert await original.pause(run_id) is True

    restored = WorkflowService(sessions=FakeSessions([]), store=store)
    await restored.phase(run_id, "verify")

    assert _ordinals(restored, run_id) == [1, 2, 3]
    assert _seqs(restored, run_id) == list(range(len(_seqs(restored, run_id))))


@pytest.mark.asyncio
async def test_a_dropped_cached_stream_continues_the_ordinals(tmp_path) -> None:
    service = WorkflowService(sessions=FakeSessions([]), store=WorkflowRunStore(tmp_path / "s"))
    run_id = await _host_run(service)
    await service.phase(run_id, "plan")
    await service.phase(run_id, "build")
    service._host_streams.pop(run_id)

    await service.phase(run_id, "verify")
    await service.phase(run_id, "ship")

    assert _ordinals(service, run_id) == [1, 2, 3, 4]
    assert _seqs(service, run_id) == list(range(len(_seqs(service, run_id))))


@pytest.mark.asyncio
async def test_only_phase_events_are_counted(tmp_path) -> None:
    service = WorkflowService(sessions=FakeSessions([]), store=WorkflowRunStore(tmp_path / "s"))
    run_id = await _host_run(service)
    await service.phase(run_id, "plan")
    await service.log(run_id, "one")
    await service.step(run_id, 1, "step", status="running")
    await service.step(run_id, 1, "step", status="finished", result="ok")
    await service.log(run_id, "two")
    service._host_streams.pop(run_id)

    await service.phase(run_id, "build")

    assert _ordinals(service, run_id) == [1, 2]


@pytest.mark.asyncio
async def test_a_rebuilt_stream_for_a_run_without_a_phase_starts_at_one(tmp_path) -> None:
    service = WorkflowService(sessions=FakeSessions([]), store=WorkflowRunStore(tmp_path / "s"))
    run_id = await _host_run(service)
    service._host_streams.pop(run_id)

    await service.phase(run_id, "plan")

    assert _ordinals(service, run_id) == [1]


@pytest.mark.asyncio
async def test_a_stream_that_is_never_lost_counts_as_before(tmp_path) -> None:
    service = WorkflowService(sessions=FakeSessions([]), store=WorkflowRunStore(tmp_path / "s"))
    run_id = await _host_run(service)
    for title in ("plan", "build", "verify"):
        await service.phase(run_id, title)

    assert _ordinals(service, run_id) == [1, 2, 3]


@pytest.mark.asyncio
async def test_a_workflow_driven_run_gets_no_host_stream(tmp_path) -> None:
    service = WorkflowService(sessions=FakeSessions([]), store=WorkflowRunStore(tmp_path / "s"))
    run_id = await _host_run(service, driver="workflow")
    service._host_streams.pop(run_id)

    assert service._host_stream(run_id) is None
    await service.phase(run_id, "plan")

    assert _ordinals(service, run_id) == []


def test_a_new_stream_starts_its_ordinals_at_one() -> None:
    stream = EventStream("run_1")

    assert stream.phase_index == 0
    assert stream.phase_started("t", title="a").data["phase_index"] == 1
    assert stream.phase_started("t", title="b").data["phase_index"] == 2


def test_a_stream_given_a_starting_ordinal_continues_from_it() -> None:
    stream = EventStream("run_1", starting_seq=7, starting_phase_index=2)

    assert stream.phase_index == 2
    event = stream.phase_started("t", title="c")
    assert (event.seq, event.data["phase_index"]) == (7, 3)
