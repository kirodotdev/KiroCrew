"""The ``openai_compatible`` speech provider: endpoint rules, audio plumbing, live and file paths.

The server side is a loopback aiohttp app that speaks just enough of the OpenAI
Realtime transcription socket and ``/audio/transcriptions``, so the provider is
exercised end to end without a network or a key.
"""

from __future__ import annotations

import array
import asyncio
import base64
import logging
import math
from types import SimpleNamespace

import pytest
import pytest_asyncio
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import transcribe
from kiro_crew.stt import openai_compat as oc
from kiro_crew.testing.wait import async_wait_until, await_until

SPEECH = array.array("h", [int(9000 * math.sin(i / 6.0)) for i in range(1600)]).tobytes()
# 100 ms of quiet room tone at 16 kHz (about -65 dBFS). Room tone, not digital zeros:
# the endpointer seeds its noise floor from the first real frame, as a mic delivers.
QUIET = array.array("h", [int(25 * math.sin(i / 2.0)) for i in range(1600)]).tobytes()


def _stt(**over):
    base = dict(openai_model="gpt-4o-transcribe", language_code="auto", silence_ms=300)
    base.update(over)
    return SimpleNamespace(**base)


# ── model id ──


@pytest.mark.parametrize(
    "value,expected",
    [
        ("gpt-4o-transcribe", "gpt-4o-transcribe"),
        ("  whisper-1 ", "whisper-1"),
        ("Systran/faster-whisper-small", "Systran/faster-whisper-small"),
        ("", None),
        ("   ", None),
        ("bad model", None),
        ("x" * 129, None),
        ("-leading", None),
        (None, None),
        (3, None),
    ],
)
def test_model_id_rule(value, expected):
    assert oc.openai_model_name(value) == expected


# ── base URL ──


def test_base_url_accepts_https_and_private_network_http():
    assert oc.validate_base_url("https://stt.example.com/v1/") == "https://stt.example.com/v1"
    assert oc.validate_base_url("http://127.0.0.1:8000/v1") == "http://127.0.0.1:8000/v1"
    # A server on the owner's own network: loopback, RFC 1918 and link-local literals.
    for url in ("http://10.0.0.5:8910/v1", "http://192.168.1.5/v1", "http://172.16.0.9/v1"):
        assert oc.validate_base_url(url) == url


@pytest.mark.parametrize(
    "url", ["http://8.8.8.8/v1", "http://[2606:4700:4700::1111]/v1", "http://0x7f.1/v1"]
)
def test_cleartext_http_to_a_public_literal_is_refused(url):
    with pytest.raises(oc.EndpointError):
        oc.validate_base_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://stt.example.com/v1",  # cleartext off this machine
        "http://localhost:8000/v1",  # a name is not proof of loopback
        "https://user:pw@stt.example.com/v1",
        "https://stt.example.com/v1?key=1",
        "https://stt.example.com/v1#x",
        "ftp://stt.example.com",
        "not a url",
        "https://",
    ],
)
def test_base_url_refusals_never_echo_the_value(url):
    with pytest.raises(oc.EndpointError) as caught:
        oc.validate_base_url(url)
    assert caught.value.code == oc.CODE_NOT_CONFIGURED
    assert url not in str(caught.value) or url == "not a url"


# ── vault ──


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    from kiro_crew.config.paths import config_dir
    from kiro_crew.secrets import SecretVault

    return SecretVault(config_dir())


def test_nothing_stored_is_not_configured(vault):
    with pytest.raises(oc.EndpointError) as caught:
        oc.resolve_endpoint()
    assert caught.value.code == oc.CODE_NOT_CONFIGURED
    ready = oc.availability(_stt())
    assert (ready.ok, ready.code) == (False, oc.CODE_NOT_CONFIGURED)


def test_a_key_alone_means_openai_itself(vault):
    vault.set_sync(oc.VAULT_API_KEY, "sk-test")
    endpoint = oc.resolve_endpoint()
    assert (endpoint.base_url, endpoint.api_key, endpoint.default_url) == (
        oc.DEFAULT_BASE_URL,
        "sk-test",
        True,
    )
    assert oc.availability(_stt()).ok


def test_a_loopback_server_needs_no_key(vault):
    vault.set_sync(oc.VAULT_BASE_URL, "http://127.0.0.1:9/v1")
    endpoint = oc.resolve_endpoint()
    assert (endpoint.base_url, endpoint.api_key) == ("http://127.0.0.1:9/v1", "")


def test_a_key_that_is_not_one_line_is_refused(vault):
    vault.set_sync(oc.VAULT_API_KEY, "sk-test\r\nX-Evil: 1")
    with pytest.raises(oc.EndpointError):
        oc.resolve_endpoint()


def test_config_json_cannot_redirect_the_audio():
    """The endpoint is read from the vault only; no config field names a URL or a key."""
    from dataclasses import fields

    from kiro_crew.config.sections import SttConfig

    names = {f.name for f in fields(SttConfig)}
    assert not {n for n in names if "url" in n or "api_key" in n or n == "endpoint"}


# ── audio ──


def _samples(pcm: bytes) -> list[int]:
    out = array.array("h")
    out.frombytes(pcm)
    return out.tolist()


