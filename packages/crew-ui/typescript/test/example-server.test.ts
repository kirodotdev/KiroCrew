// @vitest-environment node
// The example app's server (example/server.mjs) against a fake gateway on loopback.
import http from 'node:http';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readlinkSync, realpathSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import { startServer } from '../example/server.mjs';

const TOKEN = 'at_secret_example_token';

type Seen = { method: string; url: string; headers: http.IncomingHttpHeaders; body?: string };

/** A gateway with local authorization and a few /v1 routes. */
function fakeGateway() {
  const seen: Seen[] = [];
  let approved = false;
  let release: () => void = () => undefined;
  let heldGrant: () => void = () => undefined;
  let refreshes = 0;
  const knobs = { life: undefined as number | undefined, refuseRefresh: false, refreshFailure: undefined as 'disconnect' | '503' | undefined, cutStream: false, holdHeaders: false, revoked: false, requestLife: 600, requestN: 0, nextAccess: undefined as string | undefined, holdGrant: false, holdOauth: undefined as 'headers' | 'body' | undefined, exchangeFailure: false };
  let holding: (req: http.IncomingMessage) => void = () => undefined;
  let heldReq: Promise<http.IncomingMessage> = new Promise((ok) => { holding = ok; });
  const server = http.createServer(async (req, res) => {
    const entry: Seen = { method: req.method ?? '', url: req.url ?? '', headers: req.headers };
    seen.push(entry);
    let text = '';
    for await (const chunk of req) text += chunk;
    entry.body = text;
    const url = new URL(req.url ?? '/', 'http://gateway');
    if (url.pathname.startsWith('/oauth/') && knobs.holdOauth) {
      if (knobs.holdOauth === 'body') res.writeHead(200, { 'content-type': 'application/json' }).write('{');
      return;
    }
    if (url.pathname === '/oauth/authorize') {
      if (!url.searchParams.get('request_id') || !approved) {
        res.writeHead(202, { 'content-type': 'application/json' });
        return res.end(JSON.stringify({
          request_id: `greq_${knobs.requestN ? ++knobs.requestN : 1}`, status: 'pending', user_code: 'ABCD-EFGH', expires_at: Date.now() / 1000 + knobs.requestLife, interval: 2,
        }));
      }
      const back = new URL(url.searchParams.get('redirect_uri') ?? '');
      back.searchParams.set('code', 'lc_code');
      back.searchParams.set('state', url.searchParams.get('state') ?? '');
      return res.writeHead(302, { location: back.toString() }).end();
    }
    if (url.pathname === '/oauth/token') {
      const form = new URLSearchParams(text);
      if (form.get('grant_type') === 'authorization_code' && knobs.exchangeFailure) return res.writeHead(503).end();
      let access = knobs.nextAccess ?? TOKEN;
      if (form.get('grant_type') === 'refresh_token') {
        // Slow enough that two calls arriving together both wait on one refresh.
        await new Promise((ok) => setTimeout(ok, 50));
        if (knobs.refreshFailure === 'disconnect') return req.socket.destroy();
        if (knobs.refreshFailure === '503') return res.writeHead(503).end();
        if (knobs.refuseRefresh) {
          res.writeHead(400, { 'content-type': 'application/json' });
          return res.end(JSON.stringify({ error: 'invalid_grant' }));
        }
        refreshes += 1;
        access = `at_refreshed_${refreshes}`;
      }
      res.writeHead(200, { 'content-type': 'application/json' });
      return res.end(JSON.stringify({
        access_token: access, refresh_token: 'rt_secret', grant_id: 'grant_1', scope: 'bots:read',
        ...(knobs.life === undefined ? {} : { expires_in: knobs.life }),
      }));
    }
    if (url.pathname === '/v1/crew/grant') {
      if (knobs.holdGrant && req.headers.authorization === `Bearer ${TOKEN}`) {
        // An answer for the old grant that arrives late: a revoke, after a new connect.
        knobs.holdGrant = false;
        heldGrant = () => {
          res.writeHead(401, { 'content-type': 'application/json' });
          res.end(JSON.stringify({ error: { type: 'authentication_error', code: 'token_revoked', message: 'revoked' } }));
        };
        return;
      }
      if (knobs.revoked) {
        res.writeHead(401, { 'content-type': 'application/json' });
        return res.end(JSON.stringify({ error: { type: 'authentication_error', code: 'token_revoked', message: 'revoked' } }));
      }
      res.writeHead(200, { 'content-type': 'application/json', 'set-cookie': 'gw=1' });
      return res.end(JSON.stringify({ id: 'grant_1', status: 'active' }));
    }
    if (url.pathname === '/v1/responses') {
      // A gateway that has not answered yet: no headers, no event.
      if (knobs.holdHeaders) return void holding(req);
      res.writeHead(200, { 'content-type': 'text/event-stream' });
      res.write('event: response.created\ndata: {"type":"response.created"}\n\n');
      // A gateway restart: the connection ends with the answer half sent.
      if (knobs.cutStream) return void setTimeout(() => res.socket?.destroy(), 20);
      release = () => res.end('event: response.completed\ndata: {}\n\n');
      return;
    }
    res.writeHead(404).end();
  });
  return {
    seen,
    knobs,
    refreshCalls: () => seen.filter((s) => s.url === '/oauth/token' && new URLSearchParams(s.body).get('grant_type') === 'refresh_token'),
    approve: () => { approved = true; },
    // Each test starts with a request the owner has not answered.
    reset: () => {
      approved = false;
      seen.length = 0;
      refreshes = 0;
      Object.assign(knobs, { life: undefined, refuseRefresh: false, refreshFailure: undefined, cutStream: false, holdHeaders: false, revoked: false, requestLife: 600, requestN: 0, nextAccess: undefined, holdGrant: false, holdOauth: undefined, exchangeFailure: false });
      heldReq = new Promise((ok) => { holding = ok; });
    },
    release: () => release(),
    releaseGrant: () => heldGrant(),
    held: () => heldReq,
    listen: (port = 0, hostname = '127.0.0.1') => new Promise<string>((ok, fail) => {
      server.once('error', fail);
      server.listen(port, hostname, () => {
        server.off('error', fail);
        const a = server.address();
        ok(`http://${hostname === '::1' ? '[::1]' : hostname}:${typeof a === 'object' && a ? a.port : 0}`);
      });
    }),
    close: () => new Promise<void>((ok) => { server.closeAllConnections(); server.close(() => ok()); }),
  };
}

