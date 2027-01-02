"""What a ``voice_chunk`` says it voiced: the spoken text, never the reply's markup."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_voice
from kiro_crew.voice_reply import strip_markdown


def _system_voice_config() -> MagicMock:
    return MagicMock(
        provider="system",
        default_voice="Ruth",
        default_engine="generative",
        default_rate="110%",
        default_pitch="0%",
        aws_profile="",
        region="",
        system_voice="Alex",
    )


@pytest.mark.asyncio
async def test_the_single_file_chunk_names_the_text_it_voiced_not_the_markdown(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(chat_voice, "_vc", _system_voice_config())
    wav = tmp_path / "out.wav"
    wav.write_bytes(b"RIFF" + b"x" * 200)
    monkeypatch.setattr(chat_voice, "synthesize_speech", AsyncMock(return_value=str(wav)))
    text = "Run this:\n```sh\nls -la\n```\n1. See **the docs**."
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    app = web.Application()
    app["state"] = state
    chat_voice.register_voice_lifecycle(app)
    app.router.add_post("/api/voice/synthesize", chat_voice.api_voice_synthesize)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/voice/synthesize", json={"text": text, "slot": "s1", "request_id": "md"}
        )
        assert resp.status == 200
    [chunk] = [
        call.args[1] for call in state.broadcast_ws.call_args_list if call.args[0] == "voice_chunk"
    ]
    assert chunk["sentence"] == strip_markdown(text) != text
    assert chunk["words"] == strip_markdown(text).replace("1, See", "one, See")
