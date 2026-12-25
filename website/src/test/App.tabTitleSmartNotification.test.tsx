/**
 * The tab title's attention count follows the Smart notification setting at
 * once, in both directions, while the Redux state does not change at all.
 *
 * The setting lives outside the store (the config query, kept in storage with a
 * window event). The Notifications surface's count is a memoized selector, so
 * reading the setting inside it answered the unchanged root state from cache:
 * a flip left the title on the old count until some unrelated dispatch. The
 * title host now subscribes to the setting and passes it in.
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import notificationsReducer, { addNotification } from '../store/notificationsSlice'
import instancesReducer from '../store/instancesSlice'
import App from '../App'
import { ThemeProvider } from '../hooks/useTheme'
import { BrandingProvider } from '../hooks/useBranding'
import { keepSmartNotification, SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import { loadShellParts } from './shellLazyParts'

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../components/StartupModules', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {}, subscribeSubagents: () => {}, forceReconnect: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../hooks/useDashboardHealthProbe', () => ({ useDashboardHealthProbe: () => {} }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))
vi.mock('../api/client', () => ({
  api: {
    // A config with no `dashboard` section keeps the value last read, so the
    // flips below are the only thing that moves the setting.
    kirocrewConfig: vi.fn(async () => ({})),
    chatSlots: vi.fn(async () => []),
    notifications: vi.fn(async () => ({ notifications: [] })),
    notificationInbox: vi.fn(async () => ({ enabled: true, items: [] })),
    pendingQuestions: vi.fn(async () => []),
    status: vi.fn(async () => ({ uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 })),
    sessionsUsage: vi.fn(async () => ({ usage: { available: false } })),
    listApps: vi.fn(async () => []),
    system: vi.fn(async () => ({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 })),
    chatSlotAgent: vi.fn(async () => ({})),
    chatSlotReasoningEffort: vi.fn(async () => ({})),
    chatSlotModel: vi.fn(async () => ({})),
    chatMode: vi.fn(async () => ({})),
    listInstances: vi.fn(async () => ({ instances: [], warm_set_cap: 5 })),
    approvals: vi.fn(async () => []),
    branding: vi.fn(async () => ({ bot_name: 'Kiro Crew', avatar: '/logo.png' })),
    themes: vi.fn(async () => ({ themes: [] })),
    members: vi.fn(async () => ({ members: [] })),
    configPending: vi.fn(async () => ({ enforcing: false, count: 0, pending: [] })),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class extends Error { status: number; constructor(s: number, m: string) { super(m); this.status = s } },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn((query: string) => ({
    matches: false, media: query, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

beforeAll(async () => { await loadShellParts() }, 30_000)
beforeEach(() => { vi.resetAllMocks() })
afterEach(() => { localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY) })

async function renderShell() {
  const store = configureStore({
    reducer: {
      dashboard: dashboardReducer,
      chat: chatReducer,
      notifications: notificationsReducer,
      instances: instancesReducer,
    },
  })
  // One unread ordinary note with no inbox stamp: counted with the setting off,
  // not with it on (nothing waits on the person).
  store.dispatch(addNotification({ kind: 'agent', title: 'Done', body: '', ts: '1700000000.1' }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <BrandingProvider>
          <ThemeProvider>
            <MemoryRouter initialEntries={['/schedule']}>
              <App />
            </MemoryRouter>
          </ThemeProvider>
        </BrandingProvider>
      </QueryClientProvider>
    </Provider>,
  )
  await act(async () => { await loadShellParts() })
  return store
}

/** Another tab wrote the kept value: only the storage event reaches this one. */
function flipFromAnotherTab(on: boolean) {
  localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, on ? '1' : '0')
  window.dispatchEvent(new StorageEvent('storage', { key: SMART_NOTIFICATION_CACHE_KEY }))
}

describe('tab title attention and the Smart notification setting', () => {
  it('drops and restores the count at once when this window flips the setting', async () => {
    const store = await renderShell()
    expect(document.title).toMatch(/^\(1\) /)
    const state = store.getState()

    act(() => { keepSmartNotification(true) })
    expect(store.getState()).toBe(state)
    expect(document.title).not.toMatch(/^\(\d+\) /)

    act(() => { keepSmartNotification(false) })
    expect(store.getState()).toBe(state)
    expect(document.title).toMatch(/^\(1\) /)
  })

  it('follows a flip made in another tab, in both directions', async () => {
    const store = await renderShell()
    expect(document.title).toMatch(/^\(1\) /)
    const state = store.getState()

    act(() => { flipFromAnotherTab(true) })
    expect(store.getState()).toBe(state)
    expect(document.title).not.toMatch(/^\(\d+\) /)

    act(() => { flipFromAnotherTab(false) })
    expect(store.getState()).toBe(state)
    expect(document.title).toMatch(/^\(1\) /)
  })
})
