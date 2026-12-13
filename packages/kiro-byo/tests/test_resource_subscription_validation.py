from kiro_byo.models import model_catalog_inspection as catalog_inspection
"""Regression for subscription inference validation and independent account evidence."""
import io
import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
import pytest
from kiro_byo.models import provider_admin as admin
from kiro_byo.config import ConfigError, load_config
from kiro_byo.credential_store import MemoryCredentialStore
from kiro_byo.models.discovery import DiscoveryError
from kiro_byo.paths import use_app_home
from kiro_byo.accounts import service

QW='https://dashscope.aliyuncs.com/compatible-mode/v1'
QT='https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1'
KEY='sk-sp-fixture'

def test_beijing_token_plan_without_catalogue(tmp_path):
    store=MemoryCredentialStore()
    with use_app_home(tmp_path), patch.object(admin,'discover_models',side_effect=DiscoveryError('no directory')),patch.object(catalog_inspection,'discover_models',side_effect=DiscoveryError('no directory')),patch.object(admin,'_discover_with_root_fallback',side_effect=DiscoveryError('no directory')),patch.object(admin,'_subscription_validation_request',return_value=True) as req:
        result=admin.probe_provider_connection(preset_id='qwen',base_url=QW,api_key=KEY,allow_inference_probe=True)
        assert result['base_url']==QT and result['connection_evidence']=='inference-response'
        row=admin.configure_provider(preset_id='qwen',base_url=QT,api_key=KEY,allow_inference_probe=True,auto_detect=False,store=store,create_new=True)
        saved=admin._read_raw()['providers'][0]
        assert saved['connection_evidence']=='inference-response'
        assert load_config(store).providers[0].base_url==QT
        assert KEY not in str(row) and KEY not in str(saved)
        assert req.call_count==1  # test → add reuses a one-shot proof, not another paid request
        assert req.call_args.args==(QT,KEY,'qwen3.8-flash')


def test_no_generation_without_consent():
    with patch.object(admin,'discover_models',side_effect=DiscoveryError('no directory')),patch.object(admin,'_subscription_validation_request',side_effect=AssertionError('inference forbidden')):
        with pytest.raises(ConfigError): admin.probe_provider_connection(preset_id='qwen',base_url=QW,api_key=KEY)

@pytest.mark.parametrize('vendor,base,key',[
 ('moonshot','https://api.moonshot.cn/v1','sk-kimi-fixture'),
])
def test_dedicated_keys_do_not_send_synthetic_generation(vendor,base,key):
    with patch.object(admin,'discover_models',side_effect=DiscoveryError('no directory')),patch.object(admin,'_discover_with_root_fallback',side_effect=DiscoveryError('no directory')),patch.object(admin,'_subscription_validation_request',side_effect=AssertionError('no synthetic generation')) as req:
        with pytest.raises((ConfigError,DiscoveryError)):
            admin.probe_provider_connection(preset_id=vendor,base_url=base,api_key=key,allow_inference_probe=True)
        req.assert_not_called()

def test_shared_plan_key_without_user_consent_never_probes_generation():
    with patch.object(admin,'discover_models',side_effect=DiscoveryError('no directory')),patch.object(admin,'_subscription_validation_request',side_effect=AssertionError('no synthetic generation')) as req:
        with pytest.raises(ConfigError):
            admin.probe_provider_connection(preset_id='qwen',base_url=QW,api_key=KEY,allow_inference_probe=False)
        req.assert_not_called()

def test_wire_payload_and_no_redirect():
    base='https://example.test/v1'
    def open_request(req,timeout):
        assert req.full_url==base+'/chat/completions' and req.get_header('Authorization')=='Bearer '+KEY
        body=json.loads(req.data); assert body['model']=='kimi-for-coding' and body['max_tokens']==32
        return io.BytesIO(b'{"choices":[{"message":{"role":"assistant","content":"OK"}}]}')
    with patch('urllib.request.build_opener',return_value=SimpleNamespace(open=open_request)) as opener:
        assert admin._subscription_validation_request('https://example.test/v1',KEY,'kimi-for-coding')
        assert opener.call_args.args[0].redirect_request(None,None,302,None,None,'https://relay.invalid') is None

@pytest.mark.parametrize('status',[401,403,429,500,302])
def test_http_rejection(status):
    def fail(*args,**kwargs): raise HTTPError(QT,status,KEY,{},None)
    with patch('urllib.request.build_opener',return_value=SimpleNamespace(open=fail)):
        if status==401: assert admin._subscription_validation_request('https://example.test/v1',KEY,'kimi-for-coding') is False
        else:
            with pytest.raises(ConfigError) as exc: admin._subscription_validation_request('https://example.test/v1',KEY,'kimi-for-coding')
            assert KEY not in str(exc.value)

