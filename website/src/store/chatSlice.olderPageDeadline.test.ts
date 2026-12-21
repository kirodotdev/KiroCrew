import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'

// An older-history page whose read never answers (a phone whose connection
// stalled mid-request) must end as a FAILED page, not stay loading for good:
// `loadingOlder` gates every later page, and the jump to an older message
// waits on it.
const TOTAL = 500
const PAGE = 200

const HISTORY = Array.from({ length: TOTAL }, (_, i) => ({
  role: i % 2 === 0 ? 'user' : 'assistant',
  content: `m${i}`,
  ts: new Date(Date.UTC(2026, 0, 1, 0, 0, i)).toISOString(),
}))

/** The signals the older reads were given, in call order. */
let olderSignals: AbortSignal[] = []

vi.mock('../api/client', () => ({
  api: {
    chatSlotDetail: vi.fn((_slot: string, _limit?: number, before?: number, signal?: AbortSignal) => {
      if (before === undefined) return Promise.resolve({ messages: HISTORY.slice(TOTAL - PAGE), has_more: true, total: TOTAL, next_before: TOTAL - PAGE })
      if (signal) olderSignals.push(signal)
      // Never answers. Like fetch(), it rejects with the signal's reason once aborted.
      return new Promise((_resolve, reject) => {
        signal?.addEventListener('abort', () => reject(signal.reason))
      })
    }),
    resumeChatSlot: vi.fn(() => Promise.resolve({ ok: true })),
  },
}))

import chatReducer, { setActiveSlot, loadOlderMessages, loadOlderSlotMessages, isSupersededPagingRejection, abortActiveOlderFetch } from './chatSlice'
import { OLDER_PAGE_DEADLINE_MS } from './chat/paging'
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
  olderSignals = []
  resetScrollQuiet()
  vi.useFakeTimers()
})
afterEach(() => { vi.useRealTimers() })

describe('an older page whose read never answers', () => {
  it('fails at the deadline: loading clears and the error shows', async () => {
    const store = makeStore()
    resumed(store)
    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(0)
    expect(store.getState().chat.loadingOlder).toBe(true)
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 1)
    expect(store.getState().chat.loadingOlder).toBe(true)
    await vi.advanceTimersByTimeAsync(1)
    const action = await p
    expect(action.type).toBe(loadOlderMessages.rejected.type)
    // A failure the reader can retry, not a cancellation that is dropped silently.
    expect(isSupersededPagingRejection((action as { error?: unknown }).error)).toBe(false)
    expect(action.payload).toEqual({ slot: 'A' })
    expect(store.getState().chat.loadingOlder).toBe(false)
    expect(store.getState().chat.slotOlderError).toBe(true)
  })

  it('is still a cancellation when it is aborted before the deadline', async () => {
    const store = makeStore()
    resumed(store)
    const p = store.dispatch(loadOlderMessages())
    await vi.advanceTimersByTimeAsync(0)
    abortActiveOlderFetch()
    const action = await p
    expect(olderSignals[0]?.aborted).toBe(true)
    expect(isSupersededPagingRejection((action as { error?: unknown }).error)).toBe(true)
    expect(store.getState().chat.slotOlderError).toBe(false)
  })

  it("fails a background pane's page at the same deadline", async () => {
    const store = makeStore()
    resumed(store, 'A')
    // Seed a background pane with a cursor, as its hydrate would.
    store.dispatch({ type: 'chat/hydrateSlotMessages', payload: { slot: 'P', messages: HISTORY.slice(TOTAL - 50), hasMore: true, bounded: true, total: TOTAL, nextBefore: TOTAL - 50 } })
    const p = store.dispatch(loadOlderSlotMessages('P'))
    await vi.advanceTimersByTimeAsync(0)
    expect(olderSignals).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS)
    const action = await p
    expect(action.type).toBe(loadOlderSlotMessages.rejected.type)
    expect(store.getState().chat.slotPaneLoadingOlder?.P).toBeFalsy()
  })
})
