"""Quality-aware search and bounded MCP stdio regressions (offline)."""
import json
import sys
from pathlib import Path

import pytest
from kiro_byo.web_tools import SafeWebClient, WebToolError
from kiro_byo.runtime.mcp_transports import StdioMcpServer, McpTransportError

@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in ('BRAVE_SEARCH_API_KEY','KIROAPI_SEARXNG_ENDPOINT','KIROAPI_SEARCH_ENDPOINT'):
        monkeypatch.delenv(key,raising=False)


def row(title, url, snippet=''):
    return {'title':title,'url':url,'snippet':snippet}

@pytest.mark.parametrize('query,title', [('大肥鱼','DeepSeek 大肥鱼社区'),('日本語','日本語の資料'),('ＡＩ Model','AI model release'),('한국어','한국어 문서'),('العربية','معلومات العربية')])
def test_weak_primary_uses_independent_fallback(monkeypatch,query,title):
    client=SafeWebClient(); calls=[]
    def search(provider,*args):
        calls.append(provider)
        if provider=='duckduckgo':
            return [row('Unrelated','https://example.org/a'),row('Generic','https://example.org/b')],{'freshness':'not_applied'}
        assert provider=='bing_rss'
        return [row(title,'https://example.org/a#top'),row(title,'https://community.example.net/thread')],{'freshness':'not_requested'}
    monkeypatch.setattr(client,'_search_rows',search)
    result=json.loads(client.search(query,max_results=3))
    assert calls==['duckduckgo','bing_rss']
    assert result['provider']=='bing_rss'
    assert result['attempts'][0]['status']=='low_lexical_match'
    assert result['attempts'][1]['status']=='same_engine_skipped'
    assert result['results'][0]['title']==title
    assert result['results'][0]['provider_matches']==[{'provider':'duckduckgo','rank':1},{'provider':'bing_rss','rank':1}]
    assert result['results'][0]['lexical_match']=='present'
    assert result['results'][-1]['lexical_match']=='none'
    assert len(result['results'])==3
    assert len(result['provider_filters'])==2


def test_relevant_primary_stops_and_no_domain_bias(monkeypatch):
    client=SafeWebClient();calls=[]
    def search(provider,*args):
        calls.append(provider)
        return [row('相关术语','https://baike.baidu.com/item/1'),row('相关术语','https://docs.example.org/2')],{}
    monkeypatch.setattr(client,'_search_rows',search)
    result=json.loads(client.search('相关术语'))
    assert calls==['duckduckgo']
    assert [r['url'] for r in result['results']]==['https://baike.baidu.com/item/1','https://docs.example.org/2']


def test_synonyms_preserved_and_cancel_stops_fallback(monkeypatch):
    client=SafeWebClient();calls=[]
    def search(provider,*args):
        calls.append(provider)
        return [row('translated alias','https://example.org/a')],{}
    monkeypatch.setattr(client,'_search_rows',search)
    result=json.loads(client.search('原始名称',should_interrupt=lambda:bool(calls)))
    assert calls==['duckduckgo']
    assert result['results'][0]['lexical_match']=='none'
    assert result['attempts'][-1]['status']=='interrupted'


def test_operator_and_word_boundary():
    match=SafeWebClient._query_match
    assert match('site:example.org art',row('cart','','example.org'))==0
    assert match('site:example.org',row('cart','','example.org'))==-1
    assert match('"ＡＩ"',row('AI release','',''))==2


PEER='''import sys,json
for line in sys.stdin.buffer:
    r=json.loads(line); method=r.get('method'); i=r.get('id')
    if i is None: continue
    if method=='server/discover':
        msg={'id':i,'error':{'code':-32601,'message':'legacy'}}
    elif method=='initialize':
        msg={'id':i,'result':{'protocolVersion':'2025-11-25','capabilities':{'tools':{}}}}
    elif method=='tools/list':
        msg={'id':i,'result':{'tools':[{'name':'echo','inputSchema':{'type':'object'}}]}}
    elif method=='tools/call':
        if r['params']['arguments'].get('oversize'):
            sys.stdout.buffer.write(b'x'*8192);sys.stdout.buffer.flush();continue
        for n in range(100):
            print(json.dumps({'method':'notifications/progress','params':{'progress':n}}),flush=True)
            print(json.dumps({'id':i+100+n,'result':{'stale':True}}),flush=True)
        msg={'id':i,'result':{'content':[{'type':'text','text':r['params']['arguments']['text']}]}}
    else: continue
    print(json.dumps({'jsonrpc':'2.0',**msg},ensure_ascii=False),flush=True)
'''

