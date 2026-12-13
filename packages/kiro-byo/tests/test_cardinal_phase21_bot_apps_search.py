"""Bot app projection handoff and freshness regressions, no external requests."""
import ast
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import sys
import types
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

import pytest

from kiro_byo.host import backend_patch, crew_shared_patch
from kiro_byo.tooling.web_tools import SafeWebClient
from test_cardinal_phase19_worker_search import mirror_scope, OVERLAY, entry


def _descriptor():
    tree = ast.parse(OVERLAY.read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_bot_app_descriptor_spec')
    scope = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), '<descriptor>', 'exec'), scope)
    return scope[fn.name]


def test_mirror_uses_crew_bot_eligibility_and_one_projection(monkeypatch):
    mod = types.ModuleType('kiro_crew.bot_chat_app_tools')
    mod.carries_app_tools = Mock(side_effect=lambda a,k,b: a=='kirocrew-mate-conductor' and k=='bot-1' and b=='kiro-byo')
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    projection = Mock(side_effect=lambda agent, **kw: SimpleNamespace(
        servers=[entry('app:server')] if kw.get('bot_app_tools_carried') else [],
        allowlist=SimpleNamespace(grants=lambda n: True), disabled_servers=(), disabled_tools=(),
        agent_spec={'tools':['read','@app:server']} if kw.get('bot_app_tools_carried') else {'tools':['read']},
        zero_tools=False, derived_spec_snapshot=None))
    mirror = mirror_scope(projection)
    result = mirror.session_projection('kirocrew-mate-conductor', session_key='bot-1')
    assert [e['name'] for e in result.params['mcpServers']]==['app:server']
    assert result.agent_spec['tools']==['read','@app:server']
    projection.assert_called_once()
    assert projection.call_args.kwargs['bot_app_tools_carried'] is True
    assert mirror.session_projection('kirocrew-mate-conductor',session_key='other').params['mcpServers']==[]
    assert mirror.session_projection('kirocrew-mate-worker',session_key='bot-1').params['mcpServers']==[]
    assert mod.carries_app_tools.call_count==2


def test_descriptor_uses_only_final_mount_and_does_not_mutate_base():
    base={'tools':['read'],'prompt':'x','excludedTools':['@app:allowed/write']}
    projected={**base,'tools':['read','@app:allowed','@app:revoked']}
    result=_descriptor()(base,(projected,None,('app:allowed',)))
    assert result['tools']==['read','@app:allowed']
    assert result['excludedTools']==base['excludedTools']
    assert base['tools']==['read']


@pytest.mark.parametrize('projected', [
    {'tools':['read','shell']}, {'tools':['*']}, {'tools':['read','@app:*']},
    {'tools':['read'],'excludedTools':['shell']}, {'tools':['read'],'prompt':'changed'},
])
def test_descriptor_refuses_changed_base_or_non_app_grant(projected):
    with pytest.raises(RuntimeError):
        _descriptor()({'tools':['read']},(projected,None,('app:server',)))


def test_descriptor_missing_handoff_refuses():
    with pytest.raises(RuntimeError,match='snapshot missing'):
        _descriptor()({'tools':['read']},None)


def test_host_new_load_setup_snapshot_seams_from_supplied_source():
    archive=os.getenv('BYO_CREW_SOURCE_ZIP')
    if not archive:
        pytest.skip('Crew source archive not supplied')
    with zipfile.ZipFile(archive) as z:
        for rel in (backend_patch._SESSION_CREATE,backend_patch._SESSION_LOAD,backend_patch._SESSION_SETUP):
            original=z.read(rel.removeprefix('src/')).decode('utf-8-sig')
            patched=backend_patch.patch_text(rel,original)
            compile(patched,rel,'exec')
            assert backend_patch.patch_text(rel,patched)==patched
            assert 'byo_mirror_snapshot' in patched
            if rel!=backend_patch._SESSION_SETUP:
                assert backend_patch._BOT_SNAPSHOT_ARG in patched
            assert backend_patch.inspect(rel,patched).state=='patched'
    assert crew_shared_patch._upgrade_owned_mirror_rulings(crew_shared_patch._KIRO_BYO_MIRROR_PRE_BOT_APPS)==crew_shared_patch._KIRO_BYO_MIRROR_SHARED


