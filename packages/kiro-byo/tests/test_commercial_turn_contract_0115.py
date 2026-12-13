from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.host.crew_workload import commercial_turn_purpose
from kiro_byo import provider_products
from kiro_byo.provider_products import commercial_execution_rejection
from kiro_byo.providers.admission import admitted_dispatch, registry_admission
from kiro_byo.providers.base import ProviderError
from kiro_byo.resource_contracts import ProviderSpec
from kiro_byo.cardinal import form_decision


@pytest.fixture(autouse=True)
def enforce_commercial_scope(monkeypatch):
    monkeypatch.setattr(provider_products, "COMMERCIAL_SCOPE_ENFORCED", True)


def session(channel='dashboard', **kw):
    return SimpleNamespace(host_options=CrewSessionOptions(crew_managed=True, confirmed=True, attribution_channel=channel), active_workload='chat', **kw)


@pytest.fixture(params=[('https://token-plan-cn.xiaomimimo.com/v1','tp-fixture'), ('https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1','sk-sp-fixture')])
def plan(request):
    return ProviderSpec('plan','Plan','openai-compatible',*request.param,())


@pytest.mark.parametrize('channel', ['dashboard','thread','cli'])
def test_confirmed_foreground_crosses_real_registry_guard(plan, channel):
    purpose=commercial_turn_purpose(session(channel))
    assert purpose == 'interactive_agent'
    with admitted_dispatch(plan,purpose=purpose), registry_admission(plan):
        pass


@pytest.mark.parametrize('channel', ['', 'background','cron','heartbeat','side','subagent','taskrunner','workflow','workflow_pool','workflow_author','consolidation','secretary'])
def test_other_channels_remain_denied(plan,channel):
    with admitted_dispatch(plan,purpose=commercial_turn_purpose(session(channel))), pytest.raises(ProviderError,match='interactive agent workload'):
        with registry_admission(plan):
            pytest.fail('unauthorized dispatch')


@pytest.mark.parametrize('veto', ['unconfirmed','pending','utility','lite','knowledge','worker','role','side','link','workload'])
def test_foreground_channel_cannot_override_independent_vetoes(plan,veto):
    s=session(); role='lead'
    if veto=='unconfirmed': s.host_options=replace(s.host_options,confirmed=False)
    elif veto=='pending': s.host_options_pending=True
    elif veto=='utility': s.active_utility_purpose='chat_title'
    elif veto=='lite': s.agent=SimpleNamespace(agent_id='kirocrew-lite')
    elif veto=='knowledge': s.agent=SimpleNamespace(agent_id='kirocrew-knowledge')
    elif veto=='worker': role='worker'
    elif veto=='role': s.host_options=replace(s.host_options,orchestration_role='worker')
    elif veto=='side': s.host_options=replace(s.host_options,side_read_only=True)
    elif veto=='link': s.host_work_link={'taskId':'t','role':'worker'}
    elif veto=='workload': s.active_workload='background'
    assert commercial_execution_rejection(plan,commercial_turn_purpose(s,role=role))


def test_detached_judge_uses_local_decision_without_attempt(plan, monkeypatch):
    initial=object(); audit={}; server=Mock(); server._interrupt_requested.return_value=False
    monkeypatch.setattr(form_decision,'_judge',lambda config: (plan,SimpleNamespace(model_id='fixture')))
    result=form_decision.decide(server,object(),session('background'),initial,'hello',[],False,[],audit=audit)
    assert result is initial
    assert audit['status']=='skipped' and audit['reason']=='decision_commercial_scope'
    assert audit['attempted'] is False


def test_live_exact_endpoint_facts_register_but_seed_and_alias_do_not(plan):
    from kiro_byo.models.discovery import DiscoveredModel
    from kiro_byo.models.model_metadata_sources import enrich_endpoint_models
    model=DiscoveredModel('fixture','Fixture')
    raw={'models.dev.providers':{'exact':{'api':plan.base_url,'models':{'fixture':{'id':'fixture','limit':{'context':100000,'output':8000},'tool_call':True}}}}}
    actual=enrich_endpoint_models([model],plan.base_url,raw)[0]
    assert actual.context_window==100000 and actual.max_output_tokens==8000 and actual.tool_use is True
    assert dict(actual.capability_evidence)['context_window']=='models.dev'
    assert enrich_endpoint_models([model],plan.base_url,{})==[model]
    alias=replace(model,invocation_target='other')
    assert enrich_endpoint_models([alias],plan.base_url,raw)==[alias]
    declared=replace(model,context_window=9000,capability_evidence=(('context_window','provider'),))
    assert enrich_endpoint_models([declared],plan.base_url,raw)[0].context_window==9000


@pytest.mark.parametrize('utility', ['chat_title_refresh','dynamic_dashboard_card','chat_folder_suggest','memory_consolidation',''])
def test_prompt_route_commercial_preflight_does_not_substitute_model(plan,utility):
    from kiro_byo.cardinal.prompt_routing import PromptRoutingMixin
    s=session('background',active_utility_purpose=utility,model='fixture')
    server=Mock()
    server._type_for_selection.return_value=None
    server._select_concrete_prompt_route.return_value=SimpleNamespace(provider=plan,model=SimpleNamespace(model_id='fixture'))
    result=PromptRoutingMixin._prepare_prompt_routing(server,1,'s',s,SimpleNamespace(),'hello',False)
    assert result is None
    assert server._select_concrete_prompt_route.call_count==1
    event = server._runtime_event.call_args
    assert event.args[0] == 'model.route.commercial_scope'
    assert event.kwargs['data']['attempted'] is False
    assert event.kwargs['data']['utility'] == utility
    assert event.kwargs['data']['status'] == 'rejected'
    server.error.assert_called_once()
    server.result.assert_not_called()


def test_foreground_prompt_preflight_keeps_selected_plan(plan):
    from kiro_byo.cardinal.prompt_routing import PromptRoutingMixin
    s=session(model='fixture'); server=Mock();server._type_for_selection.return_value=None
    route=SimpleNamespace(provider=plan,model=SimpleNamespace(model_id='fixture'))
    server._select_concrete_prompt_route.return_value=route
    assert PromptRoutingMixin._prepare_prompt_routing(server,1,'s',s,SimpleNamespace(),'hello',False) is route
    server.error.assert_not_called()
