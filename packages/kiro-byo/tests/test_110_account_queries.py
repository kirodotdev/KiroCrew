from kiro_byo.providers.account_queries import strategy, project
from kiro_byo.providers.account_status import query_account_status
from kiro_byo.models.account_status import account_status_payload, account_statuses
from kiro_byo.models.account_usage import project_recent_usage
from kiro_byo.paths import use_app_home, app_home

class Store:
    def __init__(self, key): self.key=key
    def get(self, ref): return self.key

def provider(preset,url):
    return {'id':'p','preset_id':preset,'base_url':url,'credential':{'ref':'test','configured':True}}

def test_mimo_documented_response_and_team_separation():
    p=provider('xiaomi-tokenplan','https://token-plan-cn.xiaomimimo.com/v1')
    calls=[]
    def fetch(url,key,**kwargs):
        calls.append((url,key));return {'quota':{'total_credits':1000,'used_credits':150,'remaining_credits':850},'period':{'end_at':'2026-12-28 00:00:00'},'plan_code':'pro'},''
    r=query_account_status(p,Store('tp-example'),fetch_json=fetch)
    assert r['state']=='ok' and r['billing_type']=='personal_plan' and r['quotas'][0]['remaining_percent']==85
    assert calls[0][0]=='https://token-plan-cn.xiaomimimo.com/v1/platform/token_plan'
    calls.clear()
    r=query_account_status(p,Store('ttp-example'),fetch_json=fetch)
    assert not calls and r['billing_type']=='unknown' and r['credential_kind_hint']=='team-subscription' and r['state']=='unsupported' and not r['quotas']

def test_mimo_cash_credit_frozen_and_missing_not_zero():
    body={'balance_infos':[{'currency':'CNY','cash_balance':'10.50','gift_balance':'2.00','credit_available':'3.00','total_available':'15.50','frozen_balance':'5.00'}],'is_available':True}
    result=project('mimo-balance',body,'api.xiaomimimo.com')
    assert result['balances'][0]['total']=='10.50'
    assert project('mimo-balance',{},'') is None
    assert project('mimo-plan',{},'') is None

def test_kimi_new_and_legacy_windows_glm_raw_auth():
    r=project('kimi-plan',{'usage':{'limit':100,'remaining':60},'usages':{'limit_5h':{'used_ratio':0.32},'limit_7d':{'used_ratio':0.8},'limit_month_total':{'used_ratio':0.1}}},'api.kimi.com')
    assert {q['label_id']:q['remaining_percent'] for q in r['quotas']}=={'weekly':60,'five_hour':68,'month_total':90}
    calls=[]
    def fetch(url,key,**kwargs):
        calls.append((url,kwargs));return {'data':{'limits':[{'type':'TOKENS_LIMIT','unit':3,'percentage':32},{'type':'TOKENS_LIMIT','unit':6,'percentage':58}]}},''
    r=query_account_status(provider('zhipu','https://open.bigmodel.cn/api/paas/v4'),Store('test-key'),fetch_json=fetch)
    assert r['state']=='ok' and calls[0][1]['raw_auth'] is True
    assert [q['remaining_percent'] for q in r['quotas']]==[68,42]

def test_glm_explicit_no_plan_fallback_not_on_auth_failure():
    replies=[({'success':False,'msg':'当前用户不存在coding plan'.replace('coding plan','coding plan')},''),({'data':{'availableBalance':0}},'')]
    p=provider('zhipu','https://open.bigmodel.cn/api/paas/v4')
    r=query_account_status(p,Store('test-key'),fetch_json=lambda *a,**k:replies.pop(0))
    assert r['state']=='ok' and r['balances'][0]['total']=='0'
    calls=[]
    def denied(*a,**k): calls.append(a);return None,'HTTP 401'
    r=query_account_status(p,Store('test-key'),fetch_json=denied)
    assert len(calls)==1 and r['state']=='error'

def test_router_key_budget_not_wallet_and_relay_host_guards():
    r=project('router-key',{'data':{'usage':10,'limit':100,'limit_remaining':90}},'openrouter.ai')
    assert not r.get('balances') and r['quotas'][0]['remaining_percent']==90
    for url in ('http://openrouter.ai/api/v1','https://openrouter.ai.evil.test/v1','https://openrouter.ai:8443/v1','https://x@openrouter.ai/v1'):
        assert strategy(url,'custom','sk-or-test') is None

def test_recent_usage_is_provider_attributed_and_bounded_to_retained_events():
    rows=[{'event':'provider.round.completed','data':{'provider_id':'p','input_tokens':50,'cached_tokens':0}},{'event':'provider.round.completed','data':{'provider_id':'p','output_tokens':20,'cache_write_tokens':0,'cache_write_tokens_reported':True}},{'event':'provider.round.completed','data':{'provider_id':'q','input_tokens':999}}]
    assert project_recent_usage(rows,['p'])=={'p':{'completed_rounds':2,'source':'retained_trace','input_tokens':50,'output_tokens':20,'cache_write_tokens':0}}

