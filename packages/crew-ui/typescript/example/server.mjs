// @ts-check
/**
 * The example app's own server: an example of the pattern the README describes, for one
 * person on one machine, not a production server.
 *
 * The page talks only to this server. The server asks the Kiro Crew for access through
 * local authorization, keeps the token in memory, and forwards the page's `/crew/v1/...`
 * calls to the gateway with that token. The browser never sees the token.
 *
 * Other programs on the machine reach 127.0.0.1 too, so the server prints its address
 * with a secret key after `#`. The page keeps the key in its tab and sends it in the
 * `x-kcui-key` header with every `/connect/` and `/crew/` call; a call without it is refused.
 *
 *   CREW_URL=http://127.0.0.1:5476 CREW_BOT='my-bot' node example/server.mjs
 */
import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import { createReadStream, realpathSync } from 'node:fs';
import { realpath, stat } from 'node:fs/promises';
import http from 'node:http';
import { extname, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const SCOPES = 'bots:read bots:chat responses:write conversations:read';
const BODY_MAX = 1024 * 1024;
// The request headers the Crew API needs. Cookies and the browser's own authorization stay here.
const FORWARD = ['content-type', 'accept', 'idempotency-key', 'last-event-id'];
const DROP_ANSWER = new Set(['set-cookie', 'connection', 'keep-alive', 'transfer-encoding']);
const TYPES = /** @type {Record<string, string>} */ ({
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
});

/**
 * @typedef {{ crewUrl?: string, port?: number, clientId?: string, bot?: string, dist?: string, oauthTimeoutMs?: number }} Options
 * @typedef {{ verifier: string, query: string, redirectUri: string, expiresAt: number, expired?: boolean }} Pending
 * @typedef {{ access_token: string, refresh_token?: string, expires_at: number, hard_expires_at: number, got_at: number }} Tokens
 */

const b64url = (/** @type {Buffer} */ bytes) => bytes.toString('base64url');
/** Constant-time string compare. @param {string} a @param {string} b */
function same(a, b) {
  const x = Buffer.from(a);
  const y = Buffer.from(b);
  return x.length === y.length && timingSafeEqual(x, y);
}
/** The token answer kept with its expiry: 30 seconds early, so a call in flight does not miss it. @param {any} got @param {string} [refresh] @returns {Tokens} */
function keep(got, refresh) {
  const now = Date.now();
  const life = typeof got.expires_in === 'number' ? got.expires_in : Infinity;
  return { access_token: got.access_token, refresh_token: got.refresh_token ?? refresh, expires_at: now + (life - 30) * 1000, hard_expires_at: now + life * 1000, got_at: now };
}

/** @param {http.ServerResponse} res @param {number} status @param {unknown} [body] */
function send(res, status, body) {
  if (body === undefined) return void res.writeHead(status).end();
  res.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify(body));
}

/** Reads the request body, or answers 413 and returns undefined. @param {http.IncomingMessage} req @param {http.ServerResponse} res */
async function readBody(req, res) {
  /** @type {Buffer[]} */
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > BODY_MAX) return void send(res, 413);
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