type Answer = { status: number; headers: http.IncomingHttpHeaders; body: string };

let base = '';
let host = '';
// The key from the printed address's #key=; call() sends it as the page does.
let key = '';

/** One request to the example server; node:http lets a test set Host, Origin and Sec-Fetch-Site. */
function call(method: string, path: string, opts: { headers?: Record<string, string>; body?: unknown; signal?: AbortSignal } = {}): Promise<Answer> {
  return new Promise((ok, fail) => {
    const body = opts.body === undefined ? undefined : JSON.stringify(opts.body);
    const headers = { host, ...(key ? { 'x-kcui-key': key } : {}), ...(body ? { 'content-type': 'application/json' } : {}), ...opts.headers };
    const req = http.request(base + path, { method, headers, signal: opts.signal }, (res) => {
      let text = '';
      res.on('data', (c) => { text += c; });
      res.on('end', () => ok({ status: res.statusCode ?? 0, headers: res.headers, body: text }));
    });
    req.on('error', fail);
    req.end(body);
  });
}

const gateway = fakeGateway();
let crewUrl = '';
let dir = '';
let example: { url: string; pageUrl: string; close: () => Promise<void> };

/** Starts the example server and opens its printed address, as a person would. */
async function start(extra: { bot?: string; crewUrl?: string; oauthTimeoutMs?: number } = {}) {
  example = await startServer({ crewUrl, port: 0, clientId: 'test-app', dist: join(dir, 'dist'), ...extra });
  base = example.url;
  host = new URL(base).host;
  key = new URLSearchParams(new URL(example.pageUrl).hash.slice(1)).get('key') ?? '';
}

beforeAll(async () => {
  crewUrl = await gateway.listen();
  dir = mkdtempSync(join(tmpdir(), 'kcui-example-'));
  mkdirSync(join(dir, 'dist'));
  writeFileSync(join(dir, 'dist', 'index.html'), '<p>page</p>');
  writeFileSync(join(dir, 'secret.txt'), 'outside dist');
});
afterAll(async () => {
  await gateway.close();
  rmSync(dir, { recursive: true, force: true });
});
beforeEach(async () => {
  await start();
  gateway.reset();
});
afterEach(() => example.close());

