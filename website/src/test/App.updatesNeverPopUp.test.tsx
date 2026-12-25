/**
 * An update never opens anything by itself. Whatever the status frame says
 * (an update on offer, a required one, a container image to pull, a build
 * staged for the next start, a version change since the last visit, a remote
 * crew left behind), the shell draws no dialog, no progress overlay, no
 * changelog and no remote-crew offer. The update lives in three places only:
 * the top-bar pill, the Settings nav dot and Settings > About.
 */
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { i18nT } from '../i18n/t'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'
import { loadShellParts } from './shellLazyParts'
import type { RootState } from '../store'
import type { StatusData } from '../types'
import { api } from '../api/client'
import App from '../App'

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../components/StartupModules', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))

const { frame } = vi.hoisted(() => ({ frame: { current: {} as Record<string, unknown> } }))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockImplementation(async () => frame.current),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { available: false } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({ mem_used_gb: 4, mem_total_gb: 16, cpu_pct: 25, disk_total_gb: 100, disk_free_gb: 60 }),
    themes: vi.fn().mockResolvedValue({ themes: [] }),
    themeBoot: vi.fn().mockResolvedValue({ mode: '', color: '', onboarded: true, import_onboarded: true }),
    updateThemeConfig: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    patchConfig: vi.fn().mockResolvedValue({}),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    members: vi.fn().mockResolvedValue({ members: [] }),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    instancesVersions: vi.fn().mockResolvedValue({
      local_version: '0.9.1',
      instances: [{ id: 'old', name: 'Old box', version: '0.9.0', behind: true, updatable: true }],
    }),
    changelog: vi.fn().mockResolvedValue({ content: '## [0.9.1]\n- a release note\n' }),
    kirocrewConfig: vi.fn().mockResolvedValue({ dashboard: { update_nudge: {} } }),
    configPending: vi.fn().mockResolvedValue({ enforcing: true, count: 0, pending: [] }),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {},
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
})
globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const BASE = { platform: 'linux', version: '0.9.1', update_check_status: 'succeeded' }
const OFFER = { ...BASE, update_available: true, update_latest_version: '0.9.2', update_latest_version_display: '0.9.2' }

/** Every status shape that used to open an update surface on its own. */
const FRAMES: Array<[string, Record<string, unknown>]> = [
  ['an update this install applies itself', { ...OFFER, update_can_apply: true }],
  ['an update this install arms for the next start', { ...OFFER, update_can_arm: true }],
  ['an update with only an installer command', { ...OFFER, update_command: 'kirocrew update' }],
  ['a required update below the minimum version', { ...OFFER, update_can_arm: true, update_required: true, update_min_version: '0.9.2', update_required_by_policy: true }],
  ['a container image below the minimum version', {
    ...BASE, update_available: true, update_managed_by: 'container', update_required: true, update_min_version: '0.9.2',
    update_required_by_policy: true, update_image_version: '0.9.2', update_image_command: 'docker pull ghcr.io/kirodotdev/kirocrew:0.9.2',
  }],
  ['a build staged for the next start', { ...OFFER, update_can_arm: true, update_restart_ready: true, update_restart_ready_version: '0.9.2', update_restart_ready_reason: 'staged' }],
]

function seedLastVisit() {
  localStorage.setItem('mc-onboarded', '1')
  localStorage.setItem('mc-import-onboarded', '1')
  localStorage.setItem('mc-privacy-acked', '1')
  // A version change since the last visit: what opened the What's new dialog
  // and the remote-crew offer.
  localStorage.setItem('mc-last-version', '0.9.0')
  localStorage.setItem('mc-remote-offer-version', '0.9.0')
}

function stateFor(status: Record<string, unknown>) {
  return {
    dashboard: {
      connected: true,
      slots: [],
      approvalMode: 'normal',
      status: status as unknown as StatusData,
    } as unknown as RootState['dashboard'],
  }
}

beforeAll(async () => { await loadShellParts() }, 30_000)

/** Mount the shell on `status` and wait until its lazy parts have mounted, its
 *  launch reads have answered and the update pill has drawn, so anything the
 *  launch would open has had its chance. */
async function mountShell(status: Record<string, unknown>, { pill = true } = {}) {
  frame.current = status
  const rendered = renderWithProviders(<App />, { route: '/chat', preloadedState: stateFor(status) })
  await act(async () => { await loadShellParts() })
  await waitFor(() => expect(api.status).toHaveBeenCalled())
  await act(async () => { await (api.status as ReturnType<typeof vi.fn>).mock.results.at(-1)!.value })
  // Chain: the status answers, then every mount-time query (apps, system, config, ...) answers.
  await waitFor(() => expect(rendered.queryClient.isFetching()).toBe(0), namedCeiling('SHELL_QUERIES_SETTLED', 5000))
  if (pill) await screen.findByTestId('update-pill')
  return rendered
}

function expectNothingPoppedUp() {
  expect(screen.queryAllByRole('dialog')).toEqual([])
  expect(screen.queryByTestId('changelog-modal')).toBeNull()
  expect(screen.queryByTestId('remote-update-offer')).toBeNull()
  expect(screen.queryByText(/Updating Kiro Crew/)).toBeNull()
}

describe('updates never pop up', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    seedLastVisit()
  })
  afterEach(() => {
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })

  it.each(FRAMES)('%s: no dialog, overlay, changelog or remote offer; pill and nav dot show', async (_name, status) => {
    await mountShell(status)
    // The launch reads no release notes: nothing would show them.
    expect(api.changelog).not.toHaveBeenCalled()
    expect(api.instancesVersions).not.toHaveBeenCalled()
    expectNothingPoppedUp()
    expect(screen.getByTestId('update-pill')).toBeInTheDocument()
    expect(screen.getByRole('status', { name: i18nT('app.update_available_2') })).toBeInTheDocument()
  })

  it('a desktop build that finishes downloading opens nothing either', async () => {
    const listeners: Array<(s: unknown) => void> = []
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = {
      onState: (cb: (s: unknown) => void) => { listeners.push(cb); return () => {} },
      getInfo: vi.fn().mockResolvedValue({ channel: 'stable', autoDownload: true }),
      armsOnQuit: true,
      install: vi.fn(),
    }
    await mountShell({ ...BASE, update_available: false }, { pill: false })
    expect(listeners.length).toBeGreaterThan(0)
    await act(async () => { for (const cb of listeners) cb({ state: 'downloaded', version: '0.9.2' }) })
    // The download lights the pill and the nav dot, the only signals it sends.
    expect(await screen.findByTestId('update-pill')).toBeInTheDocument()
    expect(screen.getByRole('status', { name: i18nT('app.update_available_2') })).toBeInTheDocument()
    expectNothingPoppedUp()
  })
})
