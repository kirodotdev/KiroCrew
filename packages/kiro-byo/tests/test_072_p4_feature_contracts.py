"""P4-B: passive, cross-family feature contracts, no endpoint promotion."""
from kiro_byo import secure_http
from dataclasses import replace

from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.models.model_execution_coverage import model_execution_coverage
from kiro_byo.providers.feature_contracts import feature_contracts
from kiro_byo.providers.protocol_families import protocol_family
from kiro_byo.providers.registry import _ADAPTERS
from kiro_byo.providers.wire_contracts import reasoning_off_contract


def _model(**overrides):
    row=ModelSpec(provider_id='p', provider_name='P', model_id='m', name='M',
                  tool_use=True, reasoning_supported=True, reasoning_can_disable=True,
                  reasoning_disable_value='none',
                  active_profile=(('structured_outputs',True),('prompt_cache',True),('streaming',True)))
    return replace(row, **overrides)


def _provider(transport, model=None, **overrides):
    row=ProviderSpec(id='p', name='P', type=transport,
                     base_url='https://example.invalid/v1', api_key='',
                     models=(model or _model(),))
    return replace(row, **overrides)


def test_every_installed_chat_transport_has_shared_tool_and_stream_shape():
    """Do not silently lose known adapters when introducing a new feature table."""
    for transport in _ADAPTERS:
        family=protocol_family(transport)
        assert family is not None, transport
        contracts=feature_contracts(transport,_model(),provider=_provider(transport))
        assert contracts['tool_calling']['state']=='encodable', transport
        assert contracts['streaming']['state']=='encodable', transport
        assert contracts['streaming']['configured'] is not None, transport
        for feature in contracts.values():
            assert feature['deployment_verified'] is False
            assert feature['source']=='installed_adapter_contract'


def test_model_claims_are_separate_from_installed_schema_encoder():
    positive=feature_contracts('openai-compatible',_model())
    assert positive['structured_output']['model_declared'] is True
    assert positive['structured_output']['state']=='encodable'
    assert positive['structured_output']['deployment_verified'] is False
    negative=feature_contracts('openai-compatible',_model(active_profile=(('structured_outputs',False),)))
    assert negative['structured_output']['model_declared'] is False
    assert negative['structured_output']['state']=='encodable'
    assert negative['structured_output']['model_declared'] is False


def test_unknown_claims_not_converted_to_false_or_endpoint_proof():
    row=feature_contracts('openai-compatible',_model(tool_use=None,active_profile=()))
    assert row['tool_calling']['model_declared'] is None
    assert row['prompt_cache']['model_declared'] is None
    assert row['prompt_cache']['state']=='unmapped'
    assert row['streaming']['model_declared'] is None
    unknown=feature_contracts('invented-new-wire',_model())
    assert unknown['tool_calling']['state']=='unknown'
    assert unknown['streaming']['state']=='unknown'
    assert unknown['thinking_off']['state']=='unmapped'
    fake_responses=feature_contracts('uninstalled-responses',_model())
    assert fake_responses['thinking_off']['state']=='unmapped'


def test_reasoning_off_is_exact_same_contract_as_route_preflight():
    for transport in _ADAPTERS:
        m=_model()
        assert feature_contracts(transport,m)['thinking_off']['state']==reasoning_off_contract(transport,m).state
        assert feature_contracts(transport,m)['thinking_off']['parameter']==reasoning_off_contract(transport,m).parameter


def test_cache_hints_are_actual_encoder_paths_not_vendor_brand_assumptions():
    m=_model()
    expected={
      'openai-responses':'prompt_cache_key', 'ark-responses':'prompt_cache_key',
      'xai-responses':'prompt_cache_key', 'qwen-responses':'x-dashscope-session-cache',
      'minimax-messages':'cache_control', 'mistral-chat-v1':'prompt_cache_key',
    }
    for tid,wire in expected.items():
        assert feature_contracts(tid,m,provider=_provider(tid))['prompt_cache']['parameter']==wire
    generic=feature_contracts('openai-compatible',m,provider=_provider('openai-compatible'))
    assert generic['prompt_cache']['state']=='unmapped'
    # A preset alone cannot prove the destination supports a native extension.
    relay=feature_contracts('openai-compatible',m,provider=_provider('openai-compatible',preset_id='mistral'))
    assert relay['prompt_cache']['state']=='unmapped'
    mistral=feature_contracts('openai-compatible',m,provider=_provider('openai-compatible',base_url='https://api.mistral.ai/v1'))
    assert mistral['prompt_cache']['parameter']=='prompt_cache_key'


def test_connection_and_drawer_projection_never_change_config():
    model=_model()
    provider=_provider('openai-compatible',model)
    config=KiroByoConfig(providers=(provider,))
    row=model_execution_coverage(config)[('p','m')]
    assert row['feature_contracts']['structured_output']['state']=='encodable'
    assert row['feature_contracts']['tool_calling']['model_declared'] is True
    assert row['feature_contracts']['streaming']['configured']==provider.stream
    assert provider.models==(model,)
    assert row['live_api_verified'] is False


def test_no_http_or_disk_access_for_passive_projection(monkeypatch):
    import urllib.request
    monkeypatch.setattr(secure_http, 'open_request',lambda *a,**kw: (_ for _ in ()).throw(AssertionError('unexpected network')))
    row=feature_contracts('gemini-interactions',_model(),provider=_provider('gemini-interactions'))
    assert row['structured_output']['state']=='encodable'
    assert row['tool_calling']['state']=='encodable'
