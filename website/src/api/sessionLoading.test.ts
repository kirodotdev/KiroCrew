/**
 * A chat the gateway is still rebuilding after a start is asked for again, not
 * reported as gone or failed.
 *
 * The gateway answers `409 session_loading`: the chat exists and nothing was done.
 * Time moves only by fake timers.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from './client'
import { READ_GATE_WIDTH, asFrontRead } from './readGate'
import { SESSION_LOADING_WAIT_MS } from './sessionLoading'
import { createTestStore } from '../test/helpers'
import { switchSlot } from '../store/chatSlice'
import { sseSlots } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const loading = () => json(409, { error: 'Session is still loading', code: 'session_loading' })
const page = () => json(200, { key: 'chat-1', messages: [{ role: 'user', content: 'hello', ts: '1', cls: '', meta: { mid: 'm1' } }], total: 1, has_more: false })

/** What comes next as the answer to a read of the chat, or of a crew's list; the last one repeats. */
let answers: Array<() => Response> = []
let reads = 0

beforeEach(() => {
  answers = []
  reads = 0
  vi.useFakeTimers()
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    // The background reads that take the ordinary places never answer.
    if (String(url).includes('/crew-workers')) return new Promise<Response>(() => {})
    const asked = ['/api/chat/slots/chat-1?', '/api/instances/remote/proxy/api/chat/slots?'].some(start => String(url).startsWith(start))
    if ((init?.method ?? 'GET').toUpperCase() !== 'GET' || !asked) return json(200, {})
    reads += 1
    return (answers.length > 1 ? answers.shift()! : answers[0])()
  }))
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('a read of a connected crew that still loads its chats', () => {
  it('is asked for again until the crew has them back', async () => {
    answers = [loading, () => json(200, [{ key: 'chat-1' }])]
    const read = api.crewPeerGet('remote', 'api/chat/slots?crew=all')
    await vi.runAllTimersAsync()
    await expect(read).resolves.toEqual([{ key: 'chat-1' }])
    expect(reads).toBe(2)
  })
})

describe('a page of a chat that is still loading', () => {
  it('is asked for again until the chat is back', async () => {
    answers = [loading, loading, page]
    const read = api.chatSlotDetail('chat-1', 50)
    await vi.runAllTimersAsync()
    await expect(read).resolves.toMatchObject({ total: 1 })
    expect(reads).toBe(3)
  })

  it('is asked for again at the front of the read line when a person waits on it', async () => {
    answers = [loading, page]
    const read = asFrontRead(() => api.chatSlotDetail('chat-1', 50))
    await vi.advanceTimersByTimeAsync(0)
    for (let i = 0; i < READ_GATE_WIDTH; i++) void api.crewWorkers(`root-${i}`).catch(() => undefined)
    await vi.advanceTimersByTimeAsync(5_000)
    await expect(read).resolves.toMatchObject({ total: 1 })
  })

  it('fails with the gateway\'s own refusal once the wait is used up', async () => {
    answers = [loading]
    const read = api.chatSlotDetail('chat-1', 50).then(() => 'read', (e: { status?: number; message: string }) => [e.status, e.message])
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS - 1)
    const before = reads
    await vi.advanceTimersByTimeAsync(5_000)
    await expect(read).resolves.toEqual([409, 'Session is still loading'])
    // A pause between asks, not one ask after another.
    expect(before).toBeLessThan(25)
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS)
    expect(reads).toBeLessThanOrEqual(before + 1)
  })

  it('stops when its reader goes away', async () => {
    answers = [loading]
    const gone = new AbortController()
    const read = api.chatSlotDetail('chat-1', 50, undefined, gone.signal).catch((e: { status?: number }) => e.status)
    await vi.advanceTimersByTimeAsync(0)
    gone.abort()
    await expect(read).resolves.toBe(409)
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS)
    expect(reads).toBe(1)
  })

  it('leaves every other refusal alone', async () => {
    for (const refusal of [() => json(404, { error: 'Not found', code: 'slot_not_found' }), () => json(409, { error: 'busy', code: 'config_busy' })]) {
      reads = 0
      answers = [refusal]
      await expect(api.chatSlotDetail('chat-1', 50)).rejects.toMatchObject({ status: refusal().status })
      expect(reads).toBe(1)
    }
  })
})

