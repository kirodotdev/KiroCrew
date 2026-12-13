from dataclasses import replace
import io
import threading

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_client_requests import ClientRequestBroker
from kiro_byo.acp.acp_session_state import PendingClientRequest
from kiro_byo.cardinal.module_manager import (
    CONTRACTS, ModuleContract, ModuleManager, ServiceRegistration,
    dependency_order, delivery_snapshot,
)
from kiro_byo.cardinal.module_registry import MODULES, owner_of
from kiro_byo.runtime.agent_loop import AgentLoopPorts, run_agent_loop
from kiro_byo.cardinal import mode_router, routing_signals, routing_types


def test_inventory_is_exact_and_dependencies_are_ordered():
    order = dependency_order()
    assert set(order) == {m.name for m in MODULES}
    assert len(order) == 14
    for contract in CONTRACTS:
        assert all(order.index(dep) < order.index(contract.name) for dep in contract.requires)
    assert owner_of('cardinal/module_manager.py') == 'Core'
    assert owner_of('runtime/turn_relay.py') == 'Task'
    assert owner_of('cardinal/routing_signals.py') == 'Decision Engine'


@pytest.mark.parametrize('rows', [
    (ModuleContract('A', ('B',)),),
    (ModuleContract('A', ('B',)), ModuleContract('B', ('A',))),
    (ModuleContract('A'), ModuleContract('A')),
    (ModuleContract('A', capabilities=('a',)), ModuleContract('B', capabilities=('a',))),
])
def test_invalid_dependency_graph_rejected(rows):
    with pytest.raises(ValueError):
        dependency_order(rows)


def test_registered_hooks_start_and_stop_in_order_and_do_not_claim_health():
    manager = ModuleManager()
    events = []
    for name in ('runtime.agent_loop', 'provider.transport'):
        manager.register(name, ServiceRegistration(name, lambda n=name: events.append(('start', n)),
                                                  lambda n=name: events.append(('stop', n))))
    with pytest.raises(RuntimeError):
        manager.service('runtime.agent_loop')
    manager.start(); manager.start()
    assert manager.service('runtime.agent_loop') == 'runtime.agent_loop'
    assert manager.service_status() == {'runtime.agent_loop': 'active_unprobed', 'provider.transport': 'active_unprobed'}
    assert manager.stop() == ()
    assert events == [('start', 'provider.transport'), ('start', 'runtime.agent_loop'),
                      ('stop', 'runtime.agent_loop'), ('stop', 'provider.transport')]
    assert manager.service_status()['runtime.agent_loop'] == 'inactive'


def test_failed_start_rolls_back_only_new_services():
    manager = ModuleManager()
    stopped = []
    manager.register('provider.transport', ServiceRegistration(object(), stop=lambda: stopped.append('provider')))
    def fail():
        raise RuntimeError('synthetic failure')
    manager.register('runtime.agent_loop', ServiceRegistration(object(), start=fail))
    with pytest.raises(RuntimeError, match='synthetic failure'):
        manager.start()
    assert stopped == ['provider']
    assert set(manager.service_status().values()) == {'inactive'}


def test_delivery_snapshot_never_claims_live_health_or_manages_gaia(monkeypatch):
    from kiro_byo.cardinal_modules import catalog
    from kiro_byo import mode_registry
    monkeypatch.setattr(catalog, 'status', lambda: {'byom': True, 'tool_layer': False, 'format_module': True})
    monkeypatch.setattr(mode_registry, 'load_mode_registry', lambda: mode_registry.ModeRegistry(()))
    view = delivery_snapshot()
    rows = {row['name']: row for row in view['modules']}
    assert len(rows) == 14
    assert rows['Tool']['delivery'] == 'absent'
    assert rows['Gaia']['delivery'] == 'absent_or_invalid'
    assert all(row['runtime_health'] == 'not_probed' for row in rows.values())
    assert view['runtime_health_verified'] is False


