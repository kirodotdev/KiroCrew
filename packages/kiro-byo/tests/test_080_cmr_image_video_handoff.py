"""Offline source-to-specialist media handoff, no remote calls or authorization bypass."""
from __future__ import annotations

import base64
import hashlib
import json
import struct
import zlib
from dataclasses import replace
from pathlib import Path

import pytest

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.native_specs import VIDEO_TASK_SPEC
from kiro_byo.native_tools import NativeToolRuntime, NativePermissionEngine, PermissionDecision, ToolValidationError
from kiro_byo.sandbox import WorkspaceSandboxBackend
from kiro_byo.specialized_images import generate_image
from kiro_byo.specialized_media_reference import MediaReferenceError, read_generated_image
from kiro_byo.specialized_video import VideoJobError, _create_video_body, video_task, _read, _path


def _png(w=512, h=512, *, color=b"\xff\x00\x00"):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\x00" + color * w) * h)) + chunk(b"IEND", b""))


def _model(pid, mid, task, api, *, video_protocol=None):
    profile = [("api_mode", api)]
    if video_protocol:
        profile.append(("video_protocol", video_protocol))
    return ModelSpec(provider_id=pid, provider_name=pid, model_id=mid, name=mid,
                     task_types=(task,), input_modalities=(("text",) if task == "image_generation" else ("text", "image")),
                     output_modalities=("image" if task == "image_generation" else "video",),
                     agent_candidate=False, active_profile=tuple(profile))


def _config(*, protocol="cmr_videos_async"):
    image = _model("image-provider", "img", "image_generation", "image")
    video = _model("video-provider", "vid", "video_generation", "video", video_protocol=protocol)
    return KiroByoConfig(providers=(
        ProviderSpec(id="image-provider", name="Image", type="openai-compatible",
                     base_url="https://img.invalid/v1", api_key="secret-image", models=(image,)),
        ProviderSpec(id="video-provider", name="Video", type="openai-compatible",
                     base_url="https://cmr.invalid/v1", api_key="secret-video", models=(video,)),
    ))


class _Reply:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def read(self, length):
        return self.payload[:length]


def _save_generated(cfg, sandbox, png=None):
    png = png or _png()
    def fake(request, timeout):
        assert request.get_method() == "POST"
        assert "images/generations" in request.full_url
        return _Reply({"data": [{"b64_json": base64.b64encode(png).decode()}]})
    return generate_image(cfg, sandbox, "red cat", model="img", opener=fake)


def test_two_provider_handoff_uses_existing_cmr_contract_without_raw_path_leak(tmp_path):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    cfg = _config()
    saved = _save_generated(cfg, sandbox)
    seen = []
    def fake(request, timeout):
        assert request.get_method() == "POST" and request.full_url == "https://cmr.invalid/v1/videos"
        body = json.loads(request.data)
        seen.append(body)
        assert body["model"] == "vid"
        assert body["task_type"] == "image_to_video"
        assert body["contents"][0] == {"type": "text", "text": "cat walking"}
        image = body["contents"][1]
        assert image["type"] == "image" and image["role"] == "first_frame"
        assert base64.b64decode(image["url"].split(",", 1)[1]) == Path(saved["path"]).read_bytes()
        return _Reply({"id": "video_job1", "error": None})
    first = video_task(cfg, sandbox, "submit", prompt="cat walking", model="vid", home=tmp_path / "state",
                       reference_image_path=saved["path"], request_key="one", opener=fake)
    assert first["status"] == "queued" and first["reference_image_used"] is True
    assert len(seen) == 1
    second = video_task(cfg, sandbox, "submit", prompt="cat walking", model="vid", home=tmp_path / "state",
                        reference_image_path=saved["path"], request_key="one", opener=fake)
    assert second["duplicate_blocked"] is True and len(seen) == 1
    row = _read(_path(tmp_path / "state", first["local_id"]))
    assert row["reference_image_sha256"] == saved["sha256"]
    assert saved["sha256"] == hashlib.sha256(Path(saved["path"]).read_bytes()).hexdigest()
    assert saved["path"] not in json.dumps(row)
    assert "secret-image" not in json.dumps(row)
    assert "secret-video" not in json.dumps(row)


