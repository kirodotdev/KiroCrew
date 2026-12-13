"""A bounded uncovered-task preference, not forced diversity or quality evidence."""
from dataclasses import replace

import pytest

from kiro_byo.cardinal import mode_router as router
from test_121_seven_form_interactions import _packs, _config

FORMS = [(p, f.id) for p, pack in _packs().items() for f in pack.policies]


def fixture():
    config = _config()
    base = config.providers[0].models[0]
    def model(mid, task, **changes):
        return replace(base, model_id=mid, name=mid, task_types=('agent_chat', task),
                       routing_tiers=('fast', 'strong'), **changes)
    lead = model('lead', 'code_generation')
    duplicate = model('a-code', 'code_generation')
    translator = model('b-translation', 'translation_summarization')
    extractor = model('c-extraction', 'information_extraction')
    p = replace(config.providers[0], models=(lead, duplicate, translator, extractor))
    signals = replace(router.build_signals('Inspect code, translate and extract data', [], has_image=False,
                                           tools_available=True, tools_required=True), risk=.8)
    assert set(signals.task_intents) >= {'code_generation', 'translation_summarization', 'information_extraction'}
    return replace(config, providers=(p,)), p, lead, signals


@pytest.mark.parametrize('pack,form', FORMS)
def test_existing_task_bonus_prefers_uncovered_declared_intents(pack, form):
    cfg, p, lead, signals = fixture()
    policy = _packs()[pack].policy(form).execution
    args = dict(leader_provider=p, leader_model=lead, count=3, use_runtime_evidence=False)
    original = router.route_collaboration_group(cfg, policy, signals, **args)
    assert original[0].model.model_id == 'a-code'
    rows = router.route_collaboration_group(cfg, policy, signals, prefer_complementary=True, **args)
    assert [r.model.model_id for r in rows] == ['b-translation','c-extraction','a-code']
    assert any('uncovered' in reason for reason in rows[0].reasons)
    assert len({r.model.model_id for r in rows}) == 3


@pytest.mark.parametrize('scenario', ['single', 'no_eligible_complement', 'stronger_duplicate', 'no_remaining'])
def test_no_forced_diversity_or_qualification_bypass(scenario):
    cfg,p,lead,signals = fixture()
    if scenario == 'single':
        signals = replace(signals, task_intents=('code_generation',))
    elif scenario == 'no_eligible_complement':
        p = replace(p, models=(*p.models[:2], *(replace(m, agent_candidate=False, tool_use=False) for m in p.models[2:])))
    elif scenario == 'stronger_duplicate':
        p = replace(p, models=(lead,replace(p.models[1], routing_quality=1.,routing_speed=1.,routing_economy=1.,routing_source='manual',routing_confidence='high'),*p.models[2:]))
    elif scenario == 'no_remaining':
        lead = replace(lead, task_types=('agent_chat', *signals.task_intents))
        p = replace(p, models=(lead,*p.models[1:]))
    cfg = replace(cfg, providers=(p,))
    policy = _packs()['tiga'].policy('multi').execution
    args = dict(leader_provider=p,leader_model=lead,count=1,use_runtime_evidence=False)
    old = router.route_collaboration_group(cfg,policy,signals,**args)
    new = router.route_collaboration_group(cfg,policy,signals,prefer_complementary=True,**args)
    assert new[0].model.model_id == old[0].model.model_id == 'a-code'


def test_existing_discovery_decision_is_not_overridden(monkeypatch):
    cfg,p,lead,signals = fixture()
    monkeypatch.setattr(router,'_worker_discovery_choice',lambda rows,*a,**kw: rows[0])
    rows = router.route_collaboration_group(replace(cfg, exploration_enabled=True),_packs()['tiga'].policy('glitter').execution,signals,
        leader_provider=p,leader_model=lead,count=1,use_runtime_evidence=False,prefer_complementary=True)
    assert rows[0].model.model_id == 'a-code'