describe('a click on a chat that is still loading', () => {
  const slot = (key: string): ChatSlot => ({ key, title: key, messages: 1, running: false, mode: '', created: '', last_ts: '' })
  const openChats = () => {
    const store = createTestStore()
    store.dispatch(sseSlots([slot('chat-0'), slot('chat-1')]))
    return store
  }

  it('keeps the row, the title and the skeleton until the text is there', async () => {
    answers = [loading, loading, page]
    const store = openChats()
    const opened = store.dispatch(switchSlot({ key: 'chat-1', announceOnMissing: true, gesture: true }))
    await vi.advanceTimersByTimeAsync(600)
    expect(reads).toBe(2)
    expect(store.getState().chat).toMatchObject({ activeSlot: 'chat-1', slotLoading: true, switchSlotGone: null })
    expect(store.getState().dashboard.slots.map(s => s.key)).toEqual(['chat-0', 'chat-1'])

    await vi.runAllTimersAsync()
    await opened
    expect(store.getState().chat).toMatchObject({ activeSlot: 'chat-1', slotLoading: false, switchSlotGone: null })
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['hello'])
  })

  it('says the open failed, and still keeps the row, when the chat never comes back', async () => {
    answers = [loading]
    const store = openChats()
    const opened = store.dispatch(switchSlot({ key: 'chat-1', announceOnMissing: true, gesture: true }))
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS + 10_000)
    await opened
    expect(store.getState().chat.switchSlotGone).toMatchObject({ kind: 'failed', key: 'chat-1', reason: 'Session is still loading' })
    expect(store.getState().dashboard.slots.map(s => s.key)).toEqual(['chat-0', 'chat-1'])
  })
})

describe('a press on chats that are still loading', () => {
  // Each names one chat or acts on every chat, and the gateway holds both kinds.
  const presses: Array<[string, () => Promise<unknown>]> = [
    ['Resume', () => api.continueSlot('chat-1')],
    ['Resume N sessions', () => api.chatSlotsResumeAll(false, ['chat-1'])],
    ['a click in Older Sessions', () => api.resumeChatSlot('chat-1')],
    ['Close', () => api.deleteChatSlot('chat-1')],
    ['Delete all', () => api.clearSessions(true)],
    ['delete a folder', () => api.deleteChatFolder('f1')],
    ['delete a Bot', () => api.deleteKirocrewAgent('scout')],
    ['a change to a Bot', () => api.updateKirocrewAgent('scout', { starred: true })],
    ['a click on a Bot', () => api.memberThread('scout')],
    ['a job\'s result', () => api.cronToChat('j1')],
  ]

  it.each(presses)('%s is asked again and then done once', async (_name, press) => {
    const sent: string[] = []
    let left = 2
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      sent.push(`${init?.method} ${url}`)
      left -= 1
      return left < 0 ? json(200, { ok: true }) : loading()
    }))
    const done = press()
    await vi.runAllTimersAsync()
    await expect(done).resolves.toMatchObject({ ok: true })
    expect(sent).toHaveLength(3)
    expect(new Set(sent).size).toBe(1)
  })

  it.each(presses)('%s fails once one wait is used up', async (_name, press) => {
    vi.stubGlobal('fetch', vi.fn(async () => loading()))
    const said = press().then(() => 'done', (e: { status?: number }) => e.status)
    let answer: unknown = 'still asking'
    void said.then(value => { answer = value })
    // The last ask may start just before the end, after a pause of at most four seconds.
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS + 5_000)
    expect(answer).toBe(409)
  })

  // Said again later, it would land on top of the one the person picked meanwhile.
  it.each([
    ['an approval mode', () => api.chatMode('trust', 'chat-1')],
    ['an approval mode for the open chats', () => api.chatAllChatsMode('trust', '')],
    ['the answer to a worker\'s approval', () => api.crewWorkerApprove('chat-1', 'chat-2', 'approve', 'r1', 'm1')],
    ['a Bot\'s approval mode', () => api.updateKirocrewAgent('scout', { approval_mode: 'trust', expected_approval_mode: '' })],
    ['the approval mode of a Bot whose name needs the body', () => api.updateKirocrewAgent('my scout', { approval_mode: 'trust' })],
  ])('%s is never asked again', async (_name, press) => {
    const asked = vi.fn(async () => loading())
    vi.stubGlobal('fetch', asked)
    const done = expect(press()).rejects.toMatchObject({ status: 409 })
    await vi.runAllTimersAsync()
    await done
    expect(asked).toHaveBeenCalledTimes(1)
  })
})
