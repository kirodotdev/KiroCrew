"""Read-only MiMo reports using the already configured inference key only."""
from __future__ import annotations
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from urllib.parse import urlencode
from ..credential_store import decode_provider_secrets, CredentialStoreError
from .queries import host_of, amount

def _date_range(now):
    end=now.astimezone(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
    return end-timedelta(days=7),end


def _sum_money(rows, field):
    values={}
    if not isinstance(rows,list): return None
    for r in rows:
        if not isinstance(r,dict): return None
        m=r.get(field)
        currency=r.get('currency')
        v=amount(m)
        if not isinstance(currency,str) or not currency or v is None: return None
        currency=currency.upper(); values[currency]=values.get(currency,Decimal(0))+v
    return [{'currency':c,'amount':str(v)} for c,v in sorted(values.items())]


def _sum_counts(rows, mapping):
    if not isinstance(rows,list) or not rows: return {}
    return {dst:sum(r[src] for r in rows) for src,dst in mapping.items() if all(isinstance(r,dict) and type(r.get(src)) is int and r[src]>=0 for r in rows)}


def _report(kind, body, start, end):
    if not isinstance(body,dict): return None
    if kind.startswith('mimo-'):
        rows=body.get('data')
        if body.get('object')!='list' or not isinstance(rows,list): return None
        if kind=='mimo-bill':
            money=_sum_money(rows,'final_paid_amount')
            return {'scope':'account','period_start':start,'period_end':end,'metric':'cash_paid','amounts':money} if money is not None else None
        money=_sum_money(rows,'consumed_amount')
        model_rows=[r for r in rows if isinstance(r,dict) and r.get('resource_type')=='model']
        counts=_sum_counts(rows,{'request_count':'requests'}) | _sum_counts(model_rows,{'total_tokens':'total_tokens','input_cache_hit_tokens':'cached_tokens','input_cache_miss_tokens':'uncached_tokens','output_tokens':'output_tokens'})
        return {'scope':'account','period_start':start,'period_end':end,'metric':'discounted_consumption','amounts':money, 'counts':counts} if money is not None else None
    return None


def enrich(provider, store, result, fetch, *, timeout_seconds=8, now=None):
    """Use only the documented MiMo standard API reporting route; never read a management credential."""
    if (result.get('billing_type') != 'pay_as_you_go' or provider.get('preset_id') not in ('xiaomi','xiaomi-tokenplan')
            or host_of(provider.get('base_url','')) != 'api.xiaomimimo.com'):
        return result
    cred=(provider.get('credential') or {}).get('ref')
    try: key=decode_provider_secrets(store.get(cred)).api_key if cred else ''
    except CredentialStoreError: return result
    if not key.startswith('sk-'): return result
    now=now or datetime.now(timezone.utc); start,end=_date_range(now)
    query=urlencode({'start_date':start.date().isoformat(),'end_date':(end-timedelta(days=1)).date().isoformat()})
    reports=[]; errors=[]
    for name, path in (('mimo-usage','usage'),('mimo-bill','billing')):
        body,error=fetch('https://api.xiaomimimo.com/v1/platform/'+path+'/daily?'+query,key,timeout_seconds=timeout_seconds)
        report=_report(name,body,start.date().isoformat(),end.date().isoformat())
        if report is not None: reports.append(report)
        else: errors.append(name)
    if reports:
        result['official_reports']=reports; result['report_updated_at']=now.timestamp()
    if errors: result['report_errors']=errors
    return result
