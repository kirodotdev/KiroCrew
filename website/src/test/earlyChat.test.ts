import { readFileSync } from 'node:fs'
import path from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import { asFrontRead } from '../api/readGate'
import { refreshOnce } from '../api/refreshOnce'
import { spendEarlyChat, type EarlyChat } from '../api/earlyChat'
import { slotSwitchFetchLimit } from '../store/chatSlice'

// The head script in index.html that asks for the open chat beside the session list, and
// the store's own read, which takes that answer.
const html = readFileSync(path.resolve(__dirname, '..', '..', 'index.html'), 'utf8')
const shell = new DOMParser().parseFromString(html, 'text/html')
const raw = Array.from(shell.scripts).find(s => s.textContent?.includes('__mcFirstChat'))?.textContent ?? ''

type W = Window & { __mcFirstChat?: EarlyChat; __mcShortList?: Promise<Response> }
const page = window as W
const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>()
const run = (base = '/') => new Function(raw.replaceAll('%BASE_URL%', base))()
const asked = () => fetchMock.mock.calls.map(call => call[0])
const PAGE = '?limit=100&cursor=1&page_bytes=1&prompt_above=1'
const answer = (body: object, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', ...headers } })
const row = (content: string, mid = 'm1') => ({ role: 'user', content, meta: { mid } })
const CURSOR = { from: 0, since: 0, digest: 'a'.repeat(32) }
/** What the server answers a read that echoes `CURSOR`: the rows from there on. */
const delta = () => ({ total: 1, next_before: 0, delta: { from: 0, since: 0 }, cursor: CURSOR })
const firstPage = (text: string) => ({ messages: [{ role: 'user', content: text, meta: { mid: 'm1' } }], total: 1 })

beforeEach(() => {
  localStorage.clear()
  fetchMock.mockReset().mockImplementation(async () => answer({}))
  vi.stubGlobal('fetch', fetchMock)
})
afterEach(() => {
  vi.unstubAllGlobals()
  delete page.__mcFirstChat
  delete page.__mcShortList
  window.history.replaceState(null, '', '/')
})

describe('index.html early chat', () => {
  it.each([
    ['/', 'chat-1'], ['/chat', 'chat-1'], ['/chat/', 'chat-1'],
    // The address names its chat: that one, whatever this browser showed last.
    ['/chat?sid=chat-2', 'chat-2'], ['/chat/a-title?sid=chat-2#x', 'chat-2'], ['/chat?slot=chat-2', 'chat-2'],
  ])('asks for the chat %s opens, after the list', (address, chat) => {
    localStorage.setItem('mc-active-slot-chat', 'chat-1')
    window.history.replaceState(null, '', address)
    run()
    expect(asked()).toEqual(['/api/chat/short-list', `/api/chat/slots/${chat}${PAGE}`])
    expect(page.__mcFirstChat?.key).toBe(chat)
  })

  it.each([
    // An address that names its chat by a title only the list can resolve.
    '/chat/some-title', '/chat?new=1', '/chat?new=1&sid=chat-2', '/?safe=1', '/chat?safe=1&sid=chat-2',
    '/settings', '/schedule', '/popout/chat?sid=chat-2', '/apps/x',
  ])('asks for no chat at %s', (address) => {
    localStorage.setItem('mc-active-slot-chat', 'chat-1')
    window.history.replaceState(null, '', address)
    run()
    expect(asked().filter(url => url.includes('/slots/'))).toEqual([])
    expect(page.__mcFirstChat).toBeUndefined()
  })

  it('asks for the list alone in a browser that has shown no chat', () => {
    run()
    expect(asked()).toEqual(['/api/chat/short-list'])
  })

  it('names the chat as one path segment, under the mount path', () => {
    window.history.replaceState(null, '', '/proxy/kc/chat')
    localStorage.setItem('mc-active-slot-chat', 'a/../b?c')
    run('/proxy/kc/')
    expect(asked()[1]).toBe(`/proxy/kc/api/chat/slots/a%2F..%2Fb%3Fc${PAGE}`)
  })
})

describe('the store reading a chat asked for early', () => {
  const open = (chat = 'chat-1') => api.chatSlotDetail(chat, slotSwitchFetchLimit({ cached: 0 }))
  const early = (chat = 'chat-1', reply: Promise<Response> = Promise.resolve(answer(firstPage('early'), 200, { etag: 'W/"e"' }))) => {
    page.__mcFirstChat = { key: chat, query: PAGE.slice(1), answer: reply }
  }

  it('asks the question index.html asked, and takes its answer in place of a request', async () => {
    // Both halves of one contract: another query would leave the early answer unused.
    localStorage.setItem('mc-active-slot-chat', 'chat-1')
    run()
    const [, asked1] = asked()
    delete page.__mcFirstChat
    fetchMock.mockClear()
    await open()
    expect(asked()).toEqual([asked1])
    fetchMock.mockClear()
    early()
    expect((await open()).messages[0].content).toBe('early')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('uses it once, and says so once', async () => {
    early()
    await open()
    expect(spendEarlyChat('chat-1')).toBe(true)
    expect(spendEarlyChat('chat-1')).toBe(false)
    await open()
    expect(asked()).toEqual([`/api/chat/slots/chat-1${PAGE}`])
  })

  it('drops the page of a chat that is not the first one opened', async () => {
    early()
    await open('chat-2')
    await open('chat-1')
    expect(asked()).toEqual([`/api/chat/slots/chat-2${PAGE}`, `/api/chat/slots/chat-1${PAGE}`])
    expect(spendEarlyChat('chat-1')).toBe(false)
  })

  it.each([
    ['refused', () => Promise.resolve(answer({ error: 'no' }, 403))],
    ['gone', () => Promise.resolve(answer({ error: 'no' }, 404))],
    ['cut off', () => Promise.reject(new TypeError('Failed to fetch'))],
  ])('asks again when the early request was %s', async (_how, reply) => {
    const failed = reply()
    failed.catch(() => undefined)
    early('chat-1', failed)
    fetchMock.mockImplementation(async () => answer(firstPage('asked again')))
    expect((await open()).messages[0].content).toBe('asked again')
    expect(asked()).toEqual([`/api/chat/slots/chat-1${PAGE}`])
  })

  const refused = () => Promise.resolve(new Response('invalid signature', { status: 403, headers: { 'X-Auth-Required': 'true' } }))

  it('asks again at once when the sign-in was renewed since', async () => {
    fetchMock.mockImplementation(async (url: string) => answer(url.endsWith('/api/auth/refresh') ? {} : firstPage('asked again')))
    early('chat-1', refused())
    await refreshOnce()
    fetchMock.mockClear()
    expect((await open()).messages[0].content).toBe('asked again')
    expect(asked()).toEqual([`/api/chat/slots/chat-1${PAGE}`])
  })

  it('asks again once the sign-in it was asked under is renewed', async () => {
    let renewed!: (reply: Response) => void
    early('chat-1', refused())
    fetchMock.mockImplementation((url: string) => url.endsWith('/api/auth/refresh')
      ? new Promise<Response>(resolve => { renewed = resolve })
      : Promise.resolve(answer(firstPage('asked again'))))
    const opened = open()
    await vi.waitFor(() => expect(asked()).toEqual(['/api/auth/refresh']))
    renewed(answer({}))
    expect((await opened).messages[0].content).toBe('asked again')
    expect(asked().filter(url => url.startsWith('/api/chat/'))).toEqual([`/api/chat/slots/chat-1${PAGE}`])
  })

  it.each([
    ['answers 304', () => new Response(null, { status: 304 }), false],
    ['sends its last row again', () => answer({ ...delta(), messages: [row('early')] }), false],
    ['has a row more', () => answer({ ...delta(), messages: [row('early'), row('new', 'm2')], total: 2 }), true],
    ['changed its last row', () => answer({ ...delta(), messages: [row('early, edited')] }), true],
    ['runs by now', () => answer({ ...delta(), messages: [row('early')], running: true }), true],
  ])('says whether the chat has moved since: it %s', async (_what, reply, moved) => {
    early('chat-1', Promise.resolve(answer({ messages: [row('early')], total: 1, next_before: 0, cursor: CURSOR }, 200, { etag: 'W/"e"' })))
    await open()
    fetchMock.mockImplementation(async () => reply())
    expect(await api.chatSlotMoved('chat-1')).toBe(moved)
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it('counts a chat it holds nothing of as moved, and asks nobody', async () => {
    expect(await api.chatSlotMoved('chat-never-read')).toBe(true)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('starts its own request before the call returns, so it keeps the line of its caller', () => {
    void asFrontRead(() => open())
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
  /** An answer that never comes, or whose body never ends, until its request is stopped. */
  const stalled = (part: 'headers' | 'body') => (_url: string, init?: RequestInit) => {
    const stopped = init?.signal
    const gone = () => stopped?.reason ?? new DOMException('stopped', 'AbortError')
    if (part === 'headers') return new Promise<Response>((_, reject) => stopped?.addEventListener('abort', () => reject(gone())))
    const body = new ReadableStream({ start: c => stopped?.addEventListener('abort', () => c.error(gone())) })
    return Promise.resolve(new Response(body, { headers: { 'content-type': 'application/json' } }))
  }

  it.each(['headers', 'body'] as const)('stops the early request when the read gives up on its %s, and asks nothing more', async (part) => {
    localStorage.setItem('mc-active-slot-chat', 'chat-1')
    fetchMock.mockImplementation(stalled(part))
    run()
    fetchMock.mockClear()
    const gaveUp = new AbortController()
    const opened = api.chatSlotDetail('chat-1', slotSwitchFetchLimit({ cached: 0 }), undefined, gaveUp.signal)
    opened.catch(() => undefined)
    await Promise.resolve()
    gaveUp.abort()
    await expect(opened).rejects.toThrow()
    expect(fetchMock).not.toHaveBeenCalled()
    // The next attempt makes its own request.
    fetchMock.mockImplementation(async () => answer(firstPage('asked again')))
    expect((await open()).messages[0].content).toBe('asked again')
    expect(asked()).toEqual([`/api/chat/slots/chat-1${PAGE}`])
  })

  it('stops an early request at once for a read given up already', async () => {
    const request = new AbortController()
    const stop = vi.fn(() => request.abort())
    const reply = stalled('headers')('', { signal: request.signal })
    page.__mcFirstChat = { key: 'chat-1', query: PAGE.slice(1), answer: reply, stop }
    const gaveUp = new AbortController()
    gaveUp.abort()
    await expect(api.chatSlotDetail('chat-1', slotSwitchFetchLimit({ cached: 0 }), undefined, gaveUp.signal)).rejects.toThrow()
    expect(stop).toHaveBeenCalledTimes(1)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('lets go of the signal once the early page is read', async () => {
    const stop = vi.fn()
    page.__mcFirstChat = { key: 'chat-1', query: PAGE.slice(1), answer: Promise.resolve(answer(firstPage('early'))), stop }
    const later = new AbortController()
    expect((await api.chatSlotDetail('chat-1', slotSwitchFetchLimit({ cached: 0 }), undefined, later.signal)).messages[0].content).toBe('early')
    later.abort()
    expect(stop).not.toHaveBeenCalled()
  })
})
