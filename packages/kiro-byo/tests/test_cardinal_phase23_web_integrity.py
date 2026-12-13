"""Offline URL and freshness regressions; no external network requests."""
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest
from kiro_byo.tooling.web_tools import SafeWebClient, WebToolError


@pytest.mark.parametrize('url', ['https://8.8.8.8/a\nb', 'https://8.8.8.8/a\tb',
                                ' https://8.8.8.8/a', 'https://8.8.8.8:0/a'])
def test_fetch_refuses_silently_rewritten_url(url):
    client = SafeWebClient(proxy_mode='direct')
    with pytest.raises(WebToolError):
        client._resolve_public_url(url)


def test_empty_query_redirect_does_not_replay_original_query(monkeypatch):
    client = SafeWebClient(proxy_mode='direct')
    targets = []
    def request(endpoint, **kwargs):
        targets.append(client._request_target(endpoint.parsed))
        if len(targets) == 1:
            return 302, 'text/plain', b'', '?'
        return 200, 'text/plain', b'ok', None
    monkeypatch.setattr(client, '_request_once', request)
    final, _, _ = client._request_bytes('https://8.8.8.8/a?token=original%252F')
    assert targets == ['/a?token=original%252F', '/a']
    assert urlsplit(final).query == ''


def test_invalid_redirect_not_silently_rewritten(monkeypatch):
    client = SafeWebClient(proxy_mode='direct')
    seen = []
    def request(endpoint, **kwargs):
        seen.append(endpoint)
        return 302, 'text/plain', b'', '\t/other'
    monkeypatch.setattr(client, '_request_once', request)
    with pytest.raises(WebToolError):
        client._request_bytes('https://8.8.8.8/start')
    assert len(seen) == 1


def test_search_filters_malformed_targets_without_losing_good_url():
    client = SafeWebClient()
    rows = [{'title': 'bad', 'url': url} for url in (
        'https://example.org:0/a', 'https://example.org/a\nb',
        ' https://example.org/a', 'https://example.org:99999/a')]
    good = 'https://example.org/日本?q=a+b&x=%252F&copy;=2'
    rows.append({'title': 'good', 'url': good})
    assert [r['url'] for r in client._clean_search_rows(rows, 'brave', 8)] == [good]


def test_freshness_single_provider_does_not_rank_explicit_stale_first(monkeypatch):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY','fixture')
    monkeypatch.delenv('KIROAPI_SEARXNG_ENDPOINT', raising=False)
    client = SafeWebClient()
    now = datetime.now(timezone.utc)
    def rows(provider,*args):
        return [{'title':'relevant query', 'url':f'https://example.org/{i}',
                 'published':(now-timedelta(days=age)).isoformat()}
                for i,age in enumerate((400, 1))],{}
    monkeypatch.setattr(client,'_search_rows',rows)
    result=json.loads(client.search('relevant query',freshness='week'))
    assert [r['provider_date_status'] for r in result['results']]==['within_window','outside_window']
    assert len(result['attempts']) == 1


def test_batch_rank_cannot_promote_stale_overlap_over_fresh(monkeypatch):
    client = SafeWebClient()
    def search(query, **kwargs):
        rows = [{'url':'https://example.org/old','source_id':'old','provider':'brave','provider_date_status':'outside_window'},
                {'url':'https://example.org/'+query,'source_id':query,'provider':'brave','provider_date_status':'within_window'}]
        return json.dumps({'results':rows,'provider':'brave','filter_status':{},'attempts':[]})
    monkeypatch.setattr(client,'search',search)
    result=json.loads(client.search_many(['one','two'],freshness='week',max_results=3))
    assert [r['source_id'] for r in result['results']]==['one','two','old']


def test_search_endpoint_fragment_does_not_swallow_query():
    target=SafeWebClient._search_url('https://example.org/search?lang=ja#section',{'q':'東京 & %2F'})
    from urllib.parse import parse_qs
    assert parse_qs(urlsplit(target).query)=={'lang':['ja'],'q':['東京 & %2F']}


def test_redirect_query_ending_with_question_mark_is_not_empty(monkeypatch):
    client = SafeWebClient(proxy_mode='direct')
    targets = []
    def request(endpoint, **kwargs):
        targets.append(client._request_target(endpoint.parsed))
        if len(targets) == 1:
            return 302, 'text/plain', b'', '?q=what?'
        return 200, 'text/plain', b'ok', None
    monkeypatch.setattr(client, '_request_once', request)
    client._request_bytes('https://8.8.8.8/a?old=1')
    assert targets == ['/a?old=1','/a?q=what?']


def test_search_endpoint_query_ending_with_question_mark_is_not_empty():
    from urllib.parse import parse_qs
    target=SafeWebClient._search_url('https://example.org/search?lang=ja?',{'q':'東京'})
    assert parse_qs(urlsplit(target).query)=={'lang':['ja?'],'q':['東京']}


@pytest.mark.parametrize('role,selector', [('worker','mcp__app_office__lookup'),
    ('', '@app:office/lookup'), ('','mcp__app_office__lookup')])
