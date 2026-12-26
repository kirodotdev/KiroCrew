// A call that never returned is finished once its turn ends (#47861). When the
// tab's socket was down at the turn's end, the reconnect catch-up re-read
// (`refreshSlot`) is what idles the open chat. If that page lands before the
// connect snapshot's idle `slots` row, the row finds the chat already idle and
// settles nothing (`settleEndedActiveTurn`), so the call's tool-log entry is
// left unsettled. The next turn the gateway starts without a user message (an
// `inject`, `subagent` or `nudge` row) then shows that call spinning again.
//
// Counts spinners on the real ToolCallLine over the real store and reducers,
// with only the slot-detail read mocked to return the page the gateway serves.

import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { act } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'

let PAGE: Record<string, unknown>[] = []
vi.mock('../api/client', async importOriginal => {
  const real = await importOriginal<typeof import('../api/client')>()
  return {
    ...real,
    api: {
      ...real.api,
      chatSlotDetail: vi.fn((slot: string) => Promise.resolve({
        key: slot, messages: PAGE.map(r => ({ ...r })), has_more: false, next_before: 0,
        total: PAGE.length, running: false, queue: [],
      })),
    },
  }
})

import ToolCallLine from '../pages/chat/ToolCallLine'
import chatReducer, { refreshSlot, sseChatMessage, sseToolActivity } from '../store/chatSlice'
import { sseSlots } from '../store/dashboardSlice'
import type { ChatMessage } from '../types'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

const SLOT = 'S'
type Store = ReturnType<typeof createTestStore>
const spinners = (container: HTMLElement) => container.querySelectorAll('.animate-spin').length
const frame = (role: string, content: string, meta?: Record<string, unknown>) =>
  sseChatMessage({ slot: SLOT, role, content, cls: '', meta })
const toolCall = (id: string, tool: string) =>
  sseToolActivity({ slot: SLOT, tool, kind: 'execute', purpose: '', input_preview: tool, tool_call_id: id, is_shell: true })
const idleRow = () => sseSlots([{ key: SLOT, running: false, turn: 1, turn_gen: 'g1' }] as never)

/** The open chat with a turn whose shell call `tc_1` never returns. The page
 *  the gateway serves after the turn died holds the same rows, the call's row
 *  without `done`, and reports the slot idle. */
function openTurnWithStalledCall(): Store {
  const store = createTestStore({ chat: { ...chatReducer(undefined, { type: '@@test/init' }), activeSlot: SLOT } })
  act(() => {
    store.dispatch(frame('user', 'build it', { mid: 'm-u1' }))
    store.dispatch(frame('tool', '🔧 Running: make build', { tool_call_id: 'tc_1', kind: 'execute', mid: 'm-t1' }))
    store.dispatch(toolCall('tc_1', 'make build'))
  })
  PAGE = store.getState().chat.messages.map(m => ({
    role: m.role, content: m.content, cls: '', ts: '2026-12-07T06:00:00Z', meta: m.meta,
  }))
  return store
}

const rowOf = (store: Store, id: string): ChatMessage =>
  store.getState().chat.messages.find(m => m.role === 'tool' && m.meta?.tool_call_id === id)!

function startNextTurn(store: Store, role: string) {
  act(() => {
    store.dispatch(frame(role, 'continue after the stall', { mid: `m-${role}` }))
    store.dispatch(frame('tool', '🔧 Running: ls', { tool_call_id: 'tc_2', kind: 'execute', mid: 'm-t2' }))
    store.dispatch(toolCall('tc_2', 'ls'))
  })
}

async function reconnectRefresh(store: Store) {
  await act(async () => { await store.dispatch(refreshSlot(SLOT) as never) })
}

describe('a call left unreturned when a reconnect re-read ends the turn', () => {
  // Each read of the clock is one millisecond later than the one before, so a
  // tool-log entry made before the re-read is always older than the read's start.
  beforeEach(() => {
    let now = Date.UTC(2026, 11, 7, 6, 0, 0)
    vi.spyOn(Date, 'now').mockImplementation(() => ++now)
  })
  afterEach(() => { vi.restoreAllMocks() })

  it.each(['inject', 'subagent', 'nudge'])('does not run again when a %s row starts the next turn', async (role) => {
    const store = openTurnWithStalledCall()
    await reconnectRefresh(store)
    expect(store.getState().chat.slotRunning).toBe(false)
    expect(store.getState().chat.slotState).toBe('idle')
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    startNextTurn(store, role)
    expect(store.getState().chat.slotRunning).toBe(true)
    expect(spinners(container)).toBe(0)
  })

  it('does not run again when the connect snapshot\'s idle row lands after the re-read', async () => {
    const store = openTurnWithStalledCall()
    await reconnectRefresh(store)
    act(() => { store.dispatch(idleRow()) })
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    startNextTurn(store, 'inject')
    expect(spinners(container)).toBe(0)
  })

  it('does not run again when the idle row lands first (unchanged)', async () => {
    const store = openTurnWithStalledCall()
    act(() => { store.dispatch(idleRow()) })
    await reconnectRefresh(store)
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    startNextTurn(store, 'inject')
    expect(spinners(container)).toBe(0)
  })

  it('still shows the next turn\'s own call running', async () => {
    const store = openTurnWithStalledCall()
    await reconnectRefresh(store)
    startNextTurn(store, 'inject')
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_2')} running={true} />, { store })
    expect(spinners(container)).toBe(1)
  })
})
