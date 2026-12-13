"""Transport ownership regressions; real HTTPResponse parser and local quota locks."""
import http.client
import io
import json
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from kiro_byo.paths import use_app_home
from kiro_byo.runtime.provider_admission import provider_admission, LocalAdmissionError
from kiro_byo.providers import http_sse
from kiro_byo.providers.base import ProviderError, ProviderTransportError
from kiro_byo import specialized_transport as specialist


class Socket:
    def __init__(self, data):
        self.file = io.BytesIO(data)

    def makefile(self, *_args):
        return self.file


def response(body, length=None):
    header = b'HTTP/1.1 200 OK\r\n'
    if length is not None:
        header += f'Content-Length: {length}\r\n'.encode()
    result = http.client.HTTPResponse(Socket(header + b'\r\n' + body))
    result.begin()
    return result


def test_body_limit_without_length(monkeypatch):
    monkeypatch.setattr(http_sse, 'MAX_RESPONSE_BODY_BYTES', 8, raising=False)
    with response(b'012345678') as reply:
        with pytest.raises(ProviderError, match='size limit') as exc:
            http_sse.read_response_bytes(reply, None)
    assert not exc.value.retryable and not exc.value.failover_allowed


def test_oversized_declared_body_rejected_before_read(monkeypatch):
    monkeypatch.setattr(http_sse, 'MAX_RESPONSE_BODY_BYTES', 8, raising=False)
    with response(b'123', 100) as reply:
        monkeypatch.setattr(reply, 'read', lambda *_: pytest.fail('oversized body read'))
        with pytest.raises(ProviderError, match='size limit'):
            http_sse.read_response_bytes(reply, None)


def test_short_declared_body_preserves_incomplete_read_error():
    with response(b'123', 5) as reply:
        with pytest.raises(ProviderTransportError, match='incomplete read'):
            http_sse.read_response_bytes(reply, None)


def policy(home):
    path = home / 'data' / 'provider_admission_policy.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'version': 1, 'groups': [
        {'id': 'shared', 'connections': ['p', 'q'], 'max_in_flight': 1, 'foreground_reserved': 0}]}))


@pytest.mark.parametrize('reader', [specialist.read_json_response, specialist.read_binary_response, specialist.iter_binary_response])
def test_specialist_holds_existing_group_lease_during_read(tmp_path, monkeypatch, reader):
    policy(tmp_path)
    provider = SimpleNamespace(id='p')
    monkeypatch.setattr(specialist, '_record_specialist_error', lambda *a: None)
    from kiro_byo.models.connection_health import specialist_health_scope
    class Health:
        def success(self, _): pass
    token = specialist_health_scope.set(Health())
    class Reply(io.BytesIO):
        def read(self, size=-1):
            with pytest.raises(LocalAdmissionError):
                with provider_admission(SimpleNamespace(id='q'), utility=False, interrupt=lambda: False, max_wait=0):
                    pytest.fail('specialist did not acquire shared lease')
            return super().read(size)
    try:
        with use_app_home(tmp_path):
            result = reader(urllib.request.Request('https://example.invalid'), timeout=1,
                max_bytes=64, label='test', error_type=RuntimeError,
                opener=lambda *a, **k: Reply(b'{"ok":true}'), health_provider=provider)
            if reader is specialist.iter_binary_response:
                assert b''.join(result) == b'{"ok":true}'
            with provider_admission(SimpleNamespace(id='q'), utility=False, interrupt=lambda: False, max_wait=0):
                pass
    finally:
        specialist_health_scope.reset(token)


def test_cancelled_specialist_queue_never_opens(tmp_path):
    policy(tmp_path)
    with use_app_home(tmp_path):
        with provider_admission(SimpleNamespace(id='q'), utility=False, interrupt=lambda: False, max_wait=0):
            with pytest.raises(RuntimeError, match='interrupted before dispatch'):
                specialist.read_json_response(urllib.request.Request('https://example.invalid'), timeout=1, max_bytes=64, label='test',
                    error_type=RuntimeError, health_provider=SimpleNamespace(id='p'),
                    should_interrupt=lambda: True, opener=lambda *a, **k: pytest.fail('cancelled request sent'))


def test_error_reply_without_health_provider_is_closed():
    body = io.BytesIO(b'error')
    error = urllib.error.HTTPError('https://example.invalid', 403, 'denied', {}, body)
    def opener(*a, **k):
        raise error
    with pytest.raises(RuntimeError, match='HTTP 403'):
        specialist.read_json_response(urllib.request.Request('https://example.invalid'), timeout=1, max_bytes=64, label='test', error_type=RuntimeError, opener=opener)
    assert body.closed


def test_video_local_admission_does_not_leave_false_uncertain_intent(tmp_path):
    from kiro_byo.specialized_video import video_task, VideoJobError
    from kiro_byo.sandbox import WorkspaceSandboxBackend
    from test_080_cmr_image_video_handoff import _config, _Reply
    home = tmp_path / 'state'
    policy_path = home / 'data' / 'provider_admission_policy.json'
    policy_path.parent.mkdir(parents=True)
    policy_path.write_text('{"version": 99, "groups": []}')
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    sandbox = WorkspaceSandboxBackend(workspace)
    with use_app_home(home):
        with pytest.raises(VideoJobError, match='request not sent'):
            video_task(_config(), sandbox, 'submit', prompt='test', model='vid', home=home,
                       request_key='one', opener=lambda *a, **k: pytest.fail('invalid policy dispatched'))
        assert not list((home / 'data' / 'video_jobs').glob('*.json'))
        policy_path.unlink()
        # A new explicit invocation is permitted; no automatic retry.
        result = video_task(_config(), sandbox, 'submit', prompt='test', model='vid', home=home,
                            request_key='one', opener=lambda *a, **k: _Reply({'id':'remote-1','error':None}))
        assert result['remote_id'] == 'remote-1'


def test_specialist_stream_early_close_releases_lease(tmp_path):
    policy(tmp_path)
    reply = io.BytesIO(b'hello')
    with use_app_home(tmp_path):
        chunks = specialist.iter_binary_response(urllib.request.Request('https://example.invalid'), timeout=1, max_bytes=64, label='test',
             error_type=RuntimeError, opener=lambda *a, **k: reply, health_provider=SimpleNamespace(id='p'))
        try:
            assert next(chunks) == b'hello'
            with pytest.raises(LocalAdmissionError):
                with provider_admission(SimpleNamespace(id='q'), utility=False, interrupt=lambda: False, max_wait=0):
                    pytest.fail('stream lost lease while open')
        finally:
            chunks.close()
        assert reply.closed
        with provider_admission(SimpleNamespace(id='q'), utility=False, interrupt=lambda: False, max_wait=0):
            pass


def test_body_exact_limit_allowed(monkeypatch):
    monkeypatch.setattr(http_sse, 'MAX_RESPONSE_BODY_BYTES', 8)
    with response(b'01234567', 8) as reply:
        assert http_sse.read_response_bytes(reply, None) == b'01234567'
