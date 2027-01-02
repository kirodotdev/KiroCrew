"""The ``speech`` platform seam, Phase 2: dispatch and capabilities reach a registered provider.

A fake ``acme`` provider registered on a test context must be accepted by config,
listed with its ``check()`` status in both capability responses, handed every
recorded clip and every synthesis, and allowed to stream only when it says it can.
Built-in names keep their own branches, and a config loaded before boot never
saves a registered name back as ``off``.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import io
import json
import logging
import unittest.mock
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from stt_stream_helpers import _cfg, _make_app, _recv_json

from kiro_crew import speech_providers, transcribe, voice_reply
from kiro_crew.config import sections_stt
from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache, config_path
from kiro_crew.config.sections_stt import SttConfig
from kiro_crew.platform import bootstrap as bootstrap_mod
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.context import reset_context, set_context
from kiro_crew.platform.interfaces import (
    PROVIDER_ACTION_LOGIN,
    AudioChunk,
    ProviderAction,
    ProviderStatus,
    ProviderVoice,
)
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout, finished

_SIGN_IN = ProviderAction(PROVIDER_ACTION_LOGIN, "Sign in to Acme")


class _Session:
    """An ``SttStreamSession`` that answers each fed frame with one final."""

    def __init__(self) -> None:
        self.fed: list[bytes] = []
        self._events: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def start(self) -> Optional[str]:
        return None

    async def feed(self, pcm: bytes) -> bool:
        self.fed.append(pcm)
        await self._events.put({"type": "final", "text": f"heard {len(pcm)} bytes"})
        return True

    async def events(self):
        while (event := await self._events.get()) is not None:
            yield event

    async def finish(self) -> None:
        await self._events.put(None)

    async def close(self) -> None:
        self.closed = True


class _AcmeStt:
    name = "acme"
    label = "Acme Cloud"

    def __init__(self, *, streaming: bool = True, status: Optional[ProviderStatus] = None) -> None:
        self.streaming = streaming
        self.status = status or ProviderStatus(True)
        self.clips: list[tuple[str, Any]] = []
        self.sessions: list[_Session] = []

    async def check(self, stt_config: Any) -> ProviderStatus:
        return self.status

    async def transcribe_file(self, audio_path: str, stt_config: Any) -> Optional[str]:
        self.clips.append((audio_path, stt_config))
        return "hello from acme"

    def open_stream(self, stt_config: Any) -> _Session:
        session = _Session()
        self.sessions.append(session)
        return session


def _wav(frames: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(frames)
    return buf.getvalue()


class _AcmeTts:
    name = "acme"
    label = "Acme Voice"

    def __init__(self, *, status: Optional[ProviderStatus] = None) -> None:
        self.status = status or ProviderStatus(True)
        self.spoken: list[tuple[str, dict]] = []

    async def check(self, voice_config: Any) -> ProviderStatus:
        return self.status

    async def synthesize(self, text: str, voice_config: Any):
        self.spoken.append((text, voice_config))
        yield AudioChunk(_wav(b"\x01\x00" * 4), "audio/wav", "first")
        yield AudioChunk(_wav(b"\x02\x00" * 4), "audio/wav", "second")


class _Registry:
    def __init__(self, stt: tuple = (), tts: tuple = ()) -> None:
        self._stt = stt
        self._tts = tts

    def stt_providers(self) -> tuple:
        return self._stt

    def tts_providers(self) -> tuple:
        return self._tts

    def default_stt(self) -> Optional[str]:
        return None

    def default_tts(self) -> Optional[str]:
        return None


@pytest.fixture(autouse=True)
def _clean_state():
    reset_context()
    _invalidate_config_cache()
    sections_stt._WARNED_STT_PROVIDERS.clear()
    sections_stt._DEFERRED_STT_PROVIDERS.clear()
    yield
    reset_context()
    _invalidate_config_cache()
    sections_stt._WARNED_STT_PROVIDERS.clear()
    sections_stt._DEFERRED_STT_PROVIDERS.clear()
    bootstrap_mod._reset_boot_state()


def _install(stt: tuple = (), tts: tuple = ()) -> None:
    ctx = build_default_context(KiroCrewConfig())
    set_context(dataclasses.replace(ctx, speech=_Registry(stt, tts)))


def _write_config(data: dict) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")
    _invalidate_config_cache()
    return path


# ── config accepts it ────────────────────────────────────────────────────────


class TestConfigAcceptsIt:
    def test_the_loader_and_the_tts_resolver_keep_it(self) -> None:
        _install(stt=(_AcmeStt(),), tts=(_AcmeTts(),))
        _write_config({"stt": {"provider": "acme"}})
        assert KiroCrewConfig.load().stt.provider == "acme"
        assert voice_reply.resolve_configured_provider({"provider": "acme"}) == "acme"

    @pytest.mark.asyncio
    async def test_the_stt_put_stores_it(self) -> None:
        from kiro_crew.dashboard.handlers import core as core_mod

        _install(stt=(_AcmeStt(),))
        path = _write_config({"stt": {"provider": "local"}})
        app = web.Application()
        app["state"] = SimpleNamespace(owner_id="owner-1")
        app.router.add_route("*", "/api/config/stt", core_mod.api_stt_config)
        with unittest.mock.patch.object(core_mod, "_stt_prereq_commands", lambda _p: []):
            async with TestClient(TestServer(app)) as client:
                resp = await client.put("/api/config/stt", json={"provider": "acme"})
                assert resp.status == 200
        assert json.loads(path.read_text())["stt"]["provider"] == "acme"

    @pytest.mark.asyncio
    async def test_the_voice_put_stores_it(self, tmp_path, monkeypatch) -> None:
        _install(tts=(_AcmeTts(),))
        path = _write_config({})
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: path)
        vc = SimpleNamespace(provider="system")
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", vc)
        async with TestClient(TestServer(_voice_app(_make_state(tmp_path)))) as client:
            resp = await client.put("/api/voice/config", json={"provider": "acme"})
            assert resp.status == 200
        assert json.loads(path.read_text())["voice_reply"]["provider"] == "acme"
        assert vc.provider == "acme"


# ── capability responses ─────────────────────────────────────────────────────


def _voice_app(state) -> web.Application:
    from kiro_crew.dashboard.chat_voice import (
        api_voice_config,
        api_voice_synthesize,
        register_voice_lifecycle,
    )

    app = web.Application()
    app["state"] = state
    register_voice_lifecycle(app)
    app.router.add_get("/api/voice/config", api_voice_config)
    app.router.add_put("/api/voice/config", api_voice_config)
    app.router.add_post("/api/voice/synthesize", api_voice_synthesize)
    return app


_ROW_KEYS = {"name", "label", "builtin", "available", "reason", "action", "error"}
#: A built-in row names the provider and nothing else: no status is probed for it.
_BUILTIN_ROW_KEYS = {"name", "builtin"}


class TestCapabilityResponses:
    @pytest.mark.asyncio
    async def test_stt_rows_list_builtins_first_then_acme_then_off(self, monkeypatch) -> None:
        from kiro_crew.dashboard.handlers import core as core_mod

        acme = _AcmeStt(status=ProviderStatus(False, "Acme needs a sign-in", action=_SIGN_IN))
        _install(stt=(acme,))
        _write_config({"stt": {"provider": "local"}})
        monkeypatch.setattr(core_mod, "_stt_prereq_commands", lambda _p: [])
        monkeypatch.setattr(
            core_mod, "availability_detail", lambda _cfg: core_mod.stt.Availability(True)
        )
        app = web.Application()
        app["state"] = SimpleNamespace(owner_id="owner-1")
        app.router.add_route("*", "/api/config/stt", core_mod.api_stt_config)
        async with TestClient(TestServer(app)) as client:
            body = await (await client.get("/api/config/stt")).json()
        rows = body["providers"]
        assert all(set(row) == _BUILTIN_ROW_KEYS for row in rows if row["builtin"])
        assert all(set(row) == _ROW_KEYS for row in rows if not row["builtin"])
        names = [row["name"] for row in rows]
        assert names[-2:] == ["acme", "off"]
        assert [n for n in names if n not in ("acme", "off")] == [
            n for n in ("local", "apple", "transcribe", "codex") if n in names
        ]
        assert all(row["builtin"] for row in rows if row["name"] != "acme")
        assert next(row for row in rows if row["name"] == "acme") == {
            "name": "acme",
            "label": "Acme Cloud",
            "builtin": False,
            "available": False,
            "reason": "Acme needs a sign-in",
            "action": {"kind": "login", "label": "Sign in to Acme"},
            "error": False,
        }
        assert "acme" in body["streaming_providers"]
        # Acme does not declare `identifies_languages`, so the picker stays off for it.
        assert body["language_identification_providers"] == ["transcribe"]

    @pytest.mark.asyncio
    async def test_voice_rows_list_builtins_first_then_acme(self, tmp_path, monkeypatch) -> None:
        acme = _AcmeTts(status=ProviderStatus(False, "Acme needs a sign-in", action=_SIGN_IN))
        _install(tts=(acme,))
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        async with TestClient(TestServer(_voice_app(_make_state(tmp_path)))) as client:
            rows = (await (await client.get("/api/voice/config")).json())["providers"]
        assert rows[:2] == [
            {"name": "system", "builtin": True},
            {"name": "polly", "builtin": True},
        ]
        assert set(rows[-1]) == _ROW_KEYS
        assert rows[-1]["name"] == "acme"
        assert rows[-1]["available"] is False
        assert rows[-1]["reason"] == "Acme needs a sign-in"
        assert rows[-1]["action"] == {"kind": "login", "label": "Sign in to Acme"}
        assert rows[-1]["error"] is False

    @pytest.mark.asyncio
    async def test_opening_settings_runs_no_builtin_probe(self, tmp_path, monkeypatch) -> None:
        """Built-in rows carry no status, so no built-in check runs on a GET."""
        from kiro_crew import voice_reply as vr
        from kiro_crew.dashboard.handlers import core_stt_settings

        def boom(*a, **k):
            raise AssertionError("a built-in provider was probed for its row")

        monkeypatch.setattr(vr, "is_available", boom)
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        async with TestClient(TestServer(_voice_app(_make_state(tmp_path)))) as client:
            rows = (await (await client.get("/api/voice/config")).json())["providers"]
        assert all(set(r) == _BUILTIN_ROW_KEYS for r in rows)
        assert core_stt_settings._builtin_stt_rows(["local", "apple", "transcribe", "off"]) == {
            n: {"name": n, "builtin": True} for n in ("local", "apple", "transcribe", "off")
        }

    @pytest.mark.asyncio
    async def test_a_check_that_raises_or_hangs_is_unavailable(self, monkeypatch) -> None:
        class _Raises(_AcmeStt):
            async def check(self, stt_config):
                raise RuntimeError("down")

        class _Hangs(_AcmeStt):
            name = "slow"

            async def check(self, stt_config):
                await asyncio.Event().wait()

        monkeypatch.setattr(speech_providers, "CHECK_TIMEOUT_SECS", 0.01)
        rows = await speech_providers.registered_entries(
            (_Raises(), _Hangs()), lambda provider: SttConfig()
        )
        assert [(r["available"], r["reason"], r["error"]) for r in rows] == [
            (False, "the provider check failed", True),
            (False, "the provider did not answer in time", True),
        ]

    @pytest.mark.asyncio
    async def test_a_plain_unavailable_is_not_an_error(self) -> None:
        """Even a provider that claims ``error`` itself: only core sets it."""
        status = SimpleNamespace(available=False, reason="Acme needs a sign-in", error=True)

        class _Unavailable(_AcmeStt):
            async def check(self, stt_config):
                return status

        (row,) = await speech_providers.registered_entries(
            (_Unavailable(),), lambda provider: SttConfig()
        )
        assert (row["available"], row["reason"], row["error"]) == (
            False,
            "Acme needs a sign-in",
            False,
        )

    def test_a_malformed_action_is_dropped(self) -> None:
        status = speech_providers._coerce_status(
            SimpleNamespace(available=False, reason="x", action=SimpleNamespace(kind="open"))
        )
        assert status.action is None
        assert speech_providers._coerce_status(SimpleNamespace(available="yes")).available is False


# ── dispatch: STT ────────────────────────────────────────────────────────────


class TestSttDispatch:
    def test_availability_asks_its_check(self) -> None:
        acme = _AcmeStt(status=ProviderStatus(False, "Acme needs a sign-in", action=_SIGN_IN))
        _install(stt=(acme,))
        with unittest.mock.patch.object(transcribe.stt, "availability") as local:
            detail = transcribe.availability_detail(SttConfig(provider="acme"))
        local.assert_not_called()
        assert (detail.ok, detail.code, detail.detail) == (
            False,
            transcribe.CODE_PROVIDER_UNAVAILABLE,
            "Acme needs a sign-in",
        )
        acme.status = ProviderStatus(True)
        assert transcribe.is_available(SttConfig(provider="acme")) is True

    def test_transcribe_file_receives_the_clip(self, tmp_path) -> None:
        acme = _AcmeStt()
        _install(stt=(acme,))
        clip = tmp_path / "clip.wav"
        clip.write_bytes(b"RIFF")
        cfg = SttConfig(provider="acme")
        with unittest.mock.patch.object(transcribe, "_transcribe_local") as local:
            assert asyncio.run(transcribe.transcribe_audio(str(clip), cfg)) == "hello from acme"
        local.assert_not_called()
        assert acme.clips == [(str(clip), cfg)]

    def test_a_provider_that_raises_answers_none(self, tmp_path) -> None:
        class _Raises(_AcmeStt):
            async def transcribe_file(self, audio_path, stt_config):
                raise RuntimeError("down")

        _install(stt=(_Raises(),))
        clip = tmp_path / "clip.wav"
        clip.write_bytes(b"RIFF")
        assert (
            asyncio.run(transcribe.transcribe_audio(str(clip), SttConfig(provider="acme"))) is None
        )

    def test_a_registered_provider_gets_no_local_cap_or_split(self) -> None:
        """The local decoder's ceiling and auto-split belong to the built-ins only.

        Every caller skips the duration probe when the cap is None, so a webm
        upload on a host without FFmpeg is not refused as unverifiable before
        it reaches the registered provider.
        """
        _install(stt=(_AcmeStt(),))
        cfg = SttConfig(provider="acme")
        assert transcribe.batch_duration_cap_secs(cfg) is None
        assert transcribe.provider_splits_oversized(cfg) is False

    @pytest.mark.parametrize(
        "provider, cap, splits",
        [("local", True, True), ("apple", True, False), ("transcribe", False, False)],
    )
    def test_the_builtin_caps_are_unchanged(self, provider, cap, splits) -> None:
        cfg = SttConfig(provider=provider)
        expected_cap = transcribe._MAX_AUDIO_SECS if cap else None
        assert transcribe.batch_duration_cap_secs(cfg) == expected_cap
        assert transcribe.provider_splits_oversized(cfg) is splits

    def test_an_unregistered_unknown_name_keeps_the_local_ceiling(self) -> None:
        _install(stt=(_AcmeStt(),))
        cfg = SttConfig(provider="something-new")
        assert transcribe.batch_duration_cap_secs(cfg) == transcribe._MAX_AUDIO_SECS


class _WavOnlyStt(_AcmeStt):
    """Acme with ``needs_pcm_wav``: notes the format of each clip while it still exists."""

    needs_pcm_wav = True

    async def transcribe_file(self, audio_path: str, stt_config: Any) -> Optional[str]:
        with wave.open(audio_path, "rb") as wav:
            shape = (wav.getframerate(), wav.getnchannels(), wav.getsampwidth())
        self.clips.append((audio_path, shape))
        return "hello from acme"


def _fake_decoder(monkeypatch, *, rate: int = 16000, frames: int = 4) -> list:
    """Stand in for ffmpeg: write a mono 16-bit WAV at *rate* to the requested output."""
    calls: list = []

    async def extract(audio_path, start_secs, end_secs, out_path, *, timeout_secs):
        calls.append((audio_path, start_secs, end_secs, out_path))
        with wave.open(out_path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"\x00\x00" * frames)
        return True

    monkeypatch.setattr(transcribe, "_extract_segment", extract)
    return calls


class TestPcmWavProvider:
    @pytest.mark.parametrize(
        "value, needs", [(True, True), (None, False), ("yes", False), (1, False)]
    )
    def test_only_exactly_true_asks_for_wav(self, value, needs) -> None:
        acme = _AcmeStt()
        if value is not None:
            acme.needs_pcm_wav = value  # type: ignore[attr-defined]
        assert speech_providers.needs_pcm_wav(acme) is needs

    def test_a_webm_clip_arrives_as_a_wav_copy_that_is_then_removed(
        self, tmp_path, monkeypatch
    ) -> None:
        acme = _WavOnlyStt()
        _install(stt=(acme,))
        calls = _fake_decoder(monkeypatch)
        clip = tmp_path / "recording.webm"
        clip.write_bytes(b"\x1a\x45\xdf\xa3 webm bytes")
        cfg = SttConfig(provider="acme")
        assert asyncio.run(transcribe.transcribe_audio(str(clip), cfg)) == "hello from acme"
        [(path, shape)] = acme.clips
        assert path != str(clip) and shape == (16000, 1, 2)
        assert calls == [(str(clip), 0.0, transcribe._MAX_AUDIO_SECS + 1, path)]
        assert not Path(path).exists()

    def test_a_pcm_wav_clip_is_passed_unchanged(self, tmp_path, monkeypatch) -> None:
        acme = _WavOnlyStt()
        _install(stt=(acme,))
        calls = _fake_decoder(monkeypatch)
        clip = tmp_path / "clip.wav"
        clip.write_bytes(_wav(b"\x01\x00" * 4))
        asyncio.run(transcribe.transcribe_audio(str(clip), SttConfig(provider="acme")))
        assert acme.clips == [(str(clip), (16000, 1, 2))] and calls == []

    @pytest.mark.parametrize("over_length", [False, True])
    def test_no_usable_copy_fails_without_calling_the_provider(
        self, over_length, tmp_path, monkeypatch
    ) -> None:
        acme = _WavOnlyStt()
        _install(stt=(acme,))
        if over_length:
            # One frame a second: a header just past the hour, in a few bytes.
            calls = _fake_decoder(monkeypatch, rate=1, frames=transcribe._MAX_AUDIO_SECS + 1)
        else:
            calls = []

            async def no_decoder(audio_path, start_secs, end_secs, out_path, *, timeout_secs):
                calls.append((audio_path, start_secs, end_secs, out_path))
                return False

            monkeypatch.setattr(transcribe, "_extract_segment", no_decoder)
        clip = tmp_path / "memo.ogg"
        clip.write_bytes(b"OggS")
        assert (
            asyncio.run(transcribe.transcribe_audio(str(clip), SttConfig(provider="acme"))) is None
        )
        assert acme.clips == []
        assert not Path(calls[0][3]).exists()

    def test_a_container_the_decoder_does_not_pin_is_never_converted(
        self, tmp_path, monkeypatch
    ) -> None:
        """A sniffed playlist would make ffmpeg open the files it names."""
        acme = _WavOnlyStt()
        _install(stt=(acme,))
        calls = _fake_decoder(monkeypatch)
        clip = tmp_path / "memo.m3u8"
        clip.write_bytes(b"#EXTM3U\n#EXTINF:1,\n/elsewhere/private.wav\n")
        assert (
            asyncio.run(transcribe.transcribe_audio(str(clip), SttConfig(provider="acme"))) is None
        )
        assert calls == [] and acme.clips == []


@pytest.mark.parametrize(
    "lookup, builtin",
    [("stt", name) for name in ("local", "apple", "transcribe", "codex", "off")]
    + [("tts", name) for name in ("system", "piper", "polly")],
)
def test_a_builtin_name_never_reaches_the_registry(lookup, builtin) -> None:
    _install(stt=(_AcmeStt(),), tts=(_AcmeTts(),))
    find = speech_providers.stt_provider if lookup == "stt" else speech_providers.tts_provider
    assert find(builtin) is None


# ── dispatch: TTS ────────────────────────────────────────────────────────────


class TestTtsDispatch:
    def test_is_available_asks_its_check(self) -> None:
        acme = _AcmeTts(status=ProviderStatus(False, "Acme needs a sign-in"))
        _install(tts=(acme,))
        assert voice_reply.is_available("acme") is False
        acme.status = ProviderStatus(True)
        assert voice_reply.is_available("acme") is True

    def test_synthesize_speech_receives_redacted_text_and_joins_the_audio(self) -> None:
        acme = _AcmeTts()
        _install(tts=(acme,))
        path = asyncio.run(
            voice_reply.synthesize_speech("**Hello** there", provider="acme", voice_id="Ruth")
        )
        try:
            assert path is not None and path.endswith(".wav")
            with wave.open(path, "rb") as w:
                assert w.readframes(w.getnframes()) == b"\x01\x00" * 4 + b"\x02\x00" * 4
        finally:
            Path(path).unlink()
        ((text, voice_config),) = acme.spoken
        assert text == "Hello there"
        assert voice_config["provider"] == "acme" and voice_config["voice"] == "Ruth"

    @pytest.mark.parametrize("failure", ["format", "factory", "endless"])
    def test_a_bad_stream_answers_none(self, failure, monkeypatch) -> None:
        """An unsupported format, a raise on start, or no end all return ``None``."""
        from kiro_crew import voice_reply_registered

        class _Bad(_AcmeTts):
            def synthesize(self, text, voice_config):
                if failure == "factory":
                    raise RuntimeError("cannot start")
                return self._stream()

            async def _stream(self):
                if failure == "format":
                    yield AudioChunk(b"OggS", "audio/ogg")
                while True:
                    yield AudioChunk(b"\x00" * 1024, "audio/mpeg")

        monkeypatch.setattr(voice_reply_registered, "_MAX_REGISTERED_AUDIO_BYTES", 8 * 1024)
        _install(tts=(_Bad(),))
        assert asyncio.run(voice_reply.synthesize_speech("hi", provider="acme")) is None

    def test_a_cancel_mid_write_leaves_no_audio_file(self, tmp_path, monkeypatch) -> None:
        """The writer thread outlives a cancelled caller; its file must still go."""
        import tempfile
        import threading

        from kiro_crew import voice_reply_registered

        release = threading.Event()
        made: list[str] = []
        signal: dict = {}
        real_mkstemp = tempfile.mkstemp

        def held_mkstemp(suffix: str = ""):
            fd, path = real_mkstemp(suffix=suffix, dir=tmp_path)
            made.append(path)
            signal["loop"].call_soon_threadsafe(signal["started"].set)
            release.wait(30)
            return fd, path

        monkeypatch.setattr(voice_reply_registered.tempfile, "mkstemp", held_mkstemp)

        async def scenario() -> None:
            signal["loop"], signal["started"] = asyncio.get_running_loop(), asyncio.Event()
            task = asyncio.create_task(
                voice_reply_registered._synthesize_registered(_AcmeTts(), "hi", {})
            )
            await await_until(signal["started"], what="the audio writer to start")
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(scenario())
        assert len(made) == 1 and not Path(made[0]).exists()

    @pytest.mark.asyncio
    async def test_the_dashboard_streams_its_chunks(self, tmp_path, monkeypatch) -> None:
        acme = _AcmeTts()
        _install(tts=(acme,))
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        vc = SimpleNamespace(
            provider="acme",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="+0%",
            system_voice="",
            language_code="ja-JP",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", vc)
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(_voice_app(state))) as client:
            resp = await client.post("/api/voice/synthesize", json={"text": "hello", "slot": "s1"})
            assert resp.status == 200
            assert (await resp.json())["chunks"] == 2
        assert acme.spoken[0][1]["language_code"] == "ja-JP"
        frames = [(c.args[0], c.args[1]) for c in state.broadcast_ws.call_args_list]
        assert [kind for kind, _ in frames] == ["voice_chunk", "voice_chunk", "voice_complete"]
        assert [p["sentence"] for k, p in frames if k == "voice_chunk"] == ["first", "second"]
        assert [p["words"] for k, p in frames if k == "voice_chunk"] == ["first", "second"]
        assert all(p["audioMime"] == "audio/wav" for _, p in frames)
        assert acme.spoken[0][0] == "hello"


# ── dispatch: streaming ──────────────────────────────────────────────────────


class TestStreaming:
    def _point_at_acme(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "kiro_crew.dashboard.stt_stream.KiroCrewConfig.load",
            classmethod(lambda cls: _cfg(provider="acme")),
        )
        monkeypatch.setattr("kiro_crew.dashboard.stt_stream.check_origin", lambda r, require: True)

    def test_only_a_streaming_provider_joins_the_grant(self) -> None:
        from kiro_crew.dashboard import stt_stream

        _install(stt=(_AcmeStt(streaming=False),))
        assert stt_stream.streaming_providers() == stt_stream._STREAMING_PROVIDERS
        _install(stt=(_AcmeStt(streaming=True),))
        assert stt_stream.streaming_providers() == (*stt_stream._STREAMING_PROVIDERS, "acme")

    def test_only_a_provider_that_declares_it_joins_language_identification(self) -> None:
        from kiro_crew.dashboard.handlers import core_stt_settings

        builtins = core_stt_settings._LANGUAGE_IDENTIFYING_PROVIDERS
        # The attribute is optional: a provider without it stays out.
        _install(stt=(_AcmeStt(),))
        assert core_stt_settings._language_identifying_providers() == builtins
        # Exactly True only: a truthy non-bool does not opt in.
        acme = _AcmeStt()
        acme.identifies_languages = "yes"  # type: ignore[attr-defined]
        _install(stt=(acme,))
        assert core_stt_settings._language_identifying_providers() == builtins
        acme.identifies_languages = True  # type: ignore[attr-defined]
        assert core_stt_settings._language_identifying_providers() == (*builtins, "acme")

    @pytest.mark.asyncio
    async def test_a_streaming_provider_runs_the_session(self, monkeypatch) -> None:
        acme = _AcmeStt(streaming=True)
        _install(stt=(acme,))
        self._point_at_acme(monkeypatch)
        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            assert (await _recv_json(ws))["type"] == "ready"
            await ws.send_bytes(b"\x00\x01" * 8)
            assert await _recv_json(ws) == {"type": "final", "text": "heard 16 bytes"}
            await ws.send_json({"type": "stop"})
            await ws.close()
        (session,) = acme.sessions
        assert session.fed == [b"\x00\x01" * 8]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("endpointing", [False, True])
    async def test_a_vad_stream_ends_each_utterance_with_no_model(
        self, monkeypatch, endpointing
    ) -> None:
        from kiro_crew.dashboard import stt_stream

        acme = _AcmeStt(streaming=True)
        _install(stt=(acme,))
        cfg = _cfg(provider="acme", endpointing=endpointing, silence_ms=0)
        monkeypatch.setattr(
            "kiro_crew.dashboard.stt_stream.KiroCrewConfig.load", classmethod(lambda cls: cfg)
        )
        monkeypatch.setattr("kiro_crew.dashboard.stt_stream.check_origin", lambda r, require: True)
        asked: list[str] = []

        async def judge(_sessions, prompt, **_kwargs):
            asked.append(prompt)
            return "COMPLETE"

        monkeypatch.setattr(stt_stream, "run_bg_oneliner", judge)
        app = _make_app()
        app["state"] = SimpleNamespace(sessions=object())
        async with TestClient(TestServer(app)) as client:
            ws = await client.ws_connect("/api/ws/stt?endpoint=vad")
            assert (await _recv_json(ws))["type"] == "ready"
            for pairs in (8, 4):
                await ws.send_bytes(b"\x00\x01" * pairs)
                assert await _recv_json(ws) == {"type": "final", "text": f"heard {2 * pairs} bytes"}
                assert await _recv_json(ws) == {"type": "endpoint", "complete": True}
            await ws.send_json({"type": "stop"})
            await ws.close()
        assert asked == []

    @pytest.mark.asyncio
    async def test_a_non_streaming_provider_is_refused(self, monkeypatch) -> None:
        acme = _AcmeStt(streaming=False)
        _install(stt=(acme,))
        self._point_at_acme(monkeypatch)
        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            frame = await _recv_json(ws)
            assert (frame["type"], frame["code"]) == ("error", "stt_streaming_disabled")
            await ws.close()
        assert acme.sessions == []


# ── streaming: a provider that owns its session limit ───────────────────────


class _EndingSession(_Session):
    """A session whose first fed frame is answered by the provider ending it."""

    def __init__(self, error: dict) -> None:
        super().__init__()
        self._error = error

    async def feed(self, pcm: bytes) -> bool:
        self.fed.append(pcm)
        await self._events.put({"type": "final", "text": "said so far"})
        await self._events.put(self._error)
        return True


class _EndingStt(_AcmeStt):
    def __init__(self, error: dict) -> None:
        super().__init__(streaming=True)
        self._error = error

    def open_stream(self, stt_config: Any) -> _Session:
        session = _EndingSession(self._error)
        self.sessions.append(session)
        return session


def _record_deadline(monkeypatch) -> list[float]:
    """Record the delay core's deadline task sleeps, and never let it fire.

    Shims only the module's OWN ``asyncio`` binding (the ``_arm_cap`` pattern in
    ``stt_stream_helpers``): the deadline is the one sleep of a minute or more, so
    it is held on an event nothing sets (the session's teardown cancels it), and
    every other sleep is the stdlib's.
    """
    from kiro_crew.dashboard import stt_stream

    delays: list[float] = []
    never = asyncio.Event()
    original_sleep = asyncio.sleep

    async def recording_sleep(delay, result=None):
        if delay >= 60:
            delays.append(delay)
            await never.wait()
        return await original_sleep(delay, result)

    monkeypatch.setattr(
        stt_stream, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": recording_sleep})
    )
    return delays


class _RefusedStt(_AcmeStt):
    """A provider whose session does not start, or ends, and what its check says then."""

    def __init__(
        self, *, status: ProviderStatus, problem: Optional[str] = None, error: Optional[dict] = None
    ) -> None:
        super().__init__(streaming=True, status=status)
        self._problem = problem
        self._error = error

    def open_stream(self, stt_config: Any) -> _Session:
        session = _EndingSession(self._error or {})
        problem = self._problem

        async def start() -> Optional[str]:
            return problem

        session.start = start  # type: ignore[method-assign]
        return session


_SIGNED_OUT = ProviderStatus(
    False, reason="Not signed in to Acme.", action=ProviderAction("login", "Acme account")
)
_UNAVAILABLE_FRAME = {
    "type": "error",
    "code": "stt_provider_unavailable",
    "message": "Not signed in to Acme.",
    "account": "Acme account",
}
_GENERAL_FRAME = {
    "type": "error",
    "code": "stt_session_failed",
    "message": "speech helper stopped",
}


class TestAProviderThatCannotRunNow:
    """The person sees the provider's own reason, and what to sign in to, at once."""

    @pytest.fixture(autouse=True)
    def _acme(self, _floor_monkeypatch) -> None:
        _floor_monkeypatch.setattr(
            "kiro_crew.dashboard.stt_stream.KiroCrewConfig.load",
            classmethod(lambda cls: _cfg(provider="acme")),
        )
        _floor_monkeypatch.setattr(
            "kiro_crew.dashboard.stt_stream.check_origin", lambda r, require: True
        )

    async def _failure(self, provider: _AcmeStt, *, starts: bool) -> dict:
        _install(stt=(provider,))
        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            if starts:
                assert (await _recv_json(ws))["type"] == "ready"
                await ws.send_bytes(b"\x00\x01" * 8)
                assert (await _recv_json(ws))["type"] == "final"
            frame = await _recv_json(ws)
            await ws.close()
        return frame

    @pytest.mark.asyncio
    async def test_a_session_that_does_not_start(self) -> None:
        acme = _RefusedStt(status=_SIGNED_OUT, problem="internal words")
        assert await self._failure(acme, starts=False) == _UNAVAILABLE_FRAME

    @pytest.mark.asyncio
    async def test_a_sign_in_that_goes_in_the_middle(self) -> None:
        error = {**_UNAVAILABLE_FRAME, "message": " Not signed in\nto Acme. "}
        acme = _RefusedStt(status=ProviderStatus(True), error=error)
        assert await self._failure(acme, starts=True) == _UNAVAILABLE_FRAME

    async def _frames_after_refused_audio(self, acme, *, feed=None, finish=None) -> list:
        """Every frame after ``ready`` of a session of *acme* that takes no audio."""

        async def refuse(_pcm: bytes) -> bool:
            if feed is not None:
                await feed(session)
            return False

        async def end() -> None:
            if finish is not None:
                await finish(session)
            await session._events.put(None)

        session = _Session()
        session.feed = refuse  # type: ignore[method-assign]
        session.finish = end  # type: ignore[method-assign]
        acme.open_stream = lambda _config: session
        _install(stt=(acme,))

        async def collect(ws) -> list:
            return [json.loads(msg.data) async for msg in ws]

        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            assert (await _recv_json(ws))["type"] == "ready"
            await ws.send_bytes(b"\x00\x01" * 8)
            return await finished(collect(ws), "the server closing the socket")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", ["unavailable", "available", "raises", "hangs"])
    async def test_a_session_that_takes_no_more_audio(self, monkeypatch, answer) -> None:
        """Only an answered "not available" names a reason; the rest is the general one."""

        class _Asked(_AcmeStt):
            async def check(self, stt_config: Any) -> ProviderStatus:
                if answer == "raises":
                    raise RuntimeError("no answer")
                if answer == "hangs":
                    await asyncio.Event().wait()
                return _SIGNED_OUT if answer == "unavailable" else ProviderStatus(True)

        if answer == "hangs":
            monkeypatch.setattr(speech_providers, "CHECK_TIMEOUT_SECS", 0)
        frames = await self._frames_after_refused_audio(_Asked())
        assert frames == [_UNAVAILABLE_FRAME if answer == "unavailable" else _GENERAL_FRAME]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("judge", ["in flight", "after a late final"])
    async def test_no_end_of_speech_goes_out_while_the_provider_is_asked(
        self, monkeypatch, judge
    ) -> None:
        """The words are incomplete, so neither a verdict that lands during the check
        nor one for a final that arrives then may send them before the error."""
        from kiro_crew.dashboard import stt_stream

        final = {"type": "final", "text": "said so far"}
        in_flight = judge == "in flight"
        judging, asked = asyncio.Event(), asyncio.Event()
        made: list[Any] = []
        sessions: list[_Session] = []

        async def verdict(*_args, **_kwargs) -> str:
            judging.set()
            await await_until(asked, what="the provider being asked")
            return "COMPLETE"

        def build(ws, _cfg, _request):
            if in_flight:
                made.append(stt_stream._Endpointer(ws, object(), debounce=0))
            else:
                made.append(stt_stream._VadEndpointer(ws, silence_ms=0))
            return made[0]

        monkeypatch.setattr(stt_stream, "run_bg_oneliner", verdict)
        monkeypatch.setattr("kiro_crew.dashboard.stt_stream._build_endpointer", build)

        class _Asked(_AcmeStt):
            async def check(self, stt_config: Any) -> ProviderStatus:
                asked.set()
                if not in_flight:
                    await sessions[0]._events.put(final)
                # The final is noted and every judgment has run to its end.
                await async_wait_until(lambda: sessions[0]._events.empty() and not made[0]._tasks)
                return _SIGNED_OUT

        monkeypatch.setattr(speech_providers, "CHECK_TIMEOUT_SECS", default_timeout())

        async def feed(session) -> None:
            sessions.append(session)
            if in_flight:
                await session._events.put(final)
                await await_until(judging, what="the judge running")

        frames = await self._frames_after_refused_audio(_Asked(), feed=feed)
        assert frames == [final, _UNAVAILABLE_FRAME]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("event_first", [True, False])
    async def test_the_sessions_own_error_and_cores_are_one(self, monkeypatch, event_first) -> None:
        """Whichever goes out first stands alone, on the socket and in the metrics."""
        from kiro_crew.metrics import voice as voice_metrics

        own = {**_UNAVAILABLE_FRAME, "message": "The session says so."}
        counted: list[str] = []
        relayed = asyncio.Event()
        real_observe = voice_metrics.observe_stt_frame

        def observe(frame) -> None:
            if frame["type"] == "error":
                counted.append(frame["code"])
                relayed.set()
            real_observe(frame)

        monkeypatch.setattr(voice_metrics, "observe_stt_frame", observe)

        class _Asked(_AcmeStt):
            async def check(self, stt_config: Any) -> ProviderStatus:
                if event_first:
                    await await_until(relayed, what="the session's own error going out")
                return _SIGNED_OUT

        async def say(session) -> None:
            await session._events.put(dict(own))

        frames = await self._frames_after_refused_audio(
            _Asked(), **{"feed" if event_first else "finish": say}
        )
        assert frames == [own if event_first else _UNAVAILABLE_FRAME]
        assert counted == ["stt_provider_unavailable"]

    @pytest.mark.asyncio
    async def test_the_words_of_an_event_are_cut_and_its_account_is_optional(self) -> None:
        error = {"type": "error", "code": "stt_provider_unavailable", "message": "x" * 500}
        frame = await self._failure(_RefusedStt(status=_SIGNED_OUT, error=error), starts=True)
        assert 0 < len(frame["message"]) <= 200 and "account" not in frame

    @pytest.mark.asyncio
    async def test_a_check_that_names_no_reason_leaves_the_words_to_the_page(self) -> None:
        acme = _RefusedStt(status=ProviderStatus(False), problem="internal words")
        frame = await self._failure(acme, starts=False)
        assert frame == {"type": "error", "code": "stt_provider_unavailable", "message": ""}

    @pytest.mark.asyncio
    async def test_a_request_cancelled_while_the_provider_is_asked_is_audited(
        self, monkeypatch
    ) -> None:
        from kiro_crew.dashboard import stt_stream

        ends: list[str] = []
        monkeypatch.setattr(
            "kiro_crew.dashboard.stt_stream._emit_end_audit",
            lambda _caller, *, outcome: ends.append(outcome),
        )
        asked = asyncio.Event()

        async def refusal() -> None:
            asked.set()
            await asyncio.Event().wait()

        async def start() -> str:
            return "could not start"

        ws = MagicMock(closed=True)
        running = asyncio.ensure_future(
            stt_stream._drive_helper_session(
                ws,
                "test",
                SimpleNamespace(start=start),
                None,
                start_failure_code=lambda: "stt_session_failed",
                label="acme",
                refusal=refusal,
            )
        )
        await await_until(asked, what="the provider was asked")
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert ends == ["error"]

    @pytest.mark.asyncio
    async def test_a_provider_that_can_run_keeps_the_general_failure(self) -> None:
        acme = _RefusedStt(status=ProviderStatus(True), problem="it broke")
        frame = await self._failure(acme, starts=False)
        assert frame == {"type": "error", "code": "stt_session_failed", "message": "it broke"}

    @pytest.mark.asyncio
    async def test_a_check_that_fails_is_no_sign_in_to_ask_for(self) -> None:
        class _Broken(_RefusedStt):
            async def check(self, stt_config: Any) -> ProviderStatus:
                raise RuntimeError("no answer")

        frame = await self._failure(_Broken(status=_SIGNED_OUT, problem="it broke"), starts=False)
        assert frame["code"] == "stt_session_failed"

    @pytest.mark.asyncio
    async def test_another_code_names_no_account(self) -> None:
        error = {"type": "error", "message": "x", "code": "acme_words", "account": "Acme account"}
        frame = await self._failure(_RefusedStt(status=_SIGNED_OUT, error=error), starts=True)
        assert frame == {"type": "error", "code": "stt_session_failed", "message": "x"}


class TestTheLanguageNobodyChose:
    """The picker says Auto for a registered provider, not a locale nobody picked."""

    @pytest.mark.parametrize(
        "provider, stored, shown, offered",
        [
            ("acme", "auto", "auto", True),
            ("acme", "fr-FR", "fr-FR", True),
            ("local", "auto", "auto", True),
            ("transcribe", "auto", "en-US", False),
            ("apple", "auto", "en-US", False),
        ],
    )
    def test_the_picker(self, provider, stored, shown, offered) -> None:
        from kiro_crew.config.sections import SttConfig
        from kiro_crew.dashboard.handlers import core_stt_settings as settings

        _install(stt=(_AcmeStt(),))
        cfg = SttConfig(provider=provider, language_code=stored)
        assert settings._stt_language_code(cfg) == shown
        codes = settings._stt_language_codes(cfg)
        assert ("auto" in codes) is offered
        assert codes.count(shown) == 1


class TestProviderOwnedSessionLimit:
    def _point_at_acme(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "kiro_crew.dashboard.stt_stream.KiroCrewConfig.load",
            classmethod(lambda cls: _cfg(provider="acme")),
        )
        monkeypatch.setattr("kiro_crew.dashboard.stt_stream.check_origin", lambda r, require: True)

    @pytest.mark.parametrize(
        "value, owns",
        [(True, True), (None, False), (False, False), ("yes", False), (1, False)],
    )
    def test_only_exactly_true_owns_the_limit(self, value, owns) -> None:
        acme = _AcmeStt()
        if value is not None:
            acme.owns_session_limit = value  # type: ignore[attr-defined]
        assert speech_providers.owns_session_limit(acme) is owns

    @pytest.mark.asyncio
    async def test_a_provider_that_owns_the_limit_gets_no_core_cap(self, monkeypatch) -> None:
        acme = _AcmeStt(streaming=True)
        acme.owns_session_limit = True  # type: ignore[attr-defined]
        _install(stt=(acme,))
        self._point_at_acme(monkeypatch)
        delays = _record_deadline(monkeypatch)
        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            ready = await _recv_json(ws)
            # The session still runs normally with no cap armed.
            await ws.send_bytes(b"\x00\x01" * 8)
            assert await _recv_json(ws) == {"type": "final", "text": "heard 16 bytes"}
            await ws.send_json({"type": "stop"})
            await ws.close()
        # Core neither advertises a figure it does not know nor arms its deadline:
        # the backend's limit is the only one.
        assert ready == {"type": "ready"}
        assert delays == []

    @pytest.mark.asyncio
    async def test_without_a_declared_limit_core_keeps_its_own_cap(self, monkeypatch) -> None:
        from kiro_crew.dashboard import stt_stream

        _install(stt=(_AcmeStt(streaming=True),))
        self._point_at_acme(monkeypatch)
        delays = _record_deadline(monkeypatch)
        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            ready = await _recv_json(ws)
            await ws.send_json({"type": "stop"})
            await ws.close()
        assert ready["max_duration_ms"] == stt_stream._MAX_STREAM_DURATION_SECS * 1000
        assert delays == [stt_stream._MAX_STREAM_DURATION_SECS]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "code, relayed",
        [
            ("stt_max_duration_exceeded", "stt_max_duration_exceeded"),
            ("made_up_code", "stt_session_failed"),
            (None, "stt_session_failed"),
        ],
    )
    async def test_a_session_error_code_is_relayed_only_when_core_renders_it(
        self, monkeypatch, code, relayed
    ) -> None:
        error = {"type": "error", "message": "ended by the provider"}
        if code is not None:
            error["code"] = code
        _install(stt=(_EndingStt(error),))
        self._point_at_acme(monkeypatch)
        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            assert (await _recv_json(ws))["type"] == "ready"
            await ws.send_bytes(b"\x00\x01" * 8)
            # What was recognised arrives before the error that ends the session.
            assert await _recv_json(ws) == {"type": "final", "text": "said so far"}
            frame = await _recv_json(ws)
            await ws.close()
        assert (frame["type"], frame["code"]) == ("error", relayed)