def test_server_owns_isolated_registry_and_broker_and_stops_driver():
    a = AcpServer(io.StringIO(), io.StringIO())
    b = AcpServer(io.StringIO(), io.StringIO())
    try:
        assert a.cardinal_modules is not b.cardinal_modules
        assert a.cardinal_modules.service('runtime.agent_loop') is run_agent_loop
        assert isinstance(AgentLoopPorts.bind(a), AgentLoopPorts)
        a._pending_client_requests['same'] = PendingClientRequest()
        assert not b._resolve_client_response({'id': 'same', 'result': {}})
        assert a._resolve_client_response({'id': 'same', 'result': {'allowed': False}})
        assert a.run() == 0
        assert a.cardinal_modules.service_status()['runtime.agent_loop'] == 'inactive'
    finally:
        a._executor.shutdown()
        b._executor.shutdown()
        b.cardinal_modules.stop()


def test_old_routing_imports_share_exact_implementations():
    assert mode_router.RoutingSignals is routing_signals.RoutingSignals
    assert mode_router.build_signals is routing_signals.build_signals
    assert mode_router.RouteDecision is routing_types.RouteDecision


def test_service_dependencies_are_preflighted_without_side_effects():
    manager = ModuleManager()
    started = []
    manager.register('runtime.agent_loop', ServiceRegistration(object(),
        start=lambda: started.append(1), requires=('session.state',)))
    with pytest.raises(ValueError, match='not registered'):
        manager.start()
    assert started == []
    assert manager.stop() == ()
    manager.register('session.state', ServiceRegistration(object(),
        start=lambda: started.append(0)))
    manager.start()
    assert started == [0, 1]
    with pytest.raises(RuntimeError, match='stopped manager'):
        manager.register('diagnostics.records', ServiceRegistration(object()))
    assert manager.stop() == ()


def test_service_cycle_rejected_before_hooks():
    manager = ModuleManager()
    manager.register('session.state', ServiceRegistration(object(), requires=('runtime.agent_loop',)))
    manager.register('runtime.agent_loop', ServiceRegistration(object(), requires=('session.state',)))
    with pytest.raises(ValueError, match='cycle'):
        manager.start()
    assert set(manager.service_status().values()) == {'inactive'}


def test_partial_start_cleanup_failure_is_visible_and_retryable():
    manager = ModuleManager()
    calls = []
    def start():
        calls.append('start')
        raise RuntimeError('startup failed')
    def stop():
        calls.append('stop')
        if calls.count('stop') == 1:
            raise RuntimeError('cleanup failed')
    manager.register('session.state', ServiceRegistration(object(), start, stop))
    with pytest.raises(RuntimeError, match='startup failed'):
        manager.start()
    assert calls == ['start', 'stop']
    assert manager.service_status() == {'session.state': 'cleanup_failed'}
    with pytest.raises(RuntimeError, match='unresolved cleanup'):
        manager.start()
    with pytest.raises(RuntimeError):
        manager.service('session.state')
    assert manager.stop() == ()
    assert manager.service_status() == {'session.state': 'inactive'}


def test_live_registry_claim_publish_retire_without_acp(tmp_path):
    from kiro_byo.session.live_registry import LiveSessionRegistry
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.errors import SessionBusyError
    registry = LiveSessionRegistry()
    old = Session('a', str(tmp_path), 'offline')
    new = Session('a', str(tmp_path), 'offline')
    with registry.publish(old) as replaced:
        assert replaced is None
    with old.turn_lock, pytest.raises(SessionBusyError):
        with registry.restore_claim('a'):
            pytest.fail('active turn must not be replaced')
    with registry.restore_claim('a'):
        assert old.replacing
        with pytest.raises(SessionBusyError):
            registry.retire('a')
        with registry.publish(new, restoring=True) as replaced:
            assert replaced is old and old.retired and old.turn_lock.locked()
    assert not old.replacing and not old.turn_lock.locked()
    assert registry.get('a') is new
    assert registry.retire('a') is new
    with pytest.raises(SessionBusyError):
        with registry.restore_claim('a'):
            pytest.fail('retirement must finish first')
    registry.finish_retirement(old)
    assert registry.retiring['a'] is new
    registry.finish_retirement(new)
    assert not registry.retiring and not registry.snapshot()


