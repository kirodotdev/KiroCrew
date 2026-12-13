import json
import threading
from types import SimpleNamespace

import pytest
from kiro_byo.native_tools import NativeToolRuntime, NativeToolError, ToolValidationError
from kiro_byo.web_tools import SafeWebClient
from kiro_byo.acp.acp_tool_bridge import AcpToolBridgeMixin

@pytest.fixture
def runtime(tmp_path):
    rt = NativeToolRuntime(tmp_path)
    yield rt
    rt.close()


def test_stream_read_windows_encoding(runtime, tmp_path):
    (tmp_path / '日本語.log').write_bytes('開始\r\n日本語\r\n終わり\r\n'.encode('cp932'))
    args = {'path': '日本語.log', 'mode': 'stream', 'encoding': 'cp932', 'offset': 2, 'limit': 1}
    result = runtime.execute(runtime.validate('read', args)).text
    assert '2: 日本語' in result and 'offset=3' in result


def test_stream_bounded_large_file(runtime, tmp_path, monkeypatch):
    p = tmp_path / 'large.log'
    with p.open('wb') as f:
        f.write(b'x' * (5 * 1024 * 1024) + b'\r\nnext\r\n')
    monkeypatch.setattr(runtime, '_file_bytes', lambda p: pytest.fail('full file read'))
    result = runtime.execute(runtime.validate('read', {'path': 'large.log', 'mode': 'stream', 'offset': 2})).text
    assert '2: next' in result


def test_stream_bom_and_cancel(runtime, tmp_path):
    (tmp_path / 'script.ps1').write_bytes('α\r\nβ\r\n'.encode('utf-16'))
    inv = runtime.validate('read', {'path': 'script.ps1', 'mode': 'stream'})
    assert '2: β' in runtime.execute(inv).text
    event = threading.Event(); event.set()
    assert runtime.execute(inv, cancel_event=event).exit_code == 130


def test_stream_disallows_hash_and_binary(runtime, tmp_path):
    with pytest.raises(ToolValidationError):
        runtime.validate('read', {'path':'x', 'mode':'stream', 'include_sha256':True})
    (tmp_path/'x').write_bytes(b'hello\x00world')
    with pytest.raises(NativeToolError):
        runtime.execute(runtime.validate('read', {'path':'x','mode':'stream'}))


def test_web_find_offset_and_budget(monkeypatch):
    client = SafeWebClient()
    page = ('a'*1500+' TARGET '+'b'*1500+' target '+'c'*1500).encode()
    monkeypatch.setattr(client, '_request_bytes', lambda url: (url,'text/plain',page))
    r = json.loads(client.fetch('https://example.org', find='target', max_chars=1000))
    assert r['find']['matches'][0]['offset'] == 1501
    assert r['next_offset'] == 1507
    assert len(r['content']) <= 1000
    s = json.loads(client.fetch('https://example.org', find='target', offset=r['next_offset'], expected_sha256=r['content_sha256'], max_chars=1000))
    assert s['find']['matches'][0]['offset'] == 3009
    assert json.loads(client.fetch('https://example.org', find='missing'))['status'] == 'no_match'


def test_domain_filter_fails_closed(monkeypatch):
    client = SafeWebClient()
    monkeypatch.setattr(client, '_search_rows', lambda *a: ([{'title':'bad','url':'https://example.com.evil.org/a'},{'title':'good','url':'https://docs.example.com/a'}],{}))
    r = json.loads(client.search('query', domains=['example.com'], max_results=1))
    assert [x['title'] for x in r['results']] == ['good']
    assert r['filter_status']['domains'] == 'locally_enforced'


def test_domain_filter_validation_and_consent(runtime):
    for d in [['https://example.com'], ['*.example.com'], ['localhost'], ['a.com/path'], ['127.0.0.1']]:
        with pytest.raises(ToolValidationError):
            runtime.validate('web_search', {'query':'x','domains':d})
    inv = runtime.validate('web_search', {'query':'x','domains':['Example.COM']})
    assert inv.arguments['domains'] == ['example.com']
    meta = AcpToolBridgeMixin()._permission_consent_meta(SimpleNamespace(native=runtime,mcp=None,cwd=str(runtime.workspace_root)), 'web_search', inv.arguments)
    assert 'example.com' in meta['resource']


def test_batch_consent_contains_every_path(runtime):
    paths = [f'file{i}.txt' for i in range(8)]
    meta = AcpToolBridgeMixin()._permission_consent_meta(SimpleNamespace(native=runtime,mcp=None,cwd=str(runtime.workspace_root)), 'read_files', {'paths':paths})
    assert all(p in meta['resource'] for p in paths)


def test_stream_document_not_raw_text(runtime, tmp_path):
    (tmp_path/'report.pdf').write_bytes(b'%PDF-1.7\nSome header')
    with pytest.raises(NativeToolError, match='authorized Crew'):
        runtime.execute(runtime.validate('read', {'path':'report.pdf','mode':'stream','encoding':'cp1252'}))
