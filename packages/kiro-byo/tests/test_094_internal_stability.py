"""Regression: ACP admission/shutdown and vendor-neutral stream boundaries."""
import io
import json
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import pytest

from kiro_byo.acp.acp_server import AcpServer
from kiro_byo.errors import ClientRequestError
from kiro_byo.providers.base import ProviderError, ProviderTransportError
from kiro_byo.providers.http_sse import provider_http_failure, iter_response_lines


def test_http_529_overload_does_not_prove_no_execution():
    error = urllib.error.HTTPError('https://example.test', 529, 'Overloaded', {'Retry-After': '3'}, io.BytesIO(b''))
    failure = provider_http_failure(error, ProviderError)
    assert (failure.category, failure.retryable, failure.retry_after_seconds) == ('overloaded', False, 3)
    assert failure.outcome_unknown and not failure.failover_allowed


def test_read_limit_before_delivering_large_stream_line():
    response = io.BytesIO(b'x' * (1024 * 1024 + 128) + b'\n')
    with pytest.raises(ProviderTransportError, match='line.*limit'):
        list(iter_response_lines(response, None))
    assert response.tell() <= 1024 * 1024 + 2


def test_client_response_first_terminal_wins():
    from kiro_byo.acp.acp_session_state import PendingClientRequest
    server = AcpServer(stdin=io.StringIO(), stdout=io.StringIO())
    pending = PendingClientRequest()
    server._pending_client_requests['p'] = pending
    first = {'id': 'p', 'result': {'allowed': False}}
    second = {'id': 'p', 'result': {'allowed': True}}
    assert server._resolve_client_response(first)
    assert server._resolve_client_response(second)
    assert pending.response == first
    server._executor.shutdown()


def test_already_cancelled_host_request_is_not_sent():
    server = AcpServer(stdin=io.StringIO(), stdout=io.StringIO())
    cancel = threading.Event(); cancel.set()
    with pytest.raises(ClientRequestError):
        server._request_client('session/request_permission', {}, cancel_event=cancel, timeout=.15)
    assert server.stdout.getvalue() == ''
    assert not server._pending_client_requests
    server._executor.shutdown()


def test_host_disconnect_releases_pending_client_request():
    server = AcpServer(stdin=io.StringIO(), stdout=io.StringIO())
    sent = threading.Event()
    server.send = lambda _: sent.set()
    with ThreadPoolExecutor(1) as pool:
        f = pool.submit(server._request_client, 'session/request_permission', {}, timeout=1.2)
        assert sent.wait(.5)
        start = time.monotonic()
        server.run()
        with pytest.raises(ClientRequestError): f.result(timeout=2)
        assert time.monotonic() - start < .6
    assert not server._pending_client_requests


def test_input_overload_is_bounded_and_control_reader_not_blocked():
    server = AcpServer(stdin=io.StringIO(), stdout=io.StringIO())
    blocker = threading.Event()
    admitted = []
    server._safe_handle = lambda *args: blocker.wait(2)
    server.error = lambda *args: admitted.append(args)
    try:
        for n in range(80):
            server._submit_inbound({'id': n, 'method': 'session/prompt'}, None)
        assert len(admitted) == 48
        assert all(e[1] == -32002 for e in admitted)
    finally:
        blocker.set()
        server._executor.shutdown()


def test_anthropic_stream_overload_is_classified():
    from kiro_byo.providers.anthropic_messages import chat_completion_turn
    from kiro_byo.config import ProviderSpec
    from unittest.mock import patch
    response = io.BytesIO(b'event: error\ndata: {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}\n\n')
    response.headers = {'Content-Type': 'text/event-stream'}
    provider = ProviderSpec('p','P','anthropic-messages','https://example.test','',())
    with patch('kiro_byo.secure_http.open_request', return_value=response):
        with pytest.raises(ProviderError) as raised:
            chat_completion_turn(provider, 'm', [{'role':'user','content':'test'}], lambda _: None)
    assert raised.value.category == 'overloaded' and raised.value.retryable


def test_disconnect_does_not_start_queued_prompt():
    server = AcpServer(stdin=io.StringIO(), stdout=io.StringIO())
    server.run()
    called = []
    server.handle = lambda *a, **k: called.append(a)
    server._safe_handle({'id': 'late', 'method': 'session/prompt', 'params': {'sessionId':'unknown'}})
    assert not called
