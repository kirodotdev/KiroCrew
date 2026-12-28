"""Kiro bot messaging behind its Feature Preview, on a real gateway boot.

The preview is off until the person turns it on. Off runs no chat server and
deletes nothing, so what was said while it was on is back once it is on again.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = pytest.mark.integration

ROOT = "/v1/crew/bot-messaging"


async def _ask(gw, method: str, path: str, **kwargs) -> tuple[int, dict]:
    resp = await gw.request(method, path, timeout=FALLBACK_TIMEOUT_SECS, **kwargs)
    try:
        return resp.status, json.loads(await resp.read() or b"{}")
    finally:
        resp.release()


def _set_preview(home: Path, value: bool | None) -> None:
    """Save the switch as *value* in *home*'s overlay; ``None`` leaves it unnamed."""
    path = home / "config.local.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    previews = data.setdefault("dashboard", {}).setdefault("feature_previews", {})
    previews.pop("bot_messaging", None)
    if value is not None:
        previews["bot_messaging"] = value
    path.write_text(json.dumps(data), encoding="utf-8")


async def _listening(gw) -> None:
    async def connected() -> bool:
        code, doc = await _ask(gw, "GET", f"{ROOT}/status")
        return code == 200 and doc.get("connected") is True

    await async_wait_until(connected, describe=lambda: "bot messaging connected")


@pytest.mark.asyncio
async def test_a_fresh_install_runs_no_bot_messaging(gateway_boot, integration_home) -> None:
    from kiro_crew.channel_host import bot_messaging

    async with gateway_boot() as gw:
        status, body = await _ask(gw, "GET", f"{ROOT}/status")
        assert (status, body["error"]["code"]) == (404, "not_found"), body
        _, about = await _ask(gw, "GET", "/api/status")
        assert about["bot_messaging_at_start"] is False
        assert bot_messaging.running() is None
        assert not bot_messaging.state_root().exists()


@pytest.mark.asyncio
async def test_off_keeps_what_was_said_and_on_brings_it_back(
    gateway_boot, integration_home
) -> None:
    from kiro_crew.channel_host import bot_messaging

    _set_preview(integration_home, True)
    async with gateway_boot() as gw:
        await _listening(gw)
        status, body = await _ask(gw, "GET", f"{ROOT}/conversations/no-such-channel/messages")
        assert (status, body["error"]["code"]) == (404, "not_found"), body
        status, made = await _ask(gw, "POST", f"{ROOT}/channels", json_body={"name": "kept"})
        assert status == 201, made
        messages = f"{ROOT}/conversations/{made['id']}/messages"
        status, body = await _ask(gw, "POST", messages, json_body={"text": "still here"})
        assert status == 201, body

    # A gateway that ran it while no switch was saved: the next start names none.
    _set_preview(integration_home, None)
    async with gateway_boot() as gw:
        status, body = await _ask(gw, "GET", messages)
        assert (status, body["error"]["code"]) == (404, "not_found"), body
        assert bot_messaging.running() is None
    assert list(bot_messaging.state_root().rglob("bot_messaging.db"))

    _set_preview(integration_home, True)
    async with gateway_boot() as gw:
        await _listening(gw)
        status, body = await _ask(gw, "GET", messages)
        assert status == 200, body
        assert "still here" in json.dumps(body)
