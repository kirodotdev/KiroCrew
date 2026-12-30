"""The 30-day ``every`` ceiling of the MCP schemas holds at the doors a person uses.

``kirocrew cron add`` / ``cron update`` (``--every``), ``POST /api/crons`` and the
dashboard's update route refuse a new interval above 2,592,000 s and say, in words,
what to use instead. The store itself does not, so a job saved with a longer interval still loads
and can be edited with its own interval resent.
"""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import cli_commands
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronService
from kiro_crew.dashboard.handlers.cron import api_cron_update, api_crons_create

_REFUSAL = (
    "An interval can be at most 30 days. For a longer gap, use a cron expression, "
    "such as 0 9 1 */2 * for 9:00 on the 1st of every second month."
)
_LONG = 5_184_000  # 60 days


@pytest.fixture()
def home(tmp_path, monkeypatch):
    root = tmp_path / "kirocrew-home"
    root.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(root))
    config_dir().mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cli_commands, "sel", lambda: MagicMock())
    return root


@pytest.fixture()
def no_create(monkeypatch):
    def _boom(name: str) -> dict:
        raise AssertionError(f"folder create issued for {name!r}")

    monkeypatch.setattr(cli_commands, "_create_cron_folder", _boom)


def _store() -> CronService:
    return CronService(base_dir=config_dir())


def _add_args(name: str, every: int, folder=None) -> argparse.Namespace:
    return argparse.Namespace(
        cron_action="add",
        name=name,
        message="go",
        every=every,
        cron_expr=None,
        channel=None,
        approval_mode="",
        agent="",
        silent=False,
        folder=folder,
    )


def _update_args(job_id: str, every: int) -> argparse.Namespace:
    return argparse.Namespace(
        cron_action="update",
        job_id=job_id,
        name=None,
        message=None,
        every_secs=every,
        cron_expr=None,
        channel=None,
        approval_mode=None,
        folder=None,
    )


def test_cli_add_refuses_an_interval_past_thirty_days_and_makes_no_folder(home, no_create, capsys):
    with pytest.raises(SystemExit) as exc:
        cli_commands._cron_dispatch(_add_args("long", 2_592_001, folder="Fresh"))
    assert exc.value.code == 1
    assert _REFUSAL in capsys.readouterr().err
    assert _store().list_jobs(include_disabled=True) == []


def test_cli_update_refuses_a_new_long_interval_and_keeps_a_stored_one(home, capsys):
    store = _store()
    short = store.add_job("short", "go", every_secs=3600).id
    long = store.add_job("long", "go", every_secs=_LONG).id
    with pytest.raises(SystemExit) as exc:
        cli_commands._cron_dispatch(_update_args(short, 2_592_001))
    assert exc.value.code == 1
    assert _REFUSAL in capsys.readouterr().err
    cli_commands._cron_dispatch(_update_args(long, _LONG))
    by_id = {j.id: j.schedule.every_secs for j in _store().list_jobs(include_disabled=True)}
    assert by_id == {short: 3600, long: _LONG}


async def _request(
    svc: CronService, method: str, path: str, body: dict, *, app_claim: str = ""
) -> tuple[int, dict]:
    @web.middleware
    async def identity(request: web.Request, handler):  # type: ignore[no-untyped-def]
        request["user"] = "local-app"
        request["app"] = app_claim
        return await handler(request)

    app = web.Application(middlewares=[identity])
    app["state"] = SimpleNamespace(
        crons=svc,
        owner_id="",
        push_refresh=MagicMock(),
        ack_notification=AsyncMock(),
        has_slot=MagicMock(return_value=False),
    )
    app.router.add_post("/api/crons", api_crons_create)
    app.router.add_patch("/api/crons/{job_id}", api_cron_update)
    async with TestClient(TestServer(app)) as client:
        # flake-ok: the in-process test server answers on its own; pytest-timeout bounds the test
        resp = await client.request(method, path, json=body)
        return resp.status, json.loads(await resp.text())


@pytest.mark.asyncio
async def test_post_refuses_an_interval_past_thirty_days(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    body = {"name": "n", "message": "m", "every": 2_592_001}
    status, payload = await _request(svc, "POST", "/api/crons", body)
    assert (status, payload) == (400, {"error": _REFUSAL, "code": "invalid_every"})
    assert svc.list_jobs(include_disabled=True) == []


@pytest.mark.asyncio
async def test_update_route_refuses_a_new_long_interval_and_keeps_a_stored_one(
    tmp_path,
) -> None:
    svc = CronService(base_dir=tmp_path)
    short = svc.add_job("short", "go", every_secs=3600).id
    long = svc.add_job("long", "go", every_secs=_LONG).id
    status, payload = await _request(svc, "PATCH", f"/api/crons/{short}", {"every": 2_592_001})
    assert (status, payload) == (400, {"error": _REFUSAL, "code": "invalid_every"})
    status, payload = await _request(
        svc, "PATCH", f"/api/crons/{long}", {"name": "renamed", "every": _LONG}
    )
    assert status == 200, payload
    status, payload = await _request(svc, "PATCH", f"/api/crons/{long}", {"every": _LONG + 60})
    assert (status, payload) == (400, {"error": _REFUSAL, "code": "invalid_every"})
    by_id = {j.id: (j.name, j.schedule.every_secs) for j in svc.list_jobs(include_disabled=True)}
    assert by_id == {short: ("short", 3600), long: ("renamed", _LONG)}


@pytest.mark.asyncio
@pytest.mark.parametrize("every", ["999999999", 999999999.0])
async def test_update_route_refuses_a_long_interval_in_any_number_form(tmp_path, every) -> None:
    """The store turns a numeric string or a float into an int, so the ceiling does too."""
    svc = CronService(base_dir=tmp_path)
    job_id = svc.add_job("short", "go", every_secs=3600).id
    status, payload = await _request(svc, "PATCH", f"/api/crons/{job_id}", {"every": every})
    assert (status, payload) == (400, {"error": _REFUSAL, "code": "invalid_every"})
    (job,) = svc.list_jobs(include_disabled=True)
    assert job.schedule.every_secs == 3600


@pytest.mark.asyncio
async def test_an_apps_own_edit_keeps_what_main_accepted(tmp_path, monkeypatch) -> None:
    """The ceiling is for the doors a person uses: an app token's PATCH is as on main."""
    import kiro_crew.sel as sel_mod
    from kiro_crew.apps.cron_sdk import owner_tag

    monkeypatch.setattr(sel_mod, "sel", lambda: MagicMock())
    svc = CronService(base_dir=tmp_path)
    job_id = svc.add_job("own", "go", every_secs=3600, created_by=owner_tag("demo")).id
    status, payload = await _request(
        svc, "PATCH", f"/api/crons/{job_id}", {"every": _LONG}, app_claim="demo"
    )
    assert status == 200, payload
    (job,) = svc.list_jobs(include_disabled=True)
    assert job.schedule.every_secs == _LONG


@pytest.mark.asyncio
async def test_update_route_keeps_a_stored_fractional_interval_on_a_rename(tmp_path) -> None:
    """The store keeps a fractional interval an app saved; the form resends it as is."""
    svc = CronService(base_dir=tmp_path)
    job_id = svc.add_job("frac", "go", every_secs=2_592_001.5).id
    status, payload = await _request(
        svc, "PATCH", f"/api/crons/{job_id}", {"name": "renamed", "every": 2_592_001.5}
    )
    assert status == 200, payload
    (job,) = svc.list_jobs(include_disabled=True)
    assert job.name == "renamed"
