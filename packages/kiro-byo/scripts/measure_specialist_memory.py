"""Request-local Python allocations, not Windows RSS; no provider calls."""
import json
import tempfile
import tracemalloc
from pathlib import Path
from unittest.mock import patch
from kiro_byo import specialized_audio as audio, specialized_retrieval as retrieval, specialized_video as video


def peak(fn):
    tracemalloc.start()
    try:
        fn()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def main():
    data = b'x' * (8 * 1024 * 1024)
    def old_audio():
        boundary = 'boundary'
        def field(name, value):
            return (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n').encode()
        file_part = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
                     'Content-Type: audio/wav\r\n\r\n').encode()
        body = field('model', 'model') + field('response_format', 'json')
        body += field('language', 'ja')
        body += file_part + data + f'\r\n--{boundary}--\r\n'.encode()
        return body
    if hasattr(audio, '_multipart_audio_body'):
        assert old_audio() == audio._multipart_audio_body('boundary', 'model', '.wav', 'ja', data)
        multipart = lambda: audio._multipart_audio_body('boundary', 'model', '.wav', 'ja', data)
    else:
        multipart = old_audio
    docs = ['d'] * 20
    # Already-decoded, preallocated synthetic payload; measures scoring only.
    vector = [0.5] * 16384
    payload = {'data': [{'index': i, 'embedding': vector} for i in range(21)]}
    with patch.object(retrieval, '_post', return_value=payload):
        embedding = peak(lambda: retrieval._embedding_scores(None, None, 'q', docs))
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for i in range(300):
            (root / f'{i:064x}.json').touch()
        with patch.object(video, '_ledger_dir', new=lambda home: root), patch.object(video, '_path', new=lambda home, job_id: root / (job_id + '.json')), patch.object(video, '_read', new=lambda p: {'local_id': p.stem, 'updated_at': int(p.stem,16), 'status':'completed','detail':'x'*4096+p.stem}), patch.object(video, '_summary', new=lambda row: row):
            # Avoid mock history retaining each returned row or path.
            video_peak = peak(lambda: video.video_job_snapshot(root, limit=5))
    print(json.dumps({'audio_multipart_8MiB_extra_peak_bytes':peak(multipart), 'embedding_score_extra_peak_bytes':embedding,'video_snapshot_300_top5_peak_bytes':video_peak},indent=2))

if __name__ == '__main__':
    main()