# ── a pre-boot snapshot never saves a registered name back as off ────────────


class TestPreBootSnapshotIsNeverSavedAsOff:
    """A config loaded without boot resolves a registered name to ``off``; saving keeps the name."""

    def test_a_companion_host_keeps_the_stored_name(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.platform.discovery.plugin_entry_points", lambda: [object()])
        path = _write_config({"stt": {"provider": "acme"}})
        cfg = KiroCrewConfig.load()
        assert cfg.stt.provider == "off"  # no context yet: built-ins only
        cfg.save()
        assert json.loads(path.read_text())["stt"]["provider"] == "acme"

    def test_a_snapshot_taken_before_registration_keeps_it_after_boot(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.platform.discovery.plugin_entry_points", lambda: [])
        path = _write_config({"stt": {"provider": "acme"}})
        cfg = KiroCrewConfig.load()
        assert cfg.stt.provider == "off"
        _install(stt=(_AcmeStt(),))
        cfg.save()
        assert json.loads(path.read_text())["stt"]["provider"] == "acme"

    def test_standalone_still_saves_an_unknown_name_as_off(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.platform.discovery.plugin_entry_points", lambda: [])
        path = _write_config({"stt": {"provider": "acme"}})
        cfg = KiroCrewConfig.load()
        cfg.save()
        assert json.loads(path.read_text())["stt"]["provider"] == "off"


# ── a check is bounded ───────────────────────────────────────────────────────


class TestCheckIsBounded:
    def test_a_blocking_check_returns_at_the_timeout(self, monkeypatch) -> None:
        """The wait is bounded even while the provider's own thread is stuck."""
        import threading

        release, finished = threading.Event(), threading.Event()

        def stuck() -> None:
            release.wait(30)  # flake-ok: released right after the call returns
            finished.set()

        class _Stuck(_AcmeStt):
            async def check(self, stt_config):
                await asyncio.to_thread(stuck)
                return ProviderStatus(True)

        monkeypatch.setattr(speech_providers, "CHECK_TIMEOUT_SECS", 0.05)
        monkeypatch.setattr(speech_providers, "_SYNC_GRACE_SECS", 0.05)
        try:
            status = speech_providers.check_status_sync(_Stuck(), SttConfig())
            returned_while_stuck = not finished.is_set()
        finally:
            release.set()
        assert returned_while_stuck
        assert (status.available, status.error) == (False, True)

    def test_a_blocking_check_that_answers_in_time_keeps_its_answer(self, monkeypatch) -> None:
        """An answer is kept even while the check's own probe thread is still busy."""
        import threading

        release, probe_done = threading.Event(), threading.Event()

        def slow_probe() -> None:
            release.wait(30)  # flake-ok: released right after the call returns
            probe_done.set()

        class _Answers(_AcmeStt):
            async def check(self, stt_config):
                probe = asyncio.ensure_future(asyncio.to_thread(slow_probe))
                await asyncio.sleep(0)
                probe.cancel()
                return ProviderStatus(False, "server unreachable")

        monkeypatch.setattr(speech_providers, "CHECK_TIMEOUT_SECS", 0.5)
        monkeypatch.setattr(speech_providers, "_SYNC_GRACE_SECS", 0.1)
        try:
            status = speech_providers.check_status_sync(_Answers(), SttConfig())
            returned_while_probe_busy = not probe_done.is_set()
        finally:
            release.set()
        # The answer comes back while the check's own probe still holds the
        # loop's executor, so asyncio.run has not returned yet.
        assert returned_while_probe_busy
        assert (status.available, status.reason, status.error) == (
            False,
            "server unreachable",
            False,
        )

    def test_an_async_check_that_ignores_cancel_still_times_out(self, monkeypatch) -> None:
        """``asyncio.wait`` bounds the caller even when the provider swallows cancel."""
        release_flag: dict = {}

        class _Stubborn(_AcmeStt):
            async def check(self, stt_config):
                release = release_flag["event"]
                while not release.is_set():
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        continue  # ignores the cancel, as a badly written client might
                return ProviderStatus(True)

        monkeypatch.setattr(speech_providers, "CHECK_TIMEOUT_SECS", 0.05)

        async def gateway() -> tuple:
            release_flag["event"] = asyncio.Event()
            (row,) = await speech_providers.registered_entries(
                (_Stubborn(),), lambda provider: SttConfig()
            )
            still_running = not release_flag["event"].is_set()
            release_flag["event"].set()
            await asyncio.sleep(0)
            return row, still_running

        row, still_running = asyncio.run(gateway())
        assert still_running
        assert (row["available"], row["error"]) == (False, True)

    def test_a_check_that_cancels_itself_is_a_failure(self) -> None:
        class _SelfCancel(_AcmeStt):
            async def check(self, stt_config):
                raise asyncio.CancelledError

        status = asyncio.run(speech_providers.check_status(_SelfCancel(), SttConfig()))
        assert (status.available, status.error) == (False, True)

    def test_a_cancelled_caller_cancels_the_check(self) -> None:
        seen: dict = {}

        class _Slow(_AcmeStt):
            async def check(self, stt_config):
                seen["started"].set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    seen["cancelled"] = True
                    raise
                return ProviderStatus(True)

        async def caller() -> None:
            seen["started"] = asyncio.Event()
            task = asyncio.create_task(speech_providers.check_status(_Slow(), SttConfig()))
            await await_until(seen["started"], what="the check to start")
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)

        asyncio.run(caller())
        assert seen.get("cancelled") is True

    @pytest.mark.parametrize("failure", ["raises", "not_async"])
    def test_a_failed_blocking_check_reports_an_error(self, failure) -> None:
        class _Broken(_AcmeStt):
            if failure == "raises":

                async def check(self, stt_config):
                    raise RuntimeError("down")

            else:

                def check(self, stt_config):  # type: ignore[override]
                    return ProviderStatus(True)

        status = speech_providers.check_status_sync(_Broken(), SttConfig())
        assert (status.available, status.error) == (False, True)


# ── the Text-to-Speech language ──────────────────────────────────────────────


class TestTtsLanguage:
    """``voice_reply.language_code``: validated, saved, served, handed to a provider."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("", ""),
            ("   ", ""),
            ("en-US", "en-US"),
            (" zh-CN ", "zh-CN"),
            ("yue", "yue"),
            ("zh-Hant-TW", "zh-Hant-TW"),
        ],
    )
    def test_a_language_tag_or_empty_is_accepted(self, value, expected) -> None:
        assert voice_reply.validated_language_code(value) == expected

    @pytest.mark.parametrize(
        "value", [None, 5, ["en-US"], {}, "english", "en_US", "e", "en-", "en-US; rm -rf"]
    )
    def test_anything_else_is_rejected(self, value) -> None:
        assert voice_reply.validated_language_code(value) is None

    def test_synthesis_settings_carry_it_and_drop_a_malformed_one(self) -> None:
        def language(section):
            return voice_reply.synthesis_settings(section)["language_code"]

        assert language(None) == ""
        assert language({"language_code": "de-DE"}) == "de-DE"
        assert language({"language_code": "not a tag"}) == ""

    def test_the_loader_reads_it_and_drops_a_malformed_one(self, monkeypatch) -> None:
        from kiro_crew.slack.handler import _vc, load_voice_reply_config

        monkeypatch.setattr(_vc, "language_code", "")
        monkeypatch.setattr(_vc, "provider", _vc.provider)
        monkeypatch.setattr(_vc, "system_voice", _vc.system_voice)
        _write_config({"voice_reply": {"language_code": "ko-KR"}})
        load_voice_reply_config()
        assert _vc.language_code == "ko-KR"
        _write_config({"voice_reply": {"language_code": ["ko-KR"]}})
        load_voice_reply_config()
        assert _vc.language_code == ""

    def test_the_provider_receives_it(self) -> None:
        acme = _AcmeTts()
        _install(tts=(acme,))
        path = asyncio.run(
            voice_reply.synthesize_speech("hi", provider="acme", language_code="fr-FR")
        )
        assert path is not None
        Path(path).unlink()
        assert acme.spoken[0][1]["language_code"] == "fr-FR"

    @pytest.mark.asyncio
    async def test_the_put_saves_it_and_the_get_serves_it(self, tmp_path, monkeypatch) -> None:
        from kiro_crew.slack.handler import _vc

        _install(tts=(_AcmeTts(),))
        path = _write_config({"voice_reply": {"provider": "acme"}})
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: path)
        monkeypatch.setattr(_vc, "provider", "acme")
        monkeypatch.setattr(_vc, "language_code", "")
        async with TestClient(TestServer(_voice_app(_make_state(tmp_path)))) as client:
            before = await (await client.get("/api/voice/config")).json()
            assert before["language_code"] == ""
            assert before["language_codes"][0] == "" and "ja-JP" in before["language_codes"]

            resp = await client.put("/api/voice/config", json={"language_code": "ja-JP"})
            assert resp.status == 200
            assert json.loads(path.read_text())["voice_reply"]["language_code"] == "ja-JP"
            assert _vc.language_code == "ja-JP"
            after = await (await client.get("/api/voice/config")).json()
            assert after["language_code"] == "ja-JP"

            resp = await client.put("/api/voice/config", json={"language_code": "Japanese!"})
            assert resp.status == 400
            assert (await resp.json())["code"] == "voice_language_invalid"
        assert json.loads(path.read_text())["voice_reply"]["language_code"] == "ja-JP"
        assert _vc.language_code == "ja-JP"

    @pytest.mark.asyncio
    async def test_a_stored_code_outside_the_list_stays_selectable(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.slack.handler import _vc

        monkeypatch.setattr(_vc, "language_code", "th-TH")
        async with TestClient(TestServer(_voice_app(_make_state(tmp_path)))) as client:
            body = await (await client.get("/api/voice/config")).json()
        assert body["language_codes"][-1] == "th-TH"
        assert body["language_codes"].count("th-TH") == 1


# ── the voice a registered provider speaks with ──────────────────────────────


class _VoicedTts(_AcmeTts):
    """Lists voices, and refuses any voice it does not list."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[dict] = []
        self.listing: Any = [
            ProviderVoice("Remi", "Rémi", "fr-FR", "Male"),
            ProviderVoice("Remi", "repeated", "fr-FR", "Male"),
            ProviderVoice("", "no id"),
            ProviderVoice(" outer", "would be changed"),
            ProviderVoice("two  spaces"),
            ProviderVoice("\0simple-select-empty", "a reserved value of the picker"),
            ProviderVoice("x" * 201, "too long"),
            ProviderVoice("y" * 200, "long"),
            SimpleNamespace(id="Bare"),
        ]

    async def voices(self, voice_config: Any) -> Any:
        self.asked.append(voice_config)
        if isinstance(self.listing, Exception):
            raise self.listing
        return self.listing

    async def synthesize(self, text: str, voice_config: Any):
        self.spoken.append((text, voice_config))
        if voice_config["voice"] != "Remi":
            raise _VoiceRefused(f"Acme refused the voice {voice_config['voice']}")
        yield AudioChunk(_wav(b"\x01\x00" * 4), "audio/wav", text)


class _VoiceRefused(Exception):
    code = "voice_rejected"


#: The built-in engine swaps its voice for the last three; an added provider's is kept.
_SPOKEN_TEXTS = pytest.mark.parametrize(
    "text",
    ["Salut", "你好，今天天气很好。", "こんにちは、いい天気ですね。", "안녕하세요, 날씨가 좋네요."],
    ids=["fr", "zh", "ja", "ko"],
)


class TestTtsVoiceChoice:
    """``voice_reply.voice_id`` reaches the provider, which may list and refuse voices."""

    @pytest.fixture
    def acme(self, tmp_path, monkeypatch) -> _VoicedTts:
        from kiro_crew.dashboard.chat_voice import _vc

        acme = _VoicedTts()
        _install(tts=(acme,))
        path = _write_config({"voice_reply": {"provider": "acme"}})
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice.config_path", lambda: path)
        monkeypatch.setattr(_vc, "provider", "acme")
        monkeypatch.setattr(_vc, "default_voice", "Nova")
        monkeypatch.setattr(_vc, "language_code", "fr-FR")
        # A host with a voice for each language, so a swap would show.
        host = [{"id": tag, "name": tag, "language": tag} for tag in ("zh-CN", "ja-JP", "ko-KR")]
        monkeypatch.setattr(voice_reply, "list_system_voices", AsyncMock(return_value=host))
        return acme

    @staticmethod
    def _app(state) -> web.Application:
        from kiro_crew.dashboard.chat_voice import api_voice_voices

        app = _voice_app(state)
        app.router.add_get("/api/voice/voices", api_voice_voices)
        return app

    @pytest.mark.asyncio
    async def test_the_list_is_the_providers_own(self, acme, tmp_path, caplog) -> None:
        async with TestClient(TestServer(self._app(_make_state(tmp_path)))) as client:
            resp = await client.get("/api/voice/voices")
            assert resp.status == 200
            body = await resp.json()
        assert (body["provider"], body["language_code"]) == ("acme", "fr-FR")
        assert body["voices"] == [
            {"id": "Remi", "name": "Rémi", "languageCode": "fr-FR", "gender": "Male"},
            {"id": "two  spaces", "name": "two  spaces", "languageCode": "", "gender": ""},
            {"id": "y" * 200, "name": "long", "languageCode": "", "gender": ""},
            {"id": "Bare", "name": "Bare", "languageCode": "", "gender": ""},
        ]
        assert acme.asked[0]["language_code"] == "fr-FR"
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.name == speech_providers.__name__ and record.levelno == logging.WARNING
        ]
        assert warnings == ["voice list of 'acme': left out 4 entries"]
        assert body["omitted"] == 4

    @pytest.mark.asyncio
    @pytest.mark.parametrize("extra", [0, 1])
    async def test_a_list_over_the_limit_keeps_its_first_voices(
        self, acme, tmp_path, extra
    ) -> None:
        ids = [f"voice-{index}" for index in range(500 + extra)]
        acme.listing = [ProviderVoice(voice_id) for voice_id in ids]
        async with TestClient(TestServer(self._app(_make_state(tmp_path)))) as client:
            resp = await client.get("/api/voice/voices")
            body = await resp.json()
        assert (resp.status, body["omitted"]) == (200, extra)
        assert [voice["id"] for voice in body["voices"]] == ids[:500]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [iter, tuple, lambda entries: None])
    async def test_an_answer_that_is_no_list_is_refused(self, acme, tmp_path, answer) -> None:
        acme.listing = answer([ProviderVoice("Remi")])
        async with TestClient(TestServer(self._app(_make_state(tmp_path)))) as client:
            resp = await client.get("/api/voice/voices")
            assert (resp.status, (await resp.json())["code"]) == (502, "voice_list_failed")

    @pytest.mark.asyncio
    async def test_a_provider_may_change_the_settings_it_is_given(self, acme, tmp_path) -> None:
        async def voices(voice_config: Any) -> Any:
            voice_config.clear()
            return []

        acme.voices = voices
        async with TestClient(TestServer(self._app(_make_state(tmp_path)))) as client:
            resp = await client.get("/api/voice/voices")
            assert (resp.status, (await resp.json())["language_code"]) == (200, "fr-FR")

    @pytest.mark.asyncio
    async def test_a_guest_who_may_not_read_the_settings_gets_no_list(self, acme, tmp_path) -> None:
        @web.middleware
        async def as_guest(request, handler):
            request["app"], request["user"] = "", "U0SOMEONEELSE"
            return await handler(request)

        app = self._app(_make_state(tmp_path))
        app.middlewares.append(as_guest)
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/voice/voices")
            assert (resp.status, (await resp.json())["code"]) == (403, "owner_only")
        assert acme.asked == []

    @pytest.mark.asyncio
    async def test_a_provider_without_a_list_offers_no_voice(self, acme, tmp_path) -> None:
        _install(tts=(_AcmeTts(),))
        async with TestClient(TestServer(self._app(_make_state(tmp_path)))) as client:
            resp = await client.get("/api/voice/voices")
            assert (resp.status, (await resp.json())["voices"]) == (200, [])

    @pytest.mark.asyncio
    async def test_a_failed_list_is_an_error_not_an_empty_one(self, acme, tmp_path, caplog) -> None:
        acme.listing = RuntimeError("secret detail")
        async with TestClient(TestServer(self._app(_make_state(tmp_path)))) as client:
            resp = await client.get("/api/voice/voices")
            body = await resp.json()
        assert (resp.status, body["code"]) == (502, "voice_list_failed")
        assert "secret" not in json.dumps(body)
        (line,) = [r.getMessage() for r in caplog.records if "voice list of" in r.getMessage()]
        assert line == "voice list of 'acme' failed: RuntimeError"
        assert "secret" not in caplog.text

    @pytest.mark.asyncio
    @_SPOKEN_TEXTS
    async def test_a_saved_voice_speaks_the_next_reply(self, acme, tmp_path, text) -> None:
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(self._app(state))) as client:
            assert (await client.put("/api/voice/config", json={"voice": "Remi"})).status == 200
            saved = json.loads(config_path().read_text(encoding="utf-8"))
            assert saved["voice_reply"]["voice_id"] == "Remi"
            resp = await client.post("/api/voice/synthesize", json={"text": text, "slot": "s"})
            assert resp.status == 200
        path = await voice_reply.synthesize_speech(text, provider="acme", voice_id="Remi")
        assert path
        Path(path).unlink()
        assert [(said, config["voice"]) for said, config in acme.spoken] == [(text, "Remi")] * 2

    def test_a_blank_voice_is_sent_as_none_chosen(self, acme, monkeypatch) -> None:
        from kiro_crew.dashboard.chat_voice import _registered_settings, _vc

        monkeypatch.setattr(_vc, "default_voice", "")
        assert _registered_settings("acme")["voice"] == "Ruth"

    @pytest.mark.asyncio
    @_SPOKEN_TEXTS
    async def test_a_refused_voice_is_reported_and_not_replaced(self, acme, tmp_path, text) -> None:
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(self._app(state))) as client:
            resp = await client.post("/api/voice/synthesize", json={"text": text, "slot": "s"})
            body = await resp.json()
        assert (resp.status, body["code"]) == (502, "voice_rejected")
        assert "Nova" in body["error"]
        assert [config["voice"] for _, config in acme.spoken] == ["Nova"]
        # No `speakable`: the browser must not read it in a voice nobody chose.
        assert body["speakable"] is None
        ((kind, frame),) = [c.args[:2] for c in state.broadcast_ws.call_args_list]
        assert (kind, frame["code"]) == ("voice_error", "voice_rejected")