async function connect() {
  const start = await call('POST', '/connect/start');
  gateway.approve();
  return call('POST', '/connect/poll', { body: { request_id: JSON.parse(start.body).request_id } });
}

describe('connect', () => {
  it('start answers the code and seconds left, never expires_at', async () => {
    const res = await call('POST', '/connect/start');
    expect(res.status).toBe(200);
    const body = JSON.parse(res.body);
    expect(body).toMatchObject({ request_id: 'greq_1', user_code: 'ABCD-EFGH', interval: 2 });
    expect(body.expires_in).toBeGreaterThan(590);
    expect(body.expires_in).toBeLessThanOrEqual(600);
    expect(body).not.toHaveProperty('expires_at');
    const asked = new URL(gateway.seen[0]!.url, 'http://gateway').searchParams;
    expect(asked.get('code_challenge_method')).toBe('S256');
    expect(asked.get('redirect_uri')).toBe(`${base}/callback`);
  });

  it('poll goes pending, then connected after the owner approves', async () => {
    const start = JSON.parse((await call('POST', '/connect/start')).body);
    const first = await call('POST', '/connect/poll', { body: { request_id: start.request_id } });
    expect(JSON.parse(first.body)).toEqual({ answer: 'pending' });
    gateway.approve();
    const second = await call('POST', '/connect/poll', { body: { request_id: start.request_id } });
    expect(JSON.parse(second.body)).toEqual({ answer: 'connected' });
    expect(second.body).not.toContain(TOKEN);
    const token = gateway.seen.find((s) => s.url === '/oauth/token');
    expect(token?.method).toBe('POST');
  });

  it('bounds OAuth headers and body reads, and drops an uncertain refresh', async () => {
    await example.close();
    await start({ oauthTimeoutMs: 100 });
    const timedCall = (method: string, path: string, body?: unknown) =>
      call(method, path, { body, signal: AbortSignal.timeout(1500) });
    for (const hold of ['headers', 'body'] as const) {
      gateway.knobs.holdOauth = hold;
      expect((await timedCall('POST', '/connect/start')).status).toBe(504);
    }
    gateway.knobs.holdOauth = undefined;
    const pending = JSON.parse((await call('POST', '/connect/start')).body);
    gateway.knobs.holdOauth = 'body';
    expect((await timedCall('POST', '/connect/poll', { request_id: pending.request_id })).status).toBe(504);
    gateway.knobs.holdOauth = undefined;
    expect(JSON.parse((await call('POST', '/connect/poll', { body: { request_id: pending.request_id } })).body).answer).toBe('pending');
    gateway.knobs.life = 1;
    await connect();
    gateway.knobs.holdOauth = 'body';
    expect((await timedCall('GET', '/crew/v1/crew/grant')).status).toBe(401);
    expect((await timedCall('GET', '/crew/v1/crew/grant')).status).toBe(401);
    expect(gateway.refreshCalls()).toHaveLength(1);
  });

  it('keeps a failed code exchange expired on later polls without replaying it', async () => {
    const pending = JSON.parse((await call('POST', '/connect/start')).body);
    gateway.approve();
    gateway.knobs.exchangeFailure = true;
    for (let n = 0; n < 2; n++) {
      const res = await call('POST', '/connect/poll', { body: { request_id: pending.request_id } });
      expect(res.status).toBe(200);
      expect(JSON.parse(res.body)).toEqual({ answer: 'expired' });
    }
    expect(gateway.seen.filter((s) => s.url === '/oauth/token')).toHaveLength(1);
    expect(gateway.seen.filter((s) => s.url.startsWith('/oauth/authorize'))).toHaveLength(2);
  });

  it('an unknown request id is 404', async () => {
    expect((await call('POST', '/connect/poll', { body: { request_id: 'greq_nope' } })).status).toBe(404);
  });
});

