/**
 * Kept notices while the gateway is offline, group g0 (#48925).
 *
 * While the offline band is drawn, an `ErrorNotice` hides only when its failure
 * came from a gateway call (`isGatewayFailure`: its report says `api`, or a
 * gateway call carried its exact message). A failure produced on this machine
 * (the desktop bridge, the clipboard, a file picker, a pop-up the browser
 * refused, a storage write) records nothing, so its notice stays. Each kept row
 * renders the real component, drives that local failure, checks the notice is
 * shown, takes the gateway offline with the band on the page, and checks the
 * notice is still shown. Where the same notice can also carry a gateway
 * failure, a second row records that failure the way `api/client.ts` does
 * (`gatewayFailure` below) and checks that this form hides.
 *
 * The clipboard rows refuse the real clipboard (an async API that rejects and
 * an `execCommand` that answers false), so every copy helper reports the
 * failure the way a browser that refused it would.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createElement } from 'react'
import { store } from '../store'
import { api, ApiError, type McpServer, type RelayCrewEntry } from '../api/client'
import { i18nT } from '../i18n/t'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  attachReport,
  recordError,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'
import { renderWithProviders, createTestStore } from './helpers'
import { AboutPanel } from '../pages/settings/AboutPanel'
import { ShortcutsPanel } from '../pages/settings/ShortcutsPanel'
import { DesktopGatewayRestartRow, useDesktopGatewayRestart } from '../pages/settings/DesktopGatewayRestartRow'
import { TailnetOriginCard } from '../pages/settings/SecurityPanelTailnet'
import ExternalOpenFailedNotice from '../components/ExternalOpenFailedNotice'
import ProjectPicker from '../components/ProjectPicker'
import TeamCrewsSwitcher from '../components/TeamCrewsGroup'
import WidgetFrame from '../components/WidgetFrame'
import MarkdownRenderer from '../components/MarkdownRenderer'
import { ThemePromptCallout } from '../components/themeEditor'
import FilesHomePanel from '../pages/chat/FilesHomePanel'
import { BrandingProvider } from '../hooks/useBranding'
import McpTab from '../pages/overview/McpTab'
import SelectionActionLayer, { setSelectionActionMintForTest } from '../selectionActions/SelectionActionLayer'
import { closeSelectionLayer, openSelectionItem, setSelectionActionsAvailable } from '../selectionActions/selectionActionStore'
import { resolveSelectionActions } from '../selectionActions/selectionActionRegistry'
import { APP_FRAME_TAG } from '../appFrame/frameProtocol'
import { installFrameWindows, postFrom, sentTo } from './LinkPreviewFramesTestUtils'
import { setCrewPins, setStableOrder } from '../components/InstanceTabBar'

// `isElectron` is read once at module load; the summon-hotkey row needs it true,
// every other row the jsdom default (false).
const electronEnv = vi.hoisted(() => ({ on: false }))
vi.mock('../lib/electron', async importOriginal => {
  const actual = await importOriginal<typeof import('../lib/electron')>()
  return { ...actual, get isElectron() { return electronEnv.on } }
})

// The Files tab's tree, as its own suites stub it: the rows here are about the
// notice above the tree, not the tree.
vi.mock('../pierre/tree', () => ({
  TreeSkeleton: () => null,
  PierreWorkspaceTree: () => <div data-testid="tree" />,
}))

type Win = Record<string, unknown>
const win = window as unknown as Win
const BRIDGES = ['updateAPI', 'electronAPI', 'gatewayRestartAPI', 'folderPickAPI', 'relayCrewAPI', 'externalTerminalAPI']

const realExec = Object.getOwnPropertyDescriptor(document, 'execCommand')
const realClipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
const realItem = (globalThis as { ClipboardItem?: unknown }).ClipboardItem

/** Make every clipboard layer refuse, as a browser that denied the write does. */
function refuseClipboard() {
  const denied = () => Promise.reject(new DOMException('clipboard-write refused', 'NotAllowedError'))
  ;(globalThis as { ClipboardItem?: unknown }).ClipboardItem = class { constructor(_d: unknown) {} }
  Object.defineProperty(navigator, 'clipboard', { value: { writeText: vi.fn(denied), write: vi.fn(denied) }, configurable: true })
  Object.defineProperty(document, 'execCommand', { value: () => false, configurable: true })
}

