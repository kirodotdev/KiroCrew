"""``dashboard.update_reminders``: the Settings → About "Remind me about updates" switch.

On by default, so the update popup, the desktop notification and the top-bar pill
stay for a config that never mentions the key. A PATCH stores a real boolean and
the loader reads it back; a non-boolean is refused.
"""

from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_config_patch import _make_app_with_state, _patch, tmp_config  # noqa: F401

from kiro_crew.config import KiroCrewConfig

KEY = "dashboard.update_reminders"


def test_defaults_to_on(tmp_config) -> None:  # noqa: F811
    assert KiroCrewConfig().dashboard.update_reminders is True
    assert KiroCrewConfig.load().dashboard.update_reminders is True


def test_a_config_without_the_key_keeps_reminders_on(tmp_config) -> None:  # noqa: F811
    tmp_config.write_text(json.dumps({"dashboard": {"update_nudge": {}}}), encoding="utf-8")
    assert KiroCrewConfig.load().dashboard.update_reminders is True


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [False, True])
async def test_boolean_written_and_loaded(tmp_config, value) -> None:  # noqa: F811
    app, _ = _make_app_with_state()
    async with TestClient(TestServer(app)) as client:
        resp = await _patch(client, KEY, value)
        assert resp.status == 200
    data = json.loads(tmp_config.read_text(encoding="utf-8"))
    assert data["dashboard"]["update_reminders"] is value
    assert KiroCrewConfig.load().dashboard.update_reminders is value


@pytest.mark.asyncio
async def test_non_boolean_rejected(tmp_config) -> None:  # noqa: F811
    app, _ = _make_app_with_state()
    async with TestClient(TestServer(app)) as client:
        resp = await _patch(client, KEY, "false")
        assert resp.status == 400
    assert KiroCrewConfig.load().dashboard.update_reminders is True


@pytest.mark.asyncio
async def test_turning_off_keeps_the_saved_snooze_and_skips(tmp_config) -> None:  # noqa: F811
    nudge = {"version": "9.9.9", "snoozed_until": 0, "skipped": True, "skipped_versions": ["9.9.9"]}
    tmp_config.write_text(json.dumps({"dashboard": {"update_nudge": nudge}}), encoding="utf-8")
    app, _ = _make_app_with_state()
    async with TestClient(TestServer(app)) as client:
        resp = await _patch(client, KEY, False)
        assert resp.status == 200
    data = json.loads(tmp_config.read_text(encoding="utf-8"))
    assert data["dashboard"]["update_reminders"] is False
    assert data["dashboard"]["update_nudge"] == nudge