def test_cold_explicit_single_tool_waits_for_projected_server(role,selector):
    from unittest.mock import Mock
    from kiro_byo.runtime.mcp_client import McpManager, ToolBinding
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.host.agent_projection import AgentProjection
    s=Session('s','.', 'fixture', host_options=CrewSessionOptions(crew_managed=True,confirmed=True,orchestration_role=role))
    s.agent=AgentProjection(agent_id='kirocrew-mate-worker' if role else 'ordinary',tools=(selector,),tools_declared=True)
    m=s.mcp=McpManager([],share_catalog=False)
    m.servers={'app:office':object(),'ungranted':object()}
    name='mcp__app_office__lookup'
    def wait(server, *, timeout):
        assert server=='app:office' and 0<=timeout<=8
        m.bindings[name]=ToolBinding(name,server,'lookup','lookup',{'type':'object'})
        m._live_verified_servers.add(server)
        return True
    m.wait_for_live_crew_catalog=Mock(side_effect=wait)
    m.refresh_host_capabilities=Mock()
    runner=TurnRunnerMixin();runner._runtime_event=Mock()
    runner._sync_host_capabilities(s)
    assert [c.args[0] for c in m.wait_for_live_crew_catalog.call_args_list]==['app:office']
    offered={t['function']['name'] for t in runner._active_tools_for_turn(s)}
    assert name in offered
    assert not any(n.startswith('mcp__ungranted__') for n in offered)


def test_balanced_concentrated_hosts_not_satisfied_by_second_same_host(monkeypatch):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY','fixture')
    monkeypatch.setenv('KIROAPI_SEARXNG_ENDPOINT','https://search.example.org/search')
    monkeypatch.delenv('KIROAPI_SEARCH_ENDPOINT',raising=False)
    client=SafeWebClient(); calls=[]
    def rows(provider,*args):
        calls.append(provider)
        host='other.example.org' if provider=='duckduckgo' else 'same.example.org'
        return [{'title':'relevant query','url':f'https://{host}/{provider}/{i}'} for i in range(3)],{}
    monkeypatch.setattr(client,'_search_rows',rows)
    result=json.loads(client.search('relevant query',max_results=8))
    assert calls==['brave','searxng','duckduckgo']
    assert any('other.example.org' in row['url'] for row in result['results'])


def test_freshness_not_a_credibility_claim_and_unknown_retained(monkeypatch):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY','fixture')
    monkeypatch.delenv('KIROAPI_SEARXNG_ENDPOINT',raising=False)
    client=SafeWebClient()
    now=datetime.now(timezone.utc)
    def rows(provider,*args):
        return [{'title':'relevant query','url':'https://example.org/stale','published':(now-timedelta(days=400)).isoformat()},
                {'title':'relevant query','url':'https://example.net/unknown'},
                {'title':'relevant query','url':'https://example.com/new','published':(now-timedelta(days=1)).isoformat()}],{}
    monkeypatch.setattr(client,'_search_rows',rows)
    result=json.loads(client.search('relevant query',freshness='week'))
    assert [r['provider_date_status'] for r in result['results']]==['unknown','within_window','outside_window']


def test_page_reader_empty_query_link_does_not_copy_original_query(monkeypatch):
    client=SafeWebClient()
    url='https://example.org/article?private=original%252F'
    raw=b'<main><a href="?">Clean page</a><a href="?q=what?">Question</a><a href=" /next">Ambiguous</a></main>'
    monkeypatch.setattr(client,'_request_bytes',lambda *a,**kw:(url,'text/html',raw))
    result=json.loads(client.fetch(url))
    assert [row['url'] for row in result['links']]==['https://example.org/article','https://example.org/article?q=what?']


@pytest.mark.parametrize('role,selector', [('worker','mcp__app_office__lookup'),('', '@app:office/lookup')])
def test_real_cold_stdio_explicit_tool_visible_on_first_turn(tmp_path,role,selector):
    import sys
    from unittest.mock import Mock
    from kiro_byo.runtime.mcp_client import McpManager
    from kiro_byo.runtime.turn_runner import TurnRunnerMixin
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.host.crew_session_options import CrewSessionOptions
    from kiro_byo.host.agent_projection import AgentProjection
    peer=tmp_path/'peer.py'
    peer.write_text('''import json,sys,time
for line in sys.stdin:
 r=json.loads(line); i=r.get('id'); method=r.get('method')
 if i is None: continue
 if method=='initialize':
  time.sleep(.08); result={'protocolVersion':'2025-11-25','capabilities':{'tools':{}}}
 elif method=='tools/list': result={'tools':[{'name':'lookup','description':'Echo input','inputSchema':{'type':'object'}}]}
 elif method=='tools/call': result={'content':[{'type':'text','text':json.dumps(r['params']['arguments'],ensure_ascii=False)}]}
 else:
  print(json.dumps({'jsonrpc':'2.0','id':i,'error':{'code':-32601,'message':'not supported'}}),flush=True);continue
 print(json.dumps({'jsonrpc':'2.0','id':i,'result':result},ensure_ascii=False),flush=True)
''',encoding='utf-8')
    s=Session('s',str(tmp_path), 'fixture',host_options=CrewSessionOptions(crew_managed=True,confirmed=True,orchestration_role=role))
    s.agent=AgentProjection(agent_id='kirocrew-mate-worker' if role else 'ordinary',tools=(selector,),tools_declared=True)
    m=s.mcp=McpManager([{'name':'app:office','type':'stdio','command':sys.executable,'args':['-u',str(peer)],
                        'env':[{'name':'PYTHONIOENCODING','value':'utf-8'}]}],share_catalog=False,require_live_catalog=True)
    runner=TurnRunnerMixin(); runner._runtime_event=Mock()
    try:
        assert not m.catalog_ready()
        runner._sync_host_capabilities(s)
        name='mcp__app_office__lookup'
        assert name in {t['function']['name'] for t in runner._active_tools_for_turn(s)}
        args={'url':'https://example.org/a%2Fb?q=%252F&x=a+b','nested':{'text':'中文 日本語','v':[None,False,0]}}
        binding=m.bindings[name]
        outcome=m.call_with_status(name,args,approved_binding=(binding.server_name,binding.tool_name,binding.input_schema))
        assert not outcome.is_error and json.loads(outcome.text)==args
    finally:
        if m._start_scheduled:
            m.start(timeout=5)
        m.close()
