/**
 * Notices that stay while the gateway is offline (#48925), group 5.
 *
 * While the offline band is on the page an `ErrorNotice` hides only when its
 * failure came from a gateway call (`isGatewayFailure`: its report says `api`,
 * or a gateway call carried its exact message). Each notice here answers
 * something the person did. Where the failure was made on this machine (a
 * clipboard, a desktop bridge, a pop-up) nothing is recorded and the notice
 * stays. Where the gateway answered it, the row records that failure the way
 * `api/client.ts` does (`gatewayFailure`, or the real client over a stubbed
 * `fetch`) and the notice hides: the band speaks for it.
 *
 * Each row renders the real component, drives the person's action to its
 * failure, checks the notice shows, then takes the gateway offline with the
 * band mounted and checks the notice is still there, or gone. The voice bar
 * rows render the bar with an error string no gateway call carried, and also
 * check that the recording's own controls (Retry, Save, Discard) stay beside it.
 */

// The reveal rows need the gateway's own machine with a launcher; every other
// row keeps the branding the app would read.
const brandingEnv = vi.hoisted(() => ({ reveal: false }))
vi.mock('../hooks/useBranding', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../hooks/useBranding')>()
  return {
    ...actual,
    useBranding: () => {
      const b = actual.useBranding()
      return brandingEnv.reveal ? { ...b, directLocal: true, desktopLauncher: true } : b
    },
  }
})

// As the Files tab's own suites stub its tree, and the side panel's suite its
// terminal: the rows here are about the notices, not the tree or the shell.
vi.mock('../pierre/tree', () => ({
  TreeSkeleton: () => null,
  PierreWorkspaceTree: () => <div data-testid="tree" />,
}))
vi.mock('../components/LazyCliPanel', () => ({ default: () => <div data-testid="cli-panel" /> }))
vi.mock('../components/terminalSessions', () => ({
  disposeTerminalSession: vi.fn(),
  useDeleteTerminalSession: () => ({ mutate: vi.fn() }),
}))

