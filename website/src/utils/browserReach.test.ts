import { afterEach, describe, expect, it, vi } from 'vitest'
import { browserReaches } from './browserReach'

const session = {
  login_id: 'l',
  user_code: '',
  verification_uri_complete: 'https://x.example',
  expires_at: '2099-01-01T00:00:00Z',
  auth_url: 'https://x.example',
  port: 3128,
  reach_url: 'http://localhost:3128/reach-check',
  reach_check: 'value-1',
}

describe('browserReaches', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it.each(['localhost', '127.0.0.1'])('asks the address the gateway names, on %s, with no cookie', async host => {
    const reach_url = `http://${host}:3128/reach-check`
    const fetch = vi.fn(async () => new Response('value-1'))
    vi.stubGlobal('fetch', fetch)
    expect(await browserReaches({ ...session, reach_url })).toBe(true)
    expect(fetch).toHaveBeenCalledWith(
      reach_url,
      expect.objectContaining({ credentials: 'omit', signal: expect.any(AbortSignal) }),
    )
  })

  it.each([
    ['nothing listens there', async () => { throw new TypeError('Failed to fetch') }],
    ['another program answers', async () => new Response('hello')],
    ['the listener does not answer this page', async () => new Response('Not found.', { status: 404 })],
  ])('is false when %s', async (_why, answer) => {
    vi.stubGlobal('fetch', vi.fn(answer))
    expect(await browserReaches(session)).toBe(false)
  })

  it.each([
    ['an empty value', { reach_check: '' }],
    ['a value with no address', { reach_url: undefined }],
    ['an address with no value', { reach_check: undefined }],
  ])('is false on half a question: %s', async (_what, fields) => {
    const fetch = vi.fn(async () => new Response(''))
    vi.stubGlobal('fetch', fetch)
    expect(await browserReaches({ ...session, ...fields })).toBe(false)
    expect(fetch).not.toHaveBeenCalled()
  })

  it('goes on unchecked when the gateway asks nothing', async () => {
    const fetch = vi.fn()
    vi.stubGlobal('fetch', fetch)
    expect(await browserReaches({ ...session, reach_url: undefined, reach_check: undefined })).toBe(true)
    expect(fetch).not.toHaveBeenCalled()
  })

  it('works in a browser without AbortSignal.timeout', async () => {
    vi.stubGlobal('AbortSignal', {})
    vi.stubGlobal('fetch', vi.fn(async () => new Response('value-1')))
    expect(await browserReaches(session)).toBe(true)
  })

  it.each([
    ['the port swallows the request', (signal: AbortSignal) => new Promise<Response>((_, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason))
    })],
    ['the answer never ends', async (signal: AbortSignal) => new Response(new ReadableStream({
      start: body => signal.addEventListener('abort', () => body.error(signal.reason)),
    }))],
  ])('is false after 3 seconds when %s', async (_why, answer) => {
    vi.useFakeTimers()
    vi.stubGlobal('fetch', vi.fn((_url: string, init: RequestInit) => answer(init.signal!)))
    const reached = browserReaches(session)
    await vi.advanceTimersByTimeAsync(3_000)
    expect(await reached).toBe(false)
  })
})
