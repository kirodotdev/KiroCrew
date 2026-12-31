"""The restart Settings -> About keeps: ``POST /api/restart`` takes no app gate.

Restart is the dashboard's ``POST /api/restart``, the one Settings -> About uses. It
answers the owner on a host with no app installed at all, and reads no app grant. It
and a removal lease never both go ahead; ``test_gateway_restart_exclusion.py`` pins that
for every restart, and ``test_gateway_cutover_routes.py`` pins that an app token is
refused it.

Owning spec: docs/system-specs/modules/app-kit-platform.md, section 52.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.sel as sel_module
from kiro_crew.apps import core_route_grants, manager
from kiro_crew.dashboard.handlers import gateway_cutover as routes
from kiro_crew.dashboard.handlers import updates_apply

OWNER = "owner-subject"


class _RecordingSel:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, *args: Any, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture(autouse=True)
def app_home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    return home


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> _RecordingSel:
    recorder = _RecordingSel()
    monkeypatch.setattr(routes, "sel", lambda: recorder)
    monkeypatch.setattr(sel_module, "sel", lambda: recorder)
    return recorder


def _server() -> web.Application:
    """The core routes and the restart, behind what the token middleware publishes
    for the owner."""

    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        request["app"] = ""
        request["user"] = OWNER
        request["is_dashboard_user"] = True
        return await handler(request)

    app = web.Application(middlewares=[auth])
    app["state"] = SimpleNamespace(owner_id=OWNER, _gateway_restart_in_progress=False)
    routes.register(app)
    app.router.add_post("/api/restart", updates_apply.api_gateway_restart)
    return app


async def _call(method: str, path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
    async with TestClient(TestServer(_server())) as client:
        resp = await client.request(method, path, json=body)
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_the_owners_restart_works_with_no_app_installed(
    app_home: Path, audit, monkeypatch
) -> None:
    """Settings → About restarts the gateway on a host where no app declares anything."""
    assert manager._recorded_app_names(manager.apps_dir()) == ()
    holder_read = AsyncMock(side_effect=AssertionError("the restart reads no app grant"))
    monkeypatch.setattr(core_route_grants, "app_holds_exact_entry", holder_read)
    started = AsyncMock(return_value=web.json_response({"ok": True, "status": "restarting"}))
    monkeypatch.setattr(updates_apply, "_start_gateway_restart", started)
    status, body = await _call("POST", "/api/restart", {"force": True})
    assert (status, body) == (200, {"ok": True, "status": "restarting"})
    started.assert_awaited_once()
    assert not [r for r in audit.rows if r.get("outcome") == "denied"]
