"""Lifecycle callbacks must not hold the manager lock across external work."""
from threading import Thread

import pytest

from kiro_byo.cardinal.module_manager import ModuleManager, ServiceRegistration, capability_scope


def in_worker(fn):
    values = []
    errors = []
    def run():
        try:
            values.append(fn())
        except BaseException as exc:
            errors.append(exc)
    thread = Thread(target=run, daemon=True)
    thread.start()
    thread.join(3)
    assert not thread.is_alive(), 'manager callback blocked its worker'
    if errors:
        raise errors[0]
    return values[0]


def test_start_and_stop_callbacks_can_wait_for_status_reader():
    manager = ModuleManager()
    provider = object()
    manager.register('provider.transport', ServiceRegistration(provider))
    seen = []
    def hook():
        assert manager.service('provider.transport') is provider
        seen.append(in_worker(manager.service_status))
        def external_access():
            with pytest.raises(RuntimeError):
                manager.service('provider.transport')
            with pytest.raises(RuntimeError):
                manager.stop()
        in_worker(external_access)
    manager.register('runtime.agent_loop', ServiceRegistration(object(), start=hook, stop=hook,
                    requires=('provider.transport',)))
    manager.start()
    assert manager.stop() == ()
    assert len(seen) == 2
    assert all(set(snapshot.values()) == {"transitioning"} for snapshot in seen)
    assert set(manager.service_status().values()) == {'inactive'}


def test_health_probe_can_wait_for_service_reader_without_racing_teardown():
    manager = ModuleManager()
    provider = object()
    def health():
        assert in_worker(lambda: manager.service('provider.transport')) is provider
        def concurrent_stop():
            with pytest.raises(RuntimeError):
                manager.stop()
            return manager.service_status()
        assert in_worker(concurrent_stop)['provider.transport'] == 'active_unprobed'
        return True
    manager.register('provider.transport', ServiceRegistration(provider, health=health))
    manager.start()
    assert manager.service_status() == {'provider.transport': 'healthy'}
    assert manager.stop() == ()


def test_interrupted_cleanup_retains_dependencies_and_is_retryable():
    manager = ModuleManager()
    calls = []
    def stop_runtime():
        calls.append('runtime')
        if len(calls) == 1:
            raise KeyboardInterrupt()
    manager.register('provider.transport', ServiceRegistration(object(), stop=lambda: calls.append('provider')))
    manager.register('runtime.agent_loop', ServiceRegistration(object(), stop=stop_runtime,
                     requires=('provider.transport',)))
    manager.start()
    with pytest.raises(KeyboardInterrupt):
        manager.stop()
    assert calls == ['runtime']
    assert manager.service_status() == {'provider.transport': 'cleanup_blocked', 'runtime.agent_loop': 'cleanup_failed'}
    with pytest.raises(RuntimeError):
        manager.start()
    assert manager.stop() == ()
    assert calls == ['runtime', 'runtime', 'provider']


def test_scoped_cleanup_error_does_not_replace_original_operation_error():
    def fail_stop():
        raise RuntimeError('stop failed')
    with pytest.raises(ValueError, match='operation failed') as caught:
        with capability_scope({'session.state': ServiceRegistration(object(), stop=fail_stop)}):
            raise ValueError('operation failed')
    assert any('cleanup failed' in note for note in caught.value.__notes__)


def test_health_exception_does_not_strand_lifecycle():
    manager = ModuleManager()
    def fail_probe():
        raise RuntimeError('probe unavailable')
    manager.register('session.state', ServiceRegistration(object(), health=fail_probe))
    manager.start()
    assert manager.service_status() == {'session.state': 'unhealthy'}
    assert manager.stop() == ()
    manager.start()
    assert manager.stop() == ()


def test_startup_failure_keeps_original_error_and_marks_failed_rollback():
    manager = ModuleManager()
    attempts = []
    def fail_start():
        raise ValueError('start failed')
    def fail_once():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError('partial resource cleanup failed')
    manager.register('session.state', ServiceRegistration(object(), start=fail_start, stop=fail_once))
    with pytest.raises(ValueError, match='start failed') as caught:
        manager.start()
    assert any('rollback incomplete' in note for note in caught.value.__notes__)
    assert manager.service_status() == {'session.state': 'cleanup_failed'}
    assert manager.stop() == ()
