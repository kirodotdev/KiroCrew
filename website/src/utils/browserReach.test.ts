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
  afterEach(() => vi.unstubAllGlobals())

  it('asks the address the gateway names, with no cookie', async () => {
    const fetch = vi.fn(async () => new Response('value-1'))
    vi.stubGlobal('fetch', fetch)
    expect(await browserReaches(session)).toBe(true)
    expect(fetch).toHaveBeenCalledWith(
      'http://localhost:3128/reach-check',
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

  it('is false without a value to compare', async () => {
    const fetch = vi.fn(async () => new Response(''))
    vi.stubGlobal('fetch', fetch)
    expect(await browserReaches({ ...session, reach_check: '' })).toBe(false)
    expect(fetch).not.toHaveBeenCalled()
  })
})
