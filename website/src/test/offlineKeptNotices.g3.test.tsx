/**
 * Notices that answer a person's own action with a failure made in this
 * browser stay on screen while the gateway is offline and the offline band is
 * drawn (#48925).
 *
 * During an outage an `ErrorNotice` hides only when its failure came from a
 * gateway call (`isGatewayFailure`), because the band speaks for the outage. A
 * refused clipboard write, a denied browser permission, a storage write the
 * browser refused, a desktop folder chooser that could not open or a blocked
 * pop-up has nothing to do with the gateway and records nothing, so its notice
 * stays. Each row renders the real component, drives the person's action to
 * that local failure, checks the notice is there, takes the gateway offline
 * with the band registered, and checks it is still there. A notice that can
 * also show a gateway failure keeps only its local form; the mixed rows record
 * the failure the way `api/client.ts` does (`gatewayFailure`) and check that
 * its gateway form hides.
 *
 * One file mounts many components, so the gateway is reached only through
 * `vi.spyOn(api, ...)` spies (restored before every test by `restoreMocks`),
 * and the clipboard helpers are one module double whose answers are reset in
 * `beforeEach`.
 */
import type React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'

// The real editor is a lazy Shiki/Pierre chunk; a textarea stands in for it, as
// in RemoteFilesPanel.test.tsx.
vi.mock('../pierre', async () => {
  const React = await import('react')
  return {
    PierreEditor: function Editor({ file, onChange }: { file: { contents: string }; onChange: (s: string) => void }) {
      const [value, setValue] = React.useState(file.contents)
      React.useEffect(() => setValue(file.contents), [file])
      return <textarea aria-label="editor" value={value} onChange={(e) => { setValue(e.target.value); onChange(e.target.value) }} />
    },
    PierrePatch: ({ patch }: { patch: string }) => <pre>{patch}</pre>,
  }
})

const clip = vi.hoisted(() => ({
  copyToClipboard: vi.fn<(text: string) => Promise<boolean>>(),
  copyCode: vi.fn<(text: string) => Promise<boolean>>(),
}))
vi.mock('../utils/clipboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/clipboard')>()),
  copyToClipboard: clip.copyToClipboard,
  copyCode: clip.copyCode,
}))

// DisplayPanel's providers, doubled the way its own specs double them.
const zoomState = vi.hoisted(() => ({ family: 'sans' }))
vi.mock('../hooks/ZoomProvider', () => ({
  useZoomCtx: () => ({
    zoom: 100,
    zoomSupported: true,
    zoomIn: () => {},
    zoomOut: () => {},
    reset: () => {},
    family: zoomState.family,
    setFontFamily: () => {},
    cycleFamily: () => {},
  }),
}))
vi.mock('../hooks/useTheme', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/useTheme')>()),
  useTheme: () => ({
    preference: 'dark',
    setTheme: () => {},
    colorTheme: 'default',
    setColorTheme: () => {},
    allThemes: [{ value: 'default', label: 'Default', custom: false }],
    theme: 'dark',
    themeVersion: 0,
    themeSwitching: false,
    addCustomTheme: () => {},
    deleteCustomTheme: () => {},
    loadCustomThemes: () => Promise.resolve(true),
    customThemesLoaded: true,
    customThemesLoadError: null,
    customThemeDataMap: new Map(),
    cycle: () => {},
  }),
  ThemeProvider: ({ children }: { children: React.ReactNode }) => children,
}))
vi.mock('../hooks/useUIMode', () => ({
  useUIMode: () => ({ uiMode: 'chat', setUIMode: () => {}, toggleUIMode: () => {} }),
  UIModeProvider: ({ children }: { children: React.ReactNode }) => children,
}))
vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({
    paletteColors: ['#ff0000', '#00ff00', '#0000ff'],
    colorMode: 'tint' as const,
    paletteName: 'trailhead',
    intensity: 'clear',
    boost: { activePct: [60, 60, 60], idlePct: [30, 30, 30] },
  }),
}))

