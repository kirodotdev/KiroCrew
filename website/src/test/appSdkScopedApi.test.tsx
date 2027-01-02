/**
 * Tests for the permission-scoped API client created by AppApiProvider
 * (app-sdk/index.ts::createScopedApi).
 *
 * Locks in the SSRF / permission guard: the scoped client MUST reject absolute,
 * protocol-relative, and backslash-authority URLs, reject paths outside the
 * declared allowlist (including `..` traversal that would escape scope), and
 * permit declared paths (with query strings). It must also tolerate 204 /
 * empty-body responses without throwing. These are security- and
 * correctness-sensitive, so they are enforced deterministically here.
 */
import { installSessionExpiryHandler } from '../api/sessionExpirySignal'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { AcceptedBodyUnreadable } from '../api/apiError'
import { render, act } from '@testing-library/react'
import React from 'react'
import { AppApiProvider, useAppApi, type AppApi } from '../app-sdk/index'

// Render the provider and hand back the scoped API client it builds.
function getScopedApi(allowedApiPaths: string[], sessionKey?: string): AppApi {
  let captured: AppApi | null = null

  function Probe() {
    captured = useAppApi()
    return null
  }

  act(() => {
    render(
      React.createElement(
        AppApiProvider,
        {
          appName: 'test-app',
          appVersion: '1.0.0',
          allowedApiPaths,
          allowedEvents: [],
          subscribeFn: () => () => {},
          navigateFn: () => {},
          notifyFn: () => {},
          sessionKey,
        },
        React.createElement(Probe),
      ),
    )
  })

  if (!captured) throw new Error('failed to capture scoped api')
  return captured
}

