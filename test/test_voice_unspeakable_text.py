"""A synthesis request whose text has nothing to speak is settled, not failed.

Auto-speak sends a Bot reply's tail on its own once the first sentence has
started, so a reply that ends in an ``[OPTIONS: ...]`` buttons line, or in a
lone emoji, sends a request whose speakable text (``strip_markdown``) is empty.
Every provider path then answered 502 with a failure ``voice_error`` ("the
engine is installed but produced no audio. Check the voice and speed"), and the
dashboard showed "Read aloud failed" after it had read the whole reply.

Counts frames, error codes and provider calls; no clocks.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import chat_voice

UNSPEAKABLE = ["[OPTIONS: Yes | No]", "\U0001f389", "\u2705"]


def _app() -> tuple[web.Application, MagicMock]:
    app = web.Application()
    state = MagicMock()
    app["state"] = state
    chat_voice.register_voice_lifecycle(app)
    app.router.add_post("/api/voice/synthesize", chat_voice.api_voice_synthesize)
    return app, state


async def _post(app: web.Application, text: str) -> tuple[int, dict]:
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/voice/synthesize",
            json={"text": text, "slot": "s1", "request_id": "tail-1"},
        )
        return resp.status, await resp.json()


def _frames(state: MagicMock) -> list[tuple[str, dict]]:
    return [(c.args[0], c.args[1]) for c in state.broadcast_ws.call_args_list]


def _assert_settled_ok(status: int, body: dict, state: MagicMock) -> None:
    frames = _frames(state)
    errors = [p.get("code") for e, p in frames if e == "voice_error"]
    assert errors == [], f"nothing-to-speak text was reported as a failure: voice_error {errors}"
    assert status == 200, f"nothing-to-speak text answered HTTP {status} {body.get('code')!r}"
    completes = [p for e, p in frames if e == "voice_complete"]
    assert len(completes) == 1 and completes[0]["request_id"] == "tail-1"
    assert completes[0]["chunks"] == 0 and "audio" not in completes[0]
    assert body == {"ok": True, "chunks": 0, "request_id": "tail-1"}


@pytest.mark.asyncio
@pytest.mark.parametrize("text", UNSPEAKABLE)
async def test_system_engine_settles_text_with_nothing_to_speak(monkeypatch, text):
    spawned: list[str] = []

    async def _system(plain, **_kw):  # the engine child; must never be reached
        spawned.append(plain)
        return None

    async def _engine_installed():
        return ("espeak-ng", "/usr/bin/espeak-ng")

    monkeypatch.setattr("kiro_crew.voice_reply._synthesize_system", _system)
    monkeypatch.setattr(chat_voice, "resolve_system_tts_async", _engine_installed)
    monkeypatch.setattr(
        chat_voice, "_vc", MagicMock(provider="system", default_rate="100%", system_voice="")
    )
    app, state = _app()
    status, body = await _post(app, text)
    assert spawned == []
    _assert_settled_ok(status, body, state)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", UNSPEAKABLE)
async def test_polly_settles_text_with_nothing_to_speak(monkeypatch, text):
    polly_calls: list[str] = []

    async def _polly(ssml, **_kw):  # a paid call; must never be reached
        polly_calls.append(ssml)
        return None

    monkeypatch.setattr("kiro_crew.voice_reply._synthesize_polly", _polly)
    monkeypatch.setattr(chat_voice, "resolve_polly_cli", lambda: "/usr/bin/aws")
    monkeypatch.setattr(
        chat_voice,
        "_vc",
        MagicMock(
            provider="polly",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="+0%",
            aws_profile="",
            region="",
        ),
    )
    app, state = _app()
    status, body = await _post(app, text)
    assert polly_calls == []
    _assert_settled_ok(status, body, state)


@pytest.mark.asyncio
async def test_speakable_text_still_reaches_the_engine(monkeypatch, tmp_path):
    """The guard must not swallow a reply that has words in it."""
    import wave

    clip = tmp_path / "r.wav"
    with wave.open(str(clip), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(22050)
        out.writeframes(b"\x01\x02")
    spawned: list[str] = []

    async def _system(plain, **_kw):
        spawned.append(plain)
        return str(clip)

    monkeypatch.setattr("kiro_crew.voice_reply._synthesize_system", _system)
    monkeypatch.setattr(
        chat_voice, "_vc", MagicMock(provider="system", default_rate="100%", system_voice="")
    )
    app, state = _app()
    status, _ = await _post(app, "Shall I go on? \U0001f389\n[OPTIONS: Yes | No]")
    assert status == 200
    assert spawned == ["Shall I go on?"]
    assert [e for e, _ in _frames(state)] == ["voice_chunk", "voice_complete"]