/** @param {Options} [options] @returns {Promise<{ url: string, pageUrl: string, close: () => Promise<void> }>} */
export async function startServer(options = {}) {
  const crew = new URL(options.crewUrl ?? 'http://127.0.0.1:5476');
  // Local authorization is served on the gateway's loopback only, so plain http is enough here.
  // Plain http, so the address must be this machine's: a token sent anywhere else would cross
  // the network unencrypted, and local authorization answers loopback peers only anyway.
  if (crew.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(crew.hostname)) {
    throw new Error('CREW_URL must be an http:// address on this machine (127.0.0.1, localhost or [::1])');
  }
  const clientId = options.clientId ?? 'kiro-crew-ui-example';
  const dist = resolve(options.dist ?? fileURLToPath(new URL('./dist/', import.meta.url)));
  /** @type {Map<string, Pending>} */
  const pending = new Map();
  /** @type {Tokens | undefined} */
  let tokens;
  /** @type {Promise<void> | undefined} */
  let refreshing;
  // How the gateway last refused the grant (revoked, turned off), kept until the next connect,
  // so every later call tells the page the same reason, not "not connected".
  /** @type {unknown} */
  let ended;
  let port = 0;
  // The key is in the printed address, after `#`, so no request line or Referer carries it.
  const key = b64url(randomBytes(32));

  /**
   * One call to the gateway; a redirect is returned, not followed.
   * @param {string} method @param {string} path @param {http.OutgoingHttpHeaders} headers @param {Buffer} [body]
   * @param {(request: http.ClientRequest) => void} [sent] told the request before the gateway answers
   * @param {AbortSignal} [signal]
   * @returns {Promise<{ up: http.IncomingMessage, request: http.ClientRequest }>}
   */
  const upstream = (method, path, headers, body, sent, signal) => new Promise((ok, fail) => {
    const pathname = decodeURIComponent(path.split('?')[0] ?? '');
    if (!pathname.startsWith('/') || pathname.startsWith('//') || pathname.includes('\\') || /[a-z][a-z\d+.-]*:\/\//i.test(pathname)) {
      throw Object.assign(new Error('Invalid gateway path'), { code: 'INVALID_PATH' });
    }
    const request = http.request({
      protocol: 'http:', hostname: crew.hostname.replace(/^\[|\]$/g, ''), port: crew.port,
      method, headers, path, signal,
    }, (up) => ok({ up, request }));
    sent?.(request);
    request.on('error', fail);
    request.end(body);
  });
  /** @param {http.IncomingMessage} up @returns {Promise<any>} */
  const json = async (up) => {
    let text = '';
    for await (const chunk of up) text += chunk;
    try { return JSON.parse(text); } catch { return {}; }
  };
  /** @param {string} method @param {string} path @param {http.OutgoingHttpHeaders} headers @param {Buffer} [body] */
  const oauth = async (method, path, headers, body) => {
    // shortcut: 30 s is a proposed bound, not measured; revisit with real gateway timings
    const signal = AbortSignal.timeout(options.oauthTimeoutMs ?? 30_000);
    try {
      const { up } = await upstream(method, path, headers, body, undefined, signal);
      const got = await json(up);
      signal.throwIfAborted();
      return { up, body: got };
    } catch (error) {
      // A body interrupted by the deadline may throw ECONNRESET instead of AbortError.
      signal.throwIfAborted();
      throw error;
    }
  };
  const authorize = (/** @type {string} */ query) =>
    oauth('GET', `/oauth/authorize?${query}`, { accept: 'application/json' });

  /** @param {http.ServerResponse} res */
  async function connectStart(res) {
    const verifier = b64url(randomBytes(48));
    const redirectUri = `http://127.0.0.1:${port}/callback`;
    const params = new URLSearchParams({
      response_type: 'code',
      client_id: clientId,
      client_name: 'Kiro Crew UI kit example',
      redirect_uri: redirectUri,
      scope: SCOPES,
      state: b64url(randomBytes(12)),
      code_challenge: b64url(createHash('sha256').update(verifier).digest()),
      code_challenge_method: 'S256',
    });
    // The owner can give only the Bots an app asked for, so the request names them.
    for (const name of (options.bot ?? '').split(',').map((b) => b.trim()).filter(Boolean)) params.append('bots', name);
    const query = params.toString();
    const { up, body } = await authorize(query);
    if (up.statusCode !== 202 || typeof body.request_id !== 'string') return send(res, 502, { error: 'the Kiro Crew did not take the request' });
    // Seconds left, not the gateway's clock: the browser's clock may be off.
    const now = Date.now();
    const expiresIn = Math.max(0, Math.floor(body.expires_at - now / 1000));
    // A request the page stopped asking about is dropped once the gateway's expiry passes.
    for (const [id, old] of pending) if (old.expiresAt <= now) pending.delete(id);
    pending.set(body.request_id, { verifier, query, redirectUri, expiresAt: now + expiresIn * 1000 });
    send(res, 200, { request_id: body.request_id, user_code: body.user_code, interval: body.interval, expires_in: expiresIn });
  }

  /** @param {Buffer} raw @param {http.ServerResponse} res */
  async function connectPoll(raw, res) {
    let id;
    try { id = JSON.parse(raw.toString('utf8')).request_id; } catch { return send(res, 400); }
    const ask = typeof id === 'string' ? pending.get(id) : undefined;
    if (!ask || typeof id !== 'string') return send(res, 404);
    if (ask.expired) return send(res, 200, { answer: 'expired' });
    const { up, body } = await authorize(`${ask.query}&request_id=${encodeURIComponent(id)}`);
    // Another poll may already have consumed the code while this one was waiting.
    if (ask.expired) return send(res, 200, { answer: 'expired' });
    // 429 means "asked too soon": still pending.
    if (up.statusCode === 202 || up.statusCode === 429) return send(res, 200, { answer: 'pending' });
    if (up.statusCode === 400 && body.error === 'invalid_request') {
      pending.delete(id);
      return send(res, 200, { answer: 'expired' });
    }
    const back = up.statusCode === 302 ? new URL(String(up.headers.location ?? ''), 'http://x').searchParams : undefined;
    if (back?.get('error') === 'access_denied') {
      pending.delete(id);
      return send(res, 200, { answer: 'denied' });
    }
    const code = back?.get('code');
    if (!code) return send(res, 502, { error: 'unexpected answer from the Kiro Crew' });
    // Keep a terminal marker if the one-shot code exchange fails. Never replay the code.
    ask.expired = true;
    const form = new URLSearchParams({
      grant_type: 'authorization_code', code, redirect_uri: ask.redirectUri, client_id: clientId, code_verifier: ask.verifier,
    });
    let exchange;
    try {
      exchange = await oauth('POST', '/oauth/token', { 'content-type': 'application/x-www-form-urlencoded' }, Buffer.from(form.toString()));
    } catch (error) {
      if (/** @type {Error} */ (error).name === 'TimeoutError') throw error;
      return send(res, 200, { answer: 'expired' });
    }
    const got = exchange.body;
    if (exchange.up.statusCode !== 200 || typeof got.access_token !== 'string') return send(res, 200, { answer: 'expired' });
    pending.delete(id);
    // Memory only: a restart signs the example out.
    tokens = keep(got);
    ended = undefined;
    send(res, 200, { answer: 'connected' });
  }

  // One refresh at a time; concurrent calls wait for the same one. Forget tokens after a
  // uncertain refresh: the gateway may already have rotated the refresh token.
  const refresh = () => refreshing ??= (async () => {
    const old = tokens;
    if (!old?.refresh_token) return void (tokens = undefined);
    const form = new URLSearchParams({ grant_type: 'refresh_token', refresh_token: old.refresh_token, client_id: clientId });
    try {
      const { up, body: got } = await oauth('POST', '/oauth/token', { 'content-type': 'application/x-www-form-urlencoded' }, Buffer.from(form.toString()));
      if (tokens !== old) return;
      const status = up.statusCode ?? 0;
      if (status === 200 && typeof got.access_token === 'string') tokens = keep(got, old.refresh_token);
      else if (status >= 400 && status < 500 && Date.now() < old.hard_expires_at) {
        // An early refresh refusal must not hide the gateway's reason for refusing access.
        tokens = { ...old, refresh_token: undefined };
      } else tokens = undefined;
    } catch (error) {
      // These errors happen before delivery, so the refresh token is still unused.
      if (['ECONNREFUSED', 'ENOTFOUND', 'EHOSTUNREACH'].includes(/** @type {NodeJS.ErrnoException} */ (error).code ?? '')) throw error;
      if (tokens === old) tokens = undefined;
    }
  })().finally(() => { refreshing = undefined; });

  /** @param {http.IncomingMessage} req @param {http.ServerResponse} res @param {string} path @param {Buffer} body */
  async function forward(req, res, path, body) {
    // The browser left (Stop, a closed tab): end the current gateway call, even one that has
    // not answered yet, so the gateway ends a turn nobody reads.
    /** @type {http.ClientRequest | undefined} */
    let current;
    let gone = false;
    res.on('close', () => {
      if (res.writableFinished) return;
      gone = true;
      current?.destroy();
    });
    if (tokens?.refresh_token && Date.now() >= tokens.expires_at) await refresh();
    if (tokens && !tokens.refresh_token && Date.now() >= tokens.hard_expires_at) tokens = undefined;
    const call = () => {
      /** @type {http.OutgoingHttpHeaders} */
      const headers = { authorization: `Bearer ${tokens?.access_token}` };
      for (const name of FORWARD) if (req.headers[name] !== undefined) headers[name] = req.headers[name];
      return upstream(req.method ?? 'GET', path, headers, body.length ? body : undefined, (r) => { current = r; });
    };
    const notConnected = () =>
      send(res, 401, ended ?? { error: { type: 'authentication_error', code: 'invalid_token', message: 'This app is not connected to a Kiro Crew yet.' } });
    if (gone) return;
    if (!tokens) return notConnected();
    // The pair this call uses: a late refusal must not clear a pair from a newer connect.
    const used = tokens;
    let { up, request } = await call();
    if (up.statusCode === 401) {
      const refused = await json(up);
      const code = refused?.error?.code;
      // The gateway refused a token it did not expire on our clock: refresh once and repeat a
      // GET. Other methods may have had effects, so the page decides about those.
      if (code === 'invalid_token' && used.refresh_token && tokens === used && req.method === 'GET' && Date.now() - used.got_at > 5000) {
        await refresh();
        if (gone) return;
        if (!tokens) return notConnected();
        ({ up, request } = await call());
      } else {
        // Revoked, paused for good or turned off: the grant is over, so forget it, and hand the
        // gateway's own answer to the page, which tells the person why.
        if (code !== 'invalid_token' && tokens === used) {
          tokens = undefined;
          ended = refused;
        }
        if (gone) return;
        return send(res, 401, refused);
      }
    }
    if (gone) return void request.destroy();
    // The gateway went away mid-answer: end the browser's answer too, not leave it open.
    const cut = () => { if (!res.writableFinished) res.destroy(); };
    up.on('aborted', cut).on('error', cut).on('close', () => { if (!up.complete) cut(); });
    /** @type {http.OutgoingHttpHeaders} */
    const answer = {};
    for (const [name, value] of Object.entries(up.headers)) if (!DROP_ANSWER.has(name)) answer[name] = value;
    res.writeHead(up.statusCode ?? 502, answer);
    res.flushHeaders();
    // pipe writes each chunk as it arrives, so an event stream is not buffered.
    up.pipe(res);
  }

  /** @param {string} pathname @param {http.ServerResponse} res @param {boolean} head */
  async function serveStatic(pathname, res, head) {
    let decoded;
    try { decoded = decodeURIComponent(pathname); } catch { return send(res, 400); }
    const file = resolve(dist, `.${decoded === '/' ? '/index.html' : decoded}`);
    if (decoded.includes('\0') || !file.startsWith(dist + sep)) return send(res, 403);
    // A link inside dist must not lead outside it: check where the path really goes.
    const [real, realDist] = await Promise.all([realpath(file).catch(() => undefined), realpath(dist).catch(() => undefined)]);
    if (!real || !realDist) return send(res, 404);
    if (!real.startsWith(realDist + sep)) return send(res, 403);
    const info = await stat(real).catch(() => undefined);
    if (!info?.isFile()) return send(res, 404);
    const headers = { 'content-type': TYPES[extname(file)] ?? 'application/octet-stream', 'content-length': info.size };
    if (head) return void res.writeHead(200, headers).end();
    // The file can go between stat and open (a rebuild): answer 404, or cut only this answer.
    if (res.destroyed) return;
    const stream = createReadStream(real);
    res.on('close', () => stream.destroy());
    stream.on('error', () => { if (!res.headersSent) send(res, 404); else res.destroy(); });
    stream.on('open', () => { res.writeHead(200, headers); stream.pipe(res); });
  }

  /** @param {http.IncomingMessage} req @param {http.ServerResponse} res */
  async function handle(req, res) {
    // DNS rebinding: a page on another name that resolves here sends its own Host.
    const host = req.headers.host ?? '';
    if (host !== `127.0.0.1:${port}` && host !== `localhost:${port}`) return send(res, 421);
    const url = new URL(req.url ?? '/', `http://${host}`);
    const method = req.method ?? 'GET';
    const api = url.pathname.startsWith('/crew/') || url.pathname.startsWith('/connect/');
    if (api || !['GET', 'HEAD'].includes(method)) {
      const site = req.headers['sec-fetch-site'];
      const origin = req.headers.origin;
      if ((site !== undefined && site !== 'same-origin') || (origin !== undefined && origin !== `http://${host}`)) return send(res, 403);
    }
    // A page on another origin can send x-kcui-key only after a CORS preflight. This server
    // answers every OPTIONS with 405 and no access-control-allow-* header, so the browser
    // never sends that call.
    if (method === 'OPTIONS') return send(res, 405);
    // The page and its assets hold nothing secret; every call that reaches the Kiro Crew needs the key.
    const given = req.headers['x-kcui-key'];
    if (api && (typeof given !== 'string' || !same(given, key))) {
      return send(res, 401, { error: { type: 'authentication_error', code: 'no_session', message: 'Open the address this server printed.' } });
    }
    const body = await readBody(req, res);
    if (!body) return;
    if (method === 'POST' && url.pathname === '/connect/start') return connectStart(res);
    if (method === 'POST' && url.pathname === '/connect/poll') return connectPoll(body, res);
    // new URL() resolved any dot segments, so the path forwarded stays under /v1/.
    if (url.pathname.startsWith('/crew/v1/')) return forward(req, res, url.pathname.slice('/crew'.length) + url.search, body);
    if (api) return send(res, 404);
    if (method !== 'GET' && method !== 'HEAD') return send(res, 405);
    return serveStatic(url.pathname, res, method === 'HEAD');
  }

  const server = http.createServer((req, res) => {
    handle(req, res).catch((error) => {
      const status = error.name === 'TimeoutError' ? 504 : error.code === 'INVALID_PATH' || error instanceof URIError ? 400 : 502;
      if (!res.headersSent) send(res, status, { error: { type: 'api_error', code: 'unreachable', message: 'The Kiro Crew request failed.' } });
      else res.destroy();
    });
  });
  // Loopback only, with no option to change it.
  await new Promise((ok) => server.listen(options.port ?? 0, '127.0.0.1', () => ok(undefined)));
  const address = server.address();
  port = typeof address === 'object' && address ? address.port : 0;
  return {
    url: `http://127.0.0.1:${port}`,
    pageUrl: `http://127.0.0.1:${port}/#key=${key}`,
    close: () => new Promise((ok) => { server.closeAllConnections(); server.close(() => ok()); }),
  };
}

// realpath: the path the server was started by may go through a symlink.
if (process.argv[1] && realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))) {
  if (!process.env.CREW_BOT) {
    console.error('Set CREW_BOT to the Bot (or comma-separated Bots) this app asks the owner for.');
    process.exit(2);
  }
  const { pageUrl } = await startServer({
    crewUrl: process.env.CREW_URL,
    port: Number(process.env.PORT ?? 5180),
    clientId: process.env.CREW_CLIENT_ID,
    bot: process.env.CREW_BOT,
  });
  console.log(`Kiro Crew UI kit example: ${pageUrl}`);
}
