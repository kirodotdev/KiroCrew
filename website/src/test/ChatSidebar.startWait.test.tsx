/**
 * What a chat's start waits for (`start_wait`, sent only by a gateway with shared
 * engines): the row and the open chat say it where "Thinking…" would stand, a conductor
 * at its cap of open sessions says it only while idle, and a row without the field, or with a
 * kind this build has no words for, keeps the text it had.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

vi.mock('../components/ProjectPicker', () => ({ default: () => null }))
vi.mock('../pages/chat/ChatSettings', () => ({
  loadChatConfig: () => ({ tagColumnsEnabled: false, confirmCloseSession: false }),
  saveChatConfig: vi.fn(),
}))
vi.mock('../api/client', () => ({
  SEARCH_MIN_CHARS: 2,
  api: new Proxy({} as Record<string, unknown>, { get: () => vi.fn().mockResolvedValue([]) }),
}))
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((q: string) => ({
    matches: false, media: q, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(), dispatchEvent: vi.fn(),
  })),
})

import ChatSidebar from '../pages/ChatSidebar'
import { startWaitStatus, startWaitText } from '../pages/chat/startWait'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

function renderRow(slot: Partial<ChatSlot>) {
  const slots = [{ key: 'k', title: 'a chat', messages: 1, ...slot } as ChatSlot]
  const store = createTestStore({
    dashboard: {
      status: {}, connected: true, slots, approvalMode: 'normal',
      channelTrusted: false, refreshTrigger: 0, unreadSlots: [], updateProgress: null,
      slotsLoaded: true, subagentRunning: {}, subagentDetails: {}, subagentText: {},
      sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
    } as unknown as RootState['dashboard'],
    chat: { activeSlot: null, slotStatusDetail: {} } as unknown as RootState['chat'],
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  qc.setQueryData(['chat-folders'], [])
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatSidebar
              slots={slots} activeSlot={null} unreadSlots={[]}
              history={[]} historyHasMore={false} defaultAgent="" installedAgents={[]}
            />
          </MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
}

const LABELS: Array<[string, string]> = [
  ['slot', 'Waiting for other agents to finish'],
  ['memory', 'Waiting for free RAM'],
  ['rate_limit', "Waiting for the model's rate limit"],
  ['engine', 'Waiting for an agent process'],
]

describe('row 33: what a start waits for', () => {
  beforeEach(() => localStorage.clear())
  afterEach(() => vi.clearAllMocks())

  it.each(LABELS)('a running chat whose start waits for %s says so', (kind, label) => {
    const { getByText, queryByText } = renderRow({ running: true, start_wait: kind })
    expect(getByText(label)).toBeTruthy()
    expect(queryByText(/^Thinking/)).toBeNull()
  })

  it('an idle conductor whose dispatched starts wait for a session says so', () => {
    const { getByTestId } = renderRow({ running: false, start_wait: 'seat', last_message: 'dispatched' })
    expect(getByTestId('session-seat-wait').textContent).toBe('Waiting for a session to close')
  })

  it('a conductor whose own turn runs shows that turn, not the starts it dispatched', () => {
    const { getByText, queryByText } = renderRow({ running: true, start_wait: 'seat' })
    expect(getByText(/^Thinking/)).toBeTruthy()
    expect(queryByText('Waiting for a session to close')).toBeNull()
    expect(startWaitStatus({ running: true, start_wait: 'seat' })).toBeNull()
  })

  it('no field, and a kind with no words, keep the text the row had', () => {
    expect(renderRow({ running: true }).getByText(/^Thinking/)).toBeTruthy()
    expect(startWaitText('a-later-kind')).toBeNull()
  })

  it('the open chat shows it only while its turn is in flight', () => {
    expect(startWaitStatus({ running: true, start_wait: 'engine' })?.label).toBe('Waiting for an agent process')
    expect(startWaitStatus({ running: false, start_wait: 'seat' })).toBeNull()
    expect(startWaitStatus({ running: true })).toBeNull()
  })
})