def test_reused_idempotency_key_with_modified_image_is_refused_before_post(tmp_path):
    cfg = _config()
    sandbox = WorkspaceSandboxBackend(tmp_path)
    saved = _save_generated(cfg, sandbox)
    def fake(request, timeout):
        return _Reply({"id": "job_1", "error": None})
    video_task(cfg, sandbox, "submit", prompt="motion", model="vid", request_key="same",
               reference_image_path=saved["path"], home=tmp_path / "state", opener=fake)
    Path(saved["path"]).write_bytes(_png(color=b"\x00\xff\x00"))
    with pytest.raises(VideoJobError, match="different inputs"):
        video_task(cfg, sandbox, "submit", prompt="motion", model="vid", request_key="same",
                   reference_image_path=saved["path"], home=tmp_path / "state",
                   opener=lambda *a, **kw: pytest.fail("unexpected paid POST"))


def test_other_video_protocol_refuses_reference_before_persist_or_post(tmp_path):
    cfg = _config(protocol="openai_videos_async_json")
    sandbox = WorkspaceSandboxBackend(tmp_path)
    saved = _save_generated(cfg, sandbox)
    with pytest.raises(VideoJobError, match="no CMR image-to-video"):
        video_task(cfg, sandbox, "submit", prompt="motion", model="vid",
                   reference_image_path=saved["path"], home=tmp_path / "state",
                   opener=lambda *a, **kw: pytest.fail("unexpected paid POST"))
    assert not (tmp_path / "state" / "data" / "video_jobs").exists()
    with pytest.raises(VideoJobError, match="require the CMR"):
        _create_video_body("openai_videos_async_json", "vid", "prompt", "1280x720", 4,
                           reference_image=(b"foo", "image/png"))


def test_reference_file_eligibility_and_bounded_dimensions(tmp_path):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    directory = tmp_path / "byo-media"
    directory.mkdir()
    good = directory / ("image-" + "a"*32 + ".png")
    good.write_bytes(_png())
    assert read_generated_image(sandbox, str(good))[1:] == ("image/png", hashlib.sha256(good.read_bytes()).hexdigest())
    bad = tmp_path / "not-generated.png"
    bad.write_bytes(_png())
    with pytest.raises(MediaReferenceError, match="BYO-generated"):
        read_generated_image(sandbox, str(bad))
    good.write_bytes(_png(w=299, h=400))
    with pytest.raises(MediaReferenceError, match="dimensions"):
        read_generated_image(sandbox, str(good))
    good.write_bytes(b"garbage")
    with pytest.raises(MediaReferenceError, match="PNG"):
        read_generated_image(sandbox, str(good))
    good.write_bytes(_png())
    outside = tmp_path.parent / "outside-reference.png"
    with pytest.raises(MediaReferenceError, match="workspace"):
        read_generated_image(sandbox, str(outside))
    redirected = directory / ("image-" + "b"*32 + ".png")
    redirected.symlink_to(good)
    with pytest.raises(MediaReferenceError, match="workspace image|redirected"):
        read_generated_image(sandbox, str(redirected))


def test_native_tool_contract_preflight_and_host_gate(tmp_path, monkeypatch):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    cfg = _config()
    saved = _save_generated(cfg, sandbox)
    monkeypatch.setattr("kiro_byo.native_specs._video_tool_available", lambda _config: True)
    native = NativeToolRuntime(tmp_path)
    inv = native.validate("video_task", {"action": "submit", "prompt": "move", "reference_image_path": saved["path"]})
    assert inv.arguments["reference_image_path"] == saved["path"]
    assert "reference_image_path" in VIDEO_TASK_SPEC.input_schema["properties"]
    assert NativePermissionEngine(native.policy).evaluate(inv) is PermissionDecision.HOST_GATE
    scope = native.preflight(inv)
    assert any("image-" in s for s in scope)
    with pytest.raises(ToolValidationError, match="extra arguments"):
        native.validate("video_task", {"action": "status", "job_id": "a" * 64,
                                       "reference_image_path": saved["path"]})


