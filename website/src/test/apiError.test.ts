import { onTestFinished, vi } from 'vitest'
import { ApiError, friendlyErrText, toApiError, isTerminalApprovalRefusal } from '../api/apiError'
import { claimOutageBanner, getTransportOutage, isOutageMessage, noteTransportResponse } from '../api/transportHealth'

/** A minimal Response stand-in: only what toApiError reads. */
const res = (status: number, body: string, headers: Record<string, string> = {}): Response =>
  ({
    ok: status < 400,
    status,
    headers: { get: (k: string) => headers[k] ?? null },
    text: () => Promise.resolve(body),
  }) as unknown as Response

describe('toApiError', () => {
  it('carries the status so callers can branch without matching message text', async () => {
    const e = await toApiError(res(409, 'conflict'))
    expect(e).toBeInstanceOf(ApiError)
    expect(e.status).toBe(409)
  })

  it('unwraps a JSON refusal instead of putting wire JSON in the message', async () => {
    // The bug this replaces: four app clients threw new Error(body), so this
    // body reached the UI verbatim as `{"error":"path is outside the sandbox"}`.
    const body = JSON.stringify({ error: 'path is outside the sandbox' })
    const e = await toApiError(res(403, body))
    expect(e.message).toBe('path is outside the sandbox')
    expect(e.message).not.toContain('{"error"')
    // The envelope is still recoverable for a caller that wants structured fields.
    expect(e.body).toBe(body)
  })

  it('a read the relay refused carries the waiting sentence the outage recorded', async () => {
    const sentAt = 1_800_000_000_000
    vi.setSystemTime(sentAt)
    onTestFinished(() => vi.useRealTimers())
    onTestFinished(claimOutageBanner())
    const body = '{"reason":"rate_limited","message":"Too many requests. Slow down."}'
    const read = new Response(body, { status: 429 })
    await noteTransportResponse('/api/chat/folders', read, sentAt)
    const readError = await toApiError(read)
    expect(readError.message).toBe(`${friendlyErrText(429, body)} Waiting for your Crew to answer.`)
    expect(isOutageMessage(getTransportOutage(), readError.message)).toBe(true)
    expect(readError.status).toBe(429)
    expect(readError.body).toBe(body)
  })

  it.each([
    ['sent with a raw fetch, never seen by the transport', null],
    ['noted by the transport as a write to the gateway', '/api/deploy/deploy'],
    ['noted by the transport as a write to an app', '/apps/notes/api/save'],
    ['noted by the transport as a write to a peer', '/api/instances/peer/proxy/api/save'],
  ])('a write the relay refused %s keeps the plain relay sentence', async (_how, url) => {
    const sentAt = 1_800_000_000_000
    vi.setSystemTime(sentAt)
    onTestFinished(() => vi.useRealTimers())
    onTestFinished(claimOutageBanner())
    const body = '{"reason":"rate_limited","message":"Too many requests. Slow down."}'
    await noteTransportResponse('/api/chat/folders', new Response(body, { status: 429 }), sentAt)
    const write = new Response(body, { status: 429 })
    if (url) await noteTransportResponse(url, write, sentAt, undefined, false)
    const error = await toApiError(write)
    expect(error.message).toBe(friendlyErrText(429, body))
    expect(isOutageMessage(getTransportOutage(), error.message)).toBe(false)
  })

  it('falls back to HTTP <status> on an empty body, as the bare Errors did', async () => {
    const e = await toApiError(res(500, ''))
    expect(e.message).toBe('HTTP 500')
  })

  it('keeps a non-JSON body as the message', async () => {
    const e = await toApiError(res(502, 'upstream said no'))
    expect(e.message).toBe('upstream said no')
  })

  it.each([502, 503])('says a proxy\'s HTML %i page is temporary, not its markup or a bare status', async (status) => {
    // What a tunnel or proxy serves while the gateway restarts. Its markup must
    // not reach the message, and a bare status reads like a lasting failure.
    const page = `<!DOCTYPE html><html><head><meta charset="utf-8"><title>${status}</title></head><body>Bad Gateway</body></html>`
    const e = await toApiError(res(status, page))
    expect(e.message).toBe(`The server is temporarily unavailable (HTTP ${status})`)
    expect(e.body).toBe(page)
  })

  it('keeps HTTP <status> for an HTML 500 page', async () => {
    expect((await toApiError(res(500, '<!DOCTYPE html><html><body>oops</body></html>'))).message).toBe('HTTP 500')
  })

  it.each([
    [524, 'Local target unix:/workspace/run/tunnel-sidecar-7777.sock did not respond within 50s.'],
    [504, '<!DOCTYPE html><html><body>Gateway Timeout</body></html>'],
    [504, ''],
  ])('says a proxy\'s %i timeout took too long, keeping its own text on the body', async (status, body) => {
    // The proxy's text names its upstream socket, not the failure.
    const e = await toApiError(res(status, body))
    expect(e.message).toBe(`The gateway took too long to answer (HTTP ${status})`)
    expect(e.body).toBe(body)
  })

  it('keeps the gateway\'s own message on a 504 JSON body', async () => {
    expect((await toApiError(res(504, '{"error":"upstream model timed out"}'))).message).toBe('upstream model timed out')
  })

  it('flags an auth-expiry refusal so callers can drop futile retries', async () => {
    const e = await toApiError(res(403, 'invalid signature', { 'X-Auth-Required': 'true' }))
    expect(e.authRequired).toBe(true)
    // A plain 403 is not an auth expiry.
    expect((await toApiError(res(403, 'nope'))).authRequired).toBe(false)
  })

  it('survives a body that cannot be read', async () => {
    // A refusal mid-stream must still produce the status rather than throwing
    // something unrelated out of the error path itself.
    const broken = {
      ok: false,
      status: 503,
      headers: { get: () => null },
      text: () => Promise.reject(new Error('stream closed')),
    } as unknown as Response
    const e = await toApiError(broken)
    expect(e.status).toBe(503)
    expect(e.message).toBe('HTTP 503')
  })

  it('survives a Response-like object with no headers', async () => {
    // The failure path must never throw: a stub (or a non-spec Response) without
    // `headers` used to surface "Cannot read properties of undefined" INSTEAD of
    // the backend's own reason, which is strictly worse than the raw-JSON message
    // this change set out to fix. A page test's own fetch stub first caught it.
    const headerless = {
      ok: false,
      status: 403,
      text: () => Promise.resolve('zzz outside the allowed roots'),
    } as unknown as Response
    const e = await toApiError(headerless)
    expect(e.message).toBe('zzz outside the allowed roots')
    expect(e.status).toBe(403)
    expect(e.authRequired).toBe(false)
  })

  it('is an Error, so existing e.message fallbacks keep working', async () => {
    const e = await toApiError(res(400, 'bad'))
    expect(e).toBeInstanceOf(Error)
    expect(e.name).toBe('ApiError')
  })
})

