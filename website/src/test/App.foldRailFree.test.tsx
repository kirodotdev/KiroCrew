/**
 * The rail a fold holds compact can be freed (GPT P2 on r31). A 768px window
 * folded into two 384px segments holds the rail compact while the sessions
 * list is on screen (`foldHoldsRailCompact`). A press on the locked toggle
 * closes the list through requestSessionsListClose, which frees the rail, and
 * expands it, so the guide's Report issue step (shown_by shell.nav-toggle)
 * reaches an operable target.
 *
 * Harness as App.foldRailSnap.test.tsx: the real shell and nav rail, routed
 * pages mocked; the chat page stand-in registers its close as sessionsDrawer.ts does.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { useEffect, useLayoutEffect, useSyncExternalStore } from 'react'
import { setSessionsListOnScreen, registerSessionsListClose, __resetSessionsListOnScreen } from '../hooks/useSessionsListOnScreen'
import { render, screen, cleanup, waitFor, fireEvent, act } from '@testing-library/react'
import { setFocusModeEnabled, __resetFocusMode } from '../hooks/useFocusMode'
import userEvent from '@testing-library/user-event'
import { renderHook } from '@testing-library/react'
import { resolveGuideAction } from '../guide/guideActions'
import { useGuideStepTracker, resolveStepTarget, isGuideTargetVisible } from '../guide/useGuideStepTracker'
import { GUIDE_BUILD_DIGEST } from '../uiLocations/guidePlans.gen'
import { GUIDE_PLANS } from '../uiLocations/guidePlans.gen'
import { namedCeiling } from './namedCeiling'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { configureStore } from '@reduxjs/toolkit'
import dashboardReducer from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import notificationsReducer from '../store/notificationsSlice'
import instancesReducer, { setActiveId } from '../store/instancesSlice'
import App from '../App'
import { ThemeProvider } from '../hooks/useTheme'
import { api } from '../api/client'

const listMock = vi.hoisted(() => ({ open: true, closable: true, subs: new Set<() => void>() }))
const segmentsMock = vi.hoisted(() => ({ value: null as null | { x: number; width: number }[] }))
vi.mock('../hooks/useViewportSegments', async (orig) => ({
  ...(await orig<typeof import('../hooks/useViewportSegments')>()),
  useViewportSegments: () => segmentsMock.value,
}))
vi.mock('../hooks/useIsMobile', async (orig) => ({
  ...(await orig<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: () => false,
}))

// Mock the routed pages so App mounts without real page trees — the test
// asserts the NAV RAIL's rows, not page content.
vi.mock('../pages/ChatPage', () => ({ default: function ChatPageWithList() {
  // Stands in for the sessions drawer's publisher (sessionsDrawer.ts): the list
  // is on screen while the chat page shows it, and goes when the page goes.
  const open = useSyncExternalStore(cb => { listMock.subs.add(cb); return () => { listMock.subs.delete(cb) } }, () => listMock.open)
  useLayoutEffect(() => { setSessionsListOnScreen(open) }, [open])
  useLayoutEffect(() => () => setSessionsListOnScreen(false), [])
  // Optional call: on a tree without the close request the case fails on behaviour, not on a missing export.
  // Registered only while the page can close the list, as sessionsDrawer.ts does.
  useEffect(() => (listMock.closable ? registerSessionsListClose?.(() => { listMock.open = false; listMock.subs.forEach(s => s()); return true }) : undefined), [])
  return <div data-testid="chat-page" data-list={String(open)} />
} }))
vi.mock('../pages/apps/DiscoverPage', () => ({ default: () => <div data-testid="discover-page" /> }))
vi.mock('../pages/apps/LibraryPage', () => ({ default: () => <div data-testid="library-page" /> }))
vi.mock('../pages/AppPage', () => ({ default: () => <div data-testid="app-page" /> }))
vi.mock('../pages/AppDetailPage', () => ({ default: () => <div data-testid="app-detail-page" /> }))
vi.mock('../pages/MigrationPage', () => ({ default: () => <div data-testid="migration-page" /> }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/SettingsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
vi.mock('../pages/HooksPage', () => ({ default: () => null }))
vi.mock('../pages/CapabilitiesPage', () => ({ default: () => null }))
vi.mock('../pages/KnowledgePage', () => ({ default: () => null }))
vi.mock('../pages/DeveloperPage', () => ({ default: () => null }))
vi.mock('../pages/ArtifactsPage', () => ({ default: () => null }))
vi.mock('../pages/ArtifactDetailPage', () => ({ default: () => null }))
vi.mock('../pages/ArtifactDeployPage', () => ({ default: () => null }))
vi.mock('../pages/EmbedSettingsPage', () => ({ default: () => null }))
vi.mock('../pages/PopoutFrame', () => ({ default: () => null }))
vi.mock('../pages/ArtifactPopoutFrame', () => ({ default: () => null }))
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
    members: vi.fn().mockResolvedValue({ members: [] }),
    listRegistry: vi.fn().mockResolvedValue({ apps: [], categoryOrder: [], editorialSections: [] }),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    approvals: vi.fn().mockResolvedValue([]),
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
globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver

/** Renders App at /chat (nav rail visible, no store page mounted). */
let lastStore: ReturnType<typeof configureStore> | null = null
function renderApp() {
  const store = configureStore({
    reducer: {
      dashboard: dashboardReducer,
      chat: chatReducer,
      notifications: notificationsReducer,
      instances: instancesReducer,
    },
  })
  lastStore = store
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/chat']}>
            <App />
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>,
  )
  return qc
}