def test_resampler_is_chunk_invariant_and_scales_the_rate():
    ramp = array.array("h", [i * 10 for i in range(1600)]).tobytes()
    whole = oc._Resampler().process(ramp)
    split = oc._Resampler()
    pieces = b"".join(split.process(ramp[i : i + 322]) for i in range(0, len(ramp), 322))
    assert pieces == whole
    assert abs(len(_samples(whole)) - 1600 * 3 // 2) <= 2
    out = _samples(whole)
    assert all(a <= b for a, b in zip(out, out[1:]))


def _verdicts(turn, chunks):
    return [turn.feed(chunk).verdict for chunk in chunks]


def test_turn_commits_after_speech_then_silence():
    turn = oc._Turn(silence_ms=300)
    assert _verdicts(turn, [QUIET] + [SPEECH] * 3) == ["", "", "", ""]
    assert _verdicts(turn, [QUIET] * 3) == ["", "", "commit"]


def test_turn_discards_audio_that_never_held_speech():
    turn = oc._Turn(silence_ms=300)
    seen = _verdicts(turn, [QUIET] * 60)
    assert "commit" not in seen
    assert seen.index("discard") == oc.IDLE_DISCARD_MS // 100 - 1


def test_turn_is_cut_when_the_speaker_never_pauses():
    turn = oc._Turn(silence_ms=700)
    seen = _verdicts(turn, [QUIET] + [SPEECH] * (oc.MAX_TURN_MS // 100 + 2))
    assert seen.index("commit") == oc.MAX_TURN_MS // 100 - 1


def test_turn_uses_the_shared_endpointer():
    from kiro_crew.stt.vad import Endpointer

    assert isinstance(oc._Turn(silence_ms=700).endpointer, Endpointer)
    assert not hasattr(oc, "_TurnGate")


def test_a_word_that_opens_the_capture_is_kept_though_the_endpointer_never_latched():
    """The endpointer seeds its floor at the word's level, so it never latches on it."""
    turn = oc._Turn(silence_ms=300)
    seen = _verdicts(turn, [SPEECH] * 2 + [QUIET] * 60)
    assert not turn.endpointer.speech_frames_seen
    assert "discard" not in seen
    assert seen.index("commit") == oc.IDLE_DISCARD_MS // 100 - 1


def test_a_word_that_opens_the_capture_is_worth_sending_at_the_end():
    turn = oc._Turn(silence_ms=300)
    _verdicts(turn, [SPEECH] * 3 + [QUIET])
    assert not turn.endpointer.speech_frames_seen
    assert turn.worth_sending()


def test_a_click_in_room_tone_is_not_speech():
    click = SPEECH[: 2 * 640]  # 40 ms: two frames, under MIN_SPEECH_FRAMES
    turn = oc._Turn(silence_ms=300)
    seen = _verdicts(turn, [QUIET, click] + [QUIET] * 60)
    assert "commit" not in seen
    assert not turn.worth_sending()


# ── fake server ──


class FakeOpenAI:
    """Just enough of the Realtime transcription socket and the file endpoint."""

    def __init__(
        self,
        *,
        reject_with=None,
        error_on_commit=False,
        error_on_update=False,
        no_realtime=False,
        models_status=None,
        realtime_page=False,
        redirect_to=None,
        reply_bytes=None,
    ):
        self.realtime_page = realtime_page
        self.redirect_to = redirect_to
        self.reply_bytes = reply_bytes
        self.reject_with = reject_with
        self.models_status = models_status
        self.error_on_commit = error_on_commit
        self.error_on_update = error_on_update
        self.sockets_closed = 0
        self.no_realtime = no_realtime
        self.uploads: list[dict] = []
        self.auth: list[str | None] = []
        self.updates: list[dict] = []
        self.audio = bytearray()
        #: Bytes of 24 kHz audio each commit closed, from the buffer's start or last commit.
        self.committed: list[int] = []
        self.commits = 0
        self.clears = 0
        self.upload: dict | None = None
        self.app = web.Application()
        self.app.router.add_get("/v1/realtime", self.realtime)
        self.app.router.add_post("/v1/audio/transcriptions", self.transcriptions)
        self.app.router.add_get("/v1/models", self.models)

    async def models(self, request: web.Request) -> web.Response:
        self.auth.append(request.headers.get("Authorization"))
        if self.redirect_to:
            raise web.HTTPTemporaryRedirect(self.redirect_to + "/models")
        if self.reject_with:
            return web.Response(status=self.reject_with)
        if self.models_status:
            return web.Response(status=self.models_status)
        return web.json_response({"object": "list", "data": [{"id": "m"}]})

    async def realtime(self, request: web.Request) -> web.StreamResponse:
        self.auth.append(request.headers.get("Authorization"))
        assert request.query.get("intent") == "transcription"
        if self.redirect_to:
            raise web.HTTPTemporaryRedirect(self.redirect_to + "/realtime?intent=transcription")
        if self.realtime_page:
            return web.Response(text="<html>welcome</html>", content_type="text/html")
        if self.no_realtime:
            return web.Response(status=404)
        if self.reject_with:
            return web.Response(status=self.reject_with)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        if not self.error_on_update:
            await ws.send_json({"type": "session.created", "session": {}})
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            event = msg.json()
            kind = event["type"]
            if kind == "session.update":
                self.updates.append(event)
                if self.error_on_update:
                    await ws.send_json({"type": "error", "error": {"code": "model_not_found"}})
            elif kind == "input_audio_buffer.append":
                self.audio += base64.b64decode(event["audio"])
            elif kind == "input_audio_buffer.clear":
                self.clears += 1
                self.audio.clear()
            elif kind == "input_audio_buffer.commit":
                self.commits += 1
                self.committed.append(len(self.audio) - sum(self.committed))
                if self.error_on_commit:
                    await ws.send_json(
                        {"type": "error", "error": {"code": "boom", "message": "SECRET-DETAIL"}}
                    )
                    continue
                item = f"item_{self.commits}"
                await ws.send_json({"type": "input_audio_buffer.committed", "item_id": item})
                await ws.send_json(
                    {
                        "type": "conversation.item.input_audio_transcription.delta",
                        "item_id": item,
                        "delta": "hello ",
                    }
                )
                await ws.send_json(
                    {
                        "type": "conversation.item.input_audio_transcription.completed",
                        "item_id": item,
                        "transcript": f"hello {self.commits}",
                    }
                )
        self.sockets_closed += 1
        return ws

    async def transcriptions(self, request: web.Request) -> web.Response:
        self.auth.append(request.headers.get("Authorization"))
        if self.redirect_to:
            raise web.HTTPTemporaryRedirect(self.redirect_to + "/audio/transcriptions")
        if self.reject_with:
            return web.Response(status=self.reject_with)
        form = await request.post()
        upload = form["file"]
        self.upload = {
            "model": form["model"],
            "language": form.get("language"),
            "filename": upload.filename,
            "size": len(upload.file.read()),
        }
        self.uploads.append(self.upload)
        if self.reply_bytes:
            return web.json_response({"text": "x" * self.reply_bytes})
        return web.json_response({"text": f" spoken words {len(self.uploads)} "})


@pytest_asyncio.fixture
async def fake(monkeypatch):
    async def make(**kwargs):
        server = FakeOpenAI(**kwargs)
        test_server = TestServer(server.app, host="127.0.0.1")
        await test_server.start_server()
        endpoint = oc.Endpoint(f"http://127.0.0.1:{test_server.port}/v1", "sk-test", False)
        monkeypatch.setattr(oc, "resolve_endpoint", lambda: endpoint)
        servers.append(test_server)
        return server

    servers: list[TestServer] = []
    yield make
    for test_server in servers:
        await test_server.close()


async def _collect(session) -> list[dict]:
    return [event async for event in session.events()]


# ── live session ──


@pytest.mark.asyncio
async def test_live_turn_streams_partial_then_final_in_order(fake):
    server = await fake()
    session = oc.StreamingSession(_stt(language_code="vi-VN"))
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3:
        assert await session.feed(chunk)
    await session.finish()
    events = await await_until(collector, what="the session's events")
    await session.close()

    assert events == [
        {"type": "partial", "text": "hello "},
        {"type": "final", "text": "hello 1"},
    ]
    assert server.auth == ["Bearer sk-test"]
    update = server.updates[0]["session"]
    assert update["type"] == "transcription"
    assert update["audio"]["input"]["turn_detection"] is None
    assert update["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": 24000}
    assert update["audio"]["input"]["transcription"] == {
        "model": "gpt-4o-transcribe",
        "language": "vi",
    }
    # 700 ms of 16 kHz audio reaches the server as 24 kHz.
    assert abs(len(server.audio) // 2 - 700 * 24) <= 4


@pytest.mark.asyncio
async def test_auto_language_sends_none(fake):
    server = await fake()
    session = oc.StreamingSession(_stt(language_code="auto"))
    assert await session.start() is None
    await session.close()
    assert "language" not in server.updates[0]["session"]["audio"]["input"]["transcription"]


@pytest.mark.asyncio
async def test_finish_commits_the_turn_still_in_flight(fake):
    server = await fake()
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 2:
        assert await session.feed(chunk)
    await session.finish()
    events = await await_until(collector, what="the session's events")
    await session.close()
    assert [e["type"] for e in events] == ["partial", "final"]
    assert server.commits == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("no_realtime", [False, True], ids=["realtime", "turn-by-turn"])
async def test_a_word_that_opens_the_capture_reaches_the_server(fake, no_realtime):
    """Push-to-talk: one short word the moment the mic opens, a pause, then stop."""
    server = await fake(no_realtime=no_realtime)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [SPEECH] * 3 + [QUIET] * 3:
        assert await session.feed(chunk)
    await session.finish()
    events = await await_until(collector, what="the session's events")
    await session.close()
    assert [e["type"] for e in events][-1] == "final"
    assert (server.commits, len(server.uploads)) == ((0, 1) if no_realtime else (1, 0))


@pytest.mark.asyncio
async def test_silence_is_cleared_not_transcribed(fake):
    server = await fake()
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for _ in range(60):
        assert await session.feed(QUIET)
    await session.finish()
    assert await await_until(collector, what="the session's events") == []
    await session.close()
    assert server.commits == 0
    assert server.clears >= 1


@pytest.mark.asyncio
async def test_rejected_key_is_reported_with_its_own_code(fake):
    await fake(reject_with=401)
    session = oc.StreamingSession(_stt())
    message = await session.start()
    assert message == "The speech server refused the API key."
    assert session.failure_code == oc.CODE_AUTH
    await session.close()


@pytest.mark.asyncio
async def test_server_error_text_is_not_relayed(fake):
    await fake(error_on_commit=True)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3:
        await session.feed(chunk)
    events = await await_until(collector, what="the session's events")
    await session.close()
    assert events == [
        {"type": "error", "message": "The speech server reported an error.", "code": oc.CODE_FAILED}
    ]
    assert "SECRET-DETAIL" not in repr(events)


@pytest.mark.asyncio
async def test_nothing_configured_refuses_to_start(vault):
    session = oc.StreamingSession(_stt())
    message = await session.start()
    assert message and "Settings > Secrets" in message
    assert session.failure_code == oc.CODE_NOT_CONFIGURED
    await session.close()


# ── files ──


@pytest.mark.asyncio
async def test_file_upload_names_the_container_and_trims_the_text(fake, tmp_path):
    server = await fake()
    wav = tmp_path / "memo"
    wav.write_bytes(b"RIFF" + bytes(60))
    text = await oc.transcribe_file(str(wav), _stt(language_code="de-DE"))
    assert text == "spoken words 1"
    assert server.upload == {
        "model": "gpt-4o-transcribe",
        "language": "de",
        "filename": "audio.wav",
        "size": 64,
    }
    assert server.auth == ["Bearer sk-test"]


@pytest.mark.asyncio
async def test_file_failures_return_none_and_empty_file_is_silence(fake, tmp_path):
    await fake(reject_with=500)
    clip = tmp_path / "clip.webm"
    clip.write_bytes(b"\x1a\x45\xdf\xa3" + bytes(10))
    assert await oc.transcribe_file(str(clip), _stt()) is None
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    assert await oc.transcribe_file(str(empty), _stt()) == ""
    assert await oc.transcribe_file(str(tmp_path / "missing"), _stt()) is None


def test_container_sniffing():
    assert oc.sniff_extension(b"OggS....") == ".ogg"
    assert oc.sniff_extension(b"\x00\x00\x00\x18ftypM4A ") == ".m4a"
    assert oc.sniff_extension(b"\x1a\x45\xdf\xa3....") == ".webm"
    assert oc.sniff_extension(b"???") == ".webm"
    # A bare MPEG frame (no ID3 tag): MPEG-1 and MPEG-2 Layer III; ADTS AAC is not MP3.
    assert oc.sniff_extension(b"\xff\xfb\x90\x00") == ".mp3"
    assert oc.sniff_extension(b"\xff\xf3\x44\xc4") == ".mp3"
    assert oc.sniff_extension(b"\xff\xf1\x50\x80") == ".webm"


# ── wiring ──


def test_provider_name_is_pinned_across_modules():
    from kiro_crew.config.sections import SttConfig, valid_stt_providers

    assert transcribe.STT_PROVIDER_OPENAI == oc.PROVIDER == "openai_compatible"
    assert oc.PROVIDER in valid_stt_providers()
    assert valid_stt_providers()[-1] == "off"
    assert SttConfig().openai_model == oc.OPENAI_MODEL_UNSET == ""


def test_auto_language_is_kept_for_this_provider_only_with_local():
    from kiro_crew.config.sections import SttConfig

    assert (
        SttConfig(provider="openai_compatible", language_code="auto").effective_language_code
        == "auto"
    )
    assert SttConfig(provider="local", language_code="auto").effective_language_code == "auto"
    assert SttConfig(provider="transcribe", language_code="auto").effective_language_code == "en-US"


def test_a_bad_stored_model_degrades_to_unset(caplog):
    from kiro_crew.config.sections import _validated_stt_openai_model

    assert _validated_stt_openai_model(None) == ""
    assert _validated_stt_openai_model("   ") == ""
    assert _validated_stt_openai_model(" whisper-1 ") == "whisper-1"
    with caplog.at_level("WARNING"):
        assert _validated_stt_openai_model("has space") == ""
    assert "has space" not in caplog.text


def test_this_provider_streams_but_has_no_duration_ceiling_or_split(vault):
    from kiro_crew.dashboard.stt_stream import streaming_providers

    assert oc.PROVIDER in streaming_providers()
    config = SimpleNamespace(provider=oc.PROVIDER)
    assert transcribe.batch_duration_cap_secs(config) is None
    assert transcribe.provider_splits_oversized(config) is False


@pytest.mark.asyncio
async def test_batch_dispatch_goes_to_this_provider(fake, tmp_path):
    server = await fake()
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF" + bytes(30))
    config = SimpleNamespace(
        enabled=True,
        provider=oc.PROVIDER,
        openai_model="whisper-1",
        language_code="auto",
        timeout_secs=30,  # flake-ok: the upload's HTTP ceiling in config, never waited on
    )
    assert await transcribe.transcribe_audio(str(clip), config) == "spoken words 1"
    assert server.upload["model"] == "whisper-1"


@pytest.mark.asyncio
async def test_dictation_socket_carries_the_provider_through_core_redaction_and_audit(
    fake, monkeypatch
):
    """The real ``/api/ws/stt``: gate, dispatch, caps, redaction and the audit pair all apply."""
    from stt_stream_helpers import _cfg, _make_app, _recv_json, _wait_for_operation

    from kiro_crew.dashboard import stt_stream

    server = await fake()
    audit: list[dict] = []
    monkeypatch.setattr(
        stt_stream.KiroCrewConfig,
        "load",
        classmethod(
            lambda cls: _cfg(provider=oc.PROVIDER, silence_ms=300, openai_model="test-model")
        ),
    )
    monkeypatch.setattr(stt_stream, "check_origin", lambda request, require: True)
    monkeypatch.setattr(
        stt_stream,
        "sel",
        lambda: SimpleNamespace(log_api_access=lambda **event: audit.append(event)),
    )
    monkeypatch.setattr(stt_stream, "_build_endpointer", lambda *args: None)
    monkeypatch.setattr(stt_stream, "_redacted", lambda text: text.replace("hello", "howdy"))
    async with TestClient(TestServer(_make_app(), host="127.0.0.1")) as client:
        ws = await client.ws_connect("/api/ws/stt")
        ready = await _recv_json(ws)
        assert ready["type"] == "ready"
        # The generic cap applies: Meetings reads this figure to rotate its socket.
        assert ready["max_duration_ms"] > 0
        for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3:
            await ws.send_bytes(chunk)
        assert await _recv_json(ws) == {"type": "partial", "text": "howdy"}
        assert await _recv_json(ws) == {"type": "final", "text": "howdy 1"}
        await ws.send_json({"type": "stop"})
        await ws.close()
    await _wait_for_operation(audit, "stt_stream_end")
    assert [event["operation"] for event in audit] == ["stt_stream_start", "stt_stream_end"]
    assert server.auth == ["Bearer sk-test"]


@pytest.mark.asyncio
async def test_dictation_socket_reports_a_refused_key_by_code(fake, monkeypatch):
    from stt_stream_helpers import _cfg, _make_app, _recv_json, _wait_for_operation

    from kiro_crew.dashboard import stt_stream

    await fake(reject_with=401)
    audit: list[dict] = []
    monkeypatch.setattr(
        stt_stream.KiroCrewConfig,
        "load",
        classmethod(lambda cls: _cfg(provider=oc.PROVIDER, openai_model="test-model")),
    )
    monkeypatch.setattr(stt_stream, "check_origin", lambda request, require: True)
    monkeypatch.setattr(
        stt_stream,
        "sel",
        lambda: SimpleNamespace(log_api_access=lambda **event: audit.append(event)),
    )
    monkeypatch.setattr(stt_stream, "_build_endpointer", lambda *args: None)
    async with TestClient(TestServer(_make_app(), host="127.0.0.1")) as client:
        ws = await client.ws_connect("/api/ws/stt")
        frame = await _recv_json(ws)
        assert frame["type"] == "error"
        assert frame["code"] == oc.CODE_AUTH
        await ws.close()
    await _wait_for_operation(audit, "stt_stream_end")
    assert [event["operation"] for event in audit] == ["stt_stream_start", "stt_stream_end"]


# ── a server with no Realtime socket ──


@pytest.mark.asyncio
async def test_server_without_realtime_is_driven_turn_by_turn(fake):
    server = await fake(no_realtime=True)
    session = oc.StreamingSession(_stt(language_code="vi-VN"))
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3 + [QUIET] + [SPEECH] * 2:
        assert await session.feed(chunk)
    await session.finish()
    events = await await_until(collector, what="the session's events")
    await session.close()

    # One final per turn, in the order spoken, and no partials: the server answers a turn whole.
    assert events == [
        {"type": "final", "text": "spoken words 1"},
        {"type": "final", "text": "spoken words 2"},
    ]
    assert [u["filename"] for u in server.uploads] == ["audio.wav", "audio.wav"]
    assert server.uploads[0]["language"] == "vi"
    assert server.uploads[0]["model"] == "gpt-4o-transcribe"
    assert set(server.auth) == {"Bearer sk-test"}


@pytest.mark.asyncio
async def test_turn_upload_is_a_16khz_mono_wav_of_exactly_the_turn(fake, monkeypatch):
    await fake(no_realtime=True)
    sent: list[bytes] = []
    real = oc._post_transcription

    async def spy(http, endpoint, data, model, language):
        sent.append(data)
        return await real(http, endpoint, data, model, language)

    monkeypatch.setattr(oc, "_post_transcription", spy)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3:
        await session.feed(chunk)
    await session.finish()
    await await_until(collector, what="the session's events")
    await session.close()

    import io
    import wave

    with wave.open(io.BytesIO(sent[0])) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000)
        # the room tone before it, the speech, and the pause that ended it
        assert w.getnframes() == 1600 + 1600 * 3 + 1600 * 3


@pytest.mark.asyncio
async def test_wrong_key_on_a_server_without_realtime_is_a_setup_failure(fake):
    await fake(reject_with=401)
    session = oc.StreamingSession(_stt())
    assert await session.start() == "The speech server refused the API key."
    assert session.failure_code == oc.CODE_AUTH
    await session.close()


@pytest.mark.asyncio
async def test_a_proxy_that_forbids_the_model_list_still_transcribes(fake):
    """A transcription-only proxy answers /models with 403: the route is closed, not
    the key, so the turn-by-turn session starts and its uploads go through."""
    server = await fake(no_realtime=True, models_status=403)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3:
        assert await session.feed(chunk)
    await session.finish()
    events = await await_until(collector, what="the session's events")
    await session.close()
    assert events == [{"type": "final", "text": "spoken words 1"}]
    assert len(server.uploads) == 1


@pytest.mark.asyncio
async def test_silence_only_uploads_nothing_in_turn_mode(fake):
    server = await fake(no_realtime=True)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for _ in range(60):
        assert await session.feed(QUIET)
    await session.finish()
    assert await await_until(collector, what="the session's events") == []
    await session.close()
    assert server.uploads == []


@pytest.mark.asyncio
async def test_unreachable_server_is_not_mistaken_for_a_missing_realtime_route(monkeypatch):
    endpoint = oc.Endpoint("http://127.0.0.1:9/v1", "sk-test", False)  # nothing listens on 9
    monkeypatch.setattr(oc, "resolve_endpoint", lambda: endpoint)
    session = oc.StreamingSession(_stt())
    assert await session.start() == "Could not connect to the speech server."
    assert session.failure_code == oc.CODE_FAILED
    await session.close()


# ── no default model ──


def test_an_unset_model_is_not_configured_even_with_an_endpoint(vault):
    vault.set_sync(oc.VAULT_API_KEY, "sk-test")
    ready = oc.availability(_stt(openai_model=""))
    assert (ready.ok, ready.code) == (False, oc.CODE_NOT_CONFIGURED)
    assert "Settings > Voice" in ready.detail


@pytest.mark.asyncio
async def test_an_unset_model_refuses_the_live_session_before_any_network(fake):
    server = await fake()
    session = oc.StreamingSession(_stt(openai_model=""))
    message = await session.start()
    assert message and "Settings > Voice" in message
    assert session.failure_code == oc.CODE_NOT_CONFIGURED
    await session.close()
    assert server.auth == [], "nothing may reach the server without a chosen model"


@pytest.mark.asyncio
async def test_an_unset_model_refuses_the_turn_by_turn_session(fake):
    server = await fake(no_realtime=True)
    chunked = oc._ChunkedSession(_stt(openai_model=""))
    assert await chunked.start()
    assert chunked.failure_code == oc.CODE_NOT_CONFIGURED
    await chunked.close()
    assert server.auth == []


@pytest.mark.asyncio
async def test_an_unset_model_uploads_no_file(fake, tmp_path):
    server = await fake()
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF" + bytes(30))
    assert await oc.transcribe_file(str(clip), _stt(openai_model="")) is None
    assert server.uploads == [] and server.auth == []


def test_the_default_carries_no_concrete_model_id():
    """The model-selection gate in code-review.yml refuses a concrete id as a default."""
    import re
    from pathlib import Path

    src = Path(oc.__file__).read_text(encoding="utf-8")
    gate = re.compile(
        r"""(=|":)\s*["'](claude-(opus|sonnet|haiku|fable)|opus-[0-9]|sonnet-[0-9]|haiku-[0-9]|fable-[0-9]|gpt-[0-9])"""
    )
    assert not [line for line in src.splitlines() if gate.search(line)]


# ── no silent loss, bounded retention ──


def _drained(session) -> list[dict]:
    out = []
    while not session._queue.empty():
        event = session._queue.get_nowait()
        if event is not None:
            out.append(event)
    return out


@pytest.mark.asyncio
async def test_a_failed_live_turn_is_reported_when_the_session_ends():
    session = oc.StreamingSession(_stt())
    session._on_event({"type": "input_audio_buffer.committed", "item_id": "a"})
    session._on_event(
        {"type": "conversation.item.input_audio_transcription.failed", "item_id": "a"}
    )
    session._on_event({"type": "input_audio_buffer.committed", "item_id": "b"})
    session._on_event(
        {
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": "b",
            "transcript": "kept",
        }
    )
    await session.finish()
    events = _drained(session)
    assert events[:2] == [{"type": "final", "text": ""}, {"type": "final", "text": "kept"}]
    assert events[-1] == {
        "type": "error",
        "message": oc._LOST_TURNS_MESSAGE,
        "code": oc.CODE_FAILED,
    }


@pytest.mark.asyncio
async def test_a_live_turn_still_outstanding_at_the_deadline_is_reported(monkeypatch):
    monkeypatch.setattr(oc, "_FINAL_SECS", 0)
    session = oc.StreamingSession(_stt())
    session._outstanding = 1
    session._idle.clear()
    await session.finish()
    assert _drained(session) == [
        {"type": "error", "message": oc._DRAIN_TIMEOUT_MESSAGE, "code": oc.CODE_FAILED}
    ]


def test_a_server_cannot_grow_one_turn_without_bound():
    session = oc.StreamingSession(_stt())
    session._on_event({"type": "input_audio_buffer.committed", "item_id": "a"})
    delta = {
        "type": "conversation.item.input_audio_transcription.delta",
        "item_id": "a",
        "delta": "x" * 1000,
    }
    for _ in range(50):
        session._on_event(delta)
    assert len(session._pending.get("a", "")) <= oc._MAX_TURN_TEXT_CHARS
    assert session.failure_code == oc.CODE_FAILED
    assert _drained(session)[-1]["message"] == oc._OVERFLOW_MESSAGE


def test_a_server_cannot_open_turns_without_bound():
    session = oc.StreamingSession(_stt())
    for n in range(oc._MAX_OPEN_TURNS + 5):
        session._on_event({"type": "input_audio_buffer.committed", "item_id": f"i{n}"})
        session._on_event(
            {
                "type": "conversation.item.input_audio_transcription.delta",
                "item_id": f"i{n}",
                "delta": "x",
            }
        )
    assert len(session._order) <= oc._MAX_OPEN_TURNS
    assert len(session._pending) <= oc._MAX_OPEN_TURNS
    assert session.failure_code == oc.CODE_FAILED


def test_a_server_cannot_store_an_item_id_without_bound():
    session = oc.StreamingSession(_stt())
    huge = "i" * (oc._MAX_ITEM_ID_CHARS + 1)
    session._on_event({"type": "input_audio_buffer.committed", "item_id": huge})
    assert not session._order and not session._pending
    assert session.failure_code == oc.CODE_FAILED
    assert _drained(session)[-1]["message"] == oc._OVERFLOW_MESSAGE


def _completed(item, text="t"):
    return {
        "type": "conversation.item.input_audio_transcription.completed",
        "item_id": item,
        "transcript": text,
    }


def test_events_for_an_item_never_committed_are_ignored():
    session = oc.StreamingSession(_stt())
    session._outstanding = 1
    session._idle.clear()
    for kind in ("delta", "completed", "failed"):
        session._on_event(
            {
                "type": f"conversation.item.input_audio_transcription.{kind}",
                "item_id": "never-committed",
                "delta": "x",
                "transcript": "x",
            }
        )
    assert _drained(session) == []
    assert (session._outstanding, session._idle.is_set(), session._lost_turns) == (1, False, 0)
    assert not session._pending and session.failure_code is None


def test_a_second_completion_of_one_turn_is_ignored():
    session = oc.StreamingSession(_stt())
    session._on_event({"type": "input_audio_buffer.committed", "item_id": "a"})
    session._on_event(_completed("a", "once"))
    session._on_event(_completed("a", "twice"))
    assert _drained(session) == [{"type": "final", "text": "once"}]


def test_finals_the_relay_does_not_drain_are_bounded():
    session = oc.StreamingSession(_stt())
    for n in range(oc._MAX_QUEUED_EVENTS + 10):
        session._on_event({"type": "input_audio_buffer.committed", "item_id": f"i{n}"})
        session._on_event(_completed(f"i{n}"))
    assert session.failure_code == oc.CODE_FAILED
    events = _drained(session)
    assert len(events) == oc._MAX_QUEUED_EVENTS + 1
    assert events[-1] == {"type": "error", "message": oc._OVERFLOW_MESSAGE, "code": oc.CODE_FAILED}


def test_nothing_is_queued_after_the_session_failed():
    session = oc.StreamingSession(_stt())
    session._fail(oc.CODE_FAILED, "x")
    session._on_event({"type": "input_audio_buffer.committed", "item_id": "a"})
    session._on_event(_completed("a"))
    assert [e["type"] for e in _drained(session)] == ["error"]


@pytest.mark.asyncio
async def test_turn_by_turn_finals_the_relay_does_not_drain_are_bounded(monkeypatch):
    async def answer(http, endpoint, data, model, language):
        return 200, "words"

    monkeypatch.setattr(oc, "_post_transcription", answer)
    chunked = oc._ChunkedSession(_stt())
    chunked._http = object()
    chunked._endpoint = oc.Endpoint("http://127.0.0.1:9/v1", "", False)
    for _ in range(oc._MAX_QUEUED_EVENTS):
        chunked._queue.put_nowait({"type": "final", "text": "undelivered"})
    chunked._jobs.put_nowait(b"\x00\x00" * 1600)
    chunked._jobs.put_nowait(None)
    await chunked._work()
    assert chunked.failure_code == oc.CODE_FAILED
    assert chunked._queue.qsize() == oc._MAX_QUEUED_EVENTS + 1


@pytest.mark.asyncio
async def test_a_failed_upload_in_turn_mode_is_reported_when_the_session_ends(fake, monkeypatch):
    await fake(no_realtime=True)

    async def refuse(http, endpoint, data, model, language):
        return 500, None

    monkeypatch.setattr(oc, "_post_transcription", refuse)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3:
        assert await session.feed(chunk)
    await session.finish()
    events = await await_until(collector, what="the session's events")
    await session.close()
    assert events == [{"type": "error", "message": oc._LOST_TURNS_MESSAGE, "code": oc.CODE_FAILED}]


@pytest.mark.asyncio
async def test_an_upload_still_running_at_the_deadline_is_reported(fake, monkeypatch):
    await fake(no_realtime=True)
    monkeypatch.setattr(oc, "_CHUNK_FINAL_SECS", 0)

    async def stall(http, endpoint, data, model, language):
        await asyncio.Event().wait()  # an upload that never answers
        return 200, "late"

    monkeypatch.setattr(oc, "_post_transcription", stall)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3:
        assert await session.feed(chunk)
    await session.finish()
    events = await await_until(collector, what="the session's events")
    await session.close()
    assert events == [
        {"type": "error", "message": oc._DRAIN_TIMEOUT_MESSAGE, "code": oc.CODE_FAILED}
    ]


@pytest.mark.asyncio
async def test_a_session_refused_after_the_socket_opened_releases_it(fake):
    server = await fake(error_on_update=True)
    session = oc.StreamingSession(_stt())
    assert await session.start() == "The speech server reported an error."
    assert (session._http, session._ws, session._reader) == (None, None, None)
    await async_wait_until(lambda: server.sockets_closed == 1)


# ── where the audio may go, what a server may make the gateway hold ──


@pytest.mark.asyncio
async def test_no_path_follows_a_redirect_to_another_host(fake, tmp_path):
    elsewhere = await fake()
    other = oc.resolve_endpoint()
    await fake(redirect_to=other.base_url)
    session = oc.StreamingSession(_stt())
    assert await session.start() == "Could not connect to the speech server."
    await session.close()
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF" + bytes(64))
    assert await oc.transcribe_file(str(clip), _stt()) is None
    # The host the redirects named never saw the key, the socket or an upload.
    assert elsewhere.auth == [] and elsewhere.uploads == []


@pytest.mark.asyncio
async def test_an_oversized_transcription_reply_is_not_held(fake, monkeypatch, tmp_path):
    monkeypatch.setattr(oc, "_MAX_FILE_BODY_BYTES", 4096)
    await fake(reply_bytes=8192)
    clip = tmp_path / "clip.wav"
    clip.write_bytes(b"RIFF" + bytes(64))
    assert await oc.transcribe_file(str(clip), _stt()) is None


@pytest.mark.asyncio
async def test_an_oversized_turn_reply_counts_as_a_lost_turn(fake, monkeypatch):
    monkeypatch.setattr(oc, "_MAX_TURN_BODY_BYTES", 4096)
    await fake(no_realtime=True, reply_bytes=8192)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3:
        assert await session.feed(chunk)
    await session.finish()
    events = await await_until(collector, what="the session's events")
    await session.close()
    assert events == [{"type": "error", "message": oc._LOST_TURNS_MESSAGE, "code": oc.CODE_FAILED}]


@pytest.mark.asyncio
async def test_a_catch_all_page_on_the_realtime_route_falls_back_to_uploads(fake):
    server = await fake(realtime_page=True)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    for chunk in [QUIET] + [SPEECH] * 3 + [QUIET] * 3:
        assert await session.feed(chunk)
    await session.finish()
    events = await await_until(collector, what="the session's events")
    await session.close()
    assert events == [{"type": "final", "text": "spoken words 1"}]
    assert len(server.uploads) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 503])
async def test_a_failing_server_is_reported_before_recording_starts(fake, status):
    await fake(no_realtime=True, models_status=status)
    session = oc.StreamingSession(_stt())
    assert await session.start() == "The speech server is not answering requests."
    assert session.failure_code == oc.CODE_FAILED
    await session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 405, 501])