@pytest.mark.parametrize('scenario', ['fresh','legacy','pending','cancel','crew'])
def test_cardinal_placement_scope(scenario, monkeypatch, tmp_path):
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.cardinal.system import CardinalSystem
    cfg,p,lead,signals = fixture()
    monkeypatch.setattr(router,'get_policy_pack',_packs().get)
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    decision = router.route_model(replace(cfg,providers=(replace(p,models=(lead,)),)),pack='tiga',policy='multi',
        prompt='Inspect code, translate and extract data', history=[],has_image=False,
        tools_available=True,tools_required=True,use_runtime_evidence=False)
    session = Session('s','.','fixture')
    if scenario == 'pending': session.host_options_pending = True
    if scenario == 'cancel': session.cancel_event.set()
    if scenario == 'crew': session.crew_graph_owned_seen = True
    rows = CardinalSystem.route_workers(session,cfg,decision,signals,leader_provider=p,leader_model=lead,
                                      count=1,prefer_available=scenario != 'legacy')
    assert rows[0].model.model_id == ('b-translation' if scenario == 'fresh' else 'a-code')


def test_actual_worker_binding_and_budget(monkeypatch,tmp_path):
    from unittest.mock import patch
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.runtime.agent_runtime import AgentSpec, ExecutionPlan, TaskProfile
    from kiro_byo.providers.base import ChatTurn
    from kiro_byo.runtime.turn_loop_types import _ProviderLoopState, MAX_PROVIDER_ROUNDS
    from kiro_byo.runtime.turn_state import TurnPhase
    cfg,p,lead,signals = fixture()
    monkeypatch.setattr(router,'get_policy_pack',_packs().get)
    monkeypatch.setenv('KIRO_BYO_HOME',str(tmp_path))
    decision = router.route_model(replace(cfg,providers=(replace(p,models=(lead,)),)),pack='tiga',policy='multi',
        prompt='Inspect code, translate and extract data',history=[],has_image=False,
        tools_available=True,tools_required=True,use_runtime_evidence=False)
    session = Session('s','.','fixture'); server = AcpServer()
    state = _ProviderLoopState(p,lead,[],(p,lead,''),'','','','')
    state.turn_state.phase=TurnPhase.CONTINUE; state.relay_next_role='worker'
    state.provider_rounds_total = MAX_PROVIDER_ROUNDS - 3
    plan = ExecutionPlan(None,'fixture',None,(),TaskProfile(*(.5,)*9),(
        AgentSpec('lead','lead',required=True),AgentSpec('worker','gather',name='w1',tool_policy='read_only'),
        AgentSpec('worker','inspect',name='w2',tool_policy='read_only')),max_agents=3,max_parallel=2)
    try:
        with patch.object(server,'_project_agent_state'),patch.object(server,'_runtime_event'),patch.object(server,'_active_tools_for_turn',return_value=[]),patch.object(server,'_subagent_chat_completion_turn',return_value=ChatTurn('findings')) as invoke,patch('kiro_byo.secure_http.open_request',side_effect=AssertionError('unexpected network')):
            plan = server._begin_agent_plan(session,plan)
            assert server._run_planned_subagents_for_round(session,state,execution_plan=plan,routing_config=cfg,
                routing_decision=decision,reasoning_profile=None,routing_signals=signals,runtime_mode_context='')
        tasks=session.agent_registry.tasks_for_role(session.active_agent_plan_id,'worker')
        assert [t.model_id for t in tasks] == ['b-translation','c-extraction']
        assert all(t.status=='completed' for t in tasks)
        assert invoke.call_count == 2
        assert state.provider_rounds_total == MAX_PROVIDER_ROUNDS - 1
    finally:
        server._shutdown_agent_runtime(session);server._executor.shutdown()


def test_relay_preserves_local_task_intents_and_profile(monkeypatch):
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.acp.acp_session_state import Session
    _,_,_,base=fixture()
    session=Session('s','.','fixture')
    monkeypatch.setattr(AcpServer,'_relay_subtask_snapshot',staticmethod(lambda messages: ('translate and extract data',2,12000)))
    result=AcpServer._relay_subtask_signals(session,base)
    assert {'translation_summarization','information_extraction'} <= set(result.task_intents)
    assert 'code_generation' not in result.task_intents
    assert result.task_profile=='tool'
    assert result.tools_required == base.tools_available