afterEach(() => { segmentsMock.value = null; listMock.open = true; listMock.closable = true; cleanup(); __resetSessionsListOnScreen(); localStorage.clear() })

/** Renders App and waits for its first reads and the nav rail to land. */
async function renderSettled(navPref: '0' | '1' = '0') {
  // The person's rail is expanded (`mc-nav` 0), so only the fold can take it compact.
  localStorage.setItem('mc-nav', navPref)
  const qc = renderApp()
  await waitFor(() => expect(vi.mocked(api.listApps)).toHaveBeenCalled())
  await waitFor(() => expect(screen.getByRole('button', { name: /sidebar|menu stays narrow|hide sessions list/i })).toBeInTheDocument())
  // App's shell issues its mount-time queries and lazy layers, and each answer
  // updates App: wait until all queries have answered, so none lands after the
  // test's last barrier (ThemeProvider's `custom-themes-catalog` never idles).
  await waitFor(
    () => expect(qc.isFetching({ predicate: q => q.queryKey[0] !== 'custom-themes-catalog' })).toBe(0),
    namedCeiling('SHELL_QUERIES_SETTLED', 5000),
  )
  return document.querySelector<HTMLElement>('[style*="grid-template-areas"]')!
}

const at = (id: string) => document.querySelector<HTMLElement>(`[data-ui-location="${id}"]`)