import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { createRef, useEffect } from 'react'
import { createTestStore, renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'
import { api, ApiError, type RelayCrewEntry } from '../api/client'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  attachReport,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'
import { setCrewPins, setStableOrder } from '../components/InstanceTabBar'
import { __resetPanelTabs, usePanelTabs } from '../hooks/usePanelTabs'
import { setTerminalEnabledFlag } from '../utils/terminalRegistry'
import MarkdownPanel from '../components/MarkdownPanel'
import { ComposerBox } from '../components/SelectionToolbar'
import { _resetMicOwner } from '../chat-core/composer/useComposerVoice'
import TeamCrewsSwitcher from '../components/TeamCrewsGroup'
import VoiceStatusBar from '../components/VoiceStatusBar'
import CommandBarOverlay from '../components/commandBar/CommandBarOverlay'
import { Lightbox } from '../components/MarkdownRenderer'
import LinkOpenLayer, { setLinkOpenMintForTest } from '../linkOpen/LinkOpenLayer'
import FilesHomePanel from '../pages/chat/FilesHomePanel'
import FolderPanel from '../pages/chat/FolderPanel'
import SidePanel from '../pages/chat/SidePanel'
import { RevokeControl } from '../pages/settings/TailscaleInvites'

const goOffline = () => act(() => { setGatewayConnected(false) })

/** The notice is on screen, and still is once the gateway drops with the band up. */
async function staysThroughOutage(find: () => HTMLElement | Promise<HTMLElement>) {
  expect(await find()).toBeInTheDocument()
  goOffline()
  expect(await find()).toBeInTheDocument()
}

/** The notice is on screen, and is gone once the gateway drops with the band up. */
async function hidesInOutage(find: () => Promise<HTMLElement>) {
  const el = await find()
  expect(el).toBeInTheDocument()
  goOffline()
  expect(el).not.toBeInTheDocument()
}

/** A gateway call that failed, as `api/client.ts` reports it: journaled with
 *  source `api` and the report pinned to the thrown error. */
function gatewayFailure(status: number, message: string, endpoint: string): ApiError {
  const err = new ApiError(status, message, '{}')
  return attachReport(err, recordError({ source: 'api', message, status, endpoint }))
}

const byTestId = (id: string) => () => screen.findByTestId(id, undefined, { timeout: 5000 })

let unmountBand: () => void
beforeEach(() => {
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  unmountBand = registerOfflineBand()
  brandingEnv.reveal = false
})
afterEach(() => {
  cleanup()
  unmountBand()
  __resetGatewayConnectedForTests()
  __resetErrorJournalForTests()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  localStorage.clear()
})

// ── MarkdownPanel: a file action that failed ──

describe('MarkdownPanel action notice', () => {
  it('MarkdownPanel.tsx:471 hides an Add to artifact library whose file read the gateway refused', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: unknown) => {
      const url = String(input)
      if (url.startsWith('/api/knowledge/config')) return { ok: true, json: async () => ({ enabled: false, supported_formats: [] }) }
      if (url.startsWith('/api/knowledge/sources')) return { ok: true, json: async () => [] }
      return { ok: false, status: 404, headers: { get: () => null }, text: async () => '' }
    }))
    vi.spyOn(api, 'artifacts').mockResolvedValue({ artifacts: [] } as never)
    vi.spyOn(api, 'artifact').mockResolvedValue({ live_dirty: false, pinned: false } as never)
    vi.spyOn(api, 'fileDiff').mockResolvedValue({ diff: '', original: '', status: 'clean' } as never)
    const createArtifact = vi.spyOn(api, 'createArtifact').mockResolvedValue({ slug: 'notes-md', version: 1 } as never)
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <MarkdownPanel embedded filePath="/tmp/notes.md" content={'# Title\n'} onContentChange={vi.fn()} onSave={vi.fn(async () => {})} onClose={vi.fn()} initialDiffMode={false} />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    fireEvent.click(await screen.findByLabelText('Add to artifact library'))
    expect(await screen.findByTestId('markdown-panel-action-error')).toHaveTextContent(i18nT('components.markdownPanel.cannot_read_file'))
    expect(createArtifact).not.toHaveBeenCalled()
    await hidesInOutage(byTestId('markdown-panel-action-error'))
  })
})

// ── SelectionToolbar: the comment box's mic ──

describe('SelectionToolbar comment box voice notice', () => {
  it('SelectionToolbar.tsx:1749 hides the mic failure when the gateway cannot read the voice settings', async () => {
    _resetMicOwner()
    vi.spyOn(api, 'sttConfig').mockImplementation(async () => { throw gatewayFailure(500, 'HTTP 500', '/api/stt/config') })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ComposerBox
          inputRef={createRef<HTMLTextAreaElement>()}
          autoFocus={false}
          actions={[]}
          copiedId={null}
          hintIdBase="h"
          onAction={() => {}}
          onSubmit={() => {}}
          onEscape={() => {}}
          onCopyShortcut={async () => true}
          onGrow={() => {}}
          text="looks wrong"
          onTextChange={() => {}}
          copyFailed={false}
          onDismissCopyFailed={() => {}}
          submitting={false}
          submitFailed={false}
          onDismissSubmitFailed={() => {}}
          voiceTarget={1}
        />
      </QueryClientProvider>,
    )
    const notice = () => screen.findByText(i18nT('components.commentVoiceButton.settings_unavailable'))
    await hidesInOutage(notice)
  })
})

// ── TeamCrewsGroup: an open handed over from a note ──

