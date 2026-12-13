import json
from types import SimpleNamespace

import pytest

from kiro_byo.web_tools import SafeWebClient, WebToolError
from kiro_byo.native_tools import NativeToolRuntime, ToolValidationError
from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin


def test_source_id_matches_search_and_read(monkeypatch):
    client = SafeWebClient()
    rows = client._clean_search_rows([{'title':'A','url':'https://EXAMPLE.org:443/a?q=1#x'}], 'brave', 8)
    monkeypatch.setattr(client, '_request_bytes', lambda *a, **kw: ('https://example.org/a?q=1#y','text/plain',b'Evidence'))
    page = json.loads(client.fetch('https://example.org/a?q=1'))
    assert rows[0]['source_id'] == page['source_id']
    assert page['evidence_kind'] == 'page_text'
    assert rows[0]['evidence_kind'] == 'search_snippet'
    assert page['retrieved_at'].endswith('Z')
    assert client._clean_search_rows([{'title':'B','url':'https://example.org/a?q=2'}], 'brave', 8)[0]['source_id'] != page['source_id']


def test_batch_dedup_provenance_and_partial_failure(monkeypatch):
    client = SafeWebClient()
    calls = []
    def search(query, **kwargs):
        calls.append((query, kwargs))
        if query == '失败':
            raise WebToolError('private upstream detail')
        urls = ['https://example.org/a#'+query, 'https://example.org/'+('b' if query == '日本語' else 'c')]
        rows = client._clean_search_rows([{'title':u,'url':u} for u in urls], 'brave', 8)
        return json.dumps({'results':rows,'provider':'brave','filter_status':{},'attempts':[]})
    monkeypatch.setattr(client, 'search', search)
    result = json.loads(client.search_many(['日本語','失败','English'], max_results=3))
    assert result['status'] == 'partial'
    assert [x[0] for x in calls] == ['日本語','失败','English']
    assert all(0 < kw['timeout_seconds'] <= client.timeout_seconds for _,kw in calls)
    assert len(result['results']) == 3
    assert result['results'][0]['query_indices'] == [1,3]
    assert result['queries'][1]['status'] == 'failed'
    assert 'private upstream' not in json.dumps(result)


def test_batch_validation_and_consent(tmp_path, monkeypatch):
    runtime = NativeToolRuntime(tmp_path)
    try:
        args = {'query':'原名','additional_queries':['alias','公式']}
        inv = runtime.validate('web_search', args)
        assert runtime.preflight(inv) == ('search:原名','search:alias','search:公式')
        bridge = AcpToolBridgeMixin()
        meta = bridge._permission_consent_meta(SimpleNamespace(native=runtime,mcp=None,cwd=str(tmp_path)), 'web_search', inv.arguments)
        assert all(q in meta['resource'] for q in ['原名','alias','公式'])
        monkeypatch.setattr(runtime._web,'search_many',lambda queries, **kw: json.dumps({'status':'ok','queries':[{'query':q,'status':'ok'} for q in queries]},ensure_ascii=False))
        assert [x['query'] for x in json.loads(runtime.execute(inv).text)['queries']] == ['原名','alias','公式']
        for bad in [None, 'alias', [''], ['a','b','c'], ['x'*501], ['原名'], ['alias','alias']]:
            with pytest.raises(ToolValidationError):
                runtime.validate('web_search', {'query':'原名','additional_queries':bad})
    finally:
        runtime.close()


def test_batch_cancel_no_further_requests(monkeypatch):
    client = SafeWebClient()
    calls = []
    def search(query, **kw):
        calls.append(query)
        return json.dumps({'results':client._clean_search_rows([{'title':'A','url':'https://example.org'}],'brave',8),'provider':'brave','filter_status':{},'attempts':[]})
    monkeypatch.setattr(client,'search',search)
    result = json.loads(client.search_many(['a','b'], should_interrupt=lambda: bool(calls)))
    assert calls == ['a']
    assert result['status'] == 'partial'
    assert result['queries'][1]['status'] == 'interrupted'


def test_runtime_batch_failed_and_cancelled(tmp_path, monkeypatch):
    import threading
    runtime = NativeToolRuntime(tmp_path)
    event = threading.Event()
    calls = []
    try:
        inv = runtime.validate('web_search', {'query':'a','additional_queries':['b']})
        def fail(query, **kw):
            calls.append(query)
            raise WebToolError('private detail')
        monkeypatch.setattr(runtime._web,'search',fail)
        result = runtime.execute(inv)
        assert result.exit_code == 1 and calls == ['a','b']
        assert json.loads(result.text)['status'] == 'failed'
        calls.clear()
        event.set()
        result = runtime.execute(inv,cancel_event=event)
        assert result.exit_code == 130 and result.interruption == 'cancelled'
        assert calls == [] and result.touched_paths == ()
    finally:
        runtime.close()
