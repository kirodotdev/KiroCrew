import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'

// After a reconnect the transport sends an older page again, so its 20 s count
// starts over then: a phone that was offline for 15 s still gets its page, and
// the jump waiting on it lands instead of failing at the first deadline.
const TOTAL = 500
const PAGE = 200

const HISTORY = Array.from({ length: TOTAL }, (_, i) => ({
  role: i % 2 === 0 ? 'user' : 'assistant',
  content: `m${i}`,
  ts: new Date(Date.UTC(2026, 0, 1, 0, 0, i)).toISOString(),
}))

/** Answers the older read in flight, as the read the reconnect sent again. */
let answerOlder: (() => void) | null = null

vi.mock('../api/client', () => ({
  api: {
    chatSlotDetail: vi.fn((_slot: string, _limit?: number, before?: number, signal?: AbortSignal) => {
      if (before === undefined) return Promise.resolve({ messages: HISTORY.slice(TOTAL - PAGE), has_more: true, total: TOTAL, next_before: TOTAL - PAGE })
      return new Promise((resolve, reject) => {
        answerOlder = () => resolve({ messages: HISTORY.slice(before - 100, before), has_more: true, total: TOTAL, next_before: before - 100 })
        signal?.addEventListener('abort', () => reject(signal.reason))
      })
    }),
    resumeChatSlot: vi.fn(() => Promise.resolve({ ok: true })),
  },
}))

import chatReducer, { setActiveSlot, loadOlderMessages, loadOlderSlotMessages } from './chatSlice'
import { OLDER_PAGE_DEADLINE_MS } from './chat/paging'
import { holdOlderPageDeadlines, restartOlderPageDeadlines } from '../lib/olderPageDeadlines'
import { landResume } from '../test/resumeLanded'
import { resetScrollQuiet } from '../lib/scrollQuiet'

function makeStore() {
  return configureStore({
    reducer: { chat: chatReducer },
    middleware: (getDefault) => getDefault({ serializableCheck: false, immutableCheck: false }),
  })
}

function resumed(store: ReturnType<typeof makeStore>, key = 'A') {
  store.dispatch(setActiveSlot(key))
  landResume(store, { ok: true, key, nextBefore: TOTAL - PAGE, messages: HISTORY.slice(TOTAL - PAGE), hasMore: true, total: TOTAL }, 'req-resume', { key, title: key })
}

beforeEach(() => {
  answerOlder = null
  restartOlderPageDeadlines()
  resetScrollQuiet()
  vi.useFakeTimers()
})
afterEach(() => { vi.useRealTimers() })

describe('an older page across a reconnect', () => {
  it('gets a full deadline again from the reconnect, and lands once', async () => {
    const store = makeStore()
    resumed(store)
    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(15_000)
    restartOlderPageDeadlines()
    // Past the first deadline: still loading, not failed.
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 1)
    expect(store.getState().chat.loadingOlder).toBe(true)
    expect(store.getState().chat.slotOlderError).toBe(false)
    answerOlder?.()
    const action = await p
    expect(action.type).toBe(loadOlderMessages.fulfilled.type)
    const shown = store.getState().chat.messages.map(m => m.content)
    expect(shown.filter(c => c === `m${TOTAL - PAGE - 1}`)).toHaveLength(1)
    expect(shown).toHaveLength(PAGE + 100)
  })

  it('still fails a page that stays stuck a full deadline after the reconnect', async () => {
    const store = makeStore()
    resumed(store)
    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(15_000)
    restartOlderPageDeadlines()
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS)
    const action = await p
    expect(action.type).toBe(loadOlderMessages.rejected.type)
    expect(store.getState().chat.slotOlderError).toBe(true)
  })

  it('does not fail while the gateway is offline, then fails a full deadline after it is back', async () => {
    const store = makeStore()
    resumed(store)
    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(1_000)
    holdOlderPageDeadlines()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(store.getState().chat.loadingOlder).toBe(true)
    restartOlderPageDeadlines()
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 1)
    expect(store.getState().chat.loadingOlder).toBe(true)
    await vi.advanceTimersByTimeAsync(1)
    expect((await p).type).toBe(loadOlderMessages.rejected.type)
  })

  it('a page asked for while the gateway is offline starts its count once it is back', async () => {
    const store = makeStore()
    resumed(store)
    holdOlderPageDeadlines()
    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(30_000)
    expect(store.getState().chat.loadingOlder).toBe(true)
    restartOlderPageDeadlines()
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS)
    expect((await p).type).toBe(loadOlderMessages.rejected.type)
  })

  it("gives a background pane's page the same fresh deadline", async () => {
    const store = makeStore()
    resumed(store, 'A')
    store.dispatch({ type: 'chat/hydrateSlotMessages', payload: { slot: 'P', messages: HISTORY.slice(TOTAL - 50), hasMore: true, bounded: true, total: TOTAL, nextBefore: TOTAL - 50 } })
    const p = store.dispatch(loadOlderSlotMessages('P'))
    await vi.advanceTimersByTimeAsync(15_000)
    restartOlderPageDeadlines()
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 1)
    answerOlder?.()
    const action = await p
    expect(action.type).toBe(loadOlderSlotMessages.fulfilled.type)
  })
})
