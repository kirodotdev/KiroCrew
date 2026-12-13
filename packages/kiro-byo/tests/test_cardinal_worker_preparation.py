"""Don't construct model requests for fresh optional workers with no spendable rounds."""
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.agent_runtime import AgentRuntime, AgentSpec, ExecutionPlan, TaskProfile
from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.cardinal.cardinal_scheduler import observed_refusal_reason
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.providers.base import ChatTurn
from kiro_byo.runtime.turn_loop_types import _ProviderLoopState, MAX_PROVIDER_ROUNDS
from kiro_byo.runtime.turn_state import TurnPhase

@pytest.mark.parametrize('remaining,review,prepared,calls', [(0,False,0,0),(1,False,0,0),(2,True,0,0),(2,False,1,1),(3,False,2,2),(4,True,2,2)])
def test_no_preparation_for_exhausted_optional_worker_batch(remaining,review,prepared,calls,tmp_path,monkeypatch):
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    models=tuple(ModelSpec(provider_id='p',provider_name='p',model_id=m,name=m) for m in ('a','b'))
    provider=ProviderSpec(id='p',name='p',type='openai-compatible',base_url='https://p.invalid/v1',api_key='',models=models)
    session=Session('s','.','fixture'); server=AcpServer()
    session._kiro_agent_runtime=AgentRuntime(session.agent_registry,max_workers=1)
    state=_ProviderLoopState(provider,models[0],[],(provider,models[0],''),'','','','')
    state.turn_state.phase=TurnPhase.CONTINUE; state.relay_next_role='worker'
    state.provider_rounds_total=MAX_PROVIDER_ROUNDS-remaining
    specs=(AgentSpec('lead','lead',required=True),AgentSpec('worker','gather a',name='a',tool_policy='read_only'),AgentSpec('worker','gather b',name='b',tool_policy='read_only'))
    plan=ExecutionPlan(None,'fixture',None,(),TaskProfile(*(0.5,)*9),specs,max_agents=3,max_parallel=1)
    factory=CardinalSystem.optional_worker_batch_admission
    try:
        with patch.object(server,'_project_agent_state'),patch.object(server,'_runtime_event') as trace,patch.object(server,'_active_tools_for_turn',return_value=[]) as prep,patch.object(CardinalSystem,'route_workers',return_value=tuple(SimpleNamespace(provider=provider,model=m) for m in models)),patch.object(CardinalSystem,'optional_worker_batch_admission',side_effect=lambda s,st,tasks,required_review: factory(s,st,tasks,required_review=required_review or review)),patch.object(server,'_subagent_chat_completion_turn',return_value=ChatTurn('findings')) as invoke,patch('kiro_byo.secure_http.open_request',side_effect=AssertionError('unexpected network')):
            plan=server._begin_agent_plan(session,plan)
            assert server._run_planned_subagents_for_round(session,state,execution_plan=plan,routing_config=object(),routing_decision=SimpleNamespace(use_runtime_evidence=False),reasoning_profile=None,routing_signals=None,runtime_mode_context='')
        assert prep.call_count==prepared
        assert invoke.call_count==calls
        assert state.provider_rounds_total==MAX_PROVIDER_ROUNDS-remaining+calls
        receipts=[c.kwargs['data'] for c in trace.call_args_list if c.args[0]=='cardinal.scheduler.admission']
        assert len(receipts)==2-calls
        assert all(observed_refusal_reason(row) for row in receipts)
        assert all(row['budget_before']==row['budget_after'] for row in receipts)
        tasks=session.agent_registry.tasks_for_role(session.active_agent_plan_id,'worker')
        assert [task.status for task in tasks]==['completed']*calls+['failed']*(2-calls)
        assert state.relay_next_role=='lead'
    finally:
        server._shutdown_agent_runtime(session); server._executor.shutdown()

@pytest.mark.parametrize('condition',['normal','review','busy','foreign','consumed','resume','steered','cancel','crew','parent_cancel','ample'])
def test_early_refusal_is_not_a_lease_or_budget_debit(condition):
    from concurrent.futures import ThreadPoolExecutor
    from kiro_byo.cardinal.cardinal_budget import OptionalWorkerBatchAdmission
    from kiro_byo.runtime.turn_state import TurnState
    session=Session('s','.','fixture'); state=SimpleNamespace(turn_state=TurnState())
    _,tasks=session.agent_registry.begin_plan('s',tuple(AgentSpec('worker','gather',name=str(i),tool_policy='read_only') for i in range(3)))
    remaining=2 if condition in {'review','ample'} else 1
    for _ in range(MAX_PROVIDER_ROUNDS-remaining): state.turn_state.note_provider_round()
    batch=OptionalWorkerBatchAdmission(session,state,tasks[:2],required_review=condition=='review')
    task=tasks[0]
    if condition=='foreign': task=tasks[2]
    if condition=='consumed': batch.finish(task)
    if condition=='resume': task.generation=1
    if condition=='steered': task.continuation_count=1
    if condition=='cancel': task.cancel_event.set()
    if condition=='crew': session.crew_graph_owned_seen=True
    if condition=='parent_cancel': session.cancel_event.set()
    if condition=='busy':
        with ThreadPoolExecutor(max_workers=1) as pool:
            with session.state_lock:
                assert pool.submit(batch.initial_budget_refusal,task).result(timeout=1) is None
        result=None
    else: result=batch.initial_budget_refusal(task)
    if condition in {'normal','review'}:
        assert result is not None and not result.accepted
        assert observed_refusal_reason(result.evidence())
        assert result.remaining_after==remaining
        assert batch.initial_budget_refusal(task)==result
        assert batch.admit(task,'initial')[0] is False
    else: assert result is None
    assert state.turn_state.provider_rounds==MAX_PROVIDER_ROUNDS-remaining

