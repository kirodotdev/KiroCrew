"""``POST /api/crons/{id}/to-chat`` for a deleted job opens the job's LAST result.

A job that is gone and left no ``cron:<id>`` transcript (a ``hide_in_chat`` or
stateless job never writes one) falls back to the bell notes it left. The bell's
button is "View last result", and for a live job the route shows
``job.last_result``. The notification log holds notes oldest first, so the
fallback reads it from the newest end and prefers a note carrying a result
(``result_ts``) over a later note without one, such as a failed Slack send.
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
DAY = 86_400.0
FIRST_RUN = 1_700_000_000.0


def _note_run(state: DashboardState, body: str, run: int) -> None:
    # Noted the way a cron delivery notes a run: the job id, the result's
    # ``result_ts`` and the result as the body.
    state.notify(
        "cron",
        "Cron: digest",
        body,
        meta={"job_id": JOB, "result_ts": FIRST_RUN + run * DAY},
    )


async def _view_last_result(state: DashboardState) -> list[str]:
    # The job is gone: the cron cache does not list it.
    assert state.crons.list_jobs(include_disabled=True) == []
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
    state = real_dashboard_state(tmp_path)
    runs = ["Digest for Monday", "Digest for Tuesday", "Digest for Wednesday"]
    for run, body in enumerate(runs):
        _note_run(state, body, run)
    assert [r.get("body") for r in note_rows(state) if r.get("job_id") == JOB] == runs

    shown = await _view_last_result(state)

    assert shown == [runs[-1]], f"View last result opened {shown!r}, last run was {runs[-1]!r}"


@pytest.mark.asyncio
async def test_a_later_note_without_a_result_does_not_replace_the_last_result(tmp_path):
    state = real_dashboard_state(tmp_path)
    _note_run(state, "Digest for Monday", 0)
    _note_run(state, "Digest for Tuesday", 1)
    # A failed channel send is noted after the result, with no ``result_ts``.
    state.notify(
        "cron",
        "Cron: digest",
        "Warning: Job completed but Slack delivery failed: channel_not_found",
        meta={"job_id": JOB},
    )

    shown = await _view_last_result(state)

    assert shown == ["Digest for Tuesday"], f"View last result opened {shown!r}"


@pytest.mark.asyncio
async def test_a_script_offer_is_not_a_deleted_jobs_last_result(tmp_path):
    state = real_dashboard_state(tmp_path)
    state.notify(
        "cron",
        "Make a script job?",
        "Convert opens the owning chat.",
        meta={"job_id": JOB, "script_offer": {"slot": "owner"}},
    )
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/crons/{job_id}/to-chat", api_cron_to_chat)

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/api/crons/{JOB}/to-chat")
        assert resp.status == 404
        assert (await resp.json())["error"] == "job not found"

    assert state.get_slot(f"cron-{JOB}") is None
