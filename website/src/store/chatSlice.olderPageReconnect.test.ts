import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'

// An older page has one deadline, fixed when it is asked for. A reconnect sends
// the read again (`api/readResend.ts`) but never moves that deadline: a page that
// answers after the reconnect lands, and one that does not fails on time, however
// often the socket drops.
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
import { resendReadsAfterReconnect } from '../api/readResend'
import { sseConnected, sseDisconnected } from './dashboardSlice'
import type { AppDispatch } from '../store'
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

/** The socket drops and comes back 1 s later, the way the socket layer reports it. */
async function reconnect(store: ReturnType<typeof makeStore>) {
  const dispatch = store.dispatch as AppDispatch
  dispatch(sseDisconnected())
  await vi.advanceTimersByTimeAsync(1_000)
  resendReadsAfterReconnect()
  dispatch(sseConnected())
}

beforeEach(() => {
  answerOlder = null
  resetScrollQuiet()
  vi.useFakeTimers()
})
afterEach(() => { vi.useRealTimers() })

describe('an older page across a reconnect', () => {
  it('lands once when it answers after a reconnect, inside its deadline', async () => {
    const store = makeStore()
    resumed(store)
    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(15_000)
    await reconnect(store)
    await vi.advanceTimersByTimeAsync(5_000)
    expect(store.getState().chat.loadingOlder).toBe(true)
    answerOlder?.()
    const action = await p
    expect(action.type).toBe(loadOlderMessages.fulfilled.type)
    const shown = store.getState().chat.messages.map(m => m.content)
    expect(shown.filter(c => c === `m${TOTAL - PAGE - 1}`)).toHaveLength(1)
    expect(shown).toHaveLength(PAGE + 100)
  })

  it('a reconnect does not move the deadline: the page fails exactly when it was due', async () => {
    const store = makeStore()
    resumed(store)
    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(15_000)
    await reconnect(store)
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 16_000 - 1)
    expect(store.getState().chat.loadingOlder).toBe(true)
    await vi.advanceTimersByTimeAsync(1)
    expect((await p).type).toBe(loadOlderMessages.rejected.type)
    expect(store.getState().chat.slotOlderError).toBe(true)
  })

  it('reconnects every few seconds never put the deadline off', async () => {
    const store = makeStore()
    resumed(store)
    const p = store.dispatch(loadOlderMessages())
    let at = 0
    while (at + 4_000 < OLDER_PAGE_DEADLINE_MS) {
      await vi.advanceTimersByTimeAsync(3_000)
      await reconnect(store)
      at += 4_000
    }
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - at - 1)
    expect(store.getState().chat.loadingOlder).toBe(true)
    await vi.advanceTimersByTimeAsync(1)
    expect((await p).type).toBe(loadOlderMessages.rejected.type)
  })

  it("gives a background pane's page the same fixed deadline", async () => {
    const store = makeStore()
    resumed(store, 'A')
    store.dispatch({ type: 'chat/hydrateSlotMessages', payload: { slot: 'P', messages: HISTORY.slice(TOTAL - 50), hasMore: true, bounded: true, total: TOTAL, nextBefore: TOTAL - 50 } })
    const p = store.dispatch(loadOlderSlotMessages('P'))
    await vi.advanceTimersByTimeAsync(15_000)
    await reconnect(store)
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 16_000 - 1)
    expect(store.getState().chat.slotPaneLoadingOlder?.P).toBe(true)
    await vi.advanceTimersByTimeAsync(1)
    expect((await p).type).toBe(loadOlderSlotMessages.rejected.type)
  })
})
