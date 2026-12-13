"""Bounded runtime projection without changing durable history or Crew ownership."""
import json
import tracemalloc
from types import SimpleNamespace

import pytest

from kiro_byo.cardinal.context_budget import _token_estimate
from kiro_byo.session.session_events import (
    append_message, compact_to_summary, derive_messages, ensure_event_projection,
)
from kiro_byo.session.session_store import SessionStoreMixin


def test_session_listing_retains_metadata_only(tmp_path):
    class Store(SessionStoreMixin):
        @staticmethod
        def _session_storage_home():
            return tmp_path

    agent = {'id': 'a', 'prompt': 'policy', 'tools': ['read'],
             'tools_declared': True, 'excludedTools': ['write']}
    for i in range(8):
        sid = f's{i}'
        path = Store._session_path(sid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'schema_version': 3, 'session_id': sid,
            'cwd': str(tmp_path), 'updated_at': i+1, 'agent': agent,
            'events': [{'seq': 0, 'time': 1, 'type': 'user/message',
                       'data': {'message': {'role': 'user', 'content': 'x'*262144}}}]}), encoding='utf-8')
    rows = Store._persisted_session_records()
    assert len(rows) == 8
    assert all(set(row) <= {'session_id', 'cwd', 'updated_at', 'agent'} for row in rows)
    assert all(row['agent'] == agent for row in rows)
    assert Store()._load_persisted_record('s0')['messages'][0]['content'] == 'x'*262144
    # A corrupt canonical snapshot still suppresses a valid legacy snapshot.
    current = Store._session_path('s0')
    legacy = Store._legacy_session_path('s0')
    legacy.write_bytes(current.read_bytes())
    current.write_text('invalid', encoding='utf-8')
    assert not any(row['session_id'] == 's0' for row in Store._persisted_session_records())


@pytest.mark.parametrize('value', ['a'*100000, '中文日本語😀\ud800a'*30000, 'a'*65535+'😀\ud800'])
def test_token_estimate_preserves_exact_legacy_formula(value):
    expected = (len(value)+2)//3 if value.isascii() else (len(value.encode('utf-8', errors='replace'))+1)//2
    assert _token_estimate(value) == expected


def test_unicode_token_estimate_has_bounded_temporary_memory():
    value = '日本語😀'*400000
    tracemalloc.start()
    try:
        _token_estimate(value)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 512*1024


def test_projection_preserves_nested_independence_and_direct_mutations():
    session = SimpleNamespace(messages=[], events=[])
    message = {'role': 'assistant', 'content': [{'type': 'text', 'text': 'old'}],
               '_kiro_provider_context': {'data': {'items': [1, 2]}}}
    append_message(session, message)
    projected = derive_messages(session.events)
    projected[0]['content'][0]['text'] = 'outside'
    projected[0]['_kiro_provider_context']['data']['items'].append(3)
    assert derive_messages(session.events) == [message]
    ensure_event_projection(session)
    assert len(session.events) == 2
    session.messages[0]['content'][0]['text'] = 'direct'
    ensure_event_projection(session)
    assert derive_messages(session.events) == session.messages
    assert session.events[0]['data']['message']['content'][0]['text'] == 'old'


def test_projection_check_avoids_copying_large_nested_messages():
    session = SimpleNamespace(messages=[], events=[])
    append_message(session, {'role': 'user', 'content': [{'type': 'text', 'text': 'x'} for _ in range(12000)]})
    tracemalloc.start()
    try:
        ensure_event_projection(session)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 512*1024
    assert len(session.events) == 1


def test_compacted_history_does_not_copy_discarded_payload():
    session = SimpleNamespace(messages=[], events=[])
    append_message(session, {'role': 'user', 'content': [{'type': 'text', 'text': 'x'} for _ in range(12000)]})
    compact_to_summary(session, {'role': 'user', 'content': 'summary'})
    tracemalloc.start()
    try:
        assert derive_messages(session.events) == [{'role': 'user', 'content': 'summary'}]
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 512*1024
