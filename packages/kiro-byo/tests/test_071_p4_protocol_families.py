"""P4 common-first protocol-family regression, without paid probes."""
from kiro_byo import secure_http
from dataclasses import replace

from kiro_byo.config import _ALLOWED_TRANSPORTS, KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.models.model_execution_coverage import model_execution_coverage
from kiro_byo.providers.protocol_families import protocol_family, protocol_family_public
from kiro_byo.providers.registry import _ADAPTERS
from kiro_byo.providers.transport_binding import _effective_provider


def test_every_installed_transport_has_exactly_one_family():
    assert set(_ALLOWED_TRANSPORTS) == set(_ADAPTERS)
    for transport in _ALLOWED_TRANSPORTS:
        family = protocol_family(transport)
        assert family is not None, transport
        assert family.id in {'chat_completions', 'responses', 'messages',
                             'gemini_interactions', 'gemini_generate_content', 'cohere_chat_v2', 'bedrock_converse'}


def test_provider_brands_do_not_create_wire_families():
    assert protocol_family('qwen-chat-v1') == protocol_family('openai-compatible')
    assert protocol_family('qwen-responses') == protocol_family('openai-responses')
    assert protocol_family('minimax-messages') == protocol_family('anthropic-messages')
    assert protocol_family('qwen-chat-v1') != protocol_family('qwen-responses')


def test_arbitrary_relay_gets_only_generic_family_and_unverified_status(monkeypatch):
    import urllib.request
    def no_network(*_args, **_kwargs):
        raise AssertionError('protocol projection cannot make network calls')
    monkeypatch.setattr(secure_http, 'open_request', no_network)
    model = ModelSpec(provider_id='relay', provider_name='Arbitrary Relay', model_id='qwen4-max',
                      name='Qwen', reasoning_supported=True, reasoning_can_disable=True)
    provider = ProviderSpec(id='relay', name='Arbitrary Relay', type='openai-compatible',
                            base_url='https://proxy.invalid/v1', api_key='', models=(model,))
    result = model_execution_coverage(KiroByoConfig(providers=(provider,)))[('relay','qwen4-max')]
    assert result['protocol_family']['id'] == 'chat_completions'
    assert result['protocol_family']['deployment_verified'] is False
    assert result['effective_transport'] == 'openai-compatible'
    assert _effective_provider(provider, model).type == 'openai-compatible'
    assert result['live_api_verified'] is False


def test_explicit_transport_override_changes_family_without_mutating_connection():
    model = ModelSpec(provider_id='p', provider_name='P', model_id='m', name='M',
                      transport='openai-responses')
    provider = ProviderSpec(id='p', name='P', type='openai-compatible',
                            base_url='https://proxy.invalid/v1', api_key='', models=(model,))
    entry = model_execution_coverage(KiroByoConfig(providers=(provider,)))[('p','m')]
    assert entry['protocol_family']['id'] == 'responses'
    assert provider.type == 'openai-compatible'
    assert protocol_family_public('unknown-new-protocol')['id'] == 'unknown'


def test_specialist_routes_do_not_mislabel_agent_native_modalities():
    model = ModelSpec(provider_id='p', provider_name='P', model_id='m', name='M',
                      task_types=('agent_chat',), input_modalities=('text',), output_modalities=('text',))
    provider = ProviderSpec(id='p', name='P', type='openai-compatible',
                            base_url='https://proxy.invalid/v1', api_key='', models=(model,))
    entry = model_execution_coverage(KiroByoConfig(providers=(provider,)))[('p','m')]
    assert entry['protocol_family']['id'] == 'chat_completions'
    assert model.output_modalities == ('text',)
    assert entry['live_api_verified'] is False
