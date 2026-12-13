"""Protocol-neutral recovery and isolated task resource ownership."""
from dataclasses import fields
from types import SimpleNamespace
from threading import RLock
from unittest.mock import Mock

import pytest

from kiro_byo.runtime.subagent_execution import IsolatedTaskPorts, run_isolated_subagent
from kiro_byo.session.durable_rewind import RewindPorts, rewind_durable_prompt
from kiro_byo.session.session_events import append_lifecycle, append_message
from kiro_byo.session import durable_rewind as rewind_module
from kiro_byo.errors import DurableCheckpointError
from kiro_byo.runtime.turn_loop_types import DurableCheckpointError as LegacyCheckpointError


def task_ports(**overrides):
    return IsolatedTaskPorts(**{f.name: overrides.get(f.name, Mock(side_effect=AssertionError(f.name)))
                               for f in fields(IsolatedTaskPorts)})


def test_isolated_task_never_accesses_ports_when_crew_owns_graph():
    ports = task_ports()
    result = run_isolated_subagent(ports, SimpleNamespace(crew_graph_owned_seen=True), None, None, None,
                                   reasoning_profile=None, reasoning_signals=None, runtime_mode_context='')
    assert result.status == 'failed'
    assert 'Crew owns' in result.unresolved[0]
    for f in fields(ports):
        getattr(ports, f.name).assert_not_called()


def test_writer_runtime_closed_if_child_projection_fails(monkeypatch):
    native = Mock()
    monkeypatch.setattr('kiro_byo.native_tools.NativeToolRuntime', Mock(return_value=native))
    registry = Mock()
    registry.context_snapshot.return_value = []
    registry.consume_messages.return_value = []
    parent = SimpleNamespace(agent_registry=registry)
    task = SimpleNamespace(task_id='t', spec=SimpleNamespace(tool_policy='isolated_write'), workspace_path='isolated')
    ports = task_ports(child_session=Mock(side_effect=RuntimeError('child projection failed')))
    with pytest.raises(RuntimeError, match='child projection failed'):
        run_isolated_subagent(ports, parent, task, SimpleNamespace(id='p'), SimpleNamespace(model_id='m'),
                              reasoning_profile=None, reasoning_signals=None, runtime_mode_context='')
    native.close.assert_called_once_with()
    ports.provider_completion.assert_not_called()


@pytest.mark.parametrize('saved', [True, False])
def test_rewind_standalone_never_reports_success_before_checkpoint(monkeypatch, saved):
    session = SimpleNamespace(session_id='s', state_lock=RLock(), messages=[], events=[], host_work_link={}, model='auto')
    append_lifecycle(session, 'turn/start', {'history_start': 0})
    append_message(session, {'role':'user','content':'original'})
    append_message(session, {'role':'assistant','content':'interrupted'})
    # Session events have a start anchor at index 0; the user event is index 1.
    record = {'session_id':'s','metadata':{'history_start':0,'user_event_seq':1,'host_work_link':{}}}
    monkeypatch.setattr(rewind_module,'durable_recovery_decision',lambda *a, **kw: SimpleNamespace(safe=True, reason=''))
    persist, notify = Mock(return_value=saved), Mock()
    ports = RewindPorts(Mock(return_value=record), persist, Mock(side_effect=AssertionError('not replan')), notify)
    result = rewind_durable_prompt(ports,'s',session,None,'run','resume')
    assert result.ok is saved
    assert result.checkpoint_failed is not saved
    persist.assert_called_once_with(session)
    assert notify.call_count == int(saved)


def test_legacy_checkpoint_exception_is_identical():
    assert LegacyCheckpointError is DurableCheckpointError
