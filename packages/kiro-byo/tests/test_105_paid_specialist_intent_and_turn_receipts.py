"""Cross-cutting cost, wire and result-evidence contract (offline, no API)."""
from __future__ import annotations

import urllib.request

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_byo.runtime.execution_guard import ExecutionGuard
from kiro_byo.runtime.native_tool_dispatch import NativeToolDispatchMixin, _claim_specialist_intent
from kiro_byo.specialized_transport import read_json_response
from kiro_byo.specialist_tool_evidence import specialist_turn_receipt


class _Reply:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, _count):
        return self.body


def _response(body):
    return read_json_response(urllib.request.Request('https://example.invalid'), timeout=2, max_bytes=4096, label='specialist',
                              error_type=RuntimeError,
                              opener=lambda *args, **kwargs: _Reply(body))


@pytest.mark.parametrize('body', [
    b'{"data": 1, "data": 2}',
    b'{"error": {"message": "denied"}, "error": null}',
    b'{"usage": NaN}',
    b'{"usage": Infinity}',
    b'{"usage": -Infinity}',
    b'{"usage": 1e9999}',
    b'{"model": "\xed\xa0\xbf"}',
    b'\xff\xfe{\x00}\x00',
])
def test_shared_specialist_json_refuses_ambiguous_or_nonfinite_wire(body):
    with pytest.raises(RuntimeError, match='invalid specialist JSON response'):
        _response(body)


def test_shared_wire_accepts_normal_json_without_transformation():
    assert _response(b'{"data": [{"index": 0, "score": 0.7}]}') == {
        'data': [{'index': 0, 'score': 0.7}],
    }


class _Host(NativeToolDispatchMixin):
    def __init__(self):
        self.statuses = []
        self.events = []

    def _emit_tool_status(self, session, call_id, *, status, text=''):
        self.statuses.append((status, text))

    def _runtime_event(self, name, session, **kwargs):
        self.events.append(name)

    def _tool_interrupt_reason(self, session):
        return ''


from kiro_byo.session.session_state import Session
from kiro_byo.session.session_events import begin_turn_transcript


def new_paid_session(*, session_id='s', cwd='.', model='test-chat', **kwargs):
    session = Session(session_id, cwd, model, **kwargs)
    begin_turn_transcript(session, {'role': 'user', 'content': 'fixture'})
    return session


def running_task():
    return SimpleNamespace(cancel_event=threading.Event(), lock=threading.RLock(),
                           generation=0, status='running')


def _scope():
    native = SimpleNamespace(
        execute=Mock(return_value=SimpleNamespace(text='{"ok":true}', exit_code=0,
                                                   touched_paths=(), interruption='')),
        audit=SimpleNamespace(record=Mock()), revoke_scope_roots=Mock(),
    )
    return new_paid_session(session_id='session', native=native)


def _invoke(host, session, prompt, *, name='generate_image', action=None):
    arguments = {'prompt': prompt}
    if action is not None:
        arguments['action'] = action
    invocation = SimpleNamespace(spec=SimpleNamespace(name=name, capability='specialist'),
                                 arguments=arguments)
    return host._run_authorized_native_invocation(
        session, SimpleNamespace(call_id='synthetic_call_0'), invocation,
        permission_choice='allow_once', added_scope_roots=(),
    )


def test_paid_specialist_same_request_blocked_before_second_network_execution():
    host, session = _Host(), _scope()
    assert 'Error:' not in _invoke(host, session, 'image-1')[0]
    blocked = _invoke(host, session, 'image-1')
    assert blocked[0].startswith('Error: identical or excessive paid specialist request')
    assert session.native.execute.call_count == 1
    assert host.statuses[-1][0] == 'failed'
    assert 'tool.call.completed' in host.events
    assert 'image-1' not in repr(session.paid_turn.snapshot())
    assert 'image-1' not in repr(host.events)
    assert 'Error:' not in _invoke(host, session, 'image-2')[0]
    assert session.native.execute.call_count == 2
    # A new user turn is a separately authorized execution scope.
    prior = session.paid_turn
    begin_turn_transcript(session, {'role': 'user', 'content': 'next'})
    assert not prior.current()
    _invoke(host, session, 'image-1')
    assert session.native.execute.call_count == 3


