"""The Dashboard tab's Refresh press: runs the page's scripts, one press per 30 s."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import page_refresh
from kiro_crew.dashboard.handlers import member_dashboard_refresh as route


def _wire(monkeypatch) -> list[tuple]:
    ran: list[tuple] = []

    async def resolve(_request: Any) -> tuple[str, str]:
        return "ada-bot", "ada"

    async def owner_ok(_request: Any, _op: str) -> None:
        return None

    async def run(crons: Any, slug: str, member: str) -> int:
        ran.append((crons, slug, member))
        return 1

    monkeypatch.setattr(route, "_resolve", resolve)
    monkeypatch.setattr(route, "require_owner_dashboard_request", owner_ok)
    monkeypatch.setattr(route, "_refuse_agent_caller", lambda *_a: None)
    monkeypatch.setattr(page_refresh, "run_page_refresh", run)
    monkeypatch.setattr(route, "_sources", lambda _slug: [{"type": "ci", "at": None}])
    return ran


def _press(app: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    request = make_mocked_request(
        "POST", "/api/members/ada-bot/dashboard/refresh?member=ada", app=app
    )
    response = asyncio.run(route.api_member_dashboard_refresh(request))
    return response.status, json.loads(response.body)


def test_a_press_runs_the_scripts_and_a_second_press_inside_30s_is_refused(monkeypatch) -> None:
    ran = _wire(monkeypatch)
    clock = [1000.0]
    monkeypatch.setattr(route.time, "monotonic", lambda: clock[0])
    state = SimpleNamespace(crons=object())
    app = {"state": state}
    status, body = _press(app)
    assert status == 200 and body["started"] == 1 and body["wait_s"] == 30
    assert ran == [(state.crons, "ada-bot", "ada")]
    clock[0] += 5
    for _ in range(5):  # a burst of presses starts nothing more
        status, body = _press(app)
        assert status == 429 and body["code"] == "refresh_too_soon" and body["wait_s"] == 25
    assert len(ran) == 1
    clock[0] += 25
    status, _body = _press(app)
    assert status == 200 and len(ran) == 2
