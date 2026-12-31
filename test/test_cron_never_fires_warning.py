"""A cron expression that matches no date saves, and every write surface says so.

``0 0 31 2 *`` (February 31st) is valid syntax with no next run. Jobs carrying
it keep saving -- refusing them would break stored jobs on their next edit --
so the add and update answers carry a caveat, and the next-run computation
logs one plain line for it instead of a traceback.
"""

from __future__ import annotations

import argparse
import json
import logging
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.cli_commands import _cron
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronJob, CronSchedule, CronService, compute_next_run_ts
from kiro_crew.cron_service import schedule
from kiro_crew.dashboard.handlers.cron import api_cron_update, api_crons, api_crons_create
from kiro_crew.mcp_cron import _call_tool_inner

_NEVER = "0 0 31 2 *"


def _cron_job(expr: str) -> CronJob:
    return CronJob(
        id="never-job",
        name="n",
        message="m",
        timezone="UTC",
        schedule=CronSchedule(kind="cron", cron_expr=expr),
    )


@pytest.mark.parametrize("expr", [_NEVER, "0 0 30 2 *", "0 0 31 4 *", "0 0 31 2,4 *"])
def test_never_fires_warning_names_an_expression_with_no_date(expr: str) -> None:
    sched = CronSchedule(kind="cron", cron_expr=expr)
    assert schedule.never_fires(sched) is True
    warning = schedule.never_fires_warning(sched)
    assert expr in warning
    assert "never runs" in warning


@pytest.mark.parametrize(
    "sched",
    [
        CronSchedule(kind="cron", cron_expr="0 0 29 2 *"),  # leap days do happen
        CronSchedule(kind="cron", cron_expr="0 0 31 2,3 *"),
        CronSchedule(kind="cron", cron_expr="*/5 * * * *"),
        CronSchedule(kind="every", every_secs=300),
        CronSchedule(kind="at", at_ts=4_000_000_000.0),
    ],
)
def test_never_fires_warning_is_empty_for_a_schedule_that_fires(sched: CronSchedule) -> None:
    assert schedule.never_fires(sched) is False
    assert schedule.never_fires_warning(sched) == ""


def test_next_run_for_a_dateless_cron_logs_one_plain_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="kiro_crew.cron")
    assert compute_next_run_ts(_cron_job(_NEVER)) is None
    (record,) = [r for r in caplog.records if r.name == "kiro_crew.cron"]
    assert record.exc_info is None
    assert "never-job" in record.getMessage()
    assert _NEVER in record.getMessage()


# -- service: the job still saves (back-compat) --------------------------------


