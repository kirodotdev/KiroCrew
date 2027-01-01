/**
 * A Bot's chat (the Members page thread) draws the Background tasks bar, so a
 * job the Bot runs can be stopped from the dashboard as in any chat.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { RootState } from '../store'
import { api } from '../api/client'
import ChatPane from './ChatPane'
import { readIndexCss } from '../test/indexCssSource'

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
    backgroundTasks: vi.fn(),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Kiro Crew', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

const SLOT = 'member-rtbot.memory-1'
const OTHER_SLOT = 'member-rtbot.memory-2'

const RUNNING = {
  slot: SLOT, enabled: true, backend: 'kas', actions: { cancel: true, move: true, output: true }, wake_paused_until: null,
  tasks: [{
    id: 'job-1', slot: SLOT, backend: 'kas', kind: 'shell', description: 'sleep 900', status: 'running',
    stop_reason: null, started_at: '2026-12-20T19:00:00Z', ended_at: null, duration_ms: null, exit_code: null,
    tool_call_id: 'job-1', can_cancel: true, can_read_output: true, updated_at: '',
  }],
} as unknown as Awaited<ReturnType<typeof api.backgroundTasks>>

// Each observed element's callback, so a test can fire a resize by hand.
const observed = new Map<Element, () => void>()
beforeEach(() => {
  observed.clear()
  vi.stubGlobal('ResizeObserver', class {
    cb: ResizeObserverCallback
    constructor(cb: ResizeObserverCallback) { this.cb = cb }
    observe(el: Element) { observed.set(el, () => this.cb([], this as unknown as ResizeObserver)) }
    unobserve() {}
    disconnect() {}
  })
})

afterEach(() => { cleanup(); localStorage.clear(); vi.unstubAllGlobals() })

describe('ChatPane background tasks in a Bot chat', () => {
  const renderBotPane = (backgroundTasks?: boolean) => {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
    })
    vi.mocked(api.backgroundTasks).mockResolvedValue(RUNNING)
    const store = configureStore({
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
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const pane = (shown?: boolean, slot = SLOT) => (
      <Provider store={store}>
        <QueryClientProvider client={client}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatPane slotKey={slot} frameless crewmate={{ name: 'rtbot' }} historyKnown={false} backgroundTasks={shown} />
            </MemoryRouter>
          </ThemeProvider>
        </QueryClientProvider>
      </Provider>
    )
    const view = render(pane(backgroundTasks))
    return {
      show: (shown: boolean) => view.rerender(pane(shown)),
      switchTo: (slot: string) => view.rerender(pane(backgroundTasks, slot)),
    }
  }

  it('shows no Stop while the host withholds it, and keeps the bar mounted', async () => {
    vi.mocked(api.backgroundTasks).mockResolvedValue(RUNNING)
    const { show } = renderBotPane(false)
    const stop = await screen.findByTestId('background-task-stop')
    expect(stop).not.toBeVisible()
    show(true)
    // The same node: a Stop's pending or failed result survives the withholding.
    expect(screen.getByTestId('background-task-stop')).toBe(stop)
    expect(stop).toBeVisible()
    show(false)
    expect(stop).not.toBeVisible()
  })

  it('draws the Background tasks bar with a Stop for a running job', async () => {
    renderBotPane()
    await waitFor(() => expect(screen.getByTestId('activity-dock')).toBeInTheDocument())
    // A long list scrolls inside a capped box, as the chat page's stack does.
    expect(screen.getByTestId('bot-activity-dock-scroll').className).toContain('max-h-[50svh] overflow-y-auto')
    expect(screen.getByTestId('background-task-stop')).toBeInTheDocument()
    // The Members page's side panel does not follow the chat page's open request:
    // no link that would open it. Hide stays; that panel's Show in chat undoes it.
    expect(screen.queryByTestId('background-tasks-all')).toBeNull()
    expect(screen.queryByTestId('background-task-row-output')).toBeNull()
    expect(screen.getByTestId('background-tasks-hide')).toBeInTheDocument()
    // The full-width box lets the wheel through beside a short bar, and catches
    // input (its own scrollbar) only while it overflows.
    const box = screen.getByTestId('bot-activity-dock-scroll')
    expect(box.classList.contains('dock-inert')).toBe(true)
    const fire = observed.get(box)
    expect(fire).toBeDefined()
    fire!()
    expect(box.dataset.overflowing).toBe('false')
    Object.defineProperty(box, 'scrollHeight', { configurable: true, value: 500 })
    Object.defineProperty(box, 'clientHeight', { configurable: true, value: 100 })
    fire!()
    expect(box.dataset.overflowing).toBe('true')
    // At the cap only the list inside grows, so it is watched too.
    expect(observed.has(box.firstElementChild!)).toBe(true)
    // The bar's entrance slides it in without a resize: measured again once it lands.
    Object.defineProperty(box, 'scrollHeight', { configurable: true, value: 100 })
    box.firstElementChild!.dispatchEvent(new Event('animationend', { bubbles: true }))
    expect(box.dataset.overflowing).toBe('false')
  })

  it('still measures a new row after the pane switches to another Bot', async () => {
    const { switchTo } = renderBotPane()
    await screen.findByTestId('activity-dock')
    const box = screen.getByTestId('bot-activity-dock-scroll')
    const first = screen.getByTestId('activity-dock')
    switchTo(OTHER_SLOT)
    await waitFor(() => expect(first.isConnected).toBe(false))
    const dock = await screen.findByTestId('activity-dock')
    // What is watched inside the box holds the list now shown.
    const watched = [...observed.keys()].filter(el => el !== box && box.contains(el) && el.contains(dock))
    expect(watched).toHaveLength(1)
    Object.defineProperty(box, 'scrollHeight', { configurable: true, value: 500 })
    Object.defineProperty(box, 'clientHeight', { configurable: true, value: 100 })
    observed.get(watched[0])!()
    expect(box.dataset.overflowing).toBe('true')
  })

  it('lets input through the padding beside the bar, and catches it on the bar', async () => {
    // The stylesheet's own rules: they decide what a wheel over the padding reaches.
    const style = document.createElement('style')
    style.textContent = readIndexCss().split('\n').filter(l => l.startsWith('.dock-inert')).join('\n')
    document.head.appendChild(style)
    onTestFinished(() => { style.remove() })
    renderBotPane()
    const dock = await screen.findByTestId('activity-dock')
    const box = screen.getByTestId('bot-activity-dock-scroll')
    const events = (el: Element) => getComputedStyle(el).pointerEvents
    expect(events(box)).toBe('none')
    expect(events(box.firstElementChild!)).toBe('none')
    expect(events(dock)).toBe('none')
    expect(events(dock.firstElementChild!)).toBe('auto')
    // Overflowing, the box takes what the padding lets through, its scrollbar included.
    box.dataset.overflowing = 'true'
    expect(events(box)).toBe('auto')
  })
})
