"""A Shared Crew teammate uninstalls an app but never deletes its data (``app_data.delete``)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from apps_routes_coverage_helpers import APP, _install, _make_app, _setup_env
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_shared_crew_teammate_owner_access import _publish

import kiro_crew.apps.routes as routes_mod
from kiro_crew.apps.manager import AppResult

pytestmark = pytest.mark.usefixtures("host_isolation")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("who", "body", "kept"),
    [
        ("teammate", {"purge_data": True}, None),
        ("teammate", {}, True),
        ("teammate", {"purge_data": False}, True),
        ("owner", {"purge_data": True}, False),
    ],
)
async def test_only_the_owner_deletes_an_apps_data(
    who: str,
    body: dict[str, Any],
    kept: bool | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """*kept* is what the uninstall was told, or ``None`` when it never ran."""
    _setup_env(tmp_path, monkeypatch)
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _install(tmp_path)
    ran: list[bool] = []

    def uninstall(name: str, *_args: Any, **options: Any) -> AppResult:
        ran.append(options["keep_data"])
        return AppResult(ok=True, name=name, message="stub")

    monkeypatch.setattr(routes_mod, "uninstall_app", uninstall)
    app = _make_app(dashboard_user="owner")

    @web.middleware
    async def as_teammate(request: web.Request, handler: Any) -> web.StreamResponse:
        _publish(request, "ssm")
        return await handler(request)

    if who == "teammate":
        app.middlewares.append(as_teammate)
    async with TestClient(TestServer(app)) as client:
        response = await client.post(f"/api/apps/{APP}/uninstall", json=body)
        answer = await response.json()
    if kept is None:
        assert (response.status, answer.get("code"), ran) == (403, "owner_only", [])
    else:
        assert (response.status, ran) == (200, [kept])
