/**
 * The nav rail's Apps section folds from its own header, pinned at the App
 * level: real shell, real rail, mocked pages.
 *
 * - On the expanded rail the "Apps" header is a disclosure named "Apps". One
 *   click puts Discover, Library, every app row and the "N more" row away and
 *   keeps the header; a second click brings them back. An absent key reads as
 *   open, and the choice survives a remount (`mc-apps-section-open`).
 * - Put away, the header carries the "N more" row's mark while a hidden app
 *   has an update.
 * - The icon rail draws no header, so it lists its rows whatever is stored.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, waitFor, fireEvent, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import App from '../App'
import { api } from '../api/client'

vi.mock('../pages/ChatPage', () => ({ default: () => null }))
vi.mock('../pages/AppDetailPage', () => ({ default: () => null }))
vi.mock('../pages/apps/DiscoverPage', () => ({ default: () => null }))
vi.mock('../pages/apps/LibraryPage', () => ({ default: () => null }))
vi.mock('../pages/AppPage', () => ({ default: () => null }))
vi.mock('../pages/MigrationPage', () => ({ default: () => null }))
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
// The rail's update marks read the registry, which waits for the gateway to
// read as online; this stub's socket opens on mount.
vi.mock('../hooks/useWebSocket', async () => {
  const { useEffect } = await import('react')
  const { useDispatch } = await import('react-redux')
  const { sseConnected } = await import('../store/dashboardSlice')
  return {
    useWebSocket: () => {
      const dispatch = useDispatch()
      useEffect(() => { dispatch(sseConnected()) }, [dispatch])
      return { subscribeLogs: () => {}, subscribeSubagents: () => {}, forceReconnect: () => {} }
    },
  }
})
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
  value: vi.fn().mockImplementation((query: string) => ({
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

const SECTION_KEY = 'mc-apps-section-open'

/** An installed app with a UI page, so it gets a sidebar row. */
const mkApp = (name: string) => ({
  name,
  displayName: name[0].toUpperCase() + name.slice(1),
  enabled: true,
  origin: 'local',
  lifecycle: 'gateway',
  source: `/home/dev/apps/${name}`,
  manifest: { ui: { entry: 'index.mjs', pages: [{ route: '/', label: name[0].toUpperCase() + name.slice(1) }] } },
})
/** More apps than the list shows before its "N more" row. */
const APPS = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel'].map(mkApp)

function renderRail(registry: object[] = []) {
  vi.mocked(api.listApps).mockResolvedValue(APPS)
  vi.mocked(api.listRegistry).mockResolvedValue({ apps: registry, categoryOrder: [], editorialSections: [] } as never)
  return renderWithProviders(<App />, { route: '/chat' })
}

const header = () => screen.getByTestId('apps-section-toggle')
const row = (name: string) => screen.queryByRole('button', { name })
/** The "N more" row, by the fuller title it carries on either rail. */
const moreRow = () => screen.queryByTitle(/^Show \d+ more apps$/)
const railReady = () => waitFor(() => expect(row('Alpha')).toBeInTheDocument())

