/**
 * While a remote Crew's pane fills the window, the local dashboard is hidden but
 * still mounted, and its keyboard handler can still hear a key that reaches the
 * host document (a pane still loading, a pane that never took focus). The chat
 * chords must not move the hidden local chat then: nothing on screen would
 * change, and Local would show another chat on the way back (#55285).
 */
import { describe, it, expect, vi } from 'vitest'
import { act } from '@testing-library/react'
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import { setActiveId } from '../store/instancesSlice'
import { createTestStore, renderHookWithProviders } from './helpers'
import type { RootState } from '../store'

const slots = [
  { key: 'slot-1', title: 'One', messages: 0, running: false },
  { key: 'slot-2', title: 'Two', messages: 0, running: false },
  { key: 'slot-3', title: 'Three', messages: 0, running: false },
]

function setup(slotHistory = ['slot-3']) {
  const store = createTestStore({
    dashboard: { ...dashboardReducer(undefined, { type: '@@test/init' }), slots } as RootState['dashboard'],
    chat: { ...chatReducer(undefined, { type: '@@test/init' }), activeSlot: 'slot-1', slotHistory } as RootState['chat'],
  })
  renderHookWithProviders(() => useKeyboardShortcuts({ onToggleShortcutsModal: vi.fn(), onNewChat: vi.fn() }), { store })
  return store
}

function press(init: KeyboardEventInit) {
  act(() => { document.body.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init })) })
}

const CHAT_CHORDS: [string, KeyboardEventInit, string][] = [
  ['Alt+Right (next chat)', { code: 'ArrowRight', key: 'ArrowRight', altKey: true }, 'slot-2'],
  ['Ctrl+] (next chat)', { code: 'BracketRight', key: ']', ctrlKey: true }, 'slot-2'],
  ['Alt+3 (chat 3)', { code: 'Digit3', key: '3', altKey: true }, 'slot-3'],
  ['Alt+` (last chat)', { code: 'Backquote', key: '`', altKey: true }, 'slot-3'],
]

describe('the local chat chords under a remote Crew (#55285)', () => {
  it.each(CHAT_CHORDS)('%s does not move the hidden local chat', (_name, init) => {
    const store = setup()
    act(() => { store.dispatch(setActiveId('cd-1')) })
    press(init)
    expect(store.getState().chat.activeSlot).toBe('slot-1')
  })

  it.each(CHAT_CHORDS)('%s still moves the local chat once Local is back in front', (_name, init, expected) => {
    const store = setup()
    act(() => { store.dispatch(setActiveId('cd-1')) })
    act(() => { store.dispatch(setActiveId(null)) })
    press(init)
    expect(store.getState().chat.activeSlot).toBe(expected)
  })

  it('Alt+Shift+` under a crew does not move the recent-chat walk on', () => {
    const store = setup(['slot-2', 'slot-3'])
    const walkBack = { code: 'Backquote', key: '~', altKey: true, shiftKey: true }
    act(() => { store.dispatch(setActiveId('cd-1')) })
    press(walkBack)
    act(() => { store.dispatch(setActiveId(null)) })
    press(walkBack)
    expect(store.getState().chat.activeSlot).toBe('slot-3')
  })
})
