/**
 * The composer dock's bars, the crew-root read and the run-in-terminal project
 * read each resolve ONE session's row. A streamed frame leaves the session list
 * as it was, so resolving those rows must not walk the list: `slotRowByKey`
 * indexes it once per list identity.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { render, act, renderHook } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { createTestStore } from './helpers'
import McpLoadingBar from '../pages/chat/McpLoadingBar'
import TaskProgressBar from '../pages/chat/TaskProgressBar'
import TurnClock from '../pages/chat/TurnClock'
import { useCrewRoot } from '../components/crew/useCrewRoot'
import { useRunInTerminalConfig } from '../pages/chat/page/panelTabs'
import dashboardReducer from '../store/dashboardSlice'
import { streamFlush } from '../store/streamFlush'
import type { ChatSlot } from '../types'
import '../i18n/all'

const FRAMES = 20
const OPEN = 'open-chat'

/** The open chat is the newest row, so a linear lookup walks every other row first. */
function sessionRows(n: number): ChatSlot[] {
  const rows = Array.from({ length: n - 1 }, (_, i) => ({ key: `slot-${i}`, title: `Session ${i}`, messages: 3, running: false }) as ChatSlot)
  rows.push({ key: OPEN, title: 'Open chat', messages: 3, running: true, turn_started_ts: 1_800_000_000, project: '/repo' } as ChatSlot)
  return rows
}

function storeWith(n: number) {
  return createTestStore({ dashboard: { ...dashboardReducer(undefined, { type: '@@init' }), slots: sessionRows(n), connected: true } } as never)
}

/** Counts how many list elements array methods visit while `on`, for one list. */
function countVisits(list: readonly unknown[]) {
  const names = ['find', 'some', 'filter', 'findIndex', 'every'] as const
  const proto = Array.prototype as unknown as Record<string, (...a: unknown[]) => unknown>
  const saved = names.map(n => proto[n])
  const state = { visits: 0 }
  names.forEach((n, i) => {
    proto[n] = function (this: unknown[], ...args: unknown[]) {
      const fn = args[0]
      if (this === list && typeof fn === 'function') args[0] = function (this: unknown, ...a: unknown[]) { state.visits++; return (fn as (...b: unknown[]) => unknown).apply(this, a) }
      return saved[i].apply(this, args)
    }
  })
  return { state, restore: () => names.forEach((n, i) => { proto[n] = saved[i] }) }
}

function CrewRootProbe() {
  useCrewRoot('')
  return null
}

let restore: (() => void) | null = null
afterEach(() => { restore?.(); restore = null })

describe('row lookups on a streamed frame', () => {
  it.each([20, 100, 300])('the dock bars and the crew-root read walk no session row per frame (%i sessions)', (n) => {
    const store = storeWith(n)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}><Provider store={store}>
        <McpLoadingBar slot={OPEN} />
        <TaskProgressBar slot={OPEN} />
        <TurnClock slot={OPEN} />
        <CrewRootProbe />
      </Provider></QueryClientProvider>,
    )
    const list = store.getState().dashboard.slots
    const counter = countVisits(list)
    restore = counter.restore
    for (let f = 0; f < FRAMES; f++) {
      act(() => { store.dispatch(streamFlush({ slots: [{ slot: OPEN, content: { text: `w${f} `, seq: f + 1, gen: 'g', parts: [{ seq: f + 1, text: `w${f} ` }] } }], subagents: [], recency: [] })) })
    }
    // A frame that replaced the list would make the count vacuously 0.
    expect(store.getState().dashboard.slots).toBe(list)
    expect(counter.state.visits).toBe(0)
  })

  it.each([20, 300])('the run-in-terminal project read walks no session row per page render (%i sessions)', (n) => {
    const store = storeWith(n)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}><Provider store={store}>{children}</Provider></QueryClientProvider>
    const slots = store.getState().dashboard.slots
    const { result, rerender } = renderHook(() => useRunInTerminalConfig({ slots, activeSlot: OPEN }), { wrapper })
    const counter = countVisits(slots)
    restore = counter.restore
    for (let f = 0; f < FRAMES; f++) rerender()
    expect(counter.state.visits).toBe(0)
    expect(result.current.currentProjectRef.current).toBe('/repo')
  })
})
