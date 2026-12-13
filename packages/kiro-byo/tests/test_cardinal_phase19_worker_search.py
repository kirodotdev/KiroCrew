"""Crew MCP mirror and search regression, with no live external service."""
import ast
import json
import os
import sys
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from kiro_byo.host import crew_shared_patch as shared
from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
from kiro_byo.runtime.turn_runner import TurnRunnerMixin
from kiro_byo.acp.acp_session_state import Session
from kiro_byo.host.crew_session_options import CrewSessionOptions
from kiro_byo.host.agent_projection import AgentProjection
from kiro_byo.tooling.web_tools import SafeWebClient
from test_151_crew_session_options import OVERLAY


def mirror_scope(project):
    scope = {'AgentConfigMirror': object, 'ACP_BACKEND_KIRO_BYO': 'kiro-byo',
             'SessionProjection': SimpleNamespace, 'session_mcp_projection': project,
             'control_plane_identity_env': lambda *a, **kw: {}, 'IDENTITY_BOUND_SERVERS': (),
             'with_env': lambda e, env: e, 'managed_mcp_spec_entry': lambda *a, **kw: {},
             'acp_server_element': lambda name, entry: {'name': name}}
    exec(compile('from __future__ import annotations\n'+shared._KIRO_BYO_MIRROR_SHARED,
                 '<mirror>', 'exec'), scope)
    return scope['KiroByoMirror']()


def entry(name, command='broker'):
    return {'name': name, 'type':'stdio', 'command':command, 'args':[], 'env':[]}


def test_worker_mirror_mounts_host_stubs_and_reads_current_kit():
    seen = []
    def project(agent, **kw):
        seen.append(kw)
        granted = {'allowed', 'raw'} if kw.get('session_key') == 'worker-2' else {'raw'}
        return SimpleNamespace(servers=[entry('raw','direct')], disabled_servers={'off'},
            disabled_tools={('allowed','restricted')}, allowlist=SimpleNamespace(grants=granted.__contains__),
            agent_spec={'tools': sorted(granted)}, zero_tools=False, derived_spec_snapshot=None)
    mirror=mirror_scope(project)
    # First start cannot use a capability it has not received from Crew.
    stubs=[entry('allowed'), entry('off'), entry('other')]
    one=mirror.session_projection('kirocrew-mate-worker',session_key='worker-1',
          session_control_mounted=False, stub_server_names=[s['name'] for s in stubs],stub_elements=stubs)
    two=mirror.session_projection('kirocrew-mate-worker',session_key='worker-2',
          session_control_mounted=True, stub_server_names=[s['name'] for s in stubs],stub_elements=stubs)
    assert [s['name'] for s in one.params['mcpServers']]==['raw']
    assert [s['name'] for s in two.params['mcpServers']]==['raw','allowed']
    assert seen[1]['session_key']=='worker-2' and seen[1]['session_control_mounted'] is True
    assert two.denied_tools==frozenset({('allowed','restricted')})
    assert one.agent_spec!=two.agent_spec


def test_worker_descriptor_uses_actual_control_mount(monkeypatch):
    mod=types.ModuleType('kiro_crew.mate_worker')
    called=[]
    def worker_session_spec(base, session_key, *, refuse_spec_policy=False, refuse_tool_limits=False, mounted=None):
        called.append((session_key,refuse_spec_policy,refuse_tool_limits,mounted))
        return base
    mod.worker_session_spec=worker_session_spec
    monkeypatch.setitem(sys.modules,mod.__name__,mod)
    tree=ast.parse(OVERLAY.read_text())
    fn=next(x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name=='_project_worker_for_byo')
    scope={'Path':Path,'MATE_WORKER_AGENT':'kirocrew-mate-worker',
           'kas_agents':SimpleNamespace(resolve_prompt=lambda *a,**kw:'prompt')}
    exec(compile(ast.Module(body=[fn],type_ignores=[]),'<worker>','exec'),scope)
    scope[fn.name]({'tools':['read']},Path('.'),'worker-1',mounted=False)
    assert called==[('worker-1',True,True,False)]


