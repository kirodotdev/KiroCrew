/**
 * Coverage for the App shell surfaces that no other App.*.test.tsx reaches:
 *
 * - the header capsule's resource-posture segment and the system-metrics
 *   segment's error / no-totals branches
 * - the Kiro credits modal with a bonus pool and a signed-in identity
 * - the notification popover's pointer-outside and route-change dismissals
 * - the old /developer route and the Electron native-menu bridges
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => <div data-testid="logs-page">LogsPage</div> }))
vi.mock('../pages/DeveloperPage', () => ({ default: () => <div data-testid="developer-page">DeveloperPage</div> }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/CapabilitiesPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
// The real hook marks the gateway connected when its socket opens; this stub's
// socket opens on mount, since a status reply alone never reads as online.
vi.mock('../hooks/useWebSocket', async () => {
  const { useEffect } = await import('react')
  const { useDispatch } = await import('react-redux')
  const { sseConnected } = await import('../store/dashboardSlice')
  return {
    useWebSocket: () => {
      const dispatch = useDispatch()
      useEffect(() => { dispatch(sseConnected()) }, [dispatch])
      return { subscribeLogs: () => {} }
    },
  }
})
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({}),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { available: false } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({}),
    themes: vi.fn().mockResolvedValue({ themes: [] }),
    themeBoot: vi.fn().mockResolvedValue({ mode: '', color: '', onboarded: true, import_onboarded: true }),
    updateThemeConfig: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    patchConfig: vi.fn().mockResolvedValue({}),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    // The left dock reads the roster; an empty one keeps its notice out of these frames.
    members: vi.fn().mockResolvedValue({ members: [] }),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    changelog: vi.fn().mockResolvedValue({ content: '' }),
    applyUpdate: vi.fn().mockResolvedValue({}),
    cancelUpdate: vi.fn().mockResolvedValue({}),
    setAutoUpdate: vi.fn().mockResolvedValue({}),
    kirocrewConfig: vi.fn().mockResolvedValue({ auto_update: true }),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {},
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: query === '(prefers-color-scheme: dark)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })),
})

globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as typeof ResizeObserver

import App from '../App'
import { api } from '../api/client'

/** The status the shell reads on mount: an update exists. */
const STATUS = {
  uptime: '1h', sessions: 0, messages: 0, version: '0.4.0',
  update_available: true, update_can_apply: true,
}

type ElectronBridge = {
  setDevMode?: (v: boolean) => void
  onNavigate?: (cb: (path: string) => void) => () => void
  onFullScreenChanged?: (cb: (fs: boolean) => void) => () => void
  setBadgeCount?: (n: number) => void
}
const setElectronBridge = (bridge: ElectronBridge | undefined) => {
  ;(window as Window & { electronAPI?: ElectronBridge }).electronAPI = bridge
}

/** Mark first run complete so no onboarding chapter covers the shell. */
function completeFirstRun() {
  localStorage.setItem('mc-onboarded', '1')
  localStorage.setItem('mc-import-onboarded', '1')
  localStorage.setItem('mc-privacy-acked', '1')
}

beforeEach(() => {
  localStorage.clear()
  completeFirstRun()
  setElectronBridge(undefined)
  vi.mocked(api.status).mockResolvedValue(STATUS as never)
  vi.mocked(api.applyUpdate).mockResolvedValue({} as never)
  vi.mocked(api.cancelUpdate).mockResolvedValue({} as never)
  vi.mocked(api.setAutoUpdate).mockResolvedValue({} as never)
  vi.mocked(api.kirocrewConfig).mockResolvedValue({ auto_update: true } as never)
  vi.mocked(api.system).mockResolvedValue({ mem_used_gb: 4, mem_total_gb: 16, cpu_pct: 25, disk_total_gb: 100, disk_free_gb: 60 } as never)
  vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { available: false } } as never)
})

afterEach(() => {
  vi.useRealTimers()
  setElectronBridge(undefined)
})

describe('baseline probe', () => {
  it('renders the shell', async () => {
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    expect(screen.getByTestId('dashboard-shell')).toBeInTheDocument()
    // Chain: the shell's mount-time queries (status, system, kiro-usage, apps, ...) each answer and re-render App.
    await waitFor(() => expect(queryClient.isFetching()).toBe(0), namedCeiling('SHELL_QUERIES_SETTLED', 5000))
  })
})

