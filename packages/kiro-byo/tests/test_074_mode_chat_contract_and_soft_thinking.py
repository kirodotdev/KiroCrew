"""Regression for ACP Chat/Agent vs specialist routing and Type AUTO thinking.

Pure/synthetic fixtures only; no upstream API or Windows-host claim.
"""
from dataclasses import replace

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.config import KiroByoConfig, ModelSpec, ProviderSpec
from kiro_byo.cardinal.mode_router import route_model
from kiro_byo.models.model_execution_coverage import model_execution_coverage
from kiro_byo.models.model_intelligence import classify_model_record, agent_chat_exclusion
from kiro_byo.providers.openai_compatible import _body, OpenAICompatibleWireMismatch
from kiro_byo.providers.wire_contracts import negotiate_soft_thinking
from kiro_byo.specialist_router import specialist_protocol, specialist_candidates


def model(mid: str, **changes) -> ModelSpec:
    base = ModelSpec(
        provider_id='p', provider_name='Relay', model_id=mid, name=mid,
        task_types=('unknown',), agent_candidate=True, # stale pre-fix discovery metadata
        thinking_preference='auto',
    )
    return replace(base, **changes)


def provider(*models, **changes) -> ProviderSpec:
    return replace(ProviderSpec(
        id='p', name='Relay', type='openai-compatible',
        base_url='https://relay.invalid/v1', api_key='', models=models,
    ), **changes)


def test_stale_agent_candidate_no_longer_injects_realtime_audio_into_acp_picker():
    audio = model('qwen-audio-3.0-realtime-plus')
    qwen = model('qwen3.8-max', task_types=('agent_chat',), output_modalities=('text',))
    glm = model('glm-5.2', task_types=('agent_chat',), output_modalities=('text',))
    p = provider(audio, qwen, glm)
    config = KiroByoConfig(providers=(p,))
    assert [m.model_id for _id, m in config.public_models] == ['qwen3.8-max', 'glm-5.2']
    assert config.resolve_model(audio.key) is None  # legacy concrete pins fail closed
    assert config.resolve_model(audio.model_id) is None
    assert config.resolve_model(glm.key) == (p, glm)
    assert config.resolve_model(qwen.model_id) == (p, qwen)
    assert 'qwen-audio-3.0-realtime-plus' not in [name for _id, name in AcpServer.available_models(config)]


def test_no_realtime_specialist_in_seven_form_auto_pool_and_no_deepseek_vendor_bias():
    audio = model('qwen-audio-3.0-realtime-plus')
    qwen = model('qwen3.8-max', task_types=('agent_chat',), output_modalities=('text',))
    glm = model('glm-5.2', task_types=('agent_chat',), output_modalities=('text',))
    config = KiroByoConfig(providers=(provider(audio, qwen, glm),))
    decision = route_model(config, prompt='你好', history=[], has_image=False)
    assert decision is not None
    assert decision.model.model_id in {'qwen3.8-max', 'glm-5.2'}
    assert all(r.model.model_id != audio.model_id for r in decision.candidates)
    assert any(r[1] == audio.model_id for r in decision.exclusions)


def test_audio_realtime_id_fallback_is_not_a_blanket_multimodal_chat_ban():
    assert classify_model_record({'id': 'qwen-audio-3.0-realtime-plus'}).agent_candidate is False
    assert classify_model_record({'id': 'qwen3.8-omni-flash-realtime'}).agent_candidate is False
    assert classify_model_record({'id': 'qwen3.8-omni-flash'}).agent_candidate is True
    # Realtime is a session protocol, not proof of the installed Chat codec.
    assert classify_model_record({'id': 'future', 'capabilities': ['realtime-omni']}).task_types == ('realtime_session',)
    assert classify_model_record({'id': 'future', 'endpoints': ['realtime']}).agent_candidate is False
    omni = model('qwen3.8-omni-flash', task_types=('agent_chat',),
                 input_modalities=('text', 'image', 'audio'), output_modalities=('text', 'audio'))
    assert agent_chat_exclusion(omni) == ''
    assert len(KiroByoConfig(providers=(provider(omni),)).public_models) == 1
    explicitly_declared_chat = model('custom-realtime-test', task_types=('agent_chat',), output_modalities=('text',))
    assert agent_chat_exclusion(explicitly_declared_chat) == ''


