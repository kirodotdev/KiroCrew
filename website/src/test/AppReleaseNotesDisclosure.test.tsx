/**
 * The disclosure of `contributes.releaseNotes` (rfc-app-release-notes §5.1): the
 * app's Permissions card carries a release-notes box, with the owner's Show release
 * notes switch on an installed app, and the install and update consent card names
 * it. Both read the host field `releaseNotes.declared`, never the manifest.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within, fireEvent } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { i18nT } from '../i18n/t'

const getApp = vi.fn()
const listRegistry = vi.fn()
const installFromRegistryStream = vi.fn()
const releaseNotesAppState = vi.fn()
const muteReleaseNotes = vi.fn()
const viewerOwnerOk = vi.fn()

vi.mock('../api/client', () => ({
  api: {
    getApp: (...a: unknown[]) => getApp(...a),
    listApps: async () => [],
    getAppBrowserSites: () => Promise.resolve({ sites: [], active: [] }),
    listRegistry: (...a: unknown[]) => listRegistry(...a),
    system: () => Promise.resolve({ hostname: '' }),
    installFromRegistryStream: (...a: unknown[]) => installFromRegistryStream(...a),
    releaseNotesAppState: (...a: unknown[]) => releaseNotesAppState(...a),
    muteReleaseNotes: (...a: unknown[]) => muteReleaseNotes(...a),
    viewerOwnerOk: () => viewerOwnerOk(),
    updateApp: vi.fn(),
    trustApp: vi.fn(),
    untrustApp: vi.fn(),
    enableApp: vi.fn(),
    disableApp: vi.fn(),
    uninstallApp: vi.fn(),
  },
}))

vi.mock('../hooks/useTheme', () => ({ useTheme: () => ({ theme: 'light' }) }))
vi.mock('../components/AppIcon', () => ({ default: () => <div data-testid="app-icon" /> }))

import AppDetailPage from '../pages/AppDetailPage'
import TrustAppModal from '../components/appstore/TrustAppModal'

const LISTING = { name: 'notes-app', displayName: 'Notes App', description: 'Keeps notes.', version: '1.1.0', author: 'someone', installed: false }
const INSTALLED = {
  name: 'notes-app', displayName: 'Notes App', version: '1.0.0', enabled: true,
  origin: 'registry', resources: 'gateway', lifecycle: 'gateway', installedAt: '2026-07-01T00:00:00Z',
  // No `permissions` block at all: the card must still be drawn for the box.
  manifest: { displayName: 'Notes App', description: 'Keeps notes.', author: 'someone' },
}
const TRUST_DENIED = { ok: false, code: 'app_execution_denied', error: 'not trusted' }

function renderDetail(state?: unknown) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[{ pathname: '/apps/detail/notes-app', state }]}>
        <Routes><Route path="/apps/detail/:name" element={<AppDetailPage />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const box = () => screen.findByTestId('release-notes-box')
const SWITCH = i18nT('pages.appDetailPage.release_notes_switch')

beforeEach(() => {
  vi.clearAllMocks()
  getApp.mockReset().mockRejectedValue(Object.assign(new Error('not installed'), { status: 404 }))
  listRegistry.mockReset().mockResolvedValue({ apps: [LISTING], serverPlatform: { os: 'darwin', arch: 'arm64' } })
  installFromRegistryStream.mockReset().mockResolvedValue({ ok: true })
  releaseNotesAppState.mockReset().mockResolvedValue({ declared: true, baselined: true, introduced: true, muted: false })
  muteReleaseNotes.mockReset().mockResolvedValue({ baselined: true, introduced: true, muted: true })
  viewerOwnerOk.mockReset().mockResolvedValue(true)
})

describe('the Permissions card release-notes box', () => {
  it('is drawn for an installed app that declares the point with no permissions block, with the owner’s switch', async () => {
    getApp.mockResolvedValue({ ...INSTALLED, releaseNotes: { declared: true } })
    renderDetail()
    const b = await box()
    expect(b.textContent).toContain(i18nT('pages.appDetailPage.release_notes_desc'))
    expect(within(b).getByText('contributes.releaseNotes').tagName).toBe('CODE')
    const toggle = await within(b).findByRole('switch', { name: SWITCH })
    expect(toggle.getAttribute('aria-checked')).toBe('true')
    expect(releaseNotesAppState).toHaveBeenCalledWith('notes-app')
    const card = b.closest('.grid')?.parentElement
    expect(card?.textContent).toContain(i18nT('pages.appDetailPage.permissions'))
  })

  it('turns the notes off and back on through the mute route', async () => {
    getApp.mockResolvedValue({ ...INSTALLED, releaseNotes: { declared: true } })
    renderDetail()
    const toggle = await within(await box()).findByRole('switch', { name: SWITCH })
    fireEvent.click(toggle)
    await waitFor(() => expect(muteReleaseNotes).toHaveBeenLastCalledWith('notes-app', true))
    await waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('false'))
    muteReleaseNotes.mockResolvedValue({ baselined: true, introduced: true, muted: false })
    fireEvent.click(toggle)
    await waitFor(() => expect(muteReleaseNotes).toHaveBeenLastCalledWith('notes-app', false))
    await waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('true'))
  })

  it('says so when the switch did not save', async () => {
    getApp.mockResolvedValue({ ...INSTALLED, releaseNotes: { declared: true } })
    muteReleaseNotes.mockRejectedValue(new Error('refused'))
    renderDetail()
    fireEvent.click(await within(await box()).findByRole('switch', { name: SWITCH }))
    expect(await screen.findByTestId('release-notes-switch-error')).toBeInTheDocument()
  })

  it('is drawn for a registry listing that declares the point, before install and with no switch', async () => {
    listRegistry.mockResolvedValue({ apps: [{ ...LISTING, releaseNotes: { declared: true } }], serverPlatform: { os: 'darwin', arch: 'arm64' } })
    renderDetail()
    const b = await box()
    expect(within(b).queryByRole('switch')).toBeNull()
    expect(releaseNotesAppState).not.toHaveBeenCalled()
  })

  it('has no switch for another person’s tab', async () => {
    viewerOwnerOk.mockResolvedValue(false)
    getApp.mockResolvedValue({ ...INSTALLED, releaseNotes: { declared: true } })
    renderDetail()
    const b = await box()
    await waitFor(() => expect(viewerOwnerOk).toHaveBeenCalled())
    expect(within(b).queryByRole('switch')).toBeNull()
    expect(releaseNotesAppState).not.toHaveBeenCalled()
  })

  it('is absent for an app that does not declare the point', async () => {
    getApp.mockResolvedValue(INSTALLED)
    renderDetail()
    await screen.findByText('Keeps notes.')
    expect(screen.queryByTestId('release-notes-box')).toBeNull()
    expect(screen.queryByText(i18nT('pages.appDetailPage.permissions'))).toBeNull()
  })
})

describe('the consent card', () => {
  const K = 'components.appstore.trustAppModal'

  it('names release notes for an app that declares them, and not otherwise', () => {
    const props = { pending: false, failed: false, granted: false, onCancel: () => {}, onConfirm: () => {} }
    const { unmount } = render(<TrustAppModal app={{ name: 'notes-app', origin: 'registry', retryInstalls: true, releaseNotes: true }} {...props} />)
    const line = within(screen.getByRole('dialog')).getByTestId('trust-release-notes')
    expect(line.textContent).toContain(i18nT(`${K}.release_notes_heading`))
    expect(line.textContent).toContain(i18nT(`${K}.release_notes_desc`))
    unmount()
    render(<TrustAppModal app={{ name: 'notes-app', origin: 'registry', retryInstalls: true }} {...props} />)
    expect(within(screen.getByRole('dialog')).queryByTestId('trust-release-notes')).toBeNull()
  })

  it('shows the line on install from a listing that declares the point', async () => {
    listRegistry.mockResolvedValue({ apps: [{ ...LISTING, releaseNotes: { declared: true } }], serverPlatform: { os: 'darwin', arch: 'arm64' } })
    installFromRegistryStream.mockResolvedValue(TRUST_DENIED)
    renderDetail({ autoAction: 'install' })
    expect(await screen.findByTestId('trust-release-notes')).toBeInTheDocument()
  })

  it('shows the line on update of an installed app that declares the point', async () => {
    getApp.mockResolvedValue({ ...INSTALLED, releaseNotes: { declared: true } })
    installFromRegistryStream.mockResolvedValue(TRUST_DENIED)
    renderDetail({ autoAction: 'update' })
    expect(await screen.findByTestId('trust-release-notes')).toBeInTheDocument()
  })
})
