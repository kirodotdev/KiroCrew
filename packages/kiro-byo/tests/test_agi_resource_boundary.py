"""General intelligence ownership survives current host codec limits."""
import json
from dataclasses import replace

import pytest

from kiro_byo.config import ConfigError, load_catalog_config, ModelSpec
from kiro_byo.credential_store import MemoryCredentialStore
from kiro_byo.models.model_intelligence import (
    classify_model_record, agent_chat_exclusion, resource_model_exclusion,
)
from kiro_byo.models.discovery import DiscoveredModel, filter_agent_models
from kiro_byo.models.provider_admin import _safe_provider, set_default_model
from kiro_byo.paths import use_app_home
from kiro_byo.cardinal_modules.tool_layer.configuration import export_legacy_tool_config, load_tool_config


@pytest.mark.parametrize('extra', ['image_generation', 'video_generation', 'speech_synthesis', 'audio_generation', 'robotics', 'realtime_session', 'embedding', 'ocr_document_understanding'])
def test_explicit_general_role_keeps_native_tasks_without_inventing_modalities(extra):
    result = classify_model_record({'id':'future-'+extra, 'task_types':['agent_chat', extra]})
    assert result.agent_candidate and not result.conflict
    assert extra in result.task_types
    row = DiscoveredModel('future-'+extra, 'future', task_types=result.task_types, agent_candidate=True)
    assert filter_agent_models([row]) == [row]
    assert row.output_modalities == ()


@pytest.mark.parametrize('kind', ['ocr_document_understanding', 'object_detection', 'image_segmentation', 'embedding', 'speech_synthesis'])
def test_specialist_on_chat_wire_is_still_specialist(kind):
    result = classify_model_record({'id':'specialist', 'task_types':[kind], 'endpoints':['chat/completions'], 'output_modalities':['text']})
    assert not result.agent_candidate and kind in result.task_types


def test_general_nontext_is_resource_not_current_chat_or_tool():
    result = classify_model_record({'id':'future-native', 'task_types':['agent_chat','audio_generation'], 'output_modalities':['audio']})
    assert result.agent_candidate and result.conflict
    m = ModelSpec('p','P','future-native','Future', task_types=result.task_types, agent_candidate=True, output_modalities=('audio',))
    assert not resource_model_exclusion(m)
    assert agent_chat_exclusion(m) == 'text output unsupported'
    assert resource_model_exclusion(replace(m, agent_candidate=False))
    assert resource_model_exclusion(replace(m, active_profile=(('api_mode','audio'),)))


def test_persisted_catalogue_ui_default_and_tool_migration_agree(tmp_path):
    path = tmp_path/'config/providers.json'
    path.parent.mkdir()
    provider = {'id':'p', 'base_url':'https://example.invalid/v1', 'models':[
        {'id':'future-native','agent_candidate':True,'task_types':['agent_chat','audio_generation'],'output_modalities':['audio']},
        {'id':'future-omni','agent_candidate':True,'task_types':['agent_chat','image_generation'],'output_modalities':['text','image']},
        {'id':'dedicated-tts','agent_candidate':False,'task_types':['speech_synthesis'],'output_modalities':['audio']},
    ]}
    raw = {'credential_schema_version':1,'providers':[provider], 'default_model':'p/future-native'}
    path.write_text(json.dumps(raw))
    original = path.read_bytes()
    with use_app_home(tmp_path):
        cfg = load_catalog_config()
        assert {m.model_id for m in cfg.providers[0].models} == {'future-native','future-omni'}
        assert [m.model_id for _,m in cfg.public_models] == ['future-omni']
        assert cfg.default_model == ''
        assert cfg.resolve_model('p/future-native') is None
        projection = {m['id']:m for m in _safe_provider(provider, None, credential_record='')['models']}
        assert projection['future-native']['acp_chat_exclusion'] == 'text output unsupported'
        assert not projection['future-omni']['acp_chat_exclusion']
        assert 'dedicated-tts' not in projection
        with pytest.raises(ConfigError, match='not currently executable'):
            set_default_model('p','future-native',store=MemoryCredentialStore())
        assert not load_tool_config().providers
        assert export_legacy_tool_config()['exported_models'] == 1
        assert [m.model_id for m in load_tool_config().providers[0].models] == ['dedicated-tts']
    assert path.read_bytes() == original


def test_generic_generation_wire_is_not_general_role_evidence():
    for output in ('audio','image','video'):
        result = classify_model_record({'id':'dedicated', 'supportedGenerationMethods':['generateContent'], 'output_modalities':[output]})
        assert not result.agent_candidate
    assert not classify_model_record({'id':'dedicated-ocr'}).agent_candidate
