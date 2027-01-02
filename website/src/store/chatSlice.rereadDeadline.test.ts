import { configureStore } from '@reduxjs/toolkit'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

const { detail } = vi.hoisted(() => ({ detail: vi.fn() }))
vi.mock('../api/client', () => ({ api: { chatSlotDetail: detail } }))

import chatReducer, { OLDER_PAGE_DEADLINE_MS, refreshSlot, warmSlotCache } from './chatSlice'

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

it.each([
  ['the open chat', 'open', refreshSlot],
  ['a pane', 'pane', warmSlotCache],
])('a re-read of %s whose answer never finishes fails at the deadline and stops its request', async (_which, slot, read) => {
  let signal: AbortSignal | undefined
  detail.mockReset().mockImplementation((_slot: string, _limit: number, _before: undefined, given: AbortSignal) => {
    signal = given
    return new Promise((_, reject) => { given.addEventListener('abort', () => reject(given.reason)) })
  })
  const store = configureStore({
    reducer: { chat: chatReducer },
    preloadedState: { chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: 'open' } },
  })
  const result = store.dispatch(read({ key: slot, endsLate: true }))
  const settled = vi.fn()
  void result.then(settled)
  await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 1)
  expect([settled.mock.calls.length, signal?.aborted]).toEqual([0, false])
  await vi.advanceTimersByTimeAsync(1)
  expect(signal?.aborted).toBe(true)
  expect(read.rejected.match(await result)).toBe(true)
})

const row = (i: number) => ({ role: 'assistant', content: `row ${i}`, ts: String(1000 + i), meta: { mid: `m${i}` } })

it.each([
  ['the open chat', 'open', refreshSlot],
  ['a pane', 'pane', warmSlotCache],
])('a later page of a re-read of %s that never finishes fails at the deadline too', async (_which, slot, read) => {
  const signals: AbortSignal[] = []
  // The newest page shares no row with what the tab holds, so the re-read asks for older pages.
  detail.mockReset().mockImplementation((_slot: string, _limit: number, before: number | undefined, given: AbortSignal) => {
    signals.push(given)
    return before === undefined
      ? Promise.resolve({ messages: [row(900), row(901)], running: false, has_more: true, total: 902, next_before: 900 })
      : new Promise((_, reject) => { given.addEventListener('abort', () => reject(given.reason)) })
  })
  const init = chatReducer(undefined, { type: '@@INIT' })
  const held = [row(1), row(2)]
  const store = configureStore({
    reducer: { chat: chatReducer },
    preloadedState: { chat: { ...init, activeSlot: 'open', messages: slot === 'open' ? held : [], slotMessages: { [slot]: held } } as typeof init },
  })
  const result = store.dispatch(read({ key: slot, endsLate: true }))
  const settled = vi.fn()
  void result.then(settled)
  await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS - 1)
  expect([settled.mock.calls.length, signals.map(s => s.aborted)]).toEqual([0, [false, false]])
  await vi.advanceTimersByTimeAsync(1)
  expect(signals[1].aborted).toBe(true)
  expect(read.rejected.match(await result)).toBe(true)
})