describe('createScopedApi (via AppApiProvider) — session identity', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    fetchMock = vi.fn(async () => new Response('{}', {
      status: 200, headers: { 'Content-Type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  const headerOf = (call: unknown[]) =>
    new Headers((call[1] as RequestInit).headers).get('X-Session-Key')

  it('sends X-Session-Key on a scoped request when the host knows the session', async () => {
    // This is a security boundary, not a convenience. The backend's
    // restricted-session guard reads this header and FAILS OPEN without it, so an
    // incognito or guest chat would be granted the persistent writes it is meant
    // to be denied. Asserted on GET and POST because the guard applies to reads
    // and writes alike.
    const api = getScopedApi(['/api/apps/test-app'], 'dashboard:chat-2')
    await api.get('/api/apps/test-app/thing')
    await api.post('/api/apps/test-app/thing', { a: 1 })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(headerOf(fetchMock.mock.calls[0])).toBe('dashboard:chat-2')
    expect(headerOf(fetchMock.mock.calls[1])).toBe('dashboard:chat-2')
  })

  it('omits the header when the host has no session to declare', async () => {
    // Other provider hosts may remain unbound; absence must not select an
    // arbitrary chat. Routed app pages supply dashboard:ui explicitly.
    const api = getScopedApi(['/api/apps/test-app'])
    await api.get('/api/apps/test-app/thing')
    expect(headerOf(fetchMock.mock.calls[0])).toBeNull()
  })

  it('keeps the host session authoritative over a caller-supplied header', async () => {
    const api = getScopedApi(['/api/apps/test-app'], 'dashboard:chat-2')
    await api.get('/api/apps/test-app/thing', {
      headers: { 'X-Session-Key': 'dashboard:explicit' },
    })
    expect(headerOf(fetchMock.mock.calls[0])).toBe('dashboard:chat-2')
  })

  it('keeps the JSON content type the write verbs set', async () => {
    // The header merge must not drop what the verb helpers already send.
    const api = getScopedApi(['/api/apps/test-app'], 'dashboard:chat-2')
    await api.post('/api/apps/test-app/thing', { a: 1 })
    const sent = new Headers((fetchMock.mock.calls[0][1] as RequestInit).headers)
    expect(sent.get('Content-Type')).toBe('application/json')
    expect(sent.get('X-Session-Key')).toBe('dashboard:chat-2')
  })

  it('names the app on a session create, so its uninstall resets that conversation', async () => {
    // The create carries the person's session, so the gateway learns which app's page
    // began the conversation only from this field. No other path gets it from this client.
    const api = getScopedApi(['/api/chat/slots'])
    await api.post('/api/chat/slots', { name: 'test-app-abc', agent: '' })
    await api.post('/api/chat/./slots')
    await api.post('/api/chat/slots/test-app-abc/approve', { a: 1 })
    const bodies = fetchMock.mock.calls.map(c => JSON.parse(String((c[1] as RequestInit).body)))
    expect(bodies).toEqual([
      { name: 'test-app-abc', agent: '', embed_app: 'test-app' },
      { embed_app: 'test-app' },
      { a: 1 },
    ])
  })
})

describe('createScopedApi (via AppApiProvider) — SSRF / permission guard', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    fetchMock = vi.fn(async () => new Response('{}', {
      status: 200,
      headers: { 'content-type': 'application/json' },
    }))
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('rejects absolute http(s) URLs (SSRF)', async () => {
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.get('https://evil.example.com/steal')).rejects.toThrow(/Absolute URLs are not allowed/)
    await expect(api.get('http://169.254.169.254/latest/meta-data')).rejects.toThrow(/Absolute URLs are not allowed/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('rejects protocol-relative URLs (SSRF)', async () => {
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.get('//evil.example.com/steal')).rejects.toThrow(/Absolute URLs are not allowed/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('rejects backslash authority tricks (URL parser treats \\ like /)', async () => {
    const api = getScopedApi(['/api/apps/test'])
    for (const bad of ['\\\\evil.example.com/steal', '/\\evil.example.com', '\\/evil.example.com']) {
      await expect(api.get(bad)).rejects.toThrow(/Absolute URLs are not allowed/)
    }
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('permits a backslash inside a query value (path portion carries no authority)', async () => {
    const api = getScopedApi(['/api/apps/test'])
    await api.get('/api/apps/test/items?q=a\\b')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/apps/test/items?q=a\\b')
  })

  it('rejects percent-encoded `..` traversal that escapes the allowlist', async () => {
    const api = getScopedApi(['/api/apps/test'])
    // The WHATWG URL parser resolves %2e as `.` during dot-segment removal,
    // so this normalizes outside the declared scope.
    await expect(api.get('/api/apps/test/%2e%2e/secret')).rejects.toThrow(/not permitted to access/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('rejects paths outside the declared allowlist', async () => {
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.get('/api/apps/other/secrets')).rejects.toThrow(/not permitted to access/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('rejects `..` traversal that escapes the allowlist', async () => {
    const api = getScopedApi(['/api/apps/test'])
    // Normalizes to /api/secret — outside the allowlist.
    await expect(api.get('/api/apps/test/../../secret')).rejects.toThrow(/not permitted to access/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('does not treat a sibling prefix as allowed (prefix boundary)', async () => {
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.get('/api/apps/test-evil')).rejects.toThrow(/not permitted to access/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('matches an entry marked exact on that path alone, query included', async () => {
    const api = getScopedApi(['=/api/apps'])
    await api.get('/api/apps')
    await api.get('/api/apps?view=list')
    expect(fetchMock.mock.calls.map(call => call[0])).toEqual(['/api/apps', '/api/apps?view=list'])
    for (const refused of ['/api/apps/install', '/api/apps/', '/api/appsx', '/api/apps/x/../../apps/registry']) {
      await expect(api.get(refused)).rejects.toThrow(/not permitted to access/)
    }
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })

  it('reads no wildcard inside an entry marked exact', async () => {
    const api = getScopedApi(['=/api/apps/*', '=/api/chat*'])
    for (const refused of ['/api/apps', '/api/apps/x', '/api/chat', '/api/chatx']) {
      await expect(api.get(refused)).rejects.toThrow(/not permitted to access/)
    }
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('reads an inner `*` part as one path segment, as the gateway does', async () => {
    const api = getScopedApi(['/api/crons/*/enable'])
    await api.post('/api/crons/j1/enable', { enabled: true })
    expect(fetchMock.mock.calls.map(call => call[0])).toEqual(['/api/crons/j1/enable'])
    await expect(api.del('/api/crons/j1')).rejects.toThrow(/not permitted to access/)
    for (const refused of ['/api/crons/j1/run', '/api/crons/j1/x/enable', '/api/crons//enable', '/api/crons/enable']) {
      await expect(api.post(refused, {})).rejects.toThrow(/not permitted to access/)
    }
    expect(fetchMock).toHaveBeenCalledOnce()
  })

  it('lets a page that declares only the forget of its hosts forget and nothing else of a launch', async () => {
    const api = getScopedApi(['/api/cloud/launch/*/forget'])
    await api.post('/api/cloud/launch/0a1b2c3d4e5f/forget')
    expect(fetchMock.mock.calls.map(call => call[0])).toEqual(['/api/cloud/launch/0a1b2c3d4e5f/forget'])
    await expect(api.post('/api/cloud/launch', {})).rejects.toThrow(/not permitted to access/)
    await expect(api.del('/api/cloud/launch/0a1b2c3d4e5f')).rejects.toThrow(/not permitted to access/)
    await expect(api.post('/api/cloud/launch/0a1b2c3d4e5f/cancel')).rejects.toThrow(/not permitted to access/)
    expect(fetchMock).toHaveBeenCalledOnce()
  })

  it('permits a declared path and forwards the normalized path to fetch', async () => {
    const api = getScopedApi(['/api/apps/test'])
    await api.get('/api/apps/test')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/apps/test')
  })

  it('permits a declared path with a query string', async () => {
    const api = getScopedApi(['/api/apps/test'])
    await api.get('/api/apps/test/items?limit=10')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/apps/test/items?limit=10')
  })

  it('returns undefined for a 204 No Content response (does not call res.json)', async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }))
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.del('/api/apps/test/item/1')).resolves.toBeUndefined()
  })

  it('returns undefined for a 200 with content-length 0', async () => {
    fetchMock.mockResolvedValueOnce(new Response('', { status: 200, headers: { 'content-length': '0' } }))
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.post('/api/apps/test/action')).resolves.toBeUndefined()
  })

  it('returns undefined for a 200 with an empty body and NO content-length header', async () => {
    // res.json() would throw SyntaxError here; the client reads text and
    // returns undefined for an empty body regardless of the header.
    fetchMock.mockResolvedValueOnce(new Response('', { status: 200, headers: { 'content-type': 'application/json' } }))
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.post('/api/apps/test/action')).resolves.toBeUndefined()
  })

  it('returns undefined for a 205 Reset Content response', async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 205 }))
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.del('/api/apps/test/item/1')).resolves.toBeUndefined()
  })

  it('still parses a normal JSON body', async () => {
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, n: 3 }), {
      status: 200, headers: { 'content-type': 'application/json' },
    }))
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.get('/api/apps/test/data')).resolves.toEqual({ ok: true, n: 3 })
  })

  it('tags a 2xx whose body read fails as AcceptedBodyUnreadable (accepted, receipt lost)', async () => {
    const cause = new TypeError('network error')
    fetchMock.mockResolvedValueOnce({ ok: true, status: 200, text: async () => { throw cause } } as unknown as Response)
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.post('/api/apps/test', {})).rejects.toSatisfy(
      (e: unknown) => e instanceof AcceptedBodyUnreadable && e.reason === cause,
    )
  })

  it('tags a 2xx whose body is not JSON as AcceptedBodyUnreadable', async () => {
    fetchMock.mockResolvedValueOnce(new Response('data: hello\n\n', { status: 200 }))
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.post('/api/apps/test', {})).rejects.toBeInstanceOf(AcceptedBodyUnreadable)
  })

  it('a request that never left rejects with the raw TypeError (not tagged)', async () => {
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.post('/api/apps/test', {})).rejects.toBeInstanceOf(TypeError)
  })
})


