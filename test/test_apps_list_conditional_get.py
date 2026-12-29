"""GET /api/apps revalidates: an unchanged list answers 304 with no body."""

from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import make_mocked_request

import kiro_crew.apps.routes as routes_mod


@pytest.mark.asyncio
async def test_an_unchanged_app_list_answers_304_and_a_changed_one_200(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The browser sends the list's ETag back; only a list that changed is sent again."""
    installed = [{"name": "notes", "enabled": False}]
    monkeypatch.setattr(routes_mod, "list_apps", lambda: [dict(app) for app in installed])
    monkeypatch.setattr(routes_mod, "list_app_processes", lambda: [])

    first = await routes_mod.handle_list_apps(make_mocked_request("GET", "/api/apps"))
    etag = first.headers.get("ETag")
    assert first.status == 200
    assert etag, "the list must carry a validator the browser can send back"
    assert first.headers.get("Cache-Control") == "private, no-cache"

    unchanged = await routes_mod.handle_list_apps(
        make_mocked_request("GET", "/api/apps", headers={"If-None-Match": etag})
    )
    assert unchanged.status == 304
    assert not unchanged.body

    installed[0]["enabled"] = True
    changed = await routes_mod.handle_list_apps(
        make_mocked_request("GET", "/api/apps", headers={"If-None-Match": etag})
    )
    assert changed.status == 200
    assert changed.headers.get("ETag") != etag
    assert json.loads(changed.body)[0]["enabled"] is True
