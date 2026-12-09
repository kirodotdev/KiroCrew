/**
 * Notices that answer a person's own action with a failure this browser or the
 * desktop shell produced stay on screen while the gateway is offline and the
 * offline band is drawn (#48925).
 *
 * During an outage the band reports, an `ErrorNotice` hides only when its
 * failure came from a gateway call (`isGatewayFailure`). A refused clipboard
 * write, a desktop bridge that said no, a storage write the browser refused or
 * an image the browser could not encode records nothing, so the band does not
 * speak for it and the notice stays. Each row renders the real component,
 * drives the person's action until the local failure shows, checks the notice
 * is there, then takes the gateway offline and checks it is still there. A
 * notice that can also carry a gateway failure keeps only its local form: those
 * rows record the failure the way `api/client.ts` does (`gatewayFailure`) and
 * check that the gateway form hides.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useRef } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import userEvent from '@testing-library/user-event'

const { copyMock, toPngMock, toBlobMock, dashCfgMock, themeEnv, desktop, popouts } = vi.hoisted(() => ({
  copyMock: vi.fn<(text: string) => Promise<boolean>>(),
  toPngMock: vi.fn<(blob: Blob) => Promise<Blob>>(),
  toBlobMock: vi.fn<(...args: unknown[]) => Promise<Blob | null>>(),
  dashCfgMock: vi.fn<() => Promise<Record<string, unknown>>>(),
  // `null`: the real theme hook. ThemeExperienceLayer's row sets a pack here.
  themeEnv: { value: null as unknown },
  desktop: { isElectron: false },
  popouts: { focus: vi.fn(), navigate: vi.fn() },
}))

// Every copy site in this file copies through the shared helper; the Lightbox
// row re-encodes a picture through `imageBlobToPng`. The rest stays real.
vi.mock('../utils/clipboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/clipboard')>()),
  copyToClipboard: (text: string) => copyMock(text),
  imageBlobToPng: (blob: Blob) => toPngMock(blob),
}))
// The share dialog rasterizes its card with html-to-image; the test DOM has no canvas.
vi.mock('html-to-image', () => ({ toBlob: (...args: unknown[]) => toBlobMock(...args) }))
vi.mock('../api/dashboardConfigQuery', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/dashboardConfigQuery')>()),
  fetchDashboardConfig: () => dashCfgMock(),
}))
vi.mock('../hooks/useTheme', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/useTheme')>()
  return { ...actual, useTheme: () => (themeEnv.value ?? actual.useTheme()) as ReturnType<typeof actual.useTheme> }
})
vi.mock('../lib/electron', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/electron')>()),
  get isElectron() { return desktop.isElectron },
}))
vi.mock('../hooks/useAppPopouts', () => ({
  useAppPopouts: () => ({ isPoppedOut: () => false, focus: popouts.focus }),
}))
vi.mock('../utils/appPopout', () => ({ navigatePopout: popouts.navigate }))

import { api, ApiError } from '../api/client'
import { copyToClipboard } from '../utils/clipboard'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  attachReport,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'
import { i18nT } from '../i18n/t'
import { createTestStore, renderWithProviders } from './helpers'
import { APP_FRAME_TAG } from '../appFrame/frameProtocol'
import { fromFrame, installFrameWindows, postFrom, sentTo, type Sent } from './LinkPreviewFramesTestUtils'
import UpdateModal from '../components/UpdateModal'
import SelectionToolbar, { type SelectionAction, type SelectionComposer } from '../components/SelectionToolbar'
import { MessageActionPopover, setMessageActionMintForTest, type CancelReason } from '../messageActions/MessageActionLayer'
import { resolveMessageActions } from '../messageActions/messageActionRegistry'
import { PrereqRow, SigninPromptBlock } from '../pages/settings/RemoteCrewPanelLaunch'
import type { LaunchJob } from '../api/client'
import { CodeBlock } from '../components/CodeBlock'
import { __resetCodeWrapForTests } from '../hooks/useCodeWrap'
import FilePathMenu from '../components/FilePathMenu'
import RemoteCrewSetupSkip from '../components/RemoteCrewSetupSkip'
import ThemeExperienceLayer from '../components/ThemeExperienceLayer'
import { saveExperienceChoice } from '../utils/themeConsent'
import WindowsTitlebarMenu from '../components/WindowsTitlebarMenu'
import { Lightbox } from '../components/markdown/Lightbox'
import LinkOpenLayer, { setLinkOpenMintForTest } from '../linkOpen/LinkOpenLayer'
import ShareMessageModal from '../pages/chat/share/ShareMessageModal'
import WakaTimeTab from '../pages/overview/WakaTimeTab'
import { SlackManifestUpdate } from '../pages/settings/SlackManifestUpdate'
import { config as slackConfig, status as slackStatus } from './slackCodePanelFixtures'
import { OfflineBand } from '../shell/OfflineBand'

installFrameWindows()

if (!Range.prototype.getBoundingClientRect) {
  Range.prototype.getBoundingClientRect = function () { return new DOMRect(10, 10, 100, 20) }
}

// Desktop and app-frame doubles some rows answer per test; the file-level
// beforeEach resets them so no answer reaches another row.
const install = vi.fn<() => Promise<unknown>>()
const relaunch = vi.fn<() => Promise<{ ok: boolean; error?: string }>>()
const actionMint = vi.fn(async () => ({ frame: '/app-frame/notes-app/messageActions/save/fid/tok', frameId: 'fid', capability: 'cap-1', ttl: 900 }))

/** The gateway drops while the band is on the page. */
const goOffline = () => act(() => { setGatewayConnected(false) })