function restoreClipboard() {
  if (realClipboard) Object.defineProperty(navigator, 'clipboard', realClipboard)
  else Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
  if (realExec) Object.defineProperty(document, 'execCommand', realExec)
  else delete (document as { execCommand?: unknown }).execCommand
  ;(globalThis as { ClipboardItem?: unknown }).ClipboardItem = realItem
}

const goOffline = () => act(() => { setGatewayConnected(false) })

/** A gateway call that failed, as `api/client.ts` reports it: journaled with
 *  source `api` and the report pinned to the thrown error. */
function gatewayFailure(status: number, message: string, endpoint: string, body = '{}'): ApiError {
  const err = new ApiError(status, message, body)
  return attachReport(err, recordError({ source: 'api', message, status, endpoint }))
}

/** The alert whose text contains `text`, or null. */
function alertWith(text: string): HTMLElement | null {
  return screen.queryAllByRole('alert').find(el => (el.textContent ?? '').includes(text)) ?? null
}

/** The part of a catalog message before its placeholder. */
const lead = (key: string) => i18nT(key, { reason: '\u0000' }).split('\u0000')[0]

let unmountBand: () => void
beforeEach(() => {
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  unmountBand = registerOfflineBand()
  electronEnv.on = false
  // Any gateway read a row does not stub answers an empty success.
  vi.stubGlobal('fetch', vi.fn(async () => ({
    ok: true, status: 200,
    json: async () => ({}),
    text: async () => '',
    headers: new Headers({ 'content-type': 'application/json' }),
  })))
})

afterEach(() => {
  cleanup()
  unmountBand()
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  restoreClipboard()
  for (const k of BRIDGES) delete win[k]
})

/* ── Settings → About: the desktop updater ── */

type UpdateState = Record<string, unknown>

function mountAbout(bridge: Record<string, unknown> = {}, info: Record<string, unknown> = {}) {
  win.updateAPI = {
    onState: () => () => {},
    check: vi.fn(async () => ({ ok: true })),
    download: vi.fn(async () => ({ ok: true })),
    install: vi.fn(async () => ({ ok: true })),
    armsOnQuit: true,
    getInfo: vi.fn(async () => ({
      version: '0.1.2', channel: 'stable', packaged: true, stampedChannel: 'stable', channelSwitchable: false, ...info,
    })),
    ...bridge,
  }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AboutPanel />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
  return { setState: (s: UpdateState) => act(() => { qc.setQueryData(['update-state'], s) }) }
}

/** The About card has read the updater's info: the version chip shows it. */
const aboutReady = () => waitFor(() => expect(screen.getByTestId('about-version').textContent).toContain('0.1'))