def test_explicit_non_agent_task_and_output_facts_outrank_stale_agent_true():
    for bad in (
        model('custom-audio', task_types=('audio_generation',)),
        model('custom-voice', output_modalities=('audio',)),
        model('custom-embed', active_profile=(('api_mode', 'embedding'),)),
    ):
        assert agent_chat_exclusion(bad)
        assert not KiroByoConfig(providers=(provider(bad),)).public_models


def test_soft_thinking_unmapped_off_and_on_use_default_without_fake_api_guarantee():
    p = provider()
    m = model('glm-5.2', reasoning_supported=True, reasoning_can_disable=True,
              reasoning_default_enabled=False, reasoning_disable_value='false')
    off, off_reason = negotiate_soft_thinking(p.type, m, 'off')
    on, on_reason = negotiate_soft_thinking(p.type, m, 'on')
    assert off == '' and off_reason == 'soft_thinking_off_unmapped_used_provider_default'
    assert on == '' and on_reason == 'soft_thinking_on_unmapped_used_provider_default'
    body = _body(p, m.model_id, [{'role': 'user', 'content': '你好'}],
                 thinking_mode=on, model=m)
    assert not any(key in body for key in ('reasoning_effort', 'thinking', 'enable_thinking'))


def test_soft_on_is_preserved_if_compatible_effort_is_already_serialized():
    m = model('future-model', reasoning_supported=True, reasoning_can_disable=True,
              reasoning_default_enabled=False, reasoning_disable_value='false',
              effort_supported_levels=('medium',))
    assert negotiate_soft_thinking('openai-compatible', m, 'on', effort='medium') == ('on', '')
    body = _body(provider(), m.model_id, [{'role': 'user', 'content': 'hi'}],
                 reasoning_effort='medium', thinking_mode='on', model=m)
    assert body['reasoning_effort'] == 'medium'


def test_manual_thinking_locks_never_relax_and_still_require_verified_wire():
    m = model('glm-5.2', reasoning_supported=True, reasoning_can_disable=True,
              reasoning_default_enabled=False, reasoning_disable_value='false')
    off = replace(m, thinking_preference='off')
    on = replace(m, thinking_preference='on')
    assert negotiate_soft_thinking('openai-compatible', off, 'off') == ('off', '')
    assert negotiate_soft_thinking('openai-compatible', on, 'on') == ('on', '')
    for current, mode in ((off, 'off'), (on, 'on')):
        try:
            _body(provider(), current.model_id, [{'role': 'user', 'content': 'hi'}],
                  thinking_mode=mode, model=current)
        except OpenAICompatibleWireMismatch:
            pass
        else:
            raise AssertionError('a hard user lock bypassed the wire guard')


def test_specialist_inventory_not_deleted_or_promoted_to_uninstalled_realtime_executor():
    audio = model('qwen-audio-3.0-realtime-plus', task_types=('audio_generation',))
    p = provider(audio)
    config = KiroByoConfig(providers=(p,))
    assert config.models == (audio,)  # remains visible in provider inventory
    assert not config.public_models
    assert specialist_protocol(p, audio, 'transcription') is None  # not a Chat substitute
    assert specialist_protocol(p, audio, 'speech_synthesis') is None
    execution = model_execution_coverage(config)[('p', audio.model_id)]
    assert execution['agent_chat_eligible'] is False
    assert execution['agent_chat_exclusion_reason']
    assert execution['live_api_verified'] is False


def test_known_native_chat_protocol_keeps_real_toggle_and_never_fakes_relay_equivalence():
    m = model('qwen3.8-max', reasoning_supported=True, reasoning_can_disable=True,
              reasoning_disable_value='false')
    assert negotiate_soft_thinking('qwen-chat-v1', m, 'off') == ('off', '')
    assert negotiate_soft_thinking('openai-compatible', m, 'off')[0] == ''


def test_non_agent_image_generation_stays_available_as_tool_specialist():
    image = model('image-generation-service', task_types=('image_generation',),
                  agent_candidate=False, input_modalities=('text',),
                  output_modalities=('image',), active_profile=(('api_mode', 'image'),))
    chat = model('glm-5.2', task_types=('agent_chat',), output_modalities=('text',))
    p = provider(image, chat)
    config = KiroByoConfig(providers=(p,))
    assert [m.model_id for _id, m in config.public_models] == ['glm-5.2']
    assert specialist_protocol(p, image, 'image_generation') == 'openai_images_generations'
    assert specialist_candidates(config, 'image_generation') == [(p, image)]
