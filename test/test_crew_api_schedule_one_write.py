"""A pause or resume saves a schedule ``PATCH``'s edits in its own store write.

The route harness, the real ``CronService`` in a temporary directory and the helpers are
``test_crew_api_schedules``'s. A failed save and an edit the pause cannot save whole are
shown on the stored record; the copy the edits are checked on, on the job object
``apply_job_update`` is handed.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_schedules import ASK, _call, _create, _error, _item, client, grants  # noqa: F401

from kiro_crew import cron as cron_module
from kiro_crew.cron_service import auto_vouch
from kiro_crew.cron_service.approval_modes import TRUST
from kiro_crew.cron_service.model import CronJob
from kiro_crew.cron_service.store import job_record


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "failure"),
    [
        ("paused", OSError("No space left on device")),
        ("active", OSError("No space left on device")),
        # The store refusing the write is a store error, not a job that changed hands.
        ("paused", PermissionError(13, "Permission denied")),
    ],
)
async def test_a_change_whose_save_fails_leaves_the_schedule_as_it_was(
    client, monkeypatch, status, failure  # noqa: F811
) -> None:
    _, created = await _create(client)
    crons = client.state.crons
    job_id = created["id"].removeprefix("sch_")
    if status == "active":
        response, paused = await _call(client, "PATCH", _item(created["id"]), {"status": "paused"})
        assert response.status == 200, paused
    before = job_record(await crons.get_job_async(job_id, strict=True))
    save = crons._save

    def fail_the_whole_change(jobs: Any = None) -> None:
        # Fails only the save that would hold the new name and the new status together.
        written = jobs if jobs is not None else crons._jobs
        job = next(job for job in written if job.id == job_id)
        if (job.name, job.enabled) == ("Evening", status == "active"):
            raise failure
        save(jobs)

    monkeypatch.setattr(crons, "_save", fail_the_whole_change)
    change = {"name": "Evening", "status": status}
    response, body = await _call(client, "PATCH", _item(created["id"]), change)
    _error(response, body, 503, "instance_unavailable")
    assert job_record(await crons.get_job_async(job_id, strict=True)) == before


@pytest.mark.asyncio
async def test_a_change_whose_save_fails_leaves_the_job_a_waiting_run_holds_as_it_was(
    client, monkeypatch  # noqa: F811
) -> None:
    """A run waiting out its jitter keeps its job object, which never takes an unsaved edit
    or resume, and takes a saved one only once the store holds it."""
    _, created = await _create(client)
    crons = client.state.crons
    job_id = created["id"].removeprefix("sch_")
    response, paused = await _call(client, "PATCH", _item(created["id"]), {"status": "paused"})
    assert response.status == 200, paused
    held = next(job for job in crons._jobs if job.id == job_id)
    save = crons._save
    held_while_saving: list[tuple[str, bool]] = []
    failures = [OSError("No space left on device")]

    def fail_the_first_change(jobs: Any = None) -> None:
        # Fails only the first save that writes the new message.
        written = jobs if jobs is not None else crons._jobs
        if next(job for job in written if job.id == job_id).message == "Something else":
            held_while_saving.append((held.message, held.enabled))
            if failures:
                raise failures.pop()
        save(jobs)

    monkeypatch.setattr(crons, "_save", fail_the_first_change)
    change = {"message": "Something else", "status": "active"}
    response, body = await _call(client, "PATCH", _item(created["id"]), change)
    _error(response, body, 503, "instance_unavailable")
    assert (held.message, held.enabled) == (ASK["message"], False)
    held = next(job for job in crons._jobs if job.id == job_id)
    response, body = await _call(client, "PATCH", _item(created["id"]), change)
    assert response.status == 200, body
    assert held_while_saving == [(ASK["message"], False)] * 2
    assert (held.message, held.enabled) == ("Something else", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("edits", [{"name": "A"}, {}], ids=["same-name", "no-edits"])
@pytest.mark.parametrize("status", ["paused", "active"])
async def test_a_failed_save_of_repeated_or_no_edits_leaves_the_job_a_waiting_run_holds_as_it_was(
    client, monkeypatch, status, edits  # noqa: F811
) -> None:
    """A pause or resume whose edits repeat the stored values, or that sends none, leaves
    the job a waiting run holds as it was while the save runs and after it fails."""
    _, created = await _create(client, {**ASK, "name": "A"})
    crons = client.state.crons
    job_id = created["id"].removeprefix("sch_")
    if status == "active":
        response, paused = await _call(client, "PATCH", _item(created["id"]), {"status": "paused"})
        assert response.status == 200, paused
    before = job_record(await crons.get_job_async(job_id, strict=True))
    held = next(job for job in crons._jobs if job.id == job_id)
    save = crons._save
    held_while_saving: list[bool] = []

    def fail_the_status_change(jobs: Any = None) -> None:
        # Fails only the save that writes the new status.
        written = jobs if jobs is not None else crons._jobs
        if next(job for job in written if job.id == job_id).enabled == (status == "active"):
            held_while_saving.append(held.enabled)
            raise OSError("No space left on device")
        save(jobs)

    monkeypatch.setattr(crons, "_save", fail_the_status_change)
    change = {**edits, "status": status}
    response, body = await _call(client, "PATCH", _item(created["id"]), change)
    _error(response, body, 503, "instance_unavailable")
    assert held_while_saving == [status == "paused"]
    assert held.enabled is (status == "paused")
    assert job_record(await crons.get_job_async(job_id, strict=True)) == before


@pytest.mark.asyncio
async def test_a_pause_refuses_an_edit_it_cannot_save_whole(client) -> None:  # noqa: F811
    """A pause whose edits name a field outside its set changes nothing."""
    _, created = await _create(client)
    crons = client.state.crons
    job_id = created["id"].removeprefix("sch_")
    job = await crons.get_job_async(job_id, strict=True)
    before = job_record(job)
    with pytest.raises(TypeError, match="member_id"):
        await crons.enable_job_async(
            job_id,
            enabled=False,
            expected_owner=job.created_by,
            edits={"name": "Evening", "member_id": "m"},
        )
    after = await crons.get_job_async(job_id, strict=True)
    assert job_record(after) == before
    assert (after.name, after.enabled) == (ASK["name"], True)


@pytest.mark.asyncio
async def test_a_pause_checks_its_edits_on_a_copy_of_the_job(
    client, monkeypatch  # noqa: F811
) -> None:
    """A pause applies its edits to a staged copy, never to a job the service holds, and
    the save that writes the copy signs its grant no more than it would the job's."""
    _, created = await _create(client)
    crons = client.state.crons
    job_id = created["id"].removeprefix("sch_")
    live = next(job for job in crons._jobs if job.id == job_id)
    live.approval_mode = TRUST
    auto_vouch.hold_unchecked(crons._dir, [live])  # as a load that could not check it does
    apply = cron_module.apply_job_update
    save = crons._save
    handed_a_held_job: list[bool] = []
    saved_unchecked: list[set[str]] = []

    def spy(job: CronJob, *args: Any, **kwargs: Any) -> Any:
        handed_a_held_job.append(any(job is held for held in crons._jobs))
        return apply(job, *args, **kwargs)

    def save_spy(jobs: Any = None) -> None:
        written = jobs if jobs is not None else crons._jobs
        saved_unchecked.append(auto_vouch.unchecked_job_ids(crons._dir, written))
        save(jobs)

    monkeypatch.setattr(cron_module, "apply_job_update", spy)
    monkeypatch.setattr(crons, "_save", save_spy)
    change = {"name": "Evening", "status": "paused"}
    response, body = await _call(client, "PATCH", _item(created["id"]), change)
    assert response.status == 200, body
    assert body["status"] == "paused"
    assert handed_a_held_job == [False]
    assert saved_unchecked == [{job_id}]
    job = await crons.get_job_async(job_id, strict=True)
    assert (job.name, job.enabled) == ("Evening", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("edits", [{"name": "Evening"}, {}], ids=["edits", "status-only"])
async def test_a_resume_whose_save_fails_does_not_audit_the_auto_pause_as_cleared(
    client, monkeypatch, edits  # noqa: F811
) -> None:
    """The resume of an auto-paused schedule audits the pause as cleared only once saved."""
    _, created = await _create(client)
    crons = client.state.crons
    job_id = created["id"].removeprefix("sch_")
    held = next(job for job in crons._jobs if job.id == job_id)
    held.auto_paused, held.enabled, held.consecutive_failures = True, False, 3
    crons._save()
    outcomes: list[str] = []
    monkeypatch.setattr(
        CronJob, "_audit_pause_change", lambda job, outcome: outcomes.append(outcome)
    )
    save = crons._save
    failures = [OSError("No space left on device")]

    def fail_the_first_resume(jobs: Any = None) -> None:
        # Fails only the first save that writes the resume.
        written = jobs if jobs is not None else crons._jobs
        if next(job for job in written if job.id == job_id).enabled and failures:
            raise failures.pop()
        save(jobs)

    monkeypatch.setattr(crons, "_save", fail_the_first_resume)
    change = {**edits, "status": "active"}
    response, body = await _call(client, "PATCH", _item(created["id"]), change)
    _error(response, body, 503, "instance_unavailable")
    assert "auto_pause_cleared" not in outcomes
    response, body = await _call(client, "PATCH", _item(created["id"]), change)
    assert response.status == 200, body
    assert outcomes.count("auto_pause_cleared") == 1