describe('App — header capsule resource posture', () => {
  it('flags a critical host posture with the free-memory reason and subagent cap', async () => {
    vi.mocked(api.system).mockResolvedValue({
      mem_used_gb: 15, mem_total_gb: 16, cpu_pct: 95, disk_total_gb: 100, disk_free_gb: 5,
      resource_posture: 'critical', resource_available_gb: 1.25, subagent_cap: 2,
    } as never)
    renderWithProviders(<App />, { route: '/chat' })

    const chip = await screen.findByRole('button', { name: 'Critical' })
    expect(screen.getByText('· cap: 2')).toBeInTheDocument()
    expect(chip).toHaveAccessibleDescription(/Memory is very low on this computer \(1.3 GB free\).*Up to 2 subagents can run at once/)
  })

  it('flags a tight host posture', async () => {
    vi.mocked(api.system).mockResolvedValue({
      mem_used_gb: 12, mem_total_gb: 16, cpu_pct: 60, disk_total_gb: 100, disk_free_gb: 30,
      resource_posture: 'tight', resource_available_gb: 3,
    } as never)
    renderWithProviders(<App />, { route: '/chat' })

    const chip = await screen.findByRole('button', { name: 'Tight' })
    expect(chip).toHaveAccessibleDescription('Memory is low on this computer (3.0 GB free). Heavy work may be slower.')
    // No cap reported, so no cap clause is appended.
    expect(screen.queryByText(/cap:/)).toBeNull()
  })

  it('leaves the capsule clean when the host has ample headroom', async () => {
    vi.mocked(api.system).mockResolvedValue({
      mem_used_gb: 2, mem_total_gb: 16, cpu_pct: 5, disk_total_gb: 100, disk_free_gb: 90,
      resource_posture: 'ample', resource_available_gb: 12,
    } as never)
    renderWithProviders(<App />, { route: '/chat' })

    await screen.findByTestId('chat-page')
    expect(screen.queryByText('Tight')).toBeNull()
    expect(screen.queryByText('Critical')).toBeNull()
  })
})

describe('App — system metrics segment', () => {
  beforeEach(() => {
    localStorage.setItem('mc-topbar-metrics', '1')
  })

  it('shows the muted dashes when the metrics fetch fails, and hides them on click', async () => {
    vi.mocked(api.system).mockRejectedValue(new Error('probe unreachable'))
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await waitFor(() => expect(queryClient.getQueryState(['system-metrics'])?.status).toBe('error'))

    const btn = await screen.findByRole('button', { name: /System metrics/ })
    expect(btn.textContent).toMatch(/CPU —/)
    expect(screen.queryByText('metrics unavailable')).toBeNull()
    fireEvent.click(btn)
    await waitFor(() => expect(localStorage.getItem('mc-topbar-metrics')).toBe('0'))
  })

  it('renders placeholders for readouts the host cannot report', async () => {
    vi.mocked(api.system).mockResolvedValue({
      mem_used_gb: 0, mem_total_gb: 0, cpu_pct: null, disk_total_gb: 0, disk_free_gb: 0,
    } as never)
    renderWithProviders(<App />, { route: '/chat' })

    expect(await screen.findByText('CPU —')).toBeInTheDocument()
    expect(screen.getByText('MEM —')).toBeInTheDocument()
    expect(screen.getByText('DSK —')).toBeInTheDocument()
  })
})

