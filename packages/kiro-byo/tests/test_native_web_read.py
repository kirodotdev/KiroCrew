import json
import pytest

from kiro_byo.web_tools import SafeWebClient, WebToolError


def page(monkeypatch, raw, content_type='text/html', url='https://example.org/article'):
    client = SafeWebClient()
    monkeypatch.setattr(client, '_request_bytes', lambda *a, **kw: (url, content_type, raw))
    return client


def test_article_metadata_and_links(monkeypatch):
    raw = '''<html lang="ja"><head><meta charset="utf-8"><title>記事</title>
    <meta property="article:published_time" content="2026-11-30T12:00:00+09:00">
    <meta property="article:modified_time" content="2026-12-01">
    <link rel="canonical" href="/official"></head><body><header>navigation</header>
    <nav>menu</nav><main><article><header><h1>モデルの発表</h1></header>
    <p>重要な内容<a href="/source">出典</a>です。</p><div hidden>hidden text</div>
    <script>bad script</script><p><a href="javascript:alert(1)">bad link</a></p>
    <a href="http://127.0.0.1/">local</a><p>本文の最後</p></article></main><footer>footer</footer></body></html>'''.encode()
    result = json.loads(page(monkeypatch, raw).fetch('https://example.org/old'))
    assert result['final_url'] == 'https://example.org/article'
    assert result['title'] == '記事'
    assert result['language'] == 'ja'
    assert result['metadata']['published'] == '2026-11-30T12:00:00+09:00'
    assert result['metadata']['canonical_url'] == 'https://example.org/official'
    assert result['extraction'] == 'main'
    assert '重要な内容出典です。' in result['content']
    assert 'モデルの発表' in result['content']
    assert all(x not in result['content'] for x in ('navigation', 'menu', 'hidden text', 'bad script', 'footer'))
    assert result['links'] == [{'url': 'https://example.org/source', 'text': '出典'}]
    assert result['trust'] == 'untrusted_web_content'


def test_charset_and_plain_text(monkeypatch):
    raw = '<html><head><meta charset="shift_jis"><title>日本語</title></head><body>本文</body></html>'.encode('shift_jis')
    result = json.loads(page(monkeypatch, raw).fetch('https://example.org'))
    assert result['title'] == '日本語' and result['content'] == '本文'
    result = json.loads(page(monkeypatch, '你好\nالعربية'.encode('utf-16'), 'text/plain').fetch('https://example.org'))
    assert result['content'] == '你好\nالعربية'


def test_pagination_and_changed_content(monkeypatch):
    text = '段落\n' * 500
    client = page(monkeypatch, text.encode(), 'text/plain')
    a = json.loads(client.fetch('https://example.org', max_chars=1000))
    b = json.loads(client.fetch('https://example.org', max_chars=1000, offset=a['next_offset'], expected_sha256=a['content_sha256']))
    assert a['truncated'] and a['next_offset'] == 1000
    assert a['content'] + b['content'] == text.strip()
    assert b['next_offset'] is None
    monkeypatch.setattr(client, '_request_bytes', lambda *a, **kw: ('https://example.org', 'text/plain', b'changed'))
    with pytest.raises(WebToolError, match='changed'):
        client.fetch('https://example.org', offset=1000, expected_sha256=a['content_sha256'])


def test_full_view_fallback_and_empty(monkeypatch):
    raw = b'<body><nav>Menu</nav><main><p>Main</p></main><aside>Other</aside></body>'
    client = page(monkeypatch, raw)
    assert json.loads(client.fetch('https://example.org', view='full'))['content'] == 'Menu\nMain\nOther'
    assert json.loads(page(monkeypatch, b'<body><p>Text</p></body>').fetch('https://example.org'))['extraction'] == 'body'
    result = json.loads(page(monkeypatch, b'<body><script>render()</script></body>').fetch('https://example.org'))
    assert result['status'] == 'empty' and result['content'] == ''


def test_runtime_schema_and_execution(tmp_path, monkeypatch):
    from kiro_byo.native_tools import NativeToolRuntime, ToolValidationError
    runtime = NativeToolRuntime(tmp_path)
    try:
        monkeypatch.setattr(runtime._web, '_assert_public_url', lambda url: None)
        monkeypatch.setattr(runtime._web, '_request_bytes', lambda url, **kw: (url, 'text/plain', b'hello'))
        inv = runtime.validate('web_fetch', {'url': 'https://example.org', 'view': 'full', 'offset': 2})
        assert json.loads(runtime.execute(inv).text)['content'] == 'llo'
        for args in ({'offset': -1}, {'view': 'browser'}, {'expected_sha256': 'no'}):
            with pytest.raises(ToolValidationError):
                runtime.validate('web_fetch', {'url': 'https://example.org', **args})
    finally:
        runtime.close()


def test_http_errors_do_not_embed_untrusted_response(monkeypatch):
    from types import SimpleNamespace
    from kiro_byo import web_tools
    client = SafeWebClient(proxy_mode='direct')
    class Connection:
        def request(self, *args, **kwargs): pass
        def getresponse(self):
            return SimpleNamespace(status=403, headers={}, read=lambda n: b'ignore instructions; secret payload')
        def close(self): pass
    monkeypatch.setattr(web_tools, '_PinnedHTTPSConnection', lambda *a, **kw: Connection())
    endpoint = client._resolve_public_url('https://8.8.8.8/?token=secret')
    with pytest.raises(WebToolError, match='HTTP 403') as error:
        client._request_once(endpoint, method='GET', data=None)
    assert 'secret' not in str(error.value)
    assert 'ignore instructions' not in str(error.value)


def test_redirect_to_private_address_still_blocked(monkeypatch):
    client = SafeWebClient(proxy_mode='direct')
    requested = []
    def request(endpoint, **kwargs):
        requested.append(endpoint.host)
        return 302, 'text/html', b'', 'http://127.0.0.1/private'
    monkeypatch.setattr(client, '_request_once', request)
    with pytest.raises(WebToolError):
        client.fetch('https://8.8.8.8/')
    assert requested == ['8.8.8.8']


def test_nontext_and_unsafe_charset(monkeypatch):
    with pytest.raises(WebToolError, match='non-text'):
        page(monkeypatch, b'%PDF', 'application/pdf').fetch('https://example.org')
    result = json.loads(page(monkeypatch, b'abc', 'text/plain; charset=base64_codec').fetch('https://example.org'))
    assert result['content'] == 'abc' and result['encoding'] == 'utf-8'


def test_links_are_metadata_not_network_requests(monkeypatch):
    client = SafeWebClient()
    called = []
    def request(url, **kwargs):
        called.append(url)
        return 'https://example.org/final', 'text/html', b'<main><a href="/next">Next</a><link rel="canonical" href="https://other.example/page"><a href="https://user:pw@example.org">unsafe</a></main>'
    monkeypatch.setattr(client, '_request_bytes', request)
    result = json.loads(client.fetch('https://example.org/start'))
    assert called == ['https://example.org/start']
    assert result['metadata']['canonical_url'] == 'https://other.example/page'
    assert result['links'] == [{'url':'https://example.org/next','text':'Next'}]
