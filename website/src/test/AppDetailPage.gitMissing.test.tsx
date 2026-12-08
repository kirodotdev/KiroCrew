/**
 * AppDetailPage — a registry install or update refused with `git_unavailable` shows the
 * git notice (download link, in-place Retry), not a second, vaguer "Install failed" row.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { i18nT } from '../i18n/t'
import { ApiError } from '../api/apiError'
import { recordError } from '../utils/errorReport'

const getApp = vi.fn()
const listRegistry = vi.fn()
const system = vi.fn()
const installFromRegistryStream = vi.fn()
const updateApp = vi.fn()

vi.mock('../api/client', () => ({
  api: {
    getApp: (...a: unknown[]) => getApp(...a),
    listRegistry: (...a: unknown[]) => listRegistry(...a),
    system: (...a: unknown[]) => system(...a),
    installFromRegistryStream: (...a: unknown[]) => installFromRegistryStream(...a),
    updateApp: (...a: unknown[]) => updateApp(...a), trustApp: vi.fn(), untrustApp: vi.fn(), enableApp: vi.fn(), disableApp: vi.fn(), uninstallApp: vi.fn(),
  },
}))

vi.mock('../hooks/useTheme', () => ({ useTheme: () => ({ theme: 'light' }) }))
vi.mock('../components/AppIcon', () => ({ default: () => <div data-testid="app-icon" /> }))

import AppDetailPage from '../pages/AppDetailPage'

const WINDOWS_PAGE = 'https://git-scm.com/downloads/win'
const REFUSAL = { ok: false, name: 'crew-manager', code: 'git_unavailable', error: 'needs git', downloadUrl: WINDOWS_PAGE }

async function renderPage() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={['/apps/detail/crew-manager']}>
        <Routes><Route path="/apps/detail/:name" element={<AppDetailPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  await screen.findByText('Manage your crew.')
}

describe('AppDetailPage — install on a host without git', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    updateApp.mockReset()
    system.mockResolvedValue({ hostname: '' })
    getApp.mockRejectedValue(Object.assign(new Error('not installed'), { status: 404 }))
    listRegistry.mockResolvedValue({
      apps: [{ name: 'crew-manager', displayName: 'Crew Manager', description: 'Manage your crew.', version: '1.0.0', installed: false }],
      serverPlatform: { os: 'windows', arch: 'x64' },
    })
    installFromRegistryStream.mockResolvedValue(REFUSAL)
  })

  it('links the git download and retries the install in place', async () => {
    await renderPage()

    fireEvent.click(screen.getByRole('button', { name: /^(Get|Install)$/i }))

    const link = await screen.findByRole('link', { name: i18nT('pages.appDetailPage.download_git') })
    expect(link).toHaveAttribute('href', WINDOWS_PAGE)
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.getByText(i18nT('pages.appDetailPage.git_missing_refusal', { app: 'Crew Manager' }))).toBeTruthy()
    // Refused before any fetch: no install log, so no second "Install failed" row.
    expect(screen.queryByText(i18nT('pages.appDetailPage.install_failed'))).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.appDetailPage.retry') }))
    await waitFor(() => expect(installFromRegistryStream).toHaveBeenCalledTimes(2))
    expect(installFromRegistryStream.mock.calls[1][0]).toBe('crew-manager')
  })

  it('links the git download when a registry Sync is refused, and retries the Sync', async () => {
    getApp.mockResolvedValue({ name: 'crew-manager', displayName: 'Crew Manager', version: '1.0.0', enabled: true,
      origin: 'registry', lifecycle: 'gateway', manifest: { displayName: 'Crew Manager', description: 'Manage your crew.' } })
    updateApp.mockImplementation(async () => {
      recordError({ source: 'api', message: 'needs git', status: 400, code: 'git_unavailable' }) // As the api client does.
      throw new ApiError(400, 'needs git', JSON.stringify(REFUSAL))
    })
    await renderPage()

    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.appDetailPage.sync'), 'i') }))

    const link = await screen.findByRole('link', { name: i18nT('pages.appDetailPage.download_git') })
    expect(link).toHaveAttribute('href', WINDOWS_PAGE)

    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.appDetailPage.retry') }))
    await waitFor(() => expect(updateApp).toHaveBeenCalledTimes(2))
    expect(installFromRegistryStream).not.toHaveBeenCalled()
  })
})
