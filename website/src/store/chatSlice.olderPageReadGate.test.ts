/**
 * An older-history page is a read the person waits on: it goes ahead of the
 * background re-reads at the read gate, and it has one deadline, fixed when it is
 * asked for. The wait in line and the request share it, and nothing moves it: not
 * the line, not a reconnect, not the read sent again after one.
 *
 * Before this, four slow background reads (worker lists, the board) held every
 * place at the gate, the page waited behind them and failed without ever leaving
 * the browser: "Could not load earlier messages" on a gateway that would have
 * answered it at once.
 *
 * The line is forced full by holding a read open in every place; time moves only by fake
 * timers. Nothing waits on real time.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import { FRONT_READ_GATE_WIDTH, READ_GATE_WIDTH, __resetReadGateForTests, asFrontRead } from '../api/readGate'
import { resendReadsAfterReconnect } from '../api/readResend'
import chatReducer, { setActiveSlot, loadOlderMessages, loadOlderSlotMessages, abortActiveOlderFetch } from './chatSlice'
import { OLDER_PAGE_DEADLINE_MS } from './chat/paging'
import { createTestStore } from '../test/helpers'
import { sseConnected, sseDisconnected } from './dashboardSlice'
import { landResume } from '../test/resumeLanded'

interface Call { url: string; answer: (r: Response) => void }
let calls: Call[] = []

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
const page = (nextBefore: number) => json({ messages: [{ role: 'user', content: 'older', ts: '2026-01-01T00:00:00Z' }], has_more: nextBefore > 0, next_before: nextBefore, total: 500 })
const isOlderPage = (c: Call, slot: string) => c.url.startsWith(`/api/chat/slots/${slot}?`) && c.url.includes('before=')
const isWorkerList = (c: Call) => c.url.includes('/crew-workers')

beforeEach(() => {
  calls = []
  __resetReadGateForTests()
  vi.useFakeTimers()
  // Like fetch(): an aborted request rejects with the signal's reason.
  vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => new Promise<Response>((answer, fail) => {
    calls.push({ url: String(url), answer })
    init?.signal?.addEventListener('abort', () => fail(init.signal?.reason), { once: true })
  })))
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function resumedStore() {
  const store = createTestStore()
  store.dispatch(setActiveSlot('A'))
  landResume(store, { ok: true, key: 'A', nextBefore: 400, messages: [{ role: 'user', content: 'x', ts: '2026-01-01T00:00:00Z' }], hasMore: true, total: 500 }, 'req', { key: 'A', title: 'A' })
  return store
}

/** Every place held by a slow background read, the one kept for a front read
 *  included, and `queued` more waiting behind them. */
function fillGate(queued: number) {
  const lists = Array.from({ length: READ_GATE_WIDTH + queued }, (_, i) => api.crewWorkers(`root-${i}`).catch(() => undefined))
  void asFrontRead(() => api.crewWorkers('front').catch(() => undefined))
  expect(calls.length).toBe(FRONT_READ_GATE_WIDTH)
  return lists
}

/** The socket drops and comes back 1 s later, the way the socket layer reports it:
 *  offline, then every read without an answer sent again, then connected. */
async function reconnect(store: ReturnType<typeof createTestStore>) {
  store.dispatch(sseDisconnected())
  await vi.advanceTimersByTimeAsync(1_000)
  resendReadsAfterReconnect()
  store.dispatch(sseConnected())
}

