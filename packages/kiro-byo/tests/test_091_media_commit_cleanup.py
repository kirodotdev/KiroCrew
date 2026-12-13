"""Fix6 synthetic interrupted filesystem commits; no network, no live workspace."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_byo.sandbox import SandboxError, WorkspaceSandboxBackend
from kiro_byo.specialized_video import VideoJobError, video_task, _path, _read
from kiro_byo.runtime.workspace_artifacts import WorkspaceArtifactError, save_generated_artifact
from test_080_cmr_image_video_handoff import _config, _Reply


def test_artifact_sink_does_not_leave_file_if_final_sandbox_read_check_fails(tmp_path, monkeypatch):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    original = sandbox.resolve_read_path
    def fake(value):
        if Path(value).name.startswith("image-"):
            raise SandboxError("synthetic final read check refused")
        return original(value)
    monkeypatch.setattr(sandbox, "resolve_read_path", fake)
    with pytest.raises(WorkspaceArtifactError, match="safely save"):
        save_generated_artifact(sandbox, "image", "png", b"PNG stub", max_bytes=100)
    assert list((tmp_path / "byo-media").iterdir()) == []


def test_video_saved_bytes_are_removed_if_job_commit_fails(tmp_path, monkeypatch):
    import kiro_byo.specialized_video as module
    config = _config()
    sandbox = WorkspaceSandboxBackend(tmp_path)
    home = tmp_path / "journal"
    calls = []
    def server(request, timeout):
        calls.append(request.get_method())
        if request.get_method() == "POST":
            return _Reply({"id": "remote-123", "error": None})
        return _Reply({"id": "remote-123", "status": "completed", "error": None,
                       "outputs": [{"url": "https://cdn.example/media.mp4?sig=PRIVATE"}]})
    job = video_task(config, sandbox, "submit", prompt="cat running", model="vid",
                     home=home, request_key="test", opener=server)
    video_task(config, sandbox, "status", job_id=job["local_id"], opener=server, home=home)
    original = module._write
    def break_commit(path, row, *, create=False):
        if row.get("path"):
            raise OSError("synthetic durable journal failure")
        return original(path, row, create=create)
    monkeypatch.setattr(module, "_write", break_commit)
    mp4 = b"\x00\x00\x00\x0cftypisom"
    with pytest.raises((VideoJobError, OSError)):
        video_task(config, sandbox, "download", job_id=job["local_id"],
                   home=home, opener=server, media_fetcher=lambda url: mp4)
    assert not list((tmp_path / "byo-media").glob("video-*.mp4"))
    assert not _read(_path(home, job["local_id"])).get("path")
    assert calls.count("POST") == 1