def test_server_owns_session_and_diagnostics_without_unused_registration():
    server = AcpServer(io.StringIO(), io.StringIO())
    try:
        registry = server.cardinal_modules.service('session.state')
        assert registry.sessions is server.sessions and registry.lock is server._sessions_lock
        from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
        from kiro_byo.diagnostics.telemetry import TurnTelemetryStore
        assert isinstance(server.runtime_trace, RuntimeTraceStore)
        assert isinstance(server.telemetry, TurnTelemetryStore)
        assert 'diagnostics.records' not in server.cardinal_modules.service_status()
        assert server.run() == 0
        assert set(server.cardinal_modules.service_status().values()) == {'inactive'}
    finally:
        server._executor.shutdown()
        server.cardinal_modules.stop()


def test_session_runtime_type_has_session_owner_and_legacy_identity():
    from kiro_byo.acp.acp_session_state import Session as LegacySession
    from kiro_byo.session.session_state import Session
    assert LegacySession is Session
    assert Session.__module__ == 'kiro_byo.session.session_state'
    assert owner_of('session/session_state.py') == 'Session'


def test_failed_dependent_cleanup_keeps_requirements_until_retry():
    manager = ModuleManager()
    events = []
    provider = object()
    manager.register('provider.transport', ServiceRegistration(provider,
        stop=lambda: events.append('provider')))
    manager.register('decision.route', ServiceRegistration(object(),
        stop=lambda: events.append('decision'), requires=('provider.transport',)))
    def stop_runtime():
        assert manager.service('provider.transport') is provider
        events.append('runtime')
        if events.count('runtime') == 1:
            raise RuntimeError('temporary failure')
    manager.register('runtime.agent_loop', ServiceRegistration(object(),
        stop=stop_runtime, requires=('decision.route',)))
    manager.register('diagnostics.records', ServiceRegistration(object(),
        stop=lambda: events.append('diagnostics')))
    manager.start()
    assert set(manager.stop()) == {'runtime.agent_loop', 'provider.transport', 'decision.route'}
    assert 'provider' not in events and 'decision' not in events
    assert manager.service_status()['provider.transport'] == 'cleanup_blocked'
    with pytest.raises(RuntimeError, match='not active'):
        manager.service('provider.transport')
    with pytest.raises(RuntimeError, match='unresolved cleanup'):
        manager.start()
    assert manager.stop() == ()
    assert events[-3:] == ['runtime', 'decision', 'provider']
    assert set(manager.service_status().values()) == {'inactive'}


def test_provider_and_decision_ports_are_live_not_inventory(monkeypatch):
    from kiro_byo.runtime import turn_runner
    from kiro_byo.cardinal import mode_router
    server = AcpServer(io.StringIO(), io.StringIO())
    try:
        marker = object()
        monkeypatch.setattr(turn_runner, 'chat_completion_turn', lambda *a, **k: marker)
        monkeypatch.setattr(mode_router, 'route_model', lambda *a, **k: marker)
        assert server._provider_completion('test') is marker
        assert server._subagent_chat_completion_turn('test') is marker
        assert server._cardinal().route_selector('test') is marker
        assert server.cardinal_modules.stop() == ()
        with pytest.raises(RuntimeError, match='not active'):
            server._provider_completion('test')
        with pytest.raises(RuntimeError, match='not active'):
            server._cardinal().route_selector('test')
    finally:
        server._executor.shutdown()
        server.cardinal_modules.stop()


@pytest.mark.parametrize('requested', [1, 2])
def test_acp_v1_only_advertisement_never_claims_v2(requested):
    import json
    wire = io.StringIO()
    server = AcpServer(io.StringIO(), wire)
    try:
        server.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                       'params': {'protocolVersion': requested}})
        result = json.loads(wire.getvalue())['result']
        assert result['protocolVersion'] == 1
        assert 'agentCapabilities' in result and 'capabilities' not in result
    finally:
        server._executor.shutdown()
        server.cardinal_modules.stop()