/** A gateway call that failed, as `api/client.ts` reports it: journaled with
 *  source `api` and the report pinned to the thrown error. */
function gatewayFailure(status: number, message: string, endpoint: string): ApiError {
  const err = new ApiError(status, message, '{}')
  return attachReport(err, recordError({ source: 'api', message, status, endpoint }))
}

let unmountBand: () => void
beforeEach(() => {
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  unmountBand = registerOfflineBand()
  copyMock.mockReset()
  copyMock.mockResolvedValue(false)
  install.mockReset()
  relaunch.mockReset()
  actionMint.mockReset()
  toPngMock.mockReset()
  toBlobMock.mockReset()
  dashCfgMock.mockReset()
  dashCfgMock.mockResolvedValue({ social_share_sites: ['x', 'linkedin'] })
  popouts.focus.mockReset()
  popouts.navigate.mockReset()
  themeEnv.value = null
  desktop.isElectron = false
})
afterEach(() => {
  cleanup()
  unmountBand()
  document.body.replaceChildren()
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
})

// ── UpdateModal ──────────────────────────────────────────────────────────────

describe('UpdateModal (desktop update bridge)', () => {
  beforeEach(() => {
    install.mockResolvedValue({ ok: true })
    relaunch.mockResolvedValue({ ok: true })
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = { armsOnQuit: true, install, relaunch }
  })
  afterEach(() => {
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })

  const mount = () => {
    const view = renderWithProviders(<UpdateModal />)
    const push = (next: Record<string, unknown>) =>
      act(async () => { view.queryClient.setQueryData(['update-state'], next) })
    return { ...view, push }
  }

  it('keeps the gateway-still-running refusal of an install (UpdateModal.tsx:195)', async () => {
    const { push } = mount()
    await push({ state: 'installing', version: '9.9.9' })
    await push({ state: 'error', phase: 'install', code: 'gateway-still-running', stopCommand: 'kirocrew stop --port 5476', version: '9.9.9' })
    const notice = await screen.findByTestId('update-modal-gateway-refusal')
    expect(notice).toHaveTextContent(i18nT('pages.settings.aboutPanel.update_error_gateway_still_running'))
    goOffline()
    expect(screen.getByTestId('update-modal-gateway-refusal')).toBeInTheDocument()
  })

  it('keeps the failed-install body (UpdateModal.tsx:232)', async () => {
    const { push } = mount()
    await push({ state: 'installing', version: '9.9.9' })
    await push({ state: 'error', phase: 'install', version: '9.9.9' })
    expect(await screen.findByTestId('update-modal-install-failed')).toHaveTextContent(i18nT('components.updateModal.install_failed_body'))
    goOffline()
    expect(screen.getByTestId('update-modal-install-failed')).toBeInTheDocument()
  })

  it('keeps a refused Restart now (UpdateModal.tsx:356)', async () => {
    relaunch.mockResolvedValue({ ok: false, error: 'relaunch is only available from the local dashboard' })
    const { push } = mount()
    await push({ state: 'downloaded', version: '9.9.9', armed: true })
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.updateModal.restart_now') }))
    expect(await screen.findByTestId('update-modal-restart-error')).toHaveTextContent(i18nT('components.updateModal.restart_now_failed'))
    goOffline()
    expect(screen.getByTestId('update-modal-restart-error')).toBeInTheDocument()
  })

  it('keeps an install request the main process rejected (UpdateModal.tsx:371)', async () => {
    install.mockRejectedValue(new Error('ipc failed'))
    const { push } = mount()
    await push({ state: 'downloaded', version: '9.9.11' })
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.updateModal.install_on_quit') }))
    expect(await screen.findByTestId('update-modal-install-error')).toHaveTextContent(i18nT('pages.settings.aboutPanel.update_error_install_unknown'))
    goOffline()
    expect(screen.getByTestId('update-modal-install-error')).toBeInTheDocument()
  })
})