describe('App — Kiro credits modal', () => {
  const usageWithBonus = (startUrl: string, accountType = 'Social') => ({
    usage: {
      credits_used: 8000, credits_plan: 10000, credits_overage: 0,
      bonus_credits: [{ name: 'Welcome credits', used: 500, total: 2000, days_left: 19 }],
      plan: 'KIRO POWER', resets: '2026-09-01', overage_rate: '0.04', cost_usd: 1.5,
      account_type: accountType, email: 'builder@example.com', start_url: startUrl,
    },
  })

  it('breaks the total into a bonus pool and a plan pool', async () => {
    vi.mocked(api.sessionsUsage).mockResolvedValue(usageWithBonus('https://example.awsapps.com/start') as never)
    renderWithProviders(<App />, { route: '/chat' })

    fireEvent.click(await screen.findByRole('button', { description: /Kiro account & credits/ }))
    const dialog = await screen.findByRole('dialog')
    // Plan pool: the progressbar tracks the plan only, not bonus grants.
    expect(within(dialog).getByText('KIRO POWER')).toBeInTheDocument()
    expect(within(dialog).getByText('8,000')).toBeInTheDocument()
    expect(within(dialog).getByText(/\/\s*10,000\s*credits/)).toBeInTheDocument()
    expect(within(dialog).getByText(/Resets\s*Sep 1/)).toBeInTheDocument()
    // Bonus pool: its own section with per-grant balance and expiry.
    expect(within(dialog).getByText('Bonus credits')).toBeInTheDocument()
    expect(within(dialog).getByText('Welcome credits')).toBeInTheDocument()
    expect(within(dialog).getByText('Remaining credit balance: 1,500')).toBeInTheDocument()
    expect(within(dialog).getByText('Days until expiration: 19')).toBeInTheDocument()
    expect(within(dialog).getByText('$1.50')).toBeInTheDocument()
    expect(within(dialog).getByText('Signed in with Social login')).toBeInTheDocument()
  })

  it('drops the issuer host when the start URL will not parse', async () => {
    vi.mocked(api.sessionsUsage).mockResolvedValue(usageWithBonus('not-a-url', 'IamIdentityCenter') as never)
    renderWithProviders(<App />, { route: '/chat' })

    fireEvent.click(await screen.findByRole('button', { description: /Kiro account & credits/ }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Signed in with IAM Identity Center')).toBeInTheDocument()
  })
})

describe('App — notification popover dismissal', () => {
  it('closes on a pointer press outside the bell and its popover', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const bell = await screen.findByLabelText('Notifications')

    fireEvent.click(bell)
    expect(bell.getAttribute('aria-expanded')).toBe('true')

    fireEvent.pointerDown(document.body)
    expect(bell.getAttribute('aria-expanded')).toBe('false')
    // Chain: closePanel starts the slide-out; its settle callback flips the sheet to `closed` and unmounts it.
    await waitFor(() => expect(document.querySelector('[data-nc-phase]')).toBeNull(), namedCeiling('NC_SHEET_SLID_OUT', 5000))
  })

  it('stays open when the press lands on the bell itself', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const bell = await screen.findByLabelText('Notifications')

    fireEvent.click(bell)
    fireEvent.pointerDown(bell)
    expect(bell.getAttribute('aria-expanded')).toBe('true')
  })

  it('closes when the route changes underneath it', async () => {
    let navigateFromMenu: ((path: string) => void) | undefined
    setElectronBridge({ onNavigate: cb => { navigateFromMenu = cb; return () => { navigateFromMenu = undefined } } })
    renderWithProviders(<App />, { route: '/chat' })
    const bell = await screen.findByLabelText('Notifications')

    fireEvent.click(bell)
    expect(bell.getAttribute('aria-expanded')).toBe('true')

    act(() => navigateFromMenu?.('/logs'))
    await screen.findByTestId('logs-page')
    expect(bell.getAttribute('aria-expanded')).toBe('false')
  })
})

describe('App — Electron bridges', () => {
  it('asks the native shell to show its Developer Tools menu item at boot', async () => {
    const setDevMode = vi.fn()
    setElectronBridge({ setDevMode })
    renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    expect(setDevMode).toHaveBeenCalledWith(true)
    expect(setDevMode).not.toHaveBeenCalledWith(false)
  })

  it('routes a plain in-app path from the native menu and ignores a host-relative one', async () => {
    let navigateFromMenu: ((path: string) => void) | undefined
    setElectronBridge({ onNavigate: cb => { navigateFromMenu = cb; return () => { navigateFromMenu = undefined } } })
    renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')

    act(() => navigateFromMenu?.('/logs'))
    expect(await screen.findByTestId('logs-page')).toBeInTheDocument()

    // Protocol-relative targets are refused by construction, so the route holds.
    act(() => navigateFromMenu?.('//example.com/steal'))
    expect(screen.getByTestId('logs-page')).toBeInTheDocument()
  })

  it('a session deep link SELECTS the session, not just the route', async () => {
    // The Crew Companion's "Open session" CTA arrives on this same channel. A
    // bare navigate would be enough only from another page: ChatPage reads `?sid`
    // while it MOUNTS, so from an already-open /chat the window would come
    // forward with the previous session still on screen — the notification would
    // appear to have opened nothing, which is the bug the CTA is meant to fix.
    let navigateFromMain: ((path: string) => void) | undefined
    setElectronBridge({ onNavigate: cb => { navigateFromMain = cb; return () => { navigateFromMain = undefined } } })
    const { store } = renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    expect(store.getState().chat.activeSlot).not.toBe('chat-2-200')

    act(() => navigateFromMain?.('/chat?sid=chat-2-200'))

    expect(store.getState().chat.activeSlot).toBe('chat-2-200')
    expect(screen.getByTestId('chat-page')).toBeInTheDocument()
  })
})

describe('App — Developer page route', () => {
  it('has no Developer rail entry, even with the old dev-mode key set', async () => {
    localStorage.setItem('mc-dev-mode', '1')
    try {
      renderWithProviders(<App />, { route: '/chat' })
      await screen.findByTestId('chat-page')
      expect(screen.queryByRole('button', { name: 'Developer' })).toBeNull()
    } finally {
      localStorage.removeItem('mc-dev-mode')
    }
  })

  it('still serves the old /developer route', async () => {
    renderWithProviders(<App />, { route: '/developer' })
    expect(await screen.findByTestId('developer-page', undefined, LAZY_ROUTE_CHUNK)).toBeInTheDocument()
  })
})
