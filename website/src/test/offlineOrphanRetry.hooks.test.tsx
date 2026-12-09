/**
 * While the gateway is offline and the offline band is on the page, every
 * ErrorNotice draws nothing. A Retry the page draws next to its notice (outside
 * it) must go with it, or it stays on screen alone. One row per such Retry on
 * the Hooks page and on Settings: online the notice and its Retry show; offline
 * both are gone.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, within, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { i18nT } from '../i18n/t'
import { ApiError } from '../api/apiError'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  attachReport,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'

/** A failed read as api/client.ts hands it back: journaled as a gateway (`api`)
 *  failure and its report pinned on the rejection. Only such a failure hides offline. */
function gatewayError<E extends Error>(error: E, endpoint: string): E {
  return attachReport(error, recordError({ source: 'api', message: error.message, status: 500, endpoint }))
}

let phone = false
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => phone }))

let hooksFail = false
let rosterFail = false
let chatTagsFail = false
let providerFail = false
let unsentFail = false
let hookRows: unknown[] = []
const LANE_HOOK = { id: 'h3', name: 'Ping on done', event: 'SessionLaneChanged', matcher: '*added:done;*', matcher_mode: 'glob', command: 'true', skills: [], timeout: 30, enabled: true, last_run: 0, last_status: '', last_error: '', run_count: 0 }

const caps = vi.hoisted(() => vi.fn())
vi.mock('../api/client', async importOriginal => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return {
    ...actual,
    api: {
      ...actual.api,
      hooks: vi.fn(async () => { if (hooksFail) throw gatewayError(new Error('gateway unreachable'), '/api/hooks'); return { hooks: hookRows } }),
      // The Bots roster the Hooks page names bots from.
      members: vi.fn(async () => { if (rosterFail) throw gatewayError(new Error('roster read failed'), '/api/members'); return { members: [] } }),
      chatTags: vi.fn(async () => { if (chatTagsFail) throw gatewayError(new Error('tags unavailable'), '/api/chat/tags'); return [] }),
      sharedCrewCapabilities: caps,
      // A status read with nothing to report, so the only Settings alert is the capabilities one.
      status: vi.fn(async () => ({})),
    },
  }
})

vi.mock('../providers', async importOriginal => {
  const actual = await importOriginal<typeof import('../providers')>()
  const { getAdapter } = await vi.importActual<typeof import('../providers/registry')>('../providers/registry')
  const base = getAdapter()
  const adapter = {
    ...base,
    capabilities: { ...base.capabilities, hooks: true },
    labels: { ...base.labels, hooksSection: 'Provider hooks' },
    fetchProviderHooks: async () => { if (providerFail) throw gatewayError(new Error('provider read failed'), '/api/provider/hooks'); return {} },
    fetchUnsentProviderHooks: async () => { if (unsentFail) throw gatewayError(new Error('unsent read failed'), '/api/provider/hooks/unsent'); return [] },
  }
  return { ...actual, useProvider: () => adapter }
})

// Settings stubs, as in SettingsPage.sharedCrewPreview.test.tsx: the first tab's own
// reads raise no alert next to the capabilities one.
vi.mock('../pages/developer/KiroAccountPanel', () => ({ KiroAccountPanel: () => <div data-testid="kiro-account-panel" /> }))
vi.mock('../pages/settings/PeoplePanel', () => ({ PeoplePanel: () => <div data-testid="people-panel" /> }))
vi.mock('../pages/settings/SettingsSearch', () => ({ default: () => null }))
vi.mock('../hooks/useSettingHighlight', async importOriginal => ({
  ...(await importOriginal<typeof import('../hooks/useSettingHighlight')>()),
  useSettingHighlight: () => {},
}))
vi.mock('../store', () => ({ useAppSelector: () => '1.0.0' }))

if (!window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: false, media: query, onchange: null,
    addEventListener: () => {}, removeEventListener: () => {},
    addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
}

import HooksPage from '../pages/HooksPage'
import SettingsPage from '../pages/SettingsPage'