// ── SelectionToolbar ─────────────────────────────────────────────────────────

describe('SelectionToolbar (clipboard)', () => {
  const TEXT = 'alpha beta gamma'
  function Harness({ composer }: { composer?: SelectionComposer }) {
    const ref = useRef<HTMLDivElement>(null)
    const actions: SelectionAction[] = [{ id: 'copy', icon: <span />, label: 'Copy', onClick: (text: string) => copyToClipboard(text) }]
    return (
      <div>
        <div ref={ref} data-testid="container">{TEXT}</div>
        <SelectionToolbar containerRef={ref} actions={actions} composer={composer} />
      </div>
    )
  }
  function select(word: string) {
    const node = screen.getByTestId('container').firstChild as Text
    const start = node.data.indexOf(word)
    const range = document.createRange()
    range.setStart(node, start)
    range.setEnd(node, start + word.length)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    fireEvent.mouseUp(document, { clientX: 100, clientY: 50 })
  }
  afterEach(() => { window.getSelection()?.removeAllRanges() })

  it('keeps a refused copy from the plain toolbar row (SelectionToolbar.tsx:1472)', async () => {
    render(<Harness />)
    select('beta')
    fireEvent.click(await screen.findByRole('button', { name: 'Copy' }))
    expect(await screen.findByText(i18nT('components.selectionToolbar.copy_failed'))).toBeInTheDocument()
    expect(copyMock).toHaveBeenCalledWith('beta')
    goOffline()
    expect(screen.getByText(i18nT('components.selectionToolbar.copy_failed'))).toBeInTheDocument()
  })

  it('keeps a refused copy from the comment composer (SelectionToolbar.tsx:1738)', async () => {
    render(<Harness composer={{ onOpen: vi.fn(), onSubmit: vi.fn(), onClose: vi.fn() }} />)
    select('beta')
    await screen.findByLabelText('Comment on the selected text')
    fireEvent.click(screen.getByRole('button', { name: 'Copy' }))
    const box = screen.getByTestId('selection-composer')
    expect(await within(box).findByText(i18nT('components.selectionToolbar.copy_failed'))).toBeInTheDocument()
    goOffline()
    expect(within(box).getByText(i18nT('components.selectionToolbar.copy_failed'))).toBeInTheDocument()
  })
})

