"""``POST /api/crons/{id}/to-chat`` for a deleted job opens its LAST result.

A job that is gone and has no ``cron:<id>`` transcript (a ``hide_in_chat`` or
stateless job, whose runs never write one) falls back to the bell notes the job
left. The bell button is "View last result", and for a live job the route shows
``job.last_result``, the newest run's result. The notification log is appended
oldest first, so the fallback must read it from the end, and prefer a note that
carries a result (``result_ts``) over a later warning such as a failed Slack
send.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from real_dashboard_state import _settle_real_dashboard_states  # noqa: F401
from real_dashboard_state import note_rows, real_dashboard_state

from kiro_crew.dashboard.handlers.cron import api_cron_to_chat
from kiro_crew.dashboard.state import DashboardState

JOB = "gone1234"


def _state(tmp_path) -> DashboardState:
    state = real_dashboard_state(tmp_path)
    # The job is gone: the cron cache does not list it.
    assert state.crons.list_jobs() == []
    return state


async def _open_last_result(state: DashboardState) -> list[str]:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/crons/{job_id}/to-chat", api_cron_to_chat)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/api/crons/{JOB}/to-chat")
        assert resp.status == 200
        assert (await resp.json())["slot"] == f"cron-{JOB}"
    slot = state.get_slot(f"cron-{JOB}")
    assert slot is not None
    return [m["content"] for m in slot.messages]


@pytest.mark.asyncio
async def test_view_last_result_of_a_deleted_job_shows_its_newest_run(tmp_path):
    state = _state(tmp_path)
    # Three daily runs of a hidden job, noted the way cron_delivery notes them:
    # kind "cron", the job id and the result's ``result_ts``, the result as the body.
    planted = [f"Digest for {day}" for day in ("Monday", "Tuesday", "Wednesday")]
    for n, body in enumerate(planted):
        state.notify(
            "cron",
            "Cron: digest",
            body,
            meta={"job_id": JOB, "result_ts": 1_700_000_000.0 + n * 86_400},
        )
    # The log holds the notes oldest first.
    assert [r.get("body") for r in note_rows(state) if r.get("job_id") == JOB] == planted

    shown = await _open_last_result(state)
    assert shown == [planted[-1]], (
        f"'View last result' for a deleted job opened {shown!r}; "
        f"the job's last run delivered {planted[-1]!r}"
    )


@pytest.mark.asyncio
async def test_a_later_warning_note_does_not_replace_the_last_result(tmp_path):
    state = _state(tmp_path)
    for n, day in enumerate(("Monday", "Tuesday")):
        state.notify(
            "cron",
            "Cron: digest",
            f"Digest for {day}",
            meta={"job_id": JOB, "result_ts": 1_700_000_000.0 + n * 86_400},
        )
    # cron_delivery's Slack leg notes a failed send after the result note, with no result_ts.
    state.notify(
        "cron",
        "Cron: digest",
        "Warning: Job completed but Slack delivery failed: channel_not_found",
        meta={"job_id": JOB},
    )

    shown = await _open_last_result(state)
    assert shown == ["Digest for Tuesday"], (
        f"'View last result' for a deleted job opened {shown!r}; "
        "the job's last result was 'Digest for Tuesday'"
    )
