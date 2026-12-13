"""Stop waiting for a pristine retry when the authoritative budget cannot admit it."""
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.runtime.agent_runtime import AgentRuntime, AgentSpec, ExecutionPlan, TaskProfile
from kiro_byo.cardinal.system import CardinalSystem
from kiro_byo.config import ModelSpec, ProviderSpec
from kiro_byo.providers.base import ChatTurn, ProviderTransportError
from kiro_byo.runtime.turn_loop_types import _ProviderLoopState, MAX_PROVIDER_ROUNDS
from kiro_byo.runtime.turn_state import TurnPhase

@pytest.mark.parametrize('scenario,remaining,expected_calls,expected_wait', [
    ('exhausted',2,['a'],False),
    ('exhausted_review',3,['a'],False),
    ('during_wait',3,['a'],False),
    ('peer_priority',3,['a','b'],True),
    ('ample',4,['a','a','b'],True),
])
def test_retry_wait_uses_live_shared_budget(scenario,remaining,expected_calls,expected_wait,tmp_path,monkeypatch):
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    models=tuple(ModelSpec(provider_id='p',provider_name='p',model_id=m,name=m) for m in ('a','b'))
    provider=ProviderSpec(id='p',name='p',type='openai-compatible',base_url='https://p.invalid/v1',api_key='',models=models)
    session=Session('s','.','fixture'); server=AcpServer()
    session._kiro_agent_runtime=AgentRuntime(session.agent_registry,max_workers=1)
    state=_ProviderLoopState(provider,models[0],[],(provider,models[0],''),'','','','')
    state.turn_state.phase=TurnPhase.CONTINUE; state.relay_next_role='worker'
    state.provider_rounds_total=MAX_PROVIDER_ROUNDS-remaining
    specs=[AgentSpec('lead','lead',required=True),AgentSpec('worker','gather a',name='a',tool_policy='read_only'),AgentSpec('worker','gather b',name='b',tool_policy='read_only')]
    # Use a required review reserve through the actual batch factory; no invented plan wire fields.
    plan=ExecutionPlan(None,'fixture',None,(),TaskProfile(*(0.5,)*9),tuple(specs),max_agents=3,max_parallel=1)
    calls=[]; waits=[]
    def invoke(p,model_id,*args,**kwargs):
        calls.append(model_id)
        if len(calls)==1: raise ProviderTransportError('fixture')
        return ChatTurn('findings')
    def wait_to_retry(delay,interrupt,wait):
        initial=interrupt()
        if scenario=='during_wait':
            assert not initial
            assert CardinalSystem.reserve_provider_round(session,state,keep_for_lead=True)
        allowed=not interrupt(); waits.append(allowed)
        return allowed
    original=CardinalSystem.optional_worker_batch_admission
    def factory(s,st,tasks,*,required_review):
        return original(s,st,tasks,required_review=required_review or scenario=='exhausted_review')
    try:
        with patch.object(server,'_project_agent_state'),patch.object(server,'_runtime_event') as trace,patch.object(server,'_active_tools_for_turn',return_value=[]),patch.object(CardinalSystem,'route_workers',return_value=tuple(SimpleNamespace(provider=provider,model=m) for m in models)),patch.object(CardinalSystem,'optional_worker_batch_admission',side_effect=factory),patch.object(server,'_subagent_chat_completion_turn',side_effect=invoke),patch('kiro_byo.cardinal.recovery_policy.RecoveryPolicy.wait_to_retry',side_effect=wait_to_retry),patch('kiro_byo.secure_http.open_request',side_effect=AssertionError('unexpected network')):
            plan=server._begin_agent_plan(session,plan)
            assert server._run_planned_subagents_for_round(session,state,execution_plan=plan,routing_config=object(),routing_decision=SimpleNamespace(use_runtime_evidence=False),reasoning_profile=None,routing_signals=None,runtime_mode_context='')
        assert waits==[expected_wait]
        assert calls==expected_calls
        assert state.provider_rounds_total==MAX_PROVIDER_ROUNDS-remaining+len(calls)+int(scenario=='during_wait')
        assert state.relay_next_role=='lead'
    finally:
        server._shutdown_agent_runtime(session); server._executor.shutdown()


def test_optional_retry_probe_never_waits_on_busy_session_lock():
    from concurrent.futures import ThreadPoolExecutor
    from kiro_byo.cardinal.cardinal_budget import OptionalWorkerBatchAdmission
    from kiro_byo.runtime.turn_state import TurnState
    session=Session('s','.','fixture'); state=SimpleNamespace(turn_state=TurnState())
    _,tasks=session.agent_registry.begin_plan('s',(AgentSpec('worker','gather',tool_policy='read_only'),))
    for _ in range(MAX_PROVIDER_ROUNDS-1): state.turn_state.note_provider_round()
    batch=OptionalWorkerBatchAdmission(session,state,tasks,required_review=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with session.state_lock:
            future=pool.submit(batch.retry_budget_exhausted,tasks[0])
            assert future.result(timeout=1) is False
    assert batch.retry_budget_exhausted(tasks[0]) is True
    assert state.turn_state.provider_rounds==MAX_PROVIDER_ROUNDS-1