import { api, ApiError, type RelayCrewEntry } from '../api/client'
import type { TailscaleInvitesStatus } from '../api/sharedCrewInvites'
import { renderWithProviders, createTestStore } from './helpers'
import { i18nT } from '../i18n/t'
import { sseStatus } from '../store/dashboardSlice'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  attachReport,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'
import RemoteFilesPanel from '../pages/chat/RemoteFilesPanel'
import MobileConnectModal from '../components/MobileConnectModal'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { DisplayPanel } from '../pages/settings/DisplayPanel'
import { CopyInviteMessage, InviteEntry } from '../pages/settings/TailscaleInvites'
import { KiroSignInStrip } from '../components/KiroSignInDialog'
import SharedCrewsCards from '../components/SharedCrewsCards'
import WebPreviewPanel from '../components/WebPreviewPanel'
import CommandBarOverlay from '../components/commandBar/CommandBarOverlay'
import NotificationPermissionHint from '../components/notifications/NotificationPermissionHint'
import { PinnedMessagesPanel } from '../pages/chat/PinnedMessagesPanel'
import DeployMyCrewDialog from '../pages/members/DeployMyCrew'
import { InAppUpdateFlow } from '../pages/settings/AboutPanelUpdateFlow'
import { PushSection } from '../pages/settings/NotificationsPushSection'
import { ThemeExperienceSettings } from '../pages/settings/ThemeExperienceSettings'
import '../i18n'

let unmountBand: () => void
beforeEach(() => {
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  unmountBand = registerOfflineBand()
  zoomState.family = 'sans'
  // Every row copies into a clipboard that refuses the write.
  clip.copyToClipboard.mockReset()
  clip.copyToClipboard.mockResolvedValue(false)
  clip.copyCode.mockReset()
  clip.copyCode.mockResolvedValue(false)
})
afterEach(() => {
  cleanup()
  unmountBand()
  __resetGatewayConnectedForTests()
  __resetErrorJournalForTests()
})

const goOffline = () => act(() => { setGatewayConnected(false) })

/** A gateway call that failed, as `api/client.ts` reports it: journaled with
 *  source `api` and the report pinned to the thrown error. */
function gatewayFailure(status: number, message: string, endpoint: string, body = '{}'): ApiError {
  const err = new ApiError(status, message, body)
  return attachReport(err, recordError({ source: 'api', message, status, endpoint }))
}

/** The notice is on screen, then the gateway goes offline with the band drawn, and it still is. */
async function staysThroughOutage(find: () => HTMLElement | Promise<HTMLElement>) {
  expect(await find()).toBeInTheDocument()
  goOffline()
  expect(await find()).toBeInTheDocument()
}

const byText = (text: string) => () => screen.findByText(text)

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } })
}

