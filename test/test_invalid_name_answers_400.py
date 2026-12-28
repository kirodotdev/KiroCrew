"""A name in an ``/api/`` address that cannot be one is answered 400, not 500.

The code that joins a name onto a folder refuses it. The refusal reached the web
framework as a bare ``ValueError``: a 500 and a traceback for a caller's mistake.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from config_pending_helpers import dashboard_refusal_layer

from kiro_crew.apps.browser_sites_routes import handle_list_sites
from kiro_crew.apps.manager import app_dir
from kiro_crew.cron_history import CronHistoryStore
from kiro_crew.invalid_name import InvalidNameError


@pytest.mark.parametrize("name", ["a/../b", "..", "a\\b", "a\x00b"])
def test_a_path_builder_still_refuses_the_name(name: str, tmp_path: Path) -> None:
    with pytest.raises(InvalidNameError):
        app_dir(name)


def test_the_cron_history_still_refuses_a_path(tmp_path: Path) -> None:
    with pytest.raises(InvalidNameError):
        CronHistoryStore(tmp_path)._job_path("../../etc")


async def _plain(request: web.Request) -> web.Response:
    return web.json_response({"name": request.match_info["name"]})


async def _app_record(request: web.Request) -> web.Response:
    return web.json_response({"dir": app_dir(request.match_info["name"]).name})


async def _own_page(request: web.Request) -> web.Response:
    return web.json_response({"path": request.match_info["path"]})


async def _broken(request: web.Request) -> web.Response:
    raise ValueError("a real defect")


@pytest.mark.asyncio
async def test_the_dashboard_answers_400_for_a_bad_name_only() -> None:
    app = web.Application(middlewares=[dashboard_refusal_layer()])  # type: ignore[list-item]
    app.router.add_get("/api/skills/{name}", _plain)
    app.router.add_get("/api/apps/{name}", _app_record)
    app.router.add_get("/api/apps/{name}/browser-sites", handle_list_sites)
    app.router.add_get("/api/apps/{name}/pages/{path:.*}", _own_page)
    app.router.add_get("/api/broken", _broken)
    async with TestClient(TestServer(app)) as client:
        for path in (
            "/api/skills/%00bad",
            "/api/apps/%00bad",
            "/api/apps/..%2F..%2Fetc",
            "/api/apps/%00bad/browser-sites",
            "/api/apps/..%2F..%2Fetc/browser-sites",
        ):
            answer = await client.get(path)
            assert answer.status == 400, path
            assert (await answer.json())["code"] == "invalid_name"
        assert (await client.get("/api/skills/fine")).status == 200
        assert (await client.get("/api/apps/fine")).status == 200
        # An app's own page address is the app's to read, and a defect stays a 500.
        assert (await client.get("/api/apps/fine/pages/a%00b")).status == 200
        assert (await client.get("/api/broken")).status == 500