def test_service_still_saves_a_dateless_cron_on_add_and_update(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    job = svc.add_job("n", "m", cron_expr=_NEVER)
    assert job.schedule.cron_expr == _NEVER
    other = svc.add_job("o", "m", cron_expr="*/5 * * * *")
    updated = svc.update_job(other.id, cron_expr="0 0 30 2 *")
    assert updated is not None and updated.schedule.cron_expr == "0 0 30 2 *"


# -- MCP --------------------------------------------------------------------------


@pytest.fixture
def _mcp_store(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.cron._DEFAULT_DIR", tmp_path)
    monkeypatch.setattr("kiro_crew.mcp_cron.config_dir", lambda: tmp_path)
    monkeypatch.delenv("KIROCREW_CHANNEL_ID", raising=False)
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:never-fires-slot")
    return tmp_path


@pytest.mark.usefixtures("_mcp_store")
def test_mcp_cron_add_and_update_answer_with_a_warning() -> None:
    name = f"never-{uuid.uuid4().hex[:8]}"
    added = _call_tool_inner("cron_add", {"name": name, "message": "hi", "cron_expr": _NEVER})
    assert added.startswith("Added job: ")
    assert "Warning: " in added and _NEVER in added
    (job,) = [j for j in CronService().list_jobs(include_disabled=True) if j.name == name]

    updated = _call_tool_inner("cron_update", {"job_id": job.id, "cron_expr": "0 0 30 2 *"})
    assert updated.startswith("Updated job: ")
    assert "Warning: " in updated and "0 0 30 2 *" in updated

    fine = _call_tool_inner("cron_update", {"job_id": job.id, "cron_expr": "*/5 * * * *"})
    assert "Warning" not in fine


@pytest.mark.usefixtures("_mcp_store")
@pytest.mark.parametrize(
    ("cron_expr", "first", "returns"),
    [
        ("30 9 * * *", True, False),
        ("30 9 1-20 1 *", True, True),
        ("30 9 1 */3 *", True, False),
        ("30 9 30 2 *", False, False),
    ],
)
def test_mcp_cron_add_says_the_first_run_and_that_months_come_back(
    cron_expr: str, first: bool, returns: bool
) -> None:
    name = f"first-{uuid.uuid4().hex[:8]}"
    added = _call_tool_inner("cron_add", {"name": name, "message": "hi", "cron_expr": cron_expr})
    assert ("Next run: " in added) is first
    assert ("comes back in later years" in added) is returns


# -- CLI --------------------------------------------------------------------------


def _add_ns(cron_expr: str) -> argparse.Namespace:
    return argparse.Namespace(
        cron_action="add",
        name="job",
        message="do the thing",
        every=None,
        cron_expr=cron_expr,
        at=None,
        timezone="",
        channel=None,
        agent="",
        script="",
        shell_command="",
        timeout=None,
        timeout_secs=None,
        model="",
        persistent_session=True,
        minimal_context=False,
        hide_in_chat=False,
        silent=False,
        folder="",
        approval_mode="",
    )


@pytest.fixture
def _cli_home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (config_dir() / "crons").mkdir(parents=True)


@pytest.mark.usefixtures("_cli_home")
def test_cli_add_and_update_print_a_stderr_warning_and_save(capsys) -> None:
    with patch("kiro_crew.cli_commands.sel"):
        _cron(_add_ns(_NEVER))
    out, err = capsys.readouterr()
    assert out.startswith("Added job: ")
    assert err.startswith("Warning: ") and _NEVER in err
    (job,) = CronService(base_dir=config_dir()).list_jobs(include_disabled=True)
    assert job.schedule.cron_expr == _NEVER

    update = argparse.Namespace(
        cron_action="update",
        job_id=job.id,
        name=None,
        message=None,
        every_secs=None,
        cron_expr="0 0 30 2 *",
        channel=None,
    )
    with patch("kiro_crew.cli_commands.sel"):
        _cron(update)
    out, err = capsys.readouterr()
    assert out.startswith("Updated job: ")
    assert err.startswith("Warning: ") and "0 0 30 2 *" in err


@pytest.mark.usefixtures("_cli_home")
def test_cli_add_of_a_firing_cron_prints_no_warning(capsys) -> None:
    with patch("kiro_crew.cli_commands.sel"):
        _cron(_add_ns("*/5 * * * *"))
    _out, err = capsys.readouterr()
    assert "Warning" not in err


# -- dashboard REST ------------------------------------------------------------


@web.middleware
async def _owner(request: web.Request, handler):  # type: ignore[no-untyped-def]
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


def _app(crons: object) -> web.Application:
    app = web.Application(middlewares=[_owner])
    app["state"] = SimpleNamespace(
        crons=crons,
        push_refresh=MagicMock(),
        ack_notification=AsyncMock(),
        has_slot=MagicMock(return_value=False),
    )
    app.router.add_get("/api/crons", api_crons)
    app.router.add_post("/api/crons", api_crons_create)
    app.router.add_route("*", "/api/crons/{job_id}", api_cron_update)
    return app


@pytest.mark.asyncio
async def test_dashboard_create_and_update_carry_a_warnings_list(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    async with TestClient(TestServer(_app(svc))) as client:
        resp = await client.post("/api/crons", json={"name": "n", "message": "m", "cron": _NEVER})
        body = json.loads(await resp.text())
        assert resp.status == 200, body
        assert body["ok"] is True
        (warning,) = body["warnings"]
        assert _NEVER in warning

        resp = await client.patch(f"/api/crons/{body['id']}", json={"cron": "0 0 30 2 *"})
        upd = json.loads(await resp.text())
        assert resp.status == 200, upd
        (warning,) = upd["warnings"]
        assert "0 0 30 2 *" in warning

        resp = await client.patch(f"/api/crons/{body['id']}", json={"cron": "*/5 * * * *"})
        fine = json.loads(await resp.text())
        assert resp.status == 200, fine
        assert "warnings" not in fine
    assert [j.schedule.cron_expr for j in svc.list_jobs()] == ["*/5 * * * *"]


@pytest.mark.asyncio
async def test_dashboard_list_marks_a_job_that_never_runs(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    never = svc.add_job("never", "m", cron_expr=_NEVER)
    fine = svc.add_job("fine", "m", cron_expr="*/5 * * * *")
    async with TestClient(TestServer(_app(svc))) as client:
        resp = await client.get("/api/crons")
        body = json.loads(await resp.text())
        assert resp.status == 200, body
    rows = {row["id"]: row for row in body["jobs"]}
    assert rows[never.id]["never_runs"] is True
    assert rows[never.id]["next_run_ts"] is None
    assert rows[fine.id]["never_runs"] is False


# -- the job's state in `cron list` and the gateway log ---------------------------


@pytest.mark.usefixtures("_cli_home")
def test_cli_list_marks_a_job_that_never_runs_and_says_how_to_fix_it(capsys) -> None:
    svc = CronService(base_dir=config_dir())
    never = svc.add_job("never", "m", cron_expr=_NEVER)
    fine = svc.add_job("fine", "m", cron_expr="*/5 * * * *")
    _cron(argparse.Namespace(cron_action="list", folder=None))
    out, _err = capsys.readouterr()
    lines = out.splitlines()
    (never_row,) = [line for line in lines if never.id in line and "[folder:" in line]
    assert never_row.lstrip().startswith("⚠️")
    (fine_row,) = [line for line in lines if fine.id in line and "[folder:" in line]
    assert fine_row.lstrip().startswith("✅")
    (hint,) = [line for line in lines if "never runs:" in line]
    assert _NEVER in hint and "matches no calendar date" in hint
    assert f"kirocrew cron update {never.id} --cron" in hint


def test_timer_log_line_for_a_dateless_cron_names_the_cause_not_the_exception(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(schedule, "_BAD_CRON_WARNED", {})
    caplog.set_level(logging.WARNING, logger="kiro_crew.cron")
    assert schedule._next_cron_boundary_ts(_cron_job(_NEVER), 1_800_000_000.0) is None
    (record,) = [r for r in caplog.records if r.name == "kiro_crew.cron"]
    message = record.getMessage()
    assert "CroniterBadDateError" not in message and "failed to find" not in message
    assert _NEVER in message and "matches no calendar date" in message
    assert "kirocrew cron update never-job --cron" in message


# -- the job's state in the chat command and the agent's tool ----------------------


def test_chat_cron_list_marks_a_job_that_never_runs(tmp_path) -> None:
    from kiro_crew.messaging.commands import _cron_list

    svc = CronService(base_dir=tmp_path)
    never = svc.add_job("never", "m", cron_expr=_NEVER)
    fine = svc.add_job("fine", "m", cron_expr="*/5 * * * *")
    paused = svc.add_job("paused", "m", cron_expr=_NEVER)
    assert svc.enable_job(paused.id, False)
    lines = _cron_list(svc, {}).splitlines()
    (never_row,) = [line for line in lines if never.id in line]
    assert never_row.startswith("⚠ ")
    assert "never runs" in never_row and "matches no calendar date" in never_row
    assert "⏭" not in never_row
    (fine_row,) = [line for line in lines if fine.id in line]
    assert fine_row.startswith("✅ ") and "never runs" not in fine_row
    assert "⏭ in" in fine_row
    (paused_row,) = [line for line in lines if paused.id in line]
    assert paused_row.startswith("⏸️ ") and "never runs" not in paused_row


@pytest.fixture
def _mcp_jobs(_mcp_store):
    svc = CronService(base_dir=_mcp_store)
    owner = "dashboard:never-fires-slot"
    svc.add_job("feb31", "m", cron_expr=_NEVER, session_key=owner)
    svc.add_job("fine", "m", cron_expr="*/5 * * * *", session_key=owner)


@pytest.mark.usefixtures("_mcp_jobs")
def test_mcp_cron_list_compact_marks_a_job_that_never_runs() -> None:
    out = _call_tool_inner("cron_list", {})
    assert out.startswith("2 cron job(s): 2 active, 0 paused\n")
    never_block, fine_block = [b for b in out.split("\n• ")[1:]]
    assert never_block.startswith("feb31 never runs [agent]\n")
    assert "Next run:" not in never_block
    (hint,) = [line for line in never_block.splitlines() if "never runs:" in line]
    assert _NEVER in hint and "matches no calendar date" in hint
    assert "cron_update(" in hint
    assert fine_block.startswith("fine active [agent]\n")
    assert "Next run:" in fine_block and "never runs" not in fine_block


@pytest.mark.usefixtures("_mcp_jobs")
def test_mcp_cron_list_json_carries_never_runs() -> None:
    out = json.loads(_call_tool_inner("cron_list", {"json": True}))
    by_name = {rec["name"]: rec for rec in out["jobs"]}
    assert by_name["feb31"]["never_runs"] is True
    assert by_name["feb31"]["enabled"] is True
    assert by_name["fine"]["never_runs"] is False


@pytest.mark.usefixtures("_mcp_jobs")
def test_mcp_cron_list_verbose_shape_is_unchanged_for_a_job_that_never_runs() -> None:
    """``verbose=true`` is documented byte-stable for callers that parse it, so the
    marker lives in the compact and JSON shapes only."""
    out = _call_tool_inner("cron_list", {"verbose": True})
    never_block, fine_block = [b for b in out.split("\n• ")[1:]]
    assert never_block.startswith("feb31 (active) [agent]\n")
    assert "never runs" not in never_block
    assert fine_block.startswith("fine (active) [agent]\n")


# -- an interval raised to the store minimum --------------------------------------


@pytest.mark.parametrize(
    "requested, sched, expected",
    [
        (5, CronSchedule(kind="every", every_secs=60), "an interval of 5s is below the 60s"),
        (60, CronSchedule(kind="every", every_secs=60), ""),
        (300, CronSchedule(kind="every", every_secs=300), ""),
        (None, CronSchedule(kind="every", every_secs=60), ""),
        (True, CronSchedule(kind="every", every_secs=60), ""),
        (5, CronSchedule(kind="cron", cron_expr="*/5 * * * *"), ""),
    ],
)
def test_raised_interval_warning_names_only_a_raised_interval(requested, sched, expected) -> None:
    warning = schedule.raised_interval_warning(requested, sched)
    assert warning.startswith(expected) if expected else warning == ""


@pytest.mark.asyncio
async def test_dashboard_create_names_an_interval_raised_to_the_minimum(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    async with TestClient(TestServer(_app(svc))) as client:
        resp = await client.post("/api/crons", json={"name": "n", "message": "m", "every": 5})
        body = json.loads(await resp.text())
        assert resp.status == 200, body
        (warning,) = body.get("warnings", [None])
        assert warning == "an interval of 5s is below the 60s minimum, so this job runs every 60s"

        resp = await client.post("/api/crons", json={"name": "k", "message": "m", "every": 120})
        fine = json.loads(await resp.text())
        assert resp.status == 200, fine
        assert "warnings" not in fine
    assert sorted(j.schedule.every_secs for j in svc.list_jobs()) == [60, 120]


@pytest.mark.asyncio
async def test_dashboard_create_names_a_cron_dropped_for_every(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    async with TestClient(TestServer(_app(svc))) as client:
        resp = await client.post(
            "/api/crons", json={"name": "n", "message": "m", "every": 300, "cron": "0 9 * * *"}
        )
        body = json.loads(await resp.text())
        assert resp.status == 200, body
        assert body.get("warnings") == [
            "'cron' ('0 9 * * *') was ignored because 'every' was also given; "
            "this job runs on the 'every' interval"
        ]

        resp = await client.post(
            "/api/crons", json={"name": "k", "message": "m", "cron": "0 9 * * *"}
        )
        alone = json.loads(await resp.text())
        assert resp.status == 200, alone
        assert "warnings" not in alone
    kinds = sorted((j.schedule.kind, j.schedule.every_secs) for j in svc.list_jobs())
    assert kinds == [("cron", None), ("every", 300)]
