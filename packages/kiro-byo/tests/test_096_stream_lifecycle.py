"""Shared stream bounds and linear ordinary-text accumulation."""
import io
import json

import pytest

from kiro_byo.config import ProviderSpec
from kiro_byo.providers import chat_completions_common as chat, http_sse as sse
from kiro_byo.providers.base import ProviderError, ProviderInterrupted


def test_total_stream_bytes_rejected_without_retry(monkeypatch):
    monkeypatch.setattr(sse, 'MAX_STREAM_BYTES', 8, raising=False)
    stream = sse.iter_response_lines(io.BytesIO(b'123\n456\n7\n'), None)
    assert next(stream) == b'123\n'
    assert next(stream) == b'456\n'
    with pytest.raises(ProviderError, match='stream exceeded byte limit') as err:
        next(stream)
    assert not err.value.retryable and not err.value.failover_allowed
    assert err.value.stream_bytes_received == 8
    assert err.value.stream_lines_received == 2


def test_total_stream_lines_rejected_even_for_heartbeats(monkeypatch):
    monkeypatch.setattr(sse, 'MAX_STREAM_LINES', 2, raising=False)
    with pytest.raises(ProviderError, match='stream exceeded line limit'):
        list(sse.iter_sse_events(io.BytesIO(b':\n:\n:\n'), None))


def test_cancelled_pending_sse_frame_not_flushed():
    stopped = False
    def lines():
        nonlocal stopped
        yield b'data: {"partial":true}\n'
        stopped = True
        yield b'\n'
    assert list(sse.iter_sse_events(lines(), lambda: stopped)) == []


def test_normal_unframed_eof_still_flushes():
    assert list(sse.iter_sse_events(io.BytesIO(b'data: {}\n'), None)) == [('', '{}')]


class Response(io.BytesIO):
    headers = {'Content-Type': 'text/event-stream'}


def make_response(count):
    frames = []
    for i in range(count):
        delta = {'content': '中文🙂', 'tool_calls': [{'index': 0, 'id': 't', 'function': {'name': 'f', 'arguments': 'x'}}]}
        if i == 0:
            delta['reasoning_content'] = 'think'
        frames.append('data: '+json.dumps({'choices':[{'delta':delta}]}, ensure_ascii=False)+'\n\n')
    frames.append('data: [DONE]\n\n')
    return Response(''.join(frames).encode())


def run(response, on_text, on_reasoning=None, interrupt=None):
    p = ProviderSpec('p', 'P', 'qwen-chat-v1', 'https://fixture.invalid', '', (), stream=True)
    return chat.run_native_chat_completion(p,'m',{},on_text,on_reasoning=on_reasoning,should_interrupt=interrupt,
        error_type=ProviderError,interrupted_type=ProviderInterrupted,opener=lambda *_a,**_kw:response)


def test_plain_stream_never_rejoins_prefix(monkeypatch):
    original = chat.DEFAULT_CHAT_CONTENT_CODEC.visible_text
    scanned = []
    def spy(value):
        scanned.append(value)
        return original(value)
    # The frozen codec is a singleton; restore even on failure.
    object.__setattr__(chat.DEFAULT_CHAT_CONTENT_CODEC,'visible_text',spy)
    try:
        output, reasoning = [], []
        response = make_response(100)
        turn = run(response, output.append, reasoning.append)
        assert response.closed
        assert turn.text == '中文🙂'*100
        assert output == ['中文🙂']*100
        assert reasoning == ['think']
        assert turn.tool_calls[0].arguments_text == 'x'*100
        assert turn.provider_context['data']['message']['content'] == turn.text
        assert not scanned
    finally:
        object.__setattr__(chat.DEFAULT_CHAT_CONTENT_CODEC,'visible_text',original)


def test_limit_closes_provider_response(monkeypatch):
    monkeypatch.setattr(sse, 'MAX_STREAM_LINES', 3, raising=False)
    response = make_response(10)
    with pytest.raises(ProviderError,match='stream exceeded line limit'):
        run(response,lambda _:None)
    assert response.closed


@pytest.mark.parametrize('payload', ['a'*300_000, '日本語🙂'*75_000], ids=['ascii','unicode'])
def test_context_clipping_does_not_construct_impossible_excerpts(monkeypatch, payload):
    from kiro_byo.cardinal import context_budget as ctx
    rows = [{'role':'user','content':'old'}, {'role':'assistant','content':'read'},
            {'role':'tool','content':payload}, {'role':'user','content':'continue'}]
    original = ctx._clip_tool
    trials = []
    def record(row, cap):
        trials.append(cap)
        return original(row, cap)
    monkeypatch.setattr(ctx, '_clip_tool', record)
    result = ctx.project_context(rows, [], context_window=1000, max_output_tokens=200, active_from=3)
    assert result.omitted == 0 and result.clipped_tools == 1
    assert result.after <= result.input_budget
    assert result.after == 16 + ctx._token_estimate([]) + sum(8 + ctx._token_estimate(r) for r in result.messages)
    remaining = result.input_budget - 16 - ctx._token_estimate([]) - 8 - ctx._token_estimate(rows[-1])
    assert trials and max(trials) <= 3 * remaining + 1
    # The cap is a proof-based optimization, not a smaller excerpt policy.
    expected = None
    for cap in range(ctx._MIN_TOOL_EXCERPT_CHARS, 3 * remaining + 2):
        candidate = original(rows[2], cap)
        cost = 16 + ctx._token_estimate([]) + sum(8 + ctx._token_estimate(r) for r in [*rows[:2], candidate, rows[-1]])
        if cost <= result.input_budget:
            expected = candidate
    assert result.messages[2] == expected
    assert rows[2]['content'] == payload