@pytest.fixture
def peer(tmp_path):
    script=tmp_path/'peer.py';script.write_text(PEER,encoding='utf-8')
    srv=StdioMcpServer('fixture',sys.executable,['-u',str(script)],{'PYTHONIOENCODING':'utf-8'})
    try:
        yield srv
    finally:
        srv.close()


def test_real_stdio_unicode_and_unsolicited_reply_flood(peer):
    peer.start()
    assert peer.tools[0]['name']=='echo'
    for text in ('中文、日本語、😀','second'):
        assert peer.call('echo',{'text':text})['content'][0]['text']==text
    assert peer._responses.empty()
    assert peer._responses.maxsize==2


def test_real_stdio_oversize_no_newline_fails_without_replay(peer,monkeypatch):
    monkeypatch.setattr('kiro_byo.runtime.mcp_transports.MAX_STDIO_MESSAGE_BYTES',1024)
    peer.start()
    proc=peer.process
    with pytest.raises(McpTransportError,match='connection closed'):
        peer.call('echo',{'oversize':True})
    assert peer.process is proc and not peer.is_running()
    peer.close()
    assert proc.poll() is not None


def test_explicit_multi_source_uses_two_backends_even_when_first_relevant(monkeypatch):
    client=SafeWebClient(); calls=[]
    def search(provider,*args):
        calls.append(provider)
        return [row('模型资料',f'https://{provider.replace("_","-")}.example.org/a')],{}
    monkeypatch.setattr(client,'_search_rows',search)
    result=json.loads(client.search('模型资料',strategy='multi_source'))
    assert calls==['duckduckgo','bing_rss']
    assert result['strategy']=='multi_source'
    assert result['provider']=='duckduckgo'
    assert len(result['results'])==2


def test_explicit_multi_source_crew_permission_and_validation(tmp_path):
    from types import SimpleNamespace
    from kiro_byo.native_tools import NativeToolRuntime, ToolValidationError
    from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin
    runtime=NativeToolRuntime(tmp_path)
    try:
        inv=runtime.validate('web_search',{'query':'原名','additional_queries':['alias'],'strategy':'multi_source','domains':['example.org']})
        meta=AcpToolBridgeMixin()._permission_consent_meta(SimpleNamespace(native=runtime,mcp=None,cwd=str(tmp_path)), 'web_search',inv.arguments)
        assert json.loads(meta['resource'])=={'queries':['原名','alias'],'domains':['example.org'],'strategy':'multi_source'}
        with pytest.raises(ToolValidationError):
            runtime.validate('web_search',{'query':'q','strategy':'always_all'})
    finally:
        runtime.close()

@pytest.mark.parametrize('query,domains,expected', [
    ('模型资料',None,['duckduckgo','bing_rss']),
    ('site:example.org 模型资料',None,['duckduckgo']),
    ('模型资料',['example.org'],['duckduckgo']),
])
def test_host_concentration_supplements_only_unscoped_search(monkeypatch,query,domains,expected):
    client=SafeWebClient(); calls=[]
    def search(provider,*args):
        calls.append(provider)
        if provider=='duckduckgo':
            return [row('模型资料',f'https://example.org/{n}') for n in range(3)],{}
        return [row('模型资料','https://independent.example.net/source')],{}
    monkeypatch.setattr(client,'_search_rows',search)
    result=json.loads(client.search(query,domains=domains,max_results=8))
    assert calls==expected
    if len(expected)>1:
        assert result['attempts'][0]['status']=='concentrated_hosts'
        assert len(result['results'])==4
        assert result['provider']=='duckduckgo'
    else:
        assert result['attempts'][0]['status']=='ok'