describe('scoped request options and HTTP errors', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    fetchMock = vi.fn(async () => new Response('{}', { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('passes raw request bodies and signals without inventing a JSON content type', async () => {
    const api = getScopedApi(['/api/apps/test'], 'dashboard:chat-2')
    const body = new FormData()
    body.append('title', 'Example')
    const controller = new AbortController()
    await api.request('/api/apps/test/upload', {
      method: 'POST', body, signal: controller.signal,
      headers: new Headers({ 'X-Request-ID': 'sample' }),
    })
    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(path).toBe('/api/apps/test/upload')
    expect(init.method).toBe('POST')
    expect(init.body).toBe(body)
    expect(init.signal).toBe(controller.signal)
    const headers = new Headers(init.headers)
    expect(headers.get('Content-Type')).toBeNull()
    expect(headers.get('X-Request-ID')).toBe('sample')
    expect(headers.get('X-Session-Key')).toBe('dashboard:chat-2')
  })

  it.each(['post', 'put', 'patch'] as const)('keeps %s JSON arguments authoritative while forwarding request options', async method => {
    const api = getScopedApi(['/api/apps/test'], 'dashboard:chat-2')
    const controller = new AbortController()
    await api[method]('/api/apps/test/item', { value: 2 }, {
      method: 'DELETE', body: 'ignored', signal: controller.signal,
      headers: [['X-Request-ID', 'sample'], ['X-Session-Key', 'dashboard:other']],
    })
    const init = fetchMock.mock.calls[0][1] as RequestInit
    expect(init.method).toBe(method.toUpperCase())
    expect(init.body).toBe('{"value":2}')
    expect(init.signal).toBe(controller.signal)
    const headers = new Headers(init.headers)
    expect(headers.get('Content-Type')).toBe('application/json')
    expect(headers.get('X-Request-ID')).toBe('sample')
    expect(headers.get('X-Session-Key')).toBe('dashboard:chat-2')
  })

  it('does not mutate the caller headers when enforcing host identity', async () => {
    const api = getScopedApi(['/api/apps/test'], 'dashboard:chat-2')
    const headers = new Headers({ 'x-session-key': 'dashboard:other' })
    await api.request('/api/apps/test/item', { headers })
    expect(headers.get('X-Session-Key')).toBe('dashboard:other')
    expect(new Headers(fetchMock.mock.calls[0][1].headers).get('X-Session-Key'))
      .toBe('dashboard:chat-2')
  })

  it('keeps an explicit JSON media type on a patch', async () => {
    const api = getScopedApi(['/api/apps/test'], 'dashboard:chat-2')
    await api.patch('/api/apps/test/item', {}, {
      headers: { 'Content-Type': 'application/merge-patch+json' },
    })
    expect(new Headers(fetchMock.mock.calls[0][1].headers).get('Content-Type'))
      .toBe('application/merge-patch+json')
  })

  it('forwards DELETE options without letting them change the method', async () => {
    const api = getScopedApi(['/api/apps/test'], 'dashboard:chat-2')
    await api.del('/api/apps/test/item', {
      method: 'POST', headers: {
        'X-Request-ID': 'sample', 'X-Session-Key': 'dashboard:other',
      },
    })
    const init = fetchMock.mock.calls[0][1] as RequestInit
    expect(init.method).toBe('DELETE')
    expect(new Headers(init.headers).get('X-Request-ID')).toBe('sample')
    expect(new Headers(init.headers).get('X-Session-Key')).toBe('dashboard:chat-2')
  })

  it('forwards redirect refusal when the caller requires it', async () => {
    const api = getScopedApi(['/api/apps/test'], 'dashboard:chat-2')
    await api.request('/api/apps/test/item', { redirect: 'error' })
    expect(fetchMock.mock.calls[0][1].redirect).toBe('error')
  })

  it.each([
    '/api/apps/other/item', '/api/apps/test/../../secret',
    'https://example.com/api/apps/test', '//example.com/api/apps/test',
    '/\\example.com/api/apps/test',
  ])('retains the scope checks for generic requests: %s', async path => {
    const api = getScopedApi(['/api/apps/test'], 'dashboard:chat-2')
    await expect(api.request(path, { method: 'POST', body: '{}' })).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('honors declared wildcard grants on JSON requests without admitting siblings', async () => {
    const api = getScopedApi(['/api/apps/test/*'], 'dashboard:chat-2')
    await expect(api.request('/api/apps/test/item')).resolves.toEqual({})
    await expect(api.request('/api/apps/test-other/item')).rejects.toThrow(/not permitted/)
    expect(fetchMock).toHaveBeenCalledOnce()
  })

  it('does not let a caller invent a session when the host did not bind one', async () => {
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.request('/api/apps/test/item', {
      headers: { 'x-session-key': 'dashboard:other' },
    })).rejects.toThrow(/host session/)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('exposes HTTP status and the unparsed body while retaining the existing message', async () => {
    const body = '{"duplicates":[7],"error":"conflict"}'
    fetchMock.mockResolvedValueOnce(new Response(body, { status: 409 }))
    const api = getScopedApi(['/api/apps/test'], 'dashboard:chat-2')
    await expect(api.request('/api/apps/test/item', { method: 'POST' })).rejects.toMatchObject({
      name: 'AppApiError', status: 409, body, message: `API 409: ${body}`,
    })
  })

  it('marks the gateway signed-out 403 as authRequired, and no other 403 (#20398)', async () => {
    const api = getScopedApi(['/api/apps/test'])
    fetchMock.mockResolvedValueOnce(new Response('{"error":"auth required"}', { status: 403, headers: { 'X-Auth-Required': 'true' } }))
    await expect(api.post('/api/apps/test/item', {})).rejects.toMatchObject({ status: 403, authRequired: true })
    fetchMock.mockResolvedValueOnce(new Response('{"error":"forbidden"}', { status: 403 }))
    await expect(api.post('/api/apps/test/item', {})).rejects.toMatchObject({ status: 403, authRequired: false })
  })

  it('uses statusText if the error body cannot be read', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: false, status: 503, statusText: 'Unavailable',
      text: vi.fn().mockRejectedValue(new Error('body stream closed')),
    })
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.get('/api/apps/test/item')).rejects.toMatchObject({
      status: 503, body: 'Unavailable', message: 'API 503: Unavailable',
    })
  })

  it('preserves network errors rather than presenting them as HTTP errors', async () => {
    const failure = new TypeError('connection unavailable')
    fetchMock.mockRejectedValueOnce(failure)
    const api = getScopedApi(['/api/apps/test'])
    await expect(api.request('/api/apps/test/item')).rejects.toBe(failure)
  })
})

describe('scoped raw response and declared pattern parity', () => {
  afterEach(() => vi.unstubAllGlobals())

  it.each([
    ['/api/demo/*', '/api/demo', true],
    ['/api/demo/*', '/api/demo/child?q=1', true],
    ['/api/demo/*', '/api/demo-other', false],
    ['/api/demo*', '/api/demo-other', true],
    [' /api/demo/* ', '/api/demo/child', true],
    ['', '/api/demo', false],
    [' ', '/api/demo', false],
    ['/api/demo', '/api/demo/child', true],
    ['/api/demo', '/api/demo-other', false],
    ['/api/demo/', '/api/demo/child', false],
    ['/api/demo/*', '/api/demo/../secret', false],
    ['/api/demo/*', '/api/demo/%2e%2e/secret', false],
  ])('matches declaration %s against %s as %s', async (pattern, path, allowed) => {
    const fetcher = vi.fn().mockResolvedValue(new Response('{}'))
    vi.stubGlobal('fetch', fetcher)
    const result = getScopedApi([pattern]).raw(path)
    if (allowed) {
      await expect(result).resolves.toBeInstanceOf(Response)
      expect(fetcher).toHaveBeenCalledOnce()
    } else {
      await expect(result).rejects.toThrow('not permitted')
      expect(fetcher).not.toHaveBeenCalled()
    }
  })

  it('returns binary bytes and headers without consuming the body', async () => {
    const bytes = new Uint8Array([0, 255, 128, 13])
    const response = new Response(bytes, { headers: { 'Content-Disposition': 'attachment; filename="report.docx"' } })
    const fetcher = vi.fn().mockResolvedValue(response)
    vi.stubGlobal('fetch', fetcher)
    const controller = new AbortController()
    const result = await getScopedApi(['/api/demo'], 'dashboard:host').raw('/api/demo/download', {
      method: 'POST', body: 'payload', signal: controller.signal,
      headers: { 'X-Session-Key': 'dashboard:other' },
    })
    expect(result).toBe(response)
    expect(result.bodyUsed).toBe(false)
    expect(result.headers.get('Content-Disposition')).toContain('report.docx')
    expect(new Uint8Array(await result.arrayBuffer())).toEqual(bytes)
    const options = fetcher.mock.calls[0][1]
    expect(options.signal).toBe(controller.signal)
    expect(options.body).toBe('payload')
    expect(new Headers(options.headers).get('X-Session-Key')).toBe('dashboard:host')
  })

  it('leaves a stream unconsumed for the caller to read and cancel', async () => {
    const cancel = vi.fn()
    const body = new ReadableStream({ start(c) { c.enqueue(new TextEncoder().encode('data: ready\n\n')) }, cancel })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body)))
    const response = await getScopedApi(['/api/demo']).raw('/api/demo/stream')
    const reader = response.body!.getReader()
    expect(new TextDecoder().decode((await reader.read()).value)).toBe('data: ready\n\n')
    await reader.cancel()
    expect(cancel).toHaveBeenCalledOnce()
  })

  it('rejects caller identity on an unbound raw request before fetch', async () => {
    const fetcher = vi.fn()
    vi.stubGlobal('fetch', fetcher)
    await expect(getScopedApi(['/api/demo']).raw('/api/demo', {
      headers: { 'X-Session-Key': 'dashboard:other' },
    })).rejects.toThrow('requires a host session binding')
    expect(fetcher).not.toHaveBeenCalled()
  })

  it('signals explicit auth expiry on both transports while retaining HTTP failures', async () => {
    const handler = vi.fn()
    const uninstall = installSessionExpiryHandler(handler)
    vi.stubGlobal('fetch', vi.fn(async () => new Response('expired', {
      status: 403, headers: { 'X-Auth-Required': 'true' },
    })))
    try {
      const api = getScopedApi(['/api/demo'])
      for (const method of ['raw', 'get'] as const) {
        await expect(api[method]('/api/demo')).rejects.toMatchObject({ status: 403, body: 'expired' })
      }
      expect(handler).toHaveBeenCalledTimes(2)
      // Callback runs before body consumption, like checkSessionExpired.
      expect(handler.mock.calls[0][0].status).toBe(403)
    } finally { uninstall() }
    await expect(getScopedApi(['/api/demo']).raw('/api/demo')).rejects.toMatchObject({ status: 403 })
    expect(handler).toHaveBeenCalledTimes(2)
  })

  it.each([
    [403, undefined], [403, 'false'], [401, 'true'], [200, 'true'],
  ])('does not report ordinary status %s with expiry header %s', async (status, value) => {
    const handler = vi.fn()
    const uninstall = installSessionExpiryHandler(handler)
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', {
      status, headers: value ? { 'X-Auth-Required': value } : {},
    })))
    try {
      const result = getScopedApi(['/api/demo']).raw('/api/demo')
      if (status >= 400) await expect(result).rejects.toMatchObject({ status })
      else await expect(result).resolves.toBeInstanceOf(Response)
      expect(handler).not.toHaveBeenCalled()
    } finally { uninstall() }
  })
})
