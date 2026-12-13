"""Fix9: independent local media-byte and retrieval result integrity gates.

Synthetic only: does not call paid APIs, touch user data, or certify quality.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from kiro_byo.sandbox import WorkspaceSandboxBackend
from kiro_byo.specialist_tool_evidence import specialist_tool_observations
from kiro_byo.runtime.workspace_artifacts import WorkspaceArtifactError, save_generated_artifact


def test_saved_media_is_rehashed_after_disk_write_not_just_in_memory(tmp_path, monkeypatch):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    original = sandbox.resolve_read_path
    changed = False

    def corrupt_between_write_and_final_check(value):
        nonlocal changed
        path = original(value)
        if not changed and Path(value).name.startswith("image-"):
            # Equal length. A size-only check would miss this write corruption.
            path.write_bytes(b"otherbytes")
            changed = True
        return path

    monkeypatch.setattr(sandbox, "resolve_read_path", corrupt_between_write_and_final_check)
    with pytest.raises(WorkspaceArtifactError, match="(integrity|changed|corrupted)"):
        save_generated_artifact(sandbox, "image", "png", b"imagebytes", max_bytes=100)
    assert changed
    assert list((tmp_path / "byo-media").iterdir()) == []


def test_saved_media_disk_receipt_and_modified_existing_file(tmp_path):
    from kiro_byo.runtime.workspace_artifacts import verify_workspace_artifact
    sandbox = WorkspaceSandboxBackend(tmp_path)
    path, digest = save_generated_artifact(sandbox, "speech", "wav", b"test-audio", max_bytes=100)
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert verify_workspace_artifact(sandbox, path, size=10, sha256=digest, max_bytes=100) == path
    path.write_bytes(b"test-audib")
    with pytest.raises(WorkspaceArtifactError, match="(integrity|changed|corrupted)"):
        verify_workspace_artifact(sandbox, path, size=10, sha256=digest, max_bytes=100)


def test_bounded_verifier_rejects_invalid_claims_without_reading(tmp_path):
    from kiro_byo.runtime.workspace_artifacts import verify_workspace_artifact
    sandbox = WorkspaceSandboxBackend(tmp_path)
    path = tmp_path / "safe.wav"
    path.write_bytes(b"test")
    for size, digest in ((True, "a" * 64), (0, "a" * 64), (4, "x" * 64), (4, 7)):
        with pytest.raises(WorkspaceArtifactError):
            verify_workspace_artifact(sandbox, path, size=size, sha256=digest, max_bytes=100)


def test_retrieval_trace_rejects_truncated_result_when_input_contract_available():
    arguments = {"mode": "embedding", "documents": ["alpha", "beta", "gamma"], "top_n": 2}
    truncated = json.dumps({"method": "embedding", "results": [
        {"index": 0, "score": 0.7, "text": "alpha"}
    ]})
    assert specialist_tool_observations("semantic_search", truncated, arguments=arguments) == [
        {"task": "embedding", "tool": "semantic_search", "state": "unconfirmed"}
    ]


def test_retrieval_trace_rejects_wrong_text_or_out_of_scope_index():
    arguments = {"mode": "embedding", "documents": ["alpha", "beta"], "top_n": 2}
    for results in (
        [{"index": 0, "score": 0.7, "text": "forged"}, {"index": 1, "score": 0.6, "text": "beta"}],
        [{"index": 0, "score": 0.7, "text": "alpha"}, {"index": 9, "score": 0.6, "text": "beta"}],
    ):
        assert specialist_tool_observations("semantic_search", json.dumps({"method": "embedding", "results": results}),
                                            arguments=arguments)[0]["state"] == "unconfirmed"


def test_retrieval_trace_accepts_exact_local_result_without_leaking_contents():
    arguments = {"mode": "hybrid", "documents": ["private-one", "private-two"], "top_n": 2}
    result = json.dumps({"method": "embedding+rerank", "results": [
        {"index": 1, "score": 0.8, "text": "private-two"},
        {"index": 0, "score": 0.6, "text": "private-one"},
    ]})
    rows = specialist_tool_observations("semantic_search", result, arguments=arguments)
    assert {r["task"] for r in rows} == {"embedding", "rerank"}
    assert all(r["state"] == "scores_reported" for r in rows)
    assert "private-" not in json.dumps(rows)


def test_video_journal_cannot_relabel_arbitrary_workspace_file_as_generated_video(tmp_path):
    """A local unsigned journal is not authorization to return unrelated files."""
    from kiro_byo.specialized_video import _path, _read, _write, video_task, VideoJobError
    from test_080_cmr_image_video_handoff import _config, _Reply

    sandbox = WorkspaceSandboxBackend(tmp_path)
    home = tmp_path / "video-journal"
    def server(request, timeout):
        if request.get_method() == "POST":
            return _Reply({"id": "remote-123", "error": None})
        return _Reply({"id": "remote-123", "status": "completed", "error": None,
                       "outputs": [{"url": "https://cdn.example/video.mp4"}]})
    job = video_task(_config(), sandbox, "submit", prompt="test", model="vid",
                     home=home, request_key="verify", opener=server)
    video_task(_config(), sandbox, "status", job_id=job["local_id"], home=home, opener=server)
    other = tmp_path / "unrelated-private.mp4"
    other.write_bytes(b"\x00\x00\x00\x0cftypisom")
    path = _path(home, job["local_id"])
    row = _read(path)
    row.update(path=str(other), bytes=other.stat().st_size,
               content_sha256=hashlib.sha256(other.read_bytes()).hexdigest())
    _write(path, row)
    with pytest.raises(VideoJobError, match="(workspace video|generated video|video output)"):
        video_task(_config(), sandbox, "download", job_id=job["local_id"],
                   home=home, opener=lambda *a, **kw: pytest.fail("no remote request"))
    assert other.read_bytes() == b"\x00\x00\x00\x0cftypisom"


def test_invalid_retrieval_input_contract_cannot_certify_scores():
    result = json.dumps({"method": "embedding", "results": [{"index": 0, "score": 0.4, "text": "a"}]})
    for args in ({"mode": "embedding", "documents": []},
                 {"mode": "embedding", "documents": ["a"], "top_n": True},
                 {"mode": "embedding", "documents": ["a"], "top_n": 0},
                 {"mode": "embedding", "documents": "a"}):
        assert specialist_tool_observations("semantic_search", result, arguments=args)[0]["state"] == "unconfirmed"


def test_video_saved_result_validates_digest_and_preserves_legacy_weak_status(tmp_path):
    from kiro_byo.specialized_video import _existing_video_output, VideoJobError
    sandbox = WorkspaceSandboxBackend(tmp_path)
    media = tmp_path / "byo-media"
    media.mkdir()
    video = media / ("video-" + "a" * 32 + ".mp4")
    video.write_bytes(b"\x00\x00\x00\x0cftypisom")
    row = {"path": str(video), "bytes": video.stat().st_size,
           "content_sha256": hashlib.sha256(video.read_bytes()).hexdigest()}
    assert _existing_video_output(sandbox, row)["integrity_check"] == "sha256_verified"
    video.write_bytes(b"\x00\x00\x00\x0cftypxxxx")
    with pytest.raises(VideoJobError, match="changed"):
        _existing_video_output(sandbox, row)
    historical = {"path": str(video), "bytes": video.stat().st_size}
    assert _existing_video_output(sandbox, historical)["integrity_check"] == "legacy_size_only"
