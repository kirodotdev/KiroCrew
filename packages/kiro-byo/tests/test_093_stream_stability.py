"""Regression: real HTTP chunk truncation after protocol completion is not a failed turn."""
from __future__ import annotations
from kiro_byo import secure_http

import http.client
import json
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from kiro_byo.config import ProviderSpec
from kiro_byo.providers import (openai_compatible, xiaomi_mimo, responses_api,
                                anthropic_messages, cohere_v2, gemini_interactions)
from kiro_byo.providers.base import ProviderTransportError, ProviderInterrupted, ProviderTimeoutError
from kiro_byo.providers.http_sse import iter_response_lines, post_json, InterruptibleResponse
from kiro_byo.providers.base import ProviderError


def frame(event):
    data = event if isinstance(event, str) else json.dumps(event)
    return f'data: {data}\n\n'.encode()


@contextmanager
def server(payload, *, hold=False):
    sent = threading.Event()
    release = threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            if payload:
                self.wfile.write(f'{len(payload):X}\r\n'.encode() + payload + b'\r\n')
                self.wfile.flush()
            sent.set()
            if hold:
                release.wait(4)
            # Deliberately omit HTTP chunk terminator 0\r\n\r\n.
            self.close_connection = True
        def log_message(self, *args):
            pass
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        yield f'http://127.0.0.1:{httpd.server_port}', sent
    finally:
        release.set()
        httpd.shutdown()
        httpd.server_close()
        t.join(1)


CHAT_TEXT = {'choices': [{'delta': {'content': 'hello'}}]}
CHAT_END = {'choices': [{'delta': {}, 'finish_reason': 'stop'}]}
CHAT_USAGE = {'usage': {'prompt_tokens': 11, 'completion_tokens': 4}, 'choices': []}
CASES = [
    (openai_compatible, 'openai-compatible', [CHAT_TEXT, CHAT_END, CHAT_USAGE, '[DONE]']),
    (xiaomi_mimo, 'xiaomi-mimo-chat', [CHAT_TEXT, CHAT_END, CHAT_USAGE, '[DONE]']),
    (responses_api, 'openai-responses', [{'type': 'response.output_text.delta', 'delta': 'hello'},
     {'type': 'response.completed', 'response': {'id': 'r', 'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': 'hello'}]}]}}]),
    (anthropic_messages, 'anthropic-messages', [{'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
     {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'hello'}}, {'type': 'content_block_stop', 'index': 0}, {'type': 'message_stop'}]),
    (cohere_v2, 'cohere-v2', [{'type': 'content-delta', 'delta': {'message': {'content': {'text': 'hello'}}}}, {'type': 'message-end'}]),
    (gemini_interactions, 'gemini-interactions', [{'event_type': 'step.start', 'index': 0, 'step': {'type': 'model_output', 'content': []}},
     {'event_type': 'step.delta', 'index': 0, 'delta': {'type': 'text', 'text': 'hello'}}, {'event_type': 'step.stop', 'index': 0}, {'event_type': 'interaction.completed'}]),
]


def invoke(module, kind, base, **kw):
    p = ProviderSpec('p', 'Test', kind, base, '', (), stream=True, timeout_seconds=3)
    return module.chat_completion_turn(p, 'test-model', [{'role': 'user', 'content': 'hi'}], lambda _: None, **kw)


@pytest.mark.parametrize('module,kind,events', CASES, ids=[x[1] for x in CASES])
def test_completed_frame_does_not_wait_for_broken_http_tail(module, kind, events):
    with server(b''.join(map(frame, events))) as (base, _):
        result = invoke(module, kind, base)
    assert result.text == 'hello'
    if module in (openai_compatible, xiaomi_mimo):
        assert result.usage.input_tokens == 11


@pytest.mark.parametrize('module,kind,events', CASES, ids=[x[1] for x in CASES])
def test_missing_completion_still_fails(module, kind, events):
    # Chat finish_reason is not included; typed protocols omit terminal event.
    incomplete = events[:1] if module in (openai_compatible, xiaomi_mimo) else events[:-1]
    with server(b''.join(map(frame, incomplete))) as (base, _):
        with pytest.raises(ProviderTransportError):
            invoke(module, kind, base)


def test_cancel_unblocks_real_read_without_waiting_for_socket_timeout():
    cancel = threading.Event()
    with server(frame(CHAT_TEXT), hold=True) as (base, sent):
        def trigger():
            assert sent.wait(2)
            time.sleep(.1)
            cancel.set()
        t = threading.Thread(target=trigger, daemon=True)
        t.start()
        start = time.monotonic()
        with pytest.raises(ProviderInterrupted):
            invoke(openai_compatible, 'openai-compatible', base, should_interrupt=cancel.is_set)
        assert time.monotonic() - start < 1.5
        t.join(1)


def test_http_protocol_error_is_normalized_and_no_secret_status_line():
    def opener(*args, **kwargs):
        raise http.client.BadStatusLine('private data')
    with pytest.raises(ProviderTransportError) as exc:
        post_json(url='https://example.test', headers={}, body={}, timeout_seconds=2,
                  error_type=ProviderError, opener=opener)
    assert exc.value.transport_phase == 'open'
    assert 'private data' not in str(exc.value)


def test_stream_timeout_distinguished_from_truncation_and_counts_prior_lines():
    def lines():
        yield b'data: hello\n'
        raise socket.timeout('read timed out')
    with pytest.raises(ProviderTimeoutError) as exc:
        list(iter_response_lines(lines(), None))
    assert exc.value.transport_phase == 'stream_read'
    assert exc.value.stream_lines_received == 1
    assert exc.value.stream_bytes_received == len(b'data: hello\n')


