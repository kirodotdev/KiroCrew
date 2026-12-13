"""Real RC6 derived/worker projection contract and search coverage regression."""
import ast
import json
import os
import sys
import types
import zipfile
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from test_crew_tools_settings_078 import extras
from test_151_crew_session_options import OVERLAY
from kiro_byo.tooling.web_tools import SafeWebClient


def source(path):
    archive = os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:
        pytest.skip('Crew original source required')
    with zipfile.ZipFile(archive) as z:
        return ast.parse(z.read('kiro_crew/'+path).decode('utf-8-sig'))


def test_derived_descriptor_keeps_original_verified_snapshot():
    # Use the original Crew tuple contract rather than an invented generation ID.
    tree = source('agent_materialization/worker_agent.py')
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'DerivedSpecSnapshot')
    from typing import NamedTuple, Any
    ns = {'NamedTuple':NamedTuple, 'Any':Any, '_WORKER_AGENT':'kirocrew-worker'}
    exec(compile(ast.Module(body=[node],type_ignores=[]), '<crew-derived>', 'exec'),ns)
    Snapshot = ns[node.name]
    spec={'tools':['read','@ops']}
    original=Snapshot('identity','fingerprint',spec)
    equal=Snapshot('replacement-identity','fingerprint',dict(spec))
    result=extras(spec,derived_snapshot=equal,byo_mirror_snapshot=(spec,original,('ops',),frozenset()))
    assert result.derived_spec_snapshot is original


@pytest.mark.parametrize('case',['newer','changed_spec','missing_local','missing_mirror','changed_projected'])
def test_derived_mirror_and_descriptor_cannot_disagree(case):
    Snapshot=namedtuple('Snapshot','identity fingerprint spec agent')
    spec={'tools':['read','@ops']}
    original=Snapshot('id','old',spec,'worker')
    local=original
    mirror=original
    projected=spec
    if case=='newer': local=original._replace(fingerprint='new')
    if case=='changed_spec': local=original._replace(spec={'tools':['*']})
    if case=='missing_local': local=None
    if case=='missing_mirror': mirror=None
    if case=='changed_projected': projected={'tools':['*']}
    with pytest.raises(RuntimeError,match='derived Agent projection changed'):
        extras(spec,derived_snapshot=local,byo_mirror_snapshot=(projected,mirror,('ops',),frozenset()))