describe('nav rail: the Apps section folds from its header', () => {
  beforeEach(() => {
    localStorage.clear()
    // The expanded rail; an absent `mc-nav` is the icon rail.
    localStorage.setItem('mc-nav', '0')
  })

  it('puts Discover, Library, the app rows and "N more" away behind the header and brings them back', async () => {
    renderRail()
    await railReady()
    expect(header()).toHaveAccessibleName('Apps')
    expect(header()).toHaveAttribute('aria-expanded', 'true')
    expect(row('Discover')).toBeInTheDocument()
    expect(row('Library')).toBeInTheDocument()
    expect(moreRow()).toBeInTheDocument()

    fireEvent.click(header())
    expect(header()).toHaveAttribute('aria-expanded', 'false')
    expect(localStorage.getItem(SECTION_KEY)).toBe('0')
    // Discover and Library leave through their own exit, so all four wait.
    await waitFor(() => {
      expect(row('Alpha')).toBeNull()
      expect(row('Discover')).toBeNull()
      expect(row('Library')).toBeNull()
      expect(moreRow()).toBeNull()
    })
    expect(header()).toHaveAccessibleName('Apps')

    fireEvent.click(header())
    expect(header()).toHaveAttribute('aria-expanded', 'true')
    expect(localStorage.getItem(SECTION_KEY)).toBe('1')
    await railReady()
    expect(row('Discover')).toBeInTheDocument()
    expect(row('Library')).toBeInTheDocument()
    expect(moreRow()).toBeInTheDocument()
  })

  it('stays put away across a reload', async () => {
    const first = renderRail()
    await railReady()
    fireEvent.click(header())
    await waitFor(() => expect(row('Alpha')).toBeNull())
    first.unmount()

    renderRail()
    // Discover and Library need no apps read: they are drawn with the header.
    expect(await screen.findByTestId('apps-section-toggle')).toHaveAttribute('aria-expanded', 'false')
    expect(row('Discover')).toBeNull()
    expect(row('Library')).toBeNull()
    fireEvent.click(header())
    await railReady()
  })

  it('marks the header while a put-away app has an update, and leaves the mark to the row once open', async () => {
    localStorage.setItem(SECTION_KEY, '0')
    renderRail([{ name: 'alpha', displayName: 'alpha', version: '9.9.9', updateAvailable: true }])

    expect(await screen.findByTestId('apps-section-toggle-hidden-marks'))
      .toHaveAccessibleName('A hidden app has an update or needs attention')
    expect(header()).toHaveAccessibleName('Apps')
    expect(await within(header()).findByText('1')).toBeInTheDocument()

    fireEvent.click(header())
    await screen.findByTestId('app-rail-update-mark')
    expect(screen.queryByTestId('apps-section-toggle-hidden-marks')).toBeNull()
  })

  it('moves the updates count to the header while put away, for an app unpinned from the rail too', async () => {
    // Unpinned, alpha has no row, so no row mark reaches the header's dot.
    localStorage.setItem('mc-app-nav-hidden', JSON.stringify(['app-alpha']))
    localStorage.setItem(SECTION_KEY, '0')
    renderRail([{ name: 'alpha', displayName: 'alpha', version: '9.9.9', updateAvailable: true }])

    // The pill Discover's row carries, named for its count, is what the
    // header's description points at; the name stays the label.
    const pill = await within(header()).findByLabelText('1 update')
    expect(pill).toHaveTextContent('1')
    expect(document.getElementById(header().getAttribute('aria-describedby') ?? '')).toContainElement(pill)
    expect(header()).toHaveAccessibleName('Apps')
    expect(screen.queryByTestId('apps-section-toggle-hidden-marks')).toBeNull()

    fireEvent.click(header())
    expect(await screen.findByRole('button', { name: 'Discover 1 update' })).toBeInTheDocument()
    expect(within(header()).queryByText('1')).toBeNull()
    expect(header()).not.toHaveAttribute('aria-describedby')
  })

  it('carries the updates count on the header with Discover turned off, and hands it back to Library', async () => {
    // "Show Discover in the sidebar" off: open, the count rides Library.
    localStorage.setItem('mc-app-nav-hidden', JSON.stringify(['apps']))
    localStorage.setItem(SECTION_KEY, '0')
    renderRail([{ name: 'alpha', displayName: 'alpha', version: '9.9.9', updateAvailable: true }])

    expect(await within(header()).findByLabelText('1 update')).toHaveTextContent('1')
    fireEvent.click(header())
    const library = await screen.findByRole('button', { name: /^Library/ })
    expect(await within(library).findByText('1')).toBeInTheDocument()
    expect(within(header()).queryByLabelText('1 update')).toBeNull()
    expect(screen.queryByRole('button', { name: /^Discover/ })).toBeNull()
  })

  it('keeps the icon rail listing its rows: it draws no header to click', async () => {
    localStorage.removeItem('mc-nav')
    localStorage.setItem(SECTION_KEY, '0')
    renderRail()
    await railReady()
    expect(screen.queryByTestId('apps-section-toggle')).toBeNull()
    expect(row('Discover')).toBeInTheDocument()
    expect(row('Library')).toBeInTheDocument()
  })
})
