// Checks that need no gateway: the generated code against the spec, and the
// wrapper against a fake fetch.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import * as sdk from '../src/index.js';
import { createCrew, CrewApiError, getConversation, listModels, unwrap } from '../src/index.js';

// Compiled to dist/test/, so the spec is three levels up.
const spec = JSON.parse(
  readFileSync(new URL('../../../spec/crew-api.openapi.json', import.meta.url), 'utf8'),
) as { paths: Record<string, Record<string, { operationId?: string; 'x-crew-status'?: string }>> };

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } });

function fake(answer: (request: Request) => Response) {
  const seen: Request[] = [];
  const fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    seen.push(request.clone());
    return answer(request);
  }) as typeof globalThis.fetch;
  return { seen, fetch };
}

test('one generated function per available spec operation', () => {
  const ops = Object.values(spec.paths).flatMap((item) => Object.values(item));
  assert.ok(ops.length > 0);
  for (const op of ops) {
    assert.equal(op['x-crew-status'], 'available');
    const id = op.operationId ?? '';
    assert.match(id, /^(list|get|create|update|delete|decide|revoke|cancel|resume|run|search)[A-Z][A-Za-z]+$/);
    assert.equal(typeof (sdk as Record<string, unknown>)[id], 'function', `no function for ${id}`);
  }
});

test('a call sends the credential, the version and the escaped path', async () => {
  const { seen, fetch } = fake(() => json(200, { id: 'conv_1', object: 'conversation', created_at: 1, metadata: {} }));
  const crew = createCrew({ baseUrl: 'http://crew.test/', token: async () => 'tok-1', fetch });
  const conversation = unwrap(
    await getConversation({ client: crew.client, path: { conversation_id: 'conv/1' } }),
  );
  assert.equal(conversation.id, 'conv_1');
  const request = seen[0]!;
  assert.equal(new URL(request.url).pathname, '/v1/conversations/conv%2F1');
  assert.equal(request.headers.get('authorization'), 'Bearer tok-1');
  assert.equal(request.headers.get('crew-api-version'), '1.0');
});

test('a refusal is typed, and unwrap throws it', async () => {
  const body = { error: { type: 'authentication_error', code: 'invalid_token', message: 'no', param: null, request_id: 'req_1' } };
  const { fetch } = fake(() => json(401, body));
  const crew = createCrew({ baseUrl: 'http://crew.test', fetch });
  const result = await listModels({ client: crew.client });
  assert.equal(result.data, undefined);
  assert.throws(
    () => unwrap(result),
    (error: unknown) =>
      error instanceof CrewApiError &&
      error.status === 401 &&
      error.code === 'invalid_token' &&
      error.type === 'authentication_error' &&
      error.requestId === 'req_1',
  );
});

test('streamResponse asks for a stream once and yields each event', async () => {
  const text =
    ': keep-alive\n\n' +
    'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","sequence_number":4,"delta":"hi"}\n\n' +
    'event: response.completed\ndata: {"type":"response.completed","sequence_number":5}\n\n';
  const { seen, fetch } = fake(() => new Response(text, { status: 200, headers: { 'content-type': 'text/event-stream' } }));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const events = [];
  for await (const event of crew.streamResponse({ model: 'agent', input: 'hello' })) events.push(event);
  assert.deepEqual(
    events.map((e) => e.type),
    ['response.output_text.delta', 'response.completed'],
  );
  assert.equal(events[0]!.delta, 'hi');
  assert.equal(seen.length, 1);
  assert.equal(seen[0]!.headers.get('accept'), 'text/event-stream');
  assert.equal(seen[0]!.headers.get('authorization'), 'Bearer tok-1');
  assert.equal(((await seen[0]!.json()) as { stream: boolean }).stream, true);
});

test('a refused stream throws the typed error and is not sent again', async () => {
  const body = { error: { type: 'rate_limit_error', code: 'rate_limited', message: 'slow down', param: null } };
  const { seen, fetch } = fake(() => json(429, body, { 'retry-after': '7' }));
  const crew = createCrew({ baseUrl: 'http://crew.test', fetch });
  await assert.rejects(
    async () => {
      for await (const _ of crew.streamResponse({ model: 'agent', input: 'hello' })) void _;
    },
    (error: unknown) => error instanceof CrewApiError && error.code === 'rate_limited' && error.retryAfter === 7,
  );
  assert.equal(seen.length, 1);
});

test('an event stream that ends in an error frame throws resync_required', async () => {
  const error = { error: { type: 'invalid_request_error', code: 'resync_required', message: 'read again', param: null, latest_seq: 9 } };
  const text =
    'id: 3\n\n' +
    'id: 4\nevent: turn.started\ndata: {"seq":4,"type":"turn.started","data":{}}\n\n' +
    `event: error\ndata: ${JSON.stringify(error)}\n\n`;
  const { fetch } = fake(() => new Response(text, { status: 200, headers: { 'content-type': 'text/event-stream' } }));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const seen: number[] = [];
  await assert.rejects(
    async () => {
      for await (const event of crew.streamEvents({ since: 3 })) seen.push(event.seq);
    },
    (e: unknown) => e instanceof CrewApiError && e.status === 410 && e.code === 'resync_required',
  );
  assert.deepEqual(seen, [4]);
});

test("a Responses stream's error event is yielded, not thrown", async () => {
  const text =
    'event: error\ndata: {"type":"error","sequence_number":2,"code":"internal_error","message":"engine stopped","param":null}\n\n';
  const { fetch } = fake(() => new Response(text, { status: 200, headers: { 'content-type': 'text/event-stream' } }));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const events = [];
  for await (const event of crew.streamResponse({ model: 'agent', input: 'hello' })) events.push(event);
  assert.deepEqual(
    events.map((e) => e.type),
    ['error'],
  );
});

test('openaiOptions change only the address and the key', async () => {
  const crew = createCrew({ baseUrl: 'http://127.0.0.1:5476/', token: 'tok-1' });
  assert.deepEqual(await crew.openaiOptions(), { baseURL: 'http://127.0.0.1:5476/v1', apiKey: 'tok-1' });
});