def test_explicit_bot_app_cold_catalogue_and_visibility():
    from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.host.agent_projection import AgentProjection
    s=Session('bot','.', 'fixture', host_options=CrewSessionOptions(crew_managed=True,confirmed=True,orchestration_role='conductor'))
    s.agent=AgentProjection(agent_id='kirocrew-mate-conductor',tools=('@app:office',),tools_declared=True,excluded_tools=('@app:office/private',))
    m=s.mcp=McpManager([],share_catalog=False)
    m.servers={'app:office':object(),'app:other':object()}
    for server,tool in [('app:office','lookup'),('app:office','private'),('app:other','lookup')]:
        name='mcp__'+server.replace(':','_')+'__'+tool
        m.bindings[name]=ToolBinding(name,server,tool,tool,{'type':'object'})
    m._live_verified_servers.update(m.servers)
    m.wait_for_live_crew_catalog=Mock(return_value=True)
    m.refresh_host_capabilities=Mock()
    runner=TurnRunnerMixin();runner._runtime_event=Mock()
    runner._sync_host_capabilities(s)
    assert [c.args[0] for c in m.wait_for_live_crew_catalog.call_args_list]==['app:office']
    offered={t['function']['name'] for t in runner._active_tools_for_turn(s)}
    assert 'mcp__app_office__lookup' in offered
    assert 'mcp__app_office__private' not in offered and 'mcp__app_other__lookup' not in offered


def test_freshness_stale_primary_falls_back_without_dropping_old_evidence(monkeypatch):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY','fixture')
    monkeypatch.setenv('KIROAPI_SEARXNG_ENDPOINT','https://example.org/search')
    monkeypatch.delenv('KIROAPI_SEARCH_ENDPOINT',raising=False)
    client=SafeWebClient(); calls=[]
    now=datetime.now(timezone.utc)
    def rows(provider,*args):
        calls.append(provider)
        date=(now-timedelta(days=400 if provider=='brave' else 1)).isoformat()
        return [{'title':'relevant query','url':f'https://{provider}.example.org/','published':date}],{'freshness':'requested'}
    monkeypatch.setattr(client,'_search_rows',rows)
    result=json.loads(client.search('relevant query',freshness='week'))
    assert calls==['brave','searxng']
    assert result['provider']=='searxng'
    assert result['attempts'][0]['status']=='dated_outside_window'
    assert [r['provider_date_status'] for r in result['results']]==['within_window','outside_window']


@pytest.mark.parametrize('value,expected', [('2025-01-01','outside_window'),('2026-12-09','within_window'),('2026-12-10','unknown'),('2026-12-08T12:00:00','unknown'),('Wed, 09 Dec 2026 10:00:00 GMT','within_window'),('2 days ago','unknown'),('2026-12-11T00:00:00Z','unknown')])
def test_provider_date_status_is_conservative(value,expected):
    assert SafeWebClient._provider_date_status({'provider_date':value},'week',datetime(2026,12,10,12,tzinfo=timezone.utc))==expected


def test_real_bot_app_alias_new_session_and_host_approval(tmp_path):
    from test_151_crew_session_options import TestCrewSessionOptions
    from kiro_byo.providers.base import ToolCall
    from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin
    script=tmp_path/'app_peer.py'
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
        def start(granted):
            params=case.in_band_params('kirocrew-mate-conductor')
            params['_meta']['kiro-byo/session-options']['orchestration_role']='conductor'
            base={'tools':['read']}
            projected={**base,'tools':['read','@app:office']}
            descriptor=_descriptor()(base,(projected,None,('app:office',) if granted else ()))
            params['_meta']['kiro']['customAgents'][0]['tools']=descriptor['tools']
            if granted:
                params['mcpServers']=[{'name':'app:office','type':'stdio','command':sys.executable,'args':['-u',str(script)],'env':[{'name':'PYTHONIOENCODING','value':'utf-8'}]}]
            reply=case.request('session/new',params)
            assert 'result' in reply, reply
            s=case.server.sessions[reply['result']['sessionId']];sessions.append(s)
            if s.mcp: s.mcp.start(timeout=5)
            return s
        old=start(False); current=start(True); after_revoke=start(False)
        name='mcp__app_office__echo'
        assert old.mcp is None and after_revoke.mcp is None
        assert name in {t['function']['name'] for t in case.server._active_tools_for_turn(current)}
        assert AcpToolBridgeMixin._tool_identity(current,name)==('app:office','echo')
        args={'url':'https://example.org/a%2Fb?q=%252F&x=a+b','nested':{'text':'中文 日本語','arr':[True,None,'"%2F']}}
        approval=Mock(return_value=False)
        case.server._request_tool_permission=approval
        case.server._emit_tool_status=Mock()
        case.server._runtime_event=Mock()
        denied,_,_=case.server._execute_mcp_tool(current,ToolCall('call1',name,'{}'),args)
        assert 'Permission denied' in denied
        approval.assert_called_once_with(current,'call1',name,args)
        approval.return_value=True
        result,_,_=case.server._execute_mcp_tool(current,ToolCall('call2',name,'{}'),args)
        assert json.loads(result)==args
        assert approval.call_count==2
        assert old.mcp is None and after_revoke.mcp is None
    finally:
        for s in sessions:
            if s.mcp: s.mcp.close()
        case.doCleanups()