describe('isTerminalApprovalRefusal', () => {
  it.each([
    ['a 404', new ApiError(404, 'not found or expired'), true],
    ['the endpoint\'s own 400', new ApiError(400, 'no pending approval'), true],
    ['a duck-typed 404 from a mocked client', Object.assign(new Error('gone'), { status: 404 }), true],
    ['an auth-required 404', new ApiError(404, 'sign in again', '', true), false],
    ['any other 400', new ApiError(400, 'unknown action'), false],
    ['a lost race: 409 already_resolved', new ApiError(409, 'already answered', JSON.stringify({ code: 'already_resolved' })), true],
    ['any other 409', new ApiError(409, 'conflict', JSON.stringify({ code: 'busy' })), false],
    ['a transport failure', new Error('Failed to fetch'), false],
    ['a non-object rejection', 'nope', false],
  ])('classifies %s', (_label, err, terminal) => {
    expect(isTerminalApprovalRefusal(err)).toBe(terminal)
  })
})

describe('api/client re-export', () => {
  it('serves the SAME ApiError identity as the module that now defines it', async () => {
    // The class moved out of client.ts to keep app bundles free of its graph.
    // If the re-export ever became a second class, `instanceof` checks in the
    // dashboard would silently stop matching errors thrown by app clients.
    const client = await import('../api/client')
    expect(client.ApiError).toBe(ApiError)
    expect(client.friendlyErrText).toBe(friendlyErrText)
    expect(await toApiError(res(404, 'gone'))).toBeInstanceOf(client.ApiError)
  })
})
