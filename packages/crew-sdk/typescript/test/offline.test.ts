// Checks that need no gateway: the generated code against the spec, and the
// wrapper against a fake fetch.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import * as sdk from '../src/index.js';
import { createChat, createChatMessage, createCrew, createInboundWebhook, CrewApiError, getConversation, listModels, listOwnerBotMcpServers, StreamClosedError, unwrap } from '../src/index.js';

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
    assert.match(id, /^(list|get|create|update|delete|decide|renew|revoke|cancel|resume|run|search|rotate|close|reopen)[A-Z][A-Za-z]+$/);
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

test('createChat sends the key and no body and reads the row of the 201', async () => {
  const row = {
    id: 'chat_1', object: 'chat', instance: 'crew-1', title: null, model: 'ada', parent_id: null,
    conductor: false, created_at: 1, last_turn_at: null, last_activity_at: null, status: 'idle', last_speaker: null,
  };
  const { seen, fetch } = fake(() => json(201, row));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const chat = unwrap(await createChat({ client: crew.client, headers: { 'Idempotency-Key': 'key-1' } }));
  assert.deepEqual([chat.id, chat.title], ['chat_1', null]);
  const request = seen[0]!;
  assert.equal(request.method, 'POST');
  assert.equal(new URL(request.url).pathname, '/v1/crew/chats');
  assert.equal(request.headers.get('idempotency-key'), 'key-1');
  assert.equal(await request.text(), '');
});

test('an entry grant body keeps its own type and fields', async () => {
  const body: sdk.CreateEntryGrantRequest = { kind: 'entry', client_name: 'CI', scopes: ['responses:write'] };
  assert.deepEqual(body.scopes, ['responses:write']);
  const { seen, fetch } = fake(() => json(201, {}));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  await sdk.createOwnerEntryGrant({ client: crew.client, body });
  assert.deepEqual(await seen[0]!.json(), body);
});

test('createInboundWebhook sends the target and reads the token of the 201', async () => {
  const webhook = {
    id: 'wht_1', object: 'inbound_webhook', label: 'CI', url: 'http://crew.test/api/hooks/send',
    target: { kind: 'chat', id: 'chat_1', label: null }, instruction: '', enabled: true, require_signature: false,
    created_by: 'owner', created_at: 1, last_used_at: null, expires_at: null, rotated_at: null, previous_token_expires_at: null,
  };
  const { seen, fetch } = fake(() => json(201, { webhook, token: 'tok-new', signing_secret: null }));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const body = { label: 'CI', target: { kind: 'chat' as const, id: 'chat_1' } };
  const made = unwrap(await createInboundWebhook({ client: crew.client, body }));
  assert.deepEqual([made.token, made.webhook.target.id], ['tok-new', 'chat_1']);
  const request = seen[0]!;
  assert.equal(request.method, 'POST');
  assert.equal(new URL(request.url).pathname, '/v1/crew/inbound-webhooks');
  assert.deepEqual(await request.json(), body);
});