def test_text_only_cmr_body_has_no_image_payload():
    body, mime = _create_video_body("cmr_videos_async", "video", "hello", "1280x720", 4)
    payload = json.loads(body)
    assert mime == "application/json"
    assert "task_type" not in payload  # Previous text-only CMR encoding stays unchanged.
    assert payload["contents"] == [{"type": "text", "text": "hello"}]


def test_image_reference_automatically_filters_video_pool_by_wire_and_input_modality(tmp_path):
    cfg = _config()
    unsupported = _model("video-provider", "other", "video_generation", "video",
                         video_protocol="openai_videos_async_json")
    text_only = replace(_model("video-provider", "no-image", "video_generation", "video",
                               video_protocol="cmr_videos_async"), input_modalities=("text",))
    config = replace(cfg, providers=(cfg.providers[0], replace(cfg.providers[1], models=(unsupported, text_only, cfg.providers[1].models[0]))))
    from kiro_byo.specialist_router import choose_task_specialist
    p, m, route = choose_task_specialist(config, "video_generation",
                                          required_protocol="cmr_videos_async", required_input_modality="image")
    assert (p.id, m.model_id) == ("video-provider", "vid")
    assert route["execution_protocol"] == "cmr_videos_async"
    with pytest.raises(ValueError, match="not eligible"):
        choose_task_specialist(config, "video_generation", model="no-image",
                               required_protocol="cmr_videos_async", required_input_modality="image")


def test_text_only_idempotency_identity_is_backward_compatible(tmp_path):
    cfg = _config()
    sandbox = WorkspaceSandboxBackend(tmp_path)
    def fake(request, timeout):
        return _Reply({"id": "job_2", "error": None})
    first = video_task(cfg, sandbox, "submit", prompt="hello", model="vid",
                       home=tmp_path / "state", opener=fake)
    params = ["video_generation", "vid", cfg.mode_pack, cfg.mode_type, "1280x720", 4, "hello"]
    expected = hashlib.sha256(json.dumps(["video_generation", hashlib.sha256(
        str(sandbox.root).encode("utf-8")).hexdigest(), "payload", *params], ensure_ascii=False).encode()).hexdigest()
    assert first["local_id"] == expected
    again = video_task(cfg, sandbox, "submit", prompt="hello", model="vid",
                       home=tmp_path / "state", opener=lambda *a, **kw: pytest.fail("replayed paid POST"))
    assert again["duplicate_blocked"] is True