function renderHooks() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(<QueryClientProvider client={qc}><MemoryRouter><HooksPage /></MemoryRouter></QueryClientProvider>)
}

function renderSettings() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/settings']}>
        <Routes><Route path="/settings/*" element={<SettingsPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const hooksRetry = () => i18nT('pages.hooksPage.retry')
// The notice's row: the notice and the Retry beside it share this parent.
const rowOf = async (testId: string) => (await screen.findByTestId(testId, {}, { timeout: 15000 })).parentElement as HTMLElement
const boxOf = (testId: string) => screen.findByTestId(testId, {}, { timeout: 15000 })
const titledRow = async (title: string) =>
  ((await screen.findByText(title, {}, { timeout: 15000 })).closest('[role="alert"], [role="status"]') as HTMLElement).parentElement as HTMLElement

type Site = {
  name: string
  setup: () => void
  mount: () => void
  // Resolves on the notice rendering; returns the element that holds the notice and its Retry.
  row: () => Promise<HTMLElement>
  // The failure text the notice shows (its role is alert or status by impact).
  message: string
  retry: () => string
}

const SITES: Site[] = [
  {
    name: 'HooksPage.tsx:867 hooks list read',
    setup: () => { hooksFail = true },
    mount: renderHooks,
    row: () => rowOf('hooks-error'),
    message: 'gateway unreachable',
    retry: hooksRetry,
  },
  {
    name: 'HooksPage.tsx:882 lane names read (phone)',
    setup: () => { phone = true; hookRows = [LANE_HOOK]; chatTagsFail = true },
    mount: renderHooks,
    row: () => boxOf('lane-names-error'),
    message: 'tags unavailable',
    retry: hooksRetry,
  },
  {
    name: 'HooksPage.tsx:898 Bots roster read',
    setup: () => { rosterFail = true },
    mount: renderHooks,
    row: () => boxOf('hooks-roster-error'),
    message: 'roster read failed',
    retry: hooksRetry,
  },
  {
    name: 'HooksPage.tsx:1202 unsent hooks read',
    setup: () => { unsentFail = true },
    mount: renderHooks,
    row: () => boxOf('unsent-hooks-error'),
    message: 'unsent read failed',
    retry: hooksRetry,
  },
  {
    name: 'HooksPage.tsx:1218 provider hooks read',
    setup: () => { providerFail = true },
    mount: renderHooks,
    row: () => titledRow(i18nT('pages.hooksPage.failed_to_load', { section: 'Provider hooks' })),
    message: 'provider read failed',
    retry: hooksRetry,
  },
  {
    name: 'SettingsPage.tsx:405 Shared Crew capabilities read',
    setup: () => { caps.mockRejectedValue(gatewayError(new ApiError(500, 'capabilities read failed', '{}'), '/api/shared-crew/capabilities')) },
    mount: renderSettings,
    row: () => rowOf('settings-capabilities-error'),
    message: 'capabilities read failed',
    retry: () => i18nT('components.mobileConnect.try_again'),
  },
]

let unmountBand: () => void
beforeEach(() => {
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  unmountBand = registerOfflineBand()
  localStorage.clear()
  phone = false
  hooksFail = false
  rosterFail = false
  chatTagsFail = false
  providerFail = false
  unsentFail = false
  hookRows = []
  caps.mockReset()
})
afterEach(() => {
  cleanup()
  unmountBand()
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
})

describe('a Retry beside a notice goes with the notice while the gateway is offline', () => {
  it.each(SITES.map(s => [s.name, s] as const))('%s', async (_name, site) => {
    site.setup()
    site.mount()
    const row = await site.row()
    // Online: the notice and its Retry both show.
    expect(within(row).getByText(site.message, { exact: false })).toBeTruthy()
    expect(within(row).getByRole('button', { name: site.retry() })).toBeTruthy()
    act(() => { setGatewayConnected(false) })
    // Offline with the band: the notice draws nothing, and its Retry is gone with it.
    expect(within(row).queryByText(site.message, { exact: false })).toBeNull()
    expect(within(row).queryByRole('button', { name: site.retry() })).toBeNull()
  }, 30000)
})
