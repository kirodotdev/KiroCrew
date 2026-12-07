import { afterEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { captureUrlToken, hasUrlToken, takeUrlToken } from './urlToken'

function fakeWindow(href: string) {
  const calls: string[] = []
  const win = {
    location: { href } as Location,
    history: { state: { k: 1 }, replaceState: (_s: unknown, _t: string, url: string) => { calls.push(url) } } as unknown as History,
  }
  return { win, calls }
}

/** A token whose payload carries *claims*, the shape the channel redirect issues. */
const tokenFor = (claims: Record<string, unknown>) =>
  `${btoa(JSON.stringify(claims)).replace(/\+/g, '-').replace(/\//g, '_')}.sig`

const LINK = tokenFor({ prompt: 'look into this', channel: 'C1', thread_ts: '1.2' })

afterEach(() => { void takeUrlToken() })

describe('captureUrlToken', () => {
  it('strips only the token from the address before anything renders, and keeps it for one read', async () => {
    const { win, calls } = fakeWindow(`http://localhost:5476/chat?sid=chat-1&token=${LINK}#x`)
    captureUrlToken(win, async () => true)
    expect(calls).toEqual(['/chat?sid=chat-1#x'])
    expect(hasUrlToken()).toBe(true)
    await expect(takeUrlToken()).resolves.toBe(LINK)
    expect(hasUrlToken()).toBe(false)
    await expect(takeUrlToken()).resolves.toBeNull()
  })

  it('asks the gateway about this exact token at capture, before anything takes it', async () => {
    const confirm = vi.fn(async () => true)
    captureUrlToken(fakeWindow(`http://localhost:5476/chat?token=${LINK}`).win, confirm)
    await vi.waitFor(() => expect(confirm).toHaveBeenCalledTimes(1))
    expect(confirm).toHaveBeenCalledWith(LINK)
    expect(hasUrlToken()).toBe(true)
  })

  it.each([
    ['refuses it (a forged or expired token)', async () => false],
    ['cannot be reached', async () => { throw new TypeError('Failed to fetch') }],
  ])('strips but drops a token when the gateway %s, so none of its claims are read', async (_label, confirm) => {
    const { win, calls } = fakeWindow(`http://localhost:5476/chat?sid=chat-1&token=${LINK}`)
    captureUrlToken(win, confirm)
    expect(calls).toEqual(['/chat?sid=chat-1'])
    await expect(takeUrlToken()).resolves.toBeNull()
  })

  it('does not ask about a token that carries nothing the chat page acts on', async () => {
    const confirm = vi.fn(async () => true)
    captureUrlToken(fakeWindow('http://localhost:5476/?token=abc.def').win, confirm)
    expect(hasUrlToken()).toBe(true)
    await expect(takeUrlToken()).resolves.toBeNull()
    expect(confirm).not.toHaveBeenCalled()
  })

  it('leaves an address without a token alone', () => {
    const { win, calls } = fakeWindow('http://localhost:5476/chat?sid=chat-1')
    captureUrlToken(win)
    expect(calls).toEqual([])
    expect(hasUrlToken()).toBe(false)
  })

  it('strips an empty token without keeping one', () => {
    const { win, calls } = fakeWindow('http://localhost:5476/?token=')
    captureUrlToken(win)
    expect(calls).toEqual(['/'])
    expect(hasUrlToken()).toBe(false)
  })

  it('runs in boot before the first render, so no screen ever shows the token', () => {
    const main = readFileSync(resolve(__dirname, '../main.tsx'), 'utf8')
    const boot = main.slice(main.indexOf('function boot('))
    expect(boot.indexOf('captureUrlToken()')).toBeGreaterThan(-1)
    expect(boot.indexOf('captureUrlToken()')).toBeLessThan(boot.indexOf('createRoot('))
  })
})

describe('the default confirmation', () => {
  it('asks /api/auth/me with the token and trusts only token_accepted', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ user_id: 'u', token_accepted: false }), { status: 200 }))
    vi.stubGlobal('fetch', fetchMock)
    try {
      captureUrlToken(fakeWindow(`http://localhost:5476/chat?token=${LINK}`).win)
      // A 200 on the session cookie alone is not the token being accepted.
      await expect(takeUrlToken()).resolves.toBeNull()
      expect(fetchMock).toHaveBeenCalledWith('/api/auth/me?token=' + encodeURIComponent(LINK), { credentials: 'include' })

      fetchMock.mockImplementationOnce(async () => new Response(JSON.stringify({ user_id: 'u', token_accepted: true }), { status: 200 }))
      captureUrlToken(fakeWindow(`http://localhost:5476/chat?token=${LINK}`).win)
      await expect(takeUrlToken()).resolves.toBe(LINK)
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
