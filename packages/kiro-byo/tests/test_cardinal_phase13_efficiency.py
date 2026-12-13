"""Lean hot-path regressions: preserve authorization, ranking and token budgets."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kiro_byo.cardinal import form_decision as fd, mode_router, routing_signals
from kiro_byo.runtime import mcp_client
from kiro_byo.runtime.mcp_client import McpManager


def test_selected_form_offers_do_not_recompute_task_or_affinity(monkeypatch):
    policy = SimpleNamespace(id='multi')
    pack = SimpleNamespace(id='tiga', enabled=True, policies=(policy,))
    monkeypatch.setattr(fd, 'load_policy_packs', lambda: (pack,))
    monkeypatch.setattr(mode_router, 'infer_tools_required', Mock(side_effect=AssertionError('already routed')))
    provider = SimpleNamespace(id='p')
    model = SimpleNamespace(model_id='m')
    row = SimpleNamespace(provider=provider, model=model)
    initial = SimpleNamespace(pack='tiga', policy='multi', provider=provider, model=model,
                              execution_fallbacks=(row,), selection_source='local', signals=SimpleNamespace(has_image=True))
    config = SimpleNamespace(mode_pack='tiga', exploration_enabled=False)
    cardinal = SimpleNamespace(route=Mock(side_effect=AssertionError('must not reroute')))
    shortlist = Mock(return_value=['offer'])
    monkeypatch.setattr(fd, '_shortlist', shortlist)
    result = fd.collect_offers(cardinal, config, SimpleNamespace(), initial, 'prompt', [], False, [])
    assert result == ['offer']
    assert shortlist.call_args.args[0] == [(initial, policy, [row])]
    assert shortlist.call_args.args[2] is True  # retained image survives offer collection
    cardinal.route.assert_not_called()


def test_mcp_search_shares_one_discovery_wait_budget(monkeypatch):
    m = McpManager([], share_catalog=False)
    m.servers['kirocrew-core'] = object()
    m._ready_event.clear()
    clock = [100.0]
    monkeypatch.setattr(mcp_client.time, 'perf_counter', lambda: clock[0])
    monkeypatch.setattr(m, 'catalog_ready', lambda: False)
    monkeypatch.setattr(m, 'start_background', Mock())
    def discovery(timeout):
        assert timeout == pytest.approx(10)
        clock[0] += 7
        return False
    monkeypatch.setattr(m, 'wait_for_catalog', discovery)
    waits = []
    def wait(timeout):
        waits.append(timeout)
        clock[0] += timeout
        return False
    monkeypatch.setattr(m._ready_event, 'wait', wait)
    rows, waited = m.search_tools('read', timeout=10, verified_only=True)
    assert rows == []
    assert waits == [pytest.approx(3)]
    assert waited == pytest.approx(10000)


def test_empty_mcp_search_does_not_wait_or_start_discovery(monkeypatch):
    m = McpManager([], share_catalog=False)
    monkeypatch.setattr(m, 'catalog_ready', Mock(return_value=False))
    monkeypatch.setattr(m, 'wait_for_catalog', Mock(side_effect=AssertionError('empty query cannot discover')))
    rows, waited = m.search_tools('  ', verified_only=True)
    assert rows == [] and waited == 0
    m.catalog_ready.assert_not_called()


def test_context_signals_do_not_materialize_non_conversation_text(monkeypatch):
    history = [{'role': 'system', 'content': [{'type':'text','text':'private instructions'}]},
               {'role':'tool','content':[{'type':'text','text':'large tool output'}]},
               {'role':'assistant','content':'answer'}, {'role':'user','content':'question'}]
    expected = routing_signals.build_signals('next', history, has_image=False)
    original = routing_signals._message_text
    texts = []
    def read(value):
        texts.append(value)
        return original(value)
    monkeypatch.setattr(routing_signals, '_message_text', read)
    actual = routing_signals.build_signals('next', history, has_image=False)
    assert actual == expected  # retains all wire tokens, including private/tool rows
    assert texts == ['answer','question']


def test_specialist_intent_reuses_permitted_matches(tmp_path, monkeypatch):
    from test_096_shared_specialist_discovery import _native_session
    from kiro_byo.agent_projection import AgentProjection
    session, runner, _ = _native_session(tmp_path, monkeypatch)
    original = mode_router.requested_specialist_tools
    calls = []
    def observe(prompt, *, tools):
        calls.append(tools)
        return original(prompt, tools=tools)
    monkeypatch.setattr(mode_router, 'requested_specialist_tools', observe)
    try:
        runner._prepare_native_tool_intents(session, 'Generate audio')
        assert session.active_native_specialists == {'synthesize_speech'}
        assert len(calls) == 2
        calls.clear()
        session.agent = AgentProjection(agent_id='restricted', tools_declared=True, tools=('read',))
        runner._prepare_native_tool_intents(session, 'Generate audio')
        assert session.active_native_specialists == set()
        assert session.specialist_visibility['permitted'] == []
        assert len(calls) == 2
    finally:
        session.native.close()


def test_cancelled_child_waiting_for_parallel_slot_never_enters_runner(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from kiro_byo.runtime.agent_runtime import AgentRegistry, AgentRuntime, AgentSpec, AgentResult
    registry = AgentRegistry()
    _, (first, second) = registry.begin_plan('s', (
        AgentSpec(role='worker', name='first', objective='hold slot'),
        AgentSpec(role='worker', name='second', objective='must not run')))
    runtime = AgentRuntime(registry, max_workers=2)
    first_entered, second_started, release = Event(), Event(), Event()
    invoked = []
    transition = registry.transition
    def observe(task_id, status, **kwargs):
        result = transition(task_id, status, **kwargs)
        if task_id == second.task_id and status == 'running':
            second_started.set()
        return result
    monkeypatch.setattr(registry, 'transition', observe)
    submit = runtime.submit
    def ordered_submit(task, runner, **kwargs):
        future = submit(task, runner, **kwargs)
        if task is first:
            assert first_entered.wait(3)
        return future
    monkeypatch.setattr(runtime, 'submit', ordered_submit)
    def runner(task):
        invoked.append(task.task_id)
        if task is first:
            first_entered.set()
            assert release.wait(3)
        return AgentResult(status='completed')
    try:
        with ThreadPoolExecutor(max_workers=1) as coordinator:
            group = coordinator.submit(runtime.run_group, (first, second), runner, max_parallel=1)
            try:
                assert second_started.wait(3)
                assert runtime.cancel(second.task_id)
            finally:
                release.set()
            results = group.result(timeout=5)
        assert [result.status for _, result in results] == ['completed', 'cancelled']
        assert invoked == [first.task_id]
    finally:
        release.set()
        runtime.shutdown(wait=True)
