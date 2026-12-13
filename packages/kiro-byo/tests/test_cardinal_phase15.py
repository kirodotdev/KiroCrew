"""Phase 15: active task retention and Crew handshake parity."""
from threading import Event
import asyncio
from unittest.mock import AsyncMock

import pytest
from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentRuntime, AgentSpec, AgentResult
from test_151_crew_session_options import overlay


def spec(name):
    return AgentSpec(role='worker', objective='inspect', name=name)


def test_queued_task_survives_history_pressure_and_cannot_be_removed():
    registry = AgentRegistry(max_plans=4)
    runtime = AgentRuntime(registry, max_workers=1)
    entered, release = Event(), Event()
    _, (first,) = registry.begin_plan('s', (spec('first'),))
    _, (queued,) = registry.begin_plan('s', (spec('queued'),))
    def hold(task):
        entered.set()
        assert release.wait(5)
        return AgentResult(status='completed')
    try:
        running = runtime.submit(first, hold)
        assert entered.wait(2)
        future = runtime.submit(queued, lambda _: AgentResult(status='completed', summary='kept'))
        assert not registry.remove_task(queued.task_id)
        for i in range(30):
            registry.begin_plan('s', (spec(f'new-{i}'),))
        assert registry.get(queued.task_id) is queued
        assert registry.get(first.task_id) is first
        release.set()
        assert running.result(timeout=3).status == 'completed'
        assert future.result(timeout=3).summary == 'kept'
        assert queued.status == 'completed'
    finally:
        release.set()
        runtime.shutdown(wait=True)
    assert not runtime._futures
    registry.begin_plan('s', (spec('next'),))
    assert len(registry.list()) <= 4


def test_new_plan_not_immediately_evicted_when_all_old_plans_running():
    registry = AgentRegistry(max_plans=4)
    for i in range(4):
        _, (task,) = registry.begin_plan('s', (spec(f'old-{i}'),))
        registry.transition(task.task_id, 'running')
    _, (new,) = registry.begin_plan('s', (spec('new'),))
    assert registry.get(new.task_id) is new


def test_crew_conductor_ack_must_preserve_orchestration_role():
    async def run():
        harness = overlay()
        state = {'expected_agent': 'custom', 'host_options': {'memory_mode': 'persistent',
            'orchestration_role': 'conductor', 'include_memory': True, 'side_read_only': False}}
        response = {'sessionId': 'sid', 'modes': {'currentModeId': 'custom', 'availableModes': [{'id': 'custom'}]},
            '_meta': {'kiro': {'byoSessionPolicy': {'version': 1, 'confirmed': True,
            'hostToolApprovalRequired': True, 'memoryMode': 'persistent', 'includeMemory': True,
            'sideReadOnly': False}}}}
        close = AsyncMock()
        with pytest.raises(RuntimeError, match='orchestration'):
            await harness.after_session_start(state, 'sid', response, send_request=AsyncMock(), close_session=close)
        close.assert_awaited_once()
        response['_meta']['kiro']['byoSessionPolicy']['orchestrationRole'] = 'conductor'
        close.reset_mock()
        await harness.after_session_start(state, 'sid', response, send_request=AsyncMock(), close_session=close)
        close.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('alias', ['crew', 'agent_crew', 'agentCrew', 'use_subagent'])
def test_crew_native_spawn_allowlist_alias_is_accepted(alias, monkeypatch):
    """Use the canonicalizer from the supplied Crew archive, not a BYO copy."""
    import os, sys, zipfile, types
    from test_crew_tools_settings_078 import extras
    archive = os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:
        pytest.skip('Crew archive not supplied')
    name = 'kiro_crew.platform.tools_settings_aliases'
    with zipfile.ZipFile(archive) as z:
        source = z.read('kiro_crew/platform/tools_settings_aliases.py').decode('utf-8-sig')
    module = types.ModuleType(name)
    exec(compile(source, name, 'exec'), module.__dict__)
    monkeypatch.setitem(sys.modules, name, module)
    assert extras({'tools': ['read'], 'toolsSettings': {alias: {'availableAgents': ['researcher']}}}).custom_agents
    with pytest.raises(RuntimeError, match='toolsSettings'):
        extras({'tools': ['read'], 'toolsSettings': {alias: {'availableAgents': ['researcher'], 'other': True}}})
    with pytest.raises(RuntimeError, match='toolsSettings'):
        extras({'tools': ['read'], 'toolsSettings': {alias: {'availableAgents': ['researcher']}, 'subagent': {'availableAgents': ['other']}}})

    with pytest.raises(RuntimeError, match='toolsSettings'):
        extras({'tools': ['read'], 'toolsSettings': {alias: {}, 'subagent': {'availableAgents': ['other']}}})


def test_failed_executor_admission_releases_registry_retention(monkeypatch):
    registry = AgentRegistry(max_plans=4)
    runtime = AgentRuntime(registry, max_workers=1)
    _, (task,) = registry.begin_plan('s', (spec('rejected'),))
    def reject(*args):
        raise RuntimeError('executor refused')
    monkeypatch.setattr(runtime._executor, 'submit', reject)
    try:
        with pytest.raises(RuntimeError, match='executor refused'):
            runtime.submit(task, lambda _: AgentResult(status='completed'))
        assert not registry._admitted
        assert registry.remove_task(task.task_id)
    finally:
        runtime.shutdown(wait=True)


def test_long_task_history_with_eight_workers_and_queued_cancellations():
    from concurrent.futures import ThreadPoolExecutor
    registry = AgentRegistry(max_plans=16)
    runtime = AgentRuntime(registry, max_workers=8)
    release = Event()
    _, tasks = registry.begin_plan('s', tuple(spec(f'active-{i}') for i in range(24)))
    try:
        futures = [runtime.submit(t, lambda _: (release.wait(10), AgentResult(status='completed'))[1]) for t in tasks]
        def churn(worker):
            for i in range(100):
                registry.begin_plan('s', (spec(f'plan-{worker}-{i}'),))
        with ThreadPoolExecutor(max_workers=4) as callers:
            list(callers.map(churn, range(4)))
        assert all(registry.get(t.task_id) is t for t in tasks)
        for t in tasks[8:]:
            assert runtime.cancel(t.task_id)
        release.set()
        for future in futures:
            if not future.cancelled():
                assert future.result(timeout=3).status in ('completed', 'cancelled')
    finally:
        release.set()
        runtime.shutdown(wait=True)
    assert not registry._admitted and not runtime._futures
    registry.begin_plan('s', (spec('last'),))
    assert len({t.plan_id for t in registry.list()}) <= 16
