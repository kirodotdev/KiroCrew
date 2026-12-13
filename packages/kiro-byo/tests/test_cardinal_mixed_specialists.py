"""Seven real policy packs; specialists do not acquire ACP Agent eligibility."""
from dataclasses import replace

import pytest

from kiro_byo.cardinal import mode_router as router
from kiro_byo import specialist_router
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.specialized_vision import vision_candidates, analyze_image
from kiro_byo.specialized_structured import structured_candidates, structured_extract
from kiro_byo.providers.base import ChatTurn
from kiro_byo.providers.structured_output import StructuredResult
from kiro_byo.sandbox import WorkspaceSandboxBackend
from test_121_seven_form_interactions import _packs
from test_081_vision_workspace_bridge import png
from test_079_agent_structured_task_bridge import SCHEMA

FORMS = [(p, f.id) for p, pack in _packs().items() for f in pack.policies]


def cfg_for(*models):
    p = ProviderSpec('p', 'P', 'openai-compatible', 'https://no-api.invalid/v1', '', models)
    return KiroByoConfig((p,))


def model(mid, tasks, **kwargs):
    return replace(ModelSpec('p', 'P', mid, mid, task_types=tasks,
                  input_modalities=('text', 'image'), output_modalities=('text',),
                  tool_use=False, agent_candidate=False,
                  active_profile=(('api_mode', 'chat'), ('structured_outputs', True))), **kwargs)


@pytest.mark.parametrize('pack,form', FORMS)
def test_nonagent_specialists_execute_without_becoming_agents(monkeypatch, tmp_path, pack, form):
    packs = _packs()
    monkeypatch.setattr(specialist_router, 'get_policy_pack', packs.get)
    v = model('vision', ('multimodal_understanding',))
    s = model('extract', ('information_extraction',), input_modalities=('text',))
    cfg = cfg_for(v, s)
    assert cfg.public_models == ()
    assert cfg.resolve_model('p/vision') is None
    assert cfg.resolve_model('p/extract') is None
    assert [m.model_id for _, m in vision_candidates(cfg)] == ['vision']
    assert [m.model_id for _, m in structured_candidates(cfg)] == ['extract']
    calls = []
    def vision(p, mid, messages, on_text, **kwargs):
        calls.append(mid)
        assert kwargs['tools'] is None
        return ChatTurn(text='observed')
    def structured(p, m, messages, schema, **kwargs):
        calls.append(m.model_id)
        return StructuredResult({'label': 'ok'}, m.wire_model_id, None, p.type)
    monkeypatch.setattr('kiro_byo.providers.registry.chat_completion_turn', vision)
    monkeypatch.setattr('kiro_byo.providers.registry.structured_completion_turn', structured)
    (tmp_path / 'sample.png').write_bytes(png())
    assert analyze_image(cfg, WorkspaceSandboxBackend(tmp_path), 'sample.png', pack=pack, policy=form)['text'] == 'observed'
    assert structured_extract(cfg, 'observed', SCHEMA, pack=pack, policy=form)['value'] == {'label': 'ok'}
    assert calls == ['vision', 'extract']


@pytest.mark.parametrize('pack,form', FORMS)
def test_worker_applies_existing_form_task_fit(monkeypatch, pack, form):
    packs = _packs()
    monkeypatch.setattr(router, 'get_policy_pack', packs.get)
    lead = model('lead', ('agent_chat',), agent_candidate=True, tool_use=True)
    generic = replace(lead, model_id='a-generic', name='a-generic')
    expert = replace(generic, model_id='z-expert', name='z-expert', task_types=('agent_chat', 'information_extraction'))
    cfg = cfg_for(lead, generic, expert)
    p = cfg.providers[0]
    signals = replace(router.build_signals('提取结构化数据', [], has_image=False,
                                           tools_required=False, tools_available=False), risk=.5)
    rows = router.route_collaboration_group(cfg, packs[pack].policy(form).execution, signals,
        leader_provider=p, leader_model=lead, count=1, use_runtime_evidence=False)
    assert rows and rows[0].model.model_id == 'z-expert'
    assert any('declared task fit' in r for r in rows[0].reasons)