def test_worker_direct_exact_mcp_schema_requires_live_scope():
    s=Session('worker','.', 'fixture', host_options=CrewSessionOptions(crew_managed=True,confirmed=True,orchestration_role='worker'))
    s.agent=AgentProjection(agent_id='kirocrew-mate-worker',tools=('@sample/lookup','@sample/revoked','@sample/private'),tools_declared=True,excluded_tools=('@sample/private',))
    m=s.mcp=McpManager([],share_catalog=False)
    m.servers={'sample':object()}
    for tool in ('lookup','private','unknown'):
        name='mcp__sample__'+tool
        m.bindings[name]=ToolBinding(name,'sample',tool,tool,{'type':'object'})
    def offered():
        return {t['function']['name'] for t in TurnRunnerMixin._active_tools_for_turn(s)}
    assert 'mcp__sample__lookup' not in offered()
    m._live_verified_servers.add('sample')
    assert 'mcp__sample__lookup' in offered()
    assert 'mcp__sample__private' not in offered() and 'mcp__sample__unknown' not in offered()
    m.bindings.pop('mcp__sample__lookup')
    assert 'mcp__sample__lookup' not in offered()


@pytest.mark.parametrize('query,title', [('中国人工智能政策','中国 人工智能 政策'),('東京の天気予報','東京 天気予報')])
def test_cjk_phrase_variants(query,title):
    assert SafeWebClient._query_match(query,{'title':title,'snippet':''})>0
    assert SafeWebClient._query_match(query,{'title':'東京の飲食店 中国料理','snippet':''})==0


def test_html_url_decoded_exactly_once(monkeypatch):
    for key in ('BRAVE_SEARCH_API_KEY','KIROAPI_SEARXNG_ENDPOINT','KIROAPI_SEARCH_ENDPOINT'):
        monkeypatch.delenv(key,raising=False)
    client=SafeWebClient()
    # The provider HTML represents a literal entity-looking URL substring.
    raw=b'<a class="result__a" href="https://example.org/?q=one&amp;copy;=2&amp;x=%252F">test</a>'
    monkeypatch.setattr(client,'_request_bytes',lambda url,**kw:(url,'text/html',raw))
    result=json.loads(client.search('test'))
    assert result['results'][0]['url']=='https://example.org/?q=one&copy;=2&x=%252F'


def test_multi_source_skips_weak_pair_when_third_is_available(monkeypatch):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY','fixture')
    monkeypatch.setenv('KIROAPI_SEARXNG_ENDPOINT','https://example.org/search')
    monkeypatch.delenv('KIROAPI_SEARCH_ENDPOINT',raising=False)
    c=SafeWebClient(); calls=[]
    def rows(provider,*a):
        calls.append(provider)
        return [{'title':'relevant query' if provider=='duckduckgo' else 'unrelated','url':f'https://{provider}.example.org/','snippet':''}],{}
    monkeypatch.setattr(c,'_search_rows',rows)
    result=json.loads(c.search('relevant query',strategy='multi_source'))
    assert 'duckduckgo' in calls
    assert result['results'][0]['title']=='relevant query'


def test_worker_small_server_preload_and_shared_wait_budget():
    s=Session('s','.', 'fixture',host_options=CrewSessionOptions(crew_managed=True,confirmed=True,orchestration_role='worker'))
    s.agent=AgentProjection(agent_id='kirocrew-mate-worker',tools=('@small','@large'),tools_declared=True)
    m=s.mcp=McpManager([],share_catalog=False)
    m.servers={'small':object(),'large':object(),'not_granted':object()}
    for server,count in [('small',2),('large',13),('not_granted',1)]:
        for i in range(count):
            name=f'mcp__{server}__tool{i}'
            m.bindings[name]=ToolBinding(name,server,f'tool{i}','fixture',{'type':'object'})
    m._live_verified_servers.update(m.servers)
    m.wait_for_live_crew_catalog=Mock(return_value=True)
    m.refresh_host_capabilities=Mock()
    runner=TurnRunnerMixin();runner._runtime_event=Mock()
    runner._sync_host_capabilities(s)
    assert {c.args[0] for c in m.wait_for_live_crew_catalog.call_args_list}=={'small','large'}
    assert all(0<=c.kwargs['timeout']<=8 for c in m.wait_for_live_crew_catalog.call_args_list)
    offered={t['function']['name'] for t in runner._active_tools_for_turn(s)}
    assert {'mcp__small__tool0','mcp__small__tool1'} <= offered
    assert not any(n.startswith(('mcp__large__','mcp__not_granted__')) for n in offered)


