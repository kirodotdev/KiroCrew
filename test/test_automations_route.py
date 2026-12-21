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