// ── MessageActionPopover ─────────────────────────────────────────────────────

describe('MessageActionPopover', () => {
  const action = resolveMessageActions([{
    name: 'notes-app',
    displayName: 'Notes',
    enabled: true,
    version: '1.0.0',
    manifest: { contributes: { messageActions: [{ id: 'save', title: 'Save to notes', entry: 'dist/frame.mjs' }] } },
    messageActionGrant: {
      actions: [{ id: 'save', title: 'Save to notes', roles: ['assistant'], format: 'plain', maxChars: 32000, popover: { width: 360, maxHeight: 480 } }],
      staged: [],
    },
  } as never])[0]
  beforeEach(() => {
    actionMint.mockImplementation(async () => ({ frame: '/app-frame/notes-app/messageActions/save/fid/tok', frameId: 'fid', capability: 'cap-1', ttl: 900 }))
    setMessageActionMintForTest(actionMint)
  })
  afterEach(() => { setMessageActionMintForTest() })

  const popover = (text: string | null) => {
    const anchor = document.createElement('div')
    document.body.appendChild(anchor)
    const reason: { current: CancelReason } = { current: 'closed' }
    return render(<MessageActionPopover req={{ action, source: { markdown: 'Hi', text, role: 'assistant' }, anchor }} reasonRef={reason} onClose={vi.fn()} />)
  }

  it('keeps the refusal of a bubble it could not read (MessageActionLayer.tsx:371)', async () => {
    popover(null)
    const failed = screen.getByTestId('message-action-failed')
    expect(within(failed).getByRole('alert')).toHaveTextContent(i18nT('components.messageActions.text_unreadable', { app: 'Notes' }))
    goOffline()
    expect(within(failed).getByRole('alert')).toHaveTextContent(i18nT('components.messageActions.text_unreadable', { app: 'Notes' }))
  })

  it('hides the same notice when its failure is the gateway refusing the mint (MessageActionLayer.tsx:371, gateway form)', async () => {
    actionMint.mockImplementation(async () => { throw gatewayFailure(403, 'app frame mint failed: 403', '/api/apps/notes-app/frame') })
    popover('Hi')
    const failed = await screen.findByTestId('message-action-failed')
    expect(within(failed).getByRole('alert')).toHaveTextContent(i18nT('components.messageActions.load_failed', { app: 'Notes' }))
    goOffline()
    expect(within(failed).queryByRole('alert')).toBeNull()
  })

  it('keeps a refused copy of the app offer (MessageActionLayer.tsx:385)', async () => {
    popover('Hello docs')
    const el = await waitFor(() => {
      const f = document.querySelector<HTMLIFrameElement>('iframe[data-message-action-frame]')
      if (!f) throw new Error('no frame yet')
      return f
    })
    await waitFor(() => expect(sentTo(el)[0]).toMatchObject({ type: 'init' }))
    act(() => postFrom({ [APP_FRAME_TAG]: 1, type: 'ready' }, el.contentWindow))
    const invoke = sentTo(el).find((m) => m.type === 'message.invoke') as Sent
    act(() => postFrom({ [APP_FRAME_TAG]: 1, type: 'result.offer', invocationId: invoke.invocationId, seq: 1, kind: 'copy', value: 'x' }, el.contentWindow))
    fireEvent.click(screen.getByTestId('message-action-copy'))
    expect(await screen.findByText(i18nT('components.messageActions.copy_failed'))).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(i18nT('components.messageActions.copy_failed'))).toBeInTheDocument()
  })
})

// ── Remote Crew launch blocks ────────────────────────────────────────────────

