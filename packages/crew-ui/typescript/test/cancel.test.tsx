import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useResponseStream } from '../src/index.js';
import { REQUEST_TIMEOUT_MS } from '../src/retry.js';
import { gateway, json, message, refusal, response, stalledBody } from './fake.js';

const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

/** The response stream stays open and accepts events until the caller leaves it. */
function pendingStream() {
  let request: Request;
  let body: ReadableStreamDefaultController<Uint8Array>;
  const emit = (event: object) => body.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
  return {
    get signal() { return request.signal; },
    emit,
    open(input: Request) {
      request = input;
      return new Response(new ReadableStream<Uint8Array>({
        start(controller) {
          body = controller;
          emit({ type: 'response.created', sequence_number: 0, response: response('resp_1', 'in_progress') });
          request.signal.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')), { once: true });
        },
      }), { headers: { 'content-type': 'text/event-stream' } });
    },
  };
}

beforeEach(() => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date', 'performance'] }));
afterEach(() => vi.useRealTimers());

describe('cancel owns an open response stream', () => {
  it.each(['cancelled', 'in_progress', '503', 'timeout'])(
    'sends cancel before leaving the stream and follows its %s answer', async (answer) => {
      const stream = pendingStream();
      let abortedAtCancel: boolean | undefined;
      let answerCancel: () => void;
      const { wrapper, seen } = gateway({
        'POST /v1/responses': stream.open,
        'POST /v1/responses/resp_1/cancel': (request) => {
          abortedAtCancel = stream.signal.aborted;
          if (answer === 'timeout') return stalledBody(request);
          return new Promise<Response>((resolve) => {
            answerCancel = () => resolve(answer === '503'
              ? refusal(503, 'instance_unavailable')
              : json(200, response('resp_1', answer)));
          });
        },
        'GET /v1/responses/resp_1': () => json(200, response('resp_1', 'cancelled')),
      });
      const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
      let sent = false;
      let stopped = false;
      try {
        act(() => { void result.current.send({ model: 'coder', input: 'hello' }).then(() => { sent = true; }); });
        await advance(0);
        expect(result.current.turn.responseId).toBe('resp_1');
        act(() => { void result.current.cancel().then(() => { stopped = true; }); });
        await advance(0);
        expect(abortedAtCancel).toBe(false);
        expect(sent).toBe(false);
        expect(stopped).toBe(false);
        await expect(result.current.send({ model: 'coder', input: 'another' })).rejects.toThrow(/still running/);
        if (answer === 'timeout') {
          await advance(REQUEST_TIMEOUT_MS - 1);
          expect(stream.signal.aborted).toBe(false);
          await advance(1);
        } else {
          answerCancel!();
          await advance(0);
        }
        if (answer !== 'cancelled') {
          expect(stream.signal.aborted).toBe(answer !== 'in_progress');
          expect(sent).toBe(false);
          expect(stopped).toBe(false);
          await advance(500);
        }
        expect(stopped).toBe(true);
        expect(sent).toBe(true);
        expect(result.current.turn.status).toBe('cancelled');
        expect(result.current.turn.error).toBeUndefined();
        expect(stream.signal.aborted).toBe(true);
        expect(seen.filter((request) => request.method === 'GET')).toHaveLength(answer === 'cancelled' ? 0 : 1);
        expect(vi.getTimerCount()).toBe(0);
      } finally { unmount(); }
    },
  );

  it('folds events during cancel and waits for the stop even when the terminal event arrives first', async () => {
    const stream = pendingStream();
    let answerCancel: () => void;
    const output = [message('msg_1', 'hello')];
    const { wrapper } = gateway({
      'POST /v1/responses': stream.open,
      'POST /v1/responses/resp_1/cancel': () => new Promise<Response>((resolve) => {
        answerCancel = () => resolve(json(200, response('resp_1', 'completed', output)));
      }),
    });
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    let sent = false;
    try {
      act(() => { void result.current.send({ model: 'coder', input: 'hello' }).then(() => { sent = true; }); });
      await advance(0);
      act(() => { void result.current.cancel(); });
      await advance(0);
      expect(stream.signal.aborted).toBe(false);
      stream.emit({ type: 'response.output_item.added', sequence_number: 1, item: message('msg_1', '', 'in_progress') });
      stream.emit({ type: 'response.output_text.delta', sequence_number: 2, item_id: 'msg_1', delta: 'hello' });
      await advance(0);
      expect(result.current.turn.items).toEqual([{ kind: 'message', id: 'msg_1', role: 'assistant', text: 'hello' }]);
      stream.emit({ type: 'response.completed', sequence_number: 3, response: response('resp_1', 'completed', output) });
      await advance(0);
      expect(result.current.turn.status).toBe('completed');
      expect(sent).toBe(false);
      await expect(result.current.send({ model: 'coder', input: 'another' })).rejects.toThrow(/still running/);
      answerCancel!();
      await advance(0);
      expect(sent).toBe(true);
      expect(stream.signal.aborted).toBe(true);
      expect(vi.getTimerCount()).toBe(0);
    } finally { unmount(); }
  });

  it.each(['cancel 404', 'cancel in_progress', 'read 404', 'read cancelled'])(
    'keeps a streamed completion when the pending %s answer arrives', async (answer) => {
      const stream = pendingStream();
      let answerCancel: () => void;
      let answerRead: () => void;
      const { wrapper, seen } = gateway({
        'POST /v1/responses': stream.open,
        'POST /v1/responses/resp_1/cancel': () => new Promise<Response>((resolve) => {
          answerCancel = () => resolve(answer === 'cancel 404'
            ? refusal(404, 'not_found')
            : json(200, response('resp_1', 'in_progress')));
        }),
        'GET /v1/responses/resp_1': () => new Promise<Response>((resolve) => {
          answerRead = () => resolve(answer === 'read cancelled'
            ? json(200, response('resp_1', 'cancelled'))
            : refusal(404, 'not_found'));
        }),
      });
      const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
      let sent = false;
      let stopped = false;
      try {
        act(() => { void result.current.send({ model: 'coder', input: 'hello' }).then(() => { sent = true; }); });
        await advance(0);
        act(() => { void result.current.cancel().then(() => { stopped = true; }); });
        await advance(0);
        if (answer.startsWith('read')) {
          answerCancel!();
          await advance(500);
          expect(result.current.turn.status).toBe('reconnecting');
          expect(seen.filter((request) => request.method === 'GET')).toHaveLength(1);
        }
        stream.emit({ type: 'response.completed', sequence_number: 1,
          response: response('resp_1', 'completed', [message('msg_1', 'hello')]) });
        await advance(0);
        expect(result.current.turn.status).toBe('completed');
        const completed = result.current.turn;
        if (answer.startsWith('read')) answerRead!();
        else answerCancel!();
        await advance(0);
        expect(result.current.turn).toBe(completed);
        expect(result.current.turn.items).toEqual([{ kind: 'message', id: 'msg_1', role: 'assistant', text: 'hello' }]);
        expect(result.current.turn.error).toBeUndefined();
        expect(stopped).toBe(true);
        expect(sent).toBe(true);
        expect(stream.signal.aborted).toBe(true);
        expect(seen.filter((request) => request.method === 'GET')).toHaveLength(answer.startsWith('read') ? 1 : 0);
        expect(vi.getTimerCount()).toBe(0);
      } finally { unmount(); }
    },
  );

  it.each(['unmount', 'client change'])('leaves a stream owned by cancel on %s and ignores a late answer', async (change) => {
    const stream = pendingStream();
    let answerCancel: () => void;
    const first = gateway({
      'POST /v1/responses': stream.open,
      'POST /v1/responses/resp_1/cancel': () => new Promise<Response>((resolve) => {
        answerCancel = () => resolve(json(200, response('resp_1', 'cancelled', [message('msg_1', 'old')])));
      }),
    });
    const nextStream = pendingStream();
    const second = gateway({ 'POST /v1/responses': nextStream.open });
    let wrapper = first.wrapper;
    const { result, rerender, unmount } = renderHook(() => useResponseStream(), {
      wrapper: ({ children }) => wrapper({ children }),
    });
    let sent = false;
    let stopped = false;
    try {
      act(() => { void result.current.send({ model: 'coder', input: 'hello' }).then(() => { sent = true; }); });
      await advance(0);
      const oldCancel = result.current.cancel;
      act(() => { void oldCancel().then(() => { stopped = true; }); });
      await advance(0);
      expect(stream.signal.aborted).toBe(false);
      if (change === 'unmount') unmount();
      else { wrapper = second.wrapper; rerender(); }
      await advance(0);
      expect(stream.signal.aborted).toBe(true);
      expect(sent).toBe(true);
      expect(stopped).toBe(true);
      if (change === 'client change') {
        act(() => { void result.current.send({ model: 'coder', input: 'new' }); });
        await advance(0);
      }
      answerCancel!();
      await act(() => oldCancel());
      await advance(0);
      if (change === 'client change') {
        expect(result.current.turn.status).toBe('running');
        expect(result.current.turn.items).toEqual([]);
        expect(nextStream.signal.aborted).toBe(false);
        expect(second.seen.map((request) => request.url.pathname)).toEqual(['/v1/responses']);
      }
    } finally { unmount(); }
    await advance(0);
    expect(vi.getTimerCount()).toBe(0);
  });
});
