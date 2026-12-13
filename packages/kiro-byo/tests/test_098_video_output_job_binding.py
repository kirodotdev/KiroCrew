"""Fix13: media byte identity does not by itself bind it to a video job.

No external API or user workspace access. All files live in tmp_path.
"""
import hashlib
import uuid

import pytest

from kiro_byo.sandbox import WorkspaceSandboxBackend
from kiro_byo.specialized_video import VideoJobError, _existing_video_output
from kiro_byo.runtime.workspace_artifacts import save_generated_artifact, WorkspaceArtifactError


MP4 = b"\x00\x00\x00\x0cftypisom"
A = "a" * 64
B = "b" * 64


def _save(sandbox, job_id):
    path, digest = save_generated_artifact(
        sandbox, "video", "mp4", MP4, max_bytes=100,
        job_id=job_id,
    )
    return {"local_id": job_id, "path": str(path), "bytes": len(MP4),
            "content_sha256": digest}


def test_generated_video_filename_binds_to_job_and_receipt(tmp_path):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    row = _save(sandbox, A)
    assert row["path"].split("/")[-1].startswith("video-" + A + "-")
    receipt = _existing_video_output(sandbox, row)
    assert receipt["integrity_check"] == "sha256_verified"
    assert receipt["sha256"] == row["content_sha256"]
    assert receipt["job_binding"] == "local_job_id"


def test_other_valid_video_cannot_be_attributed_to_a_different_job(tmp_path):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    first = _save(sandbox, A)
    second = _save(sandbox, B)
    forged = {**first, "path": second["path"], "bytes": second["bytes"],
              "content_sha256": second["content_sha256"]}
    with pytest.raises(VideoJobError, match="(job|identity|bound)"):
        _existing_video_output(sandbox, forged)
    assert _existing_video_output(sandbox, second)["job_binding"] == "local_job_id"


def test_legacy_random_name_is_readable_but_not_job_bound(tmp_path):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    media = tmp_path / "byo-media"
    media.mkdir()
    legacy = media / f"video-{uuid.uuid4().hex}.mp4"
    legacy.write_bytes(MP4)
    row = {"local_id": A, "path": str(legacy), "bytes": len(MP4),
           "content_sha256": hashlib.sha256(MP4).hexdigest()}
    result = _existing_video_output(sandbox, row)
    assert result["integrity_check"] == "sha256_verified"
    assert result["job_binding"] == "legacy_unbound"


def test_job_id_input_not_an_arbitrary_output_path(tmp_path):
    sandbox = WorkspaceSandboxBackend(tmp_path)
    for bad in ("../outside", "x" * 500, "A" * 64, "", "a" * 32):
        with pytest.raises(WorkspaceArtifactError):
            save_generated_artifact(sandbox, "video", "mp4", MP4,
                                    max_bytes=100, job_id=bad)
    assert not list(tmp_path.rglob("*.mp4"))


def test_video_tool_end_to_end_simulated_job_binding_and_forged_journal(tmp_path):
    """Two fake provider jobs, full submit/status/download, zero real requests."""
    import json
    from kiro_byo.specialized_video import video_task, _path, _read, _write
    from kiro_byo.specialist_tool_evidence import specialist_tool_observation
    from test_080_cmr_image_video_handoff import _config, _Reply

    sandbox = WorkspaceSandboxBackend(tmp_path)
    home = tmp_path / 'ledger'
    submitted = []
    def fake_provider(request, timeout):
        if request.get_method() == 'POST':
            submitted.append('POST')
            return _Reply({'id': f'remote-{len(submitted)}', 'error': None})
        return _Reply({'id': request.full_url.rstrip('/').split('/')[-1],
                       'status': 'completed', 'error': None,
                       'outputs': [{'url': 'https://cdn.example/file.mp4'}]})

    def one_job(key):
        job = video_task(_config(), sandbox, 'submit', prompt='synthetic', model='vid',
                         home=home, request_key=key, opener=fake_provider)
        video_task(_config(), sandbox, 'status', job_id=job['local_id'],
                   home=home, opener=fake_provider)
        output = video_task(_config(), sandbox, 'download', job_id=job['local_id'],
                            home=home, opener=fake_provider, media_fetcher=lambda _: MP4)
        return job, output

    first, a = one_job('one')
    second, b = one_job('two')
    assert a['job_binding'] == b['job_binding'] == 'local_job_id'
    assert a['sha256'] == b['sha256'] == hashlib.sha256(MP4).hexdigest()
    assert a['path'] != b['path']
    assert specialist_tool_observation('video_task', json.dumps(a),
            arguments={'action': 'download', 'job_id': first['local_id']})['state'] == 'output_reported_saved'
    assert len(submitted) == 2

    journal = _path(home, first['local_id'])
    row = _read(journal)
    row.update(path=b['path'], bytes=b['bytes'],
               content_sha256=hashlib.sha256(MP4).hexdigest())
    _write(journal, row)
    with pytest.raises(VideoJobError, match='bound to another'):
        video_task(_config(), sandbox, 'download', job_id=first['local_id'],
                   home=home, opener=lambda *args, **kw: pytest.fail('no remote call'))
    assert len(submitted) == 2
    assert (tmp_path / 'byo-media').exists()