describe('Remote Crew setup (clipboard)', () => {
  it('keeps a refused copy of the device code (RemoteCrewPanelLaunch.tsx:290)', async () => {
    const job = {
      id: 'j-sign', tag: 'kc-4d10', profile: '', region: 'us-east-1', size_key: 'light', provider_id: 'aws_ec2',
      status: 'awaiting_signin', created_at: 0, updated_at: 0,
      signin: { url: 'https://view.awsapps.com/start/#/device?user_code=LIVE', code: 'LIVE' },
      steps: [
        { key: 'preflight', label: 'Checked your AWS setup', state: 'done' },
        { key: 'provision', label: 'Created the instance', state: 'done' },
        { key: 'signin', label: 'Sign in to Kiro', state: 'active' },
        { key: 'connect', label: 'Connect', state: 'pending' },
      ],
    } as unknown as LaunchJob
    renderWithProviders(<SigninPromptBlock job={job} onRestart={vi.fn()} restarting={false} onFetch={vi.fn()} fetching={false} />)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.remoteCrewPanel.copy_code_aria', { code: 'LIVE' }) }))
    expect(await screen.findByTestId('signin-copy-error')).toHaveTextContent(i18nT('pages.settings.remoteCrewPanel.copy_failed'))
    expect(copyMock).toHaveBeenCalledWith('LIVE')
    goOffline()
    expect(screen.getByTestId('signin-copy-error')).toBeInTheDocument()
  })

  // The row draws the failure its panel hands it: RemoteCrewPanel.tsx:1034 and
  // :1050 set the two clipboard messages, :1059 and :1062 a gateway error.
  const row = (error: string) => (
    <ul><PrereqRow ok={false} title="Session Manager plugin" detail="Not installed" command="sudo dnf install smp" onCopyCommand={vi.fn()} error={error} /></ul>
  )

  it.each([
    ['Copy command', 'pages.settings.remoteCrewPanel.copy_failed'],
    ['Copy policy JSON', 'pages.settings.remoteCrewPanel.copy_policy_failed'],
  ])('keeps the %s clipboard refusal on its row (RemoteCrewPanelLaunch.tsx:813)', (_action, key) => {
    render(row(i18nT(key)))
    expect(screen.getByRole('alert')).toHaveTextContent(i18nT(key))
    goOffline()
    expect(screen.getByRole('alert')).toHaveTextContent(i18nT(key))
  })

  it('hides the same row notice when it carries a gateway error (RemoteCrewPanelLaunch.tsx:813, gateway form)', () => {
    // RemoteCrewPanel.tsx:1065 hands the row the message of the rejected call.
    render(row(gatewayFailure(500, 'Could not build the host policy', '/api/cloud/iam-policy').message))
    expect(screen.getByRole('alert')).toHaveTextContent('Could not build the host policy')
    goOffline()
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

// ── CodeBlock ────────────────────────────────────────────────────────────────

describe('CodeBlock (browser storage)', () => {
  beforeEach(() => { __resetCodeWrapForTests() })

  it('keeps the line-wrap choice the storage refused (CodeBlock.tsx:450)', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('storage disabled') })
    render(<CodeBlock code="const x = 1" lang="ts" complete={false} />)
    fireEvent.click(screen.getByTestId('code-block-wrap-toggle'))
    expect(screen.getByRole('alert')).toHaveTextContent(i18nT('components.codeBlock.wrap_not_saved'))
    goOffline()
    expect(screen.getByRole('alert')).toHaveTextContent(i18nT('components.codeBlock.wrap_not_saved'))
  })
})

// ── FilePathMenu ─────────────────────────────────────────────────────────────

describe('FilePathMenu (desktop file-open bridge)', () => {
  afterEach(() => { delete (window as { fileOpenAPI?: unknown }).fileOpenAPI })

  it('keeps an editor launch the shell refused (FilePathMenu.tsx:399)', async () => {
    const open = vi.fn(async () => ({ ok: false, error: 'editor refused' }))
    ;(window as { fileOpenAPI?: unknown }).fileOpenAPI = { open }
    renderWithProviders(<FilePathMenu filePath="/home/user/project/report.md"><span data-testid="trigger">report.md</span></FilePathMenu>)
    fireEvent.contextMenu(screen.getByTestId('trigger'))
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Open in editor' }))
    expect(await screen.findByTestId('file-path-menu-editor-error')).toHaveTextContent('editor refused')
    goOffline()
    expect(screen.getByTestId('file-path-menu-editor-error')).toBeInTheDocument()
  })
})

// ── RemoteCrewSetupSkip ──────────────────────────────────────────────────────

describe('RemoteCrewSetupSkip (desktop remote-crew bridge)', () => {
  afterEach(() => { delete (window as { remoteCrewSetupAPI?: unknown }).remoteCrewSetupAPI })

  it('keeps a switch the desktop app could not start (RemoteCrewSetupSkip.tsx:79)', async () => {
    ;(window as { remoteCrewSetupAPI?: unknown }).remoteCrewSetupAPI = {
      available: vi.fn(async () => true),
      start: vi.fn(async () => { throw new Error('ipc failed') }),
    }
    render(<RemoteCrewSetupSkip />)
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.kiroPrerequisiteGate.remote_only_skip') }))
    expect(await screen.findByTestId('remote-crew-setup-skip-error')).toHaveTextContent(i18nT('components.kiroPrerequisiteGate.remote_only_failed'))
    goOffline()
    expect(screen.getByTestId('remote-crew-setup-skip-error')).toBeInTheDocument()
  })
})

// ── ThemeExperienceLayer ─────────────────────────────────────────────────────

describe('ThemeExperienceLayer (browser storage)', () => {
  const originalMatchMedia = window.matchMedia
  afterEach(() => { window.matchMedia = originalMatchMedia })

  it('keeps a persona grant the storage refused (ThemeExperienceLayer.tsx:862)', async () => {
    localStorage.clear()
    window.matchMedia = vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }) as unknown as typeof window.matchMedia
    const slug = 'bikini-bottom'
    themeEnv.value = {
      theme: 'dark',
      colorTheme: `custom-${slug}`,
      paintedTheme: `custom-${slug}`,
      customThemeDataMap: new Map([[slug, {
        slug, name: 'Bikini Bottom', emoji: '🫧', level: 2,
        assets: { overlays: ['bubbles'], topbar: { dark: true, light: true }, hasAudio: true, hasPersona: true, branding: { botName: 'Bubbles' }, personaInfo: { sha256: 'sha-abc', chars: 4, text: 'boo!' } },
      }]]),
      setColorTheme: vi.fn(),
    }
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError') })
    try {
      render(<Provider store={createTestStore()}><ThemeExperienceLayer /></Provider>)
      await userEvent.click(screen.getByRole('button', { name: 'Save' }))
      expect(await screen.findByText(i18nT('components.themeExperienceLayer.save_failed_storage'))).toBeInTheDocument()
      goOffline()
      expect(screen.getByText(i18nT('components.themeExperienceLayer.save_failed_storage'))).toBeInTheDocument()
    } finally {
      setItem.mockRestore()
      // A stored save drops the choice kept for this tab, so it cannot leak into later cases.
      act(() => { saveExperienceChoice(slug, {}, null) })
      localStorage.clear()
    }
  })
})

