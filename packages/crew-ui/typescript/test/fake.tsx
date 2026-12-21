// A fake gateway for the hooks: a fetch that answers by method and path, and a
// CrewProvider around it. No network, no timers of its own.
import type { ReactNode } from 'react';
import { createCrew, type ResponseStreamEvent } from '@aws/kiro-crew';

import { CrewProvider } from '../src/index.js';

export type Answer = (request: Request, url: URL) => Response | Promise<Response>;

export const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });

/** Headers arrive, but the JSON body stays open until fetch's request signal aborts. */
export function stalledBody(request: Request): Response {
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      const abort = () => controller.error(new DOMException('aborted', 'AbortError'));
      if (request.signal.aborted) abort();
      else request.signal.addEventListener('abort', abort, { once: true });
    },
  });
  return new Response(body, { headers: { 'content-type': 'application/json' } });
}

export const refusal = (status: number, code: string) =>
  json(status, { error: { type: 'permission_error', code, message: code } });

/** An event stream that sends `events` and closes. */
export function sse(events: Partial<ResponseStreamEvent>[]): Response {
  const body = events.map((e) => `event: ${e.type}\ndata: ${JSON.stringify(e)}\n\n`).join('');
  return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
}

export function gateway(routes: Record<string, Answer>, token: NonNullable<Parameters<typeof createCrew>[0]>['token'] = 'tok') {
  const seen: { method: string; url: URL; body: string }[] = [];
  // Node's Request follows the caller's abort signal through a weakly held signal of its
  // own, so a Request nothing else holds can be collected before the abort reaches it.
  // Keeping each one here keeps its abort observable for the test that made it.
  const requests: Request[] = [];
  const fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    requests.push(request);
    request.signal.throwIfAborted();
    const url = new URL(request.url);
    seen.push({ method: request.method, url, body: await request.clone().text() });
    const answer = routes[`${request.method} ${url.pathname}`];
    return answer ? answer(request, url) : refusal(404, 'not_found');
  }) as typeof globalThis.fetch;
  const crew = createCrew({ baseUrl: 'http://gateway.test', token, fetch });
  const wrapper = ({ children }: { children?: ReactNode }) => <CrewProvider crew={crew}>{children}</CrewProvider>;
  return { crew, seen, wrapper };
}

export const response = (id: string, status: string, output: unknown[] = [], extra: object = {}) => ({
  id,
  object: 'response',
  created_at: 1,
  model: 'coder',
  status,
  output,
  conversation: { id: 'conv_1' },
  ...extra,
});

export const message = (id: string, text: string, status = 'completed') => ({
  type: 'message',
  id,
  role: 'assistant',
  status,
  content: [{ type: 'output_text', text, annotations: [] }],
});
