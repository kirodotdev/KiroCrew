from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch
import pytest
from kiro_byo.models import discovery, provider_admin as admin
from kiro_byo.provider_catalog import public_presets
from kiro_byo.config import ConfigError
from kiro_byo.credential_store import MemoryCredentialStore
from kiro_byo.paths import use_app_home

BASE = 'https://generativelanguage.googleapis.com/v1beta'

@pytest.mark.parametrize('first,second,param,cursor', [
    ({'models':[{'name':'models/gemini-a'}], 'nextPageToken':'a+b/='}, {'models':[{'name':'models/gemini-b'}]}, 'pageToken','a+b/='),
    ({'data':[{'id':'claude-a'}], 'has_more':True,'last_id':'claude-a'}, {'data':[{'id':'claude-b'}], 'has_more':False}, 'after_id','claude-a'),
])
def test_cursor_catalogue(first,second,param,cursor):
    with patch.object(discovery,'_fetch_json',side_effect=[first,second]) as fetch:
        docs=discovery._catalog_documents('https://example.test/v1/models?scope=test',{'X-Test':'secret'},30)
    assert docs==[first,second]
    args=fetch.call_args_list[1].args
    assert urlsplit(args[0]).netloc=='example.test'
    assert parse_qs(urlsplit(args[0]).query)=={'scope':['test'],param:[cursor]}
    assert args[1]=={'X-Test':'secret'}

@pytest.mark.parametrize('first',[{'models':[], 'nextPageToken':'repeat'}, {'data':[], 'has_more':True,'last_id':'repeat'}])
def test_cursor_loop_rejected(first):
    with patch.object(discovery,'_fetch_json',return_value=first) as fetch:
        with pytest.raises(discovery.DiscoveryError):
            discovery._catalog_documents('https://example.test/models',{},30)
    assert fetch.call_count==2

def test_explicit_protocol_option(tmp_path):
    row=next(p for p in public_presets() if p['id']=='gemini')
    assert {x['value'] for x in row['transport_options']}=={'gemini-interactions','gemini-generate-content'}
    preset, base, _=admin._prepare_provider_connection('gemini',BASE,'fixture',transport='gemini-generate-content')
    assert preset.transport=='gemini-generate-content'
    default, _, _=admin._prepare_provider_connection('gemini',BASE,'fixture')
    assert default.transport=='gemini-interactions'
    with pytest.raises(ConfigError):
        admin._prepare_provider_connection('gemini','https://relay.test/v1','fixture',transport='gemini-generate-content')
    with pytest.raises(ConfigError):
        admin._prepare_provider_connection('gemini',BASE,'fixture',transport='anthropic-messages')


def test_configure_refresh_and_reload_selected_protocol(tmp_path):
    from kiro_byo.config import load_config
    from kiro_byo.providers.registry import adapter_for
    from kiro_byo.models.discovery import DiscoveredModel
    models=[DiscoveredModel('gemini-test','Gemini Test',agent_candidate=True,tool_use=True,input_modalities=('text',),output_modalities=('text',))]
    store=MemoryCredentialStore()
    with use_app_home(tmp_path), patch.object(admin,'_discover_for_preset',return_value=('gemini','Gemini',models)):
        probe=admin.probe_provider_connection(base_url=BASE,api_key='fixture',preset_id='gemini',transport='gemini-generate-content')
        assert 'GenerateContent' in probe['transport_label']
        row=admin.configure_provider(base_url=BASE,api_key='fixture',preset_id='gemini',transport='gemini-generate-content',store=store,create_new=True)
        assert row['type']=='gemini-generate-content'
        refreshed=admin.refresh_provider_models(row['id'],store=store)
        assert refreshed['type']=='gemini-generate-content'
        cfg=load_config(store)
        assert cfg.providers[0].type=='gemini-generate-content'
        assert callable(adapter_for(cfg.providers[0]).completion_turn)
        old=admin.configure_provider(base_url=BASE,api_key='fixture',preset_id='gemini',store=store,create_new=True)
        assert old['type']=='gemini-interactions'