def test_unsupported_rows_are_filtered_from_account_payload_and_app_context_copied(monkeypatch,tmp_path):
    def fake(p,store,**kwargs):
        assert app_home()==tmp_path
        return {'provider_id':p['id'],'query_capability':'unsupported','state':'unsupported'}
    monkeypatch.setattr('kiro_byo.models.account_status.account_status_for_provider',fake)
    with use_app_home(tmp_path):
        providers=[{'id':'a'},{'id':'b'}];rows=account_statuses(providers,object());payload=account_status_payload(providers,rows)
    assert len(rows)==2 and payload['summary']['capable_providers']==0
    assert payload['accounts']==[] and payload['providers']==[]
    assert payload['summary']['configured_providers']==2


def test_account_payload_all_states_and_real_auxiliary_provider(monkeypatch, tmp_path):
    from kiro_byo.diagnostics.runtime_trace import RuntimeTraceStore
    rows = [
        {'event':'provider.round.completed','data':{'provider_id':'p','input_tokens':50,'cached_tokens':0}},
        {'event':'agent.subagent.provider_completed','data':{'provider_id':'p','input_tokens':20,'cache_write_tokens':0,'cache_write_tokens_reported':True}},
        {'event':'model.route.ai_decision','data':{'provider_id':'p','judge_provider':'judge','judge_returned':True,'input_tokens':10}},
        {'event':'model.route.ai_decision','data':{'provider_id':'p','judge_provider':'judge','judge_returned':False,'input_tokens':100}},
        {'event':'account.auxiliary.completed','data':{'provider_id':'p','role':'review','output_tokens':5}},
        {'event':'provider.auxiliary.completed','data':{'provider_id':'p','role':'review'}},
        {'event':'provider.round.failed','data':{'provider_id':'p','input_tokens':999}},
    ]
    monkeypatch.setattr(RuntimeTraceStore,'retained_snapshot',lambda self:rows)
    monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','metadata')
    providers=[{'id':i} for i in ('p','judge','empty','missing')]
    accounts=[{'provider_id':i,'state':s} for i,s in zip(('p','judge','empty','missing'),('ok','error','unsupported','credential_missing'))]
    with use_app_home(tmp_path):
        results=account_status_payload(providers,accounts)['accounts']
        usages={r['provider_id']:r['local_usage'] for r in results}
        assert usages['p']['completed_rounds']==3 and usages['p']['input_tokens']==70
        assert usages['p']['cache_write_tokens']==0 and 'cached_tokens' not in usages['p']
        assert usages['p']['reported_rounds']=={'input_tokens':2,'cache_write_tokens':1,'output_tokens':1}
        assert usages['judge']['completed_rounds']==1 and usages['judge']['input_tokens']==10
        assert 'empty' not in usages
        for k in ('missing',):
            assert usages[k]=={'completed_rounds':0,'source':'retained_records','recording_enabled':True,'unassigned_turns':0}
        monkeypatch.setenv('KIRO_BYO_RUNTIME_TRACE','off')
        assert account_status_payload(providers,accounts)['accounts'][2]['local_usage']['recording_enabled'] is False
        assert 'local_usage' not in accounts[0]  # Never mutate cached account responses.


def test_direct_only_policy_never_reads_legacy_management_grants(monkeypatch,tmp_path):
    from kiro_byo.accounts import service
    from kiro_byo.provider_catalog import provider_presets
    unsupported={'qwen','qwen-tokenplan','volcengine','hunyuan','qianfan','openai','anthropic','bedrock','gemini','grok','mistral','cohere','groq','custom'}
    class TrackedStore:
        def get(self, ref):
            assert ref=='test', 'legacy management credential accessed'
            return 'sk-synthetic'
    calls=[]
    def unexpected(*args,**kwargs):
        calls.append(args)
        raise AssertionError('unsupported account attempted a network query')
    monkeypatch.setattr(service,'_fetch_json',unexpected)
    conf=tmp_path/'config';conf.mkdir()
    grant=conf/'account_authorizations.json';grant.write_text('{"p":{"credential_ref":"legacy-admin"}}')
    with use_app_home(tmp_path):
        for preset in provider_presets():
            if preset.id not in unsupported: continue
            row=provider(preset.id,preset.default_base_url or 'https://example.org/v1')
            result=service.account_status_for_provider(row,TrackedStore())
            assert result['state']=='unsupported', (preset.id,result)
            assert result['query_capability']=='unsupported'
            assert not result['balances'] and not result['quotas']
            assert 'authorization' not in result and 'management_status' not in result
    assert not calls and grant.exists()
