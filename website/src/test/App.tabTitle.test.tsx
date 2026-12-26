/**
 * The main window's browser tab title names where you are, detail first, the
 * same way the popout windows do (`{{label}} — {{productName}}`): the session
 * title, then the panel, then the product, with the attention count kept in
 * front so it survives tab truncation. While a remote crew's pane fills the
 * page, that crew's registry name stands in for the hidden local detail. A
 * labelled gateway (`dashboard.instance_label`) names itself before the product
 * and in its favicon, and before the app loads.
 */
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, it, expect, vi, beforeAll, onTestFinished } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer, { addSlotOptimistic, markSlotUnread } from '../store/dashboardSlice'
import chatReducer, { setActiveSlot } from '../store/chatSlice'
import notificationsReducer from '../store/notificationsSlice'
import instancesReducer, { setActiveId } from '../store/instancesSlice'
import { api } from '../api/client'
import App from '../App'
import { ThemeProvider } from '../hooks/useTheme'
import { BrandingProvider } from '../hooks/useBranding'
import type { ChatSlot } from '../types'
import { namedCeiling } from './namedCeiling'
import { loadShellParts } from './shellLazyParts'
import { i18next } from '../i18n/all'
import { labelCurrentRouteEntry } from '../lib/routeHistoryLabels'

