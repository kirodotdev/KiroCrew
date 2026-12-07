/**
 * The app release-notes dialog as App mounts it (rfc-app-release-notes §7.1): in
 * the launch-surface block, so the look-preview frame never mounts it, and behind
 * the host's own What's new, which it waits for until that dialog closes.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, fireEvent, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { i18nT } from '../i18n/t'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'
import type { RootState } from '../store'

const themeState = {
  colorTheme: 'kiro', theme: 'light' as const, mode: 'light' as const,
  // First run finished, so only the other launch dialogs can hold the app dialog.
  onboarded: true, importOnboarded: true, themeBootReady: true, themeBootRead: true,
  themes: [], allThemes: [{ value: 'kiro', label: 'Kiro' }], preference: 'light' as const,
  setTheme: vi.fn(), markOnboarded: vi.fn(), markImportOnboarded: vi.fn(), setColorTheme: vi.fn(), setMode: vi.fn(),
}
vi.mock('../hooks/useTheme', () => ({
  useTheme: () => themeState,
  ThemeProvider: ({ children }: { children: ReactNode }) => children,
}))

const frame = vi.hoisted(() => ({ on: false }))
vi.mock('../utils/lookPreview', async importOriginal => {
  const mod = await importOriginal<typeof import('../utils/lookPreview')>()
  return { ...mod, isLookPreviewFrame: () => frame.on }
})

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))

const { releaseNotesApps, markReleaseNotesSeen } = vi.hoisted(() => ({
  releaseNotesApps: vi.fn(),
  markReleaseNotesSeen: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({
      uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0,
      version: '0.2.0', update_available: false, update_check_status: 'succeeded',
    }),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { credits_used: 0, credits_covered: 0, credits_plan: 0, resets: '2026-07-01', plan: 'KIRO POWER', cost_usd: 0, overage_rate: '0.04' } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4.0, mem_total_gb: 16.0, cpu_pct: 25.0, disk_total_gb: 100.0, disk_free_gb: 60.0 }),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    changelog: vi.fn().mockResolvedValue({ content: '## [0.2.0]\n- a host entry\n' }),
    kirocrewConfig: vi.fn().mockResolvedValue({ auto_update: true }),
    setAutoUpdate: vi.fn().mockResolvedValue({}),
    viewerOwnerOk: vi.fn().mockResolvedValue(true),
    releaseNotesApps,
    markReleaseNotesSeen,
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
    matches: query === '(prefers-color-scheme: dark)', addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

import App from '../App'

const preloadedState = {
  dashboard: {
    connected: true, slots: [], approvalMode: 'normal',
    status: { platform: 'linux', version: '0.2.0', update_available: false, update_check_status: 'succeeded' },
  } as unknown as RootState['dashboard'],
}

const LISTING = {
  apps: [{
    name: 'notes-app', displayName: 'Notes App', glyph: '', hasPage: true, introduced: false,
    sections: [{ key: '1.1', title: '1.1', body: 'A new view.' }], omittedKeys: [],
  }],
  baselinePending: [],
}

// The shell mounts, the status, owner and changelog reads resolve, then the hold clears.
const LAUNCH = () => namedCeiling('APP_RELEASE_NOTES_LAUNCH', 5000)
const appNotes = () => screen.findByRole('dialog', { name: i18nT('components.appReleaseNotes.title') }, LAUNCH())

beforeEach(() => {
  localStorage.setItem('mc-onboarded', '1')
  localStorage.setItem('mc-import-onboarded', '1')
  releaseNotesApps.mockReset().mockResolvedValue(LISTING)
  markReleaseNotesSeen.mockReset().mockResolvedValue({})
})

afterEach(() => { frame.on = false })

describe('App and the app release-notes dialog', () => {
  it('waits behind the host’s What’s new, then opens once it closes', async () => {
    // A different last-seen version owes What's new on this load.
    localStorage.setItem('mc-last-version', '0.1.0')
    renderWithProviders(<App />, { route: '/chat', store: createConnectedTestStore(preloadedState) })
    const host = await screen.findByRole('dialog', { name: i18nT('app.changelog') }, LAUNCH())
    expect(screen.queryByRole('dialog', { name: i18nT('components.appReleaseNotes.title') })).toBeNull()
    expect(releaseNotesApps).not.toHaveBeenCalled()
    fireEvent.click(within(host).getByRole('button', { name: i18nT('app.close') }))
    const dialog = await appNotes()
    expect(within(dialog).getByText('A new view.')).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: i18nT('app.changelog') })).toBeNull()
  })

  it('opens on a load that owes no What’s new', async () => {
    localStorage.setItem('mc-last-version', '0.2.0')
    renderWithProviders(<App />, { route: '/chat', store: createConnectedTestStore(preloadedState) })
    await appNotes()
    expect(releaseNotesApps).toHaveBeenCalledTimes(1)
  })

  it('is never mounted in the look-preview frame', async () => {
    frame.on = true
    localStorage.setItem('mc-last-version', '0.2.0')
    renderWithProviders(<App />, { route: '/chat', store: createConnectedTestStore(preloadedState) })
    await screen.findByTestId('chat-page')
    // Let the owner and status reads that would release the hold answer first.
    const { api } = await import('../api/client')
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    expect(releaseNotesApps).not.toHaveBeenCalled()
    expect(screen.queryAllByRole('dialog')).toHaveLength(0)
  })
})
