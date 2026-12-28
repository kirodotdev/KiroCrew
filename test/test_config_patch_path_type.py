"""``PATCH /api/config/kirocrew`` refuses a ``path`` that is not a string."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import api_kirocrew_config_patch


@web.middleware
async def _owner_identity(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    request.app["state"].owner_id = ""
    return await handler(request)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [["auto_update"], {"key": "auto_update"}, 5, True, None], ids=repr)
async def test_a_path_that_is_not_a_string_is_a_400_and_writes_nothing(tmp_path, path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"auto_update": False}), encoding="utf-8")
    before = config.read_bytes()
    app = web.Application(middlewares=[_owner_identity])
    app["state"] = MagicMock()
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    with patch("kiro_crew.config.loader.config_path", return_value=config):
        async with TestClient(TestServer(app)) as client:
            resp = await client.patch("/api/config/kirocrew", json={"path": path, "value": True})
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_field_type"
    assert config.read_bytes() == before
