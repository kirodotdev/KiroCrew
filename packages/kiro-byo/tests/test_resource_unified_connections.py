from kiro_byo.models import model_catalog_inspection as catalog_inspection
"""Resource connection admission, catalogue and account facts; offline only."""
from unittest.mock import patch
import pytest
from kiro_byo.models import provider_admin as admin
from kiro_byo.models.discovery import DiscoveryError, DiscoveredModel
from kiro_byo.provider_catalog import public_presets, public_platforms, automatic_connection_candidates, provider_preset
from kiro_byo.config import ConfigError, load_config, official_endpoint_for_preset
from kiro_byo.credential_store import MemoryCredentialStore
from kiro_byo.paths import use_app_home
from kiro_byo.accounts.resolver import _base_result
from kiro_byo.bailian_contract import restrict_connection_model_transport

MODEL=[DiscoveredModel('fixture-model','Fixture',agent_candidate=True)]
QW='https://dashscope.aliyuncs.com/compatible-mode/v1'
QC='https://coding.dashscope.aliyuncs.com/v1'
QT='https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1'

@pytest.mark.parametrize('vendor,key,winning,product,wire',[
    ('qwen','sk-sp-secret',QC,'coding-plan','qwen-chat-v1'),
    ('qwen','sk-sp-secret',QT,'token-plan','qwen-chat-v1'),
    ('xiaomi','ttp-secret','https://token-plan-sgp.xiaomimimo.com/v1','token-plan','xiaomi-mimo-chat'),
    ('minimax','sk-cp-secret','https://api.minimax.cn/anthropic/v1','token-plan','minimax-messages'),
    ('moonshot','opaque','https://api.kimi.ai/coding/v1','coding-plan','moonshot-chat-v1'),
    ('zhipu','opaque','https://api.z.ai/api/coding/paas/v4','coding-plan','zhipu-chat-v4'),
    ('stepfun','opaque','https://api.stepfun.ai/v1','api','openai-compatible'),
])
def test_unique_auto_selection(tmp_path,vendor,key,winning,product,wire):
    seen=[]
    def discover(url,*args,**kwargs):
        seen.append(url)
        assert kwargs['timeout_seconds']==5
        if url!=winning: raise DiscoveryError('not authorized')
        return vendor,vendor,MODEL
    store=MemoryCredentialStore()
    with use_app_home(tmp_path),patch.object(admin,'discover_models',side_effect=discover),patch.object(catalog_inspection,'discover_models',side_effect=discover):
        probe=admin.probe_provider_connection(preset_id=vendor,base_url='',api_key=key)
        assert probe['base_url']==winning and probe['product_id']==product
        saved=admin.configure_provider(preset_id=vendor,base_url='',api_key=key,store=store)
        runtime=load_config(store).providers[0]
        assert (runtime.base_url,runtime.product_id,runtime.type)==(winning,product,wire)
        assert saved['product_id']==product and key not in str(saved) and key not in str(admin._read_raw())
        assert all(official_endpoint_for_preset(provider_preset(vendor),url) for url in seen)
        if vendor=='qwen': assert QW not in seen

@pytest.mark.parametrize('accept_all',[False,True])
def test_ambiguous_or_unavailable_never_saves(tmp_path,accept_all):
    store=MemoryCredentialStore()
    def discover(*a,**k):
        if accept_all:return 'qwen','Qwen',MODEL
        raise DiscoveryError('denied')
    with use_app_home(tmp_path),patch.object(admin,'discover_models',side_effect=discover),patch.object(catalog_inspection,'discover_models',side_effect=discover):
        with pytest.raises(ConfigError): admin.configure_provider(preset_id='qwen',base_url=QW,api_key='sk-sp-secret',store=store,manual_models=['fixture'])
        assert not admin._read_raw().get('providers')

def test_advanced_route_and_catalogue_fence(tmp_path):
    with use_app_home(tmp_path),patch.object(admin,'_discover_for_preset',return_value=('qwen','Qwen',MODEL)),patch.object(admin,'discover_models',side_effect=AssertionError('automatic probe forbidden')):
        row=admin.probe_provider_connection(preset_id='qwen',base_url=QC,api_key='sk-sp-secret',auto_detect=False)
    assert row['product_id']=='coding-plan'
    assert restrict_connection_model_transport(QC,{'transport':'qwen-responses'})['transport']=='qwen-chat-v1'
    assert restrict_connection_model_transport(QT,{'transport':'qwen-responses'})['transport']=='qwen-responses'

def test_resource_identity_cannot_fake_account_facts():
    row=_base_result({'preset_id':'qwen','base_url':QC,'product_id':'api','entitlement':'usage'})
    assert row['product_id']=='coding-plan' and row['connection_entitlement']=='subscription'
    assert row['billing_type']=='unknown' and row['billing_evidence']=='unverified' and row['balances']==[]
    row=_base_result({'preset_id':'qwen','base_url':'https://evil.invalid/v1','product_id':'token-plan'})
    assert row['connection_entitlement']=='unknown' and row['product_id']==''

def test_all_public_platforms_single_entry_and_known_profiles():
    rows=public_presets(); platforms=public_platforms()
    assert len(rows)==len(platforms)==19
    assert len({r['id'] for r in rows})==len(rows)
    for row in rows:
        assert row['platform_id']==row['id']
        if row['id']!='custom':
            assert all(official_endpoint_for_preset(provider_preset(row['id']),url) for url in row['official_base_urls'])
    assert not automatic_connection_candidates('qwen','sk-sp-secret','https://evil.invalid/v1')


# Use every registered official product/profile rather than a vendor list.
ALL_PROFILES=[(p['id'],q['id'],r['base_url'],(q['credential_prefixes'][0] if q['credential_prefixes'] else 'opaque-')+'fixture')
    for p in public_platforms() if p['id']!='custom' for q in p['products'] for r in q['profiles']]

@pytest.mark.parametrize('vendor,product,winning,key',ALL_PROFILES)
def test_all_registered_official_profiles(vendor,product,winning,key,tmp_path):
    candidates=automatic_connection_candidates(vendor,key,'')
    assert any(q.id==product and r.base_url==winning for _,q,r in candidates)
    assert all(official_endpoint_for_preset(provider_preset(vendor),r.base_url) for _,_,r in candidates)
    def discover(url,*args,**kwargs):
        if url==winning:return vendor,vendor,MODEL
        raise DiscoveryError('not authorized')
    def single(preset,url,key,**kwargs):return discover(url,key,**kwargs)
    with use_app_home(tmp_path),patch.object(admin,'discover_models',side_effect=discover),patch.object(admin,'_discover_for_preset',side_effect=single):
        row=admin.probe_provider_connection(preset_id=vendor,base_url='',api_key=key)
    assert (row['base_url'],row['product_id'])==(winning,product)


def test_same_product_regions_use_default_without_manual_choice(tmp_path):
    with use_app_home(tmp_path),patch.object(admin,'discover_models',return_value=('stepfun','StepFun',MODEL)):
        row=admin.probe_provider_connection(preset_id='stepfun',base_url='',api_key='fixture')
    assert row['base_url']==provider_preset('stepfun').default_base_url
