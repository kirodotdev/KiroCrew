import { describe, it, expect, vi } from 'vitest'
import { configureStore } from '@reduxjs/toolkit'

/* An open from outside the chat page (the Command Bar) asks for its own session
 * tab with `opensTab`. The store records which open asked, when it takes the
 * view, as `lastOwnTabOpen`; `useSessionTabs` honours it under the "Open
 * Sessions in Their Own Tab" setting. */

vi.mock('../lib/scrollQuiet', () => ({ whenScrollQuiet: () => Promise.resolve() }))
vi.mock('../api/client', () => ({
  api: {
    chatSlotDetail: vi.fn(() => Promise.resolve({ messages: [], has_more: false, total: 0, next_before: 0, running: false })),
    resumeChatSlot: vi.fn((key: string) => Promise.resolve({ ok: true, key, messages: [], total: 0, has_more: false, next_before: 0, mode: '', surface: '' })),
  },
}))

import dashboardReducer, { addSlotOptimistic } from './dashboardSlice'
import chatReducer, { resumeFromHistory, switchSlot } from './chatSlice'

const makeStore = () => {
  const store = configureStore({
    reducer: { chat: chatReducer, dashboard: dashboardReducer },
    middleware: g => g({ serializableCheck: false, immutableCheck: false }),
  })
  for (const key of ['X', 'Y']) store.dispatch(addSlotOptimistic({ key, title: key, messages: 0, running: false }))
  return store
}

describe('lastOwnTabOpen', () => {
  it('records a switch that asks for its own tab, and no other switch', async () => {
    const store = makeStore()
    await store.dispatch(switchSlot({ key: 'X', gesture: true }))
    expect(store.getState().chat.lastOwnTabOpen ?? null).toBeNull()
    const opening = store.dispatch(switchSlot({ key: 'Y', gesture: true, opensTab: true }))
    expect(store.getState().chat.lastOwnTabOpen).toEqual({ slot: 'Y', requestId: opening.requestId })
    await opening
  })

  it('records a resume that asks for its own tab as it starts, and keeps it when it lands', async () => {
    const store = makeStore()
    const resuming = store.dispatch(resumeFromHistory({ key: 'Z', title: 'Z', opensTab: true }))
    expect(store.getState().chat.lastOwnTabOpen).toEqual({ slot: 'Z', requestId: resuming.requestId })
    await resuming
    expect(store.getState().chat.activeSlot).toBe('Z')
    expect(store.getState().chat.lastOwnTabOpen).toEqual({ slot: 'Z', requestId: resuming.requestId })
  })

  it('drops the record of a resume that fails', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api.resumeChatSlot).mockRejectedValueOnce(new Error('gone'))
    const store = makeStore()
    await store.dispatch(resumeFromHistory({ key: 'Z', title: 'Z', opensTab: true }))
    expect(store.getState().chat.lastOwnTabOpen ?? null).toBeNull()
  })

  it('drops the record of a resume that answers after the user moved on', async () => {
    const { api } = await import('../api/client')
    let answer!: (v: unknown) => void
    vi.mocked(api.resumeChatSlot).mockReturnValueOnce(new Promise(r => { answer = r }) as never)
    const store = makeStore()
    await store.dispatch(switchSlot({ key: 'X', gesture: true }))
    const resuming = store.dispatch(resumeFromHistory({ key: 'Z', title: 'Z', opensTab: true }))
    await store.dispatch(switchSlot({ key: 'Y', gesture: true }))
    answer({ ok: true, key: 'Z', messages: [], total: 0, has_more: false, next_before: 0, mode: '', surface: '' })
    await resuming
    expect(store.getState().chat.activeSlot).toBe('Y')
    expect(store.getState().chat.lastOwnTabOpen ?? null).toBeNull()
  })

  it('takes the tab ask of the latest click when a repeat merges into a pending resume', async () => {
    const { api } = await import('../api/client')
    const answers: Array<(v: unknown) => void> = []
    vi.mocked(api.resumeChatSlot).mockImplementation(() => new Promise(r => { answers.push(r) }) as never)
    try {
      const landed = { ok: true, key: 'Z', messages: [], total: 0, has_more: false, next_before: 0, mode: '', surface: '' }
      const store = makeStore()
      await store.dispatch(switchSlot({ key: 'X', gesture: true }))
      const resuming = store.dispatch(resumeFromHistory({ key: 'Z', title: 'Z' }))
      await store.dispatch(resumeFromHistory({ key: 'Z', title: 'Z', opensTab: true }))
      expect(store.getState().chat.lastOwnTabOpen).toEqual({ slot: 'Z', requestId: resuming.requestId })
      answers[0](landed)
      await resuming
      expect(store.getState().chat.activeSlot).toBe('Z')
      expect(store.getState().chat.lastOwnTabOpen).toEqual({ slot: 'Z', requestId: resuming.requestId })

      const other = makeStore()
      await other.dispatch(switchSlot({ key: 'X', gesture: true }))
      const asked = other.dispatch(resumeFromHistory({ key: 'Z', title: 'Z', opensTab: true }))
      await other.dispatch(resumeFromHistory({ key: 'Z', title: 'Z' }))
      expect(other.getState().chat.lastOwnTabOpen ?? null).toBeNull()
      answers[1](landed)
      await asked
      expect(other.getState().chat.activeSlot).toBe('Z')
      expect(other.getState().chat.lastOwnTabOpen ?? null).toBeNull()
    } finally {
      vi.mocked(api.resumeChatSlot).mockImplementation((key: string) => Promise.resolve({ ok: true, key, messages: [], total: 0, has_more: false, next_before: 0, mode: '', surface: '' }) as never)
    }
  })

  it('records nothing for an open of the session already on screen', async () => {
    const store = makeStore()
    await store.dispatch(switchSlot({ key: 'X', gesture: true }))
    await store.dispatch(switchSlot({ key: 'X', gesture: true, opensTab: true }))
    await store.dispatch(resumeFromHistory({ key: 'X', title: 'X', opensTab: true }))
    expect(store.getState().chat.lastOwnTabOpen ?? null).toBeNull()
  })
})