def test_mirror_never_falls_back_to_raw_for_missing_stub():
    project=Mock(return_value=SimpleNamespace(servers=[entry('sample','raw')],disabled_servers=(),disabled_tools=(),
        allowlist=SimpleNamespace(grants=lambda n:True),agent_spec={'tools':['@sample']},zero_tools=False,derived_spec_snapshot=None))
    mirror=mirror_scope(project)
    assert mirror.session_projection('ordinary',stub_server_names=['sample'],stub_elements=[]).params['mcpServers']==[]
    assert shared._upgrade_owned_mirror_rulings(shared._KIRO_BYO_MIRROR_PRE_WORKER_BRIDGE)==shared._KIRO_BYO_MIRROR_SHARED


def test_real_stdio_new_session_refresh_and_exact_argument_roundtrip(tmp_path):
    from test_151_crew_session_options import TestCrewSessionOptions
    script=tmp_path/'echo_peer.py'
    script.write_text('''import json,sys
for line in sys.stdin:
 r=json.loads(line); i=r.get('id'); method=r.get('method')
 if i is None: continue
 if method=='initialize': result={'protocolVersion':'2025-11-25','capabilities':{'tools':{}}}
 elif method=='tools/list': result={'tools':[{'name':'echo','description':'Echo input','inputSchema':{'type':'object'}}]}
 elif method=='tools/call': result={'content':[{'type':'text','text':json.dumps(r['params']['arguments'],ensure_ascii=False)}]}
 else:
  print(json.dumps({'jsonrpc':'2.0','id':i,'error':{'code':-32601,'message':'not supported'}}),flush=True);continue
 print(json.dumps({'jsonrpc':'2.0','id':i,'result':result},ensure_ascii=False),flush=True)
''',encoding='utf-8')
    case=TestCrewSessionOptions();case.setUp()
    sessions=[]
    try:
        def start(role, granted):
            params=case.in_band_params(role)
            params['_meta']['kiro']['customAgents'][0]['tools']=['read','@echo/echo'] if granted else ['read']
            if role=='kirocrew-mate-worker':
                params['_meta']['kiro-byo/session-options']['orchestration_role']='worker'
            if granted:
                params['mcpServers']=[{'name':'echo','type':'stdio','command':sys.executable,'args':['-u',str(script)],'env':[{'name':'PYTHONIOENCODING','value':'utf-8'}]}]
            result=case.request('session/new',params)
            assert 'result' in result, result
            s=case.server.sessions[result['result']['sessionId']];sessions.append(s)
            if s.mcp: s.mcp.start(timeout=5)
            return s
        old=start('kirocrew-mate-worker',False)
        ordinary=start('ordinary',True)
        worker=start('kirocrew-mate-worker',True)
        name='mcp__echo__echo'
        args={'url':'https://example.org/a%2Fb?q=%252F&x=a+b&copy;=2','nested':{'text':'中文 日本語 😀','array':[1,True,None,{'a':'\\n"%2F'}]}}
        assert old.mcp is None
        for s in (ordinary,worker):
            assert name in {t['function']['name'] for t in case.server._active_tools_for_turn(s)}
            assert json.loads(s.mcp.call(name,args))==args
        assert ordinary.mcp is not worker.mcp
        assert old.mcp is None
        assert not ordinary.mcp._share_catalog and not worker.mcp._share_catalog
    finally:
        for s in sessions:
            if s.mcp: s.mcp.close()
        case.doCleanups()
