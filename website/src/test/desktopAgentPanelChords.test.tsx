/**
 * The desktop agent's panel window answers no dashboard chord. Its one chat is
 * the window's active session, so a close, an approval-mode cycle or a new
 * chat from the panel would act on the desktop chat, and a navigation would
 * reload the panel and drop what it holds. The chords that answer even with
 * shortcuts turned off (Settings, the shortcuts reference) stay off there too,
 * and neither the palette nor the instance digits are bound.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import type { ChatSlot } from '../types'

const fx = vi.hoisted(() => ({
  navigate: vi.fn(),
  palette: vi.fn(),
  instances: vi.fn(),
  createChatSlot: vi.fn(),
}))
vi.mock('react-router-dom', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  useNavigate: () => fx.navigate,
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, {
    get: (_target, prop: string) => (prop === 'createChatSlot' ? fx.createChatSlot : vi.fn().mockResolvedValue([])),
  }),
}))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: '' }) }))
vi.mock('../hooks/useInstanceShortcuts', () => ({ useInstanceShortcuts: (enabled?: boolean) => fx.instances(enabled) }))
vi.mock('../hooks/useAutoConnectInstances', () => ({ useAutoConnectInstances: () => {} }))
vi.mock('../hooks/useCommandPalette', () => ({
  useCommandPalette: (opts?: { enabled?: boolean }) => { fx.palette(opts); return { open: false, openPalette: () => {}, close: () => {}, toggle: () => {}, opener: null } },
}))
vi.mock('../providers/context', () => ({ useProvider: () => ({}) }))

import { useShellKeyboard } from '../shell/shortcuts/shellKeyboard'
import { IS_MAC } from '../hooks/useKeyboardShortcuts'

function harness(chordsOff: boolean) {
  const defaults = createTestStore().getState()
  const slots = [{ key: 'desktop-1', title: 'Desktop', messages: 1, running: false }] as ChatSlot[]
  const store = createTestStore({
    dashboard: { ...defaults.dashboard, slots, slotsLoaded: true },
    chat: { ...defaults.chat, activeSlot: 'desktop-1' },
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}><Provider store={store}><MemoryRouter>{children}</MemoryRouter></Provider></QueryClientProvider>
  )
  const view = renderHook(() => useShellKeyboard({
    toggleFocusMode: () => {}, toggleNav: () => {}, terminalEnabled: false, isPopout: true,
    isEmbed: false, terminalPoppedOut: false, chordsOff,
  }), { wrapper })
  return { store, view }
}

const mod = IS_MAC ? { metaKey: true } : { ctrlKey: true }

/** The chords that would act on the panel's chat or move the window. */
const CHORDS: Array<[string, KeyboardEventInit]> = [
  ['close chat', { code: 'KeyW', key: 'w', ...mod }],
  ['cycle approval mode', { code: 'KeyF', key: 'F', altKey: true, shiftKey: true }],
  ['cycle approval mode back', { code: 'KeyV', key: 'V', altKey: true, shiftKey: true }],
  ['new chat', { code: 'KeyN', key: 'n', ...mod }],
  ['open settings', IS_MAC ? { code: 'Comma', key: ',', metaKey: true } : { code: 'Comma', key: ',', altKey: true }],
  ['shortcuts reference', { code: 'Slash', key: '/', ...mod }],
]

/** True when a shell listener claimed the keystroke. */
function press(init: KeyboardEventInit): boolean {
  let claimed = false
  act(() => { claimed = !document.dispatchEvent(new KeyboardEvent('keydown', { cancelable: true, bubbles: true, ...init })) })
  return claimed
}

beforeEach(() => {
  localStorage.clear()
  fx.navigate.mockReset()
  fx.palette.mockReset()
  fx.instances.mockReset()
  fx.createChatSlot.mockReset().mockResolvedValue({ key: 'chat-new' })
})

describe('the desktop agent panel window', () => {
  it.each(CHORDS)('%s does nothing there', (_name, init) => {
    const { store, view } = harness(true)
    const before = store.getState()
    expect(press(init)).toBe(false)
    expect(fx.navigate).not.toHaveBeenCalled()
    expect(fx.createChatSlot).not.toHaveBeenCalled()
    expect(store.getState().dashboard.approvalMode).toBe(before.dashboard.approvalMode)
    expect(store.getState().dashboard.slots).toBe(before.dashboard.slots)
    expect(store.getState().chat.activeSlot).toBe('desktop-1')
    expect(view.result.current.shortcutsOpen).toBe(false)
  })

  it('binds neither the palette nor the instance digits', () => {
    harness(true)
    expect(fx.palette).toHaveBeenLastCalledWith({ enabled: false })
    expect(fx.instances).toHaveBeenLastCalledWith(false)
  })
})

describe('any other window', () => {
  it.each(CHORDS)('%s is answered', (_name, init) => {
    harness(false)
    expect(press(init)).toBe(true)
  })

  it('binds the palette and the instance digits', () => {
    harness(false)
    expect(fx.palette).toHaveBeenLastCalledWith({ enabled: true })
    expect(fx.instances).toHaveBeenLastCalledWith(true)
  })
})
