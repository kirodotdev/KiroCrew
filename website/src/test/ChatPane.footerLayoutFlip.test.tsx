// A split pane's working footer (ChatFooter) holds latched state: the idle
// latch, the `seen` ref and its clock. A layout flip (the top-down setting, or
// a resize across the phone breakpoint) moves the footer between the pane's
// aboveRows and belowRows. Both slots give it the same tree path inside the
// shell's live wrapper, so the flip must keep it mounted.

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, act, waitFor } from '@testing-library/react'
import React, { useEffect } from 'react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'

const footer = vi.hoisted(() => ({ mounts: 0 }))

vi.mock('../pages/chat/ChatFooter', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../pages/chat/ChatFooter')>()
  function CountingFooter() {
    useEffect(() => { footer.mounts += 1 }, [])
    return <div data-testid="counting-footer" />
  }
  return { ...actual, default: CountingFooter }
})
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    fileSearch: vi.fn().mockResolvedValue({ root: '/repo', results: [] }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

// Desktop width: the top-down layout is off under the 768px breakpoint.
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'

const SLOT = 'pane-footer-flip'
const CHAT_CONFIG_KEY = 'mc-chat-config'

function makeStore() {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: SLOT, messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        slotsLoaded: true,
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
}

class InertResizeObserver { observe() {} unobserve() {} disconnect() {} }

async function renderPane() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  let container!: HTMLElement
  await act(async () => {
    container = render(
      <Provider store={makeStore()}>
        <QueryClientProvider client={qc}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatPane slotKey={SLOT} />
            </MemoryRouter>
          </ThemeProvider>
        </QueryClientProvider>
      </Provider>,
    ).container
  })
  return container
}

async function setTopDown(container: HTMLElement, topDown: boolean) {
  localStorage.setItem(CHAT_CONFIG_KEY, JSON.stringify({ topDownLayout: topDown }))
  await act(async () => { window.dispatchEvent(new Event('mc-config-changed')) })
  await waitFor(() => {
    const dock = container.querySelector('[data-testid="composer-dock-root"]') as HTMLElement
    expect(dock.className.split(/\s+/).includes('bottom-0')).toBe(!topDown)
  })
  const footerEl = container.querySelector('[data-testid="counting-footer"]') as HTMLElement
  expect(footerEl).not.toBeNull()
  // The footer sits in the live wrapper of the layout now on screen.
  expect(footerEl.closest(topDown ? '[data-vc-leading]' : '[data-vc-trailing]')).not.toBeNull()
}

let realResizeObserver: typeof ResizeObserver

beforeEach(() => {
  footer.mounts = 0
  realResizeObserver = globalThis.ResizeObserver
  globalThis.ResizeObserver = InertResizeObserver as unknown as typeof ResizeObserver
})

afterEach(() => {
  globalThis.ResizeObserver = realResizeObserver
  localStorage.removeItem(CHAT_CONFIG_KEY)
})

describe('ChatPane working footer across a layout flip', () => {
  it.each([
    ['bottom layout first', false],
    ['top-down layout first', true],
  ])('mounts ChatFooter once (%s)', async (_name, startTopDown) => {
    localStorage.setItem(CHAT_CONFIG_KEY, JSON.stringify({ topDownLayout: startTopDown }))
    const container = await renderPane()
    await setTopDown(container, startTopDown)
    await setTopDown(container, !startTopDown)
    await setTopDown(container, startTopDown)
    expect(footer.mounts).toBe(1)
  })
})
