/** While a page load puts its first screen together, only that screen's reads go out. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { READ_GATE_WIDTH, asFirstScreenRead, asFrontRead, gatedRead } from './readGate'
import type { EarlyChat } from './earlyChat'
import { beginFirstScreen, firstScreenOver, noteFirstChatSettled } from '../lib/firstScreen'
import { __setFeaturePreviewLockKnownForTests } from '../utils/editionLocks'
import { SETUP_COMPLETE_KEY } from '../utils/setupComplete'
import { api } from './client'

type W = Window & { __mcFirstChat?: EarlyChat; __mcShortList?: Promise<Response> }
const page = window as W
const never = () => new Promise<Response>(() => {})
let started: string[]
const read = (path: string, signal?: AbortSignal) =>
  gatedRead(path, signal, () => { started.push(path); return never() })

beforeEach(() => {
  started = []
  localStorage.setItem(SETUP_COMPLETE_KEY, '1')
  __setFeaturePreviewLockKnownForTests(true)
  page.__mcShortList = never()
  page.__mcFirstChat = { key: 'chat-1', query: '', answer: never() }
  window.history.replaceState(null, '', '/chat')
  beginFirstScreen()
})
afterEach(() => {
  window.history.replaceState(null, '', '/')
  vi.unstubAllGlobals()
  localStorage.clear()
  delete page.__mcShortList
  delete page.__mcFirstChat
})

describe('the read gate during the first screen', () => {
  it('lets that screen\'s own reads out and keeps every other one back, front reads too', () => {
    void read('/api/skills')
    void asFrontRead(() => read('/api/config/schema'))
    void asFirstScreenRead(() => read('/api/chat/slots/chat-1'))
    expect(started).toEqual(['/api/chat/slots/chat-1'])
  })

  it('a kept read takes no place, so any number of them cannot hold up the chat', () => {
    for (let i = 0; i < 3 * READ_GATE_WIDTH; i++) void read(`/api/x${i}`)
    void asFirstScreenRead(() => read('/api/chat/slots/chat-1'))
    expect(started).toEqual(['/api/chat/slots/chat-1'])
  })

  it('then sends what a person decides on first, the front reads next and the rest last', () => {
    for (const path of ['/api/a', '/api/b', '/api/c']) void read(path)
    void asFrontRead(() => read('/api/front'))
    void read('/api/notifications')
    void read('/api/ask-question/pending')
    noteFirstChatSettled()
    expect(started.slice(0, 3)).toEqual(['/api/notifications', '/api/ask-question/pending', '/api/front'])
    // The gate's own width holds from here on.
    expect(started).toHaveLength(READ_GATE_WIDTH)
    expect(started[3]).toBe('/api/a')
  })

  it('answers a kept read with its own answer', async () => {
    const answer = gatedRead('/api/a', null, async () => new Response('mine'))
    noteFirstChatSettled()
    expect(await (await answer).text()).toBe('mine')
  })

  it('drops a read whose caller gave up while it was kept back', async () => {
    const gaveUp = new AbortController()
    const kept = read('/api/a', gaveUp.signal)
    gaveUp.abort(new Error('left'))
    await expect(kept).rejects.toThrow('left')
    await expect(read('/api/b', gaveUp.signal)).rejects.toThrow('left')
    noteFirstChatSettled()
    expect(started).toEqual([])
  })

  it('ends the first screen when one of its reads is refused for a sign-in', async () => {
    void read('/api/kiro-prerequisite')
    await asFirstScreenRead(() => gatedRead('/api/theme/boot', null, async () => new Response('', { status: 401 })))
    await vi.waitFor(() => expect(firstScreenOver()).toBe(true))
    expect(started).toEqual(['/api/kiro-prerequisite'])
  })
})

describe('the reads the first screen is made of', () => {
  it('are the chat a pane opens, the session list and the workspace\'s look', () => {
    const fetchMock = vi.fn<(url: string) => Promise<Response>>(never)
    vi.stubGlobal('fetch', fetchMock)
    delete page.__mcFirstChat
    void asFrontRead(() => api.chatSlotDetail('chat-2', 100))
    void api.chatShortList()
    void api.themeBoot()
    void api.approvals()
    void api.kirocrewAgents()
    expect(fetchMock.mock.calls.map(call => call[0].split('?')[0])).toEqual([
      '/api/chat/slots/chat-2', '/api/chat/short-list', '/api/theme/boot',
    ])
  })

  it('a chat that cannot be read ends the wait for it', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 500 })))
    delete page.__mcFirstChat
    await expect(api.chatSlotDetail('chat-2', 100)).rejects.toThrow()
    expect(firstScreenOver()).toBe(true)
  })
})
