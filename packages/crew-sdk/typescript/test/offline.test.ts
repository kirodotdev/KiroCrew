// Checks that need no gateway: the generated code against the spec, and the
// wrapper against a fake fetch.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import * as sdk from '../src/index.js';
import { cancelChatTurn, createChat, createChatMessage, createCrew, createInboundWebhook, CrewApiError, deleteQueuedChatMessage, getConversation, getOwnerBotHealth, listModels, listOwnerBotMcpServers, StreamClosedError, unwrap } from '../src/index.js';
import type { Error as CrewErrorBody, OwnerQuestion } from '../src/index.js';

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
    assert.match(id, /^(list|get|create|update|delete|decide|answer|renew|revoke|cancel|resume|run|search|rotate|close|reopen|continue)[A-Z][A-Za-z]+$/);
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

test('a Bot health with values added later is read', async () => {
  const health = {
    object: 'bot.health', bot: 'scout', status: 'later_status', engine: 'later_engine', queued: 0,
    stall_after_seconds: 600,
    turn: { started_at: 1, last_activity_at: 2, waiting_for: 'later_wait', stalled: false },
  };
  const { fetch } = fake(() => json(200, health));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  assert.deepEqual(unwrap(await getOwnerBotHealth({ client: crew.client, path: { slug: 'scout' } })), health);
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

test('cancelChatTurn names the turn and reads the 200', async () => {
  const sent = { object: 'chat.cancel', chat: 'chat_1', response_id: 'resp_1', status: 'cancelling' };
  const { seen, fetch } = fake(() => json(200, sent));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const stopped = unwrap(
    await cancelChatTurn({
      client: crew.client,
      path: { chat_id: 'chat_1' },
      body: { response_id: 'resp_1' },
    }),
  );
  assert.equal(stopped.status, 'cancelling');
  const request = seen[0]!;
  assert.equal(request.method, 'POST');
  assert.equal(new URL(request.url).pathname, '/v1/crew/chats/chat_1/cancel');
  assert.deepEqual(await request.json(), { response_id: 'resp_1' });
});

test('a message can wait and be taken back', async () => {
  const answers = [
    json(202, { id: 'msg_1', object: 'chat.message', chat: 'chat_1', status: 'queued', response_id: null }),
    json(200, { id: 'msg_1', object: 'chat.queued_message', deleted: true }),
  ];
  const { seen, fetch } = fake(() => answers.shift()!);
  const { client } = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  unwrap(await createChatMessage({ client, path: { chat_id: 'chat_1' }, body: { text: 'hello', when_busy: 'queue' } }));
  const gone = unwrap(await deleteQueuedChatMessage({ client, path: { chat_id: 'chat_1', message_id: 'msg_1' } }));
  assert.equal(gone.deleted, true);
  assert.deepEqual(await seen[0]!.json(), { text: 'hello', when_busy: 'queue' });
  assert.equal(seen[1]!.method, 'DELETE');
  assert.equal(new URL(seen[1]!.url).pathname, '/v1/crew/chats/chat_1/queue/msg_1');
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

test('a refusal whose error is text gives its code and message', async () => {
  const cases = [
    [{ error: 'The door is closed.', code: 'door_closed' }, 'door_closed', undefined, '403 door_closed: The door is closed.'],
    [{ error: 'invalid_grant', code: 'invalid_grant', error_description: 'used' }, 'invalid_grant', 'oauth_error', '403 invalid_grant: used'],
    [{ error: 'invalid_grant' }, 'invalid_grant', 'oauth_error', '403 invalid_grant'],
  ] as const;
  for (const [body, code, type, message] of cases) {
    const { fetch } = fake(() => json(403, body));
    const crew = createCrew({ baseUrl: 'http://crew.test', fetch });
    const read = async () => unwrap(await listModels({ client: crew.client }));
    const stream = async () => {
      for await (const event of crew.streamResponse({ model: 'agent', input: 'hi' })) assert.fail(event.type);
    };
    for (const call of [read, stream]) {
      await assert.rejects(call, (error: unknown) => {
        assert.ok(error instanceof CrewApiError);
        assert.deepEqual([error.status, error.code, error.type, error.message], [403, code, type, message]);
        return true;
      });
    }
  }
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

const QUESTION_ID = `que_${'0'.repeat(32)}`;
// Typed literals: a field the generated type does not declare fails the build.
const question: OwnerQuestion = {
  id: QUESTION_ID, object: 'question', kind: 'choice', state: 'pending', ended_reason: null,
  chat: 'chat_1', created_at: 1, expires_at: 2, ended_at: null,
};
const choice: OwnerQuestion = {
  ...question,
  background: 'What led here', why_you: 'Only you know',
  questions: [{
    id: 'q1', question: 'Which one?', header: 'Pick', multi_select: true,
    recommended: 'A', recommended_reason: 'It is safe',
    options: [{ label: 'A', description: 'the first', consequence: 'It stays' }, { label: 'B', description: 'the second' }],
  }],
};
const form: OwnerQuestion = {
  ...question,
  kind: 'form', message: 'From the server', mcp_server: 'files', tool_name: 'open', tool_call_id: 'call_1',
  fields: [
    {
      name: 'size', kind: 'number', required: true, title: 'Size', description: 'How big',
      default: 1.5, minimum: 0.5, maximum: 9.5,
    },
    { name: 'mail', kind: 'string', required: false, min_length: 3, max_length: 40, format: 'email' },
    {
      name: 'tags', kind: 'multi_enum', required: false, options: [{ value: 'a', label: 'Tag A' }],
      default: ['a'], min_items: 1, max_items: 2,
    },
  ],
};
const link: OwnerQuestion = {
  ...question,
  kind: 'link', message: 'From the server', mcp_server: 'files', tool_name: 'open', tool_call_id: 'call_1',
  url: 'https://example.invalid/sign-in',
};

test('streamEvents sends since only when given', async () => {
  const cases: [Parameters<sdk.Crew['streamEvents']>[0], string][] = [
    [{ since: undefined }, ''],
    [{ since: 42 }, '?since=42'],
    [{ chat: 'chat_1', since: 42 }, '?chat=chat_1&since=42'],
  ];
  const { seen, fetch } = fake(() => new Response('', { status: 200, headers: { 'content-type': 'text/event-stream' } }));
  const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  for (const [options] of cases) {
    for await (const _ of crew.streamEvents(options)) void _;
  }
  assert.deepEqual(
    seen.map((request) => request.url),
    cases.map(([, query]) => `http://crew.test/v1/crew/events${query}`),
  );
});

test('streamEvents yields question events and a type it does not know', async () => {
  // The owner's stream names the chat; a chat's own stream names the turn.
  for (const [options, place] of [[{}, { chat: 'chat_1' }], [{ chat: 'chat_1' }, { turn: 3 }]] as const) {
    const sent = [
      ['question.requested', { ...place, question_id: QUESTION_ID, kind: 'choice' }],
      ['some.future_event', { new: [1] }],
      ['question.resolved', { ...place, question_id: QUESTION_ID, state: 'expired', ended_reason: 'timeout' }],
    ] as const;
    const text = sent
      .map(([type, data], i) =>
        `event: ${type}\ndata: ${JSON.stringify({ seq: i + 1, event_id: `evt_${i + 1}`, type, created_at: 1, data })}\n\n`)
      .join('');
    const { fetch } = fake(() => new Response(text, { status: 200, headers: { 'content-type': 'text/event-stream' } }));
    const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
    const events: unknown[] = [];
    for await (const event of crew.streamEvents(options)) events.push([event.type, event.data]);
    assert.deepEqual(events, sent);
  }
});

test('a refused answer throws a typed error that says how the question ended', async () => {
  const cases: [number, string, { state?: string; ended_reason?: string }][] = [
    [409, 'question_already_resolved', { state: 'expired', ended_reason: 'timeout' }],
    [409, 'some_future_code', {}],
    [422, 'some_future_code', {}],
  ];
  for (const [status, code, ended] of cases) {
    const body = { error: { type: 'conflict_error', code, message: 'no', param: null, request_id: 'req_1', ...ended } };
    const { fetch } = fake(() => json(status, body));
    const crew = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
    const result = await sdk.answerOwnerQuestion({
      client: crew.client, path: { question_id: QUESTION_ID }, body: { action: 'decline' },
    });
    assert.throws(
      () => unwrap(result),
      (error: unknown) => {
        assert.ok(error instanceof CrewApiError);
        assert.deepEqual([error.status, error.code], [status, code]);
        const inner = (error.body as CrewErrorBody).error;
        assert.deepEqual([inner.state, inner.ended_reason], [ended.state, ended.ended_reason]);
        return true;
      },
    );
  }
});

test('the owner question operations send their method, path, query and body', async () => {
  const { seen, fetch } = fake((request) =>
    json(200, new URL(request.url).pathname.endsWith('/questions') ? { object: 'list', data: [choice], has_more: false } : choice));
  const { client } = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const path = { question_id: QUESTION_ID };
  const answers: sdk.OwnerQuestionAnswer[] = [
    { action: 'accept', answers: { q1: 'A, B' } },
    { action: 'accept', content: { size: 2.5, tags: ['a'] } },
    { action: 'cancel' },
  ];
  unwrap(await sdk.listOwnerQuestions({ client }));
  unwrap(await sdk.listOwnerQuestions({ client, query: { state: 'expired', chat: 'chat_1', after: QUESTION_ID, limit: 5 } }));
  unwrap(await sdk.getOwnerQuestion({ client, path }));
  for (const body of answers) unwrap(await sdk.answerOwnerQuestion({ client, path, body }));

  const root = 'http://crew.test/v1/crew/owner/questions';
  const sent = [];
  for (const request of seen) {
    const text = await request.text();
    sent.push([request.method, request.url, text === '' ? undefined : (JSON.parse(text) as unknown)]);
  }
  assert.deepEqual(sent, [
    ['GET', root, undefined],
    ['GET', `${root}?state=expired&chat=chat_1&after=${QUESTION_ID}&limit=5`, undefined],
    ['GET', `${root}/${QUESTION_ID}`, undefined],
    ...answers.map((body) => ['POST', `${root}/${QUESTION_ID}/answer`, body]),
  ]);
});

/** The loop of the README's "Waiting questions". */
async function waitingQuestions(client: ReturnType<typeof createCrew>['client']): Promise<OwnerQuestion[]> {
  let found: OwnerQuestion[] = [];
  let after: string | undefined;
  for (;;) {
    let page;
    try {
      page = unwrap(await sdk.listOwnerQuestions({ client, query: { after, limit: 100 } }));
    } catch (err) {
      if (!after || !(err instanceof CrewApiError) || err.code !== 'invalid_request') throw err;
      // The question in `after` ended: start again.
      found = [];
      after = undefined;
      continue;
    }
    found.push(...page.data);
    if (!page.has_more) return found;
    after = page.data.at(-1)!.id;
  }
}

test('a question that ends between two pages starts the read again', async () => {
  const second: OwnerQuestion = { ...choice, id: `que_${'1'.repeat(32)}` };
  const more = () => json(200, { object: 'list', data: [choice], has_more: true });
  const last = () => json(200, { object: 'list', data: [second], has_more: false });
  const refused = (code: string) => () => json(400, { error: { type: 'invalid_request_error', code, message: 'no' } });
  const reading = (replies: (() => Response)[]) => {
    const { seen, fetch } = fake(() => replies.shift()!());
    return { seen, client: createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch }).client };
  };

  const { seen, client } = reading([more, refused('invalid_request'), last]);
  assert.deepEqual(await waitingQuestions(client), [second]);
  const root = 'http://crew.test/v1/crew/owner/questions';
  assert.deepEqual(
    seen.map((request) => request.url),
    [`${root}?limit=100`, `${root}?after=${QUESTION_ID}&limit=100`, `${root}?limit=100`],
  );

  // Any other refusal, and one of the first page, ends the read.
  for (const replies of [[more, refused('some_future_code')], [refused('invalid_request')]]) {
    await assert.rejects(waitingQuestions(reading(replies).client), CrewApiError);
  }
});

test('every page of the waiting questions is read and one is answered', async () => {
  const second: OwnerQuestion = { ...choice, id: `que_${'1'.repeat(32)}` };
  const { seen, fetch } = fake((request) => {
    if (request.method === 'POST') return json(200, second);
    const last = new URL(request.url).searchParams.has('after');
    return json(200, { object: 'list', data: [last ? second : choice], has_more: !last });
  });
  const { client } = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });

  const found = await waitingQuestions(client);
  assert.deepEqual(found, [choice, second]);
  const body: sdk.OwnerQuestionAnswer = { action: 'accept', answers: { q1: 'A' } };
  unwrap(await sdk.answerOwnerQuestion({ client, path: { question_id: found[1]!.id }, body }));

  // Whole URLs, so a `chat` filter on any request fails here.
  const root = 'http://crew.test/v1/crew/owner/questions';
  assert.deepEqual(
    seen.map((request) => [request.method, request.url]),
    [
      ['GET', `${root}?limit=100`],
      ['GET', `${root}?after=${QUESTION_ID}&limit=100`],
      ['POST', `${root}/${second.id}/answer`],
    ],
  );
  assert.deepEqual(await seen[2]!.json(), body);
});

test('the decision card operations send their method, path, query and body', async () => {
  const { seen, fetch } = fake(() => json(200, {}));
  const { client } = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const path = { card_id: 'c'.repeat(32) };
  const open = { chat: 'chat_1', open_id: 'open_1' };
  const answers: sdk.OwnerDecisionCardAnswer[] = [
    { ...open, action: 'choose', answer_id: 'a', confirm_final: true },
    { ...open, action: 'reply', text: 'Wait a day.', when_busy: 'queue' },
    { ...open, action: 'decline' },
  ];
  unwrap(await sdk.listOwnerDecisionCards({ client, query: { after: path.card_id, limit: 5 } }));
  unwrap(await sdk.getOwnerDecisionCard({ client, path }));
  for (const body of answers) unwrap(await sdk.answerOwnerDecisionCard({ client, path, body }));

  const root = 'http://crew.test/v1/crew/owner/decision-cards';
  assert.deepEqual(
    seen.map((request) => [request.method, request.url]),
    [
      ['GET', `${root}?after=${path.card_id}&limit=5`],
      ['GET', `${root}/${path.card_id}`],
      ...answers.map(() => ['POST', `${root}/${path.card_id}/answer`]),
    ],
  );
  for (const [at, body] of answers.entries()) assert.deepEqual(await seen[at + 2]!.json(), body);
});

test('the picture of a decision card is read as bytes', async () => {
  const { fetch } = fake(() => new Response(new Uint8Array([1, 2, 3]), { headers: { 'content-type': 'image/webp' } }));
  const { client } = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
  const path = { card_id: 'c'.repeat(32), name: 'a.webp' };
  const picture = unwrap(await sdk.getOwnerDecisionCardPicture({ client, path }));
  assert.deepEqual([...new Uint8Array(await picture.arrayBuffer())], [1, 2, 3]);
});

test('an owner question keeps every field of its kind, and an unknown kind and state', async () => {
  const unknown = {
    ...question, kind: 'some_future_kind', state: 'some_future_state', ended_reason: 'some_future_reason', ended_at: 2,
  };
  for (const body of [choice, form, link, unknown]) {
    const { fetch } = fake(() => json(200, body));
    const { client } = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
    const read = unwrap(await sdk.getOwnerQuestion({ client, path: { question_id: QUESTION_ID } }));
    assert.deepEqual(read, body);
  }
});

test('the capabilities say whether questions can be answered', async () => {
  for (const offered of [true, false, undefined]) {
    const { fetch } = fake(() => json(200, { api_version: { current: '1.0' }, features: { mid_turn_question: offered } }));
    const { client } = createCrew({ baseUrl: 'http://crew.test', token: 'tok-1', fetch });
    assert.equal(unwrap(await sdk.getCapabilities({ client })).features.mid_turn_question, offered);
  }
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