// ── RemoteFilesPanel ───────────────────────────────────────────────────────
describe('RemoteFilesPanel: a refused copy of unsaved edits', () => {
  const ROOT = { root: '/workspace/w', truncated: false }
  const COPY_FAILED = () => i18nT('sessionEnvironments.remoteFiles.copyFailed')
  beforeEach(() => {
    vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({
      profile: 'dev', provider: 'coder', profiles: [{ id: 'dev', name: 'Coder', provider: 'coder', workdir: '/workspace/w' }],
    } as never)
    vi.spyOn(api, 'chatSlotEnvironmentList').mockImplementation(async (_slot, path) =>
      (path === '.'
        ? { ...ROOT, path: '.', entries: [{ name: 'src', dir: true }] }
        : { ...ROOT, path: 'src', entries: [{ name: 'main.py', dir: false }] }) as never,
    )
  })
  function mountPanel() {
    const qc = client()
    onTestFinished(() => qc.clear())
    return render(
      <Provider store={createTestStore()}><QueryClientProvider client={qc}>
        <RemoteFilesPanel slot="chat-1" name="Remote" workdir="/workspace/w" />
      </QueryClientProvider></Provider>,
    )
  }
  async function openAndEdit(u: ReturnType<typeof userEvent.setup>) {
    await u.click(await screen.findByRole('treeitem', { name: /src/ }))
    await u.click(await screen.findByRole('treeitem', { name: /main\.py/ }))
    await u.type(await screen.findByLabelText('editor'), 'x')
  }

  it('RemoteFilesPanel.tsx:260 keeps the copy failure after a read the refresh could not make', async () => {
    const read = vi.spyOn(api, 'chatSlotEnvironmentRead').mockResolvedValue({ ...ROOT, path: 'src/main.py', content: 'a\n', binary: false } as never)
    const u = userEvent.setup()
    mountPanel()
    await openAndEdit(u)
    read.mockRejectedValue(new ApiError(400, 'refused', JSON.stringify({ code: 'path_refused' })))
    await u.click(screen.getByRole('button', { name: 'Refresh' }))
    await waitFor(() => expect(screen.queryByLabelText('editor')).toBeNull())
    await u.click(await screen.findByRole('button', { name: 'Copy my edits' }))
    await staysThroughOutage(byText(COPY_FAILED()))
  })

  it('RemoteFilesPanel.tsx:310 keeps the copy failure after the file became binary', async () => {
    const read = vi.spyOn(api, 'chatSlotEnvironmentRead').mockResolvedValue({ ...ROOT, path: 'src/main.py', content: 'a\n', binary: false } as never)
    const u = userEvent.setup()
    mountPanel()
    await openAndEdit(u)
    read.mockResolvedValue({ ...ROOT, path: 'src/main.py', content: 'x'.repeat(16), binary: true } as never)
    await u.click(screen.getByRole('button', { name: 'Refresh' }))
    await waitFor(() => expect(screen.queryByLabelText('editor')).toBeNull())
    await u.click(await screen.findByRole('button', { name: 'Copy my edits' }))
    await staysThroughOutage(byText(COPY_FAILED()))
  })

  it('RemoteFilesPanel.tsx:330 keeps the copy failure beside a save conflict', async () => {
    vi.spyOn(api, 'chatSlotEnvironmentRead').mockResolvedValue({ ...ROOT, path: 'src/main.py', content: 'a\n', binary: false } as never)
    vi.spyOn(api, 'chatSlotEnvironmentWrite').mockRejectedValue(new ApiError(409, 'changed', JSON.stringify({ code: 'file_changed' })))
    const u = userEvent.setup()
    mountPanel()
    await openAndEdit(u)
    await u.click(screen.getByRole('button', { name: 'Save' }))
    await u.click(await screen.findByRole('button', { name: 'Copy my edits' }))
    await staysThroughOutage(byText(COPY_FAILED()))
  })
})

// ── MobileConnectModal ─────────────────────────────────────────────────────
describe('MobileConnectModal: a refused Copy link', () => {
  beforeEach(() => {
    vi.spyOn(api, 'tailnetMobile').mockResolvedValue({ step: 'ready' } as never)
    vi.spyOn(api, 'sharedCrewCapabilities').mockResolvedValue(null as never)
  })

  it('MobileConnectModal.tsx:267 keeps the QR link copy failure', async () => {
    vi.spyOn(api, 'tailnetMobileQr').mockResolvedValue({ url: 'https://host/?token=live', image: 'data:image/png;base64,x' } as never)
    renderWithProviders(<MobileConnectModal kinds={['tailnet_qr']} onClose={() => {}} />)
    fireEvent.click(await screen.findByText('Show QR code'))
    fireEvent.click(await screen.findByText('Copy link'))
    await staysThroughOutage(() => screen.findByTestId('mobile-connect-qr-copy-error'))
  })

  it('MobileConnectModal.tsx:383 keeps the sign-in link copy failure', async () => {
    vi.spyOn(api, 'mobileLoginLink').mockResolvedValue({ url: 'https://ext/?token=once', expires_in: 300 } as never)
    renderWithProviders(<MobileConnectModal kinds={['login_link']} onClose={() => {}} />)
    fireEvent.click(screen.getByText('Create sign-in link'))
    fireEvent.click(await screen.findByText('Copy link'))
    await staysThroughOutage(() => screen.findByTestId('mobile-connect-link-copy-error'))
  })
})

// ── MarkdownTable ──────────────────────────────────────────────────────────
describe('MarkdownTable: a refused copy or width save', () => {
  const MD = ['| a | b |', '| --- | --- |', '| 1 | 2 |'].join('\n')

  it('MarkdownTable.tsx:216 keeps the table copy failure', async () => {
    render(<MarkdownRenderer content={MD} />)
    fireEvent.click(screen.getByTestId('table-copy-markdown'))
    await staysThroughOutage(byText(i18nT('components.markdownRenderer.copy_failed')))
  })

  it('MarkdownTable.tsx:219 keeps the width-not-saved notice', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('SecurityError') })
    render(<MarkdownRenderer content={MD} />)
    fireEvent.click(screen.getByTestId('table-expand'))
    await staysThroughOutage(byText(i18nT('components.markdownRenderer.table_width_not_saved')))
  })
})