def test_worker_second_read_uses_crews_app_turn_refusal(monkeypatch):
    # Execute the actual Crew worker function and App turn guard. Only execution
    # lookup and module-level environment dependencies are replaced.
    worker=next(n for n in source('mate_worker.py').body if isinstance(n,ast.FunctionDef) and n.name=='worker_session_spec')
    guard=next(n for n in source('mate_worker_app_turns.py').body if isinstance(n,ast.FunctionDef) and n.name=='refuse_uncarried')
    from typing import Any
    class CapabilityStartupError(RuntimeError): pass
    for name,fields in {
        'kiro_crew.execution_context':{'read_session_execution':lambda key:SimpleNamespace(member_id='bot')},
        'kiro_crew.members':{'is_member_app_turn_key':lambda key:True},
        'kiro_crew.session_capabilities':{'CapabilityStartupError':CapabilityStartupError},
    }.items():
        mod=types.ModuleType(name);mod.__dict__.update(fields);monkeypatch.setitem(sys.modules,name,mod)
    mod=types.ModuleType('kiro_crew.mate_worker_app_turns')
    exec(compile(ast.Module(body=[guard],type_ignores=[]),'<crew-app-guard>','exec'),mod.__dict__)
    monkeypatch.setitem(sys.modules,mod.__name__,mod)
    mod=types.ModuleType('kiro_crew.mate_worker')
    merge=Mock(return_value={'tools':['*']})
    mod.__dict__.update(Any=Any,_worker_scope_key=lambda key:key,resolve_worker_spec=merge)
    exec(compile(ast.Module(body=[worker],type_ignores=[]),'<crew-worker>','exec'),mod.__dict__)
    monkeypatch.setitem(sys.modules,mod.__name__,mod)
    fn=next(n for n in ast.parse(OVERLAY.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=='_project_worker_for_byo')
    scope={'Path':Path,'MATE_WORKER_AGENT':'kirocrew-mate-worker','kas_agents':SimpleNamespace(resolve_prompt=lambda *a,**kw:'prompt')}
    exec(compile(ast.Module(body=[fn],type_ignores=[]),'<byo-worker>','exec'),scope)
    with pytest.raises(CapabilityStartupError,match='capability_tool_limits_unsupported'):
        scope[fn.name]({'tools':['*']},Path('.'),'app-turn',mounted=False)
    merge.assert_not_called()


@pytest.mark.parametrize('strategy',['balanced','multi_source'])
def test_concentrated_search_stays_unsatisfied_until_other_host(monkeypatch,strategy):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY','fixture')
    monkeypatch.setenv('KIROAPI_SEARXNG_ENDPOINT','https://example.org/search')
    monkeypatch.delenv('KIROAPI_SEARCH_ENDPOINT',raising=False)
    client=SafeWebClient(); calls=[]
    def rows(provider,*args):
        calls.append(provider)
        urls={'brave':['https://one.example/a','https://one.example/b','https://one.example/c'],
              'searxng':['https://one.example/d'], 'duckduckgo':['https://two.example/a']}
        return [{'title':'relevant query','url':u} for u in urls.get(provider,[])],{}
    monkeypatch.setattr(client,'_search_rows',rows)
    result=json.loads(client.search('relevant query',strategy=strategy))
    assert 'duckduckgo' in calls
    assert any('two.example' in r['url'] for r in result['results'])


def test_batch_duplicate_fresher_metadata_preserves_all_matches(monkeypatch):
    client=SafeWebClient()
    def search(query,**kw):
        row={'source_id':'same','title':query,'url':'https://one.example/a','provider':'brave',
             'provider_date_status':'outside_window' if query=='first' else 'within_window'}
        return json.dumps({'provider':'brave','filter_status':{},'attempts':[],'results':[row]})
    monkeypatch.setattr(client,'search',search)
    row=json.loads(client.search_many(['first','second'],freshness='week'))['results'][0]
    assert row['provider_date_status']=='within_window'
    assert row['query_indices']==[1,2] and len(row['matches'])==2

@pytest.mark.parametrize('scoped',[False,True])
def test_multi_source_small_pages_same_host_do_not_prove_diversity(monkeypatch,scoped):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY','fixture')
    monkeypatch.setenv('KIROAPI_SEARXNG_ENDPOINT','https://example.org/search')
    monkeypatch.delenv('KIROAPI_SEARCH_ENDPOINT',raising=False)
    client=SafeWebClient(); calls=[]
    def rows(provider,*args):
        calls.append(provider)
        url={'brave':'https://one.example/a','searxng':'https://one.example/b','duckduckgo':'https://two.example/c'}.get(provider)
        return ([{'title':'relevant query','url':url}] if url else []),{}
    monkeypatch.setattr(client,'_search_rows',rows)
    client.search(('site:one.example ' if scoped else '')+'relevant query',strategy='multi_source')
    assert calls==(['brave','searxng'] if scoped else ['brave','searxng','duckduckgo'])


def test_duplicate_url_prefers_recent_observation_and_retains_old_date(monkeypatch):
    from datetime import datetime, timezone, timedelta
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY','fixture')
    monkeypatch.setenv('KIROAPI_SEARXNG_ENDPOINT','https://example.org/search')
    monkeypatch.delenv('KIROAPI_SEARCH_ENDPOINT',raising=False)
    client=SafeWebClient()
    now=datetime.now(timezone.utc)
    old=(now-timedelta(days=400)).isoformat(); fresh=(now-timedelta(days=1)).isoformat()
    def rows(provider,*args):
        if provider=='brave':
            return [{'title':'relevant query','url':'https://one.example/a','published':old}],{}
        if provider=='searxng':
            return [{'title':'relevant','url':'https://one.example/a','published':fresh}],{}
        return [],{}
    monkeypatch.setattr(client,'_search_rows',rows)
    result=json.loads(client.search('relevant query',freshness='week'))['results'][0]
    assert result['provider_date_status']=='within_window'
    assert [x['provider_date_status'] for x in result['provider_matches']]==['outside_window','within_window']
