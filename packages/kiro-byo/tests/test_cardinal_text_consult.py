"""Real seven-form text delegation path; no live network or user data."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from kiro_byo import specialist_router
from kiro_byo.providers.base import ChatTurn, ProviderError, ProviderInterrupted
from test_cardinal_mixed_specialists import FORMS, cfg_for, model
from test_121_seven_form_interactions import _packs


def expert(mid='expert', tasks=('text_generation',), **kwargs):
    return model(mid, tasks, input_modalities=('text',), **kwargs)


@pytest.mark.parametrize('pack,form', FORMS)
def test_text_consult_is_nonagent_and_tool_free(monkeypatch, pack, form):
    from kiro_byo.specialized_text import text_candidates, consult_text
    from kiro_byo.providers.registry import _ADAPTERS
    chosen = expert()
    cfg = cfg_for(chosen)
    assert cfg.public_models == ()
    assert [m for _, m in text_candidates(cfg)] == [chosen]
    monkeypatch.setattr(specialist_router, 'get_policy_pack', _packs().get)
    calls = []
    class Fake:
        def completion_turn(self, bound, mid, messages, on_text, **kwargs):
            calls.append((mid, messages))
            assert kwargs['tools'] is None
            assert not {'tools', 'tool_choice'} & bound.extra_body.keys()
            return ChatTurn(text='independent observation')
    monkeypatch.setitem(_ADAPTERS, 'openai-compatible', Fake())
    result = consult_text(cfg, 'analyze this supplied passage', pack=pack, policy=form)
    assert result['text'] == 'independent observation'
    assert result['status'] == 'text_reported_not_accuracy_verified'
    assert calls == [('expert', [{'role':'user', 'content':'analyze this supplied passage'}])]


def test_text_consult_requires_positive_nonagent_contract():
    from kiro_byo.specialized_text import text_candidates
    eligible = expert()
    cfg = cfg_for(eligible, expert('unknown', tasks=('unknown',)),
                  expert('agent', agent_candidate=True),
                  expert('retired', lifecycle='retired'),
                  expert('audio', output_modalities=('audio',)),
                  expert('embedding', tasks=('embedding',)),
                  expert('wrong-wire', active_profile=(('api_mode','embedding'),)))
    assert [m.model_id for _,m in text_candidates(cfg)] == ['expert']


def test_consult_native_permission_and_paid_fence(monkeypatch, tmp_path):
    from kiro_byo.native_tools import NativeToolRuntime
    from kiro_byo.paths import use_app_home
    from kiro_byo.models.connection_health import ConnectionHealth
    from kiro_byo.protocol import type_selection_id
    from kiro_byo.providers.registry import _ADAPTERS
    from test_105_paid_specialist_intent_and_turn_receipts import _Host, _scope
    cfg = cfg_for(expert())
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config', lambda *a, **k: replace(cfg, tool_only=True))
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.execution.load_tool_config', lambda *a, **k: replace(cfg, tool_only=True))
    monkeypatch.setattr(specialist_router, 'get_policy_pack', _packs().get)
    calls=[]
    class Fake:
        def completion_turn(self, bound, mid, messages, on_text, **kw):
            calls.append(mid)
            return ChatTurn(text='answer')
    monkeypatch.setitem(_ADAPTERS, 'openai-compatible', Fake())
    root=tmp_path/'workspace'; root.mkdir()
    with use_app_home(tmp_path/'home'):
        session=_scope(); session.native=NativeToolRuntime(root)
        session.model=type_selection_id(*FORMS[0]); session.private_connection_health=ConnectionHealth()
        host=_Host(); host._emit_tool_call=lambda *a,**k: None
        host._native_visible_to_agent=lambda session,available:available
        host._pre_dispatch_tool_interrupt=lambda *a,**k: ('','')
        approvals=[]
        def permission(*args):
            approvals.append(1); return len(approvals)>1
        host._request_tool_permission=permission
        def call():
            return host._execute_native_tool(session, SimpleNamespace(call_id=str(len(approvals)),name='consult_text'), {'prompt':'analyze only this supplied text'})[0]
        assert 'Permission denied' in call()
        assert not calls and not session.paid_turn.snapshot()
        assert 'answer' in call()
        assert 'identical or excessive' in call()
        assert calls == ['expert']
        assert len(session.paid_turn.snapshot())==1
        session.native.close()


def test_task_fit_and_pin_are_capability_bounded(monkeypatch):
    from kiro_byo.specialized_text import consult_text, text_candidates
    from kiro_byo.providers.registry import _ADAPTERS
    general = expert('general')
    translator = expert('translator', tasks=('translation_summarization',))
    cfg = cfg_for(general, translator)
    assert [m.model_id for _,m in text_candidates(cfg, 'text_generation')] == ['general']
    monkeypatch.setattr(specialist_router, 'get_policy_pack', _packs().get)
    calls = []
    def completion(bound, mid, messages, on_text, **kw):
        calls.append(mid)
        return ChatTurn(text='answer')
    monkeypatch.setitem(_ADAPTERS, 'openai-compatible', SimpleNamespace(completion_turn=completion))
    consult_text(cfg,'translate passage', task='translation_summarization', pack='dyna', policy='miracle')
    assert calls == ['translator']
    with pytest.raises(ProviderError):
        consult_text(cfg, 'general analysis', model='p/translator', pack='dyna', policy='miracle')
    assert calls == ['translator']


@pytest.mark.parametrize('mode', ['cancel', 'tool_call', 'oversized', 'empty', 'provider_error', 'post_cancel'])
def test_consult_fails_closed_without_retry(monkeypatch, mode):
    from kiro_byo.specialized_text import consult_text
    from kiro_byo.providers.registry import _ADAPTERS
    from kiro_byo.providers.base import ToolCall
    cfg = cfg_for(expert())
    calls=[]
    def completion(bound, mid, messages, on_text, **kw):
        calls.append(mid)
        if mode == 'provider_error':
            raise ProviderError('unknown outcome')
        if mode == 'tool_call':
            return ChatTurn(text='no', tool_calls=(ToolCall('1','shell','{}'),))
        return ChatTurn(text='' if mode=='empty' else 'x'*16001 if mode=='oversized' else 'answer')
    monkeypatch.setitem(_ADAPTERS, 'openai-compatible', SimpleNamespace(completion_turn=completion))
    with pytest.raises(ProviderError):
        consult_text(cfg, 'analyze passage', model='p/expert',
                     should_interrupt=lambda: mode=='cancel' or (mode=='post_cancel' and bool(calls)))
    assert len(calls)==(0 if mode=='cancel' else 1)


def test_paid_consult_has_no_read_tag_and_observes_only_fixed_metadata():
    from kiro_byo.agent_projection import AgentProjection
    from kiro_byo.specialist_tool_evidence import specialist_tool_observation
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    from kiro_byo.native_specs import TEXT_CONSULT_SPEC
    assert AgentProjection(agent_id='a',tools=('read',)).allowed_native_names({'read','consult_text'})=={'read'}
    assert AgentProjection(agent_id='a',tools=('consult_text',)).allowed_native_names({'read','consult_text'})=={'consult_text'}
    assert not AgentProjection(agent_id='a',tools=()).allowed_native_names({'consult_text'})
    session=SimpleNamespace(native=SimpleNamespace(has_tool=lambda n:True,capability_for=lambda n:TEXT_CONSULT_SPEC.capability))
    assert TurnRunnerMixin._tool_effect_class(session,'consult_text')=='external_specialist'
    assert not TurnRunnerMixin._relay_gathering_tool(session,'consult_text')
    result=specialist_tool_observation('consult_text','{"status":"text_reported_not_accuracy_verified","text":"secret synthetic passage"}')
    assert result=={'task':'text_generation','tool':'consult_text','state':'text_reported_returned'}


def test_default_visibility_discovery_and_preserves_zero_tools(monkeypatch, tmp_path):
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.agent_projection import AgentProjection
    from kiro_byo.native_tools import NativeToolRuntime, NativePermissionEngine, PermissionDecision
    from kiro_byo.runtime.mcp_schema_validation import DEFERRED_TOOL_SEARCH_NAME
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    from kiro_byo.paths import use_app_home
    import json
    cfg=cfg_for(expert())
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config', lambda *a, **k: replace(cfg, tool_only=True))
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.execution.load_tool_config', lambda *a, **k: replace(cfg, tool_only=True))
    with use_app_home(tmp_path/'home'):
        root=tmp_path/'workspace'; root.mkdir()
        session=Session(session_id='test',cwd=str(root),model='offline')
        session.native=NativeToolRuntime(root)
        runner=TurnRunnerMixin()
        names=lambda:{t['function']['name'] for t in runner._active_tools_for_turn(session)}
        try:
            runner._prepare_native_tool_intents(session,'Summarize this sentence.')
            assert 'consult_text' in names() and DEFERRED_TOOL_SEARCH_NAME in names()
            result,*_=runner._deferred_tool_search_result(session,{'server':'kiro-byo-native','query':'consult_text'})
            assert [row['name'] for row in json.loads(result)['loaded']]==['consult_text']
            assert 'consult_text' in names()
            invocation=session.native.validate('consult_text',{'prompt':'summarize supplied text'})
            assert NativePermissionEngine(session.native.policy).evaluate(invocation) is PermissionDecision.HOST_GATE
            session.agent=AgentProjection(agent_id='knowledge',tools=(),tools_declared=True)
            assert names()==set()
            result,*_=runner._deferred_tool_search_result(session,{'server':'kiro-byo-native','query':'consult_text'})
            assert json.loads(result)['loaded']==[]
        finally:
            session.native.close()


def test_actual_form_preferences_and_hard_thinking_off(monkeypatch):
    from kiro_byo.specialized_text import consult_text
    from kiro_byo.providers.registry import _ADAPTERS
    from kiro_byo.providers.openai_compatible import _body
    common=dict(routing_source='manual',routing_confidence='high',reasoning_supported=True,
                reasoning_can_disable=True,reasoning_disable_value='none',thinking_preference='off')
    a=expert('general',routing_quality=.70,routing_speed=.80,routing_economy=.60,**common)
    b=expert('translator',tasks=('translation_summarization',),routing_quality=.73,routing_speed=.72,routing_economy=.60,**common)
    cfg=cfg_for(a,b)
    cfg=replace(cfg,providers=(replace(cfg.providers[0],extra_body={'tools':[{'type':'function'}],
                                              'tool_choice':'required','reasoning_effort':'high'}),))
    monkeypatch.setattr(specialist_router,'get_policy_pack',_packs().get)
    seen=[]
    def completion(bound,mid,messages,on_text,**kw):
        body=_body(bound,mid,messages,model=kw['model'],tools=kw['tools'],
                   thinking_mode=kw.get('thinking_mode',''),reasoning_effort=kw.get('reasoning_effort'))
        assert 'tools' not in body and 'tool_choice' not in body
        assert body['reasoning_effort']=='none'
        seen.append(mid)
        return ChatTurn(text='answer')
    monkeypatch.setitem(_ADAPTERS,'openai-compatible',SimpleNamespace(completion_turn=completion))
    for pack,form in FORMS:
        consult_text(cfg,'translate supplied passage',task='translation_summarization',pack=pack,policy=form)
    assert dict(zip((form for _,form in FORMS),seen))=={'sky':'general','multi':'translator',
        'power':'translator','glitter':'translator','miracle':'translator','flash':'translator','strong':'translator'}