// ── DisplayPanel ───────────────────────────────────────────────────────────
describe('DisplayPanel: local font access and the folder chooser', () => {
  beforeEach(() => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({} as never)
    vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
  })

  it('DisplayPanel.tsx:794 keeps the denied Local Font Access notice', async () => {
    zoomState.family = 'custom'
    vi.stubGlobal('queryLocalFonts', () => Promise.reject(new DOMException('denied', 'NotAllowedError')))
    onTestFinished(() => { vi.unstubAllGlobals() })
    renderWithProviders(<DisplayPanel />, { route: '/settings?tab=display&sub=view' })
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.settings.displayPanel.custom_font_family') }))
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(i18nT('pages.settings.displayPanel.custom_font_detect')) }))
    await staysThroughOutage(byText(i18nT('pages.settings.displayPanel.custom_font_detect_denied')))
  })

  describe('the theme install notice (mixed)', () => {
    beforeEach(() => {
      ;(window as { folderPickAPI?: unknown }).folderPickAPI = {
        available: async () => true,
        pick: async () => { throw new Error('dialog failed') },
      }
    })
    afterEach(() => { delete (window as { folderPickAPI?: unknown }).folderPickAPI })

    async function pickLocalFolder() {
      renderWithProviders(<DisplayPanel />, { route: '/settings?tab=display&sub=appearance' })
      fireEvent.click(await screen.findByRole('combobox', { name: i18nT('pages.settings.displayPanel.theme_source') }))
      fireEvent.click(await screen.findByRole('option', { name: i18nT('pages.settings.displayPanel.local_folder') }))
    }

    it('DisplayPanel.tsx:992 keeps the folder chooser failure', async () => {
      await pickLocalFolder()
      fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.settings.displayPanel.browse_theme_folder') }))
      await staysThroughOutage(byText(i18nT('pages.settings.displayPanel.browse_theme_folder_failed')))
    })

    it('DisplayPanel.tsx:992 hides a failed install the gateway answered', async () => {
      vi.spyOn(api, 'installTheme').mockImplementation(async () => { throw gatewayFailure(404, 'Theme pack not found', '/api/themes/install') })
      await pickLocalFolder()
      fireEvent.change(screen.getByLabelText(i18nT('pages.settings.displayPanel.theme_source_location')), { target: { value: '/tmp/theme' } })
      fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.displayPanel.install') }))
      expect(await screen.findByText('Theme pack not found')).toBeInTheDocument()
      goOffline()
      expect(screen.queryByText('Theme pack not found')).toBeNull()
    })
  })
})

// ── TailscaleInvites ───────────────────────────────────────────────────────
describe('TailscaleInvites: a refused invite copy', () => {
  it('TailscaleInvites.tsx:129 keeps the invite message copy failure', async () => {
    render(<QueryClientProvider client={client()}><CopyInviteMessage message={'line one\nline two'} testId="m" /></QueryClientProvider>)
    fireEvent.click(screen.getByTestId('m'))
    await staysThroughOutage(() => screen.findByTestId('m-error'))
  })

  it('TailscaleInvites.tsx:444 keeps the invite link copy failure', async () => {
    const status: TailscaleInvitesStatus = {
      connected: true, tailnet: 'example.ts.net', key_expires: '2099-01-01T00:00:00Z', key_expired: false, key_expires_soon: false,
      admin_share_url: 'https://login.tailscale.com/admin/machines', admin_keys_url: 'https://login.tailscale.com/admin/settings/keys',
      invites: [], members: [], last_sync_at: 0, sync: {},
    } as TailscaleInvitesStatus
    vi.spyOn(api, 'tailscaleInvites').mockResolvedValue(status)
    vi.spyOn(api, 'sharedCrewAccess').mockResolvedValue(null as never)
    vi.spyOn(api, 'sharedCrewSsm').mockResolvedValue(null as never)
    vi.spyOn(api, 'sharedCrewCapabilities').mockResolvedValue(undefined as never)
    vi.spyOn(api, 'sharedCrewPeople').mockResolvedValue(undefined as never)
    vi.spyOn(api, 'tailscaleCreateInvites').mockResolvedValue({
      invites: [{ id: '101', transport: 'tailscale', kind: 'link', email: '', multi_use: false, alias: '', avatar_id: '', created_at: 1_700_000_000, status: 'pending', accepted_login: '', invite_url: 'https://login.tailscale.com/admin/invite/abc' }],
    } as never)
    render(<QueryClientProvider client={client()}><InviteEntry /></QueryClientProvider>)
    fireEvent.click(await screen.findByTestId('share-hero-invite', {}, { timeout: 5000 }))
    await screen.findByTestId('invite-dialog')
    fireEvent.click(await screen.findByTestId('invite-mode-link'))
    fireEvent.click(screen.getByTestId('invite-send'))
    fireEvent.click(await screen.findByTestId('invite-copy-link'))
    await staysThroughOutage(() => screen.findByTestId('invite-copy-error'))
  })
})

