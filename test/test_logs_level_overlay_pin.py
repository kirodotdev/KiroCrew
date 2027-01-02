"""``POST /api/logs/level`` refuses a pick while ``config.local.json`` sets the key.

The overlay merges over ``config.json``, so the next start would run its level. Refused as
the Settings save refuses an overlay-owned key (409, nothing written, level unchanged);
with no overlay entry the pick is applied and written. Real handler on aiohttp's test server.
"""

from __future__ import annotations

import json
import logging

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.config.loader import config_dir, config_path
from kiro_crew.dashboard.handlers import updates

_BASE = json.dumps({"agent": {"log_level": "ERROR"}})
_PIN = json.dumps({"agent": {"log_level": "DEBUG"}})  # the same, a refused value and null pin too
_REFUSED = {
    "error": "agent.log_level is set in config.local.json, which overrides this "
    "setting. Change or remove it there.",
    "code": "config_overlay_owned",
    "overlay_override": True,
}


@pytest.fixture(autouse=True)
def _restore_level():
    root = logging.getLogger("kiro_crew")
    saved = root.level
    root.setLevel(logging.CRITICAL)  # a level no pick names, so any applied pick shows
    yield
    root.setLevel(saved)


@pytest.mark.parametrize(
    ("overlay", "pick", "pinned"),
    [
        pytest.param(_PIN, "WARNING", True, id="pinned-other"),
        pytest.param(_PIN.replace("DEBUG", "error"), "INFO", True, id="pinned-lowercase"),
        pytest.param(_PIN.replace("DEBUG", "warning"), "WARNING", True, id="pinned-same"),
        pytest.param(_PIN.replace("DEBUG", "critical"), "INFO", True, id="pinned-invalid"),
        pytest.param(_PIN.replace('"DEBUG"', "null"), "DEBUG", True, id="pinned-null"),
        pytest.param(None, "INFO", False, id="no-overlay"),
        pytest.param('{"agent": {"bot_name": "Mochi"}}', "WARNING", False, id="other-key"),
        pytest.param('{"agent": "not-a-section"}', "DEBUG", False, id="agent-not-object"),
        pytest.param("{not json", "ERROR", False, id="malformed-overlay"),
    ],
)
@pytest.mark.asyncio
async def test_a_pick_is_refused_exactly_while_the_overlay_sets_the_key(overlay, pick, pinned):
    config_dir().mkdir(parents=True, exist_ok=True)
    config_path().write_text(_BASE, encoding="utf-8")
    if overlay is not None:
        (config_dir() / "config.local.json").write_text(overlay, encoding="utf-8")
    app = as_owner(web.Application())
    app.router.add_post("/api/logs/level", updates.api_log_level)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/logs/level", json={"level": pick.lower()})
        status, payload = resp.status, await resp.json()

    level = logging.getLogger("kiro_crew").level
    if pinned:
        assert (status, payload) == (409, _REFUSED)
        assert config_path().read_text(encoding="utf-8") == _BASE
        assert level == logging.CRITICAL
    else:
        assert (status, payload) == (200, {"ok": True, "level": pick, "persisted": True})
        assert json.loads(config_path().read_text(encoding="utf-8"))["agent"]["log_level"] == pick
        assert level == getattr(logging, pick)