# ── voice product metrics, through the real handlers ─────────────────────────


class TestVoiceMetrics:
    """``metrics.voice`` readings at the real ``/api/ws/stt`` and synthesize handlers."""

    @pytest.fixture
    def emitted(self, monkeypatch) -> list[tuple[str, dict]]:
        from kiro_crew.metrics import voice as voice_metrics

        rows: list[tuple[str, dict]] = []
        monkeypatch.setattr(voice_metrics, "_emit", lambda name, attrs: rows.append((name, attrs)))
        return rows

    def _point_at_acme(self, monkeypatch) -> None:
        monkeypatch.setattr(
            "kiro_crew.dashboard.stt_stream.KiroCrewConfig.load",
            classmethod(lambda cls: _cfg(provider="acme")),
        )
        monkeypatch.setattr("kiro_crew.dashboard.stt_stream.check_origin", lambda r, require: True)

    @pytest.mark.asyncio
    async def test_a_session_counts_started_and_one_ended(self, monkeypatch, emitted) -> None:
        from kiro_crew.metrics import voice as voice_metrics

        _install(stt=(_AcmeStt(streaming=True),))
        self._point_at_acme(monkeypatch)
        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            assert (await _recv_json(ws))["type"] == "ready"
            await ws.send_bytes(b"\x00\x01" * 8)
            assert (await _recv_json(ws))["type"] == "final"
            await ws.send_json({"type": "stop"})
            await async_wait_until(
                lambda: any(n == voice_metrics.VOICE_STT_ENDED for n, _ in emitted)
            )
            await ws.close()
        started = [a for n, a in emitted if n == voice_metrics.VOICE_STT_STARTED]
        ended = [a for n, a in emitted if n == voice_metrics.VOICE_STT_ENDED]
        assert started == [{"provider": "registered"}]
        assert len(ended) == 1
        assert ended[0]["provider"] == "registered"
        assert ended[0]["outcome"] == "ok"
        assert ended[0]["transcript"] == "nonempty"
        assert ended[0]["first_partial"] != "none"
        # Nothing the person said is an attribute.
        assert "heard" not in repr(emitted)

    @pytest.mark.asyncio
    async def test_a_refused_socket_counts_unavailable_and_no_session(
        self, monkeypatch, emitted
    ) -> None:
        from kiro_crew.metrics import voice as voice_metrics

        _install(stt=(_AcmeStt(streaming=False),))
        self._point_at_acme(monkeypatch)
        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            assert (await _recv_json(ws))["code"] == "stt_streaming_disabled"
            await ws.close()
        names = [n for n, _ in emitted]
        assert voice_metrics.VOICE_STT_STARTED not in names
        assert voice_metrics.VOICE_STT_ENDED not in names
        assert (
            voice_metrics.VOICE_UNAVAILABLE,
            {"reason": "provider_not_streaming"},
        ) in emitted

    @pytest.mark.asyncio
    async def test_a_provider_ended_session_counts_its_code_and_timeout(
        self, monkeypatch, emitted
    ) -> None:
        from kiro_crew.metrics import voice as voice_metrics

        error = {"type": "error", "message": "ended", "code": "stt_max_duration_exceeded"}
        _install(stt=(_EndingStt(error),))
        self._point_at_acme(monkeypatch)
        async with TestClient(TestServer(_make_app())) as client:
            ws = await client.ws_connect("/api/ws/stt")
            assert (await _recv_json(ws))["type"] == "ready"
            await ws.send_bytes(b"\x00\x01" * 8)
            await _recv_json(ws)
            await _recv_json(ws)
            # Wait while the server is up: its teardown is what reaches the end.
            await async_wait_until(
                lambda: any(n == voice_metrics.VOICE_STT_ENDED for n, _ in emitted)
            )
            await ws.close()
        errors = [a for n, a in emitted if n == voice_metrics.VOICE_STT_ERRORS]
        (ended,) = [a for n, a in emitted if n == voice_metrics.VOICE_STT_ENDED]
        assert {"provider": "registered", "code": "stt_max_duration_exceeded"} in errors
        assert ended["outcome"] == "timeout"

    @pytest.mark.asyncio
    async def test_a_reply_counts_its_outcome_and_first_audio(
        self, tmp_path, monkeypatch, emitted
    ) -> None:
        from kiro_crew.metrics import voice as voice_metrics

        _install(tts=(_AcmeTts(),))
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        vc = SimpleNamespace(
            provider="acme",
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="+0%",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", vc)
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        async with TestClient(TestServer(_voice_app(state))) as client:
            resp = await client.post("/api/voice/synthesize", json={"text": "hello", "slot": "s1"})
            assert resp.status == 200
        replies = [a for n, a in emitted if n == voice_metrics.VOICE_TTS_REPLIES]
        assert len(replies) == 1
        assert replies[0]["provider"] == "registered"
        assert replies[0]["outcome"] == "ok"
        assert replies[0]["first_audio"] != "none"

    def _vc(self, monkeypatch, provider: str) -> SimpleNamespace:
        vc = SimpleNamespace(
            provider=provider,
            default_voice="Ruth",
            default_engine="generative",
            default_rate="100%",
            default_pitch="+0%",
            system_voice="",
            language_code="",
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_voice._vc", vc)
        return vc

    @pytest.mark.asyncio
    async def test_a_cancelled_reply_counts_cancelled_not_error(
        self, tmp_path, monkeypatch, emitted
    ) -> None:
        from kiro_crew.dashboard import chat_voice
        from kiro_crew.metrics import voice as voice_metrics

        self._vc(monkeypatch, "system")

        async def cancelled(*args, **kwargs):
            raise asyncio.CancelledError

        monkeypatch.setattr(chat_voice, "_synthesize_request", cancelled)
        async with TestClient(TestServer(_voice_app(_make_state(tmp_path)))) as client:
            with contextlib.suppress(Exception):
                await client.post("/api/voice/synthesize", json={"text": "hello", "slot": "s1"})
            await async_wait_until(
                lambda: any(n == voice_metrics.VOICE_TTS_REPLIES for n, _ in emitted)
            )
        (reply,) = [a for n, a in emitted if n == voice_metrics.VOICE_TTS_REPLIES]
        assert reply["outcome"] == "cancelled"

    @pytest.mark.asyncio
    async def test_a_reply_keeps_the_provider_that_spoke_it(
        self, tmp_path, monkeypatch, emitted
    ) -> None:
        from kiro_crew.dashboard import chat_voice
        from kiro_crew.metrics import voice as voice_metrics

        vc = self._vc(monkeypatch, "polly")

        async def switch_then_answer(*args, **kwargs):
            vc.provider = "system"  # a settings PUT lands mid-synthesis
            return web.json_response({"ok": True, "chunks": 1})

        monkeypatch.setattr(chat_voice, "_synthesize_request", switch_then_answer)
        async with TestClient(TestServer(_voice_app(_make_state(tmp_path)))) as client:
            resp = await client.post("/api/voice/synthesize", json={"text": "hello", "slot": "s1"})
            assert resp.status == 200
        (reply,) = [a for n, a in emitted if n == voice_metrics.VOICE_TTS_REPLIES]
        assert reply["provider"] == "polly"

    @pytest.mark.asyncio
    async def test_a_malformed_reply_request_counts_nothing(self, tmp_path, emitted) -> None:
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_voice_app(state))) as client:
            resp = await client.post("/api/voice/synthesize", json={"text": 3})
            assert resp.status == 400
        assert emitted == []
