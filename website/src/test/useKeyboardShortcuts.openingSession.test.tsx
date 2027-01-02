/** While a closed session opens in the pane, the chat being left is still the active one
 *  to the store: the shortcuts that act on the open chat leave it alone. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render } from '@testing-library/react'
import { api } from '../api/client'
import { useStopTurnShortcut } from '../components/chat-input/stopTurnShortcut'
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import { PANEL_TOGGLE_SHORTCUTS_KEY } from '../lib/panelToggleShortcuts'
import type { RootState } from '../store'
import * as chatSlice from '../store/chatSlice'
import { createTestStore, renderHookWithProviders } from './helpers'

const stop = vi.fn()

function ShownStop() {
  useStopTurnShortcut(true, 'stop', stop)
  return null
}

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.setItem(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify({ 'stop-turn': { key: '.', mod: true, shift: true } }))
  vi.spyOn(api, 'resumeChatSlot').mockReturnValue(new Promise(() => {}) as never)
  vi.spyOn(api, 'chatSlotDetail').mockReturnValue(new Promise(() => {}) as never)
  stop.mockClear()
})
afterEach(() => {
  vi.useRealTimers()
  localStorage.clear()
})

/** A pane on slot-1 with its shortcuts mounted. */
function page() {
  const store = createTestStore({
    dashboard: { slots: [{ key: 'slot-1', title: 'Chat 1', messages: 1, running: true }] } as unknown as RootState['dashboard'],
    chat: { activeSlot: 'slot-1', slotHistory: [], messages: [], slotMessages: {}, slotActivity: {}, slotRun: {} } as unknown as RootState['chat'],
  })
  renderHookWithProviders(() => useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() }), { store })
  render(<ShownStop />)
  return {
    open: () => act(() => { void store.dispatch(chatSlice.resumeFromHistory({ key: 'dashboard_slot-9', title: 'Closed plan' })) }),
    back: () => act(() => { void store.dispatch(chatSlice.switchSlot({ key: 'slot-1', gesture: true })) }),
  }
}

/** Press a chord; true when the page claimed it. */
function press(init: KeyboardEventInit): boolean {
  const event = new KeyboardEvent('keydown', { cancelable: true, bubbles: true, ...init })
  act(() => { document.dispatchEvent(event) })
  return event.defaultPrevented
}
const close = () => press({ code: 'KeyW', altKey: true, shiftKey: true })
const stopTurn = () => press({ key: '>', code: 'Period', ctrlKey: true, shiftKey: true })

describe('a chord pressed while a closed session opens', () => {
  it('does not close the chat being left, until the user goes back to it', () => {
    const closed = vi.spyOn(chatSlice, 'deleteSlot')
    const { open, back } = page()
    open()
    // Claimed, so the browser does not close its own tab instead.
    expect(close()).toBe(true)
    expect(closed).not.toHaveBeenCalled()
    vi.advanceTimersByTime(60_000)
    expect([close(), closed.mock.calls.length]).toEqual([true, 0])
    back()
    expect(close()).toBe(true)
    expect(closed).toHaveBeenCalledTimes(1)
  })

  it('does not stop its reply', () => {
    const { open } = page()
    expect([stopTurn(), stop.mock.calls.length]).toEqual([true, 1])
    open()
    expect([stopTurn(), stop.mock.calls.length]).toEqual([false, 1])
  })
})