describe('the /crew proxy', () => {
  it('is 401 invalid_token before connecting', async () => {
    const res = await call('GET', '/crew/v1/crew/grant');
    expect(res.status).toBe(401);
    expect(JSON.parse(res.body).error).toMatchObject({ type: 'authentication_error', code: 'invalid_token' });
    expect(gateway.seen.some((s) => s.url.startsWith('/v1/'))).toBe(false);
  });

  it('adds the token upstream and never shows it to the browser', async () => {
    await connect();
    const res = await call('GET', '/crew/v1/crew/grant?x=1', { headers: { cookie: 'session=browser', authorization: 'Bearer page' } });
    expect(res.status).toBe(200);
    const up = gateway.seen.find((s) => s.url === '/v1/crew/grant?x=1');
    expect(up?.headers.authorization).toBe(`Bearer ${TOKEN}`);
    expect(up?.headers.cookie).toBeUndefined();
    expect(up?.headers['x-kcui-key']).toBeUndefined();
    expect(res.body + JSON.stringify(res.headers)).not.toContain(TOKEN);
    expect(res.headers['set-cookie']).toBeUndefined();
  });

  it('streams events before the upstream closes', async () => {
    await connect();
    const first = await new Promise<{ type: string; chunk: string; res: http.IncomingMessage }>((ok, fail) => {
      const req = http.request(`${base}/crew/v1/responses`, { method: 'POST', headers: { host, 'x-kcui-key': key, 'content-type': 'application/json' } }, (res) => {
        res.once('data', (c) => ok({ type: String(res.headers['content-type']), chunk: String(c), res }));
      });
      req.on('error', fail);
      req.end('{"model":"bot","input":"hi","stream":true}');
    });
    expect(first.type).toBe('text/event-stream');
    expect(first.chunk).toContain('response.created');
    let rest = '';
    first.res.on('data', (c) => { rest += c; });
    const ended = new Promise((ok) => first.res.on('end', ok));
    gateway.release();
    await ended;
    expect(rest).toContain('response.completed');
  });

  it('pins proxy destinations to the configured IPv4 or IPv6 gateway', async () => {
    for (const hostname of ['127.0.0.1', '::1']) {
      const local = fakeGateway();
      let address: string;
      try {
        address = await local.listen(0, hostname);
      } catch (error) {
        if (hostname === '::1' && ['EAFNOSUPPORT', 'EADDRNOTAVAIL'].includes((error as NodeJS.ErrnoException).code ?? '')) {
          console.warn('IPv6 loopback unavailable; IPv6 forwarding check skipped');
          continue;
        }
        throw error;
      }
      const request = vi.spyOn(http, 'request');
      try {
        await example.close();
        await start({ crewUrl: address });
        const pending = JSON.parse((await call('POST', '/connect/start')).body);
        local.approve();
        expect(JSON.parse((await call('POST', '/connect/poll', { body: { request_id: pending.request_id } })).body).answer).toBe('connected');
        expect((await call('GET', '/crew/v1/crew/grant')).status).toBe(200);
        const fixedDestination = request.mock.calls.some(([options]) =>
          typeof options === 'object' && !(options instanceof URL) && options.protocol === 'http:' &&
          options.hostname === hostname && options.port === new URL(address).port && 'path' in options && options.path === '/v1/crew/grant');
        expect(fixedDestination).toBe(true);
        local.seen.length = 0;
        for (const path of ['/crew//evil.example/v1/x', '/crew/%2f%2fevil.example/v1/x']) {
          expect((await call('GET', path)).status).toBe(404);
        }
        for (const path of ['/crew/v1/%5cevil.example/v1/x', '/crew/v1/http:%2f%2fevil.example/v1/x']) {
          expect((await call('GET', path)).status).toBe(400);
        }
        expect(local.seen).toEqual([]);
      } finally {
        request.mockRestore();
        await local.close();
      }
    }
  });

  it('forwards nothing outside /crew/v1/', async () => {
    await connect();
    gateway.seen.length = 0;
    for (const path of ['/crew/oauth/token', '/crew/v1/../oauth/token', '/crew/v1/%2e%2e/oauth/token', '/crew/v2/x']) {
      const res = await call('GET', path);
      expect(res.status, path).toBe(404);
    }
    expect(gateway.seen).toEqual([]);
  });
});

