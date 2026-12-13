"""Offline generated media files + pinning; no Provider APIs or Crew permissions bypassed."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.native_specs import TRANSCRIBE_AUDIO_SPEC
from kiro_byo.native_tools import NativeToolRuntime, NativePermissionEngine, PermissionDecision, ToolValidationError
from kiro_byo.sandbox import WorkspaceSandboxBackend
from kiro_byo.specialized_audio import TranscriptionError, transcribe_audio
from kiro_byo.specialized_speech import synthesize_speech
from kiro_byo.runtime.workspace_artifacts import WorkspaceArtifactError, save_generated_artifact


class Reply:
    def __init__(self, data: bytes):
        self.data = data
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self, length):
        result, self.data = self.data[:length], self.data[length:]
        return result


def providers():
    tts = ModelSpec(provider_id="p-tts", provider_name="TTS", model_id="voice-model", name="voice-model",
                    task_types=("speech_synthesis",), input_modalities=("text",), output_modalities=("audio",),
                    agent_candidate=False, active_profile=(("api_mode", "audio"),))
    asr = ModelSpec(provider_id="p-asr", provider_name="ASR", model_id="stt-model", name="stt-model",
                    task_types=("transcription",), input_modalities=("audio",), output_modalities=("text",),
                    agent_candidate=False, active_profile=(("api_mode", "audio"),))
    return KiroByoConfig(providers=(
        ProviderSpec(id="p-tts", name="TTS", type="openai-compatible", base_url="https://tts.invalid/v1", api_key="tts-token", models=(tts,)),
        ProviderSpec(id="p-asr", name="ASR", type="openai-compatible", base_url="https://asr.invalid/v1", api_key="asr-token", models=(asr,)),
    ))


def wav():
    # Minimal header recognized by the existing TTS output validation. No playback.
    return b"RIFF" + b"\x24\x00\x00\x00" + b"WAVEfmt " + b"\x10\x00\x00\x00" + b"\x01\x00\x01\x00" + b"\x40\x1f\x00\x00" + b"\x80\x3e\x00\x00" + b"\x02\x00\x10\x00" + b"data" + b"\x00\x00\x00\x00"


def test_shared_sink_separates_output_kinds_and_returns_content_digest(tmp_path):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    for kind, ext, content in (("image", "png", b"image-stub"),
                               ("speech", "wav", b"wav-stub"),
                               ("video", "mp4", b"video-stub")):
        path, digest = save_generated_artifact(sandbox, kind, ext, content, max_bytes=100)
        assert path.parent == tmp_path / "byo-media"
        assert path.name.startswith(kind + "-") and path.suffix == "." + ext
        assert path.read_bytes() == content
        assert digest == hashlib.sha256(content).hexdigest()
        another, _ = save_generated_artifact(sandbox, kind, ext, content, max_bytes=100)
        assert another != path and another.read_bytes() == content


@pytest.mark.parametrize("kind,ext", [("music", "mp3"), ("image", "exe"), ("video", "webm")])
def test_shared_sink_does_not_grant_new_protocols(tmp_path, kind, ext):
    with pytest.raises(WorkspaceArtifactError, match="unsupported"):
        save_generated_artifact(WorkspaceSandboxBackend(tmp_path), kind, ext, b"demo", max_bytes=10)
    assert not (tmp_path / "byo-media").exists()


def test_shared_sink_rejects_oversized_data_and_read_only(tmp_path):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    with pytest.raises(WorkspaceArtifactError, match="size limit"):
        save_generated_artifact(sandbox, "speech", "mp3", b"012345", max_bytes=5)
    with pytest.raises(WorkspaceArtifactError, match="size limit"):
        save_generated_artifact(sandbox, "speech", "mp3", b"", max_bytes=10)
    ro = WorkspaceSandboxBackend(tmp_path, read_only=True)
    with pytest.raises(WorkspaceArtifactError, match="writable|safely save"):
        save_generated_artifact(ro, "speech", "mp3", b"1234", max_bytes=10)


def test_shared_sink_rejects_redirected_media_directory(tmp_path):
    (tmp_path / "other").mkdir()
    (tmp_path / "byo-media").symlink_to(tmp_path / "other", target_is_directory=True)
    with pytest.raises(WorkspaceArtifactError, match="redirected"):
        save_generated_artifact(WorkspaceSandboxBackend(tmp_path), "speech", "wav", b"safe", max_bytes=10)
    assert list((tmp_path / "other").iterdir()) == []


def test_cross_provider_tts_to_asr_with_sha_pin_and_original_tool_gate(tmp_path, monkeypatch):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    config = providers()
    data = wav()
    calls = []

    def tts_call(request, timeout):
        calls.append(request.full_url)
        assert request.full_url == "https://tts.invalid/v1/audio/speech"
        assert json.loads(request.data)["model"] == "voice-model"
        return Reply(data)

    out = synthesize_speech(config, sandbox, "Hello", model="voice-model", voice="demo", format="wav", opener=tts_call)
    assert out["bytes"] == len(data)
    assert out["sha256"] == hashlib.sha256(data).hexdigest()
    assert Path(out["path"]).read_bytes() == data
    assert "tts-token" not in json.dumps(out)

    monkeypatch.setattr("kiro_byo.native_specs._audio_tool_available", lambda _config: True)
    tool = NativeToolRuntime(tmp_path)
    invocation = tool.validate("transcribe_audio", {"file_path": out["path"], "model": "stt-model", "expected_sha256": out["sha256"]})
    assert "expected_sha256" in TRANSCRIBE_AUDIO_SPEC.input_schema["properties"]
    assert NativePermissionEngine(tool.policy).evaluate(invocation) is PermissionDecision.HOST_GATE
    assert invocation.arguments["expected_sha256"] == out["sha256"]

    def asr_call(request, timeout):
        calls.append(request.full_url)
        assert request.full_url == "https://asr.invalid/v1/audio/transcriptions"
        assert b"stt-model" in request.data and data in request.data
        assert b"tts-token" not in request.data
        return Reply(b'{"text":"hello"}')

    transcript = transcribe_audio(config, sandbox, out["path"], model="stt-model",
                                  expected_sha256=out["sha256"], opener=asr_call)
    assert transcript["text"] == "hello" and transcript["integrity_check"] == "sha256_verified"
    assert transcript["audio_sha256"] == out["sha256"]
    assert calls == ["https://tts.invalid/v1/audio/speech", "https://asr.invalid/v1/audio/transcriptions"]

    # Same filename, different content: reject before any potentially paid POST.
    Path(out["path"]).write_bytes(data + b"tampered")
    with pytest.raises(TranscriptionError, match="SHA-256 mismatch"):
        transcribe_audio(config, sandbox, out["path"], model="stt-model",
                         expected_sha256=out["sha256"], opener=lambda *a, **kw: pytest.fail("unexpected API call"))
    assert len(calls) == 2


def test_transcription_without_sha_pin_retains_prior_behavior(tmp_path):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    path = tmp_path / "manual.wav"
    path.write_bytes(wav())
    result = transcribe_audio(providers(), sandbox, str(path), model="stt-model",
                              opener=lambda *a, **kw: Reply(b'{"text":"accepted"}'))
    assert result["text"] == "accepted" and result["integrity_check"] == "read_unpinned"
    assert result["audio_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("wrong", ["Z"*64, "A"*64, "1"*63, "x", 123])
def test_invalid_sha_pin_rejected_in_tool_validation(tmp_path, wrong, monkeypatch):
    monkeypatch.setattr("kiro_byo.native_specs._audio_tool_available", lambda _config: True)
    tool = NativeToolRuntime(tmp_path)
    with pytest.raises(ToolValidationError):
        tool.validate("transcribe_audio", {"file_path": "voice.wav", "expected_sha256": wrong})


def test_billable_image_tts_and_video_fail_before_api_on_redirected_output(tmp_path):
    from kiro_byo.specialized_images import ImageGenerationError, generate_image
    from kiro_byo.specialized_speech import SpeechSynthesisError
    from kiro_byo.specialized_video import VideoJobError, video_task

    redirected = tmp_path / "elsewhere"
    redirected.mkdir()
    (tmp_path / "byo-media").symlink_to(redirected, target_is_directory=True)
    sandbox = WorkspaceSandboxBackend(tmp_path)
    image = ModelSpec(provider_id="p-img", provider_name="IMG", model_id="img-model", name="img-model",
                      task_types=("image_generation",), input_modalities=("text",), output_modalities=("image",),
                      agent_candidate=False, active_profile=(("api_mode", "image"),))
    video = ModelSpec(provider_id="p-video", provider_name="VID", model_id="vid-model", name="vid-model",
                      task_types=("video_generation",), input_modalities=("text",), output_modalities=("video",),
                      agent_candidate=False, active_profile=(("video_protocol", "cmr_videos_async"),))
    original = providers()
    cfg = KiroByoConfig(providers=(*original.providers,
        ProviderSpec(id="p-img", name="IMG", type="openai-compatible", base_url="https://img.invalid/v1", api_key="secret", models=(image,)),
        ProviderSpec(id="p-video", name="VID", type="openai-compatible", base_url="https://vid.invalid/v1", api_key="secret", models=(video,)),
    ))
    def forbidden(*args, **kwargs):
        pytest.fail("billable provider call after output preflight failure")
    with pytest.raises(ImageGenerationError, match="redirected"):
        generate_image(cfg, sandbox, "cat", model="img-model", opener=forbidden)
    with pytest.raises(SpeechSynthesisError, match="invalid TTS workspace"):
        synthesize_speech(cfg, sandbox, "hello", model="voice-model", voice="demo", opener=forbidden)
    with pytest.raises(VideoJobError, match="workspace or policy unavailable"):
        video_task(cfg, sandbox, "submit", prompt="hello", model="vid-model",
                   opener=forbidden, home=tmp_path / "ledger")
    assert not (tmp_path / "ledger").exists()
    assert list(redirected.iterdir()) == []
