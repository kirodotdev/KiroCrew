"""Offline memory and wire regressions; no paid calls."""
import io
import json
import tracemalloc
import urllib.request
from pathlib import Path

import pytest
from kiro_byo import specialized_transport as transport
from kiro_byo import specialized_retrieval as retrieval
from kiro_byo import specialized_audio as audio
from kiro_byo import specialized_video as video


class Reply(io.BytesIO):
    def __init__(self, data, length):
        super().__init__(data)
        self.headers = {'Content-Length': str(length)}
        self.read_calls = 0
    def read(self, *args):
        self.read_calls += 1
        return super().read(*args)


@pytest.mark.parametrize('reader', [transport.read_json_response, transport.read_binary_response])
def test_oversized_declared_response_not_read(reader):
    reply = Reply(b'{"ok": true}', 4097)
    with pytest.raises(RuntimeError, match='exceeds'):
        reader(urllib.request.Request('https://example.invalid'), timeout=1, max_bytes=4096,
               label='test', error_type=RuntimeError, opener=lambda *a, **k: reply)
    assert reply.read_calls == 0
    assert reply.closed


def test_underreported_response_still_bounded():
    reply = Reply(b'x' * 4097, 1)
    with pytest.raises(RuntimeError, match='exceeds'):
        transport.read_binary_response(urllib.request.Request('https://example.invalid'), timeout=1,
           max_bytes=4096, label='test', error_type=RuntimeError, opener=lambda *a, **k: reply)


def test_embedding_no_full_coordinate_copies(monkeypatch):
    docs = ['d'] * 20
    vector = [0.5] * 16384
    payload = {'data': [{'index': i, 'embedding': vector} for i in range(21)]}
    monkeypatch.setattr(retrieval, '_post', lambda *a, **k: payload)
    tracemalloc.start()
    try:
        scores = retrieval._embedding_scores(None, None, 'q', docs)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert scores == [1.0] * 20
    assert peak < 512 * 1024, peak


def test_audio_multipart_single_copy():
    data = b'x' * (8 * 1024 * 1024)
    tracemalloc.start()
    try:
        body = audio._multipart_audio_body('boundary', 'model', '.wav', 'ja', data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert body.count(data) == 1
    assert body.endswith(b'\r\n--boundary--\r\n')
    assert b'filename="audio.wav"' in body
    assert peak < len(data) + 65536, peak


def test_video_snapshot_keeps_only_top_records(monkeypatch, tmp_path):
    root = tmp_path
    for i in range(300):
        (root / f'{i:064x}.json').touch()
    monkeypatch.setattr(video, '_ledger_dir', lambda home: root)
    monkeypatch.setattr(video, '_path', lambda home, job_id: root / (job_id + '.json'))
    monkeypatch.setattr(video, '_read', lambda path: {'local_id': path.stem, 'updated_at': int(path.stem,16), 'status': 'completed', 'detail': 'x'*4096 + path.stem})
    monkeypatch.setattr(video, '_summary', lambda row: row)
    tracemalloc.start()
    try:
        result = video.video_job_snapshot(tmp_path, limit=5)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert [int(row['local_id'],16) for row in result['jobs']] == [299,298,297,296,295]
    assert result['scanned_count'] == 300 and result['has_more']
    assert peak < 512 * 1024, peak
