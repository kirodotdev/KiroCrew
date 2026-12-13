"""Crew language-neutral specialist discovery; no external API or paid request."""
import base64
import io
import json
from dataclasses import replace
from unittest.mock import Mock

import pytest

from kiro_byo.agent_projection import AgentProjection
from kiro_byo.config import KiroByoConfig
from kiro_byo.runtime.mcp_schema_validation import DEFERRED_TOOL_SEARCH_NAME, NATIVE_TOOL_CATALOGUE
from kiro_byo.native_specs import SYNTHESIZE_SPEECH_SPEC
from kiro_byo.native_tools import NativePermissionEngine, PermissionDecision
from kiro_byo.sandbox import WorkspaceSandboxBackend
from kiro_byo.specialized_speech import synthesize_speech, SpeechSynthesisError
from test_096_shared_specialist_discovery import _native_session, _names, _provider, _host
from test_098_shared_media import fixture, wav
from test_082_shared_media_artifact_contract import providers


# Actual Crew translation bundles: en, zh-CN, hi, es, fr, bn, pt, ru,
# de, ja, ko, it; also BYO zh-TW. Full sentences, not just bare keywords.
@pytest.mark.parametrize('query', [
    'Please read aloud this line', '请用语音合成读这句话', 'कृपया ज़ोर से पढ़ो यह वाक्य',
    'Por favor leer en voz alta esta frase', 'Merci de lire à voix haute cette phrase',
    'দয়া করে পড়ে শোনাও এই বাক্যটি', 'Por favor ler em voz alta esta frase',
    'Пожалуйста прочитай вслух эту фразу', 'Bitte diesen Satz vorlesen',
    'この文章を読み上げてください', '이 문장을 읽어 줘',
    'Per favore leggere ad alta voce questa frase', '請朗讀這段文字',
])
def test_speech_search_whole_sentence_in_crew_languages(tmp_path, monkeypatch, query):
    s, runner, _ = _native_session(tmp_path, monkeypatch)
    try:
        result = runner._deferred_tool_search_result(s, {'server':NATIVE_TOOL_CATALOGUE,'query':query})
        assert _names(result) == ['synthesize_speech']
    finally:
        s.native.close()


@pytest.mark.parametrize('task,query', [
    ('music_generation','Bitte Musik generieren für dieses Video'),
    ('audio_generation','Ajoute des effets sonores à cette scène'),
    ('image_edit','请幫我圖片編輯一下'),
    ('video_edit','Por favor editar vídeo agora'),
    ('world_generation','একটি ত্রিমাত্রিক দৃশ্য তৈরি করুন'),
])
def test_media_search_uses_configured_task_vocabulary(tmp_path, monkeypatch, task, query):
    s, runner, _ = _native_session(tmp_path, monkeypatch)
    try:
        _, _, cfg = fixture(task)
        s.native.refresh_catalogue(replace(cfg, tool_only=True))
        runner._prepare_native_tool_intents(s, 'continue')
        tools = {r['function']['name']: r['function'] for r in runner._active_tools_for_turn(s)}
        description = tools[DEFERRED_TOOL_SEARCH_NAME]['description'].split('Configured, agent-visible')[-1]
        assert f'media_specialist ({task})' in description
        result = runner._deferred_tool_search_result(s, {'server':NATIVE_TOOL_CATALOGUE,'query':query})
        assert _names(result) == ['media_specialist']
        if task != 'video_edit':
            missing = runner._deferred_tool_search_result(s, {'server':NATIVE_TOOL_CATALOGUE,'query':'影片編輯'})
            assert _names(missing) == []
    finally:
        s.native.close()