describe('a press on the rail toggle the fold holds compact', () => {
  it('closes the sessions list and expands the rail', async () => {
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    const grid = await renderSettled()
    expect(grid.style.gridTemplateColumns.startsWith('74px')).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: /hide sessions list to widen menu/i }))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toHaveAttribute('data-list', 'false'))
    await waitFor(() => expect(grid.style.gridTemplateColumns.startsWith('236px')).toBe(true))
    expect(localStorage.getItem('mc-nav')).toBe('0')
    // The rail is free, so no note explains a hold.
    expect(screen.queryByTestId('rail-lock-note')).toBeNull()
  })

  it('with the rail collapsed by choice, closing the list leaves the desktop rail compact', async () => {
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    const grid = await renderSettled('1')
    fireEvent.click(screen.getByRole('button', { name: /hide sessions list to widen menu/i }))
    await waitFor(() => expect(screen.getByTestId('chat-page')).toHaveAttribute('data-list', 'false'))
    expect(grid.style.gridTemplateColumns.startsWith('74px')).toBe(true)
    expect(localStorage.getItem('mc-nav')).toBe('1')
  })

  it('by keyboard, with the rail collapsed by choice, Enter closes the list and leaves the rail compact', async () => {
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    const grid = await renderSettled('1')
    const toggle = screen.getByRole('button', { name: /hide sessions list to widen menu/i })
    toggle.focus()
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(screen.getByTestId('chat-page')).toHaveAttribute('data-list', 'false'))
    expect(grid.style.gridTemplateColumns.startsWith('74px')).toBe(true)
    expect(localStorage.getItem('mc-nav')).toBe('1')
  })

  it('a pane covering the local chat frees the rail the hidden list held', async () => {
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    const grid = await renderSettled()
    expect(grid.style.gridTemplateColumns.startsWith('74px')).toBe(true)
    act(() => { lastStore!.dispatch(setActiveId('remote-1')) })
    await waitFor(() => expect(grid.style.gridTemplateColumns.startsWith('236px')).toBe(true))
    expect(screen.queryByRole('button', { name: /hide sessions list to widen menu/i })).toBeNull()
  })

  it('keeps the rail and the saved preference when the page cannot close the list', async () => {
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    listMock.closable = false
    const grid = await renderSettled()
    localStorage.setItem('mc-nav', '1')
    fireEvent.click(screen.getByRole('button', { name: /menu stays narrow/i }))
    expect(screen.getByTestId('chat-page')).toHaveAttribute('data-list', 'true')
    expect(grid.style.gridTemplateColumns.startsWith('74px')).toBe(true)
    expect(localStorage.getItem('mc-nav')).toBe('1')
    // The hold stays, so the press says why and its description promises no close.
    expect(screen.getByTestId('rail-lock-note')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /menu stays narrow/i })).not.toHaveAttribute('aria-describedby')
  })

  it('lets the ui.show plan for Report issue reach an operable target', async () => {
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    await renderSettled()
    // The plan's revealer comes before its target; other steps may sit between them.
    const steps = GUIDE_PLANS['shell.report-problem'].placements.find(p => p.viewport === 'desktop')!.steps
    const revealer = steps.findIndex(s => s.location === 'shell.nav-toggle')
    const target = steps.findIndex(s => s.location === 'shell.report-problem')
    expect(revealer).toBeGreaterThanOrEqual(0)
    expect(target).toBeGreaterThan(revealer)
    // Locked, the target sits in the compact rail's inert block.
    expect(at('shell.report-problem')?.closest('[inert]')).not.toBeNull()
    // The guide points at the revealer and the person presses it.
    fireEvent.click(at(steps[revealer].location!)!)
    await waitFor(() => expect(at(steps[target].location!)?.closest('[inert]')).toBeNull())
  })

  it('a roomy fold (951px book) with no sessions and the rail collapsed by choice keeps Report issue behind "Expand sidebar"', async () => {
    // 475.5px fits the 236px rail and the 180px list, so nothing holds the rail
    // and the no-sessions icon row does not apply (find_ui's directions say the same).
    segmentsMock.value = [{ x: 0, width: 475.5 }, { x: 475.5, width: 475.5 }]
    listMock.closable = false
    localStorage.setItem('mc-nav', '1')
    renderApp()
    const toggle = await screen.findByRole('button', { name: /expand sidebar/i })
    await waitFor(() => expect(at('shell.report-problem')?.closest('[inert]')).not.toBeNull())
    fireEvent.click(toggle)
    await waitFor(() => expect(at('shell.report-problem')?.closest('[inert]')).toBeNull())
  })

  it('in focus mode the rail is an overlay: no hold, and its toggle neither closes nor unpins the list', async () => {
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    setFocusModeEnabled(true, { echo: false })
    try {
      localStorage.setItem('mc-nav', '0')
      renderApp()
      await waitFor(() => expect(vi.mocked(api.listApps)).toHaveBeenCalled())
      // The focus-mode rail sits in its hover peek, so its toggle is queried hidden.
      const toggle = await screen.findByRole('button', { hidden: true, name: /collapse sidebar|hide sessions list|menu stays narrow/i })
      // The ordinary name, not the held one that promises to hide the list.
      expect(toggle).toHaveAccessibleName(/collapse sidebar/i)
      fireEvent.click(toggle)
      await waitFor(() => expect(localStorage.getItem('mc-nav')).toBe('1'))
      expect(screen.getByTestId('chat-page')).toHaveAttribute('data-list', 'true')
    } finally {
      act(() => { __resetFocusMode() })
    }
  })

  it('with no sessions the held narrow rail still lets a keyboard open Report issue', async () => {
    // Folded 768px (two 384px segments), no sessions: the list cannot close, so the
    // rail stays narrow. On main the toggle widens the rail and Report issue is reachable
    // (evidence/probe-main.log); here it must be reachable without widening.
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    listMock.closable = false
    const grid = await renderSettled()
    fireEvent.click(screen.getByRole('button', { name: /menu stays narrow/i }))
    expect(grid.style.gridTemplateColumns.startsWith('74px')).toBe(true)
    expect(document.querySelectorAll('[data-ui-location="shell.report-problem"]')).toHaveLength(1)
    const report = at('shell.report-problem')!
    expect(report.closest('[inert]')).toBeNull()
    expect(report).toHaveAccessibleName(/report a problem/i)
    act(() => { report.focus() })
    expect(document.activeElement).toBe(report)
    await userEvent.keyboard('{Enter}')
    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument())
    // The rail and the list did not move to make room.
    expect(grid.style.gridTemplateColumns.startsWith('74px')).toBe(true)
    expect(screen.getByTestId('chat-page')).toHaveAttribute('data-list', 'true')
  })

  it('with no sessions the held narrow rail keeps Star us and Discord reachable by keyboard, once each', async () => {
    segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
    listMock.closable = false
    const grid = await renderSettled()
    const star = document.querySelectorAll<HTMLAnchorElement>('a[href="https://github.com/kirodotdev/KiroCrew"]')
    const discord = document.querySelectorAll<HTMLAnchorElement>('a[href="https://kiro.dev/discord/"]')
    expect(star).toHaveLength(1)
    expect(discord).toHaveLength(1)
    for (const link of [star[0], discord[0]]) {
      expect(link.closest('[inert]')).toBeNull()
      expect(link).toHaveAttribute('target', '_blank')
      expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    }
    expect(star[0]).toHaveAccessibleName(/Star Kiro Crew on GitHub/i)
    expect(discord[0]).toHaveAccessibleName(/discord/i)
    // Tab moves Star us -> Report issue -> Discord. No link is pressed, so nothing navigates.
    act(() => { star[0].focus() })
    expect(document.activeElement).toBe(star[0])
    await userEvent.tab()
    expect(document.activeElement).toBe(at('shell.report-problem'))
    await userEvent.tab()
    expect(document.activeElement).toBe(discord[0])
    // The fold geometry did not move.
    expect(grid.style.gridTemplateColumns.startsWith('74px')).toBe(true)
    expect(screen.getByTestId('chat-page')).toHaveAttribute('data-list', 'true')
  })

  it('with no sessions the Report issue guide passes its toggle step, since the target is already shown', async () => {
    const box = { top: 10, left: 10, width: 32, height: 32, right: 42, bottom: 42, x: 10, y: 10, toJSON: () => ({}) } as DOMRect
    const rectSpy = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(box)
    try {
      segmentsMock.value = [{ x: 0, width: 384 }, { x: 384, width: 384 }]
      listMock.closable = false
      await renderSettled()
      const r = resolveGuideAction({ id: 'ui.show', params: { location_id: 'shell.report-problem' }, build_digest: GUIDE_BUILD_DIGEST })
      if (!r.ok) throw new Error(r.reason)
      const [toggleStep, reportStep] = r.action.steps
      expect(toggleStep.target).toEqual({ kind: 'location', id: 'shell.nav-toggle' })
      const onObserved = vi.fn(() => true)
      const tracker = renderHook(() => useGuideStepTracker({
        stepId: 's0', step: toggleStep, enabled: true, suppressMissing: false, reduceMotion: true, onObserved, onMissing: () => true,
      }))
      await waitFor(() => expect(onObserved).toHaveBeenCalled(), { timeout: 3000 })
      tracker.unmount()
      expect(isGuideTargetVisible(resolveStepTarget(reportStep))).toBe(true)
    } finally {
      rectSpy.mockRestore()
    }
  })

  it('an ordinary narrow rail keeps Report issue in its hidden row, behind the toggle as before', async () => {
    listMock.closable = false
    localStorage.setItem('mc-nav', '1')
    renderApp()
    await waitFor(() => expect(at('shell.report-problem')?.closest('[inert]')).not.toBeNull())
    expect(document.querySelectorAll('[data-ui-location="shell.report-problem"]')).toHaveLength(1)
  })

  it('leaves the unlocked toggle as before: it collapses the rail and keeps the list', async () => {
    const grid = await renderSettled()
    fireEvent.click(screen.getByRole('button', { name: /collapse sidebar/i }))
    await waitFor(() => expect(grid.style.gridTemplateColumns.startsWith('74px')).toBe(true))
    expect(screen.getByTestId('chat-page')).toHaveAttribute('data-list', 'true')
    expect(localStorage.getItem('mc-nav')).toBe('1')
  })
})
