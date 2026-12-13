"""Local dispatch and web search diagnostics; no real upstream calls."""
import json
import socket
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from kiro_byo.paths import use_app_home
from kiro_byo.runtime.provider_admission import utility_admission, provider_admission
from kiro_byo.providers.base import ProviderInterrupted
from kiro_byo.diagnostics.runtime_observations import failure_observation_fields
from kiro_byo.web_tools import SafeWebClient, WebToolError


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ('BRAVE_SEARCH_API_KEY', 'KIROAPI_SEARXNG_ENDPOINT', 'KIROAPI_SEARCH_ENDPOINT'):
        monkeypatch.delenv(name, raising=False)


def test_queue_cancel_is_not_upstream(tmp_path):
    from kiro_byo.config import ModelSpec, ProviderSpec
    model = ModelSpec('p', 'P', 'm', 'M')
    provider = ProviderSpec('p', 'P', 'openai-compatible', 'https://example.invalid/v1', '', (model,))
    cancelled = False
    def observe(status, ms):
        nonlocal cancelled
        if status == 'queued':
            cancelled = True
    with use_app_home(tmp_path), ExitStack() as stack:
        for _ in range(2):
            stack.enter_context(utility_admission(provider, enabled=True, interrupt=lambda: False))
        with pytest.raises(ProviderInterrupted) as exc:
            with provider_admission(provider, utility=True, interrupt=lambda: cancelled, observe_utility=observe):
                pytest.fail('dispatch after cancellation')
    fields = failure_observation_fields(exc.value, SimpleNamespace(active_workload='background'), provider, model)
    assert fields['adapter_entered'] is False
    assert fields['upstream_elapsed_ms'] is None
    assert fields['local_queue_ms'] >= 0


def test_already_cancelled_has_zero_queue(tmp_path):
    with use_app_home(tmp_path), pytest.raises(ProviderInterrupted) as exc:
        with provider_admission(SimpleNamespace(id='p'), utility=False, interrupt=lambda: True):
            pytest.fail('dispatch after cancellation')
    assert exc.value.local_queue_ms == 0
    assert exc.value.transport_phase == 'local_admission'


def test_batch_retains_safe_backend_failures(monkeypatch):
    client = SafeWebClient()
    def search(provider, *args):
        if provider == 'duckduckgo':
            try:
                raise socket.gaierror('private hostname')
            except OSError as exc:
                raise WebToolError('sensitive raw URL') from exc
        if provider == 'duckduckgo_lite':
            raise WebToolError('HTTP 429 secret key')
        return [], {}
    monkeypatch.setattr(client, '_search_rows', search)
    result = json.loads(client.search_many(['中文', '日本語']))
    assert result['status'] == 'failed'
    for report in result['queries']:
        assert [a['status'] for a in report['attempts']] == ['dns_failure', 'http_429', 'no_usable_results']
        assert all(a['elapsed_ms'] >= 0 for a in report['attempts'])
    assert all(s not in json.dumps(result) for s in ('sensitive raw URL', 'secret key', 'private hostname'))


def test_dns_consumes_redirect_request_budget(monkeypatch):
    client = SafeWebClient()
    clock = [0.0]
    monkeypatch.setattr('kiro_byo.web_tools.time.monotonic', lambda: clock[0])
    def resolve(url):
        clock[0] += 2.0
        return object()
    monkeypatch.setattr(client, '_resolve_public_url', resolve)
    monkeypatch.setattr(client, '_request_once', lambda *a, **kw: pytest.fail('request after deadline'))
    with pytest.raises(WebToolError, match='timed out'):
        client._request_bytes('https://example.org/', timeout_seconds=1.0)


def test_backend_attempt_timing_success(monkeypatch):
    client = SafeWebClient()
    monkeypatch.setattr(client, '_search_rows', lambda *args: ([{'title':'模型', 'url':'https://example.org/'}], {}))
    result = json.loads(client.search('模型'))
    assert result['attempts'][0]['elapsed_ms'] >= 0
    assert result['attempts'][0]['result_count'] == 1


def test_cancel_during_trace_without_quota_never_enters_adapter(tmp_path, monkeypatch):
    from kiro_byo.acp.acp_server import AcpServer
    from kiro_byo.acp.acp_session_state import Session
    from kiro_byo.config import ModelSpec, ProviderSpec
    model = ModelSpec('p', 'P', 'm', 'M')
    provider = ProviderSpec('p', 'P', 'openai-compatible', 'https://example.invalid/v1', '', (model,))
    session = Session('s', '.', 'm')
    class Round(AcpServer):
        def __init__(self): pass
        def _runtime_event(self, event, session, **kwargs):
            if event == 'provider.round.started':
                session.cancel_event.set()
    monkeypatch.setattr('kiro_byo.runtime.turn_runner.chat_completion_turn', lambda *a, **kw: pytest.fail('late dispatch'))
    with use_app_home(tmp_path), pytest.raises(ProviderInterrupted) as exc:
        Round()._invoke_provider_round_impl(session, step=1, round_role='lead', round_stage='main',
            round_provider=provider, round_model=model, round_effort='', round_thinking='', round_reasoning_signals=None,
            tools=[], runtime_mode_context='', pending_replan_notice='', on_text=lambda _:None, on_reasoning=lambda _:None)
    assert failure_observation_fields(exc.value, session, provider, model)['adapter_entered'] is False


def test_brave_dns_uses_remaining_budget(monkeypatch):
    client = SafeWebClient()
    clock = [0.0]
    monkeypatch.setattr('kiro_byo.web_tools.time.monotonic', lambda: clock[0])
    def resolve(url):
        clock[0] += 1.5
        return object()
    monkeypatch.setattr(client, '_resolve_public_url', resolve)
    def request(*args, **kwargs):
        assert kwargs['timeout_seconds'] == 0.5
        return 200, 'application/json', b'{"web":{"results":[]}}', None
    monkeypatch.setattr(client, '_request_once', request)
    assert client._search_rows('brave', 'test', 'auto', 'any', 8, 2)[0] == []
