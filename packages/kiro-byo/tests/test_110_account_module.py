from datetime import datetime, timezone
from kiro_byo.accounts import service, reports, queries

class Store:
    def __init__(self, values): self.values=values
    def get(self, ref): return self.values.get(ref)

def provider(preset,host):
    path={'qwen':'/compatible-mode/v1','qianfan':'/v2','gemini':'/v1beta','zhipu':'/api/paas/v4','volcengine':'/api/v3'}.get(preset,'/v1')
    return {'id':'p','preset_id':preset,'base_url':'https://'+host+path,'credential':{'ref':'infer','configured':True}}


def test_compat_import_and_independent_core():
    from kiro_byo.models import account_status
    from kiro_byo.providers import account_queries
    assert account_status is service and account_queries is queries


def test_mimo_reports_distinguish_cash_from_consumption():
    p=provider('xiaomi','api.xiaomimimo.com'); calls=[]
    def fetch(url,key,**kw):
        calls.append((url,key))
        row={'currency':'CNY','final_paid_amount':'1.05'} if '/billing/' in url else {'currency':'CNY','consumed_amount':'2.05','resource_type':'model','request_count':2,'total_tokens':10}
        return {'object':'list','data':[row]},''
    result=reports.enrich(p,Store({'infer':'sk-test'}),{'billing_type':'pay_as_you_go','state':'ok','balances':[{'total':'8'}]},fetch,now=datetime(2026,12,8,tzinfo=timezone.utc))
    assert result['balances'][0]['total']=='8'
    assert [r['amounts'][0]['amount'] for r in result['official_reports']]==['2.05','1.05']
    assert 'start_date=2026-12-01&end_date=2026-12-07' in calls[0][0]
    assert all(key=='sk-test' for _,key in calls)


def test_opencode_go_only_and_missing_windows():
    assert queries.strategy('https://opencode.ai/zen/go/v1','custom','k')[0]=='opencode-go'
    assert queries.strategy('https://opencode.ai/zen/v1','custom','k') is None
    r=queries.project('opencode-go',{'usage':{'rolling':{'usagePercent':32,'resetInSec':100}}},'opencode.ai')
    assert len(r['quotas'])==1 and r['quotas'][0]['remaining_percent']==68