def test_video_status_does_not_consume_paid_submit_budget():
    session = _scope()
    assert _claim_specialist_intent(session, 'video_task', {'action': 'status', 'job_id': 'abc'})
    assert _claim_specialist_intent(session, 'video_task', {'action': 'status', 'job_id': 'abc'})
    assert _claim_specialist_intent(session, 'video_task', {'action': 'submit', 'prompt': 'x'})
    assert not _claim_specialist_intent(session, 'video_task', {'action': 'submit', 'prompt': 'x', 'description': 'UI only'})
    assert len(session.paid_turn.snapshot()) == 1


def test_paid_specialist_budget_bounded_and_no_sensitive_text_persisted():
    session = _scope()
    for i in range(64):
        assert _claim_specialist_intent(session, 'synthesize_speech', {'text': f'SECRET{i}'})
    assert not _claim_specialist_intent(session, 'synthesize_speech', {'text': 'extra'})
    assert len(session.paid_turn.snapshot()) == 64
    assert 'SECRET' not in repr(session.paid_turn.snapshot())


def test_child_executor_shares_same_crew_turn_paid_intent_guard():
    from kiro_byo.runtime.subagent_execution import SubagentExecutionMixin
    parent = _scope()
    child = SubagentExecutionMixin._subagent_child_session(
        parent, running_task(), [],
    )
    assert child.paid_turn.turn is parent.paid_turn
    assert _claim_specialist_intent(parent, 'generate_image', {'prompt': 'same'})
    assert not _claim_specialist_intent(child, 'generate_image', {'prompt': 'same'})


def test_turn_receipt_join_never_claims_task_quality():
    guard = ExecutionGuard()
    assert guard.specialist_execution_state == 'not_observed'
    a = guard.begin_specialist_attempt()
    b = guard.begin_specialist_attempt()
    guard.complete_specialist_attempt(a, [{'task': 'image_generation', 'state': 'output_reported_saved'}])
    assert guard.specialist_execution_state == 'unconfirmed'  # b missing, not borrowed from a
    guard.complete_specialist_attempt(b, [{'task': 'video_generation', 'state': 'submitted_pending'}])
    assert guard.specialist_execution_state == 'pending'
    guard.complete_specialist_attempt(b, [{'task': 'video_generation', 'state': 'output_reported_saved'}])
    assert guard.specialist_execution_state == 'outputs_reported'
    assert specialist_turn_receipt([( ('embedding', 'scores_reported'), ('rerank', 'scores_reported') )]) == 'outputs_reported'
    assert specialist_turn_receipt([( ('image_generation', 'scores_reported'), )]) == 'unconfirmed'
    guard.complete_specialist_attempt(b, [{'task': 'video_generation', 'state': 'interrupted_unknown'}])
    assert guard.specialist_execution_state == 'unconfirmed'


def test_gaia_records_turn_execution_receipt_without_quality_promotion(tmp_path):
    import pytest
    GaiaLedger = pytest.importorskip("gaia_private.gaia_rsi", reason="private Gaia source not distributed publicly").GaiaLedger
    ledger = GaiaLedger(tmp_path / 'gaia.json')
    ledger.observe(SimpleNamespace(run_id='run-123', provider_id='provider', served_model='model',
         outcome='success', task_profile='tool', tool_calls=1, timestamp=__import__('time').time(),
         specialist_execution_state='outputs_reported', agent_join_status='not_observed'))
    record = ledger._read()['observations']['run-123']
    assert record['specialist_execution_state'] == 'outputs_reported'
    assert record['tool_closure'] == 'unverified'
    assert ledger._read()['reviews'] == {}


