// A call that never returned (the tool-stall watchdog cancelled it, the backend
// died under it, or a Stop left it pending) is finished once its turn ends. A
// turn the gateway starts on the same chat afterwards without a user message
// (the `inject`, `subagent` and `nudge` rows of
// dashboard/chat_turn/queue_drain.py) must not bring that call's pill back to
// running, output the call streamed before the turn ended stays on its card,
// and the call still reads rejected when a Stop rejects it.

import { describe, it, expect } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import chatReducer, { clearPendingPermissions, markToolReturned, settleStopNotRunning, sseChatMessage, sseToolActivity, sseToolResult, syncSlotRunningFromServer } from '../store/chatSlice'
import type { ChatMessage } from '../types'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

const SLOT = 'S'
const spinners = (container: HTMLElement) => container.querySelectorAll('.animate-spin').length

type Store = ReturnType<typeof createTestStore>

const frame = (role: string, content: string, meta?: Record<string, unknown>) =>
  sseChatMessage({ slot: SLOT, role, content, cls: '', meta })
const toolRow = (id: string) => frame('tool', '🔧 Running: make build', { tool_call_id: id, kind: 'execute' })
const toolCall = (id: string) =>
  sseToolActivity({ slot: SLOT, tool: 'make build', kind: 'execute', purpose: '', input_preview: 'make build', tool_call_id: id, is_shell: true })
const midStream = (id: string, output: string) => sseToolResult({ slot: SLOT, tool_call_id: id, output, final: false })

const storeWithActive = (activeSlot: string): Store =>
  createTestStore({ chat: { ...chatReducer(undefined, { type: '@@test/init' }), activeSlot } })

/** A turn on `SLOT` whose call `tc_1` never returns, optionally after it
 *  streamed `streamed`; the turn is still open. */
function turnWithStalledCall(activeSlot: string, streamed?: string): Store {
  const store = storeWithActive(activeSlot)
  act(() => {
    store.dispatch(frame('user', 'build it'))
    store.dispatch(toolRow('tc_1'))
    store.dispatch(toolCall('tc_1'))
    if (streamed) store.dispatch(midStream('tc_1', streamed))
  })
  return store
}

/** The same turn, ended by its `_done` frame. */
function endedTurnWithStalledCall(streamed?: string): Store {
  const store = turnWithStalledCall(SLOT, streamed)
  act(() => { store.dispatch(frame('_done', '')) })
  return store
}

const rowOf = (store: Store, id: string): ChatMessage =>
  store.getState().chat.messages.find(m => m.role === 'tool' && m.meta?.tool_call_id === id)!
const backgroundRowOf = (store: Store, id: string): ChatMessage =>
  store.getState().chat.slotMessages[SLOT].find(m => m.role === 'tool' && m.meta?.tool_call_id === id)!

function startNextTurn(store: Store, role: string) {
  act(() => {
    store.dispatch(frame(role, 'continue after the stall'))
    store.dispatch(toolRow('tc_2'))
    store.dispatch(toolCall('tc_2'))
  })
}