describe('TeamCrewsSwitcher open-from-note notice', () => {
  const crew: RelayCrewEntry = {
    endpointId: 'ep-9', name: 'Lab', crewType: 'PERSONAL', presence: 'CONNECTED',
    relayConnectionStatus: 'CONNECTED', crewUrl: 'https://ep-9.relay.example',
  }
  it("TeamCrewsGroup.tsx:373 keeps a note's Open whose new tab the browser blocked", async () => {
    setCrewPins([])
    setStableOrder(false)
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew] })
    vi.spyOn(api, 'listInstances').mockResolvedValue({
      active: true, instances: [], warm_set_cap: 5,
      sso: { state: 'ok', seconds_remaining: 72000, expires_at: null, reason: 'valid' },
    })
    vi.spyOn(window, 'open').mockReturnValue(null)
    const store = createTestStore({ instances: { warm: {}, activeId: null, mru: [], unread: {} } })
    renderWithProviders(<TeamCrewsSwitcher variant="inline" />, { store, route: '/?relay_crew=ep-9' })
    await staysThroughOutage(byTestId('relay-crew-open-refusal'))
  })
})

// ── VoiceStatusBar: a failed transcription with its recording kept ──

describe('VoiceStatusBar error with a kept recording', () => {
  const ERROR = 'Transcription request failed.'

  it('VoiceStatusBar.tsx:178 keeps the notice, Retry and the recording menu (Save, Discard) offline', async () => {
    const kept = { retryable: true, retry: vi.fn(), save: vi.fn(), discard: vi.fn() }
    render(<VoiceStatusBar recording={false} level={0} error={ERROR} keptRecording={kept} onSelectDevice={vi.fn()} />)
    expect(screen.getByTestId('voice-status-error')).toHaveTextContent(ERROR)
    goOffline()
    expect(screen.getByTestId('voice-status-error')).toHaveTextContent(ERROR)
    fireEvent.click(screen.getByTestId('voice-kept-retry'))
    expect(kept.retry).toHaveBeenCalledTimes(1)
    const more = screen.getByTestId('voice-kept-more')
    fireEvent.keyDown(more, { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('components.voiceStatusBar.save_recording') }))
    expect(kept.save).toHaveBeenCalledTimes(1)
    fireEvent.keyDown(more, { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('components.voiceStatusBar.discard_recording') }))
    expect(kept.discard).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('voice-status-error')).toHaveTextContent(ERROR)
  })

  it('VoiceStatusBar.tsx:178 keeps the notice, Save and Discard offline when Retry is not offered', () => {
    const kept = { retryable: false, retry: vi.fn(), save: vi.fn(), discard: vi.fn() }
    render(<VoiceStatusBar recording={false} level={0} error={ERROR} keptRecording={kept} onSelectDevice={vi.fn()} />)
    expect(screen.getByTestId('voice-status-error')).toHaveTextContent(ERROR)
    goOffline()
    expect(screen.getByTestId('voice-status-error')).toHaveTextContent(ERROR)
    fireEvent.click(screen.getByTestId('voice-kept-save'))
    fireEvent.click(screen.getByTestId('voice-kept-discard'))
    expect(kept.save).toHaveBeenCalledTimes(1)
    expect(kept.discard).toHaveBeenCalledTimes(1)
  })
})

// ── CommandBarOverlay: a row whose work failed ──

describe('CommandBarOverlay action notice', () => {
  it('CommandBarOverlay.tsx:815 hides a New Session the gateway could not create', async () => {
    vi.spyOn(api, 'listApps').mockResolvedValue([] as never)
    vi.spyOn(api, 'chatFolders').mockResolvedValue([] as never)
    vi.spyOn(api, 'artifacts').mockResolvedValue({ artifacts: [] } as never)
    vi.spyOn(api, 'dashboardConfig').mockResolvedValue({} as never)
    const create = vi.spyOn(api, 'createChatSlot').mockImplementation(async () => { throw gatewayFailure(500, 'create failed', '/api/chat/slots') })
    renderWithProviders(<CommandBarOverlay open onClose={() => {}} />)
    const title = i18nT('apps.commandBar.cmd_new_session')
    const input = screen.getByRole('combobox')
    fireEvent.change(input, { target: { value: title } })
    const selected = () => screen.queryAllByRole('option').find(r => r.getAttribute('aria-selected') === 'true')
    await waitFor(() => expect(selected()?.textContent).toContain(title))
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(create).toHaveBeenCalled())
    await hidesInOutage(() => screen.findByText(i18nT('apps.commandBar.action_failed', { action: title })))
  })
})

// ── Lightbox: Copy image ──

