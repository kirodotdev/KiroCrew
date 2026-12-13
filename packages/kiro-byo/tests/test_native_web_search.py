import json
import urllib.parse

import pytest

from kiro_byo.web_tools import SafeWebClient, WebToolError


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in ('BRAVE_SEARCH_API_KEY', 'KIROAPI_SEARXNG_ENDPOINT', 'KIROAPI_SEARCH_ENDPOINT'):
        monkeypatch.delenv(key, raising=False)


def test_searx_unicode_query_and_structured_results(monkeypatch):
    monkeypatch.setenv('KIROAPI_SEARXNG_ENDPOINT', 'https://search.example/search')
    client = SafeWebClient()
    def request(url, **kwargs):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        assert query['q'] == ['大肥鱼 モデル 한국어']
        assert query['language'] == ['ja']
        assert query['time_range'] == ['week']
        payload = {'results': [
            {'title': 'モデル', 'url': 'https://example.org/a#one', 'content': '<b>情報</b>'},
            {'title': 'duplicate', 'url': 'https://example.org/a#two'},
            {'title': 'bad', 'url': 'http://127.0.0.1/'},
        ]}
        return url, 'application/json', json.dumps(payload).encode()
    monkeypatch.setattr(client, '_request_bytes', request)
    result = json.loads(client.search('大肥鱼 モデル 한국어', language='ja', freshness='week'))
    assert result['status'] == 'ok'
    assert len(result['results']) == 1
    assert result['results'][0]['snippet'] == '情報'
    assert result['results'][0]['provider'] == 'searxng'


def test_invalid_primary_rows_trigger_fallback(monkeypatch):
    client = SafeWebClient()
    calls = []
    def request(url, **kwargs):
        calls.append(url)
        if 'bing.com' in url:
            return url, 'application/rss+xml', b'<rss><channel><item><title>Valid</title><link>https://example.org/</link><description>Evidence</description></item></channel></rss>'
        return url, 'text/html', b'<a class="result__a" href="javascript:void(0)">Invalid</a>'
    monkeypatch.setattr(client, '_request_bytes', request)
    result = json.loads(client.search('test', freshness='day'))
    assert result['results'][0]['provider'] == 'bing_rss'
    assert result['filter_status']['freshness'] == 'not_applied'
    assert len(calls) >= 2


def test_all_failed_is_explicit(monkeypatch):
    client = SafeWebClient()
    def request(url, **kwargs):
        raise WebToolError('HTTP 429 secret response body')
    monkeypatch.setattr(client, '_request_bytes', request)
    with pytest.raises(WebToolError, match='no usable search results') as exc:
        client.search('test')
    assert 'secret response body' not in str(exc.value)


def test_brave_auth_never_follows_redirect(monkeypatch):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY', 'secret-key')
    client = SafeWebClient()
    monkeypatch.setattr(client, '_resolve_public_url', lambda url: url)
    def request(endpoint, **kwargs):
        assert endpoint.startswith('https://api.search.brave.com/')
        assert kwargs['extra_headers']['X-Subscription-Token'] == 'secret-key'
        return 302, 'text/html', b'', 'https://evil.example/'
    monkeypatch.setattr(client, '_request_once', request)
    monkeypatch.setattr(client, '_request_bytes', lambda url, **kw: (url, 'text/html', b''))
    with pytest.raises(WebToolError) as exc:
        client.search('test')
    assert 'secret-key' not in str(exc.value)


def test_keyless_lite_fallback(monkeypatch):
    client = SafeWebClient()
    def request(url, **kwargs):
        if 'lite.duckduckgo.com' in url:
            assert urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)['kl'] == ['jp-jp']
            return url, 'text/html', b'<a class="result-link" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2F%3Fq%3D%252F">Title</a><td class="result-snippet">A <b>useful</b> snippet</td>'
        return url, 'text/html', b'captcha'
    monkeypatch.setattr(client, '_request_bytes', request)
    result = json.loads(client.search('日本語', language='ja'))
    assert result['provider'] == 'duckduckgo_lite'
    assert result['results'][0]['snippet'] == 'A useful snippet'
    assert result['results'][0]['url'] == 'https://example.org/?q=%2F'
    assert result['attempts'][0]['status'] == 'no_usable_results'


def test_native_runtime_web_contract(tmp_path, monkeypatch):
    from kiro_byo.native_tools import NativeToolRuntime, ToolValidationError
    runtime = NativeToolRuntime(tmp_path)
    calls = []
    try:
        monkeypatch.setattr(runtime._web, 'search', lambda query, **kw: calls.append((query, kw)) or 'evidence')
        inv = runtime.validate('web_search', {'query': '日本語 العربية', 'language': 'ar', 'freshness': 'month'})
        assert runtime.execute(inv).text == 'evidence'
        assert calls == [('日本語 العربية', {'max_results': 8, 'language': 'ar', 'freshness': 'month'})]
        assert runtime.validate('web_search', {'query': 'old'}).arguments['language'] == 'auto'
        for args in [{'language': 'bad hint'}, {'freshness': 'tomorrow'}, {'query': 'x' * 501}]:
            with pytest.raises(ToolValidationError):
                runtime.validate('web_search', {'query': 'valid', **args})
    finally:
        runtime.close()


@pytest.mark.parametrize('language, expected', [('ja', 'jp'), ('zh-TW', 'zh-hant'), ('pt-BR', 'pt-br'), ('ar', 'ar')])
def test_brave_language_mapping(monkeypatch, language, expected):
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY', 'secret-key')
    client = SafeWebClient()
    monkeypatch.setattr(client, '_resolve_public_url', lambda url: url)
    def request(endpoint, **kwargs):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(endpoint).query)
        assert query['search_lang'] == [expected]
        assert query['country'] == ['ALL']
        return 200, 'application/json', b'{"web":{"results":[{"title":"Test","url":"https://example.org/","description":"Evidence"}]}}', None
    monkeypatch.setattr(client, '_request_once', request)
    assert json.loads(client.search('test', language=language))['provider'] == 'brave'
