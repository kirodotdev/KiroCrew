import { StrictMode, Suspense, useEffect, useLayoutEffect } from 'react';
import { act, render, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { useResponseStream } from '../src/index.js';
import { gateway, json, message, refusal, response, sse, stalledBody } from './fake.js';

const opening = [
  { type: 'response.created', sequence_number: 0, response: response('resp_1', 'in_progress') },
  { type: 'response.in_progress', sequence_number: 1, response: response('resp_1', 'in_progress') },
] as never[];

/** An event stream that sends `events` and stays open until the request is aborted. */
function openStream(request: Request, events: object[]): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const e of events) controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
      request.signal.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')));
    },
  });
  return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
}

describe('useResponseStream', () => {
  it('runs a child mount-effect send after StrictMode replays effects', async () => {
    const { wrapper, seen } = gateway({
      'POST /v1/responses': (request) => openStream(request, opening),
    });
    const sent: Promise<void>[] = [];
    const rejected = vi.fn();
    function Child({ send }: { send: ReturnType<typeof useResponseStream>['send'] }) {
      useEffect(() => {
        sent.push(send({ model: 'coder', input: 'hello' }).catch(rejected));
      }, [send]);
      return null;
    }
    function Parent() {
      const { turn, send } = useResponseStream();
      return <><Child send={send} /><output>{turn.status}</output></>;
    }
    const { getByRole, unmount } = render(<StrictMode><Parent /></StrictMode>, { wrapper });
    try {
      expect(sent).toHaveLength(2);
      expect(getByRole('status').textContent).toBe('sending');
      await waitFor(() => expect(getByRole('status').textContent).toBe('running'));
      expect(seen.map((request) => `${request.method} ${request.url.pathname}`)).toEqual(['POST /v1/responses']);
    } finally {
      unmount();
      await act(async () => { await Promise.all(sent); });
    }
    expect(rejected).not.toHaveBeenCalled();
  });

  it('shows sending when a child starts a turn in its mount effect', async () => {
    const { wrapper } = gateway({}, () => new Promise<string>(() => {}));
    let sent: Promise<void>;
    function Child({ send }: { send: ReturnType<typeof useResponseStream>['send'] }) {
      useEffect(() => { sent = send({ model: 'coder', input: 'hello' }); }, [send]);
      return null;
    }
    function Parent() {
      const { turn, send } = useResponseStream();
      return <><Child send={send} /><output>{turn.status}</output></>;
    }
    const { getByRole, unmount } = render(<Parent />, { wrapper });
    try {
      expect(getByRole('status').textContent).toBe('sending');
    } finally {
      unmount();
      await act(() => sent!);
    }
  });

  it('streams a turn to its end and sends it once, with an idempotency key', async () => {
    const { wrapper, seen } = gateway({
      'POST /v1/responses': () =>
        sse([
          ...opening,
          { type: 'response.output_item.added', sequence_number: 2, item: message('msg_1', '', 'in_progress') as never },
          { type: 'response.output_text.delta', sequence_number: 3, item_id: 'msg_1', delta: 'Hi' },
          { type: 'response.completed', sequence_number: 4, response: response('resp_1', 'completed', [message('msg_1', 'Hi')]) as never },
        ]),
    });
    const { result } = renderHook(() => useResponseStream(), { wrapper });
    await act(() => result.current.send({ model: 'coder', input: 'hello', conversation: 'conv_1' }));
    expect(result.current.turn.status).toBe('completed');
    expect(result.current.turn.items).toEqual([{ kind: 'message', id: 'msg_1', role: 'assistant', text: 'Hi' }]);
    const posts = seen.filter((s) => s.method === 'POST');
    expect(posts).toHaveLength(1);
    expect(JSON.parse(posts[0]!.body)).toEqual({ model: 'coder', input: 'hello', conversation: 'conv_1', stream: true });
  });

  it('shows a turn refused before it started as failed, with the code', async () => {
    const { wrapper } = gateway({ 'POST /v1/responses': () => refusal(404, 'model_not_found') });
    const { result } = renderHook(() => useResponseStream(), { wrapper });
    await act(() => result.current.send({ model: 'nobody', input: 'hello' }));
    expect(result.current.turn.status).toBe('failed');
    expect(result.current.turn.error?.code).toBe('model_not_found');
  });

  it('ends on an error event without reading the turn back', async () => {
    const { wrapper, seen } = gateway({
      'POST /v1/responses': () => sse([...opening, { type: 'error', sequence_number: 2, code: 'internal_error', message: 'boom' }]),
    });
    const { result } = renderHook(() => useResponseStream(), { wrapper });
    await act(() => result.current.send({ model: 'coder', input: 'hello' }));
    expect(result.current.turn.status).toBe('failed');
    expect(seen.map((s) => s.method)).toEqual(['POST']);
  });

  it('reads a turn whose stream closed early until it has ended', async () => {
    let reads = 0;
    const { wrapper } = gateway({
      'POST /v1/responses': () => sse(opening),
      'GET /v1/responses/resp_1': () => {
        reads += 1;
        return json(200, reads === 1 ? response('resp_1', 'in_progress') : response('resp_1', 'cancelled', [message('msg_1', 'Hal')]));
      },
    });
    const { result } = renderHook(() => useResponseStream(), { wrapper });
    let sent: Promise<void> | undefined;
    act(() => {
      sent = result.current.send({ model: 'coder', input: 'hello' });
    });
    await waitFor(() => expect(result.current.turn.status).toBe('reconnecting'));
    await act(() => sent!);
    expect(reads).toBe(2);
    expect(result.current.turn.status).toBe('cancelled');
    expect(result.current.turn.items).toEqual([{ kind: 'message', id: 'msg_1', role: 'assistant', text: 'Hal' }]);
  });

  it('stops a running turn and shows how it ended; one turn at a time', async () => {
    const { wrapper, seen } = gateway({
      'POST /v1/responses': (request) => openStream(request, opening),
      'POST /v1/responses/resp_1/cancel': () => json(200, response('resp_1', 'cancelled')),
    });
    const { result } = renderHook(() => useResponseStream(), { wrapper });
    let sent: Promise<void> | undefined;
    act(() => {
      sent = result.current.send({ model: 'coder', input: 'hello' });
    });
    await waitFor(() => expect(result.current.turn.responseId).toBe('resp_1'));
    await expect(result.current.send({ model: 'coder', input: 'again' })).rejects.toThrow(/still running/);
    await act(() => result.current.cancel());
    await act(() => sent!);
    expect(result.current.turn.status).toBe('cancelled');
    expect(seen.map((s) => `${s.method} ${s.url.pathname}`)).toEqual([
      'POST /v1/responses',
      'POST /v1/responses/resp_1/cancel',
    ]);
  });

  it('stays busy until the gateway says how a stopped turn ended', async () => {
    let answerCancel: (() => void) | undefined;
    const { wrapper } = gateway({
      'POST /v1/responses': (request) => openStream(request, opening),
      'POST /v1/responses/resp_1/cancel': () =>
        new Promise<Response>((resolve) => {
          answerCancel = () => resolve(json(200, response('resp_1', 'cancelled', [message('msg_1', 'first')])));
        }),
    });
    const { result } = renderHook(() => useResponseStream(), { wrapper });
    let sendDone = false;
    act(() => {
      void result.current.send({ model: 'coder', input: 'one' }).then(() => {
        sendDone = true;
      });
    });
    await waitFor(() => expect(result.current.turn.responseId).toBe('resp_1'));
    let cancelled: Promise<void> | undefined;
    act(() => {
      cancelled = result.current.cancel();
    });
    await waitFor(() => expect(answerCancel).toBeDefined());
    await expect(result.current.send({ model: 'coder', input: 'two' })).rejects.toThrow(/still running/);
    expect(result.current.turn.status).toBe('running');
    expect(sendDone).toBe(false);
    answerCancel!();
    await act(() => cancelled!);
    await waitFor(() => expect(sendDone).toBe(true));
    expect(result.current.turn.status).toBe('cancelled');
    expect(result.current.turn.items).toEqual([{ kind: 'message', id: 'msg_1', role: 'assistant', text: 'first' }]);
  });

  it('reads a stopped turn back when the stop answers in_progress or fails', async () => {
    for (const stopAnswer of [() => json(200, response('resp_1', 'in_progress')), () => refusal(503, 'instance_unavailable')]) {
      let reads = 0;
      const { wrapper } = gateway({
        'POST /v1/responses': (request) => openStream(request, opening),
        'POST /v1/responses/resp_1/cancel': stopAnswer,
        'GET /v1/responses/resp_1': () => {
          reads += 1;
          return json(200, response('resp_1', 'cancelled'));
        },
      });
      const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
      act(() => {
        void result.current.send({ model: 'coder', input: 'hello' });
      });
      await waitFor(() => expect(result.current.turn.responseId).toBe('resp_1'));
      await act(() => result.current.cancel());
      expect(reads).toBe(1);
      expect(result.current.turn.status).toBe('cancelled');
      expect(result.current.turn.error).toBeUndefined();
      unmount();
    }
  });

  it('tries a read back again while the gateway cannot answer, and stops on a refusal', async () => {
    const answers = [refusal(503, 'instance_unavailable'), json(200, response('resp_1', 'completed', [message('msg_1', 'done')]))];
    const { wrapper } = gateway({
      'POST /v1/responses': () => sse(opening),
      'GET /v1/responses/resp_1': () => answers.shift() ?? refusal(500, 'unexpected'),
    });
    const { result } = renderHook(() => useResponseStream(), { wrapper });
    await act(() => result.current.send({ model: 'coder', input: 'hello' }));
    expect(result.current.turn.status).toBe('completed');

    const gone = gateway({ 'POST /v1/responses': () => sse(opening), 'GET /v1/responses/resp_1': () => refusal(404, 'not_found') });
    const second = renderHook(() => useResponseStream(), { wrapper: gone.wrapper });
    await act(() => second.result.current.send({ model: 'coder', input: 'hello' }));
    expect(second.result.current.turn.status).toBe('failed');
    expect(second.result.current.turn.error?.code).toBe('not_found');
    expect(gone.seen.filter((s) => s.method === 'GET')).toHaveLength(1);
  });

  it('shows nothing of the old client’s turn after the client changes, and leaves its stream', async () => {
    let aborted = false;
    const first = gateway({
      'POST /v1/responses': (request) => {
        request.signal.addEventListener('abort', () => {
          aborted = true;
        });
        return openStream(request, [
          ...opening,
          { type: 'response.output_item.added', sequence_number: 2, item: message('msg_1', '', 'in_progress') },
          { type: 'response.output_text.delta', sequence_number: 3, item_id: 'msg_1', delta: 'secret of account A' },
        ]);
      },
    });
    const second = gateway({});
    const renders: string[] = [];
    let wrapper = first.wrapper;
    const { result, rerender } = renderHook(
      () => {
        const stream = useResponseStream();
        renders.push(stream.turn.items.map((i) => (i.kind === 'message' ? i.text : '')).join(''));
        return stream;
      },
      { wrapper: ({ children }) => wrapper({ children }) },
    );
    act(() => {
      void result.current.send({ model: 'coder', input: 'hello' });
    });
    await waitFor(() => expect(renders.at(-1)).toBe('secret of account A'));
    const before = renders.length;
    wrapper = second.wrapper;
    rerender();
    expect(renders.slice(before)).not.toContain('secret of account A');
    expect(result.current.turn.status).toBe('idle');
    await waitFor(() => expect(aborted).toBe(true));
    // Back to the first client: still nothing of its old turn.
    const back = renders.length;
    wrapper = first.wrapper;
    rerender();
    expect(renders.slice(back)).not.toContain('secret of account A');
    expect(result.current.turn.status).toBe('idle');
  });

  it('gives up reading back a turn after two minutes of failed reads, and frees the hook', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date', 'performance'] });
    try {
      let reads = 0;
      const { wrapper } = gateway({
        'POST /v1/responses': () => sse(opening),
        'GET /v1/responses/resp_1': () => {
          reads += 1;
          return refusal(503, 'instance_unavailable');
        },
      });
      const { result } = renderHook(() => useResponseStream(), { wrapper });
      let done = false;
      act(() => {
        void result.current.send({ model: 'coder', input: 'hello' }).then(() => {
          done = true;
        });
      });
      for (let i = 0; i < 40 && !done; i++) {
        await act(() => vi.advanceTimersByTimeAsync(10_000));
      }
      expect(done).toBe(true);
      expect(result.current.turn.status).toBe('failed');
      expect(result.current.turn.error?.code).toBe('outcome_unknown');
      expect(reads).toBeGreaterThan(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('gives up stalled readback bodies at the two-minute deadline and frees the hook', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date', 'performance'] });
    const requests: Request[] = [];
    const { wrapper } = gateway({
      'POST /v1/responses': () => sse(opening),
      'GET /v1/responses/resp_1': (request) => {
        requests.push(request);
        return stalledBody(request);
      },
    });
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    let done = false;
    try {
      act(() => {
        void result.current.send({ model: 'coder', input: 'hello' }).then(() => { done = true; });
      });
      await act(() => vi.advanceTimersByTimeAsync(500));
      expect(requests).toHaveLength(1);
      await act(() => vi.advanceTimersByTimeAsync(119_999));
      expect(done).toBe(false);
      await act(() => vi.advanceTimersByTimeAsync(1));
      expect(done).toBe(true);
      expect(result.current.turn.error?.code).toBe('outcome_unknown');
      expect(requests.length).toBeGreaterThan(1);
      expect(requests.every((request) => request.signal.aborted)).toBe(true);
      act(() => result.current.reset());
      expect(result.current.turn.status).toBe('idle');
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it('reads back a cancelled turn after the cancel response body stalls', async () => {
    const { wrapper, seen } = gateway({
      'POST /v1/responses': (request) => openStream(request, opening),
      'POST /v1/responses/resp_1/cancel': stalledBody,
      'GET /v1/responses/resp_1': () => json(200, response('resp_1', 'cancelled')),
    });
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    let sent: Promise<void> | undefined;
    act(() => { sent = result.current.send({ model: 'coder', input: 'hello' }); });
    await waitFor(() => expect(result.current.turn.responseId).toBe('resp_1'));
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date', 'performance'] });
    let done = false;
    try {
      act(() => {
        void result.current.cancel().then(() => { done = true; });
      });
      await act(() => vi.advanceTimersByTimeAsync(29_999));
      expect(done).toBe(false);
      expect(seen.filter((request) => request.method === 'GET')).toHaveLength(0);
      await act(() => vi.advanceTimersByTimeAsync(501));
      expect(done).toBe(true);
      await act(() => sent!);
      expect(result.current.turn.status).toBe('cancelled');
      expect(seen.filter((request) => request.method === 'GET')).toHaveLength(1);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      unmount();
      vi.useRealTimers();
    }
  });

  it('resolves send once the last event is folded, even if the stream stays open', async () => {
    const { wrapper } = gateway({
      'POST /v1/responses': (request) =>
        openStream(request, [
          ...opening,
          { type: 'response.completed', sequence_number: 2, response: response('resp_1', 'completed', [message('msg_1', 'done')]) },
        ]),
    });
    const { result } = renderHook(() => useResponseStream(), { wrapper });
    await act(() => result.current.send({ model: 'coder', input: 'hello' }));
    expect(result.current.turn.status).toBe('completed');
  });

  it('a send or cancel kept from an earlier client acts on nothing', async () => {
    const first = gateway({});
    const second = gateway({ 'POST /v1/responses': (request) => openStream(request, opening) });
    let wrapper = first.wrapper;
    const { result, rerender } = renderHook(() => useResponseStream(), {
      wrapper: ({ children }) => wrapper({ children }),
    });
    const oldSend = result.current.send;
    const oldCancel = result.current.cancel;
    wrapper = second.wrapper;
    rerender();
    act(() => {
      void result.current.send({ model: 'coder', input: 'hello' });
    });
    await waitFor(() => expect(result.current.turn.responseId).toBe('resp_1'));
    await act(() => oldCancel());
    await expect(oldSend({ model: 'coder', input: 'again' })).rejects.toThrow(/earlier client/);
    expect(first.seen).toEqual([]);
    expect(result.current.turn.status).toBe('running');
    await act(() => {
      void result.current.cancel();
    });
  });

  it.each(['idle', 'running'])('keeps a turn sent from a layout effect of the client change, with the old turn %s', async (old) => {
    const first = gateway({ 'POST /v1/responses': (request) => openStream(request, opening) });
    let sentTo: Request | undefined;
    const second = gateway({ 'POST /v1/responses': (request) => { sentTo = request; return openStream(request, opening); } });
    let wrapper = first.wrapper;
    let switched = false;
    const refused = vi.fn();
    const { result, rerender, unmount } = renderHook(() => {
      const stream = useResponseStream();
      useLayoutEffect(() => {
        if (switched) stream.send({ model: 'coder', input: 'new' }).catch(refused);
      }, [stream.send]);
      return stream;
    }, { wrapper: ({ children }) => wrapper({ children }) });
    try {
      if (old === 'running') {
        act(() => { void result.current.send({ model: 'coder', input: 'old' }); });
        await waitFor(() => expect(result.current.turn.status).toBe('running'));
      }
      switched = true;
      wrapper = second.wrapper;
      rerender();
      await waitFor(() => expect(result.current.turn.status).toBe('running'));
      expect(refused).not.toHaveBeenCalled();
      expect(sentTo!.signal.aborted).toBe(false);
    } finally { unmount(); }
  });

  it('keeps a running turn while a Suspense fallback hides it', async () => {
    let request: Request | undefined;
    let feed!: ReadableStreamDefaultController<Uint8Array>;
    const { wrapper } = gateway({
      'POST /v1/responses': (r) => {
        request = r;
        return new Response(new ReadableStream<Uint8Array>({
          start(controller) {
            feed = controller;
            for (const e of opening) emit(e);
          },
        }), { headers: { 'content-type': 'text/event-stream' } });
      },
    });
    const emit = (e: object) => feed.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(e)}\n\n`));
    let current!: ReturnType<typeof useResponseStream>;
    let suspended: Promise<void> | undefined;
    const Chat = () => { current = useResponseStream(); return <p>{current.turn.status}</p>; };
    const Sibling = () => { if (suspended) throw suspended; return null; };
    const tree = () => <Suspense fallback={<i>loading</i>}><Chat /><Sibling /></Suspense>;
    const { container, rerender, unmount } = render(tree(), { wrapper });
    try {
      act(() => { void current.send({ model: 'coder', input: 'hello' }); });
      await waitFor(() => expect(current.turn.status).toBe('running'));
      let show!: () => void;
      suspended = new Promise((resolve) => { show = resolve; });
      rerender(tree());
      expect(container.querySelector('i')).not.toBeNull();
      expect(request!.signal.aborted).toBe(false);
      suspended = undefined;
      await act(async () => show());
      expect(container.querySelector('i')).toBeNull();
      act(() => emit({ type: 'response.completed', sequence_number: 2, response: response('resp_1', 'completed') }));
      await waitFor(() => expect(container.querySelector('p')!.textContent).toBe('completed'));
    } finally { unmount(); }
  });

  it('a cancel kept from before a client change stops nothing once the same client is back', async () => {
    const first = gateway({ 'POST /v1/responses': (request) => openStream(request, opening) });
    const second = gateway({});
    let wrapper = first.wrapper;
    const { result, rerender, unmount } = renderHook(() => useResponseStream(), { wrapper: ({ children }) => wrapper({ children }) });
    try {
      const kept = result.current.cancel;
      wrapper = second.wrapper;
      rerender();
      wrapper = first.wrapper;
      rerender();
      act(() => { void result.current.send({ model: 'coder', input: 'new' }); });
      await waitFor(() => expect(result.current.turn.status).toBe('running'));
      await act(() => kept());
      expect(result.current.turn.status).toBe('running');
      expect(first.seen.map((request) => request.url.pathname)).toEqual(['/v1/responses']);
    } finally { unmount(); }
  });

  it('a send kept after unmount starts nothing', async () => {
    const { wrapper, seen } = gateway({ 'POST /v1/responses': (request) => openStream(request, opening) });
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    const kept = result.current.send;
    unmount();
    await expect(kept({ model: 'coder', input: 'hello' })).rejects.toThrow(/earlier client/);
    expect(seen).toEqual([]);
  });

  it('leaves the stream when it unmounts', async () => {
    let aborted = false;
    const { wrapper } = gateway({
      'POST /v1/responses': (request) => {
        request.signal.addEventListener('abort', () => {
          aborted = true;
        });
        return openStream(request, opening);
      },
    });
    const { result, unmount } = renderHook(() => useResponseStream(), { wrapper });
    act(() => {
      void result.current.send({ model: 'coder', input: 'hello' });
    });
    await waitFor(() => expect(result.current.turn.responseId).toBe('resp_1'));
    unmount();
    await waitFor(() => expect(aborted).toBe(true));
  });
});