describe('older-history page at the read gate', () => {
  it('fails with Retry exactly at the deadline when the line never moves', async () => {
    const store = resumedStore()
    fillGate(0)

    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 1)
    expect(store.getState().chat.slotOlderError).toBe(false)
    expect(store.getState().chat.loadingOlder).toBe(true)

    await vi.advanceTimersByTimeAsync(1)
    await p
    expect(calls.some(c => isOlderPage(c, 'A'))).toBe(false)
    expect(store.getState().chat.slotOlderError).toBe(true)
    expect(store.getState().chat.loadingOlder).toBe(false)

    // The page left the line: a freed place goes to nobody waiting.
    calls[0].answer(json({ workers: [] }))
    await vi.advanceTimersByTimeAsync(0)
    expect(calls.length).toBe(FRONT_READ_GATE_WIDTH)
  })

  it('still fails exactly at the deadline when the socket reconnects every 5 s', async () => {
    const store = resumedStore()
    fillGate(0)

    const p = store.dispatch(loadOlderMessages())
    let at = 0
    while (at + 5_000 < OLDER_PAGE_DEADLINE_MS) {
      await vi.advanceTimersByTimeAsync(4_000)
      await reconnect(store)
      at += 5_000
    }
    // The background reads were sent again, and still hold every place.
    expect(calls.length).toBeGreaterThan(FRONT_READ_GATE_WIDTH)
    expect(calls.some(c => isOlderPage(c, 'A'))).toBe(false)
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - at - 1)
    expect(store.getState().chat.slotOlderError).toBe(false)

    await vi.advanceTimersByTimeAsync(1)
    await p
    expect(store.getState().chat.slotOlderError).toBe(true)
    expect(store.getState().chat.loadingOlder).toBe(false)
  })

  it('goes out ahead of queued background reads when a place frees after 25 s, and lands', async () => {
    const store = resumedStore()
    fillGate(2)

    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(25_000)
    expect(calls.some(c => isOlderPage(c, 'A'))).toBe(false)
    expect(store.getState().chat.slotOlderError).toBe(false)

    // One background read finishes: the page takes its place, not root-4.
    calls[0].answer(json({ workers: [] }))
    await vi.advanceTimersByTimeAsync(0)
    expect(calls.length).toBe(FRONT_READ_GATE_WIDTH + 1)
    expect(isOlderPage(calls.at(-1)!, 'A')).toBe(true)

    calls.at(-1)!.answer(page(300))
    await vi.advanceTimersByTimeAsync(1_000)
    await p
    expect(store.getState().chat.slotOlderError).toBe(false)
    expect(store.getState().chat.slotOldestIndex).toBe(300)
  })

  it('a page sent late gets only what is left of its deadline', async () => {
    const store = resumedStore()
    fillGate(0)

    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(25_000)
    calls[0].answer(json({ workers: [] }))
    await vi.advanceTimersByTimeAsync(0)
    expect(isOlderPage(calls.at(-1)!, 'A')).toBe(true)

    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 25_000 - 1)
    expect(store.getState().chat.slotOlderError).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    await p
    expect(store.getState().chat.slotOlderError).toBe(true)
  })

  it('fails at the deadline once it is sent and its own request never answers', async () => {
    const store = resumedStore()

    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(0)
    expect(calls.filter(c => isOlderPage(c, 'A'))).toHaveLength(1)

    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 1)
    expect(store.getState().chat.slotOlderError).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    await p
    expect(store.getState().chat.slotOlderError).toBe(true)
  })

  it('leaves background polling running: the reads queued behind the page still go out and land', async () => {
    const store = resumedStore()
    const lists = fillGate(2)

    const p = store.dispatch(loadOlderMessages())
    for (let i = 0; i < FRONT_READ_GATE_WIDTH; i++) calls[i].answer(json({ workers: [] }))
    await vi.advanceTimersByTimeAsync(0)
    // The page went first, then both queued worker lists.
    const sentAfterFill = calls.slice(FRONT_READ_GATE_WIDTH)
    expect(isOlderPage(sentAfterFill[0], 'A')).toBe(true)
    expect(sentAfterFill.slice(1).filter(isWorkerList).map(c => c.url)).toEqual([
      '/api/chat/slots/root-4/crew-workers',
      '/api/chat/slots/root-5/crew-workers',
    ])

    sentAfterFill[0].answer(page(300))
    for (const c of sentAfterFill.slice(1)) c.answer(json({ workers: [] }))
    await vi.advanceTimersByTimeAsync(1_000)
    await p
    await Promise.all(lists)
    expect(store.getState().chat.slotOlderError).toBe(false)
  })

  describe("a background pane's older page", () => {
    const paneStore = () => {
      const base = chatReducer(undefined, { type: '@@init' })
      return createTestStore({ chat: { ...base, activeSlot: 'A', slotPaneHasMore: { B: true }, slotPaneNextBefore: { B: 50 } } })
    }

    it('goes ahead too and lands when a place frees after 25 s', async () => {
      const store = paneStore()
      fillGate(1)

      const p = store.dispatch(loadOlderSlotMessages('B'))
      await vi.advanceTimersByTimeAsync(25_000)
      expect(calls.some(c => isOlderPage(c, 'B'))).toBe(false)

      calls[0].answer(json({ workers: [] }))
      await vi.advanceTimersByTimeAsync(0)
      expect(isOlderPage(calls.at(-1)!, 'B')).toBe(true)
      calls.at(-1)!.answer(page(0))
      await vi.advanceTimersByTimeAsync(0)
      const result = await p
      expect(result.meta.requestStatus).toBe('fulfilled')
    })

    it('fails exactly at the deadline when the line never moves, reconnects or not', async () => {
      const store = paneStore()
      fillGate(0)

      const p = store.dispatch(loadOlderSlotMessages('B'))
      await vi.advanceTimersByTimeAsync(4_000)
      await reconnect(store)
      await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 5_000 - 1)
      expect(store.getState().chat.slotPaneOlderError?.B).toBeFalsy()

      await vi.advanceTimersByTimeAsync(1)
      const result = await p
      expect(result.meta.requestStatus).toBe('rejected')
      expect(calls.some(c => isOlderPage(c, 'B'))).toBe(false)
    })
  })
})

