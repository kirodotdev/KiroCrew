"""``background_request`` on the Owner approval read: what an owner needs to decide.

A pending approval that a background job raised carries, as ``background_request``,
that request as the gateway holds it: which kind of job asked and which job, the task
run and the card marks. The tool, its input, its purpose and the session are the
approval row's own fields, so ``background_request`` does not repeat them. An owner
with no dashboard decides from both. Every other approval carries ``null``. The shadow
comparison below reads both routes on one gateway state and fails on any difference in
the fields ``background_request`` serves.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_crew_api_approvals import (
    AS_OWNER,
    LIST,
    _background,
    _cancel,
    _decision,
    _identity,
    _listed,
    _native,
    _state,
    _valid,
)

from kiro_crew.cron_service.claims import RUN_CLAIM, _RunClaim
from kiro_crew.dashboard import crew_api_approvals as approvals
from kiro_crew.dashboard import handlers
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))


def _serve_both(state: Any) -> TestClient:
    """The Crew API routes and the dashboard's own approval list, over one *state*."""
    app = web.Application(middlewares=[_identity])
    app["state"] = state
    crew_api.register(app)
    app.router.add_get("/api/approvals", handlers.api_approvals)
    return TestClient(TestServer(app))


async def _dashboard_list(client: TestClient) -> list[dict[str, Any]]:
    response = await client.get("/api/approvals", headers=AS_OWNER)
    body = await response.json()
    assert response.status == 200, body
    return body


#: Fields of the request that the approval row itself carries (``tool``, ``arguments``,
#: ``reason``, ``conversation``), so ``background_request`` leaves them out.
ROW_FIELDS = ("tool", "tool_input", "tool_purpose", "slot")


async def _shadow_compare(client: TestClient) -> list[dict[str, Any]]:
    """Both reads of the pending background approvals; fails on any difference."""
    owner_rows = await _listed(client, limit="100")
    from_owner = [row["background_request"] for row in owner_rows if row["background_request"]]
    dashboard = [
        {k: v for k, v in row.items() if k in approvals.BACKGROUND_REQUEST_FIELDS}
        for row in await _dashboard_list(client)
    ]
    assert from_owner == dashboard
    return owner_rows


async def _task_gate(state: Any, request_id: str) -> asyncio.Task:
    """A task runner gate with every optional field the record can carry."""
    task = asyncio.get_running_loop().create_task(
        state.request_approval(
            request_id,
            "taskrunner",
            "aws",
            tool_input="s3 ls " + "x" * 3000,
            tool_purpose="list the bucket",
            slot="run-slot",
            run_task_id="run-1",
            task_index=2,
            person_only=True,
            aws_first_use="first",
            soft_confirm="row-7",
            soft_confirm_why="why",
            session_allow="aws s3",
            requester="cron job j1, agent a:\nnightly\x1b[2Kcleanup",
            deny_override={
                "deny_override_rule": "rule-1",
                "deny_override_reason": "reason",
                "deny_override_family": "family",
                "deny_override_detail": "detail",
                "deny_override_command": "command",
                "deny_override_irreversible": "cannot be undone",
                "deny_override_session_only": "1",
                "deny_override_once_only": "1",
            },
        )
    )
    await async_wait_until(
        lambda: request_id in state._pending_approvals,
        describe=lambda: f"approval {request_id!r} never registered",
    )
    return task