test('createChatMessage sends the text and the key and reads the 202', async () => {
  const sent = { id: 'msg_1', object: 'chat.message', chat: 'chat_1', status: 'queued', response_id: null };
  const { seen, fetch } = fake(() => json(202, sent));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const message = unwrap(
    await createChatMessage({
      client: crew.client,
      path: { chat_id: 'chat_1' },
      headers: { 'Idempotency-Key': 'key-1' },
      body: { text: 'hello' },
    }),
  );
  assert.deepEqual([message.status, message.response_id], ['queued', null]);
  const request = seen[0]!;
  assert.equal(request.method, 'POST');
  assert.equal(new URL(request.url).pathname, '/v1/crew/chats/chat_1/messages');
  assert.equal(request.headers.get('idempotency-key'), 'key-1');
  assert.deepEqual(await request.json(), { text: 'hello' });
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

test('a chat closes and reopens', async () => {
  const id = 'chat_' + '0'.repeat(32);
  const { seen, fetch } = fake((request) => {
    if (request.url.endsWith('/close')) {
      return json(200, {
        object: 'chat.closed', id, already_closed: false, closed_workers: ['chat_w'], failed_workers: [],
      });
    }
    return json(200, { object: 'chat.reopened', id, already_open: false });
  });
  const { client } = createCrew({ baseUrl: 'http://crew.test', fetch });
  const closed = unwrap(await sdk.closeChat({ client, path: { chat_id: id } }));
  assert.deepEqual(closed.closed_workers, ['chat_w']);
  assert.equal(unwrap(await sdk.reopenChat({ client, path: { chat_id: id } })).already_open, false);
  assert.deepEqual(
    seen.map((r) => `${r.method} ${new URL(r.url).pathname}${new URL(r.url).search}`),
    [`POST /v1/crew/chats/${id}/close`, `POST /v1/crew/chats/${id}/reopen`],
  );
});

test('streamChat sends the escaped path and cursor and yields before the end', { timeout: 30_000 }, async () => {
  for (const resume of [false, true]) {
    let source!: ReadableStreamDefaultController<Uint8Array>;
    const encoder = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        source = controller;
        controller.enqueue(encoder.encode(
          'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","sequence_number":1,"delta":"hi"}\n\n',
        ));
      },
    });
    const { seen, fetch } = fake(() => new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } }));
    const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
    const events = crew.streamChat('chat/1', resume ? { responseId: 'resp_1', startingAfter: 0 } : undefined);
    try {
      const first = await events.next();
      assert.equal(first.done, false);
      assert.equal(first.value?.type, 'response.output_text.delta');
      assert.equal(first.value?.delta, 'hi');
      source.enqueue(encoder.encode(
        'event: response.completed\ndata: {"type":"response.completed","sequence_number":2}\n\n',
      ));
      source.close();
      const rest = [];
      for await (const event of events) rest.push(event.type);
      assert.deepEqual(rest, ['response.completed']);
    } finally {
      await events.return(undefined);
    }
    assert.equal(seen.length, 1);
    const request = seen[0]!;
    const url = new URL(request.url);
    assert.equal(request.method, 'GET');
    assert.equal(url.pathname, '/v1/crew/chats/chat%2F1/stream');
    assert.deepEqual(Object.fromEntries(url.searchParams), resume ? { response_id: 'resp_1', starting_after: '0' } : {});
    assert.equal(request.headers.get('accept'), 'text/event-stream');
    assert.equal(request.headers.get('authorization'), 'Bearer tok-1');
    assert.equal(request.headers.get('crew-api-version'), '1.0');
    assert.equal(await request.text(), '');
  }
});

test('streamChat throws a 404 before any event and does not retry', async () => {
  const body = { error: { type: 'invalid_request_error', code: 'turn_not_running', message: 'idle' } };
  const { seen, fetch } = fake(() => json(404, body));
  const crew = createCrew({ baseUrl: 'http://crew.test', fetch });
  await assert.rejects(
    crew.streamChat('chat_1').next(),
    (error: unknown) => error instanceof CrewApiError && error.status === 404 && error.code === 'turn_not_running',
  );
  assert.equal(seen.length, 1);
});

test('streamChat throws StreamClosedError when the stream ends before a terminal event', async () => {
  const text =
    'event: response.created\ndata: {"type":"response.created","sequence_number":0,"response":{"id":"resp_1"}}\n\n' +
    'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","sequence_number":1,"delta":"hi"}\n\n';
  const { seen, fetch } = fake(() => new Response(text, { status: 200, headers: { 'content-type': 'text/event-stream' } }));
  const crew = createCrew({ baseUrl: 'http://crew.test', fetch });
  const types: string[] = [];
  await assert.rejects(
    async () => {
      for await (const event of crew.streamChat('chat_1')) types.push(event.type);
    },
    (error: unknown) =>
      error instanceof StreamClosedError && error.responseId === 'resp_1' && error.sequenceNumber === 1,
  );
  assert.deepEqual(types, ['response.created', 'response.output_text.delta']);
  assert.equal(seen.length, 1);
});

test('streamChat ends without an error after its terminal event', async () => {
  const text =
    'event: response.created\ndata: {"type":"response.created","sequence_number":0,"response":{"id":"resp_1"}}\n\n' +
    'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","sequence_number":1,"delta":"hi"}\n\n' +
    'event: response.completed\ndata: {"type":"response.completed","sequence_number":2,"response":{"id":"resp_1"}}\n\n';
  const { fetch } = fake(() => new Response(text, { status: 200, headers: { 'content-type': 'text/event-stream' } }));
  const crew = createCrew({ baseUrl: 'http://crew.test', fetch });
  const types: string[] = [];
  for await (const event of crew.streamChat('chat_1')) types.push(event.type);
  assert.deepEqual(types, ['response.created', 'response.output_text.delta', 'response.completed']);
});