@pytest.mark.parametrize('pack,form', FORMS)
def test_specialist_prefers_declared_ocr_fit_not_lexical_id(monkeypatch, pack, form):
    packs = _packs()
    monkeypatch.setattr(specialist_router, 'get_policy_pack', packs.get)
    generic = model('a-generic', ('agent_chat',), agent_candidate=True)
    expert = model('z-ocr', ('agent_chat','ocr_document_understanding'), agent_candidate=True)
    cfg = cfg_for(generic, expert)
    options = vision_candidates(cfg)
    _, chosen, receipt = specialist_router.choose_specialist(cfg, options, pack=pack, policy=form,
                                                             preferred_task='ocr_document_understanding')
    assert chosen.model_id == 'z-ocr'
    assert receipt['evidence'] == 'static_prior_not_task_quality'
    assert specialist_router.choose_specialist(cfg, options, model='p/a-generic', pack=pack, policy=form,
                                               preferred_task='ocr_document_understanding')[1] == generic


@pytest.mark.parametrize('kwargs', [
    {'lifecycle':'retired'}, {'lifecycle':'deprecated'}, {'transport':'invalid-wire'},
    {'output_modalities':('image',)}, {'input_modalities':('audio',)},
    {'active_profile':(('api_mode','embedding'), ('structured_outputs', True))},
    {'task_types':('unknown',)}, {'task_types':('image_generation',)},
])
def test_nonagent_claims_do_not_bypass_role_and_wire_checks(kwargs):
    m = replace(model('specialist', ('multimodal_understanding','information_extraction')), **kwargs)
    cfg = cfg_for(m)
    assert not vision_candidates(cfg)
    assert not structured_candidates(cfg)


def test_specialist_wire_has_no_provider_extra_tools_and_honors_hard_off(monkeypatch, tmp_path):
    from kiro_byo.providers.registry import _ADAPTERS
    from kiro_byo.providers.openai_compatible import _body
    v = model('vision', ('multimodal_understanding',), tool_use=True,
              reasoning_supported=True, reasoning_can_disable=True,
              reasoning_disable_value='none', thinking_preference='off')
    s = replace(v, model_id='extract', name='extract', task_types=('information_extraction',),
                input_modalities=('text',))
    cfg = cfg_for(v, s)
    p = replace(cfg.providers[0], extra_body={'tools': [{'type':'function'}],
                                            'tool_choice':'required', 'reasoning_effort':'high'})
    cfg = replace(cfg, providers=(p,))
    seen = []
    class Fake:
        def completion_turn(self, bound, mid, messages, on_text, **kwargs):
            body = _body(bound, mid, messages, model=kwargs['model'],
                         tools=kwargs['tools'], thinking_mode=kwargs.get('thinking_mode',''),
                         reasoning_effort=kwargs.get('reasoning_effort'))
            seen.append(body)
            return ChatTurn(text='observed' if mid == 'vision' else '{"label":"ok"}')
    monkeypatch.setitem(_ADAPTERS, 'openai-compatible', Fake())
    (tmp_path / 'sample.png').write_bytes(png())
    analyze_image(cfg, WorkspaceSandboxBackend(tmp_path), 'sample.png', model='p/vision')
    structured_extract(cfg, 'observed', SCHEMA, model='p/extract')
    assert len(seen) == 2
    for body in seen:
        assert 'tools' not in body and 'tool_choice' not in body
        assert body['reasoning_effort'] == 'none'
    assert p.extra_body['tool_choice'] == 'required'


def test_actual_form_weights_change_specialist_tradeoff(monkeypatch):
    packs = _packs()
    monkeypatch.setattr(specialist_router, 'get_policy_pack', packs.get)
    general = model('general', ('agent_chat',), agent_candidate=True,
                    routing_quality=.70, routing_speed=.80, routing_economy=.60,
                    routing_source='manual', routing_confidence='high')
    specialist = model('expert', ('ocr_document_understanding',),
                       routing_quality=.73, routing_speed=.72, routing_economy=.60,
                       routing_source='manual', routing_confidence='high')
    cfg = cfg_for(general, specialist)
    options = vision_candidates(cfg)
    results = {}
    for pack, form in FORMS:
        _, selected, receipt = specialist_router.choose_specialist(
            cfg, options, pack=pack, policy=form, preferred_task='ocr_document_understanding')
        results[form] = selected.model_id
        expected = packs[pack].policy(form).routing.fit.task_match_bonus if selected is specialist else 0
        assert receipt['declared_task_fit_bonus'] == pytest.approx(expected)
    assert results == {'sky':'general', 'multi':'expert', 'power':'expert', 'glitter':'expert',
                       'miracle':'expert', 'flash':'expert', 'strong':'expert'}