// ── KiroSignInStrip ────────────────────────────────────────────────────────
describe('KiroSignInStrip: a refused request id copy', () => {
  it('KiroSignInDialog.tsx:177 keeps the request id copy failure', async () => {
    vi.spyOn(api, 'kasLoginStatus').mockResolvedValue({
      authenticated: false, provider: '', identity: '', transport: 'device', expires_at: null,
      expired: false, has_refresh_token: false, refresh_rejected: false, usable: false,
    } as never)
    renderWithProviders(<KiroSignInStrip title="Sign in to Kiro to keep chatting" requestId="69c7830a-1b2c-4d5e" />)
    fireEvent.click(screen.getByTestId('kiro-sign-in-copy-request-id'))
    await staysThroughOutage(() => screen.findByTestId('kiro-sign-in-copy-request-id-failed'))
  })
})

// ── SharedCrewsCards ───────────────────────────────────────────────────────
describe('SharedCrewsCards: a failed Open (mixed)', () => {
  const crew: RelayCrewEntry = {
    endpointId: 'ep-1', name: 'Platform team', crewType: 'TEAM', presence: 'CONNECTED',
    relayConnectionStatus: 'CONNECTED', crewUrl: 'https://ep-1.relay.example',
  } as RelayCrewEntry
  beforeEach(() => {
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew] } as never)
    vi.spyOn(api, 'relayViewerCrewsSeen').mockResolvedValue({ ok: true } as never)
  })
  afterEach(() => { delete (window as { relayCrewAPI?: unknown }).relayCrewAPI })

  it('SharedCrewsCards.tsx:113 keeps the blocked pop-up refusal', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null)
    renderWithProviders(<SharedCrewsCards />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Open Platform team' }))
    await waitFor(() => expect(open).toHaveBeenCalled())
    await staysThroughOutage(() => screen.findByTestId('shared-crew-refusal'))
  })

  it('SharedCrewsCards.tsx:113 hides a refusal the gateway made', async () => {
    const tab = { opener: {}, close: vi.fn(), location: { replace: vi.fn() } }
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    vi.spyOn(api, 'relayViewerBrowserOpen').mockImplementation(async () => {
      throw gatewayFailure(403, 'not granted', '/api/relay-viewer/browser-open', JSON.stringify({ error: 'x', code: 'CREW_ACCESS_NOT_GRANTED' }))
    })
    renderWithProviders(<SharedCrewsCards />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Open Platform team' }))
    expect(await screen.findByTestId('shared-crew-refusal')).toBeInTheDocument()
    goOffline()
    expect(screen.queryByTestId('shared-crew-refusal')).toBeNull()
  })
})

// ── WebPreviewPanel ────────────────────────────────────────────────────────
describe('WebPreviewPanel: a navigation the dashboard policy refused', () => {
  it('WebPreviewPanel.tsx:713 keeps the frame-blocked notice', async () => {
    localStorage.clear()
    const ORIGINS = [3000, 5173, 8080].flatMap(p => [`localhost:${p}`, `127.0.0.1:${p}`])
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { browser_local_origins: ORIGINS } } as never)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(undefined))
    onTestFinished(() => { vi.unstubAllGlobals() })
    renderWithProviders(<WebPreviewPanel sessionKey="sess-1" />)
    await waitFor(() => expect(screen.getByTestId('web-preview-panel').getAttribute('data-origins-loaded')).toBe('true'))
    fireEvent.click(screen.getByText('localhost:3000'))
    const e = new Event('securitypolicyviolation', { bubbles: true, composed: true })
    Object.defineProperty(e, 'effectiveDirective', { value: 'frame-src' })
    Object.defineProperty(e, 'violatedDirective', { value: 'frame-src' })
    Object.defineProperty(e, 'blockedURI', { value: 'https://accounts.google.com' })
    act(() => { document.dispatchEvent(e) })
    await staysThroughOutage(() => screen.findByTestId('web-preview-frame-blocked-notice'))
  })
})

