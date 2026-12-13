"""Regression checks for shared Hybrid execution, without real provider calls."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.agent_runtime import AgentSpec
from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.providers.base import ChatTurn, ToolCall, ProviderTransportError
from kiro_byo.runtime.turn_loop_types import MAX_PROVIDER_ROUNDS, _ProviderLoopState, _ProviderRoundContext, _LoopDirective
from kiro_byo.runtime.turn_state import TurnPhase


@pytest.fixture
def runtime():
    model = ModelSpec(provider_id='p', provider_name='fixture', model_id='m', name='M')
    provider = ProviderSpec(id='p', name='fixture', type='openai-compatible', base_url='https://fixture.invalid/v1', api_key='', models=(model,))
    session = Session('s', '.', 'fixture')
    _, (task,) = session.agent_registry.begin_plan('s', (AgentSpec(role='worker', objective='Gather', max_turns=2),))
    server = AcpServer()
    try:
        with patch.object(server, '_runtime_event'), patch.object(server, '_active_tools_for_turn', return_value=[]):
            yield server, session, task, provider, model
    finally:
        server._executor.shutdown()


def run_child(runtime):
    server, session, task, provider, model = runtime
    return server._run_isolated_subagent(session, task, provider, model, reasoning_profile=None, reasoning_signals=None, runtime_mode_context='')


def test_child_native_context_is_branch_local_across_tool_rounds(runtime):
    server, session, task, provider, model = runtime
    raw = {'provider_id': 'p', 'transport': provider.type, 'data': {'message': {'role': 'assistant', 'reasoning_content': 'opaque'}}}
    main = CardinalSystem.scope_provider_context(raw, provider, model)
    history = [{'role': 'assistant', 'content': 'parent text', '_kiro_provider_context': main}]
    session.agent_registry.attach_context(task.task_id, history)
    first = ChatTurn('child partial', (ToolCall('x', 'not_offered', '{}'),), provider_context=raw)
    with patch.object(server, '_subagent_chat_completion_turn', side_effect=[first, ChatTurn('done')]) as invoke:
        result = run_child(runtime)
    assert result.status == 'completed'
    first_wire, second_wire = [call.args[2] for call in invoke.call_args_list]
    assert any(row.get('content') == 'parent text' for row in first_wire)
    assert not any('_kiro_provider_context' in row for row in first_wire)
    own = [row['_kiro_provider_context'] for row in second_wire if row.get('_kiro_provider_context')]
    assert len(own) == 1 and own[0]['branch'] == f'agent:{task.task_id}'
    assert history[0]['_kiro_provider_context'] == main
    assert not any('_kiro_provider_context' in row for row in CardinalSystem.messages_for_provider(second_wire, provider, model))


@pytest.mark.parametrize('callback', ['on_text', 'on_reasoning'])
def test_child_partial_stream_is_not_retried(runtime, callback):
    server, *_ = runtime
    def broken(*args, **kwargs):
        (args[3] if callback == 'on_text' else kwargs[callback])('partial')
        raise ProviderTransportError('fixture failure')
    with patch.object(server, '_subagent_chat_completion_turn', side_effect=broken) as invoke:
        result = run_child(runtime)
    assert result.status == 'failed'
    assert invoke.call_count == result.usage['provider_rounds'] == 1


def test_child_cancelled_after_provider_result_is_not_completed(runtime):
    server, session, *_ = runtime
    def done(*args, **kwargs):
        session.cancel_event.set()
        return ChatTurn('late result')
    with patch.object(server, '_subagent_chat_completion_turn', side_effect=done):
        result = run_child(runtime)
    assert result.status == 'cancelled'
    assert result.usage['provider_rounds'] == 1


def test_legacy_relay_keeps_last_provider_round_for_lead(runtime):
    server, session, _, provider, model = runtime
    state = _ProviderLoopState(provider, model, [], (provider, model, ''), '', '', '', '')
    state.relay_next_role = 'worker'
    state.step = 5
    state.turn_state.phase = TurnPhase.CONTINUE
    state.provider_rounds_total = MAX_PROVIDER_ROUNDS - 1
    ctx = _ProviderRoundContext(provider=provider, model=model, role='worker', stage='gathering', effort='', thinking='', reasoning_signals=None, tools=[], replan_notice='')
    with patch.object(server, '_cardinal', return_value=SimpleNamespace(reserve_provider_round=CardinalSystem.reserve_provider_round, invoke_provider=__import__('unittest.mock', fromlist=['Mock']).Mock(return_value=SimpleNamespace(elapsed_ms=0, turn=ChatTurn('wrong'))))) as c:
        directive, outcome = server._invoke_provider_loop_round(1, 's', session, state, ctx, history_start=0, t_prompt=0, routing_decision=None, runtime_mode_context='')
        c.return_value.invoke_provider.assert_not_called()
    assert directive is _LoopDirective.WORKER_FAILED_HAND_BACK and outcome is None
    assert state.relay is None and state.relay_next_role == 'lead'
    assert state.provider_rounds_total == MAX_PROVIDER_ROUNDS - 1
    assert CardinalSystem.reserve_provider_round(session, state)


@pytest.mark.parametrize('offered,tool_use,expected', [(False, True, 0), (True, False, 0), (True, True, 1)])
def test_child_dispatch_requires_current_offer_and_model_capability(runtime, offered, tool_use, expected):
    from dataclasses import replace
    from unittest.mock import Mock
    server, session, task, provider, model = runtime
    model = replace(model, tool_use=tool_use)
    session.native = Mock()
    session.native.has_tool.return_value = True
    session.native.capability_for.return_value = "fs_read"
    catalogue = [{'type': 'function', 'function': {'name': 'read_file', 'parameters': {}}}] if offered else []
    turns = [ChatTurn('', (ToolCall('call1', 'read_file', '{}'),)), ChatTurn('done')]
    with patch.object(server, '_active_tools_for_turn', return_value=catalogue), patch.object(server, '_relay_gathering_tool', return_value=True), patch.object(server, '_subagent_chat_completion_turn', side_effect=turns) as invoke, patch.object(server, '_execute_native_tool', return_value=('result', 0, 'success')) as execute:
        result = server._run_isolated_subagent(session, task, provider, model, reasoning_profile=None, reasoning_signals=None, runtime_mode_context='')
    assert result.status == 'completed'
    assert execute.call_count == expected
    assert bool(invoke.call_args_list[0].kwargs['tools']) == bool(expected)


def test_child_stops_second_tool_when_crew_takes_ownership(runtime):
    from unittest.mock import Mock
    server, session, task, provider, model = runtime
    session.native = Mock()
    session.native.has_tool.return_value = True
    session.native.capability_for.return_value = "fs_read"
    def first_tool(*args):
        session.crew_graph_owned_seen = True
        return 'result', 0, 'success'
    catalogue = [{'type': 'function', 'function': {'name': 'read_file', 'parameters': {}}}]
    turn = ChatTurn('', (ToolCall('a', 'read_file', '{}'), ToolCall('b', 'read_file', '{}')))
    with patch.object(server, '_active_tools_for_turn', return_value=catalogue), patch.object(server, '_relay_gathering_tool', return_value=True), patch.object(server, '_subagent_chat_completion_turn', return_value=turn) as invoke, patch.object(server, '_execute_native_tool', side_effect=first_tool) as execute:
        result = run_child(runtime)
    assert result.status == 'failed'
    assert invoke.call_count == execute.call_count == 1


def test_child_cancelled_on_final_tool_round_is_not_failed(runtime):
    from dataclasses import replace
    from unittest.mock import Mock
    server, session, task, provider, model = runtime
    task.spec = replace(task.spec, max_turns=1)
    session.native = Mock()
    session.native.has_tool.return_value = True
    session.native.capability_for.return_value = "fs_read"
    catalogue = [{'type': 'function', 'function': {'name': 'read_file', 'parameters': {}}}]
    turn = ChatTurn('', (ToolCall('a', 'read_file', '{}'),))
    with patch.object(server, '_active_tools_for_turn', return_value=catalogue), patch.object(server, '_relay_gathering_tool', return_value=True), patch.object(server, '_subagent_chat_completion_turn', return_value=turn), patch.object(server, '_execute_native_tool', return_value=('stopped', 0, 'cancelled')):
        result = run_child(runtime)
    assert result.status == 'cancelled'
    assert result.usage['provider_rounds'] == 1


@pytest.mark.parametrize('locked,expected', [(True, 'high'), (False, 'low')])
def test_child_reasoning_inherits_explicit_effort_only(runtime, locked, expected):
    from dataclasses import replace
    server, session, task, provider, model = runtime
    model = replace(model, reasoning_supported=True, reasoning_can_disable=False,
                    effort_supported_levels=('low', 'high'), effort_default_level='low')
    session.effort, session.effort_user_set = 'high', locked
    profile = SimpleNamespace(thinking='prefer_on', effort='lowest')
    with patch.object(server, '_subagent_chat_completion_turn', return_value=ChatTurn('done')) as invoke:
        result = server._run_isolated_subagent(session, task, provider, model,
            reasoning_profile=profile, reasoning_signals=None, runtime_mode_context='')
    assert result.status == 'completed'
    assert invoke.call_args.kwargs['reasoning_effort'] == expected


@pytest.mark.parametrize('preference,expected', [('auto', ''), ('off', 'off')])
def test_child_reasoning_uses_same_soft_wire_contract_as_lead(runtime, preference, expected):
    from dataclasses import replace
    server, session, task, provider, model = runtime
    model = replace(model, reasoning_supported=True, reasoning_can_disable=True,
                    thinking_preference=preference, reasoning_disable_value='')
    profile = SimpleNamespace(thinking='prefer_off', effort='inherit')
    with patch.object(server, '_subagent_chat_completion_turn', return_value=ChatTurn('done')) as invoke:
        result = server._run_isolated_subagent(session, task, provider, model,
            reasoning_profile=profile, reasoning_signals=None, runtime_mode_context='')
    assert result.status == 'completed'
    assert invoke.call_args.kwargs['thinking_mode'] == expected


def test_isolated_writer_is_not_scored_as_gathering(runtime, tmp_path):
    from dataclasses import replace
    server, session, task, provider, model = runtime
    model = replace(model, reasoning_supported=True, reasoning_can_disable=False,
                    effort_supported_levels=('low', 'medium', 'high'), effort_default_level='low')
    task.spec = replace(task.spec, tool_policy='isolated_write')
    task.workspace_path = str(tmp_path)
    profile = SimpleNamespace(thinking='prefer_on', effort='adaptive_per_call')
    signals = SimpleNamespace(complexity=.65)
    with patch.object(server, '_subagent_chat_completion_turn', return_value=ChatTurn('done')) as invoke:
        result = server._run_isolated_subagent(session, task, provider, model,
            reasoning_profile=profile, reasoning_signals=signals, runtime_mode_context='')
    assert result.status == 'completed'
    assert invoke.call_args.kwargs['reasoning_effort'] == 'high'


@pytest.mark.parametrize('case,expected', [
    ('adaptive', ['medium', 'high']),
    ('locked', ['medium', 'medium']),
    ('static', ['medium', 'medium']),
    ('opaque', ['medium', 'medium']),
    ('required', ['medium', 'medium']),
    ('unoffered', ['medium', 'medium']),
    ('interrupted', ['medium', 'medium']),
    ('native_transport', ['medium', 'medium']),
    ('steering', ['medium', 'medium']),
    ('mixed', ['medium', 'medium']),
    ('pending', ['medium', 'medium']),
    ('continuation', ['medium', 'medium']),
    ('malformed_context', ['medium', 'medium']),
    ('off_lock', [None, None]),
    ('adaptive_thinking', ['medium', 'high']),
    ('adaptive_failed', ['medium', 'high']),
    ('negotiated_unchanged', ['medium', 'medium']),
])
def test_worker_effort_tracks_complete_stateless_tool_bundle(runtime, case, expected, monkeypatch):
    from dataclasses import replace
    from unittest.mock import Mock
    server, session, task, provider, model = runtime
    task.spec = replace(task.spec, tool_policy='read_only', required=case=='required')
    model = replace(model, reasoning_supported=True, reasoning_can_disable=case=='off_lock',
                    thinking_preference='off' if case=='off_lock' else 'auto',
                    reasoning_disable_value='none' if case=='off_lock' else '',
                    effort_supported_levels=('low', 'medium', 'high'), effort_default_level='medium',
                    transport='anthropic-messages' if case=='native_transport' else '')
    session.effort, session.effort_user_set = 'medium', case=='locked'
    session.native = Mock()
    session.native.has_tool.return_value = True
    session.native.capability_for.return_value = "fs_read"
    profile = SimpleNamespace(thinking='adaptive_per_call' if case=='adaptive_thinking' else 'prefer_on',
                              effort='inherit' if case=='static' else 'adaptive_per_call')
    signals = SimpleNamespace(complexity=.8)
    catalogue = [{'type':'function','function':{'name':'read','parameters':{}}}]
    raw = {'provider_id':provider.id,'transport':provider.type,'data':{'message':{'role':'assistant'}}} if case=='opaque' else None
    if case=='malformed_context': raw = {'unexpected': 'data'}
    calls = (ToolCall('a', 'unoffered' if case=='unoffered' else 'read', '{}'),)
    if case=='mixed': calls += (ToolCall('b','unoffered','{}'),)
    first = ChatTurn('', calls, provider_context=raw)
    def tool(*args):
        if case=='steering': session.steer_event.set()
        if case=='pending': session.host_options_pending = True
        if case=='continuation': session.agent_registry.send_message(task.task_id, 'next')
        return 'fixture response', .1, 'steered' if case=='interrupted' else ''
    if case == 'negotiated_unchanged':
        monkeypatch.setattr(server, '_negotiate_round_reasoning',
                            lambda *args, **kwargs: ('on', 'medium'))
    second = ProviderTransportError('fixture failure') if case == 'adaptive_failed' else ChatTurn('done')
    with patch.object(server, '_runtime_event') as trace, patch.object(server, '_active_tools_for_turn', return_value=catalogue), patch.object(server, '_relay_gathering_tool', return_value=True), patch.object(server, '_subagent_chat_completion_turn', side_effect=[first, second]) as invoke, patch.object(server, '_execute_native_tool', side_effect=tool):
        result = server._run_isolated_subagent(session, task, provider, model, reasoning_profile=profile, reasoning_signals=signals, runtime_mode_context='')
    assert result.status == ('failed' if case == 'adaptive_failed' else 'completed')
    assert result.usage['provider_rounds'] == 2
    assert [c.kwargs['reasoning_effort'] for c in invoke.call_args_list] == expected
    expected_thinking = 'off' if case=='off_lock' else 'on'
    assert [c.kwargs['thinking_mode'] for c in invoke.call_args_list] == [expected_thinking]*2
    # Check the real installed generic codec, not only the Python call argument.
    if case!='native_transport':
        from kiro_byo.providers.openai_compatible import _body
        wire = [_body(c.args[0], c.args[1], c.args[2], model=model,
                      thinking_mode=c.kwargs['thinking_mode'], reasoning_effort=c.kwargs['reasoning_effort'],
                      tools=c.kwargs['tools']) for c in invoke.call_args_list]
        assert [b.get('reasoning_effort') for b in wire] == (['none']*2 if case=='off_lock' else expected)
    assert [c.args[1] for c in invoke.call_args_list] == [model.model_id]*2
    completed = [c.kwargs['data'] for c in trace.call_args_list if c.args[0]=='agent.subagent.provider_completed']
    assert [c.get('reasoning_adjusted', False) for c in completed] == (
        [False] if case == 'adaptive_failed' else [False, case in {'adaptive','adaptive_thinking'}])
    started = [c.kwargs['data'] for c in trace.call_args_list if c.args[0]=='agent.subagent.provider_started']
    assert [c.get('reasoning_adjusted', False) for c in started] == [False, case in {'adaptive','adaptive_thinking','adaptive_failed'}]
    if case in {'adaptive', 'adaptive_thinking'}:
        assert completed[1]['attempt'] == started[1]['attempt'] == 1


