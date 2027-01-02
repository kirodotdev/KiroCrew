/**
 * A chat the gateway is still rebuilding after a start is asked for again, not
 * reported as gone or failed.
 *
 * The gateway answers `409 session_loading`: the chat exists and nothing was done.
 * Time moves only by fake timers.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from './client'
import { fetchFileDiffSummary } from './fileDiff'
import { pinsApi } from './pins'
import { FRONT_READ_GATE_WIDTH, READ_GATE_WIDTH, asFrontRead } from './readGate'
import { SESSION_LOADING_WAIT_MS } from './sessionLoading'
import { threadsApi } from './threads'
import { getTransportOutage } from './transportHealth'
import { closeWorkerCount } from '../lib/closeConfirmPrompt'
import { fetchFileRead } from '../utils/fileReadQuery'
import { createTestStore } from '../test/helpers'
import { switchSlot } from '../store/chatSlice'
import { sseSlots, sseSlotsPartial, sseSlotsRestoring } from '../store/dashboardSlice'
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

describe('a read the gateway holds for chats that are still loading', () => {
  // `dashboard/tab_waits.py`: a chat in the path or in `?slot=`, and what needs every chat.
  const reads: Array<[string, (signal?: AbortSignal) => Promise<unknown>]> = [
    ['an older page', signal => api.chatSlotDetail('chat-1', 50, 100, signal)],
    ['a scan page', () => api.chatSlotPage('chat-1', 50)],
    ['the summary', signal => api.sessionSummary('chat-1', signal)],
    ['the dashboard card', signal => api.dashboardCard('chat-1', signal)],
    ['the dashboard', signal => api.sessionDashboard('chat-1', '', false, signal)],
    ['the pinned memories', signal => api.chatPinnedMemory('chat-1', signal)],
    ['the history search', signal => api.chatHistorySearch('chat-1', { q: 'x' }, signal)],
    ['the history counts', signal => api.chatHistoryCounts('chat-1', { q: 'x' }, signal)],
    ['the rows around a hit', signal => api.chatHistoryAround('chat-1', 0, 9, signal)],
    ['the sent prompts', signal => api.chatHistoryPrompts('chat-1', undefined, signal)],
    ['the source links', signal => api.chatSlotSourceLinks('chat-1', signal)],
    ['the side conversation', () => api.sideState('chat-1')],
    ['the composer choices', signal => api.chatSlotSelectionCapabilities('chat-1', signal)],
    ['the steering files', signal => api.chatSlotSteering('chat-1', signal)],
    ['the compact threshold', signal => api.chatSlotAutocompact('chat-1', signal)],
    ['the turn limit', signal => api.chatSlotTurnTimeout('chat-1', signal)],
    ['the environment', signal => api.chatSlotEnvironment('chat-1', signal)],
    ['the environment\'s health', signal => api.chatSlotEnvironmentHealth('chat-1', signal)],
    ['the environment\'s files', signal => api.chatSlotEnvironmentList('chat-1', '.', signal)],
    ['a file of the environment', signal => api.chatSlotEnvironmentRead('chat-1', 'a', signal)],
    ['the environment\'s changes', signal => api.chatSlotEnvironmentGit('chat-1', 'git_status', undefined, undefined, signal)],
    ['the background tasks', signal => api.backgroundTasks('chat-1', signal)],
    ['the pins', signal => pinsApi.list('chat-1', signal)],
    ['the threads', signal => threadsApi.summary('chat-1', signal)],
    ['a thread', signal => threadsApi.detail('chat-1', 'm1', signal)],
    ['the repositories', signal => api.projectGitRepos('chat-1', signal)],
    ['the edited files', () => api.sessionFiles('chat-1')],
    ['a file\'s diff', signal => fetchFileDiffSummary({ path: '/a', base: 'snapshot', slot: 'chat-1' }, signal)],
    ['a file opened from the chat', signal => fetchFileRead('/a', signal, 'chat-1')],
    ['the recordings', signal => api.browserLiveRecordings('chat-1', signal)],
    ['a conductor\'s workers', signal => api.crewWorkers('chat-1', undefined, signal)],
    ['a worker\'s recap', signal => api.crewWorkerRecap('chat-1', 'chat-2', signal)],
    ['the timeline', () => api.crewTimeline('chat-1')],
    ['the board', signal => api.crewBoard('chat-1', signal)],
    ['the worker guidance', signal => api.workerGuidance('chat-1', signal)],
    ['a connected crew\'s chat', signal => api.crewPeerGet('remote', 'api/chat/slots/chat-1', signal)],
    ['the chats that follow the default', () => api.chatSlotsFollowDefaultCount()],
  ]

  it.each(reads)('%s is asked for again until they are back', async (_name, read) => {
    const asked: string[] = []
    let left = 2
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      asked.push(`${init?.method ?? 'GET'} ${url}`)
      left -= 1
      return left < 0 ? json(200, { ok: true }) : loading()
    }))
    const answer = read()
    await vi.runAllTimersAsync()
    await expect(answer).resolves.toBeDefined()
    expect(asked).toHaveLength(3)
    expect(new Set(asked).size).toBe(1)
  })

  it.each(reads.filter(([, read]) => read.length > 0))('%s is not asked for again once its reader is gone', async (_name, read) => {
    const asked = vi.fn(async () => loading())
    vi.stubGlobal('fetch', asked)
    const reader = new AbortController()
    void read(reader.signal).catch(() => undefined)
    await vi.advanceTimersByTimeAsync(0)
    reader.abort()
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS)
    expect(asked).toHaveBeenCalledTimes(1)
  })

  it('is asked for once where the caller does without it', async () => {
    const asked = vi.fn(async () => loading())
    vi.stubGlobal('fetch', asked)
    await expect(closeWorkerCount('chat-1')).resolves.toBeNull()
    expect(asked).toHaveBeenCalledTimes(1)
  })

  it('ends an outage with its first answer, so the other reads go out meanwhile', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('', { status: 502 })))
    await api.sessionSummary('chat-1').catch(() => undefined)
    expect(getTransportOutage()).not.toBeNull()
    await vi.advanceTimersByTimeAsync(2_000)
    vi.stubGlobal('fetch', vi.fn(async () => loading()))
    const read = api.sessionSummary('chat-1').catch(() => undefined)
    await vi.advanceTimersByTimeAsync(0)
    expect(getTransportOutage()).toBeNull()
    await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS + 5_000)
    await read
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

  it('gives its place in the read line back once another chat is opened', async () => {
    const held = Array.from({ length: FRONT_READ_GATE_WIDTH }, (_, i) => `held-${i}`)
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => (held.some(key => String(url).includes(key))
      ? new Promise<Response>((_, reject) => { init?.signal?.addEventListener('abort', () => reject(init.signal?.reason)) })
      : Promise.resolve(page()))))
    const store = createTestStore()
    store.dispatch(sseSlots([...held, 'chat-1'].map(slot)))
    store.dispatch(sseSlotsPartial(true))
    store.dispatch(sseSlotsRestoring([1, 6]))
    const left = held.map(key => store.dispatch(switchSlot({ key, announceOnMissing: true, gesture: true })))
    await vi.advanceTimersByTimeAsync(0)
    await store.dispatch(switchSlot({ key: 'chat-1', announceOnMissing: true, gesture: true }))
    expect(store.getState().chat).toMatchObject({ activeSlot: 'chat-1', slotLoading: false, switchSlotGone: null })
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['hello'])
    // Replaced, not failed: whoever waits for one of them is told nothing went wrong.
    expect((await Promise.all(left)).map(result => result.type)).toEqual(held.map(() => switchSlot.fulfilled.type))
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