def test_language_independent_catalogue_fallback_is_explicit_and_permission_filtered(tmp_path, monkeypatch):
    s, runner, cfg = _native_session(tmp_path, monkeypatch)
    try:
        _, _, media = fixture('music_generation')
        s.native.refresh_catalogue(KiroByoConfig((*cfg.providers, *media.providers), tool_only=True))
        runner._prepare_native_tool_intents(s, 'ลองอีกครั้ง')
        assert not s.active_native_specialists
        missing = json.loads(runner._deferred_tool_search_result(s, {'server':NATIVE_TOOL_CATALOGUE,'query':'ลองอีกครั้ง'})[0])
        assert not missing['loaded'] and set(missing['available_names']) == {'synthesize_speech','media_specialist'}
        assert not s.active_native_specialists
        assert _names(runner._deferred_tool_search_result(s, {'query':'*'})) == []
        manager = _host(s, [])
        manager.search_tools = Mock(side_effect=AssertionError('native catalogue must not query MCP'))
        found = runner._deferred_tool_search_result(s, {'server':NATIVE_TOOL_CATALOGUE,'query':'*','limit':12})
        assert set(_names(found)) == {'synthesize_speech','media_specialist'}
        manager.search_tools.assert_not_called()
        s.agent = AgentProjection(agent_id='restricted', tools_declared=True, tools=('*',), excluded_tools=('synthesize_speech',))
        assert _names(runner._deferred_tool_search_result(s, {'server':NATIVE_TOOL_CATALOGUE,'query':'*','limit':12})) == ['media_specialist']
        s.agent = replace(s.agent, tools=())
        assert _names(runner._deferred_tool_search_result(s, {'server':NATIVE_TOOL_CATALOGUE,'query':'*'})) == []
    finally:
        s.native.close()


class Reply(io.BytesIO):
    headers = {}


def test_voice_default_chat_protocol_across_two_providers(tmp_path):
    p, q = _provider('first'), _provider('second')
    cfg = KiroByoConfig((p, q))
    expected = wav()
    for provider in (p, q):
        def opener(request, **kwargs):
            assert request.full_url == provider.base_url + '/chat/completions'
            payload = json.loads(request.data)
            assert payload['audio'] == {'format':'wav'}
            assert payload['messages'] == [{'role':'assistant','content':'Bonjour, 안녕하세요'}]
            return Reply(json.dumps({'choices':[{'finish_reason':'stop','message':{'role':'assistant','audio':{'data':base64.b64encode(expected).decode()}}}]}).encode())
        result = synthesize_speech(cfg, WorkspaceSandboxBackend(tmp_path), 'Bonjour, 안녕하세요', model=f'{provider.id}/same-id',format='wav',opener=opener)
        assert result['bytes'] == len(expected)
        assert result['voice'] == ''


def test_voice_omission_strict_protocol_refused_without_http(tmp_path):
    with pytest.raises(SpeechSynthesisError, match='voice ID'):
        synthesize_speech(providers(), WorkspaceSandboxBackend(tmp_path), 'Hallo', model='voice-model',format='wav',opener=lambda *a, **k:pytest.fail('must not send network request'))


def test_optional_voice_keeps_host_gate(tmp_path, monkeypatch):
    s, _, _ = _native_session(tmp_path, monkeypatch)
    try:
        assert SYNTHESIZE_SPEECH_SPEC.input_schema['required'] == ['text']
        invocation = s.native.validate('synthesize_speech',{'text':'こんにちは'})
        assert invocation.arguments['voice'] == ''
        assert NativePermissionEngine(s.native.policy).evaluate(invocation) is PermissionDecision.HOST_GATE
    finally:
        s.native.close()

@pytest.mark.parametrize('query', ['video_edit','editar video','modifier une vidéo','Video bearbeiten'])
def test_known_but_unconfigured_task_does_not_resolve_to_other_media(tmp_path, monkeypatch, query):
    s, runner, _ = _native_session(tmp_path, monkeypatch)
    try:
        _, _, cfg = fixture('image_edit')
        s.native.refresh_catalogue(replace(cfg, tool_only=True))
        runner._prepare_native_tool_intents(s,'continue')
        assert _names(runner._deferred_tool_search_result(s, {'server':NATIVE_TOOL_CATALOGUE,'query':query})) == []
    finally:
        s.native.close()