describe('Lightbox copy notice', () => {
  it('Lightbox.tsx:962 keeps a copy the clipboard refused', async () => {
    const png = new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' })
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, blob: async () => png })))
    vi.stubGlobal('ClipboardItem', class { constructor(public items: Record<string, unknown>) {} })
    vi.stubGlobal('navigator', { ...navigator, clipboard: { write: vi.fn(async () => { throw new DOMException('denied', 'NotAllowedError') }) } })
    render(<Lightbox />)
    act(() => {
      window.dispatchEvent(new CustomEvent('lightbox', { detail: { images: [{ src: '/api/file-raw?path=/tmp/p0.png', alt: 'p0' }], index: 0 } }))
    })
    const press = (el: HTMLElement) => act(() => {
      fireEvent.pointerDown(el, { button: 0 })
      fireEvent.pointerUp(el)
      fireEvent.click(el)
    })
    press(await screen.findByTestId('lightbox-actions-menu'))
    press(await screen.findByTestId('lightbox-copy-image'))
    await staysThroughOutage(byTestId('lightbox-copy-error'))
  })
})

// ── LinkOpenLayer: Open in app ──

describe('LinkOpenLayer open notice', () => {
  const APP = {
    name: 'tickets',
    displayName: 'Tickets',
    enabled: true,
    linkOpenGrant: { hosts: ['tickets.example.com'], fullUrl: false },
    manifest: { contributes: { linkOpen: [{ id: 'open', entry: 'dist/open.mjs', hosts: ['tickets.example.com'] }] } },
  }
  afterEach(() => {
    setLinkOpenMintForTest()
    // Unmount first: the dialog is portalled into the body.
    cleanup()
    document.body.replaceChildren()
  })

  it('LinkOpenLayer.tsx:474 hides an open whose frame the gateway could not mint', async () => {
    ;(window as unknown as { happyDOM: { setURL(url: string): void } }).happyDOM.setURL('http://localhost:6776/')
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    vi.spyOn(window, 'open').mockImplementation(() => null)
    // The layer logs why the open failed; that line is expected here.
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const listApps = vi.spyOn(api, 'listApps').mockResolvedValue([APP] as never)
    setLinkOpenMintForTest(vi.fn(async () => { throw gatewayFailure(500, 'mint failed', '/api/apps/tickets/frame') }))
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
    const failed = () => within(screen.getByTestId('link-open-failed')).getByRole('alert')
    expect(failed()).toHaveTextContent(i18nT('components.linkOpen.failed', { app: 'Tickets' }))
    goOffline()
    expect(within(screen.getByTestId('link-open-failed')).queryByRole('alert')).toBeNull()
  })
})

// ── The Files tab and the folder tab: Show in file manager ──

describe('reveal notices', () => {
  beforeEach(() => {
    brandingEnv.reveal = true
    vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(api, 'revealPath').mockImplementation(async () => { throw gatewayFailure(500, 'no file manager', '/api/reveal') })
  })

  it('FilesHomePanel.tsx:266 hides a Show in file manager the gateway could not run', async () => {
    vi.spyOn(api, 'projectTree').mockResolvedValue({ root: '/repo/p', paths: [], repo: true } as never)
    vi.spyOn(api, 'projectGitStatus').mockResolvedValue({ repo: true, files: [] } as never)
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { terminal: {} } } as never)
    renderWithProviders(<FilesHomePanel projectDir="/repo/p" onFileOpen={vi.fn()} onOpenTerminal={vi.fn()} onExternalTerminalFailed={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.markdownPanel.show_in_file_manager') }))
    expect(await byTestId('files-home-reveal-error')()).toHaveTextContent(i18nT('components.filePathMenu.reveal_failed'))
    await hidesInOutage(byTestId('files-home-reveal-error'))
  })

  it('FolderPanel.tsx:589 hides a Show in file manager the gateway could not run', async () => {
    vi.spyOn(api, 'browseFiles').mockResolvedValue({
      path: '/Users/me/ws', parent: '/Users/me',
      dirs: [{ name: 'src', path: '/Users/me/ws/src', mtime: 1 }],
      files: [{ name: 'README.md', path: '/Users/me/ws/README.md', mtime: 2 }],
    })
    renderWithProviders(<FolderPanel path="/Users/me/ws" onClose={vi.fn()} />)
    const trigger = await screen.findByTestId('folder-panel-more')
    act(() => { fireEvent.pointerDown(trigger, { button: 0, ctrlKey: false, pointerType: 'mouse' }) })
    const menu = await screen.findByRole('menu')
    await act(async () => { fireEvent.click(within(menu).getByRole('menuitem', { name: i18nT('components.markdownPanel.show_in_file_manager') })) })
    expect(await byTestId('folder-panel-reveal-error')()).toHaveTextContent(i18nT('components.filePathMenu.reveal_failed'))
    await hidesInOutage(byTestId('folder-panel-reveal-error'))
  })
})

