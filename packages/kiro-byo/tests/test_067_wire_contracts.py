"""P0/P1/P2 regression: one passive wire contract for routing and drawer."""
from __future__ import annotations
from kiro_byo import secure_http

from dataclasses import replace

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.cardinal.mode_router import route_model
from kiro_byo.models.model_execution_coverage import model_execution_coverage
from kiro_byo.providers.registry import _effective_provider
from kiro_byo.providers.wire_contracts import reasoning_off_contract, negotiate_soft_thinking
from kiro_byo.providers.responses_api import _body as responses_body


def model(name='qwen3.8-flash', **overrides):
    row = ModelSpec(
        provider_id='p', provider_name='Selected provider', model_id=name, name=name,
        reasoning_supported=True, reasoning_can_disable=True,
        reasoning_disable_value='false', thinking_preference='off',
        task_types=('agent_chat',), input_modalities=('text',), output_modalities=('text',),
        manual_capability_fields=('reasoning_can_disable',), capability_source='local-override',
    )
    return replace(row, **overrides)


def provider(url='https://relay.invalid/v1', **overrides):
    row = ProviderSpec(id='p', name='Selected provider', type='openai-compatible',
                       base_url=url, api_key='', models=(model(),))
    return replace(row, **overrides)


def coverage(p):
    return model_execution_coverage(KiroByoConfig(providers=(p,)))[('p',p.models[0].model_id)]


def test_generic_relay_does_not_inherit_vendor_mapping_or_live_verification():
    p = provider()
    row = coverage(p)
    assert row['effective_transport'] == 'openai-compatible'
    assert row['reasoning_off_wire']['state'] == 'unmapped'
    assert row['reasoning_off_wire']['deployment_verified'] is False
    assert row['model_reasoning_declaration']['source'] == 'user_declaration_unverified'
    assert row['live_api_verified'] is False
    assert route_model(KiroByoConfig(providers=(p,)), prompt='hello', history=[], has_image=False) is None


def test_official_qwen_uses_same_native_encoder_for_drawer_and_runtime():
    p = provider('https://dashscope.aliyuncs.com/compatible-mode/v1')
    assert _effective_provider(p, p.models[0]).type == 'qwen-chat-v1'
    row = coverage(p)
    assert row['effective_transport'] == 'qwen-chat-v1'
    assert row['reasoning_off_wire']['state'] == 'encodable'
    assert row['reasoning_off_wire']['parameter'] == 'enable_thinking=false'
    assert row['reasoning_off_wire']['deployment_verified'] is False
    assert route_model(KiroByoConfig(providers=(p,)), prompt='hello', history=[], has_image=False) is not None


def test_imported_none_mapping_is_encodable_but_not_proven_api_conformance():
    p = provider(models=(model(reasoning_disable_value='none'),))
    row = coverage(p)
    assert row['reasoning_off_wire']['state'] == 'encodable'
    assert row['reasoning_off_wire']['parameter'] == 'reasoning_effort=none'
    assert row['reasoning_off_wire']['deployment_verified'] is False
    assert route_model(KiroByoConfig(providers=(p,)), prompt='hello', history=[], has_image=False) is not None


def test_unknown_reasoning_remains_eligible_and_not_assumed_unsupported():
    p = provider(models=(model(reasoning_supported=None, reasoning_can_disable=None),))
    assert coverage(p)['reasoning_off_wire']['state'] == 'unknown'
    assert route_model(KiroByoConfig(providers=(p,)), prompt='hello', history=[], has_image=False) is not None


def test_qwen_responses_contract_and_real_body_use_the_same_value():
    m = model()
    p = provider(type='qwen-responses',models=(m,))
    row=coverage(p)
    assert row['reasoning_off_wire']['state']=='encodable'
    assert row['reasoning_off_wire']['parameter']=='reasoning.effort=none'
    body = responses_body(p, m.model_id, [{'role':'user','content':'hi'}],
                          reasoning_effort=None,thinking_mode='off',model=m,cache_key='',tools=None)
    assert body['reasoning']=={'effort':'none'}
    other = replace(m,model_id='unlisted-unknown-qwen')
    assert reasoning_off_contract('qwen-responses',other).state=='unmapped'


def test_no_model_brand_favoritism_and_preserve_hidden_filter():
    q = model('qwen3.8-flash')
    g = model('glm-5.3', reasoning_disable_value='none')
    p = provider(models=(q,g))
    result=route_model(KiroByoConfig(providers=(p,)),prompt='hello',history=[],has_image=False)
    assert result is not None and result.model.model_id=='glm-5.3'
    assert ('p','qwen3.8-flash','thinking=off has no installed transport mapping') in result.exclusions
    # Hidden models are removed at config loading; no projection or candidate
    # in the runtime pool may reintroduce them via metadata.
    only_visible=replace(p,models=(g,))
    assert ('p','qwen3.8-flash') not in model_execution_coverage(KiroByoConfig(providers=(only_visible,)))


def test_unverified_api_access_is_not_tested_or_promoted_by_projection(monkeypatch):
    import urllib.request
    def fail(*args,**kwargs): raise AssertionError('unexpected HTTP request')
    monkeypatch.setattr(secure_http, 'open_request',fail)
    row=coverage(provider('https://relay.invalid/v1'))
    assert row['reasoning_off_wire']['source']=='installed_adapter_contract'
    assert row['reasoning_off_wire']['deployment_verified'] is False


def test_soft_type_off_falls_back_to_provider_default_without_overriding_user_lock():
    m = model(thinking_preference='auto')
    assert negotiate_soft_thinking('openai-compatible', m, 'off') == (
        '', 'soft_thinking_off_unmapped_used_provider_default')
    assert negotiate_soft_thinking('openai-compatible', replace(m, thinking_preference='off'), 'off') == ('off', '')
    assert negotiate_soft_thinking('qwen-chat-v1', m, 'off') == ('off', '')
    p=provider(models=(m,))
    assert route_model(KiroByoConfig(providers=(p,)),prompt='hello',history=[],has_image=False) is not None


def test_tiga_multi_keeps_relay_qwen_available_when_off_is_only_a_soft_preference(tmp_path):
    """The user's hidden-DeepSeek experiment must not impose a Qwen ban."""
    import io
    import json
    from pathlib import Path
    from zipfile import ZipFile
    from kiro_byo.paths import use_app_home
    from kiro_byo import mode_plugin_install
    src=Path(__file__).resolve().parents[2]/'Tiga'
    manifest=json.loads((src/'manifest.json').read_text('utf-8'))
    buf=io.BytesIO()
    with ZipFile(buf,'w') as z:
        z.write(src/'manifest.json','manifest.json')
        z.write(src/'policy.json','policy.json')
    soft_model=model(thinking_preference='auto')
    p=provider(models=(soft_model,))
    with use_app_home(tmp_path):
        mode_plugin_install.install('tiga',buf.getvalue())
        config=KiroByoConfig(providers=(p,),mode_pack='tiga',mode_type='multi')
        route=route_model(config,prompt='单纯聊聊',history=[],has_image=False)
        assert route is not None and route.model.model_id=='qwen3.8-flash'
        assert route.execution_intent.reasoning.thinking in {'prefer_off','adaptive','adaptive_per_call','inherit'}
        assert negotiate_soft_thinking('openai-compatible',route.model,'off')[0]==''
