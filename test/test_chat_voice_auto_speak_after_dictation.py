"""Settings > Voice "Only after dictated messages": ``voice_reply.auto_speak_after_dictation``."""

from __future__ import annotations

import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_voice


@pytest.mark.asyncio
async def test_put_saves_the_switch_beside_auto_speak_and_get_serves_it(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"voice_reply": {"auto_speak": True}}))
    monkeypatch.setattr(chat_voice, "config_path", lambda: cfg)
    monkeypatch.setattr(chat_voice._vc, "auto_speak", True)
    monkeypatch.setattr(chat_voice._vc, "auto_speak_after_dictation", False)
    app = web.Application()
    app["state"] = _make_state(tmp_path)
    app.router.add_get("/api/voice/config", chat_voice.api_voice_config)
    app.router.add_put("/api/voice/config", chat_voice.api_voice_config)
    async with TestClient(TestServer(app)) as client:
        resp = await client.put("/api/voice/config", json={"autoSpeakAfterDictation": True})
        assert resp.status == 200
        data = await (await client.get("/api/voice/config")).json()
    assert data["autoSpeakAfterDictation"] is True
    assert data["autoSpeak"] is True
    assert json.loads(cfg.read_text())["voice_reply"] == {
        "auto_speak": True,
        "auto_speak_after_dictation": True,
    }
