"""Offline allocation benchmark; input allocation excluded, not Windows RSS."""
import gc
import json
import tempfile
import tracemalloc
from pathlib import Path
from types import SimpleNamespace
from kiro_byo.cardinal.context_budget import _token_estimate
from kiro_byo.session.session_events import append_message, compact_to_summary, derive_messages, ensure_event_projection
from kiro_byo.session.session_store import SessionStoreMixin


def peak(operation):
    gc.collect()
    tracemalloc.start()
    try:
        operation()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def main():
    text = '日本語😀' * 400000
    session = SimpleNamespace(messages=[], events=[])
    append_message(session, {'role': 'user', 'content': [{'type': 'text', 'text': 'x'} for _ in range(12000)]})
    result = {'unicode_estimate_peak_bytes': peak(lambda: _token_estimate(text)),
              'projection_check_peak_bytes': peak(lambda: ensure_event_projection(session))}
    compact_to_summary(session, {'role': 'user', 'content': 'summary'})
    result['compacted_projection_peak_bytes'] = peak(lambda: derive_messages(session.events))
    with tempfile.TemporaryDirectory() as root:
        class Store(SessionStoreMixin):
            @staticmethod
            def _session_storage_home():
                return Path(root)
        for i in range(20):
            sid = f's{i}'
            path = Store._session_path(sid)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({'schema_version': 3, 'session_id': sid, 'cwd': root,
                'updated_at': i+1, 'events': [{'seq': 0, 'time': 1, 'type': 'user/message',
                'data': {'message': {'role': 'user', 'content': 'x'*1048576}}}]}), encoding='utf-8')
        result['session_list_20x1MiB_peak_bytes'] = peak(Store._persisted_session_records)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