// ── WindowsTitlebarMenu ──────────────────────────────────────────────────────

describe('WindowsTitlebarMenu (desktop menu bridge)', () => {
  afterEach(() => { delete (window as { electronAPI?: unknown }).electronAPI })

  it('keeps a menu click the shell refused (WindowsTitlebarMenu.tsx:304)', async () => {
    const rows = [{ type: 'normal', index: 0, label: 'Settings…', accelerator: 'Alt+,', enabled: true, gated: false, checked: false }]
    ;(window as { electronAPI?: unknown }).electronAPI = {
      getAppMenuItems: vi.fn(async () => rows),
      executeAppMenuItem: vi.fn(async () => false),
    }
    render(<header><WindowsTitlebarMenu /></header>)
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    fireEvent.click(await screen.findByRole('menuitem', { name: /Settings/ }))
    const text = i18nT('app.titlebar_menu_refused_notice', { item: 'Settings…' })
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    goOffline()
    expect(screen.getByRole('alert')).toHaveTextContent(text)
  })
})

// ── Lightbox ─────────────────────────────────────────────────────────────────

describe('Lightbox (picture download)', () => {
  const WEBVIEW_UA = 'Mozilla/5.0 (Linux; Android 14; Pixel 8 Build/AP2A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/126.0 Mobile Safari/537.36'
  afterEach(() => { vi.unstubAllGlobals() })

  it('keeps a download the browser could not encode (Lightbox.tsx:948)', async () => {
    // An Android in-app browser saves only png or svg, so a jpeg is re-encoded
    // in the browser first; here that encode fails, before any gateway call.
    vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(WEBVIEW_UA)
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, blob: async () => new Blob([new Uint8Array([0xff, 0xd8, 0xff])], { type: 'image/jpeg' }) })))
    vi.stubGlobal('open', vi.fn())
    toPngMock.mockRejectedValue(new Error('canvas unavailable'))
    render(<Lightbox />)
    act(() => {
      window.dispatchEvent(new CustomEvent('lightbox', { detail: { images: [{ src: '/api/file-raw?path=/tmp/pic.jpg', alt: 'pic' }], index: 0 } }))
    })
    fireEvent.keyDown(window, { key: 'd' })
    expect(await screen.findByTestId('lightbox-download-error')).toHaveTextContent(i18nT('components.markdownPanel.download_failed'))
    goOffline()
    expect(screen.getByTestId('lightbox-download-error')).toBeInTheDocument()
  })
})