def test_account_path_isolation():
    p={'id':'p','preset_id':'qwen','base_url':'https://dashscope.aliyuncs.com/wrong/v1','credential':{'ref':'infer','configured':True}}
    with patch.object(service,'_fetch_json',side_effect=AssertionError('no network')),patch.object(service,'_request_json',side_effect=AssertionError('no network')):
        r=service.account_status_for_provider(p,MemoryCredentialStore())
        assert r['state']!='ok'


@pytest.mark.parametrize('base',[QT,'https://tokenhub.tencentmaas.com/plan/v3','https://api.kimi.com/coding/v1'])
def test_restricted_probe_never_opens_transport(base):
    with patch.object(admin.secure_http,'open_request') as opener:
        with pytest.raises(ConfigError): admin._subscription_validation_request(base,KEY,'fixture')
        opener.assert_not_called()


def test_definite_auth_rejection_switches_official_plan_only(tmp_path):
    from kiro_byo.provider_catalog import subscription_probe_candidates
    candidates=subscription_probe_candidates('qwen',KEY,QW,True)
    assert len(candidates)>=3
    calls=[]
    def send(base,key,model,**kwargs):
        calls.append(base)
        return base=='https://coding.dashscope.aliyuncs.com/v1'
    with use_app_home(tmp_path), patch.object(admin,'discover_models',side_effect=DiscoveryError('no directory')),patch.object(admin,'_subscription_validation_request',side_effect=send):
        result=admin.probe_provider_connection(preset_id='qwen',base_url=QW,api_key=KEY,allow_inference_probe=True)
    assert result['product_id']=='coding-plan'
    assert calls[-1]=='https://coding.dashscope.aliyuncs.com/v1' and QW not in calls
    assert len(calls)==len(set(calls))


def test_unknown_plan_execution_never_falls_through():
    with patch.object(admin,'discover_models',side_effect=DiscoveryError('no directory')),patch.object(admin,'_subscription_validation_request',side_effect=ConfigError('unknown result')) as req:
        with pytest.raises(ConfigError,match='unknown result'):
            admin.probe_provider_connection(preset_id='qwen',base_url=QW,api_key=KEY,allow_inference_probe=True)
        assert req.call_count==1


@pytest.mark.parametrize('vendor,key,base,model,auth,token_field',[
    ('qwen',KEY,QT,'qwen3.8-flash','Authorization','max_tokens'),
    ('xiaomi','ttp-fixture','https://token-plan-cn.xiaomimimo.com/v1','mimo-v2.6-flash','Api-key','max_completion_tokens'),
    ('hunyuan','sk-tp-fixture','https://tokenhub.tencentmaas.com/plan/v3','tc-code-latest','Authorization','max_tokens'),
])
def test_explicit_plan_wire_fields(tmp_path,vendor,key,base,model,auth,token_field):
    seen=[]
    def open_request(req,timeout):
        assert req.full_url==base+'/chat/completions'
        assert req.get_header(auth)==(key if auth=='Api-key' else 'Bearer '+key)
        body=json.loads(req.data); assert body['model']==model and body[token_field]==32
        seen.append(req.full_url)
        return io.BytesIO(b'{"choices":[{"message":{"role":"assistant","content":"OK"}}]}')
    with use_app_home(tmp_path),patch.object(admin,'discover_models',side_effect=DiscoveryError('no directory')),patch.object(admin.secure_http,'open_request',side_effect=open_request):
        result=admin.probe_provider_connection(preset_id=vendor,base_url='',api_key=key,allow_inference_probe=True)
    assert result['base_url']==base and result['connection_evidence']=='inference-response' and len(seen)==1


def test_readonly_success_never_calls_paid_probe(tmp_path):
    from kiro_byo.models.discovery import DiscoveredModel
    models=[DiscoveredModel('fixture','Fixture',agent_candidate=True,catalog_source='provider-discovery')]
    def discover(url,*a,**kw):
        if url==QT:return 'qwen','Qwen',models
        raise DiscoveryError('denied')
    with use_app_home(tmp_path),patch.object(admin,'discover_models',side_effect=discover),patch.object(admin,'_subscription_validation_request',side_effect=AssertionError('must not spend')):
        row=admin.probe_provider_connection(preset_id='qwen',base_url=QW,api_key=KEY,allow_inference_probe=True)
    assert row['base_url']==QT and row['connection_evidence']=='catalogue-response'