describe('older-history page whose headers arrive and whose body stalls', () => {
  /** Answer the call with headers at once and a body that never finishes. On
   *  abort the body read rejects with a plain AbortError and no reason, as
   *  Chromium's does once the body has started. */
  function stallBody(call: Call, signal: AbortSignal | null | undefined) {
    let fail!: (e: unknown) => void
    const body = new ReadableStream<Uint8Array>({ start(c) { fail = e => c.error(e) } })
    signal?.addEventListener('abort', () => fail(new DOMException('The user aborted a request.', 'AbortError')), { once: true })
    call.answer(new Response(body, { status: 200, headers: { 'Content-Type': 'application/json' } }))
  }
  let signals: Array<AbortSignal | null | undefined> = []
  beforeEach(() => {
    signals = []
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => new Promise<Response>((answer) => {
      calls.push({ url: String(url), answer })
      signals.push(init?.signal)
    })))
  })

  it('fails with Retry exactly at the deadline', async () => {
    const store = resumedStore()

    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(0)
    const at = calls.findIndex(c => isOlderPage(c, 'A'))
    expect(at).toBeGreaterThanOrEqual(0)
    stallBody(calls[at], signals[at])

    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 1)
    expect(store.getState().chat.slotOlderError).toBe(false)
    expect(store.getState().chat.loadingOlder).toBe(true)
    await vi.advanceTimersByTimeAsync(1)
    const action = await p
    expect(action.type).toBe(loadOlderMessages.rejected.type)
    expect(action.payload).toEqual({ slot: 'A' })
    expect(store.getState().chat.slotOlderError).toBe(true)
    expect(store.getState().chat.loadingOlder).toBe(false)
  })

  it('stays silent when a newer request replaces it, before and after the deadline', async () => {
    const store = resumedStore()

    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(0)
    const at = calls.findIndex(c => isOlderPage(c, 'A'))
    stallBody(calls[at], signals[at])
    await vi.advanceTimersByTimeAsync(5_000)

    abortActiveOlderFetch()
    const action = await p
    expect(action.type).toBe(loadOlderMessages.rejected.type)
    expect(action.payload).toBeUndefined()
    expect(store.getState().chat.slotOlderError).toBe(false)
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS)
    expect(store.getState().chat.slotOlderError).toBe(false)
  })
})