// ── CommandBarOverlay ──────────────────────────────────────────────────────
describe('CommandBarOverlay: a refused copy of the selected row', () => {
  it('CommandBarOverlay.tsx:1102 keeps the copy failure', async () => {
    vi.spyOn(api, 'listApps').mockResolvedValue([] as never)
    vi.spyOn(api, 'chatFolders').mockResolvedValue([] as never)
    vi.spyOn(api, 'artifacts').mockResolvedValue({ artifacts: [] } as never)
    renderWithProviders(<CommandBarOverlay open onClose={() => {}} />)
    const input = screen.getByRole('combobox')
    fireEvent.change(input, { target: { value: 'theme' } })
    await waitFor(() => expect(screen.queryAllByRole('option').length).toBeGreaterThan(1))
    const selected = () => screen.queryAllByRole('option').find(r => r.getAttribute('aria-selected') === 'true')
    for (let step = 0; step < 12 && !(selected()?.textContent || '').includes('Setting'); step += 1) {
      fireEvent.keyDown(input, { key: 'ArrowDown' })
    }
    expect(selected()?.textContent).toContain('Setting')
    fireEvent.keyDown(input, { key: 'c', metaKey: true })
    await staysThroughOutage(byText(i18nT('apps.commandBar.copy_failed')))
  })
})

// ── NotificationPermissionHint ─────────────────────────────────────────────
describe('NotificationPermissionHint: a refused dismissal save', () => {
  it('NotificationPermissionHint.tsx:57 keeps the save failure', async () => {
    class FakeNotification {
      static permission: NotificationPermission = 'default'
      static requestPermission = async () => 'default' as NotificationPermission
    }
    vi.stubGlobal('Notification', FakeNotification)
    onTestFinished(() => { vi.unstubAllGlobals() })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('SecurityError') })
    render(<NotificationPermissionHint hasNotes />)
    fireEvent.click(screen.getByRole('button', { name: 'Not now' }))
    await staysThroughOutage(() => screen.findByTestId('notification-permission-hint-save-failed'))
  })
})

// ── PinnedMessagesPanel ────────────────────────────────────────────────────
describe('PinnedMessagesPanel: a refused pin copy', () => {
  it('PinnedMessagesPanel.tsx:239 keeps the copy failure', async () => {
    const pin = { id: 'p1', slot_key: 'slot-abc', mid: 'm1', message_ts: '1700000000.000', role: 'assistant' as const, preview: 'Here is the answer', pinned_at: '2026-01-01T00:00:00Z' }
    render(
      <PinnedMessagesPanel pins={[pin]} loading={false} slotKey="slot-abc" slotTitle="Test Chat" mode="dashboard"
        onJumpToMessage={() => {}} onUnpin={() => {}} />,
    )
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.chat.pins.copy_preview') }))
    await staysThroughOutage(() => screen.findByTestId('pins-copy-error'))
  })
})

// ── DeployMyCrew ───────────────────────────────────────────────────────────
describe('DeployMyCrew: a refused address copy', () => {
  it('DeployMyCrew.tsx:343 keeps the copy failure', async () => {
    vi.spyOn(api, 'cloudLaunches').mockResolvedValue({
      jobs: [{
        id: 'j1', provider_id: 'aws_ec2', profile: 'dev', region: 'us-west-2', size_key: 'small', tag: 'crew-alpha',
        status: 'done', steps: [], instance_id: 'i-0abc123def4567890', created_at: 1_700_000_000, updated_at: 1_700_000_000,
      }],
    } as never)
    vi.spyOn(api, 'listInstances').mockResolvedValue({ instances: [{ ssm_target: 'i-0abc123def4567890', ssh_host: '' }], active: true } as never)
    renderWithProviders(<DeployMyCrewDialog open onClose={() => {}} members={[{ name: 'Ada' }]} />)
    fireEvent.click(await screen.findByTestId('deploy-address-copy'))
    await staysThroughOutage(() => screen.findByTestId('deploy-address-copy-error'))
  })
})