// ── SidePanel: Open in external terminal fell back ──

describe('SidePanel external terminal note', () => {
  beforeEach(() => {
    brandingEnv.reveal = true
    setTerminalEnabledFlag(true)
    __resetPanelTabs()
    vi.spyOn(api, 'projectTree').mockResolvedValue({ root: '/repo', paths: [], repo: true })
    vi.spyOn(api, 'projectGitStatus').mockResolvedValue({ repo: true, files: [] })
    vi.spyOn(api, 'chatSlotEnvironment').mockResolvedValue({ profile: null, profiles: [] } as never)
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { terminal: { external_app: 'kitty' } } } as never)
    ;(window as { externalTerminalAPI?: unknown }).externalTerminalAPI = {
      detect: vi.fn().mockResolvedValue({ apps: [{ id: 'kitty', label: 'kitty' }], capable: true }),
      open: vi.fn().mockResolvedValue({ ok: false, error: 'launch-failed' }),
    }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ grant: 'g'.repeat(43), app: 'kitty' }),
    }))
  })
  afterEach(() => {
    cleanup()
    setTerminalEnabledFlag(false)
    __resetPanelTabs()
    delete (window as { externalTerminalAPI?: unknown }).externalTerminalAPI
  })

  function Harness() {
    const tabsCtl = usePanelTabs('slot-a')
    const openView = tabsCtl.openView
    useEffect(() => { openView('files') }, [openView])
    return <SidePanel tabsCtl={tabsCtl} slot="slot-a" projectDir="/repo" onFileOpen={vi.fn()} onFileSave={async () => {}} onClose={() => {}} />
  }

  it('SidePanel.tsx:1071 keeps the note that the desktop app could not start the terminal', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <Provider store={createTestStore()}>
          <MemoryRouter initialEntries={['/chat']}>
            <Routes><Route path="/chat" element={<Harness />} /></Routes>
          </MemoryRouter>
        </Provider>
      </QueryClientProvider>,
    )
    const wait = { timeout: 5000 }
    const trigger = await screen.findByLabelText('Project actions', undefined, wait)
    fireEvent.keyDown(trigger, { key: 'Enter' })
    fireEvent.click(await screen.findByText('Open in kitty (separate window)', undefined, wait))
    await staysThroughOutage(byTestId('side-panel-external-terminal-fallback'))
  })
})

// ── TailscaleInvites: a Remove the gateway refused ──

describe('TailscaleInvites error line', () => {
  it('TailscaleInvites.tsx:258 hides a Remove invite the gateway refused', async () => {
    const revoke = vi.spyOn(api, 'tailscaleRevokeInvite').mockImplementation(async () => { throw gatewayFailure(500, 'refused', '/api/tailscale/invites/inv-1') })
    renderWithProviders(<RevokeControl inviteId="inv-1" name="Ana" />)
    const u = userEvent.setup()
    await u.click(screen.getByTestId('invite-revoke'))
    await u.click(screen.getByTestId('invite-revoke-confirm'))
    await waitFor(() => expect(revoke).toHaveBeenCalled())
    await hidesInOutage(byTestId('invite-revoke-error'))
  })
})