test('streamChat reads crew.message_ids as a list from response.created', async () => {
  const response = { id: 'resp_1', metadata: { chat: 'chat_1', turn: '3' }, crew: { message_ids: ['msg_a', 'msg_b'] } };
  const text =
    `data: ${JSON.stringify({ type: 'response.created', sequence_number: 0, response })}\n\n` +
    'data: {"type":"response.completed","sequence_number":1,"response":{"id":"resp_1"}}\n\n';
  const { fetch } = fake(() => new Response(text, { status: 200, headers: { 'content-type': 'text/event-stream' } }));
  const events = createCrew({ baseUrl: 'http://crew.test', fetch }).streamChat('chat_1');
  const created = (await events.next()).value;
  assert.equal(created?.type, 'response.created');
  const ids: string[] | undefined = created?.response?.crew?.message_ids;
  assert.deepEqual(ids, ['msg_a', 'msg_b']);
  await events.return(undefined);
});

test('streamChat stops before a read error after its terminal event', async () => {
  for (const terminal of ['response.completed', 'response.failed', 'response.incomplete']) {
    let source!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        source = controller;
        controller.enqueue(new TextEncoder().encode(
          'data: {"type":"response.output_text.delta","sequence_number":1,"delta":"hi"}\n\n' +
          `data: {"type":"${terminal}","sequence_number":2}\n\n`,
        ));
      },
    });
    const { fetch } = fake(() => new Response(body));
    const events = createCrew({ baseUrl: 'http://crew.test', fetch }).streamChat('chat_1');
    assert.equal((await events.next()).value?.type, 'response.output_text.delta');
    assert.equal((await events.next()).value?.type, terminal);
    source.error(new Error('connection reset after terminal event'));
    assert.equal((await events.next()).done, true);
  }
});

test('closing streamChat cancels its response body', async () => {
  let cancelled = false;
  const crew = createCrew({ baseUrl: 'http://crew.test', fetch: async () =>
    new Response(new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode(
          'data: {"type":"response.created","sequence_number":0,"response":{"id":"resp_1"}}\n\n'));
      },
      cancel() { cancelled = true; },
    })) });
  const stream = crew.streamChat('chat_1');
  await stream.next();
  assert.equal(cancelled, false);
  await stream.return(undefined);
  assert.equal(cancelled, true);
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

test('streamEvents names one chat or one conversation, and refuses both without sending', async () => {
  const { seen, fetch } = fake(() => new Response('', { status: 200, headers: { 'content-type': 'text/event-stream' } }));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  for (const options of [{ chat: 'chat 1&x', bot: ['bot_1', 'bot_2'], since: 42 }, { conversation: 'conv_1' }, undefined]) {
    for await (const _ of crew.streamEvents(options)) void _;
  }
  assert.throws(() => crew.streamEvents({ conversation: 'conv_1', chat: 'chat_1' }), TypeError);
  assert.deepEqual(
    seen.map((request) => request.url),
    [
      'http://crew.test/v1/crew/events?chat=chat+1%26x&bot=bot_1&bot=bot_2&since=42',
      'http://crew.test/v1/crew/events?conversation=conv_1',
      'http://crew.test/v1/crew/events',
    ],
  );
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

test("a Bot's servers decode whatever an app registered", async () => {
  const row = { object: 'crew.bot_mcp_server', revision: 'r1', status: { state: 'not_checked' } };
  const data = [
    { ...row, name: 'notes:args', command: '/n', args: [], env: {} },
    { ...row, name: 'notes:text', command: '/n', args: ['80'], env: { PORT: { set: true, stored_in: 'app_registration' } } },
    { ...row, name: 'notes:none' },
    { ...row, name: 'later', url: 'https://a.example.com/', headers: { A: { set: true, stored_in: 'somewhere_new' } } },
  ];
  const { fetch } = fake(() => json(200, { object: 'list', revision: 'r1', data }));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const listed = unwrap(await listOwnerBotMcpServers({ client: crew.client, path: { slug: 'desk' } }));
  assert.deepEqual(
    listed.data.map((server) => server.args),
    [[], ['80'], undefined, undefined],
  );
  // Assigned to a string: a closed union would not compile with the last one.
  const later: string | undefined = listed.data[3]?.headers?.['A']?.stored_in;
  assert.equal(later, 'somewhere_new');
  assert.equal(listed.data[1]?.env?.['PORT']?.stored_in, 'app_registration');
  assert.equal(listed.data[2]?.command, undefined);
});
