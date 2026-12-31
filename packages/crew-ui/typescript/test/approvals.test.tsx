import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { usePendingApprovals } from '../src/index.js';
import { gateway, json, refusal, stalledBody } from './fake.js';

const approval = (id: string) => ({ object: 'approval', id, conversation: 'conv_1', created_at: 1, state: 'pending' });
const list = (data: unknown[]) => ({ object: 'list', data, has_more: false });
const event = (seq: number, type: string) => ({
  seq, event_id: `evt_${seq}`, type, conversation: 'conv_1', response: 'resp_1', created_at: 1, data: { approval_id: 'apr_1' },
});
const sse = (events: object[]) =>
  new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(''), { headers: { 'content-type': 'text/event-stream' } });

/** An event stream the test feeds by hand; it stays open until the request is aborted. */
function liveStream(request: Request) {
  let push: (e: object) => void = () => undefined;
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      push = (e) => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
      request.signal.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')));
    },
  });
  return { response: new Response(body, { headers: { 'content-type': 'text/event-stream' } }), push: (e: object) => push(e) };
}

const isStream = (request: Request) => (request.headers.get('accept') ?? '').includes('text/event-stream');

describe('usePendingApprovals', () => {
  it('reads once without a conversation', async () => {
    const { wrapper, seen } = gateway({ 'GET /v1/crew/approvals': () => json(200, list([approval('apr_1')])) });
    const { result } = renderHook(() => usePendingApprovals(), { wrapper });
    await waitFor(() => expect(result.current.data).toHaveLength(1));
    expect(Object.fromEntries(seen[0]!.url.searchParams)).toEqual({ state: 'pending' });
    expect(seen).toHaveLength(1);
  });

  it('follows a conversation from the cursor it read before the list', async () => {
    let pending: unknown[] = [];
    let feed: ((e: object) => void) | undefined;
    const { wrapper, seen } = gateway({
      'GET /v1/crew/events': (request) => {
        if (!isStream(request)) return json(200, { events: [], has_more: false, latest_seq: 5 });
        const live = liveStream(request);
        feed = live.push;
        return live.response;
      },
      'GET /v1/crew/approvals': () => json(200, list(pending)),
    });
    const { result } = renderHook(() => usePendingApprovals('conv_1'), { wrapper });
    await waitFor(() => expect(feed).toBeDefined());
    expect(result.current.data).toEqual([]);
    const paths = seen.map((s) => `${s.url.pathname}${s.url.search}`);
    expect(paths).toEqual([
      '/v1/crew/events?conversation=conv_1',
      '/v1/crew/approvals?state=pending&conversation=conv_1',
      '/v1/crew/events?conversation=conv_1&since=5',
    ]);

    pending = [approval('apr_1')];
    feed!(event(6, 'approval.requested'));
    await waitFor(() => expect(result.current.data?.map((a) => a.id)).toEqual(['apr_1']));
    pending = [];
    feed!(event(7, 'approval.decided'));
    await waitFor(() => expect(result.current.data).toEqual([]));
  });

  it('follows again from the last event after the stream ends, and starts over after 410', async () => {
    const streams: string[] = [];
    const { wrapper } = gateway({
      'GET /v1/crew/events': (request, url) => {
        if (!isStream(request)) return json(200, { events: [], has_more: false, latest_seq: streams.length ? 20 : 5 });
        streams.push(url.searchParams.get('since') ?? '');
        if (streams.length === 1) return sse([event(6, 'turn.started')]); // then the stream ends
        if (streams.length === 2) return refusal(410, 'resync_required');
        return liveStream(request).response;
      },
      'GET /v1/crew/approvals': () => json(200, list([])),
    });
    renderHook(() => usePendingApprovals('conv_1'), { wrapper });
    await waitFor(() => expect(streams).toEqual(['5', '6', '20']), { timeout: 5000 });
  });

  it.each(['events', 'initial approvals', 'approval event'])('retries a stalled %s body and keeps following', async (site) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
    let cursors = 0;
    let lists = 0;
    let stalled: Request | undefined;
    let stream: Request | undefined;
    const { wrapper } = gateway({
      'GET /v1/crew/events': (request) => {
        if (isStream(request)) {
          if (site === 'approval event' && lists === 1) return sse([event(6, 'approval.requested')]);
          stream = request;
          return liveStream(request).response;
        }
        cursors += 1;
        if (site === 'events' && cursors === 1) {
          stalled = request;
          return stalledBody(request);
        }
        return json(200, { events: [], has_more: false, latest_seq: 5 });
      },
      'GET /v1/crew/approvals': (request) => {
        lists += 1;
        if ((site === 'initial approvals' && lists === 1) || (site === 'approval event' && lists === 2)) {
          stalled = request;
          return stalledBody(request);
        }
        return json(200, list(stalled ? [approval('apr_1')] : []));
      },
    });
    const { result, unmount } = renderHook(() => usePendingApprovals('conv_1'), { wrapper });
    try {
      await act(() => vi.advanceTimersByTimeAsync(29_999));
      expect(stalled).toBeDefined();
      expect(stalled!.signal.aborted).toBe(false);
      expect(cursors).toBe(1);
      await act(() => vi.advanceTimersByTimeAsync(501));
      expect(stalled!.signal.aborted).toBe(true);
      expect(cursors).toBe(2);
      expect(result.current.data?.map((a) => a.id)).toEqual(['apr_1']);
      expect(result.current.error).toBeUndefined();
      expect(stream).toBeDefined();
      await act(() => vi.advanceTimersByTimeAsync(120_000));
      expect(stream!.signal.aborted).toBe(false);
      expect(cursors).toBe(2);
      expect(vi.getTimerCount()).toBe(1); // the live stream's idle timer
      unmount();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it('tries again while the gateway cannot answer, and stops on a refusal', async () => {
    const refused = gateway({ 'GET /v1/crew/events': () => refusal(403, 'insufficient_scope') });
    const busy = gateway({ 'GET /v1/crew/events': () => refusal(503, 'instance_unavailable') });
    const a = renderHook(() => usePendingApprovals('conv_1'), { wrapper: refused.wrapper });
    renderHook(() => usePendingApprovals('conv_1'), { wrapper: busy.wrapper });
    await waitFor(() => expect((a.result.current.error as { code?: string } | undefined)?.code).toBe('insufficient_scope'));
    // Both started together with the same waits: by the time the 503 was asked again,
    // the refusal would have been asked again too, had it been retried.
    await waitFor(() => expect(busy.seen.length).toBeGreaterThanOrEqual(2), { timeout: 5000 });
    expect(refused.seen).toHaveLength(1);
  });

  describe('a paused grant', () => {
    let status: string;
    let refused: () => Response;
    const start = (grantRead = 'answers') => {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
      status = 'paused';
      refused = () => refusal(403, 'grant_paused');
      const { wrapper, seen } = gateway({
        'GET /v1/crew/grant': () => {
          if (status === 'revoked') return refusal(401, 'token_revoked');
          if (grantRead === 'says active') return json(200, { status: 'active' });
          return status === 'paused' && grantRead === 'is refused too' ? refusal(403, 'grant_paused') : json(200, { status });
        },
        'GET /v1/crew/events': (request) => {
          if (status !== 'active') return refused();
          return isStream(request) ? liveStream(request).response : json(200, { events: [], has_more: false, latest_seq: 5 });
        },
        'GET /v1/crew/approvals': () => json(200, list([approval('apr_1')])),
      });
      const calls = (path: string) => seen.filter((s) => s.url.pathname === path).length;
      return { ...renderHook(() => usePendingApprovals('conv_1'), { wrapper }), calls };
    };
    const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

    it.each(['answers', 'is refused too'])('follows again once the owner resumes it, without repeating the refused call: the grant read %s', async (grantRead) => {
      const { result, unmount, calls } = start(grantRead);
      try {
        await advance(60_000);
        expect((result.current.error as { code?: string }).code).toBe('grant_paused');
        expect(calls('/v1/crew/events')).toBe(1);
        // Waits of 0.5, 1, 2, 4 and 8 seconds, then 10 seconds each.
        expect(calls('/v1/crew/grant')).toBe(9);
        status = 'active';
        await advance(11_000);
        expect(result.current.error).toBeUndefined();
        expect(result.current.data?.map((a) => a.id)).toEqual(['apr_1']);
      } finally {
        unmount();
        vi.useRealTimers();
      }
    });

    it('stops when it is refused again although the grant never read as paused', async () => {
      const { result, unmount, calls } = start('says active');
      try {
        await advance(60_000);
        expect((result.current.error as { code?: string }).code).toBe('grant_paused');
        expect(calls('/v1/crew/events')).toBe(2);
        expect(calls('/v1/crew/grant')).toBe(2);
      } finally {
        unmount();
        vi.useRealTimers();
      }
    });

    it('stops, and says so, when the grant is revoked while it is paused', async () => {
      const { result, unmount, calls } = start();
      try {
        await advance(1_000);
        status = 'revoked';
        await advance(10_000);
        expect((result.current.error as { code?: string }).code).toBe('token_revoked');
        const reads = calls('/v1/crew/grant');
        await advance(60_000);
        expect(calls('/v1/crew/grant')).toBe(reads);
      } finally {
        unmount();
        vi.useRealTimers();
      }
    });
  });

  it.each([1, 3, 4])('reads the list again from page one when its cursor was answered %d times', async (times) => {
    let answered = 0;
    const { wrapper, seen } = gateway({
      'GET /v1/crew/approvals': (_request, url) => {
        if (!url.searchParams.has('after')) return json(200, { ...list([approval(`apr_${answered}`)]), has_more: true, last_id: `apr_${answered}` });
        if (answered < times) {
          answered += 1;
          return refusal(400, 'invalid_request');
        }
        return json(200, list([approval('apr_last')]));
      },
    });
    const { result } = renderHook(() => usePendingApprovals(), { wrapper });
    await waitFor(() => expect(result.current.loading).toBe(false));
    if (times <= 3) expect(result.current.data?.map((a) => a.id)).toEqual([`apr_${times}`, 'apr_last']);
    else expect((result.current.error as { code?: string }).code).toBe('invalid_request');
    expect(seen).toHaveLength(2 * Math.min(times + 1, 4));
  });

  it('does not repeat a first page that is refused with 400', async () => {
    const { wrapper, seen } = gateway({ 'GET /v1/crew/approvals': () => refusal(400, 'invalid_request') });
    const { result } = renderHook(() => usePendingApprovals(), { wrapper });
    await waitFor(() => expect((result.current.error as { code?: string } | undefined)?.code).toBe('invalid_request'));
    expect(seen).toHaveLength(1);
  });
});