// ── LinkOpenLayer ────────────────────────────────────────────────────────────

describe('LinkOpenLayer (clipboard)', () => {
  const APP = {
    name: 'tickets',
    displayName: 'Tickets',
    enabled: true,
    linkOpenGrant: { hosts: ['tickets.example.com'], fullUrl: false },
    manifest: { contributes: { linkOpen: [{ id: 'open', entry: 'dist/open.mjs', hosts: ['tickets.example.com'] }] } },
  }
  const linkMint = vi.fn(async (..._args: unknown[]) => ({ frame: '/app-frame/tickets/linkOpen/open/f/tok', frameId: 'f', capability: 'cap-1', ttl: 3600 }))
  afterEach(() => { setLinkOpenMintForTest() })

  it("keeps a refused copy of the app's offered text (LinkOpenLayer.tsx:460)", async () => {
    ;(window as unknown as { happyDOM: { setURL(url: string): void } }).happyDOM.setURL('http://localhost:6776/')
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    vi.spyOn(window, 'open').mockImplementation(() => null)
    const listApps = vi.spyOn(api, 'listApps').mockResolvedValue([APP] as never)
    setLinkOpenMintForTest(linkMint)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<MemoryRouter initialEntries={['/chat']}><QueryClientProvider client={qc}><LinkOpenLayer /></QueryClientProvider></MemoryRouter>)
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(listApps).toHaveBeenCalled()

    const a = document.createElement('a')
    a.href = 'https://tickets.example.com/t/TK-1'
    a.textContent = 'TK-1'
    const holder = document.createElement('div')
    holder.setAttribute('data-link-preview-scope', '')
    holder.append(a)
    document.body.append(holder)
    await act(async () => {
      a.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 }))
      await vi.advanceTimersByTimeAsync(0)
    })
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Open in Tickets' }))
      await vi.advanceTimersByTimeAsync(0)
    })
    const el = document.querySelector<HTMLIFrameElement>('iframe[data-link-open-frame]')!
    act(() => { fromFrame(el, 'ready') })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const id = sentTo(el).filter((m) => m.type === 'link.open')[0].invocationId
    act(() => {
      fromFrame(el, 'invocation.resize', { invocationId: id, width: 600, height: 400 })
      fromFrame(el, 'result.offer', { invocationId: id, seq: 1, kind: 'copy', value: 'TK-1' })
    })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    fireEvent.keyDown(screen.getByRole('button', { name: 'More actions' }), { key: 'Enter' })
    const offerCopy = await screen.findByTestId('link-open-offer-copy')
    await act(async () => {
      fireEvent.click(offerCopy)
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(copyMock).toHaveBeenCalledWith('TK-1')
    expect(screen.getByTestId('link-open-copy-failed')).toHaveTextContent(i18nT('components.linkOpen.copy_failed'))
    goOffline()
    expect(within(screen.getByTestId('link-open-copy-failed')).getByRole('alert')).toHaveTextContent(i18nT('components.linkOpen.copy_failed'))
  })
})