@pytest.mark.parametrize('scenario', ['cooling','privacy','cancel','crew'])
def test_early_refusal_preserves_connection_and_control_precedence(scenario,tmp_path,monkeypatch):
    remaining,review,prepared,calls=1,False,0,0
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    models=tuple(ModelSpec(provider_id='p',provider_name='p',model_id=m,name=m) for m in ('a','b'))
    provider=ProviderSpec(id='p',name='p',type='openai-compatible',base_url='https://p.invalid/v1',api_key='',models=models)
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    session=Session('s','.','fixture'); server=AcpServer()
    if scenario=='privacy': session.host_options=CrewSessionOptions(memory_mode='incognito',crew_managed=True,confirmed=True)
    def health_read(*args,**kwargs):
        if scenario=='cancel': session.cancel_event.set()
        if scenario=='crew': session.crew_graph_owned_seen=True
        return 30.0
    session._kiro_agent_runtime=AgentRuntime(session.agent_registry,max_workers=1)
    state=_ProviderLoopState(provider,models[0],[],(provider,models[0],''),'','','','')
    state.turn_state.phase=TurnPhase.CONTINUE; state.relay_next_role='worker'
    state.provider_rounds_total=MAX_PROVIDER_ROUNDS-remaining
    specs=(AgentSpec('lead','lead',required=True),AgentSpec('worker','gather a',name='a',tool_policy='read_only'),AgentSpec('worker','gather b',name='b',tool_policy='read_only'))
    plan=ExecutionPlan(None,'fixture',None,(),TaskProfile(*(0.5,)*9),specs,max_agents=3,max_parallel=1)
    factory=CardinalSystem.optional_worker_batch_admission
    try:
        with patch.object(server,'_project_agent_state'),patch.object(server,'_runtime_event') as trace,patch.object(server,'_active_tools_for_turn',return_value=[]) as prep,patch.object(CardinalSystem,'route_workers',return_value=tuple(SimpleNamespace(provider=provider,model=m) for m in models)),patch.object(CardinalSystem,'optional_worker_batch_admission',side_effect=lambda s,st,tasks,required_review: factory(s,st,tasks,required_review=required_review or review)),patch.object(server,'_subagent_chat_completion_turn',return_value=ChatTurn('findings')) as invoke,patch('kiro_byo.runtime.subagent_execution.connection_health_for',return_value=SimpleNamespace(remaining=health_read)) as health,patch('kiro_byo.secure_http.open_request',side_effect=AssertionError('unexpected network')):
            plan=server._begin_agent_plan(session,plan)
            assert server._run_planned_subagents_for_round(session,state,execution_plan=plan,routing_config=object(),routing_decision=SimpleNamespace(use_runtime_evidence=True),reasoning_profile=None,routing_signals=None,runtime_mode_context='')
        assert prep.call_count==prepared
        assert invoke.call_count==calls
        assert state.provider_rounds_total==MAX_PROVIDER_ROUNDS-remaining+calls
        receipts=[c.kwargs['data'] for c in trace.call_args_list if c.args[0]=='cardinal.scheduler.admission']
        connection=[c.kwargs['data'] for c in trace.call_args_list if c.args[0]=='cardinal.scheduler.connection']
        tasks=session.agent_registry.tasks_for_role(session.active_agent_plan_id,'worker')
        if scenario=='privacy':
            health.assert_not_called()
            assert len(receipts)==2 and not connection
            assert [t.status for t in tasks]==['failed','failed']
        elif scenario=='cooling':
            assert not receipts and len(connection)==2
            assert [t.status for t in tasks]==['skipped','skipped']
        else:
            assert not receipts and not connection
            assert tasks[0].status==('cancelled' if scenario=='cancel' else 'failed')
        assert state.relay_next_role=='lead'
    finally:
        server._shutdown_agent_runtime(session); server._executor.shutdown()
