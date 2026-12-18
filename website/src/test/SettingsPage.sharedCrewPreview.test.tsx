/**
 * Settings > People exists only while the gateway reports the Shared Crew
 * preview (`KIROCREW_SHARED_CREW_PREVIEW=1`). The gate is the capabilities
 * answer alone: no browser setting turns it on.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, cleanup, fireEvent } from '@testing-library/react'
import { ApiError } from '../api/apiError'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ALL_UNAVAILABLE } from '../api/sharedCrewUi'

const caps = vi.hoisted(() => vi.fn())
vi.mock('../api/client', async importOriginal => {
  const actual = await importOriginal<typeof import('../api/client')>()
  // A status read with nothing to report, so the only alert is the capabilities one.
  return { ...actual, api: { ...actual.api, sharedCrewCapabilities: caps, status: vi.fn(async () => ({})) } }
})
// Kiro account is the first tab, where an address with no tab of its own
// lands. Stubbed so its own reads raise no alert next to the capabilities one.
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

import SettingsPage from '../pages/SettingsPage'

function mount(path: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <Routes><Route path="/settings/*" element={<SettingsPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const peopleRow = () => screen.queryAllByText('People').filter(el => el.closest('a, button, [role="tab"], [role="link"]'))

beforeEach(() => { localStorage.clear(); caps.mockReset() })
afterEach(() => { cleanup() })

describe('Settings > People behind the Shared Crew preview', () => {
  it.each([
    ['preview off', { ...ALL_UNAVAILABLE, shared_crew_preview: false }],
    ['an older gateway without the field', { ...ALL_UNAVAILABLE }],
  ])('%s: no People tab and no People panel, even at its own URL', async (_name, answer) => {
    caps.mockResolvedValue(answer)
    localStorage.setItem('kirocrew-shared-crew-preview', '1')
    mount('/settings/people')
    await waitFor(() => expect(caps).toHaveBeenCalled())
    // The rail has rendered; /settings/people with no People tab falls back to the first tab.
    expect(await screen.findByTestId('kiro-account-panel', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(peopleRow()).toHaveLength(0)
    expect(screen.queryByTestId('people-panel')).toBeNull()
  })

  it.each(['/settings', '/settings/people'])('HTTP 500 at %s shows retry while keeping People hidden', async path => {
    caps.mockRejectedValue(new ApiError(500, 'capabilities read failed', '{}'))
    mount(path)
    expect(await screen.findByTestId('settings-capabilities-error')).toHaveTextContent('capabilities read failed')
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    expect(peopleRow()).toHaveLength(0)
    expect(screen.queryByTestId('people-panel')).toBeNull()
    caps.mockResolvedValue({ ...ALL_UNAVAILABLE, shared_crew_preview: true })
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(screen.queryByTestId('settings-capabilities-error')).toBeNull())
    expect(caps).toHaveBeenCalledTimes(2)
    expect(peopleRow().length).toBeGreaterThan(0)
  })

  it('preview on: the People tab and panel show as today', async () => {
    caps.mockResolvedValue({ ...ALL_UNAVAILABLE, shared_crew_preview: true })
    mount('/settings/people')
    expect(await screen.findByTestId('people-panel')).toBeInTheDocument()
    expect(peopleRow().length).toBeGreaterThan(0)
  })
})