// ── ShareMessageModal ────────────────────────────────────────────────────────

describe('ShareMessageModal (image export)', () => {
  it('keeps an image the browser could not export (ShareMessageModal.tsx:357)', async () => {
    toBlobMock.mockResolvedValue(null)
    render(<ShareMessageModal onClose={() => {}} messageText="Triaged 47 issues overnight." shareEnabled />)
    await waitFor(() => expect(screen.getByTestId('share-download')).toBeEnabled())
    fireEvent.click(screen.getByTestId('share-download'))
    expect(await screen.findByTestId('share-export-error')).toHaveTextContent(i18nT('pages.chat.share.export_failed'))
    goOffline()
    expect(screen.getByTestId('share-export-error')).toBeInTheDocument()
  })
})

// ── WakaTimeTab ──────────────────────────────────────────────────────────────

describe('WakaTimeTab (desktop browser hand-off)', () => {
  afterEach(() => { delete window.wakatimeConnectAPI })

  it('keeps a Connect the desktop shell could not hand to the browser (WakaTimeTab.tsx:372)', async () => {
    desktop.isElectron = true
    window.wakatimeConnectAPI = { openInBrowser: vi.fn(async () => false) }
    vi.spyOn(api, 'wakatimeStats').mockResolvedValue({ configured: false } as never)
    vi.spyOn(api, 'wakatimeOauthStatus').mockResolvedValue({ connected: false, client_configured: true } as never)
    const authorize = vi.spyOn(api, 'wakatimeOauthAuthorize')
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={['/settings/overview?view=wakatime']}><WakaTimeTab /></MemoryRouter></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: /connect with wakatime/i }))
    const text = i18nT('pages.overview.wakatimeTab.oauth_desktop_notice')
    const notice = await screen.findByText(text)
    expect(notice.closest('[role="alert"]')).not.toBeNull()
    expect(authorize).not.toHaveBeenCalled()
    goOffline()
    expect(screen.getByText(text).closest('[role="alert"]')).not.toBeNull()
  })
})

// ── SlackManifestUpdate ──────────────────────────────────────────────────────

describe('SlackManifestUpdate (clipboard)', () => {
  it('keeps a refused copy of the manifest (SlackManifestUpdate.tsx:533)', async () => {
    vi.spyOn(api, 'getSlackManifestStatus').mockResolvedValue(slackStatus({ status: 'needs_update', missing_scopes: ['code_channels:manage'] }))
    renderWithProviders(<SlackManifestUpdate data={slackConfig({ code_channels: true })} manifestText={'display_information: {}\n'} />)
    await screen.findByTestId('slack-manifest-update')
    fireEvent.click(screen.getByRole('button', { name: 'Copy manifest' }))
    const text = i18nT('pages.settings.slackPanel.copy_manifest_failed')
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    goOffline()
    expect(screen.getByRole('alert')).toHaveTextContent(text)
  })
})

// ── OfflineBand ──────────────────────────────────────────────────────────────

describe('OfflineBand', () => {
  it('keeps its own notice, the one sign that the gateway is unreachable (OfflineBand.tsx:166)', () => {
    goOffline()
    render(<OfflineBand offline connected={false} cause={null} relayCrewWindow={false} announce={false} />)
    expect(screen.getByTestId('offline-band-notice')).toBeInTheDocument()
  })
})

