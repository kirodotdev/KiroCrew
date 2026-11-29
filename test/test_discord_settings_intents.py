"""``GET /api/discord/intents``: the settings page's Message Content check.

* The read probes Discord with the stored bot token and answers the decoded
  Message Content state and the app id, never the token.
* With no token stored it answers "unknown" without calling Discord.
* ``intent_probe.cached_intent_grants`` reuses an answer for the same token for
  ``CACHE_TTL_SECS``, so a page that re-checks on focus costs Discord one call,
  and a new token or an expired answer is probed again.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request

import kiro_crew.config.loader as loader
from kiro_crew.discord import intent_probe
from kiro_crew.discord.intent_probe import IntentGrants

APP_ID = "123456789012345678"

# Discord's three-segment token shape, joined at runtime so no literal here
# matches GitHub secret scanning's Discord bot-token pattern.
TOKEN = ".".join(["MTA5OTk5OTk5OTk5OTk5OTk5OQ", "GhIjKl", "MnOpQrStUvWxYz0123456789_-AbCdEfGhIj"])


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every token the probe is called with; answer Message Content off."""
    calls: list[str] = []

    async def _probe(token: str, **_: Any) -> IntentGrants:
        calls.append(token)
        if not token:
            return IntentGrants(error="no bot token")
        return IntentGrants(
            message_content=intent_probe.INTENT_DISABLED,
            server_members=intent_probe.INTENT_DISABLED,
            presence=intent_probe.INTENT_DISABLED,
            application_id=APP_ID,
        )

    monkeypatch.setattr(intent_probe, "probe_intent_grants", _probe)
    monkeypatch.setattr(intent_probe, "_cache", {})
    return calls


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, token: str) -> None:
    env = tmp_path / ".env"
    env.write_text(f"DISCORD_BOT_TOKEN={token}\n" if token else "", encoding="utf-8")
    (tmp_path / "config.json").write_text(json.dumps({"discord": {}}), encoding="utf-8")
    monkeypatch.setattr(loader, "env_path", lambda: env)
    monkeypatch.setattr(loader, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)


def _get() -> tuple[dict[str, Any], str]:
    import kiro_crew.dashboard.handlers.messaging as mod

    req = make_mocked_request("GET", "/api/discord/intents", app={"state": None})
    resp = asyncio.run(mod.api_discord_intents_get(req))
    assert resp.status == 200
    return json.loads(resp.text), resp.text


def test_the_read_reports_the_stored_bots_message_content_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probes: list[str]
) -> None:
    _isolate(monkeypatch, tmp_path, TOKEN)
    body, text = _get()
    assert probes == [TOKEN]
    assert body == {"message_content": "disabled", "application_id": APP_ID, "error": ""}
    assert TOKEN not in text


def test_no_token_answers_unknown_without_calling_discord(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(intent_probe, "_cache", {})
    _isolate(monkeypatch, tmp_path, "")

    def _no_network(*_: Any, **__: Any) -> None:
        raise AssertionError("no token must not open a connection")

    monkeypatch.setattr(intent_probe.aiohttp, "ClientSession", _no_network)
    body, _ = _get()
    assert body == {"message_content": "unknown", "application_id": "", "error": "no bot token"}


def test_reads_within_the_ttl_cost_discord_one_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probes: list[str]
) -> None:
    _isolate(monkeypatch, tmp_path, TOKEN)
    _get()
    _get()
    assert probes == [TOKEN]


def test_a_new_token_or_an_expired_answer_is_probed_again(
    monkeypatch: pytest.MonkeyPatch, probes: list[str]
) -> None:
    now = [1000.0]
    monkeypatch.setattr(intent_probe, "_now", lambda: now[0])
    other = TOKEN[:-1] + "Z"
    asyncio.run(intent_probe.cached_intent_grants(TOKEN))
    asyncio.run(intent_probe.cached_intent_grants(other))
    assert probes == [TOKEN, other]
    asyncio.run(intent_probe.cached_intent_grants(other))
    assert probes == [TOKEN, other]
    now[0] += intent_probe.CACHE_TTL_SECS
    asyncio.run(intent_probe.cached_intent_grants(other))
    assert probes == [TOKEN, other, other]
