"""A member session may run and read the history of the cron jobs its own session made.

The cron MCP server names the calling session on ``cron_trigger`` and on the
``cron_list`` history read. For a member bound to a private store that turns the
call into a member call, and the owner-surface check refuses every member call.
``api_cron_run`` and ``api_cron_history`` therefore admit a member session to a
job whose ``session_key`` is that session, and keep the owner-surface refusal for
every other job id.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from member_memory_helpers import env  # noqa: F401  (fixture)
from member_memory_helpers import make_request

from kiro_crew import sel as sel_module
from kiro_crew.cron import CronStoreBusy, CronStoreUnreadable
from kiro_crew.dashboard.handlers import cron

pytestmark = pytest.mark.asyncio

_JOBS = {
    "own": SimpleNamespace(
        id="own", name="mine", created_by="", session_key="dashboard:alice", enabled=True
    ),
    "other": SimpleNamespace(
        id="other", name="theirs", created_by="", session_key="dashboard:owner", enabled=True
    ),
}


def _crons(get_job_async: AsyncMock) -> SimpleNamespace:
    rows = AsyncMock(return_value=([], 0))
    history = SimpleNamespace(get_job_history=rows, job_ids_with_files=list)
    return SimpleNamespace(
        get_job=_JOBS.get,
        get_job_async=get_job_async,
        list_jobs=lambda **_kw: list(_JOBS.values()),
        get_history=lambda: history,
        trigger_run=lambda _job_id, **_kw: True,
    )


def _history_request(env, job_id: str):  # noqa: F811
    return make_request(
        env.state,
        f"/api/crons/{job_id}/history",
        internal=True,
        session="dashboard:alice",
        match_info={"job_id": job_id},
    )


async def test_a_member_reads_the_history_of_its_own_job(env) -> None:  # noqa: F811
    env.state.crons = _crons(AsyncMock(side_effect=lambda job_id, **_kw: _JOBS.get(job_id)))
    response = await cron.api_cron_history(_history_request(env, "own"))
    assert response.status == 200, response.text
    assert json.loads(response.text)["total"] == 0


@pytest.mark.parametrize("job_id", ["other", "missing"])
async def test_a_member_is_refused_another_job_or_a_missing_one(
    env, job_id: str  # noqa: F811
) -> None:
    env.state.crons = _crons(AsyncMock(side_effect=lambda jid, **_kw: _JOBS.get(jid)))
    response = await cron.api_cron_history(_history_request(env, job_id))
    assert response.status == 403, response.text
    assert json.loads(response.text)["code"] == "member_scope_denied"


def _capture_sel(monkeypatch) -> list[dict]:
    events: list[dict] = []
    monkeypatch.setattr(
        sel_module, "sel", lambda: SimpleNamespace(log_api_access=lambda **e: events.append(e))
    )
    return events


def _member_rows(events: list[dict]) -> list[tuple[str, str, str, str]]:
    return [
        (e["operation"], e["outcome"], e["caller"], e.get("resources", ""))
        for e in events
        if e.get("source") == "member_memory"
    ]


def _route_request(env, route: str, job_id: str):  # noqa: F811
    return make_request(
        env.state,
        f"/api/crons/{job_id}/{route}",
        method="POST" if route == "run" else "GET",
        internal=True,
        session="dashboard:alice",
        match_info={"job_id": job_id},
    )


def _handler(route: str):
    return cron.api_cron_run if route == "run" else cron.api_cron_history


@pytest.mark.parametrize("route", ["run", "history"])
async def test_every_member_decision_writes_one_row_naming_its_session_and_job(
    env, monkeypatch, route: str  # noqa: F811
) -> None:
    events = _capture_sel(monkeypatch)
    env.state.crons = _crons(AsyncMock(side_effect=lambda jid, **_kw: _JOBS.get(jid)))
    env.state.push_refresh = lambda _name: None
    assert (await _handler(route)(_route_request(env, route, "own"))).status == 200
    assert (await _handler(route)(_route_request(env, route, "other"))).status == 403
    op = f"api_cron_{route}"
    assert _member_rows(events) == [
        (op, "allowed", "internal", "session=dashboard:alice job_id=own"),
        (op, "denied", "internal", "session=dashboard:alice job_id=other"),
    ]


@pytest.mark.parametrize(
    "error", [CronStoreBusy("held"), CronStoreUnreadable("bad")], ids=["busy", "unreadable"]
)
async def test_a_store_that_cannot_confirm_the_owner_writes_an_error_row(
    env, monkeypatch, error: Exception  # noqa: F811
) -> None:
    events = _capture_sel(monkeypatch)
    env.state.crons = _crons(AsyncMock(side_effect=error))
    assert (await cron.api_cron_history(_history_request(env, "own"))).status == 409
    assert _member_rows(events) == [
        ("api_cron_history", "error", "internal", "session=dashboard:alice job_id=own")
    ]


async def test_a_member_runs_its_own_job_and_not_another(env) -> None:  # noqa: F811
    env.state.crons = _crons(AsyncMock(side_effect=lambda jid, **_kw: _JOBS.get(jid)))
    env.state.push_refresh = lambda _name: None
    own = make_request(
        env.state,
        "/api/crons/own/run",
        method="POST",
        internal=True,
        session="dashboard:alice",
        match_info={"job_id": "own"},
    )
    assert (await cron.api_cron_run(own)).status == 200
    other = make_request(
        env.state,
        "/api/crons/other/run",
        method="POST",
        internal=True,
        session="dashboard:alice",
        match_info={"job_id": "other"},
    )
    refused = await cron.api_cron_run(other)
    assert refused.status == 403
    assert json.loads(refused.text)["code"] == "member_scope_denied"


@pytest.mark.parametrize(
    "error, code, retryable",
    [
        (CronStoreBusy("held"), "cron_store_busy", True),
        (CronStoreUnreadable("bad"), "cron_store_unreadable", False),
    ],
)
async def test_a_store_that_cannot_confirm_the_owner_never_admits(
    env, error: Exception, code: str, retryable: bool  # noqa: F811
) -> None:
    lookup = AsyncMock(side_effect=error)
    env.state.crons = _crons(lookup)
    response = await cron.api_cron_history(_history_request(env, "own"))
    assert response.status == 409, response.text
    body = json.loads(response.text)
    assert body["code"] == code
    assert body["retryable"] is retryable
    assert lookup.await_args.kwargs == {"strict": True}