describe('browser guards', () => {
  it('refuses a Host other than its own loopback address', async () => {
    expect((await call('GET', '/', { headers: { host: 'evil.example:80' } })).status).toBe(421);
    expect((await call('POST', '/connect/start', { headers: { host: `attacker.test:${new URL(base).port}` } })).status).toBe(421);
    expect((await call('GET', '/', { headers: { host: `localhost:${new URL(base).port}` } })).status).toBe(200);
  });

  it('refuses a cross-site Origin or Sec-Fetch-Site on /crew/ and /connect/', async () => {
    await connect();
    expect((await call('GET', '/crew/v1/crew/grant', { headers: { origin: 'http://evil.example' } })).status).toBe(403);
    expect((await call('GET', '/crew/v1/crew/grant', { headers: { 'sec-fetch-site': 'cross-site' } })).status).toBe(403);
    expect((await call('POST', '/connect/start', { headers: { 'sec-fetch-site': 'same-site' } })).status).toBe(403);
    expect((await call('GET', '/crew/v1/crew/grant', { headers: { origin: base, 'sec-fetch-site': 'same-origin' } })).status).toBe(200);
  });

  it('refuses a body over 1 MiB, with or without Content-Length', async () => {
    const res = await call('POST', '/connect/poll', { body: { request_id: 'x'.repeat(1024 * 1024 + 1) } });
    expect(res.status).toBe(413);
    // Chunked: the size is known only while reading.
    const chunked = await new Promise<number>((ok, fail) => {
      const req = http.request(`${base}/connect/poll`, { method: 'POST', headers: { host, 'x-kcui-key': key, 'transfer-encoding': 'chunked' } }, (r) => {
        r.resume();
        ok(r.statusCode ?? 0);
      });
      req.on('error', fail);
      req.write('x'.repeat(1024 * 1024));
      req.end('x');
    });
    expect(chunked).toBe(413);
  });

  it.skipIf(!existsSync('/proc/self/fd'))('closes the file after an aborted static download', async () => {
    const file = join(dir, 'dist', 'large.bin');
    writeFileSync(file, Buffer.alloc(8 * 1024 * 1024));
    const real = realpathSync(file);
    // Count only this file: unrelated sockets and other test files can close at any time.
    const openFiles = () => readdirSync('/proc/self/fd').filter((fd) => {
      try { return readlinkSync(`/proc/self/fd/${fd}`) === real; }
      catch (error) {
        if ((error as NodeJS.ErrnoException).code === 'ENOENT') return false;
        throw error;
      }
    }).length;
    try {
      expect(openFiles()).toBe(0);
      for (let n = 0; n < 3; n++) {
        const first = await new Promise<{ status: number; bytes: number }>((ok, fail) => {
          const req = http.request(`${base}/large.bin`, { headers: { host, 'x-kcui-key': key }, signal: AbortSignal.timeout(1500) }, (res) => {
            res.on('error', fail);
            res.once('data', (chunk: Buffer) => {
              req.destroy();
              ok({ status: res.statusCode ?? 0, bytes: chunk.length });
            });
          });
          req.on('error', fail);
          req.end();
        });
        expect(first.status).toBe(200);
        expect(first.bytes).toBeGreaterThan(0);
        expect(first.bytes).toBeLessThan(8 * 1024 * 1024);
      }
      await vi.waitFor(() => expect(openFiles()).toBe(0), { timeout: 1000 });
    } finally {
      rmSync(file);
    }
  });

  it('serves the page but nothing outside dist', async () => {
    expect((await call('GET', '/')).body).toBe('<p>page</p>');
    for (const path of ['/../secret.txt', '/%2e%2e/secret.txt', '/..%2fsecret.txt', '/%2e%2e%2fsecret.txt']) {
      const res = await call('GET', path);
      expect(res.status, path).not.toBe(200);
      expect(res.body, path).not.toContain('outside dist');
    }
  });
});

describe('example server, the Bots it asks for', () => {
  it('names every Bot from its bot option in the authorization request', async () => {
    await example.close();
    await start({ bot: 'coder, reviewer' });
    gateway.seen.length = 0;
    expect((await call('POST', '/connect/start')).status).toBe(200);
    const ask = gateway.seen.find((s) => s.url.startsWith('/oauth/authorize'));
    expect(new URL(ask!.url, 'http://gateway').searchParams.getAll('bots')).toEqual(['coder', 'reviewer']);
  });
});