describe('Settings → About keeps its updater notices offline', () => {
  it("AboutPanel.tsx:471 a check the updater reported failed (Couldn't check for updates)", async () => {
    const { setState } = mountAbout()
    await aboutReady()
    setState({ state: 'error', phase: 'check', code: 'network' })
    const text = lead('pages.settings.aboutPanel.couldn_t_check_for_updates_reason')
    await waitFor(() => expect(alertWith(text)).not.toBeNull())
    goOffline()
    expect(alertWith(text)).not.toBeNull()
  })

  it('AboutPanel.tsx:481 Check for updates whose bridge call rejected', async () => {
    mountAbout({ check: vi.fn(async () => { throw new Error('ipc refused') }) })
    await aboutReady()
    fireEvent.click(await screen.findByRole('button', { name: /check for updates/i }))
    expect(await screen.findByTestId('check-request-failed')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('check-request-failed')).toBeInTheDocument()
  })

  it('AboutPanel.tsx:586 a download the updater reported failed', async () => {
    const { setState } = mountAbout()
    await aboutReady()
    setState({ state: 'error', phase: 'download', version: '0.1.3', code: 'network' })
    expect(await screen.findByTestId('update-download-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('update-download-error')).toBeInTheDocument()
  })

  it('AboutPanel.tsx:601 Download whose bridge call rejected', async () => {
    const { setState } = mountAbout({ download: vi.fn(async () => { throw new Error('ipc refused') }) })
    await aboutReady()
    setState({ state: 'found', version: '0.1.3' })
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.settings.aboutPanel.download_install') }))
    expect(await screen.findByTestId('update-download-request-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('update-download-request-error')).toBeInTheDocument()
  })

  it('AboutPanel.tsx:609 Install when I quit whose bridge call rejected', async () => {
    const { setState } = mountAbout({ install: vi.fn(async () => { throw new Error('ipc refused') }) })
    await aboutReady()
    setState({ state: 'downloaded', version: '0.1.3' })
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.updateModal.install_on_quit') }))
    expect(await screen.findByTestId('update-install-request-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('update-install-request-error')).toBeInTheDocument()
  })

  it('AboutPanel.tsx:631 Restart now whose relaunch the shell refused', async () => {
    const { setState } = mountAbout({ relaunch: vi.fn(async () => ({ ok: false, error: 'not the local dashboard' })) })
    await aboutReady()
    setState({ state: 'downloaded', version: '0.1.3', armed: true })
    fireEvent.click(await screen.findByTestId('update-restart-now'))
    expect(await screen.findByTestId('update-restart-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('update-restart-error')).toBeInTheDocument()
  })

  it('AboutPanel.tsx:946 the desktop app gave no app info', async () => {
    mountAbout({ getInfo: vi.fn(async () => null) })
    expect(await screen.findByTestId('update-info-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('update-info-error')).toBeInTheDocument()
  })

  it('AboutPanel.tsx:1117 a channel switch the shell refused', async () => {
    const setChannel = vi.fn(async () => ({ ok: false, error: 'The insider feed is not reachable.' }))
    mountAbout({ setChannel }, { channelSwitchable: true })
    await screen.findByTestId('channel-switcher')
    fireEvent.click(screen.getByRole('radio', { name: /^Insider$/ }))
    expect(await screen.findByTestId('channel-error')).toHaveTextContent('The insider feed is not reachable.')
    goOffline()
    expect(screen.getByTestId('channel-error')).toBeInTheDocument()
  })

  it('AboutPanel.tsx:1388 Copy command on a managed lane the clipboard refused', async () => {
    refuseClipboard()
    mountAbout({}, { updateCommand: 'brew upgrade kiro-crew', managedBy: 'Homebrew' })
    await screen.findByTestId('managed-update-command')
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.aboutPanel.copy_command') }))
    const text = i18nT('pages.settings.aboutPanel.copy_failed_select_the_command_and_copy_it_manually')
    await waitFor(() => expect(alertWith(text)).not.toBeNull())
    goOffline()
    expect(alertWith(text)).not.toBeNull()
  })
})

/* ── Settings → About: Restart gateway in the desktop app ── */

function RestartRow() {
  const state = useDesktopGatewayRestart()
  return <DesktopGatewayRestartRow state={state} />
}

describe('Settings → About keeps the desktop restart notice offline', () => {
  it('DesktopGatewayRestartRow.tsx:77 a restart the app could not run', async () => {
    win.gatewayRestartAPI = { available: vi.fn(async () => true), restart: vi.fn(async () => 'unavailable') }
    render(<RestartRow />)
    const button = await screen.findByTestId('gateway-restart-desktop')
    fireEvent.click(button)
    fireEvent.click(screen.getByTestId('gateway-restart-desktop'))
    expect(await screen.findByTestId('desktop-gateway-restart-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('desktop-gateway-restart-error')).toBeInTheDocument()
  })
})

/* ── Settings → Shortcuts ── */

describe('Settings → Shortcuts keeps its save notices offline', () => {
  beforeEach(() => { localStorage.clear() })

  it('ShortcutsPanel.tsx:174 a summon hotkey change the shell refused', async () => {
    electronEnv.on = true
    win.electronAPI = {
      getGlobalHotkey: vi.fn(async () => ({ accelerator: 'Alt+Space', requested: 'Alt+Space' })),
      setGlobalHotkey: vi.fn(async () => { throw new Error('refused') }),
    }
    renderWithProviders(<ShortcutsPanel />)
    const label = await screen.findByText(i18nT('components.shortcutsModal.show_or_focus_the_kiro_crew_window'))
    const card = label.parentElement!.parentElement as HTMLElement
    fireEvent.click(within(card).getByRole('button', { name: i18nT('pages.settings.shortcutsPanel.clear_shortcut') }))
    expect(await screen.findByTestId('global-hotkey-save-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('global-hotkey-save-error')).toBeInTheDocument()
  })

  it('ShortcutsPanel.tsx:213 a preference the browser refused to store', async () => {
    renderWithProviders(<ShortcutsPanel />)
    const toggle = screen.getByRole('switch', { name: i18nT('pages.settings.shortcutsPanel.enable_shortcuts') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError') })
    fireEvent.click(toggle)
    expect(await screen.findByTestId('shortcut-pref-save-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('shortcut-pref-save-error')).toBeInTheDocument()
  })
})

/* ── A link the OS refused to open ── */

describe('the refused-link notice stays offline', () => {
  it('ExternalOpenFailedNotice.tsx:71 the desktop app said the OS refused a link', async () => {
    let push: (url: string) => void = () => {}
    win.electronAPI = { onExternalOpenFailed: (cb: (url: string) => void) => { push = cb; return () => {} } }
    render(<ExternalOpenFailedNotice />)
    act(() => push('https://example.com/docs'))
    expect(await screen.findByTestId('external-open-failed')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('external-open-failed')).toBeInTheDocument()
  })
})

/* ── The project picker's system folder dialog ── */

describe('the project picker keeps a failed system dialog offline', () => {
  const rect = { top: 100, left: 50, width: 80, height: 24, bottom: 124, right: 130, x: 50, y: 100, toJSON: () => ({}) } as DOMRect
  const BUTTON = /open system folder picker/i
  beforeEach(() => {
    Object.defineProperty(window, 'innerHeight', { value: 768, configurable: true })
    vi.spyOn(api, 'recentProjects').mockResolvedValue({ dirs: ['/home/u/projA'] })
    vi.spyOn(api, 'favoriteProjects').mockResolvedValue({ dirs: [] })
    vi.spyOn(api, 'browseDirs').mockResolvedValue({ path: '/home/u', parent: '/home', dirs: [] })
  })
  const mount = () => renderWithProviders(
    <ProjectPicker open={true} onOpenChange={vi.fn()} anchorRect={rect} onSelect={vi.fn()} />,
  )

  it('ProjectPicker.tsx:1178 the system folder dialog could not open', async () => {
    win.folderPickAPI = { available: vi.fn(async () => true), pick: vi.fn(async () => { throw new Error('dialog failed') }) }
    mount()
    fireEvent.click(await screen.findByRole('button', { name: BUTTON }))
    expect(await screen.findByTestId('pp-native-pick-error')).toHaveTextContent(
      i18nT('components.projectPicker.system_folder_picker_failed'),
    )
    goOffline()
    expect(screen.getByTestId('pp-native-pick-error')).toBeInTheDocument()
  })

  it('ProjectPicker.tsx:1178 hides the gateway form: a chosen folder the gateway refused to list', async () => {
    win.folderPickAPI = { available: vi.fn(async () => true), pick: vi.fn(async () => '/home/u/.ssh') }
    mount()
    const button = await screen.findByRole('button', { name: BUTTON })
    vi.spyOn(api, 'browseDirs').mockImplementation(async () => { throw gatewayFailure(403, 'refused', '/api/browse') })
    fireEvent.click(button)
    expect(await screen.findByTestId('pp-native-pick-error')).toBeInTheDocument()
    goOffline()
    expect(screen.queryByTestId('pp-native-pick-error')).toBeNull()
  })
})

/* ── The Crew switcher's Remote Crews rows ── */

describe('a Remote Crews row keeps a refused pop-up offline', () => {
  const crew: RelayCrewEntry = {
    endpointId: 'ep-9', name: 'Lab', crewType: 'PERSONAL', presence: 'CONNECTED',
    relayConnectionStatus: 'CONNECTED', crewUrl: 'https://ep-9.relay.example',
  }
  beforeEach(() => {
    localStorage.clear()
    setCrewPins([])
    setStableOrder(false)
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew] })
    vi.spyOn(api, 'listInstances').mockResolvedValue({
      active: true, instances: [], warm_set_cap: 5,
      sso: { state: 'ok', seconds_remaining: 72000, expires_at: null, reason: 'valid' },
    })
  })
  async function connectLab() {
    const storeForRow = createTestStore({ instances: { warm: {}, activeId: null, mru: [], unread: {} } })
    renderWithProviders(<TeamCrewsSwitcher variant="inline" />, { store: storeForRow })
    const u = userEvent.setup()
    await u.click(await screen.findByRole('button', { name: /Switch crew/i }))
    await screen.findByTestId('team-crews-group')
    await u.click(screen.getByRole('menuitem', { name: /^(Connect )?Lab$/ }))
  }

  it('TeamCrewsGroup.tsx:183 Connect whose new tab the browser blocked', async () => {
    vi.spyOn(window, 'open').mockReturnValue(null)
    await connectLab()
    expect(await screen.findByTestId('relay-crew-refusal')).toHaveTextContent(relayBlockedText())
    goOffline()
    expect(screen.getByTestId('relay-crew-refusal')).toBeInTheDocument()
  })

  it('TeamCrewsGroup.tsx:183 hides the gateway form: an open the gateway refused', async () => {
    const tab = { opener: {}, close: vi.fn(), location: { replace: vi.fn() } }
    vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    vi.spyOn(api, 'relayViewerBrowserOpen').mockImplementation(async () => {
      throw gatewayFailure(403, 'not local', '/api/relay-viewer/browser-open', JSON.stringify({ error: 'x', code: 'BROWSER_NOT_LOCAL' }))
    })
    await connectLab()
    expect(await screen.findByTestId('relay-crew-refusal')).toBeInTheDocument()
    goOffline()
    expect(screen.queryByTestId('relay-crew-refusal')).toBeNull()
  })
})

const relayBlockedText = () => 'blocked the new tab'

/* ── A widget's Open in new tab ── */

describe('a widget keeps a refused pop-out offline', () => {
  it('WidgetFrame.tsx:436 Open in new tab whose window the browser refused', async () => {
    vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/test/tok' })
    vi.spyOn(api, 'artifact').mockRejectedValue(Object.assign(new ApiError('Not found', 404), { status: 404 }))
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:http://localhost:6776/test-widget')
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    vi.spyOn(window, 'open').mockReturnValue(null)
    renderWithProviders(<WidgetFrame html="<p>hi</p>" title="T" />)
    fireEvent.click(await screen.findByRole('button', { name: i18nT('components.widgetFrame.open_in_new_tab') }))
    const text = i18nT('components.widgetFrame.popout_blocked')
    await waitFor(() => expect(alertWith(text)).not.toBeNull())
    goOffline()
    expect(alertWith(text)).not.toBeNull()
  })
})

/* ── Copy buttons the clipboard refused ── */

describe('copy notices stay offline when the clipboard refuses', () => {
  beforeEach(() => { refuseClipboard() })

  it('CopyableBlockquote.tsx:185 Copy on a quote', async () => {
    render(<MarkdownRenderer content={'Intro\n\n> A quoted line.\n\nAfter'} />)
    fireEvent.click(screen.getAllByTestId('blockquote-copy')[0])
    const text = i18nT('components.blockquote.copy_failed')
    await waitFor(() => expect(alertWith(text)).not.toBeNull())
    goOffline()
    expect(alertWith(text)).not.toBeNull()
  })

  it('themeEditor.tsx:477 Copy prompt in the theme editor', async () => {
    render(<ThemePromptCallout />)
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.themeEditor.ai_prompt_copy') }))
    const text = i18nT('components.themeEditor.ai_prompt_copy_failed')
    await waitFor(() => expect(alertWith(text)).not.toBeNull())
    goOffline()
    expect(alertWith(text)).not.toBeNull()
  })

  it('SecurityPanelTailnet.tsx:283 Copy on the tailnet address', async () => {
    vi.spyOn(api, 'tailnetStatus').mockResolvedValue({ state: 'active', enabled: true, origin: 'https://box.tail1234.ts.net' } as never)
    renderWithProviders(<TailnetOriginCard />)
    fireEvent.click(await screen.findByRole('button', { name: i18nT('pages.settings.securityPanel.tailnet_copy_origin') }))
    const text = i18nT('pages.settings.securityPanel.tailnet_copy_failed')
    await waitFor(() => expect(alertWith(text)).not.toBeNull())
    goOffline()
    expect(alertWith(text)).not.toBeNull()
  })

  it('McpTab.tsx:260 the config path chip on a disabled server', async () => {
    const figma: McpServer = {
      name: 'figma', command: 'figma-cmd', status: 'disabled', source: 'kirocrew', enabled: false, tools: [],
      kirocrewManaged: false, disabledIn: 'shared', disabledInFile: '~/.kiro/settings/mcp.json',
    }
    vi.spyOn(api, 'mcpServers').mockResolvedValue([figma])
    vi.spyOn(api, 'mcpGlobalScopes').mockResolvedValue({ scopes: [] })
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({})
    renderWithProviders(<McpTab />)
    fireEvent.click(await screen.findByTestId('mcp-disabled-in-config-path'))
    expect(await screen.findByTestId('mcp-disabled-in-config-path-copy-failed')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('mcp-disabled-in-config-path-copy-failed')).toBeInTheDocument()
  })

  describe('the selection action popover', () => {
    const realContentWindow = Object.getOwnPropertyDescriptor(HTMLIFrameElement.prototype, 'contentWindow')
    beforeEach(() => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      onTestFinished(() => vi.useRealTimers())
      installFrameWindows()
    })
    afterEach(() => {
      cleanup()
      act(() => closeSelectionLayer())
      act(() => setSelectionActionsAvailable(false))
      setSelectionActionMintForTest()
      if (realContentWindow) Object.defineProperty(HTMLIFrameElement.prototype, 'contentWindow', realContentWindow)
    })

    it('SelectionActionLayer.tsx:271 Copy on an app result', async () => {
      const app = {
        name: 'notes-app', displayName: 'Notes', enabled: true, selectionActionGrant: { approved: ['save'] },
        manifest: { contributes: { selectionActions: [{ id: 'save', title: 'Save to notes', entry: 'dist/sel.mjs', effects: ['copy', 'open'] }] } },
      }
      vi.spyOn(api, 'listApps').mockResolvedValue([app] as never)
      setSelectionActionMintForTest(vi.fn(async () => ({
        frame: '/app-frame/notes-app/selectionActions/save/f/0-1.ab', frameId: 'f'.repeat(16), capability: 'cap', ttl: 3600,
      })))
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      render(createElement(QueryClientProvider, { client: qc }, createElement(SelectionActionLayer)))
      const item = resolveSelectionActions([app as never])[0]
      act(() => openSelectionItem(item, 'chat', 'the selected words', { left: 100, top: 50, bottom: 70 }))
      const dialog = await screen.findByTestId('selection-action-popover')
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      const el = dialog.querySelector('iframe') as HTMLIFrameElement
      act(() => postFrom({ [APP_FRAME_TAG]: 1, type: 'ready' }, el.contentWindow))
      const id = sentTo(el).find(m => m.type === 'selection.invoke')?.invocationId
      act(() => postFrom({ [APP_FRAME_TAG]: 1, type: 'result.offer', invocationId: id, seq: 1, kind: 'copy', value: 'note link' }, el.contentWindow))
      fireEvent.click(await screen.findByText('Copy'))
      const text = i18nT('components.selectionActions.copy_failed')
      await waitFor(() => expect(alertWith(text)).not.toBeNull())
      goOffline()
      expect(alertWith(text)).not.toBeNull()
    })
  })
})

/* ── The Files tab's external-terminal check ── */

describe('the Files tab and a failed terminal detection offline', () => {
  beforeEach(() => {
    vi.spyOn(api, 'branding').mockResolvedValue({ direct_local: true } as never)
    vi.spyOn(api, 'projectTree').mockResolvedValue({ root: '/repo/p', paths: [], repo: true } as never)
    vi.spyOn(api, 'projectGitStatus').mockResolvedValue({ repo: true, files: [] } as never)
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { terminal: { external_app: 'kitty' } } })
  })
  function mount() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <BrandingProvider>
          <FilesHomePanel projectDir="/repo/p" onFileOpen={vi.fn()} onOpenTerminal={vi.fn()} onExternalTerminalFailed={vi.fn()} />
        </BrandingProvider>
      </QueryClientProvider>,
    )
  }
  const NOTICE = 'files-home-external-terminal-check-error'

  it("FilesHomePanel.tsx:278 keeps the desktop app's failed terminal detection offline", async () => {
    win.externalTerminalAPI = { detect: vi.fn(async () => { throw new Error('probe failed') }), open: vi.fn() }
    mount()
    expect(await screen.findByTestId(NOTICE, undefined, { timeout: 5000 })).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId(NOTICE)).toBeInTheDocument()
  })

  it('FilesHomePanel.tsx:278 hides the gateway form: the terminal setting read failed', async () => {
    win.externalTerminalAPI = { detect: vi.fn(async () => ({ apps: [{ id: 'kitty', label: 'kitty' }], capable: true })), open: vi.fn() }
    vi.spyOn(api, 'kirocrewConfig').mockImplementation(async () => { throw gatewayFailure(500, 'HTTP 500', '/api/config') })
    mount()
    expect(await screen.findByTestId(NOTICE, undefined, { timeout: 5000 })).toBeInTheDocument()
    goOffline()
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })
})
