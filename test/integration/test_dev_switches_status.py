"""What ``/api/status`` says about the "Chats that act on their own" switches, on a real boot.

The Developer page compares each saved switch that waits for a gateway restart with
``dev_switches_at_start`` and unlocks the rows that need a chat inbox from
``dev_switches_wake_inbox``. Both come from the config the gateway booted with (``dev_switches_at_start.record`` in ``orchestrator_init``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.integration

#: The switches that wait for a gateway restart. The three ``mcp_gateway`` switches
#: apply on the running gateway, so the status reports none of them.
_KEYS = (
    "channel_servers.webhook_inbox",
    "channel_servers.loops_on_schedule",
    "channel_servers.slack_listen_rules",
    "channel_servers.wake_policy_at_claim",
    "channel_servers.webhook_wake_inbox",
    "channel_servers.missed_minute_at_start",
    "channel_servers.patrol_wake_outbox",
    "channel_servers.watches_on_events",
)


async def _status(gw) -> dict:
    resp = await gw.request("GET", "/api/status", timeout=FALLBACK_TIMEOUT_SECS)
    try:
        assert resp.status == 200
        return json.loads(await resp.read())
    finally:
        resp.release()


def _save(home: Path) -> None:
    """Save the webhook inbox on and name the local inbox as the chat inbox, in *home*'s overlay."""
    path = home / "config.local.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    servers = data.setdefault("channel_servers", {})
    servers["webhook_inbox"] = True
    servers["webhook_wake_inbox"] = True
    servers["wakes"] = {"path": "schedule-wakes.db", "account": "crew"}
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.asyncio
async def test_status_reports_the_switches_and_the_inbox_the_boot_started_with(
    gateway_boot, integration_home, monkeypatch
) -> None:
    from kiro_crew.scheduling.default_store import OFF_ENV

    # Schedules off on the developer's machine would turn the inbox off with them.
    monkeypatch.delenv(OFF_ENV, raising=False)
    async with gateway_boot() as gw:
        about = await _status(gw)
        assert about["dev_switches_at_start"] == {key: False for key in _KEYS}
        assert about["dev_switches_wake_inbox"] is False

    _save(integration_home)
    async with gateway_boot() as gw:
        about = await _status(gw)
        assert about["dev_switches_at_start"] == {
            **{key: False for key in _KEYS},
            "channel_servers.webhook_inbox": True,
            "channel_servers.webhook_wake_inbox": True,
        }
        assert about["dev_switches_wake_inbox"] is True
