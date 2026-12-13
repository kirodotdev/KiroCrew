from kiro_byo.models import model_catalog_inspection as catalog_inspection
"""Provider, billing product and protocol are separate; no live keys or API calls."""
from unittest.mock import patch
import pytest
from kiro_byo.models import provider_admin as admin
from kiro_byo.config import ConfigError, load_config, official_endpoint_for_preset
from kiro_byo.credential_store import MemoryCredentialStore
from kiro_byo.models.discovery import DiscoveredModel, DiscoveryError
from kiro_byo.paths import use_app_home
from kiro_byo.provider_catalog import provider_preset, public_presets

MI = 'https://api.xiaomimimo.com/v1'
CN = 'https://token-plan-cn.xiaomimimo.com/v1'
SG = 'https://token-plan-sgp.xiaomimimo.com/v1'
QW = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
QT = 'https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1'
QC = 'https://coding.dashscope.aliyuncs.com/v1'
MM = 'https://api.minimax.cn/anthropic/v1'
MODELS = [DiscoveredModel('fixture-model','Fixture',agent_candidate=True,tool_use=True,input_modalities=('text',),output_modalities=('text',))]

@pytest.mark.parametrize('vendor,key,base,expected,product,profile',[
    ('xiaomi','sk-fixture',MI,MI,'api','payg'),
    ('xiaomi','tp-fixture',MI,CN,'token-plan','cn'),
    ('xiaomi','ttp-fixture',MI,CN,'token-plan','cn'),
    ('xiaomi','ttp-fixture',SG,SG,'token-plan','sgp'),
    ('xiaomi-tokenplan','tp-fixture',CN,CN,'token-plan','cn'),
    ('qwen','sk-fixture',QW,QW,'api','default'),
    ('qwen','sk-sp-fixture',QT,QT,'token-plan','cn-beijing'),
    ('qwen-tokenplan','sk-sp-fixture',QT,QT,'token-plan','cn-beijing'),
    ('minimax','sk-cp-fixture',MM,MM,'token-plan','cn'),
])
def test_unique_routes(vendor,key,base,expected,product,profile):
    p,url,h=admin._prepare_provider_connection(vendor,base,key)
    assert (url,h[1].id,h[2].id)==(expected,product,profile)
    assert official_endpoint_for_preset(p,url)

@pytest.mark.parametrize('vendor,key,base',[
    ('qwen','sk-fixture',QT),
    ('xiaomi','sk-fixture',SG),
    ('xiaomi-tokenplan','sk-fixture',CN),
    ('qwen-tokenplan','sk-fixture',QT),
])
def test_ambiguous_or_mismatch_never_probes(vendor,key,base):
    with patch.object(admin,'_discover_for_preset',side_effect=AssertionError('network forbidden')):
        with pytest.raises(ConfigError):
            admin.probe_provider_connection(preset_id=vendor,base_url=base,api_key=key)

@pytest.mark.parametrize('base',['https://relay.invalid/v1'])
def test_explicit_unrecognized_endpoint_not_redirected(base):
    with patch.object(admin,'_discover_for_preset',return_value=('qwen','Qwen',MODELS)) as probe:
        row=admin.probe_provider_connection(preset_id='qwen',base_url=base,api_key='sk-sp-fixture')
    assert probe.call_args.args[1]==base
    assert row['base_url']==base and row['entitlement']=='relay'
    assert row['credential_kind_hint']=='unknown'

@pytest.mark.parametrize('vendor,key,base,product,profile,kind,wire',[
    ('xiaomi','tp-fixture',MI,'token-plan','cn','personal-subscription','xiaomi-mimo-chat'),
    ('xiaomi','ttp-fixture',SG,'token-plan','sgp','team-subscription','xiaomi-mimo-chat'),
    ('minimax','sk-cp-fixture',MM,'token-plan','cn','subscription-unknown','minimax-messages'),
    ('qwen','sk-sp-fixture',QT,'token-plan','cn-beijing','subscription-unknown','qwen-chat-v1'),
])
def test_probe_save_reload_same_identity(tmp_path,vendor,key,base,product,profile,kind,wire):
    store=MemoryCredentialStore()
    with use_app_home(tmp_path),patch.object(admin,'_discover_for_preset',return_value=(vendor,vendor,MODELS)),patch.object(admin,'discover_models',side_effect=lambda url,*a,**k: (vendor,vendor,MODELS) if url==CN else (_ for _ in ()).throw(DiscoveryError('denied'))):
        probe=admin.probe_provider_connection(preset_id=vendor,base_url=base,api_key=key)
        row=admin.configure_provider(preset_id=vendor,base_url=base,api_key=key,store=store,create_new=True)
        saved=admin._read_raw()['providers'][0]
        runtime=load_config(store).providers[0]
        assert (probe['product_id'],probe['profile_id'],probe['credential_kind_hint'])==(product,profile,kind)
        assert (saved['product_id'],saved['profile_id'],saved['credential_kind_hint'])==(product,profile,kind)
        assert (runtime.product_id,runtime.profile_id,runtime.type)==(product,profile,wire)
        assert key not in str(probe) and key not in str(row) and key not in str(saved)

