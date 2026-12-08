/**
 * Frameless Linux window drag over the docked header.
 *
 * The injected #electron-drag-bar is the first child of <body>, so transcript
 * content scrolled up under the glass header cancels it wherever its `no-drag`
 * rectangles reach into the title band, and only part of the bar still moves
 * the window. The `.host-drag-strip` gap strips re-add drag over the band's
 * control-free gaps, and must stop short of the caption buttons the shell
 * injects at the top-right. jsdom has no native window, so this pins the mount
 * and the right edge; the drag itself is checked on the app.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, act, cleanup, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { __resetFocusMode } from '../hooks/useFocusMode'
import { LINUX_CAPTION_CONTROLS_WIDTH } from '../lib/electron'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
// The platform flags are module-level consts frozen at import.
vi.mock('../lib/electron', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/electron')>()),
  isElectron: true,
  isLinuxFramelessElectron: true,
  isWinElectron: false,
  isMacElectron: false,
}))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { available: false } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) { super(message); this.status = status }
  },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: query === '(prefers-color-scheme: dark)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as never

import App from '../App'

describe('frameless Linux header drag strips', () => {
  beforeEach(() => {
    __resetFocusMode()
    localStorage.clear()
    Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: 1400 })
  })
  afterEach(() => {
    cleanup()
    document.body.classList.remove('mc-focus-mode', 'mc-focus-chrome', 'mc-focus-rail')
  })

  it('covers the docked header up to the caption buttons, and unmounts while focus mode hides it', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const toggle = await screen.findByTestId('focus-mode-toggle')

    // jsdom lays nothing out, so the controls have no box and one gap spans the
    // whole band, which ends exactly where the caption buttons start.
    // The strips come from useFocusChrome's measuring effect, not from the toggle's render.
    const strips = await screen.findAllByTestId('header-drag-strip')
    expect(strips).toHaveLength(1)
    expect(parseFloat(strips[0].style.left)).toBe(0)
    expect(parseFloat(strips[0].style.width)).toBe(1400 - LINUX_CAPTION_CONTROLS_WIDTH)

    await act(async () => { fireEvent.click(toggle) })
    // Focus mode took effect, so the absence below is the header being hidden.
    await waitFor(() => expect(document.body.classList.contains('mc-focus-mode')).toBe(true))
    await waitFor(() => expect(screen.queryByTestId('header-drag-strip')).toBeNull())
  })
})