// Counts shell renders: `useAppShell` runs once per render of the whole shell.
const shellRenders = vi.hoisted(() => ({ count: 0 }))
vi.mock('../shell/appShell', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../shell/appShell')>()
  return { ...actual, useAppShell: () => { shellRenders.count++; return actual.useAppShell() } }
})
// The real writer, watched: what the shell names the history entry on screen.
vi.mock('../lib/routeHistoryLabels', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../lib/routeHistoryLabels')>()
  return { ...actual, labelCurrentRouteEntry: vi.fn(actual.labelCurrentRouteEntry) }
})
vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../components/StartupModules', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => <div data-testid="schedule-page">SchedulePage</div> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {}, subscribeSubagents: () => {}, forceReconnect: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../hooks/useDashboardHealthProbe', () => ({ useDashboardHealthProbe: () => {} }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span>, Lightbox: () => null }))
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
    approvals: vi.fn().mockResolvedValue([]),
    branding: vi.fn().mockResolvedValue({ bot_name: 'Kiro Crew', avatar: '/logo.png' }),
    // These reads retry on a 1s, 2s, 4s backoff through a failure, and each
    // settled retry renders the shell, so they are answered.
    themes: vi.fn().mockResolvedValue({ themes: [] }),
    members: vi.fn().mockResolvedValue({ members: [] }),
    configPending: vi.fn().mockResolvedValue({ enforcing: false, count: 0, pending: [] }),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class extends Error { status: number; constructor(s: number, m: string) { super(m); this.status = s } },
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation(query => ({
    matches: false, media: query, onchange: null,
    addListener: vi.fn(), removeListener: vi.fn(),
    addEventListener: vi.fn(), removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

beforeAll(async () => { await loadShellParts() }, 30_000)

let queryClient: QueryClient

async function renderAt(route: string) {
  const store = configureStore({
    reducer: {
      dashboard: dashboardReducer,
      chat: chatReducer,
      notifications: notificationsReducer,
      instances: instancesReducer,
    },
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  queryClient = qc
  render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <BrandingProvider>
          <ThemeProvider>
            <MemoryRouter initialEntries={[route]}>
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

// Everything the shell starts at mount re-renders it once when it lands: the
// queries, and the 600ms timer that retires the entrance class when no
// `animationend` arrives (jsdom plays no animation). A render-count snapshot
// is taken only once the entrance is retired and every query is idle.
const SHELL_SETTLED = namedCeiling('SHELL_SETTLED', 5000)
async function shellSettled() {
  const shell = screen.getByTestId('dashboard-shell')
  fireEvent.animationEnd(shell, { animationName: 'rise' })
  await waitFor(() => {
    expect(shell).not.toHaveClass('animate-rise')
    expect(queryClient.isFetching()).toBe(0)
  }, SHELL_SETTLED)
}

const slot = (key: string, title: string) => ({ key, title, agent: 'kirocrew' }) as unknown as ChatSlot

describe('main window tab title', () => {
  it('names the active session, then Chat, then the product', async () => {
    const store = await renderAt('/chat')
    act(() => {
      store.dispatch(addSlotOptimistic(slot('s1', 'Fix the login page')))
      store.dispatch(setActiveSlot('s1'))
    })
    await waitFor(() => expect(document.title).toBe('Fix the login page — Chat — Kiro Crew'))
  })

  it('retitles the tab on a session switch without rendering the whole shell again', async () => {
    const store = await renderAt('/chat')
    act(() => {
      store.dispatch(addSlotOptimistic(slot('s1', 'Fix the login page')))
      store.dispatch(addSlotOptimistic(slot('s2', 'Other work')))
      store.dispatch(setActiveSlot('s1'))
    })
    await waitFor(() => expect(document.title).toBe('Fix the login page — Chat — Kiro Crew'))
    await shellSettled()
    const before = shellRenders.count
    act(() => { store.dispatch(setActiveSlot('s2')) })
    await waitFor(() => expect(document.title).toBe('Other work — Chat — Kiro Crew'))
    expect(shellRenders.count).toBe(before)
  })

  it('switches to a session in another project without rendering the whole shell again', async () => {
    // The 600ms entrance backstop in appShell renders the shell once more even
    // after shellSettled's `animationend` has retired the class, so on a runner
    // slower than 600ms that render lands inside the counted switch. Hold it
    // from mount and fire it before the snapshot.
    const realSetTimeout = window.setTimeout.bind(window)
    const backstop: Array<() => void> = []
    const spy = vi.spyOn(window, 'setTimeout').mockImplementation(((fn: () => void, ms?: number, ...args: unknown[]) => {
      if (ms !== 600) return realSetTimeout(fn, ms, ...args)
      backstop.push(fn)
      return 0
    }) as typeof window.setTimeout)
    onTestFinished(() => spy.mockRestore())
    const store = await renderAt('/chat')
    const inProject = (key: string, title: string, project: string) => ({ key, title, agent: 'kirocrew', project }) as unknown as ChatSlot
    act(() => {
      store.dispatch(addSlotOptimistic(inProject('p1', 'Fix the login page', '/work/a')))
      store.dispatch(addSlotOptimistic(inProject('p2', 'Other work', '/work/b')))
      store.dispatch(setActiveSlot('p1'))
    })
    await waitFor(() => expect(document.title).toBe('Fix the login page — Chat — Kiro Crew'))
    await shellSettled()
    expect(backstop).toHaveLength(1)
    act(() => { backstop.splice(0).forEach(fire => fire()) })
    const before = shellRenders.count
    act(() => { store.dispatch(setActiveSlot('p2')) })
    await waitFor(() => expect(document.title).toBe('Other work — Chat — Kiro Crew'))
    expect(shellRenders.count).toBe(before)
  })

  it('names Chat alone when no session is selected', async () => {
    await renderAt('/chat')
    await waitFor(() => expect(document.title).toBe('Chat — Kiro Crew'))
  })

  it('names Chat alone while the active session still carries the backend placeholder', async () => {
    const store = await renderAt('/chat')
    act(() => {
      store.dispatch(addSlotOptimistic(slot('s1', 'New Session…')))
      store.dispatch(setActiveSlot('s1'))
    })
    await waitFor(() => expect(document.title).toBe('Chat — Kiro Crew'))
  })

  it('names the tab and the history entry in the new language on the switch itself, with no repaint from above', async () => {
    // A store-driven re-render that lands between the switch and the
    // provider's repaint bails out, keeping the new label but dropping the
    // effects that hand it on; following the switch itself closes that.
    await renderAt('/chat')
    await waitFor(() => expect(document.title).toBe('Chat — Kiro Crew'))
    await shellSettled()
    expect(labelCurrentRouteEntry).toHaveBeenLastCalledWith('Chat')
    try {
      await act(async () => { await i18next.changeLanguage('ja') })
      const chat = i18next.t('app.tab_title_chat')
      expect(chat).not.toBe('Chat')
      expect(document.title).toBe(`${chat} — Kiro Crew`)
      expect(labelCurrentRouteEntry).toHaveBeenLastCalledWith(chat)
    } finally {
      await act(async () => { await i18next.changeLanguage('en') })
    }
  })

  it('names the panel on any other page', async () => {
    await renderAt('/schedule')
    await waitFor(() => expect(document.title).toBe('Schedule — Kiro Crew'))
  })

  it('keeps the attention count first', async () => {
    const store = await renderAt('/chat')
    act(() => {
      store.dispatch(addSlotOptimistic(slot('s1', 'Fix the login page')))
      store.dispatch(addSlotOptimistic(slot('s2', 'Other work')))
      store.dispatch(setActiveSlot('s1'))
      store.dispatch(markSlotUnread('s2'))
    })
    await waitFor(() => expect(document.title).toMatch(/^\(\d+\) Fix the login page — Chat — Kiro Crew$/))
  })

  it("leaves a pop-out window's own title alone when the attention count changes", async () => {
    const original = window.location.pathname + window.location.search
    window.history.replaceState(null, '', '/popout/chat/s1?sid=s1')
    onTestFinished(() => window.history.replaceState(null, '', original))
    const store = await renderAt('/popout/chat/s1?sid=s1')
    act(() => {
      store.dispatch(addSlotOptimistic(slot('s1', 'Fix the login page')))
      store.dispatch(addSlotOptimistic(slot('s2', 'Other work')))
    })
    await waitFor(() => expect(document.title).toBe('Fix the login page — Kiro Crew'))
    act(() => { store.dispatch(markSlotUnread('s2')) })
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(document.title).toBe('Fix the login page — Kiro Crew')
  })

  it('names the remote crew whose pane fills the page, and the local page again on Local', async () => {
    const noCrews = { instances: [], warm_set_cap: 5 }
    vi.mocked(api.listInstances).mockResolvedValue({ ...noCrews, instances: [{ id: 'lab-1', name: 'Lab box' }] } as never)
    onTestFinished(() => { vi.mocked(api.listInstances).mockResolvedValue(noCrews as never) })
    const store = await renderAt('/schedule')
    act(() => { store.dispatch(setActiveId('lab-1')) })
    await waitFor(() => expect(document.title).toBe('Lab box — Kiro Crew'))
    act(() => { store.dispatch(setActiveId(null)) })
    await waitFor(() => expect(document.title).toBe('Schedule — Kiro Crew'))
  })

  it('names a labelled gateway between the page and the product, a remote crew\'s pane included', async () => {
    const noCrews = { instances: [], warm_set_cap: 5 }
    vi.mocked(api.branding).mockResolvedValue({ bot_name: 'Kiro Crew', avatar: '/logo.png', instance_label: 'Pod A' })
    vi.mocked(api.listInstances).mockResolvedValue({ ...noCrews, instances: [{ id: 'lab-1', name: 'Lab box' }] } as never)
    onTestFinished(() => {
      vi.mocked(api.branding).mockResolvedValue({ bot_name: 'Kiro Crew', avatar: '/logo.png' })
      vi.mocked(api.listInstances).mockResolvedValue(noCrews as never)
      localStorage.removeItem('mc-instance-label')
    })
    const store = await renderAt('/schedule')
    await waitFor(() => expect(document.title).toBe('Schedule — Pod A — Kiro Crew'))
    expect(localStorage.getItem('mc-instance-label')).toBe('Pod A')
    act(() => { store.dispatch(setActiveId('lab-1')) })
    await waitFor(() => expect(document.title).toBe('Lab box — Pod A — Kiro Crew'))
  })

  it("draws a labelled gateway's favicon from its initial, in a tab that never paints", async () => {
    // A background tab runs no animation frames, and its icon is what finds it.
    const raf = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => 0)
    const icon = document.createElement('link')
    icon.rel = 'icon'
    icon.href = '/logo.png'
    document.head.prepend(icon)
    vi.mocked(api.branding).mockResolvedValue({ bot_name: 'Kiro Crew', avatar: '/logo.png', instance_label: 'pod-a' })
    onTestFinished(() => {
      raf.mockRestore()
      icon.remove()
      vi.mocked(api.branding).mockResolvedValue({ bot_name: 'Kiro Crew', avatar: '/logo.png' })
      localStorage.removeItem('mc-instance-label')
    })
    await renderAt('/schedule')
    await waitFor(() => expect(icon.href).toMatch(/^data:image\/svg\+xml,/))
    expect(decodeURIComponent(icon.href)).toContain('>P</text>')
  })

  it('names a labelled gateway before the app loads, from the label it last served', () => {
    const html = readFileSync(path.resolve(__dirname, '..', '..', 'index.html'), 'utf8')
    const line = html.split('\n').find(l => l.includes("localStorage.getItem('mc-instance-label')"))
    expect(line).toBeDefined()
    localStorage.setItem('mc-instance-label', 'Pod A')
    document.title = 'Kiro Crew'
    onTestFinished(() => { localStorage.removeItem('mc-instance-label') })
    new Function(line!)()
    expect(document.title).toBe('Pod A — Kiro Crew')
  })
})