describe('the printed address and its key', () => {
  it('prints the key after #, so no request carries it in the address', () => {
    expect(example.pageUrl).toMatch(/^http:\/\/127\.0\.0\.1:\d+\/#key=[\w-]{43}$/);
  });

  it('answers an API call without the key with 401 and forwards nothing', async () => {
    await connect();
    gateway.seen.length = 0;
    const res = await call('GET', '/crew/v1/crew/grant', { headers: { 'x-kcui-key': '' } });
    expect(res.status).toBe(401);
    expect(JSON.parse(res.body).error).toMatchObject({ type: 'authentication_error', code: 'no_session' });
    const saved = key;
    key = '';
    try {
      expect((await call('POST', '/connect/start')).status).toBe(401);
    } finally {
      key = saved;
    }
    expect(gateway.seen).toEqual([]);
  });

  it('answers a wrong key with 401', async () => {
    await connect();
    gateway.seen.length = 0;
    expect((await call('GET', '/crew/v1/crew/grant', { headers: { 'x-kcui-key': 'guess' } })).status).toBe(401);
    expect((await call('POST', '/connect/start', { headers: { 'x-kcui-key': key.slice(1) + 'x' } })).status).toBe(401);
    expect(gateway.seen).toEqual([]);
  });

  it('lets a call with the right key through', async () => {
    await connect();
    expect((await call('GET', '/crew/v1/crew/grant')).status).toBe(200);
  });

  it('serves the page without a key', async () => {
    const res = await call('GET', '/', { headers: { 'x-kcui-key': '' } });
    expect(res.status).toBe(200);
    expect(res.body).toBe('<p>page</p>');
  });

  it('answers a CORS preflight without any access-control-allow-* header', async () => {
    const res = await call('OPTIONS', '/crew/v1/crew/grant', {
      headers: { 'x-kcui-key': '', 'access-control-request-method': 'GET', 'access-control-request-headers': 'x-kcui-key' },
    });
    expect(res.status).toBeGreaterThanOrEqual(400);
    expect(Object.keys(res.headers).filter((h) => h.startsWith('access-control-allow-'))).toEqual([]);
  });
});

describe('token refresh', () => {
  const sent = (path: string) => gateway.seen.filter((s) => s.url === path).map((s) => s.headers.authorization);

  it('refreshes an expired token before forwarding and sends the new one', async () => {
    gateway.knobs.life = 1;
    await connect();
    const res = await call('GET', '/crew/v1/crew/grant');
    expect(res.status).toBe(200);
    expect(gateway.refreshCalls()).toHaveLength(1);
    expect(Object.fromEntries(new URLSearchParams(gateway.refreshCalls()[0]!.body))).toEqual(
      { grant_type: 'refresh_token', refresh_token: 'rt_secret', client_id: 'test-app' },
    );
    expect(sent('/v1/crew/grant')).toEqual(['Bearer at_refreshed_1']);
  });

  it('shares one refresh between concurrent calls', async () => {
    gateway.knobs.life = 1;
    await connect();
    gateway.knobs.life = 300;
    const both = await Promise.all([call('GET', '/crew/v1/crew/grant'), call('GET', '/crew/v1/crew/grant')]);
    expect(both.map((r) => r.status)).toEqual([200, 200]);
    expect(gateway.refreshCalls()).toHaveLength(1);
    expect(sent('/v1/crew/grant')).toEqual(['Bearer at_refreshed_1', 'Bearer at_refreshed_1']);
  });

  it.each(['disconnect', '503'] as const)('never replays a refresh token after an uncertain refresh (%s)', async (failure) => {
    gateway.knobs.life = 1;
    gateway.knobs.refreshFailure = failure;
    await connect();
    const first = await call('GET', '/crew/v1/crew/grant');
    const next = await call('GET', '/crew/v1/crew/grant');
    expect(gateway.refreshCalls()).toHaveLength(1);
    for (const res of [first, next]) {
      expect(res.status).toBe(401);
      expect(JSON.parse(res.body).error).toMatchObject({ code: 'invalid_token' });
    }
    expect(sent('/v1/crew/grant')).toEqual([]);
  });

  it('keeps an unused refresh token when the gateway connection is refused', async () => {
    gateway.knobs.life = 15;
    await connect();
    await gateway.close();
    let refused: Answer;
    try {
      refused = await call('GET', '/crew/v1/crew/grant');
    } finally {
      await gateway.listen(Number(new URL(crewUrl).port));
    }
    expect(refused.status).toBe(502);
    expect(JSON.parse(refused.body).error).toMatchObject({ type: 'api_error', code: 'unreachable' });
    expect(gateway.refreshCalls()).toHaveLength(0);
    gateway.knobs.life = 300;
    expect((await call('GET', '/crew/v1/crew/grant')).status).toBe(200);
    expect(gateway.refreshCalls()).toHaveLength(1);
    expect(new URLSearchParams(gateway.refreshCalls()[0]!.body).get('refresh_token')).toBe('rt_secret');
    expect(sent('/v1/crew/grant')).toEqual(['Bearer at_refreshed_1']);
  });

  it('passes token_revoked through after an early refresh refusal without retrying refresh', async () => {
    gateway.knobs.life = 15;
    gateway.knobs.refuseRefresh = true;
    gateway.knobs.revoked = true;
    await connect();
    for (let n = 0; n < 2; n++) {
      const res = await call('GET', '/crew/v1/crew/grant');
      expect(res.status).toBe(401);
      expect(JSON.parse(res.body).error.code).toBe('token_revoked');
    }
    expect(gateway.refreshCalls()).toHaveLength(1);
    expect(sent('/v1/crew/grant')).toEqual([`Bearer ${TOKEN}`]);

    // A still-valid access token can also succeed, without retrying the refused refresh.
    gateway.knobs.revoked = false;
    await connect();
    for (let n = 0; n < 2; n++) expect((await call('GET', '/crew/v1/crew/grant')).status).toBe(200);
    expect(gateway.refreshCalls()).toHaveLength(2);
    const calls = gateway.seen.length;
    const clock = vi.spyOn(Date, 'now').mockReturnValue(Date.now() + 16000);
    try {
      const expired = await call('GET', '/crew/v1/crew/grant');
      expect(expired.status).toBe(401);
      expect(JSON.parse(expired.body).error.code).toBe('invalid_token');
      expect(gateway.seen).toHaveLength(calls);
    } finally {
      clock.mockRestore();
    }
  });

  it('answers 401 invalid_token after a refused refresh past the real expiry', async () => {
    gateway.knobs.life = 0;
    gateway.knobs.refuseRefresh = true;
    await connect();
    const res = await call('GET', '/crew/v1/crew/grant');
    expect(res.status).toBe(401);
    expect(JSON.parse(res.body).error).toMatchObject({ code: 'invalid_token' });
    expect(sent('/v1/crew/grant')).toEqual([]);
  });
});

describe('a gateway that goes away mid-answer', () => {
  it('ends the browser answer too', async () => {
    gateway.knobs.cutStream = true;
    await connect();
    const ended = await new Promise<string>((ok) => {
      const timer = setTimeout(() => ok('still open'), 1000);
      const done = (how: string) => () => { clearTimeout(timer); ok(how); };
      const req = http.request(`${base}/crew/v1/responses`, { method: 'POST', headers: { host, 'x-kcui-key': key, 'content-type': 'application/json' } }, (res) => {
        res.resume();
        res.on('error', done('error')).on('close', done('close')).on('end', done('end'));
      });
      req.on('error', done('error'));
      req.end('{"model":"bot","input":"hi","stream":true}');
    });
    expect(ended).not.toBe('still open');
  });
});

describe('a browser that leaves before the first event', () => {
  it('ends the gateway call that has not answered yet', async () => {
    await connect();
    gateway.knobs.holdHeaders = true;
    const req = http.request(`${base}/crew/v1/responses`, { method: 'POST', headers: { host, 'x-kcui-key': key, 'content-type': 'application/json' } });
    req.on('error', () => undefined);
    req.end('{"model":"bot","input":"hi","stream":true}');
    const held = await gateway.held();
    const closed = new Promise<string>((ok) => {
      const timer = setTimeout(() => ok('still open'), 1000);
      held.socket.once('close', () => { clearTimeout(timer); ok('closed'); });
    });
    req.destroy();
    expect(await closed).toBe('closed');
  });
});

describe('a page file that cannot be opened', () => {
  it.skipIf(process.platform === 'win32' || process.getuid?.() === 0)('answers 404 and keeps serving', async () => {
    const locked = join(dir, 'dist', 'locked.js');
    writeFileSync(locked, 'x');
    chmodSync(locked, 0o000);
    try {
      expect((await call('GET', '/locked.js')).status).toBe(404);
      expect((await call('GET', '/')).status).toBe(200);
    } finally {
      chmodSync(locked, 0o600);
      rmSync(locked);
    }
  });
});

describe('example server, when the grant ends or a request is left', () => {
  it('passes a revoke through as token_revoked, forgets the token, and does not refresh', async () => {
    expect(JSON.parse((await connect()).body).answer).toBe('connected');
    gateway.knobs.revoked = true;
    const first = await call('GET', '/crew/v1/crew/grant');
    expect(first.status).toBe(401);
    expect(JSON.parse(first.body).error.code).toBe('token_revoked');
    expect(gateway.seen.some((s) => s.url === '/oauth/token' && (s.body ?? '').includes('refresh_token'))).toBe(false);
    // The grant is over: later calls keep saying why, reach nothing upstream, until a new connect.
    gateway.seen.length = 0;
    const next = await call('GET', '/crew/v1/crew/grant');
    expect(JSON.parse(next.body).error.code).toBe('token_revoked');
    expect(gateway.seen).toHaveLength(0);
    gateway.knobs.revoked = false;
    gateway.reset();
    expect(JSON.parse((await connect()).body).answer).toBe('connected');
    expect((await call('GET', '/crew/v1/crew/grant')).status).toBe(200);
  });

  it('drops a connect request whose expiry passed when the next one starts', async () => {
    gateway.knobs.requestN = 1;
    gateway.knobs.requestLife = 0;
    const old = JSON.parse((await call('POST', '/connect/start')).body).request_id;
    await new Promise((ok) => setTimeout(ok, 10));
    gateway.knobs.requestLife = 600;
    expect((await call('POST', '/connect/start')).status).toBe(200);
    expect((await call('POST', '/connect/poll', { body: { request_id: old } })).status).toBe(404);
  });
});

describe('example server, the gateway address', () => {
  it.each(['http://192.168.1.20:5476', 'http://gateway.example:5476', 'https://127.0.0.1:5476'])(
    'refuses to start against %s, which is not plain http on this machine',
    async (address) => {
      await expect(startServer({ crewUrl: address, port: 0 })).rejects.toThrow(/this machine/);
    },
  );
  it.each(['http://127.0.0.1:5476', 'http://localhost:5476', 'http://[::1]:5476'])('starts against %s', async (address) => {
    const s = await startServer({ crewUrl: address, port: 0 });
    await s.close();
  });
});

describe('example server, a late refusal and a linked file', () => {
  it('keeps a newer grant when an old call is refused after a new connect', async () => {
    expect(JSON.parse((await connect()).body).answer).toBe('connected');
    gateway.knobs.holdGrant = true;
    const late = call('GET', '/crew/v1/crew/grant');
    await vi.waitFor(() => expect(gateway.seen.some((s) => s.url === '/v1/crew/grant')).toBe(true));
    gateway.knobs.nextAccess = 'at_new_grant';
    expect(JSON.parse((await connect()).body).answer).toBe('connected');
    gateway.releaseGrant();
    expect(JSON.parse((await late).body).error.code).toBe('token_revoked');
    const next = await call('GET', '/crew/v1/crew/grant');
    expect(next.status).toBe(200);
    expect(gateway.seen.at(-1)?.headers.authorization).toBe('Bearer at_new_grant');
  });

  it.skipIf(process.platform === 'win32')('refuses a link inside dist that points outside it', async () => {
    symlinkSync(join(dir, 'secret.txt'), join(dir, 'dist', 'leak.txt'));
    try {
      const got = await call('GET', '/leak.txt');
      expect(got.status).toBe(403);
      expect(got.body).not.toContain('outside dist');
    } finally {
      rmSync(join(dir, 'dist', 'leak.txt'), { force: true });
    }
  });
});
