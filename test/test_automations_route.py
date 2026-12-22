"""``GET /api/automations``: owner-only, off with its Feature Preview, read-only."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from webhooks_api_helpers import _req

from kiro_crew import edition_locks, memory, sel
from kiro_crew.config.paths import data_home
from kiro_crew.cron import CronService
from kiro_crew.dashboard.handlers import automations
from kiro_crew.dashboard.route_access import ROUTES


@pytest.fixture
def wired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(memory, "workspace_dir", lambda: tmp_path / "workspace")
    monkeypatch.setattr(sel, "sel", lambda: MagicMock())
    return data_home()


def _preview(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    monkeypatch.setattr(
        edition_locks, "preview_on", lambda name, cfg=None: on and name == automations.PREVIEW
    )


@pytest.mark.asyncio
async def test_the_route_is_off_while_its_preview_is_off(wired, monkeypatch) -> None:
    _preview(monkeypatch, False)
    resp = await automations.api_automations(_req("GET", "/api/automations"))
    assert resp.status == 404
    assert json.loads(resp.body)["code"] == "preview_off"


@pytest.mark.asyncio
async def test_the_route_lists_the_stores_while_its_preview_is_on(wired, monkeypatch) -> None:
    _preview(monkeypatch, True)
    job = CronService(base_dir=wired).add_job(name="report", message="m", every_secs=600)
    resp = await automations.api_automations(_req("GET", "/api/automations"))
    assert resp.status == 200
    data = json.loads(resp.body)
    assert [r["id"] for r in data["rows"]] == [job.id]
    assert data["total"] == sum(s["rows"] for s in data["stores"]) == 1


@pytest.mark.asyncio
async def test_a_non_owner_dashboard_session_is_refused(wired, monkeypatch) -> None:
    _preview(monkeypatch, True)
    resp = await automations.api_automations(
        _req("GET", "/api/automations", user="U0NONOWNER", owner_id="U0THEOWNER")
    )
    assert resp.status == 403


def test_the_route_is_labelled_as_a_read() -> None:
    label = ROUTES[("GET", "/api/automations")]
    assert label.action == "automations.read"


class _Sub:
    def __init__(self, started: bool, unreadable: bool) -> None:
        self.started, self.store_unreadable = started, unreadable


@pytest.mark.parametrize(
    "service, running",
    [
        (None, False),
        (_Sub(False, False), False),
        (_Sub(True, True), False),
        (_Sub(True, False), True),
    ],
)
def test_subscriptions_count_as_running_only_once_the_service_holds_the_store(
    service, running
) -> None:
    from kiro_crew.dashboard.handlers.automations import _subscriptions_running

    assert _subscriptions_running(service) is running


@pytest.mark.asyncio
async def test_cron_counts_as_running_from_start_to_stop(tmp_path) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers.automations import _cron_running

    svc = CronService(base_dir=tmp_path)
    state = SimpleNamespace(crons=svc)
    assert _cron_running(state) is False
    await svc.start()
    try:
        assert _cron_running(state) is True
    finally:
        await svc.stop()
    assert _cron_running(state) is False
    assert _cron_running(SimpleNamespace()) is False


class _Nudge:
    def __init__(self, refused: bool) -> None:
        self.load_refused = refused


@pytest.mark.parametrize(
    "service, running", [(None, False), (_Nudge(True), False), (_Nudge(False), True)]
)
def test_autonudge_counts_as_running_only_when_its_load_was_not_refused(service, running) -> None:
    from kiro_crew.dashboard.handlers.automations import _autonudge_running

    assert _autonudge_running(service) is running


def test_a_real_autonudge_service_reports_its_load_refusal(tmp_path) -> None:
    from kiro_crew.autonudge import AutoNudgeService

    svc = AutoNudgeService(base_dir=tmp_path)
    assert svc.load_refused is False
    svc._store.load_refused = True
    assert svc.load_refused is True