describe('a call left unreturned by an ended turn', () => {
  it('is not running while no turn runs', () => {
    const store = endedTurnWithStalledCall()
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    expect(spinners(container)).toBe(0)
  })

  it.each(['inject', 'subagent', 'nudge'])('does not run again when a %s row starts the next turn', (role) => {
    const store = endedTurnWithStalledCall()
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    startNextTurn(store, role)
    expect(store.getState().chat.slotRunning).toBe(true)
    expect(spinners(container)).toBe(0)
  })

  it('does not run again when a user message starts the next turn (unchanged)', () => {
    const store = endedTurnWithStalledCall()
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    startNextTurn(store, 'user')
    expect(spinners(container)).toBe(0)
  })

  it('still shows the next turn\'s own call running', () => {
    const store = endedTurnWithStalledCall()
    startNextTurn(store, 'inject')
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_2')} running={true} />, { store })
    expect(spinners(container)).toBe(1)
  })

  it('settles a call that returns in the next turn (late result)', () => {
    const store = endedTurnWithStalledCall()
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    startNextTurn(store, 'inject')
    act(() => { store.dispatch(sseToolResult({ slot: SLOT, tool_call_id: 'tc_1', output: 'late', final: true })) })
    expect(spinners(container)).toBe(0)
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.getByText('late')).toBeTruthy()
  })

  it('keeps the output it streamed before the turn ended', () => {
    const store = endedTurnWithStalledCall('compiling 1/40')
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    startNextTurn(store, 'inject')
    expect(spinners(container)).toBe(0)
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.getByText('compiling 1/40')).toBeTruthy()
  })

  it('does not run again after a Stop the backend answered with not running', () => {
    const store = turnWithStalledCall(SLOT)
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    act(() => { store.dispatch(settleStopNotRunning({ slot: SLOT })) })
    expect(store.getState().chat.slotRunning).toBe(false)
    startNextTurn(store, 'inject')
    expect(store.getState().chat.slotRunning).toBe(true)
    expect(spinners(container)).toBe(0)
  })

  it('does not run again in a pane that shows a background chat', () => {
    const store = turnWithStalledCall('A')
    act(() => { store.dispatch(frame('_done', '')) })
    const { container } = renderWithProviders(<ToolCallLine message={backgroundRowOf(store, 'tc_1')} running={false} slot={SLOT} />, { store })
    startNextTurn(store, 'inject')
    expect(store.getState().chat.slotRun[SLOT]?.state).not.toBe('idle')
    expect(spinners(container)).toBe(0)
  })

  // `requestStop` with `rejectPending` rejects the stopped turn's calls after
  // the stop landed: after a `not running` answer's settle, or after a `_done`
  // that beat the HTTP reply.
  it.each([
    ['a `not running` answer', settleStopNotRunning({ slot: SLOT })],
    ['the turn\'s `_done`', frame('_done', '')],
  ])('still shows rejected when a Stop rejects it after %s', (_label, ended) => {
    const store = turnWithStalledCall(SLOT)
    const { container } = renderWithProviders(<ToolCallLine message={rowOf(store, 'tc_1')} running={false} />, { store })
    act(() => {
      store.dispatch(ended)
      store.dispatch(clearPendingPermissions())
    })
    expect(spinners(container)).toBe(0)
    expect(container.querySelectorAll('.text-danger').length).toBe(1)
    expect(container.querySelectorAll('.text-ok').length).toBe(0)
  })

  it('reads the row\'s result, not the streamed output, once a later return is reported', () => {
    const store = endedTurnWithStalledCall('compiling 1/40')
    act(() => { store.dispatch(markToolReturned({ slot: SLOT, tool_call_id: 'tc_1' })) })
    const entry = store.getState().chat.toolLog.find(e => e.tool_call_id === 'tc_1')!
    expect(entry.output).toBeUndefined()
    expect(entry.output_partial).toBe(false)
  })

  it.each([
    ['a slots snapshot reports it idle', syncSlotRunningFromServer({ slot: SLOT, running: false, stopping: false })],
    ['a Stop the backend answered with not running', settleStopNotRunning({ slot: SLOT })],
  ])('does not run again in a background pane after %s', (_label, idle) => {
    const store = turnWithStalledCall('A')
    const { container } = renderWithProviders(<ToolCallLine message={backgroundRowOf(store, 'tc_1')} running={false} slot={SLOT} />, { store })
    act(() => { store.dispatch(idle) })
    expect(store.getState().chat.slotRun[SLOT]?.state).toBe('idle')
    startNextTurn(store, 'inject')
    expect(store.getState().chat.slotRun[SLOT]?.state).not.toBe('idle')
    expect(spinners(container)).toBe(0)
  })
})
