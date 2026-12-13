"""Read-only account projections. Never infer a subscription from an HTTP error.

Routes are fixed to verified provider hosts; custom relays cannot redirect a
credential into a vendor account API. No additional privileged credentials.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from typing import Any
import math


def number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def amount(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def window(label, *, percent=None, total=None, used=None, remaining=None, reset=None, unit=None):
    t,u,r,p = map(number,(total,used,remaining,percent))
    if p is None and t is not None and t > 0:
        if r is not None: p = r / t * 100
        elif u is not None: p = (t-u) / t * 100
    if p is None and all(v is None for v in (t,u,r)):
        return None
    if any(v is not None and v < 0 for v in (t,u,r)):
        return None
    return {"label_id":label,"remaining_percent":None if p is None else max(0,min(100,p)),
            "total_count":t,"used_count":u,"remaining_count":r,"reset_at":reset,"unit":unit}


def host_of(url):
    try:
        u = urlsplit(url)
        if u.scheme != 'https' or u.username is not None or u.password is not None or u.port not in (None,443):
            return ''
        return (u.hostname or '').lower()
    except ValueError:
        return ''


def strategy(base_url, preset, key):
    host = host_of(base_url)
    if preset in ('xiaomi','xiaomi-tokenplan'):
        if host == 'api.xiaomimimo.com' and key.startswith('sk-'):
            return ('mimo-balance',f'https://{host}/v1/platform/balance','official')
        if host in ('token-plan-cn.xiaomimimo.com','token-plan-sgp.xiaomimimo.com','token-plan-ams.xiaomimimo.com') and key.startswith('tp-'):
            # Regional endpoints share the documented personal product; regional live verification pending.
            return ('mimo-plan',f'https://{host}/v1/platform/token_plan','official' if host.startswith('token-plan-cn.') else 'community')
    if preset == 'moonshot' and host in ('api.kimi.com','api.kimi.ai') and urlsplit(base_url).path.startswith('/coding'):
        return ('kimi-plan',f'https://{host}/coding/v1/usages','community')
    if preset == 'zhipu' and host in ('open.bigmodel.cn','api.z.ai'):
        return ('glm-plan',f'https://{host}/api/monitor/usage/quota/limit','community')
    if preset == 'stepfun' and host == 'api.stepfun.com':
        return ('step-balance','https://api.stepfun.com/v1/accounts','community')
    if preset in ('custom','openrouter') and host == 'openrouter.ai':
        return ('router-key','https://openrouter.ai/api/v1/key','official')
    if preset in ('custom','opencode') and host=='opencode.ai' and urlsplit(base_url).path.startswith('/zen/go/'):
        return ('opencode-go','https://opencode.ai/zen/go/v1/usage','community')
    return None


def balance(currency,total,components=()):
    return {"currency":currency,"total":str(total),"total_label_id":"available","total_label":"Available balance",
            "components":[{"label_id":k,"value":str(v)} for k,v in components if v is not None]}


def project(kind, body, host):
    """Returns normalized facts only. Missing or invalid data is never zero-filled."""
    if body.get('success') is False: return None
    if kind == 'mimo-balance':
        rows=[]
        for r in body.get('balance_infos',[]) if isinstance(body.get('balance_infos'),list) else []:
            if not isinstance(r,dict): continue
            t,f=amount(r.get('total_available')),amount(r.get('frozen_balance'))
            if t is None or f is None or not r.get('currency'): continue
            rows.append(balance(r['currency'],t-f,[(k,amount(r.get(v))) for k,v in [('cash','cash_balance'),('granted','gift_balance'),('credit','credit_available'),('frozen','frozen_balance')]]))
        return {'balances':rows,'billing_type':'pay_as_you_go','available':body.get('is_available') if isinstance(body.get('is_available'),bool) else None} if rows else None
    if kind == 'mimo-plan':
        q=body.get('quota'); period=body.get('period')
        if not isinstance(q,dict) or body.get('object', 'token_plan') != 'token_plan': return None
        total, used, remaining = (q.get(k) for k in ('total_credits','used_credits','remaining_credits'))
        if any(type(v) is not int or v < 0 for v in (total, used, remaining)) or remaining != max(0, total-used):
            return None
        w=window('cycle',total=total,used=used,remaining=remaining,reset=period.get('end_at') if isinstance(period,dict) else None,unit='Credits')
        return {'quotas':[w],'billing_type':'personal_plan','plan_name':body.get('plan_code')} if w else None
    if kind == 'step-balance':
        t=amount(body.get('balance'))
        return {'balances':[balance('CNY',t,[('cash',amount(body.get('total_cash_balance'))),('voucher',amount(body.get('total_voucher_balance')))])],'billing_type':'pay_as_you_go'} if t is not None else None
    if kind == 'router-key':
        d=body.get('data')
        if not isinstance(d,dict): return None
        used=number(d.get('usage')); cap=number(d.get('limit')); rem=number(d.get('limit_remaining'))
        if used is None and cap is None and rem is None: return None
        w=window('key_budget',total=cap,remaining=rem,unit='USD') if cap is not None else None
        return {'billing_type':'pay_as_you_go','key_usage':{k:v for k,v in [('usage',used),('limit',cap),('remaining',rem)] if v is not None},'quotas':[w] if w else []}
    if kind == 'glm-balance':
        d=body.get('data')
        if not isinstance(d,dict): return None
        t=amount(d.get('availableBalance'))
        # International currency has not been confirmed by the community evidence.
        if t is None or host!='open.bigmodel.cn': return None
        return {'balances':[balance('CNY',t)],'billing_type':'pay_as_you_go'}
    windows=[]
    if kind == 'opencode-go':
        import time
        d=body.get('usage')
        if not isinstance(d,dict) or not isinstance(d.get('rolling'),dict): return None
        for name,label in [('rolling','five_hour'),('weekly','weekly'),('monthly','month_total')]:
            r=d.get(name)
            if not isinstance(r,dict): continue
            used=number(r.get('usagePercent')); seconds=number(r.get('resetInSec'))
            reset=r.get('resetsAt') or r.get('resetAt') or (time.time()+seconds if seconds is not None and seconds>=0 else None)
            w=window(label,percent=100-used if used is not None and used>=0 else None,total=r.get('limit'),used=r.get('used'),reset=reset)
            if w: windows.append(w)
        return {'quotas':windows,'billing_type':'subscription_unknown','plan_name':'OpenCode Go'} if windows and windows[0]['label_id']=='five_hour' else None
    if kind == 'glm-plan':
        d=body.get('data')
        if not isinstance(d,dict) or body.get('code') not in (None,200,'200'): return None
        for r in d.get('limits',[]) if isinstance(d.get('limits'),list) else []:
            if not isinstance(r,dict): continue
            typ=str(r.get('type','')).upper()
            if typ not in ('TOKENS_LIMIT','CREDIT_LIMIT'): continue
            p=number(r.get('percentage')); unit=number(r.get('unit')); duration=number(r.get('number'))
            label={3:'five_hour',6:'weekly'}.get(unit)
            if not label or (duration is not None and duration != (5 if unit==3 else 1)): continue
            if p is not None and not 0<=p<=100: continue
            w=window(label,percent=100-p if p is not None else None,total=r.get('usage'),used=r.get('currentValue'),remaining=r.get('remaining'),reset=r.get('nextResetTime'),unit='Credits' if typ=='CREDIT_LIMIT' else 'Tokens')
            if w and w['remaining_percent'] is not None:
                windows.append(w)
        return {'quotas':windows,'billing_type':'subscription_unknown','plan_name':d.get('planName') or d.get('level')} if windows else None
    if kind == 'kimi-plan':
        usage=body.get('usage')
        if isinstance(usage,dict):
            w=window('weekly',total=usage.get('limit'),remaining=usage.get('remaining'),reset=usage.get('resetTime'))
            if w: windows.append(w)
        for row in body.get('limits',[]) if isinstance(body.get('limits'),list) else []:
            d=row.get('detail') if isinstance(row,dict) else None
            if isinstance(d,dict):
                w=window('five_hour',total=d.get('limit'),remaining=d.get('remaining'),reset=d.get('resetTime'))
                if w: windows.append(w)
        d=body.get('usages')
        if isinstance(d,dict):
            for field,label in [('limit_5h','five_hour'),('limit_7d','weekly'),('limit_month_total','month_total'),('limit_month_code','month_code')]:
                v=d.get(field)
                if not isinstance(v,dict) or any(w['label_id']==label for w in windows): continue
                ratio=number(v.get('used_ratio'))
                if ratio is not None and ratio>=0: windows.append(window(label,percent=100-ratio*100,reset=v.get('reset_time')))
        return {'quotas':windows,'billing_type':'subscription_unknown'} if windows else None
    return None

