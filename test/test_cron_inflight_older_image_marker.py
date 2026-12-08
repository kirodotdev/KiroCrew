"""A marker the previous, older-build image of this process left reads as gone.

An in-app restart (the dashboard's Update, ``kirocrew restart``) ``os.execv``s in
place: the pid and its start identity stay. Every marker this build writes carries
the writing image's id, and ``RunningMarker.owner_alive`` reads a marker naming this
pid with another image's id as gone, so the new image files the cut run. A marker
an OLDER build wrote carries no ``image`` at all. That is the marker the update
that installs this build leaves behind: the old build is the one stopping. Read as
alive, it is never filed, never swept, and every cron listing shows the job as
``[running since ...]`` for as long as this process lives.

Counts: history rows filed for the cut run, markers left on disk, jobs listed as
running. Times are offsets from one wall-clock read, never a measured wait.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from kiro_crew import cron_inflight
from kiro_crew.cron import CronJob, CronService
from kiro_crew.dashboard.crash_dump_store import current_process_identity

pytestmark = pytest.mark.asyncio


def _older_build_marker(base: Path, job_id: str, name: str, started_at: float) -> Path:
    """The marker an older build of THIS process wrote: same pid, same PID
    domain and start id (an exec keeps them), and no ``image`` field."""
    pid_domain, pid_start = current_process_identity()
    path = cron_inflight.marker_path(base, job_id, "0ldbu1ldrun")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "job_id": job_id,
                "name": name,
                "started_at": started_at,
                "pid": os.getpid(),
                "pid_domain": pid_domain,
                "pid_start": pid_start,
                "phase": "running",
            }
        ),
        encoding="utf-8",
    )
    return path


async def test_a_marker_an_older_build_of_this_process_left_is_not_a_live_run(
    tmp_path: Path,
) -> None:
    marker = _older_build_marker(tmp_path, "0a1b2c3d", "nightly", 1_700_000_000.0)
    (read,) = cron_inflight.read_markers(tmp_path)
    assert read.image is None
    # No run of this image wrote it: this image stamps every marker it writes.
    assert read.owner_alive() is False, (
        "a marker an older build of this process left (an in-app update keeps the pid) "
        "reads as a run in flight"
    )
    assert (
        cron_inflight.running_since_by_job(tmp_path) == {}
    ), "cron_list / kirocrew cron list would show the job as [running since ...]"
    assert [m.path for m in cron_inflight.abandoned_markers(tmp_path)] == [marker]


async def test_the_next_start_files_the_run_the_update_restart_cut(tmp_path: Path) -> None:
    seed = CronService(base_dir=tmp_path)
    job = seed.add_job(name="nightly", message="m", every_secs=86400)
    started_at = time.time() - 120
    job.last_run_ts = started_at - 86400
    seed._save()
    _older_build_marker(tmp_path, job.id, job.name, started_at)
    notices: list[str] = []

    async def notice(j: CronJob, detail: str) -> None:
        notices.append(j.id)

    svc = await CronService.create(base_dir=tmp_path)
    svc._dumps_dir = tmp_path / "no-dumps"
    svc.set_interrupt_alert(notice)
    await svc.start()
    try:
        rows, total = await svc._history.get_job_history(job.id)
        assert total == 1, f"the run the update's restart cut has {total} history rows"
        assert rows[0]["status"] == "cancelled"
        assert cron_inflight._all_markers(tmp_path) == [], "the marker was never swept"
        assert cron_inflight.running_since_by_job(tmp_path) == {}
    finally:
        await svc.stop()
    assert notices == [job.id]
