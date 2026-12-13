from test_110_account_module import Store, provider

def test_minimax_current_cn_endpoint_and_weekly_only():
    from kiro_byo.accounts.resolver import _minimax_token_plan
    p=provider('minimax','api.minimax.cn');s=Store({'infer':'sk-cp-example'})
    def fetch(url,key,**kw):
        assert url=='https://www.minimax.cn/v1/token_plan/remains'
        return {'model_remains':[{'model_name':'MiniMax-M4','current_weekly_total_count':100,'current_weekly_usage_count':25}]},''
    r=_minimax_token_plan(p,s,timeout_seconds=1,fetch_json=fetch)
    assert r['state']=='ok' and r['quota_models'][0]['interval'] is None and r['quota_models'][0]['weekly']['remaining_percent']==25


def test_minimax_old_inference_host_uses_current_query_origin():
    from kiro_byo.accounts.resolver import _minimax_token_plan
    p=provider('minimax','api.minimaxi.com');s=Store({'infer':'sk-cp-example'})
    def fetch(url,key,**kw):
        assert url=='https://www.minimax.cn/v1/token_plan/remains'
        return {'model_remains':[{'model_name':'general','current_weekly_total_count':0,'current_weekly_usage_count':0,'current_weekly_remaining_percent':82,'current_weekly_status':1,'current_interval_total_count':0,'current_interval_usage_count':0,'current_interval_remaining_percent':100,'current_interval_status':3}]},''
    r=_minimax_token_plan(p,s,timeout_seconds=1,fetch_json=fetch)
    q=r['quota_models'][0]
    assert q['interval'] is None and q['weekly']['remaining_percent']==82 and q['weekly']['used_count'] is None
    assert q['weekly']['total_count'] is None


def test_minimax_remaining_count_not_used_count():
    from kiro_byo.accounts.resolver import _quota_window
    row={'current_interval_total_count':100,'current_interval_usage_count':75}
    q=_quota_window(row,weekly=False)
    assert q['remaining_percent']==75 and q['used_count']==25
    assert _quota_window({'current_interval_total_count':0,'current_interval_usage_count':0},weekly=False) is None

