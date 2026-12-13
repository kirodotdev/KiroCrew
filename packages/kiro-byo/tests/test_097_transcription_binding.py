"""Explicit deployment binding for the existing ASR wire; no live calls."""
from dataclasses import replace
import pytest
from kiro_byo.config import ModelSpec, ProviderSpec, KiroByoConfig
from kiro_byo.specialist_router import specialist_protocol, choose_task_specialist
from kiro_byo.models.model_profile_notes import validate_profile_value
from kiro_byo.models.model_execution_coverage import model_execution_coverage

WIRE = 'openai_audio_transcriptions'

def fixture(profile, transport='openai-compatible', **changes):
    m = ModelSpec('p', 'P', 'model', 'Model', task_types=('transcription',),
                  input_modalities=('audio',), output_modalities=('text',),
                  active_profile=tuple(profile.items()), agent_candidate=False)
    m = replace(m, **changes)
    p = ProviderSpec('p', 'P', transport, 'https://p.invalid/v1', '', (m,))
    return p, m

@pytest.mark.parametrize('profile, expected', [
    ({'api_mode':'chat', 'transcription_protocol':WIRE}, WIRE),
    ({'transcription_protocol':WIRE}, WIRE),
    ({'api_mode':'audio'}, WIRE),
    ({'api_mode':'chat'}, None),
    ({'api_mode':'audio', 'transcription_protocol':'unknown'}, None),
])
def test_explicit_and_legacy_bindings(profile, expected):
    p,m = fixture(profile)
    assert specialist_protocol(p,m,'transcription') == expected

@pytest.mark.parametrize('changes', [{'task_types':('speech_synthesis',)}, {'input_modalities':('text',)}, {'output_modalities':('audio',)}])
def test_binding_is_not_capability_override(changes):
    p,m = fixture({'transcription_protocol':WIRE}, **changes)
    assert specialist_protocol(p,m,'transcription') is None

def test_binding_never_guesses_transport():
    p,m = fixture({'transcription_protocol':WIRE}, 'anthropic')
    assert specialist_protocol(p,m,'transcription') is None

def test_vocabulary_and_coverage():
    assert validate_profile_value('transcription_protocol', WIRE) == WIRE
    with pytest.raises(ValueError):
        validate_profile_value('transcription_protocol', 'unknown')
    p,m = fixture({'api_mode':'chat','transcription_protocol':WIRE})
    cfg = KiroByoConfig((p,), tool_only=True)
    assert choose_task_specialist(cfg,'transcription')[2]['execution_protocol'] == WIRE
    row = model_execution_coverage(cfg)[('p','model')]
    assert {'task':'transcription','protocol':WIRE} in row['protocols']
    assert row['live_api_verified'] is False

def test_explicit_asr_wire_execution_and_discovery(tmp_path, monkeypatch):
    import io, json
    from unittest.mock import Mock
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.native_tools import NativeToolRuntime
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    from kiro_byo.specialized_audio import transcribe_audio
    from kiro_byo.sandbox import WorkspaceSandboxBackend
    p,m = fixture({'api_mode':'chat','transcription_protocol':WIRE})
    cfg = KiroByoConfig((p,), tool_only=True)
    monkeypatch.setattr('kiro_byo.config.load_config', lambda: KiroByoConfig(()))
    s = Session('fixture',str(tmp_path),'offline')
    s.native = NativeToolRuntime(tmp_path)
    try:
        s.native.refresh_catalogue(cfg)
        runner = TurnRunnerMixin()
        runner._runtime_event = Mock()
        runner._prepare_native_tool_intents(s,'继续')
        found = json.loads(runner._deferred_tool_search_result(s,{'query':'transcribe_audio'})[0])
        assert [row['name'] for row in found['loaded']] == ['transcribe_audio']
        (tmp_path/'audio.wav').write_bytes(b'fixture audio')
        class Reply(io.BytesIO):
            headers = {}
        def opener(request, **kwargs):
            assert request.full_url == 'https://p.invalid/v1/audio/transcriptions'
            assert b'fixture audio' in request.data
            assert request.get_method() == 'POST'
            return Reply(b'{"text":"offline transcript"}')
        result = transcribe_audio(cfg, WorkspaceSandboxBackend(tmp_path), 'audio.wav', opener=opener)
        assert result['execution_protocol'] == WIRE
        assert result['text'] == 'offline transcript'
        assert result['protocol_evidence'] == 'configured_not_provider_verified'
    finally:
        s.native.close()