// ── AboutPanelUpdateFlow ───────────────────────────────────────────────────
describe('InAppUpdateFlow: a refused approve-command copy', () => {
  it('AboutPanelUpdateFlow.tsx:701 keeps the copy failure', async () => {
    vi.spyOn(api, 'armStatus').mockResolvedValue({
      armed: true, managed_by: 'kirocrew', request_id: 'r1', version: '9.9.9', expires_in: 590, approve_command: 'kirocrew update approve',
    } as never)
    const store = createTestStore()
    store.dispatch(sseStatus({
      uptime: '1m', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0,
      update_available: true, update_can_apply: false, update_can_arm: true, update_latest_version: '9.9.9',
      update_channel: 'insider', update_managed_by: 'kirocrew',
    } as never))
    renderWithProviders(<InAppUpdateFlow version="9.9.9" />, { store })
    const armed = await screen.findByTestId('in-app-update-armed')
    fireEvent.click(within(armed).getByRole('button', { name: /copy/i }))
    await staysThroughOutage(() => screen.findByTestId('arm-copy-error'))
  })
})

// ── NotificationsPushSection ───────────────────────────────────────────────
describe('PushSection: push notifications (mixed)', () => {
  function installPush(permission: NotificationPermission) {
    const subscription = { endpoint: 'https://push.example.com/x', toJSON: () => ({ endpoint: 'https://push.example.com/x' }), unsubscribe: async () => true }
    const pushManager = { getSubscription: async () => null, subscribe: async () => subscription }
    const real = Object.getOwnPropertyDescriptor(navigator, 'serviceWorker')
    Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: { ready: Promise.resolve({ pushManager }) } })
    onTestFinished(() => {
      if (real) Object.defineProperty(navigator, 'serviceWorker', real)
      else delete (navigator as unknown as { serviceWorker?: unknown }).serviceWorker
    })
    class FakeNotification {
      static permission: NotificationPermission = 'default'
      static requestPermission = async () => permission
    }
    vi.stubGlobal('Notification', FakeNotification)
    vi.stubGlobal('PushManager', function PushManager() {})
    onTestFinished(() => { vi.unstubAllGlobals() })
  }
  const toggle = () => screen.getByRole('switch', { name: new RegExp(i18nT('pages.settings.notificationsPanel.push_toggle_label')) })

  it('NotificationsPushSection.tsx:78 keeps a permission the browser did not give', async () => {
    installPush('default')
    render(<PushSection />)
    fireEvent.click(toggle())
    await staysThroughOutage(byText(i18nT('pages.settings.notificationsPanel.push_error_permission')))
  })

  it('NotificationsPushSection.tsx:78 hides a subscribe the gateway refused', async () => {
    installPush('granted')
    vi.spyOn(api, 'vapidPublicKey').mockImplementation(async () => { throw gatewayFailure(503, 'Failed to fetch', '/api/push/vapid-public-key') })
    render(<PushSection />)
    fireEvent.click(toggle())
    expect(await screen.findByText(i18nT('pages.settings.notificationsPanel.push_error_subscribe'))).toBeInTheDocument()
    goOffline()
    expect(screen.queryByText(i18nT('pages.settings.notificationsPanel.push_error_subscribe'))).toBeNull()
  })
})

// ── ThemeExperienceSettings ────────────────────────────────────────────────
describe('ThemeExperienceSettings: a refused toggle save', () => {
  it('ThemeExperienceSettings.tsx:98 keeps the storage failure', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('SecurityError') })
    const data = new Map([['keptg3', { level: 2, assets: { hasAudio: true } }]]) as never
    render(<ThemeExperienceSettings colorTheme="custom-keptg3" customThemeDataMap={data} />)
    fireEvent.click(screen.getByRole('switch', { name: new RegExp(i18nT('pages.settings.displayPanel.theme_experience_sounds')) }))
    await staysThroughOutage(byText(i18nT('components.themeExperienceLayer.save_failed_storage')))
  })
})