@pytest.mark.parametrize('different', ['key','new','endpoint'])
def test_no_catalogue_reuse_across_connections(tmp_path,different):
    store=MemoryCredentialStore()
    with use_app_home(tmp_path):
        with patch.object(admin,'_discover_for_preset',return_value=('custom','Custom',MODELS)):
            row=admin.configure_provider(base_url='https://relay.invalid/v1',api_key='key-a',store=store)
        kwargs={'base_url':'https://relay.invalid/v1','api_key':'key-a','store':store}
        if different=='key': kwargs['api_key']='key-b'
        if different=='new': kwargs['create_new']=True
        if different=='endpoint': kwargs.update(base_url='https://other.invalid/v1',instance_id=row['id'])
        with patch.object(admin,'_discover_for_preset',side_effect=DiscoveryError('offline')):
            with pytest.raises(DiscoveryError): admin.configure_provider(**kwargs)
            # Same connection can reuse its saved catalogue.
            assert admin.configure_provider(base_url='https://relay.invalid/v1',api_key='key-a',store=store)['id']==row['id']

def test_rotation_cannot_change_billing_endpoint(tmp_path):
    store=MemoryCredentialStore()
    with use_app_home(tmp_path),patch.object(admin,'_discover_for_preset',return_value=('xiaomi','MiMo',MODELS)):
        row=admin.configure_provider(preset_id='xiaomi',base_url=MI,api_key='sk-fixture',store=store)
        before=admin._read_raw()
        with pytest.raises(ConfigError): admin.update_provider_credential(row['id'],'tp-fixture',store=store)
        assert admin._read_raw()==before

def test_existing_picker_unchanged():
    rows=public_presets(); ids=[r['id'] for r in rows]
    assert ids.count('xiaomi')==ids.count('qwen')==ids.count('minimax')==1
    assert 'xiaomi-tokenplan' not in ids and 'qwen-tokenplan' not in ids


def test_qianfan_current_plan_is_first_party_and_removed_plan_is_blocked():
    from kiro_byo.provider_catalog import connection_default_transport, public_platforms, product_base_urls
    from kiro_byo.providers.registry import adapter_for
    from kiro_byo.providers.base import ProviderError
    from kiro_byo.config import ProviderSpec
    from kiro_byo.accounts.resolver import query_account_status
    p=provider_preset('qianfan')
    current='https://qianfan.baidubce.com/v2/tokenplan/personal'
    old='https://qianfan.baidubce.com/v2/coding'
    assert official_endpoint_for_preset(p,current)
    assert connection_default_transport(p,current)=='openai-chat-completions'
    assert old not in product_base_urls('qianfan')
    qianfan=next(x for x in public_platforms() if x['id']=='qianfan')
    assert {x['id'] for x in qianfan['products']}=={'api','token-plan'}
    with patch.object(admin,'discover_models',side_effect=AssertionError('network forbidden')):
        with pytest.raises(ConfigError,match='停止续费'):
            admin.probe_provider_connection(preset_id='qianfan',base_url=old,api_key='fixture')
    with pytest.raises(ProviderError,match='停止续费'):
        adapter_for(ProviderSpec(id='p',name='p',type='openai-compatible',base_url=old,api_key='fixture',models=()))
    row=query_account_status({'id':'p','preset_id':'qianfan','base_url':old},MemoryCredentialStore(),fetch_json=lambda *a,**k:pytest.fail('no account network'))
    assert row['billing_type']=='unknown' and '停止续费' in row['note']


def test_latest_qwen_hongkong_official_and_mimo_retired_rule_removed():
    from kiro_byo.provider_catalog import product_base_urls, official_routing_profile
    assert 'https://cn-hongkong.dashscope.aliyuncs.com/compatible-mode/v1' in product_base_urls('qwen')
    assert not official_routing_profile('xiaomi','mimo-v2.5')
