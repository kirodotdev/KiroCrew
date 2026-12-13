"""Regression: a durable recovery must not erase later tasks or outrun tool results."""
from types import SimpleNamespace
from copy import deepcopy
import threading
import time

import pytest

from kiro_byo.session.session_events import append_lifecycle, append_message, clear_messages, truncate_messages
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.runtime.turn_loop_types import _LoopDirective, _ToolBatchOutcome
from kiro_byo.session import durable_rewind as rewind_module


def session_fixture():
    session = SimpleNamespace(session_id='s', state_lock=threading.RLock(), messages=[],
                              events=[], host_work_link={}, model='auto')
    append_message(session, {'role': 'user', 'content': 'previous task'})
    append_message(session, {'role': 'assistant', 'content': 'previous result'})
    append_lifecycle(session, 'turn/start', {'history_start': 2, 'recovery_run_id': ''})
    append_message(session, {'role': 'user', 'content': 'original task'})
    append_message(session, {'role': 'assistant', 'content': 'interrupted'})
    return session


@pytest.mark.parametrize('change', ['new_turn', 'steer', 'compaction', 'clear', 'truncate', 'bad_anchor', 'bad_length', 'changed_prefix'])
def test_stale_recovery_does_not_mutate_session(monkeypatch, change):
    session = session_fixture()
    metadata = {'history_start': 2, 'user_event_seq': 3, 'host_work_link': {}}
    if change == 'new_turn':
        append_lifecycle(session, 'turn/start', {'history_start': 4, 'recovery_run_id': ''})
        append_message(session, {'role': 'user', 'content': 'new task'})
    elif change == 'steer':
        append_message(session, {'role': 'user', 'content': 'new instructions'})
    elif change == 'compaction':
        append_lifecycle(session, 'compaction/summary', {'message': {'role': 'system', 'content': 'summary'}})
    elif change == 'clear':
        clear_messages(session)
    elif change == 'truncate':
        truncate_messages(session, 1)
    elif change == 'bad_anchor':
        metadata['user_event_seq'] = 0
    elif change == 'bad_length':
        metadata['history_start'] = -5
    elif change == 'changed_prefix':
        session.messages[0]['content'] = 'different'
    errors, saves = [], []
    harness = SimpleNamespace(
        _durable_run_store=lambda: SimpleNamespace(get=lambda _: {'session_id': 's', 'metadata': metadata}),
        error=lambda *args: errors.append(args), _persist_session=lambda s: saves.append(s) or True,
        _runtime_event=lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(rewind_module, 'durable_recovery_decision', lambda *a, **k: SimpleNamespace(safe=True, reason=''))
    before = deepcopy((session.messages, session.events))
    assert not TurnRunnerMixin._rewind_durable_prompt(harness, 1, 's', session, None, 'run', 'resume')
    assert errors and not saves
    assert (session.messages, session.events) == before


@pytest.mark.parametrize('repeated', [False, True])
def test_latest_same_run_can_rewind(monkeypatch, repeated):
    session = session_fixture()
    if repeated:
        truncate_messages(session, 2, reason='turn_rollback')
        append_lifecycle(session, 'turn/start', {'history_start': 2, 'recovery_run_id': 'run'})
        append_message(session, {'role': 'user', 'content': 'original task'})
    metadata = {'history_start': 2, 'user_event_seq': 3, 'host_work_link': {}}
    harness = SimpleNamespace(
        _durable_run_store=lambda: SimpleNamespace(get=lambda _: {'session_id': 's', 'metadata': metadata}),
        error=lambda *args: pytest.fail(str(args)), _persist_session=lambda s: True,
        _runtime_event=lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(rewind_module, 'durable_recovery_decision', lambda *a, **k: SimpleNamespace(safe=True, reason=''))
    assert TurnRunnerMixin._rewind_durable_prompt(harness, 1, 's', session, None, 'run', 'resume')
    assert len(session.messages) == 2


@pytest.mark.parametrize('save_ok', [False, True])
def test_tool_results_persist_before_completion_receipt(save_ok):
    session = session_fixture()
    session.active_run_id = 'run'
    session.active_run_step_id = 'step'
    order = []
    def execute(*args, **kwargs):
        order.append('execute')
        append_message(session, {'role': 'tool', 'tool_call_id': 't', 'content': 'result'})
        return _ToolBatchOutcome()
    def persist(session):
        assert session.messages[-1]['content'] == 'result'
        order.append('persist')
        return save_ok
    def abort(*args, **kwargs):
        order.append('abort')
        assert kwargs['reason'] == 'checkpoint_failed_tool_results'
        return _LoopDirective.RETURN
    harness = SimpleNamespace(
        _advance_turn_phase=lambda *args, **kwargs: None,
        _tool_effect_class=lambda *args: 'unknown_write',
        _checkpoint_durable_run=lambda session, name, **kwargs: order.append(name),
        _cardinal=lambda: SimpleNamespace(execute_tools=execute),
        _persist_session=persist, _abort_tool_batch_checkpoint_failure=abort,
        _consume_queued_steers_for_turn=lambda *args: False,
    )
    state = SimpleNamespace(turn_state=SimpleNamespace(note_tool_batch=lambda: None), step=1,
        tool_calls_total=0, side_effect_classes_seen=set(), side_effect_risk_seen=False,
        tool_ms=0, mcp_wait_ms=0, native_tool_calls_total=0, tool_search_calls_total=0,
        tool_search_loaded_total=0, execution_guard=None, provider_rounds_total=1, relay=None)
    turn = SimpleNamespace(tool_calls=[SimpleNamespace(call_id='t', name='write', arguments_text='{}')],
                           text='', provider_context={})
    ctx = SimpleNamespace(role='lead', provider=SimpleNamespace(id='p'), model=SimpleNamespace(model_id='m'))
    result = TurnRunnerMixin._handle_tool_round(harness, 1, session, state, ctx, turn,
        history_start=2, t_prompt=time.perf_counter(), routing_decision=None)
    assert order == ['tool_batch_admitted', 'execute', 'persist', 'tool_batch_completed' if save_ok else 'abort']
    assert result is (_LoopDirective.NONE if save_ok else _LoopDirective.RETURN)
