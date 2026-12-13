"""Actual runtime ports, explicit callbacks and Crew ownership regressions."""
from io import StringIO
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.models.deployment_binding import execution_binding, model_execution_binding
from kiro_byo.providers.base import ToolCall
from kiro_byo.runtime.execution_guard import ExecutionGuard, GuardDecision
from kiro_byo.runtime.subagent_execution import ParallelTaskPorts, run_parallel_subagents
from kiro_byo.runtime.tool_batch_execution import ToolBatchPorts, execute_tool_batch
from kiro_byo.runtime.tool_dispatch_ports import ToolDispatchPorts, tool_dispatch_ports


def test_managed_ports_are_real_and_inactive_after_shutdown():
    server = AcpServer(StringIO(), StringIO())
    try:
        manager = server.cardinal_modules
        assert 'model.identity' not in manager.service_status()
        assert model_execution_binding(server, None, None) == execution_binding(None, None)
        assert 'task.local_execution' not in manager.service_status()
        assert 'diagnostics.records' not in manager.service_status()
        assert manager.service('tool.execution') is tool_dispatch_ports(server)
        assert len(manager.service_status()) == 5
        status = manager.service_status()
        assert {name for name, value in status.items() if value == 'healthy'} == {'session.state', 'runtime.agent_loop'}
        assert all(value == 'active_unprobed' for name, value in status.items() if name not in {'session.state', 'runtime.agent_loop'})
        server._host_disconnected.set()
        assert manager.service_status()['runtime.agent_loop'] == 'unhealthy'
        server._host_disconnected.clear()
        assert manager.service_status()['runtime.agent_loop'] == 'healthy'
        # Legacy host dispatch remains the real permission-checked seam.
        server._execute_native_tool = Mock(return_value=('denied', 0.0, ''))
        assert tool_dispatch_ports(server).native('session', 'call', {})[0] == 'denied'
        server._execute_native_tool.assert_called_once_with('session', 'call', {})
        assert model_execution_binding(server, None, None) == ''
        assert manager.stop() == ()
        with pytest.raises(RuntimeError, match='not active'):
            tool_dispatch_ports(server)
        # Pure identity calculation remains available independently of runtime state.
        assert model_execution_binding(server, None, None) == execution_binding(None, None)
        with pytest.raises(RuntimeError, match='not active'):
            server._run_parallel_subagents(None, None, routing_config=None, routing_decision=None,
                leader_provider=None, leader_model=None, reasoning_profile=None, reasoning_signals=None,
                runtime_mode_context='')
    finally:
        server._executor.shutdown()
        server.cardinal_modules.stop()


def test_parallel_task_driver_never_runs_when_crew_owns_graph():
    callbacks = [Mock(side_effect=AssertionError('Crew owns execution')) for _ in range(6)]
    ports = ParallelTaskPorts(*callbacks)
    parent = SimpleNamespace(crew_graph_owned_seen=True)
    assert run_parallel_subagents(ports, parent, None, routing_config=None, routing_decision=None,
        leader_provider=None, leader_model=None, reasoning_profile=None, reasoning_signals=None,
        runtime_mode_context='') == ()
    for cb in callbacks:
        cb.assert_not_called()


@pytest.mark.parametrize('kind', ['cancel', 'steer', 'invalid', 'duplicate'])
def test_batch_driver_standalone_preserves_gates(kind):
    native = Mock(return_value=('ok', 1.0, ''))
    mcp = Mock(side_effect=AssertionError('unexpected MCP call'))
    search = Mock(side_effect=AssertionError('unexpected search'))
    results = Mock()
    ports = ToolBatchPorts(ToolDispatchPorts(native, mcp, search), lambda *_:'read', Mock(),
                           results, Mock(), Mock(), Mock(return_value=(GuardDecision(), '', '')))
    session = SimpleNamespace(events=[], native=SimpleNamespace(has_tool=lambda _:True, canonical_name=lambda n:n),
                              cancel_event=Event(), steer_event=Event())
    if kind in {'cancel','steer'}:
        getattr(session, kind+'_event').set()
    call = ToolCall('id','read_file','{broken' if kind=='invalid' else '{}')
    calls = [call, call] if kind=='duplicate' else [call]
    outcome = execute_tool_batch(ports, session, tool_calls=calls, round_role='lead',
        round_provider=SimpleNamespace(id='p'), round_model=SimpleNamespace(model_id='m'),
        step=1, execution_guard=ExecutionGuard(), provider_rounds_total=1)
    assert native.call_count == (1 if kind=='duplicate' else 0)
    assert outcome.cancelled == (kind=='cancel')
    assert outcome.steered == (kind=='steer')
    if kind=='duplicate':
        assert 'duplicate' in results.call_args.args[-1]