@pytest.mark.asyncio
async def test_the_owner_read_carries_the_dashboards_rows_and_nothing_else(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    async with _serve_both(state) as client:
        cron = await _background(state, "cron-1", slot="cron-slot")
        gate = await _task_gate(state, "task-gate-1")
        prompt = _native(state, "native-1")
        rows = await _shadow_compare(client)
        by_request = {row["tool"]: row for row in rows}
        # A chat turn's own prompt is no background request.
        assert by_request["shell"]["background_request"] is None
        gated = state._pending_approvals["task-gate-1"]
        served = next(
            row["background_request"]
            for row in rows
            if row["background_request"] and row["background_request"]["id"] == "task-gate-1"
        )
        assert gated["person_only"] is True
        assert served == {
            k: v for k, v in gated.items() if k in approvals.BACKGROUND_REQUEST_FIELDS
        }
        # Which job asked, folded to one visible line.
        assert served["requester"] == "cron job j1, agent a: nightly [2Kcleanup"
        assert served["source"] == "taskrunner"
        assert (served["soft_confirm"], served["aws_first_use"]) == ("row-7", "first")
        # What a yes covers: the kind for the session, or this one call.
        assert served["session_allow"] == "aws s3"
        assert served["deny_override_rule"] == "rule-1"
        assert served["deny_override_command"] == "command"
        assert served["deny_override_irreversible"] == "cannot be undone"
        assert served["deny_override_session_only"] == served["deny_override_once_only"] == "1"
        assert set(served) == set(approvals.BACKGROUND_REQUEST_FIELDS)
        # The row already carries the tool, its input, its purpose and the session.
        for row in rows:
            if row["background_request"]:
                assert not set(ROW_FIELDS) & set(row["background_request"])
        assert "person_only" not in served
        for row in rows:
            _valid("OwnerApproval", row)
        prompt.cancel()
        await _cancel(cron, gate)


@pytest.mark.asyncio
async def test_an_answered_or_replaced_request_is_no_longer_carried(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    async with _serve_both(state) as client:
        first = await _background(state, "cron-1")
        (row,) = await _shadow_compare(client)
        assert (
            row["background_request"]["instance"] == state._pending_approvals["cron-1"]["instance"]
        )

        answered = await client.post(
            _decision(row["id"]), json={"decision": "allow"}, headers=AS_OWNER
        )
        body = await answered.json()
        assert answered.status == 200, body
        assert body["background_request"] is None
        await await_until(first, what="the answered request's wait")

        # A new request under the same caller id is a new approval; the old one names
        # no request any more.
        second = await _background(state, "cron-1")
        read = await client.get(f"{LIST}/{row['id']}", headers=AS_OWNER)
        assert (await read.json())["background_request"] is None
        rows = await _shadow_compare(client)
        assert [r["background_request"]["instance"] for r in rows] == [
            state._pending_approvals["cron-1"]["instance"]
        ]
        await _cancel(second)


@pytest.mark.asyncio
async def test_a_second_read_with_nothing_new_writes_nothing(tmp_path, monkeypatch):
    """The dashboard polls this list: only a read that gives a new id writes the record."""
    from kiro_crew.dashboard import crew_api_approval_records as record_file

    saves: list[int] = []
    real_save = record_file.save

    def counted_save(*args: Any, **kwargs: Any) -> Any:
        saves.append(1)
        return real_save(*args, **kwargs)

    monkeypatch.setattr(record_file, "save", counted_save)
    state = _state(tmp_path, monkeypatch)
    async with _serve_both(state) as client:
        task = await _background(state, "cron-1")
        await _shadow_compare(client)
        first = len(saves)
        assert first == 1, "the first read gives the request its id and writes it once"
        await _shadow_compare(client)
        await _shadow_compare(client)
        assert len(saves) == first
        await _cancel(task)


@pytest.mark.asyncio
async def test_the_dashboards_list_names_the_job_whose_run_asks(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)

    async def ask(request_id: str, source: str) -> bool:
        RUN_CLAIM.set(("job-1", _RunClaim("manual", 0.0)))  # this task's own context
        return await state.request_approval(request_id, source, "make deploy")

    async with _serve_both(state) as client:
        asks = [asyncio.create_task(ask(source, source)) for source in ("cron", "subagent")]
        await async_wait_until(lambda: len(state._pending_approvals) == 2)
        listed = {row["id"]: row.get("job_id") for row in await _dashboard_list(client)}
        assert listed == {"cron": "job-1", "subagent": None}
        await _cancel(*asks)


@pytest.mark.asyncio
async def test_no_background_request_is_shown_with_nothing_waiting(tmp_path, monkeypatch):
    state = _state(tmp_path, monkeypatch)
    async with _serve_both(state) as client:
        assert await _shadow_compare(client) == []
