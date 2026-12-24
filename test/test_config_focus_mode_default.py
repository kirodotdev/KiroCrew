"""``dashboard.focus_mode_default``: the Settings → General → Controls toggle.

Off by default, so the dashboard keeps starting with focus mode off. On, the shell
turns focus mode on once per page load where the mode is offered. A PATCH stores a
real boolean and the loader reads it back; a non-boolean is refused.
"""

from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_config_patch import _make_app_with_state, _patch, tmp_config  # noqa: F401

from kiro_crew.config import KiroCrewConfig

KEY = "dashboard.focus_mode_default"


def test_defaults_to_off(tmp_config) -> None:  # noqa: F811
    assert KiroCrewConfig().dashboard.focus_mode_default is False
    assert KiroCrewConfig.load().dashboard.focus_mode_default is False


def test_a_non_boolean_reads_as_off(tmp_config) -> None:  # noqa: F811
    tmp_config.write_text(
        json.dumps({"dashboard": {"focus_mode_default": "yes"}}), encoding="utf-8"
    )
    assert KiroCrewConfig.load().dashboard.focus_mode_default is False


@pytest.mark.asyncio
async def test_patch_stores_a_boolean_and_refuses_a_string(tmp_config) -> None:  # noqa: F811
    app, _ = _make_app_with_state()
    async with TestClient(TestServer(app)) as client:
        assert (await _patch(client, KEY, True)).status == 200
        assert (await _patch(client, KEY, "false")).status == 400
    data = json.loads(tmp_config.read_text(encoding="utf-8"))
    assert data["dashboard"]["focus_mode_default"] is True
    assert KiroCrewConfig.load().dashboard.focus_mode_default is True


def test_in_generated_schema() -> None:
    from kiro_crew.config.schema import JSON_SCHEMA

    node = JSON_SCHEMA["properties"]["dashboard"]["properties"]["focus_mode_default"]
    assert node["type"] == "boolean"
    assert node["default"] is False
    assert node["x-meta"]["label"]
    assert node["x-meta"]["help"]