def test_nonagent_explicit_response_binding_and_unmapped_off():
    v = model('vision', ('multimodal_understanding',), transport='openai-responses',
              active_profile=(('api_mode','responses'),))
    assert vision_candidates(cfg_for(v))
    assert not vision_candidates(cfg_for(replace(v, transport='openai-compatible')))
    v = replace(v, transport='', active_profile=(('api_mode','chat'),),
                reasoning_supported=True, reasoning_can_disable=True, thinking_preference='off')
    assert not vision_candidates(cfg_for(v))


@pytest.mark.parametrize('pack,form', [('tiga','multi'), ('dyna','miracle')])
def test_mixed_native_dispatch_still_requires_crew_and_shared_paid_fence(monkeypatch, tmp_path, pack, form):
    from types import SimpleNamespace
    from kiro_byo.models.connection_health import ConnectionHealth
    from kiro_byo.native_tools import NativeToolRuntime
    from kiro_byo.paths import use_app_home
    from kiro_byo.protocol import type_selection_id
    from kiro_byo.providers.registry import _ADAPTERS
    from test_105_paid_specialist_intent_and_turn_receipts import _Host, _scope
    v = model('vision', ('multimodal_understanding',))
    s = model('extract', ('information_extraction',), input_modalities=('text',), provider_id='q', provider_name='Q')
    cfg = cfg_for(v)
    q = replace(cfg.providers[0], id='q', name='Q', models=(s,))
    cfg = replace(cfg, providers=(*cfg.providers, q))
    tool_cfg = replace(cfg, tool_only=True)
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.configuration.load_tool_config', lambda *a, **kw: tool_cfg)
    monkeypatch.setattr('kiro_byo.cardinal_modules.tool_layer.execution.load_tool_config', lambda *a, **kw: tool_cfg)
    monkeypatch.setattr(specialist_router, 'get_policy_pack', _packs().get)
    calls = []
    class Fake:
        def completion_turn(self, bound, mid, messages, on_text, **kwargs):
            calls.append((bound.id, mid))
            assert kwargs['tools'] is None
            return ChatTurn(text='observed' if mid == 'vision' else '{"label":"ok"}')
    monkeypatch.setitem(_ADAPTERS, 'openai-compatible', Fake())
    root = tmp_path / 'workspace'; root.mkdir(); (root / 'sample.png').write_bytes(png())
    with use_app_home(tmp_path / 'home'):
        session = _scope()
        session.native = NativeToolRuntime(root)
        session.model = type_selection_id(pack, form)
        session.private_connection_health = ConnectionHealth()
        host = _Host()
        host._emit_tool_call = lambda *a, **k: None
        host._native_visible_to_agent = lambda session, available: available
        host._pre_dispatch_tool_interrupt = lambda *a, **k: ('', '')
        permissions = []
        def permission(session, call_id, name, arguments):
            permissions.append(name)
            return len(permissions) > 1
        host._request_tool_permission = permission
        args = {'file_path':'sample.png', 'prompt':'describe'}
        def invoke(name, arguments):
            return host._execute_native_tool(session, SimpleNamespace(call_id=str(len(permissions)), name=name), arguments)[0]
        assert 'Permission denied' in invoke('analyze_image', args)
        assert not calls and not session.paid_turn.snapshot()
        assert 'observed' in invoke('analyze_image', args)
        assert 'ok' in invoke('extract_structured', {'text':'observed', 'schema':SCHEMA})
        assert 'identical or excessive' in invoke('analyze_image', args)
        assert calls == [('p','vision'),('q','extract')]
        assert len(session.paid_turn.snapshot()) == 2
        assert permissions == ['analyze_image','analyze_image','extract_structured','analyze_image']