async def test_a_server_without_a_model_list_still_starts(fake, status):
    await fake(no_realtime=True, models_status=status)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    await session.close()


def test_a_server_error_code_cannot_write_its_own_log_line(caplog):
    session = oc.StreamingSession(_stt())
    with caplog.at_level(logging.WARNING, logger=oc.__name__):
        session._on_event({"type": "error", "error": {"code": "x\nFORGED gateway line"}})
        session2 = oc.StreamingSession(_stt())
        session2._on_event({"type": "error", "error": {"code": "rate_limit_exceeded"}})
    text = caplog.text
    assert "FORGED" not in text
    assert "(unrecognised code)" in text and "(rate_limit_exceeded)" in text


# ── turn boundaries inside one batch ──


def test_audio_after_an_endpoint_opens_the_next_turn():
    turn = oc._Turn(silence_ms=300)
    _verdicts(turn, [QUIET] + [SPEECH] * 3 + [QUIET] * 2)
    # The endpoint falls at the end of this batch's quiet half; the word after it is
    # not this turn's.
    cut = turn.feed(QUIET + SPEECH)
    assert cut.verdict == "commit"
    assert cut.keep == len(QUIET)
    assert cut.carry == SPEECH


def test_a_word_starting_at_the_idle_cut_is_not_split_from_its_onset():
    from kiro_crew.stt.vad import MIN_SPEECH_FRAMES

    frame = 640  # bytes in one 20 ms frame
    onset = SPEECH[: (MIN_SPEECH_FRAMES - 1) * frame]
    turn = oc._Turn(silence_ms=300)
    assert set(_verdicts(turn, [QUIET] * (oc.IDLE_DISCARD_MS // 100 - 1))) == {""}
    # The cut falls on the word's first frames: the turn is held, not cut.
    assert turn.feed(QUIET[: 2 * frame] + onset).verdict == ""
    # The word goes on, latches the endpointer, and the turn ends at its pause.
    seen = _verdicts(turn, [SPEECH] * 2 + [QUIET] * 3)
    assert seen[-1] == "commit" and "discard" not in seen


def test_a_second_word_at_the_idle_cut_stays_with_its_onset():
    """The first word set the floor at speech level; the second starts at the cut."""
    from kiro_crew.stt.vad import MIN_SPEECH_FRAMES

    frame = 640
    onset = SPEECH[: (MIN_SPEECH_FRAMES - 1) * frame]
    turn = oc._Turn(silence_ms=300)
    seen = _verdicts(turn, [SPEECH] * 2 + [QUIET] * (oc.IDLE_DISCARD_MS // 100 - 3))
    seen += _verdicts(turn, [QUIET[: 2 * frame] + onset] + [SPEECH] * 2 + [QUIET] * 3)
    assert seen.count("commit") == 1 and seen[-1] == "commit"
    assert "discard" not in seen


def test_a_lone_click_at_the_idle_cut_is_still_discarded():
    click = SPEECH[: 2 * 640]
    turn = oc._Turn(silence_ms=300)
    seen = _verdicts(turn, [QUIET] * (oc.IDLE_DISCARD_MS // 100 - 1) + [QUIET[:640] + click])
    seen += _verdicts(turn, [QUIET] * 3)
    assert "commit" not in seen and "discard" in seen


def test_an_unlatched_onset_after_the_grace_opens_the_next_turn():
    from kiro_crew.stt.vad import MIN_SPEECH_FRAMES

    frame = 640
    turn = oc._Turn(silence_ms=300)
    quiet_ms = oc.IDLE_DISCARD_MS + oc._ONSET_GRACE_MS
    _verdicts(turn, [QUIET] * (quiet_ms // 100 - 1))
    onset = SPEECH[: (MIN_SPEECH_FRAMES - 1) * frame]
    cut = turn.feed(QUIET[: 2 * frame] + onset)
    assert cut.verdict == "discard"
    assert cut.carry == onset


@pytest.mark.asyncio
async def test_a_compressed_reply_is_never_expanded(monkeypatch, tmp_path):
    """A gzip reply is read as the bytes sent, so inflating it can pass no bound."""
    import gzip

    bomb = gzip.compress(b'{"text": "' + b"x" * (1 << 20) + b'"}')

    async def reply(request: web.Request) -> web.Response:
        await request.read()
        return web.Response(body=bomb, headers={"Content-Encoding": "gzip"})

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", reply)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        endpoint = oc.Endpoint(f"http://127.0.0.1:{server.port}/v1", "sk-test", False)
        monkeypatch.setattr(oc, "resolve_endpoint", lambda: endpoint)
        clip = tmp_path / "clip.wav"
        clip.write_bytes(b"RIFF" + bytes(64))
        # Decompressed it would parse as a transcript; read as sent it parses as nothing.
        assert await oc.transcribe_file(str(clip), _stt()) is None
    finally:
        await server.close()


def test_a_structured_error_code_is_still_reported_as_a_server_error():
    session = oc.StreamingSession(_stt())
    session._on_event({"type": "error", "error": {"code": {"nested": ["x"]}}})
    assert session.failure_code == oc.CODE_FAILED
    assert _drained(session)[-1]["message"] == "The speech server reported an error."


@pytest.mark.asyncio
@pytest.mark.parametrize("no_realtime", [False, True], ids=["realtime", "turn-by-turn"])
async def test_the_next_word_never_rides_in_the_previous_turn(fake, no_realtime, monkeypatch):
    server = await fake(no_realtime=no_realtime)
    sent: list[bytes] = []
    real = oc._post_transcription

    async def spy(http, endpoint, data, model, language, **kw):
        sent.append(data)
        return await real(http, endpoint, data, model, language, **kw)

    monkeypatch.setattr(oc, "_post_transcription", spy)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    collector = asyncio.create_task(_collect(session))
    turns = [QUIET] + [SPEECH] * 3 + [QUIET] * 2 + [QUIET + SPEECH] + [SPEECH] * 2 + [QUIET] * 3
    for chunk in turns:
        assert await session.feed(chunk)
    await session.finish()
    await await_until(collector, what="the session's events")
    await session.close()
    if not no_realtime:
        # 24 kHz PCM16: 700 ms up to the endpoint, then the word after it and its pause.
        assert [abs(n // 2 - ms * 24) <= 4 for n, ms in zip(server.committed, (700, 600))] == [
            True,
            True,
        ]
    else:
        import io
        import wave

        with wave.open(io.BytesIO(sent[0])) as w:
            assert w.getnframes() == 1600 * 7
        with wave.open(io.BytesIO(sent[1])) as w:
            assert w.getnframes() == 1600 * 6


def test_clicks_spread_over_a_quiet_turn_are_not_speech():
    from kiro_crew.stt.vad import MIN_SPEECH_FRAMES

    click = SPEECH[:640]  # one frame
    chunks = []
    for _ in range(MIN_SPEECH_FRAMES + 2):
        chunks += [QUIET[: len(QUIET) - len(click)] + click, QUIET]
    turn = oc._Turn(silence_ms=300)
    seen = _verdicts(turn, chunks + [QUIET] * 60)
    assert "commit" not in seen
    assert not turn.heard()


# ── Stop with a full upload queue ──


async def _fill_the_upload_queue(session, chunked) -> None:
    """One turn held by the stalled worker, then eight more filling the queue."""
    turn = [QUIET] + [SPEECH] * 3 + [QUIET] * 3
    for chunk in turn:
        assert await session.feed(chunk)
    await async_wait_until(lambda: chunked._jobs.empty())
    for _ in range(oc._CHUNK_QUEUE_MAX):
        for chunk in turn:
            assert await session.feed(chunk)
    assert chunked._jobs.full()


@pytest.mark.asyncio
async def test_stop_with_a_full_queue_keeps_every_accepted_turn(fake, monkeypatch):
    await fake(no_realtime=True)
    gate = asyncio.Event()
    uploaded: list[int] = []

    async def slow(http, endpoint, data, model, language, **kw):
        await gate.wait()
        uploaded.append(len(data))
        return 200, f"turn {len(uploaded)}"

    monkeypatch.setattr(oc, "_post_transcription", slow)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    chunked = session._chunked
    assert chunked is not None
    collector = asyncio.create_task(_collect(session))
    await _fill_the_upload_queue(session, chunked)
    for chunk in [QUIET] + [SPEECH] * 3:
        assert await session.feed(chunk)
    finishing = asyncio.create_task(session.finish())
    gate.set()
    await await_until(finishing, what="the drain")
    events = await await_until(collector, what="the session's events")
    await session.close()
    assert [e["type"] for e in events] == ["final"] * (oc._CHUNK_QUEUE_MAX + 2)
    assert chunked.failure_code is None


@pytest.mark.asyncio
async def test_stop_with_a_full_queue_still_ends_by_the_deadline(fake, monkeypatch):
    await fake(no_realtime=True)
    monkeypatch.setattr(oc, "_CHUNK_FINAL_SECS", 0)

    async def stall(http, endpoint, data, model, language, **kw):
        await asyncio.Event().wait()
        return 200, "late"

    monkeypatch.setattr(oc, "_post_transcription", stall)
    session = oc.StreamingSession(_stt())
    assert await session.start() is None
    chunked = session._chunked
    assert chunked is not None
    await _fill_the_upload_queue(session, chunked)
    for chunk in [QUIET] + [SPEECH] * 3:
        assert await session.feed(chunk)
    await await_until(asyncio.create_task(session.finish()), what="the drain")
    assert chunked.failure_code == oc.CODE_FAILED
    await session.close()


def test_a_key_refused_on_the_open_socket_is_reported_as_the_key():
    """OpenAI upgrades the socket for a wrong key and refuses it in an error event."""
    session = oc.StreamingSession(_stt())
    session._on_event({"type": "error", "error": {"code": "invalid_api_key"}})
    assert session.failure_code == oc.CODE_AUTH
    assert _drained(session)[-1]["message"] == "The speech server refused the API key."
