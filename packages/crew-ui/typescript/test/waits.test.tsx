import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { connectionProblem, useBots, useConversationItems, useGrant, usePendingApprovals, useResponseStream } from '../src/index.js';
import { REQUEST_TIMEOUT_MS, STREAM_IDLE_MS } from '../src/retry.js';
import { gateway, json, message, refusal, response, sse, stalledBody } from './fake.js';

const opening = [{ type: 'response.created', sequence_number: 0, response: response('resp_1', 'in_progress') }] as never[];
const approval = { object: 'approval', id: 'apr_1', conversation: 'conv_1', created_at: 1, state: 'pending' };
const list = (data: unknown[]) => ({ object: 'list', data, has_more: false });
const cursor = () => json(200, { events: [], has_more: false, latest_seq: 5 });
const isStream = (request: Request) => request.headers.get('accept') === 'text/event-stream';
const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

function brokenBody() {
  return new Response(new ReadableStream({
    start(controller) { controller.error(new TypeError('body connection lost')); },
  }), { headers: { 'content-type': 'application/json' } });
}

/** An SSE body with no keepalive or close; only the request's abort releases it. */
function quiet(request: Request, events: object[] = []) {
  return new Response(new ReadableStream({
    start(controller) {
      for (const event of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
      const abort = () => controller.error(new DOMException('aborted', 'AbortError'));
      if (request.signal.aborted) abort();
      else request.signal.addEventListener('abort', abort, { once: true });
    },
  }), { headers: { 'content-type': 'text/event-stream' } });
}

beforeEach(() => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date', 'performance'] }));
afterEach(() => vi.useRealTimers());

describe('body failures after successful headers', () => {
  it('retries a failed 200 response body and completes the turn', async () => {
    let reads = 0;
    const { wrapper } = gateway({
      'POST /v1/responses': () => sse(opening),
      'GET /v1/responses/resp_1': () => ++reads === 1 ? brokenBody() : json(200, response('resp_1', 'completed')),
    });
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    let done = false;
    try {
      act(() => { void result.current.send({ model: 'coder', input: 'hello' }).then(() => { done = true; }); });
      await advance(1_500);
      expect(reads).toBe(2);
      expect(done).toBe(true);
      expect(result.current.turn.status).toBe('completed');
    } finally { unmount(); }
  });

  it('retries a failed 200 approval page body and shows all pages', async () => {
    let pages = 0;
    const { wrapper } = gateway({
      'GET /v1/crew/events': (request) => isStream(request) ? quiet(request) : cursor(),
      'GET /v1/crew/approvals': (_request, url) => {
        if (!url.searchParams.has('after')) return json(200, { ...list([approval]), has_more: true, last_id: 'apr_1' });
        return ++pages === 1 ? brokenBody() : json(200, list([{ ...approval, id: 'apr_2' }]));
      },
    });
    const { result, unmount } = renderHook(() => usePendingApprovals('conv_1'), { wrapper });
    try {
      await advance(500);
      expect(pages).toBe(2);
      expect(result.current.data?.map((item) => item.id)).toEqual(['apr_1', 'apr_2']);
      expect(result.current.error).toBeUndefined();
    } finally { unmount(); }
  });
});

describe('opening deadline', () => {
  it.each(['token timeout', 'stream timeout', 'token stop', 'stream stop'])('releases a turn after %s without sending it again', async (scenario) => {
    const site = scenario.split(' ')[0];
    const stopped = scenario.endsWith('stop');
    let tokens = 0;
    let posts = 0;
    let stream: Request | undefined;
    const { wrapper, seen } = gateway({
      'POST /v1/responses': (request) => {
        if (++posts === 1 && site === 'stream') { stream = request; return quiet(request); }
        return sse([{ type: 'response.completed', response: response('resp_2', 'completed') }] as never[]);
      },
    }, () => ++tokens === 1 && site === 'token' ? new Promise<string>(() => {}) : 'tok');
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    let done = false;
    try {
      act(() => { void result.current.send({ model: 'coder', input: 'first' }).then(() => { done = true; }); });
      await advance(REQUEST_TIMEOUT_MS - 1);
      expect(result.current.turn.status).toBe('sending');
      expect(done).toBe(false);
      expect(result.current.turn.responseId).toBeUndefined();
      if (stopped) await act(() => result.current.cancel());
      else await advance(1);
      expect(done).toBe(true);
      expect(result.current.turn.status).toBe('failed');
      expect(result.current.turn.error).toEqual({
        code: 'outcome_unknown',
        message: stopped ? 'stop came before the gateway confirmed the turn started' : 'the gateway did not confirm the turn started',
      });
      expect(seen.map((item) => item.method)).toEqual(site === 'token' ? [] : ['POST']);
      if (stream) expect(stream.signal.aborted).toBe(true);
      expect(vi.getTimerCount()).toBe(0);
      await act(() => result.current.send({ model: 'coder', input: 'second' }));
      expect(result.current.turn.status).toBe('completed');
      expect(seen.map((item) => item.method)).toEqual(site === 'token' ? ['POST'] : ['POST', 'POST']);
    } finally { unmount(); }
  });
});

describe.each([
  { name: 'useBots', hook: useBots, path: '/v1/crew/bots', paged: true },
  { name: 'useGrant', hook: useGrant, path: '/v1/crew/grant', paged: false },
  { name: 'useConversationItems', hook: () => useConversationItems('conv_1'), path: '/v1/conversations/conv_1/items', paged: true },
])('$name request deadline', ({ hook, path, paged }) => {
  it.each(['token', 'body'])('ends loading when the %s stalls', async (site) => {
    let stalled: Request | undefined;
    const { wrapper, seen } = gateway({
      [`GET ${path}`]: (request, url) => {
        if (paged && !url.searchParams.has('after')) {
          return json(200, { ...list([{ id: 'item_1' }]), has_more: true, last_id: 'item_1' });
        }
        stalled = request;
        return stalledBody(request);
      },
    }, site === 'token' ? () => new Promise<string>(() => {}) : 'tok');
    const { result, unmount } = renderHook(() => hook(), { wrapper });
    try {
      await advance(REQUEST_TIMEOUT_MS - 1);
      expect(result.current.loading).toBe(true);
      expect(result.current.error).toBeUndefined();
      await advance(1);
      expect(result.current.loading).toBe(false);
      expect(result.current.error).toBeInstanceOf(TypeError);
      expect(connectionProblem(result.current.error)).toBe('unreachable');
      if (site === 'body') {
        expect(stalled!.signal.aborted).toBe(true);
        expect(seen).toHaveLength(paged ? 2 : 1);
      } else expect(seen).toHaveLength(0);
      expect(vi.getTimerCount()).toBe(0);
    } finally { unmount(); }
  });
});

describe('token callbacks that never settle', () => {
  it('ends readback at its two-minute failure budget when every read token stalls', async () => {
    let tokens = 0;
    const { wrapper, seen } = gateway({
      'POST /v1/responses': () => sse(opening),
    }, () => ++tokens === 1 ? 'tok' : new Promise<string>(() => {}));
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    let done = false;
    try {
      act(() => { void result.current.send({ model: 'coder', input: 'hello' }).then(() => { done = true; }); });
      await advance(500);
      expect(tokens).toBe(2);
      await advance(119_999);
      expect(done).toBe(false);
      await advance(1);
      expect(done).toBe(true);
      expect(tokens).toBeGreaterThan(2);
      expect(seen).toHaveLength(1);
      expect(result.current.turn.error?.code).toBe('outcome_unknown');
      act(() => result.current.reset());
      expect(result.current.turn.status).toBe('idle');
      expect(vi.getTimerCount()).toBe(0);
    } finally { unmount(); }
  });

  it('reads the turn back when the cancel token stalls', async () => {
    let tokens = 0;
    const { wrapper, seen } = gateway({
      'POST /v1/responses': (request) => quiet(request, opening),
      'GET /v1/responses/resp_1': () => json(200, response('resp_1', 'cancelled')),
    }, () => ++tokens === 2 ? new Promise<string>(() => {}) : 'tok');
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    let sent = false;
    let stopped = false;
    try {
      act(() => { void result.current.send({ model: 'coder', input: 'hello' }).then(() => { sent = true; }); });
      await advance(0);
      expect(result.current.turn.responseId).toBe('resp_1');
      act(() => { void result.current.cancel().then(() => { stopped = true; }); });
      await advance(REQUEST_TIMEOUT_MS - 1);
      expect(stopped).toBe(false);
      await advance(501);
      expect(stopped).toBe(true);
      expect(sent).toBe(true);
      expect(result.current.turn.status).toBe('cancelled');
      expect(seen.map((item) => item.method)).toEqual(['POST', 'GET']);
      expect(vi.getTimerCount()).toBe(0);
    } finally { unmount(); }
  });

  it.each(['events', 'second approval page'])('retries a stalled token for %s', async (site) => {
    let tokens = 0;
    const { wrapper } = gateway({
      'GET /v1/crew/events': (request) => isStream(request) ? quiet(request) : cursor(),
      'GET /v1/crew/approvals': (_request, url) => json(200, url.searchParams.has('after')
        ? list([{ ...approval, id: 'apr_2' }])
        : { ...list([approval]), has_more: true, last_id: 'apr_1' }),
    }, () => ++tokens === (site === 'events' ? 1 : 5) ? new Promise<string>(() => {}) : 'tok');
    const { result, unmount } = renderHook(() => usePendingApprovals('conv_1'), { wrapper });
    try {
      await advance(REQUEST_TIMEOUT_MS - 1);
      expect(result.current.data).toBeUndefined();
      await advance(501);
      expect(result.current.data?.map((item) => item.id)).toEqual(['apr_1', 'apr_2']);
      expect(result.current.error).toBeUndefined();
    } finally { unmount(); }
  });
});

describe('half-open event streams', () => {
  it('keeps the cursor and list when an idle reconnect receives 429', async () => {
    const streams: { request: Request; since: string | null }[] = [];
    let cursors = 0;
    let lists = 0;
    const { wrapper } = gateway({
      'GET /v1/crew/events': (request, url) => {
        if (!isStream(request)) { cursors += 1; return cursor(); }
        streams.push({ request, since: url.searchParams.get('since') });
        if (streams.length === 2) return refusal(429, 'concurrency_limit');
        return quiet(request, [{ seq: 6, type: 'turn.started', conversation: 'conv_1' }]);
      },
      'GET /v1/crew/approvals': () => { lists += 1; return json(200, list([approval])); },
    });
    const { result, unmount } = renderHook(() => usePendingApprovals('conv_1'), { wrapper });
    try {
      await advance(STREAM_IDLE_MS + 500);
      expect(streams.map((s) => s.since)).toEqual(['5', '6']);
      expect(streams[0]!.request.signal.aborted).toBe(true);
      expect(result.current.error).toBeUndefined();
      expect(result.current.data).toEqual([approval]);
      expect(cursors).toBe(1);
      expect(lists).toBe(1);
      await advance(999);
      expect(streams).toHaveLength(2);
      await advance(1);
      expect(streams.map((s) => s.since)).toEqual(['5', '6', '6']);
      expect(streams[2]!.request.signal.aborted).toBe(false);
      expect(result.current.error).toBeUndefined();
      expect(cursors).toBe(1);
      expect(lists).toBe(1);
    } finally { unmount(); }
    expect(vi.getTimerCount()).toBe(0);
  });

  it('refreshes the list after clean EOF before resuming from the last sequence', async () => {
    const reads: string[] = [];
    let streams = 0;
    const { wrapper } = gateway({
      'GET /v1/crew/events': (request, url) => {
        if (!isStream(request)) { reads.push('cursor'); return cursor(); }
        reads.push(`stream:${url.searchParams.get('since')}`);
        return ++streams === 1
          ? sse([{ seq: 6, type: 'turn.started', conversation: 'conv_1' }] as never[])
          : quiet(request);
      },
      'GET /v1/crew/approvals': () => {
        reads.push('list');
        return json(200, list(streams ? [] : [approval]));
      },
    });
    const { result, unmount } = renderHook(() => usePendingApprovals('conv_1'), { wrapper });
    try {
      await advance(0);
      expect(reads).toEqual(['cursor', 'list', 'stream:5', 'list']);
      expect(result.current.data).toEqual([]);
      expect(result.current.error).toBeUndefined();
      await advance(500);
      expect(reads).toEqual(['cursor', 'list', 'stream:5', 'list', 'stream:6']);
      await advance(STREAM_IDLE_MS + 1_000);
      expect(reads).toEqual(['cursor', 'list', 'stream:5', 'list', 'stream:6', 'stream:6']);
    } finally { unmount(); }
    expect(vi.getTimerCount()).toBe(0);
  });

  it('reconnects an idle follower from its last sequence without reading a fresh list', async () => {
    const streams: { request: Request; since: string | null }[] = [];
    let cursors = 0;
    let lists = 0;
    const { wrapper } = gateway({
      'GET /v1/crew/events': (request, url) => {
        if (!isStream(request)) { cursors += 1; return cursor(); }
        streams.push({ request, since: url.searchParams.get('since') });
        return quiet(request, streams.length === 2 ? [{ seq: 6, type: 'turn.started', conversation: 'conv_1' }] : []);
      },
      'GET /v1/crew/approvals': () => { lists += 1; return json(200, list([])); },
    });
    const { unmount } = renderHook(() => usePendingApprovals('conv_1'), { wrapper });
    try {
      await advance(STREAM_IDLE_MS - 1);
      expect(streams.map((s) => s.since)).toEqual(['5']);
      expect(streams[0]!.request.signal.aborted).toBe(false);
      await advance(501);
      expect(streams.map((s) => s.since)).toEqual(['5', '5']);
      expect(streams[0]!.request.signal.aborted).toBe(true);
      await advance(STREAM_IDLE_MS + 500);
      expect(streams.map((s) => s.since)).toEqual(['5', '5', '6']);
      expect(streams[1]!.request.signal.aborted).toBe(true);
      expect(streams[2]!.request.signal.aborted).toBe(false);
      expect(cursors).toBe(1);
      expect(lists).toBe(1);
    } finally { unmount(); }
    expect(streams.every((s) => s.request.signal.aborted)).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it.each(['completed', 'in_progress', 'read failure', 'empty body', 'stalled token'])(
    'reads an idle response without stopping a live turn: %s', async (answer) => {
      let stream: Request | undefined;
      let reads = 0;
      let tokens = 0;
      const { wrapper } = gateway({
        'POST /v1/responses': (request) => { stream = request; return quiet(request, opening); },
        'GET /v1/responses/resp_1': () => {
          reads += 1;
          if (reads === 1 && answer === 'read failure') return refusal(503, 'instance_unavailable');
          if (reads === 1 && answer === 'empty body') return json(200, {});
          const status = reads === 1 && answer === 'in_progress' ? 'in_progress' : 'completed';
          return json(200, response('resp_1', status, [message('msg_1', 'done')]));
        },
      }, () => ++tokens === 2 && answer === 'stalled token' ? new Promise<string>(() => {}) : 'tok');
      const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
      let done = false;
      try {
        act(() => { void result.current.send({ model: 'coder', input: 'hello' }).then(() => { done = true; }); });
        await advance(STREAM_IDLE_MS - 1);
        expect(result.current.turn.responseId).toBe('resp_1');
        expect(reads).toBe(0);
        await advance(1);
        expect(tokens).toBe(answer === 'stalled token' ? 2 : 3);
        if (answer !== 'completed') {
          expect(done).toBe(false);
          expect(stream!.signal.aborted).toBe(false);
          expect(result.current.turn.status).toBe('running');
          if (answer === 'stalled token') await advance(REQUEST_TIMEOUT_MS);
          expect(stream!.signal.aborted).toBe(false);
          await advance(STREAM_IDLE_MS);
        }
        expect(done).toBe(true);
        expect(result.current.turn.status).toBe('completed');
        expect(result.current.turn.items).toEqual([{ kind: 'message', id: 'msg_1', role: 'assistant', text: 'done' }]);
        expect(stream!.signal.aborted).toBe(true);
        expect(vi.getTimerCount()).toBe(0);
      } finally { unmount(); }
    },
  );
});

describe('an idle read back beside the stream', () => {
  /** A stream that has opened and stays open, and a read back that stalls or answers when told to. */
  function idleTurn() {
    let stream!: { request: Request; body: ReadableStreamDefaultController<Uint8Array> };
    const reads: { request: Request; answer: (r: Response) => void }[] = [];
    const site = gateway({
      'POST /v1/responses': (request) => new Response(new ReadableStream<Uint8Array>({
        start(body) {
          stream = { request, body };
          emit(opening[0]!);
          request.signal.addEventListener('abort', () => body.error(new DOMException('aborted', 'AbortError')), { once: true });
        },
      }), { headers: { 'content-type': 'text/event-stream' } }),
      'GET /v1/responses/resp_1': (request) => new Promise<Response>((answer, reject) => {
        reads.push({ request, answer });
        request.signal.addEventListener('abort', () => reject(request.signal.reason), { once: true });
      }),
    });
    const emit = (event: object) => stream.body.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
    return { ...site, reads, emit, get stream() { return stream; } };
  }
  const completed = { type: 'response.completed', sequence_number: 1, response: response('resp_1', 'completed', [message('msg_1', 'streamed')]) };

  it.each(['ends the turn', 'closes'])('does not hold the stream while a read stalls: the stream %s', async (then) => {
    const turn = idleTurn();
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper: turn.wrapper });
    let done = false;
    try {
      act(() => { void result.current.send({ model: 'coder', input: 'hello' }).then(() => { done = true; }); });
      await advance(STREAM_IDLE_MS);
      expect(turn.reads).toHaveLength(1);
      turn.emit({ type: 'response.output_item.added', sequence_number: 1, item: message('msg_1', 'part', 'in_progress') });
      await advance(0);
      expect(result.current.turn.items).toMatchObject([{ id: 'msg_1', text: 'part' }]);
      if (then === 'ends the turn') {
        turn.emit(completed);
        await advance(0);
      } else {
        turn.stream.body.close();
        await advance(500);
        expect(result.current.turn.status).toBe('reconnecting');
        expect(turn.reads).toHaveLength(2);
        turn.reads[1]!.answer(json(200, response('resp_1', 'completed', [message('msg_1', 'streamed')])));
        await advance(0);
      }
      expect(result.current.turn).toMatchObject({ status: 'completed', items: [{ text: 'streamed' }], error: undefined });
      expect(done).toBe(true);
      expect(turn.reads[0]!.request.signal.aborted).toBe(true);
      expect(vi.getTimerCount()).toBe(0);
    } finally { unmount(); }
  });
});

describe('a system clock that is set back', () => {
  const HOUR_MS = 3_600_000;

  it('does not lengthen the wait for the first event', async () => {
    const { wrapper } = gateway({ 'POST /v1/responses': (request) => quiet(request) });
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    try {
      act(() => { void result.current.send({ model: 'coder', input: 'hello' }); });
      await advance(1_000);
      vi.setSystemTime(Date.now() - HOUR_MS);
      await advance(REQUEST_TIMEOUT_MS);
      expect(result.current.turn).toMatchObject({ status: 'failed', error: { code: 'outcome_unknown' } });
    } finally { unmount(); }
  });

  it('does not lengthen the two minutes of failed reads', async () => {
    const { wrapper } = gateway({
      'POST /v1/responses': () => sse(opening),
      'GET /v1/responses/resp_1': () => refusal(503, 'instance_unavailable'),
    });
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    try {
      act(() => { void result.current.send({ model: 'coder', input: 'hello' }); });
      await advance(5_000);
      expect(result.current.turn.status).toBe('reconnecting');
      vi.setSystemTime(Date.now() - HOUR_MS);
      await advance(120_000);
      expect(result.current.turn).toMatchObject({ status: 'failed', error: { code: 'outcome_unknown' } });
    } finally { unmount(); }
  });
});