def test_cleanup_does_not_mask_original_failure():
    class Response:
        def close(self):
            raise OSError('already closed')
    with pytest.raises(RuntimeError, match='original'):
        with InterruptibleResponse(Response(), None):
            raise RuntimeError('original')


def test_truncated_tool_frame_never_becomes_completed_turn():
    tool = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'x', 'function': {'name': 'write', 'arguments': '{'}}]}}]}
    with server(frame(tool)) as (base, _):
        with pytest.raises(ProviderTransportError):
            invoke(openai_compatible, 'openai-compatible', base)

@pytest.mark.parametrize('module,kind,events', CASES, ids=[x[1] for x in CASES])
def test_completed_event_does_not_read_transport_tail(module, kind, events):
    class Response:
        headers = {'Content-Type': 'text/event-stream'}
        def __iter__(self):
            for event in events:
                yield from frame(event).splitlines(keepends=True)
            raise http.client.IncompleteRead(b'')
        def close(self):
            pass
    with patch.object(secure_http, 'open_request', return_value=Response()):
        result = invoke(module, kind, 'https://example.test/v1')
    assert result.text == 'hello'


def test_completed_chat_returns_while_http_connection_is_still_open():
    # Explicit DONE is already framed; billing usage was delivered beforehand.
    with server(b''.join(map(frame, [CHAT_TEXT, CHAT_END, CHAT_USAGE, '[DONE]'])), hold=True) as (base, _):
        start = time.monotonic()
        result = invoke(openai_compatible, 'openai-compatible', base)
        assert time.monotonic() - start < 1.5
    assert result.text == 'hello'
    assert result.usage.input_tokens == 11


def test_cancelled_body_does_not_start_reading():
    from kiro_byo.providers.http_sse import read_response_bytes
    class Response:
        def read(self):
            pytest.fail('cancelled response must not read')
    with pytest.raises(ProviderInterrupted):
        read_response_bytes(Response(), lambda: True)


def test_terminal_frame_does_not_hide_earlier_explicit_error():
    with server(frame({'error': {'message': 'upstream rejected'}}) + frame('[DONE]')) as (base, _):
        with pytest.raises(ProviderError, match='upstream rejected'):
            invoke(openai_compatible, 'openai-compatible', base)

@pytest.mark.parametrize('module,kind',[(openai_compatible,'openai-compatible'),(xiaomi_mimo,'xiaomi-mimo-chat')])
def test_incomplete_chat_retains_reported_usage_without_accepting_output(module,kind):
    events=[CHAT_TEXT,{'choices':[{'delta':{},'finish_reason':'length'}]},CHAT_USAGE,'[DONE]']
    with server(b''.join(map(frame,events))) as (base,_):
        with pytest.raises(ProviderError) as exc:
            invoke(module,kind,base)
    assert exc.value.reason_code=='output_truncated'
    assert exc.value.reported_usage.input_tokens==11
    assert exc.value.reported_usage.output_tokens==4


@pytest.mark.parametrize('with_usage',[False, True])
@pytest.mark.parametrize('module,kind',[(openai_compatible,'openai-compatible'),(xiaomi_mimo,'xiaomi-mimo-chat')])
def test_chat_finish_reason_survives_broken_http_tail(module,kind,with_usage):
    events = [CHAT_TEXT, CHAT_END] + ([CHAT_USAGE] if with_usage else [])
    with server(b''.join(map(frame,events))) as (base,_):
        result = invoke(module,kind,base)
    assert result.text == 'hello'
    assert result.usage.input_tokens == (11 if with_usage else 0)


@pytest.mark.parametrize('arguments,valid',[('{"path":"a.txt"}',True),('{"path":',False)])
def test_chat_tool_terminal_broken_tail_requires_complete_arguments(arguments,valid):
    tool = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'x', 'function': {'name': 'read', 'arguments': arguments}}]}}]}
    end = {'choices': [{'delta': {}, 'finish_reason': 'tool_calls'}]}
    with server(frame(tool)+frame(end)) as (base,_):
        if valid:
            result = invoke(openai_compatible,'openai-compatible',base)
            assert len(result.tool_calls) == 1
            assert result.tool_calls[0].validated_arguments() == {'path':'a.txt'}
        else:
            with pytest.raises(ProviderTransportError):
                invoke(openai_compatible,'openai-compatible',base)


def test_chat_terminal_does_not_hide_explicit_later_error():
    with server(frame(CHAT_TEXT)+frame(CHAT_END)+frame({'error':{'message':'upstream rejected'}})) as (base,_):
        with pytest.raises(ProviderError,match='upstream rejected'):
            invoke(openai_compatible,'openai-compatible',base)


def test_chat_terminal_does_not_hide_malformed_later_event():
    with server(frame(CHAT_TEXT)+frame(CHAT_END)+frame('{bad')) as (base,_):
        with pytest.raises(ProviderTransportError,match='not valid JSON'):
            invoke(openai_compatible,'openai-compatible',base)


@pytest.mark.parametrize('failure',[socket.timeout('idle'), http.client.IncompleteRead(b'')])
def test_chat_terminal_followed_by_actual_read_exception(failure):
    class Response:
        headers = {'Content-Type':'text/event-stream'}
        def __iter__(self):
            for event in [CHAT_TEXT,CHAT_END,CHAT_USAGE]:
                yield from frame(event).splitlines(keepends=True)
            raise failure
        def close(self): pass
    with patch.object(secure_http,'open_request',return_value=Response()):
        result = invoke(openai_compatible,'openai-compatible','https://example.test/v1')
    assert result.text == 'hello'
    assert result.usage.input_tokens == 11
