import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { InstalledApp } from '../components/appstore/types'
import { i18nT } from '../i18n/t'

const { api, copyCode } = vi.hoisted(() => ({
  api: {
    listApps: vi.fn(), getApp: vi.fn(), listRegistry: vi.fn(), system: vi.fn(),
    appContributors: vi.fn(), getAppBotGrants: vi.fn(), getAppBrowserSites: vi.fn(),
  },
  copyCode: vi.fn(),
}))
vi.mock('../api/client', () => ({ api }))
vi.mock('../utils/clipboard', () => ({ copyCode, copyToClipboard: copyCode }))
vi.mock('../hooks/useTheme', () => ({ useTheme: () => ({ theme: 'light' }) }))
import AppDetailStartup from './AppDetailStartup'
import AppDetailPage from './AppDetailPage'

const name = 'test-clock'
const row = (startup?: InstalledApp['startup']) => ({ name, startup })
const state = (value: 'admitted' | 'needs-approval' | 'denied'): InstalledApp['startup'] => ({
  entry: 'startup.mjs', state: value, reason: value === 'denied' ? 'the app is disabled' : '',
})

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/apps/detail/${name}`]}>{children}</MemoryRouter></QueryClientProvider>)
}

beforeEach(() => {
  vi.resetAllMocks()
  api.listApps.mockResolvedValue([row(state('needs-approval'))])
  api.getApp.mockResolvedValue({ name, displayName: name, version: '1.0.0', enabled: true, manifest: {} })
  api.listRegistry.mockResolvedValue({ apps: [] })
  api.system.mockResolvedValue({ hostname: '' })
  api.getAppBotGrants.mockResolvedValue({ bots: [], declaredScopes: [], scopes: [] })
  api.getAppBrowserSites.mockResolvedValue({ sites: [], active: [] })
  copyCode.mockResolvedValue(true)
})

describe('startup approval guidance', () => {
  it('reaches the real detail page from the app list, not the detail payload', async () => {
    wrap(<Routes><Route path="/apps/detail/:name" element={<AppDetailPage />} /></Routes>)
    const detailLoadChain = { timeout: 5000 }
    // This can outlast 1s: AppDetailPage.load() awaits detail, registry, and system before AppDetailStartup calls api.listApps().
    expect(await screen.findByTestId('app-startup', {}, detailLoadChain))
      .toHaveTextContent(i18nT('pages.appDetailStartup.needs_approval'))
  })

  it('prompts for approval and copies only the owner command', async () => {
    wrap(<AppDetailStartup name={name} />)
    const card = await screen.findByTestId('app-startup')
    expect(card).toHaveTextContent(i18nT('pages.appDetailStartup.update_note'))
    expect(card).not.toHaveTextContent(i18nT('pages.appDetailStartup.denied_hint'))
    expect(card).not.toHaveTextContent(i18nT('pages.appDetailStartup.unsafe_name_hint'))
    expect(card.querySelector('summary')).toHaveTextContent(i18nT('pages.appDetailStartup.approve'))
    fireEvent.click(card.querySelector('summary')!)
    expect(card).toHaveTextContent(i18nT('pages.appDetailStartup.terminal_hint'))
    expect(card.querySelector('details code')).toHaveTextContent(`kirocrew app startup ${name}`)
    fireEvent.click(within(card).getByRole('button', { name: i18nT('components.kiroPrerequisiteGate.copy_command') }))
    await waitFor(() => expect(copyCode).toHaveBeenCalledWith(`kirocrew app startup ${name}`))
    expect(api.listApps).toHaveBeenCalledTimes(1)
  })

  it('shows the admitted state and offers withdrawal, not an approval prompt', async () => {
    api.listApps.mockResolvedValue([row(state('admitted'))])
    wrap(<AppDetailStartup name={name} />)
    const card = await screen.findByTestId('app-startup')
    expect(card).toHaveTextContent(i18nT('pages.appDetailStartup.on'))
    expect(card).not.toHaveTextContent(i18nT('pages.appDetailStartup.update_note'))
    expect(card).not.toHaveTextContent(i18nT('pages.appDetailStartup.denied_hint'))
    expect(card).not.toHaveTextContent(i18nT('pages.appDetailStartup.unsafe_name_hint'))
    expect(card.querySelector('summary')).toHaveTextContent(i18nT('pages.appDetailStartup.withdraw'))
    expect(card.querySelector('details code')?.textContent).toBe(`kirocrew app startup ${name} --revoke`)
  })

  it('keeps the denied reason visible', async () => {
    api.listApps.mockResolvedValue([row(state('denied'))])
    wrap(<AppDetailStartup name={name} />)
    expect(await screen.findByTestId('app-startup')).toHaveTextContent('the app is disabled')
  })

  it.each(['the app is disabled', '', undefined])('explains the next step for a denied app with reason %s', async (reason) => {
    api.listApps.mockResolvedValue([row({ ...state('denied')!, reason })])
    wrap(<AppDetailStartup name={name} />)
    const card = await screen.findByTestId('app-startup')
    expect(card).toHaveTextContent('Not running')
    expect(card).toHaveTextContent('Fix what is stopping this app, then select Check again.')
    // The hint must not point at a reason paragraph that a reasonless denial never renders.
    expect(card).not.toHaveTextContent(/\babove\b/i)
    expect(card.querySelector('details')).toBeNull()
    expect(copyCode).not.toHaveBeenCalled()
  })

  it('renders nothing for an older gateway or an app with no startup row', async () => {
    const { container } = wrap(<AppDetailStartup name={name} />)
    api.listApps.mockResolvedValue([row()])
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.appDetailStartup.check_again') }))
    await waitFor(() => expect(container.textContent).toBe(''))
  })

  it('refreshes the shared app list and prompts again after code changes', async () => {
    api.listApps.mockResolvedValueOnce([row(state('admitted'))]).mockResolvedValue([row(state('needs-approval'))])
    wrap(<AppDetailStartup name={name} />)
    expect(await screen.findByText(i18nT('pages.appDetailStartup.on'))).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.appDetailStartup.check_again') }))
    expect(await screen.findByText(i18nT('pages.appDetailStartup.update_note'))).toBeInTheDocument()
    expect(api.listApps).toHaveBeenCalledTimes(2)
  })

  it('reports a failed refresh instead of silently presenting stale state', async () => {
    wrap(<AppDetailStartup name={name} />)
    await screen.findByTestId('app-startup')
    api.listApps.mockRejectedValue(new Error('cannot read startup state'))
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.appDetailStartup.check_again') }))
    expect(await screen.findByRole('alert')).toHaveTextContent('cannot read startup state')
  })

  it.each(['needs-approval', 'admitted', 'denied'] as const)('shows state-appropriate guidance without a copyable unsafe name in state %s', async (value) => {
    const unsafe = 'clock; whoami'
    api.listApps.mockResolvedValue([{ name: unsafe, startup: state(value) }])
    wrap(<AppDetailStartup name={unsafe} />)
    const card = await screen.findByTestId('app-startup')
    expect(card.querySelector('details')).toBeNull()
    expect(card.textContent).not.toContain('whoami')
    if (value === 'admitted') {
      expect(card).not.toHaveTextContent(i18nT('pages.appDetailStartup.unsafe_name_hint'))
    } else {
      expect(card).toHaveTextContent(i18nT('pages.appDetailStartup.unsafe_name_hint'))
    }
    expect(copyCode).not.toHaveBeenCalled()
  })
})