def test_whole_turn_projection_retains_receipt_but_not_quality_verdict():
    from kiro_byo.runtime.turn_telemetry_builder import build_turn_telemetry
    from kiro_byo.runtime.execution_guard import ExecutionGuard

    class _State:
        served_provider_id = 'provider'
        served_model_id = 'chat'
        model = SimpleNamespace(thinking_preference='auto')
        observed_efforts = set()
        observed_thinking_modes = set()
        execution_guard = ExecutionGuard()

        def __getattr__(self, key):
            return 0

    state = _State()
    idx = state.execution_guard.begin_specialist_attempt()
    state.execution_guard.complete_specialist_attempt(idx, [
        {'task': 'image_generation', 'state': 'output_reported_saved'},
    ])
    session = SimpleNamespace(session_id='session', model='model',
                              agent=SimpleNamespace(agent_id='default'))
    telemetry = build_turn_telemetry(
        session, state, outcome='success', completed_at=1_795_000_000.0,
        total_ms=100.0, first_ms=50.0, reasoning_summary=lambda _: 'auto',
    )
    assert telemetry.specialist_execution_state == 'outputs_reported'
    assert telemetry.task_verification == 'not_evaluated'
    assert telemetry.schema_version == 6


def test_specialist_receipt_overflow_is_never_marked_success():
    guard = ExecutionGuard()
    for _ in range(256):
        idx = guard.begin_specialist_attempt()
        guard.complete_specialist_attempt(idx, [
            {'task': 'image_generation', 'state': 'output_reported_saved'},
        ])
    assert guard.specialist_execution_state == 'outputs_reported'
    assert guard.begin_specialist_attempt() == -1
    assert guard.specialist_execution_state == 'unconfirmed'


def test_corrupt_optional_specialist_enum_does_not_break_gaia_observer(tmp_path):
    import pytest
    GaiaLedger = pytest.importorskip("gaia_private.gaia_rsi", reason="private Gaia source not distributed publicly").GaiaLedger
    import time
    ledger = GaiaLedger(tmp_path / 'gaia.json')
    ledger.observe(SimpleNamespace(run_id='run-damaged', provider_id='p', served_model='m',
        outcome='success', task_profile='tool', timestamp=time.time(), tool_calls=1,
        specialist_execution_state=[]))
    row = ledger._read()['observations']['run-damaged']
    assert 'specialist_execution_state' not in row
    assert row['tool_closure'] == 'unverified'


def test_corrupt_observation_type_downgrades_without_crashing():
    guard = ExecutionGuard()
    idx = guard.begin_specialist_attempt()
    guard.complete_specialist_attempt(idx, [{'task': 'embedding', 'state': []}])
    assert guard.specialist_execution_state == 'unconfirmed'
    assert specialist_turn_receipt([(('embedding', []),)]) == 'unconfirmed'


@pytest.mark.parametrize('tool,args', [
    ('video_task', {'action': 'submit', 'reference_image_path': 'image.png', 'prompt': 'move'}),
    ('transcribe_audio', {'file_path': 'audio.wav'}),
    ('media_specialist', {'task': 'image_edit', 'file_path': 'image.png', 'prompt': 'edit'}),
    ('analyze_image', {'file_path': 'image.png', 'prompt': 'describe'}),
])
def test_input_digest_is_not_a_regeneration_nonce(tool, args):
    for first, second in (({}, {'expected_sha256': 'a'*64}),
                          ({'expected_sha256': 'a'*64}, {'expected_sha256': 'b'*64}),
                          ({'expected_sha256': 'a'*64}, {})):
        session = _scope()
        assert _claim_specialist_intent(session, tool, {**args, **first})
        assert not _claim_specialist_intent(session, tool, {**args, **second})
        assert len(session.paid_turn.snapshot()) == 1