def test_tool_cancel_contract_matches_existing_cmr_executor(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_byo.native_specs._video_tool_available", lambda _config: True)
    native = NativeToolRuntime(tmp_path)
    invocation = native.validate("video_task", {"action": "cancel", "job_id": "a" * 64})
    assert invocation.arguments["action"] == "cancel"
    with pytest.raises(ToolValidationError, match="extra arguments"):
        native.validate("video_task", {"action": "cancel", "job_id": "a" * 64, "prompt": "not valid"})


def test_generated_jpeg_and_webp_headers_are_inspected_without_extra_dependencies(tmp_path):
    from kiro_byo.specialized_media_reference import _dimensions
    # Synthetic headers only: verifies bounded dimension parsing, not decoder quality.
    jpeg = (b"\xff\xd8" + b"\xff\xe0\x00\x04zz" +
            b"\xff\xc0\x00\x11\x08\x02\x00\x02\x80\x03\x01\x11\x00\x02\x11\x00\x03\x11\x00")
    assert _dimensions(jpeg, "jpg") == (640, 512)
    webp = (b"RIFF" + (22).to_bytes(4, "little") + b"WEBP" +
            b"VP8X" + (10).to_bytes(4, "little") + b"\x00" * 4 +
            (639).to_bytes(3, "little") + (511).to_bytes(3, "little"))
    assert _dimensions(webp, "webp") == (640, 512)
    with pytest.raises(MediaReferenceError, match="JPEG dimensions"):
        _dimensions(b"\xff\xd8\xff\xda", "jpg")
    with pytest.raises(MediaReferenceError, match="WebP"):
        _dimensions(b"RIFF" + b"\x00" * 4 + b"WEBP" + b"VP8X", "webp")


def test_pinned_image_handoff_refuses_changed_bytes_before_first_paid_submit(tmp_path):
    cfg = _config()
    sandbox = WorkspaceSandboxBackend(tmp_path)
    saved = _save_generated(cfg, sandbox)
    Path(saved['path']).write_bytes(_png(color=b'\x00\xff\x00'))
    with pytest.raises(VideoJobError, match='SHA-256 mismatch'):
        video_task(cfg, sandbox, 'submit', prompt='motion', model='vid',
                   reference_image_path=saved['path'], expected_sha256=saved['sha256'],
                   home=tmp_path / 'state', opener=lambda *a, **kw: pytest.fail('unexpected paid POST'))
    assert not (tmp_path / 'state' / 'data' / 'video_jobs').exists()


def test_pinned_and_legacy_handoff_share_same_durable_id(tmp_path):
    cfg = _config()
    sandbox = WorkspaceSandboxBackend(tmp_path)
    saved = _save_generated(cfg, sandbox)
    args = dict(prompt='motion', model='vid', reference_image_path=saved['path'], home=tmp_path / 'state')
    result = video_task(cfg, sandbox, 'submit', **args, expected_sha256=saved['sha256'],
                        opener=lambda *a, **kw: _Reply({'id': 'job_1', 'error': None}))
    assert result['reference_image_sha256'] == saved['sha256']
    duplicate = video_task(cfg, sandbox, 'submit', **args,
                           opener=lambda *a, **kw: pytest.fail('replayed paid POST'))
    assert duplicate['local_id'] == result['local_id'] and duplicate['duplicate_blocked']
    assert duplicate['reference_image_sha256'] == saved['sha256']


def test_native_video_pin_is_optional_and_action_scoped(tmp_path, monkeypatch):
    monkeypatch.setattr('kiro_byo.native_specs._video_tool_available', lambda _config: True)
    native = NativeToolRuntime(tmp_path)
    args = {'action': 'submit', 'prompt': 'move', 'reference_image_path': 'byo-media/image-' + 'a'*32 + '.png'}
    inv = native.validate('video_task', {**args, 'expected_sha256': 'a'*64})
    assert inv.arguments['expected_sha256'] == 'a'*64
    assert NativePermissionEngine(native.policy).evaluate(inv) is PermissionDecision.HOST_GATE
    for value in ('A'*64, 'x', 1, None):
        with pytest.raises(ToolValidationError):
            native.validate('video_task', {**args, 'expected_sha256': value})
    with pytest.raises(ToolValidationError):
        native.validate('video_task', {'action': 'submit', 'prompt': 'move', 'expected_sha256': 'a'*64})
    with pytest.raises(ToolValidationError):
        native.validate('video_task', {'action': 'status', 'job_id': 'a'*64, 'expected_sha256': 'a'*64})


@pytest.mark.parametrize('action,extra', [('submit', {'prompt': 'move'}), ('status', {'job_id': 'a'*64})])
def test_direct_video_pin_without_reference_is_rejected(tmp_path, action, extra):
    with pytest.raises(VideoJobError, match='reference image'):
        video_task(_config(), WorkspaceSandboxBackend(tmp_path), action, **extra,
                   expected_sha256='a'*64, home=tmp_path / 'state',
                   opener=lambda *a, **kw: pytest.fail('unexpected provider call'))
    assert not (tmp_path / 'state' / 'data' / 'video_jobs').exists()
