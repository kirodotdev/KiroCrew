"""Bot and gateway cron rules that no other test pins on its own.

Each test pins the current behaviour (rows from the trigger design's behaviour table):

* BT-H10: the gateway's own jobs (goal check-ins and the stale-wake job) are left out
  of ``GET /api/crons``, and reading one by id answers 404.
* BT-B1: a job's ``member_id``, ``owner_member_id`` and ``owner_approval_mode`` survive
  the store's write and read.
* BT-C12: a check-in that fires during a Resume waits up to 1500 s for it. The wait
  itself is pinned in test_crew_api_owner_bot_wake_chat_change.py, which sets its clock
  to the constant, so only the value is pinned here.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cron import CronJob, CronSchedule, CronService
from kiro_crew.cron_service.store import _job_from_record, job_record
from kiro_crew.dashboard import goal_reminder, stale_wake


def test_the_gateways_own_jobs_are_left_out_of_the_schedule_list_and_read(tmp_path: Path) -> None:
    from kiro_crew.dashboard.handlers import cron as cron_routes

    svc = CronService(base_dir=tmp_path / "crons")

    async def go() -> tuple[list[str], dict[str, int]]:
        ordinary = await svc.add_job_async("ordinary", "do it", every_secs=3600)
        check_in = await svc.add_managed_job_async(
            goal_reminder.managed_key("scout", "heartbeat"),
            name="check-in",
            message="x",
            cron_expr="0 9 * * *",
        )
        wake = await svc.add_managed_job_async(
            stale_wake.MANAGED_KEY, name="stale wake", message="x", cron_expr=stale_wake.TICK_EXPR
        )
        app = web.Application()
        app["state"] = SimpleNamespace(
            crons=svc,
            owner_id="",
            conversation_log=None,
            push_slots_update=MagicMock(),
            has_slot=lambda _key: False,
        )
        app.router.add_get("/api/crons", cron_routes.api_crons)
        app.router.add_get("/api/crons/{job_id}", cron_routes.api_cron_get)
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/crons")
            assert resp.status == 200, await resp.text()
            names = sorted(j["name"] for j in (await resp.json())["jobs"])
            reads = {}
            for label, job in (("ordinary", ordinary), ("check-in", check_in), ("wake", wake)):
                reads[label] = (await client.get(f"/api/crons/{job.id}")).status
        return names, reads

    names, reads = asyncio.run(go())

    assert names == ["ordinary"]
    assert reads == {"ordinary": 200, "check-in": 404, "wake": 404}
    # Left out of the page, still in the store.
    assert len(svc.list_jobs()) == 3


def _bot_job(**fields: str) -> CronJob:
    return CronJob(
        id="b0b0b0b0",
        name="retro",
        message="go",
        schedule=CronSchedule(kind="every", every_secs=3600),
        **fields,
    )


def test_a_jobs_bot_fields_survive_the_stores_write_and_read() -> None:
    job = _bot_job(member_id="m-1", owner_member_id="m-2", owner_approval_mode="trust")

    back = _job_from_record(job_record(job))

    assert (back.member_id, back.owner_member_id, back.owner_approval_mode) == (
        "m-1",
        "m-2",
        "trust",
    )


def test_a_job_with_no_owner_writes_no_owner_fields() -> None:
    record = job_record(_bot_job(member_id="m-1"))

    assert record["member_id"] == "m-1"
    assert "owner_member_id" not in record and "owner_approval_mode" not in record


def test_a_check_in_waits_up_to_1500_seconds_for_a_resume() -> None:
    assert goal_reminder.RESUME_WAIT_SECS == 1500.0
