/**
 * Notices kept on screen while the gateway is offline (#48925), group 2.
 *
 * While the gateway is unreachable and the offline band is drawn, an
 * `ErrorNotice` hides only when its failure came from a gateway call
 * (`isGatewayFailure`). A failure the browser or the desktop shell produced (a
 * refused clipboard write, a refused storage write, a check made on this page,
 * the shell's hotkey answer) records nothing, so its notice stays: the band
 * does not speak for that failure.
 *
 * Each row renders the real component, drives the person's action to its local
 * failure, checks the notice shows, then takes the gateway offline with the
 * band on the page and checks the notice is still there.
 *
 * One file mounts many components, so the module doubles are the union of the
 * ones their own specs use: the clipboard helpers answer per test, xterm is the
 * stand-in `CliPanelCoverage.test.tsx` uses, and every gateway read is a spy on
 * the real `api` object, set in the test that needs it.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createConnectedTestStore, renderWithProviders } from './helpers'
import { i18nT } from '../i18n/t'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  registerOfflineBand,
  setGatewayConnected,
} from '../utils/errorReport'

/* ── module doubles ───────────────────────────────────────────────────────── */

// SettingsSelect wraps Radix Select; the repo's double keeps the Settings
// panels free of Radix's deferred open/close work (their own specs use it).
vi.mock('@radix-ui/react-select', async () => await import('./__mocks__/@radix-ui/react-select'))

vi.mock('../utils/clipboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/clipboard')>()),
  copyToClipboard: vi.fn(),
  copyCode: vi.fn(),
  copyRichToClipboard: vi.fn(),
}))

// AssistantMessage's, UpdateFoundModal's and the About panel's specs stub the
// renderer: what it draws is not under test here.
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
  Lightbox: () => null,
}))
vi.mock('../hooks/useSmoothStream', () => ({ useSmoothStream: (content: string) => content }))

// NotificationsPanel's spec: a push section with no service worker to read.
vi.mock('../hooks/usePushSubscription', () => ({
  usePushSubscription: () => ({
    supported: true, needsInstall: false, subscribed: false, busy: false, error: null,
    subscribe: () => Promise.resolve(), unsubscribe: () => Promise.resolve(),
  }),
}))

const xt = vi.hoisted(() => {
  class FakeTerminal {
    static instances: FakeTerminal[] = []
    options: Record<string, unknown>
    element: HTMLElement | undefined = undefined
    textarea: HTMLTextAreaElement | undefined = undefined
    selection = ''
    rows: { text: string }[] = []
    parser = { registerOscHandler: () => ({ dispose() {} }) }
    modes = { mouseTrackingMode: 'none' }
    constructor(options: Record<string, unknown>) {
      this.options = options
      FakeTerminal.instances.push(this)
    }
    loadAddon() {}
    open(container: HTMLElement) {
      const el = document.createElement('div')
      el.className = 'xterm'
      Object.defineProperty(el, 'offsetParent', { get: () => ({}), configurable: true })
      const ta = document.createElement('textarea')
      el.appendChild(ta)
      container.appendChild(el)
      this.element = el
      this.textarea = ta
    }
    paste() {}
    focus() { this.textarea?.focus() }
    dispose() {}
    hasSelection() { return this.selection.length > 0 }
    getSelection() { return this.selection }
    clearSelection() { this.selection = '' }
    onSelectionChange() { return { dispose() {} } }
    onData() { return { dispose() {} } }
    onKey() { return { dispose() {} } }
    onScroll() { return { dispose() {} } }
    get buffer() {
      const rows = this.rows
      return {
        active: {
          length: rows.length,
          getLine: (i: number) => rows[i] && { isWrapped: false, translateToString: () => rows[i].text },
        },
      }
    }
  }
  class FakeAddon {
    fit() {}
    findNext() {}
    findPrevious() {}
    clearDecorations() {}
    onDidChangeResults() { return { dispose() {} } }
  }
  return { FakeTerminal, FakeAddon }
})
vi.mock('@xterm/xterm', () => ({ Terminal: xt.FakeTerminal }))
vi.mock('@xterm/addon-fit', () => ({ FitAddon: xt.FakeAddon }))
vi.mock('@xterm/addon-web-links', () => ({ WebLinksAddon: xt.FakeAddon }))
vi.mock('@xterm/addon-search', () => ({ SearchAddon: xt.FakeAddon }))
vi.mock('../components/TerminalCompletion', () => ({ default: () => null }))
vi.mock('../components/TerminalKeyBar', () => ({ default: () => null }))

// The terminal's socket is the registry's subject; here it opens nothing.
// Everything else in the module stays real for the other components.
const registry = vi.hoisted(() => ({ inputCapped: false }))
vi.mock('../utils/terminalRegistry', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../utils/terminalRegistry')>()),
  ensureTerminalConnection: () => {},
  disposeTerminalConnection: () => {},
  useTerminalInputCapped: () => registry.inputCapped,
}))

import { copyCode, copyRichToClipboard, copyToClipboard } from '../utils/clipboard'
import { api } from '../api/client'
import CliPanel, { disposeTerminalSession } from '../components/CliPanel'
import { copyTerminalOutput } from '../components/terminalSessions'
import KasLoginGate, { KasLoginEmbedded } from '../components/KasLoginGate'
import ShortcutsModal, { GlobalHotkeyNotice } from '../components/ShortcutsModal'
import { SHORTCUTS_ENABLED_KEY } from '../hooks/useKeyboardShortcuts'
import { PrerequisiteTip } from '../pages/connections/ConnectionsPageCard'
import type { ConnectionAppManifest } from '../api/client/connections'
import { SlackPanel, TagListEditor } from '../pages/settings/SlackPanel'
import { KiroCliSignInButton } from '../components/KiroCliSignInInTerminal'
import SecretNameCopy from '../components/SecretNameCopy'
import UpdateFoundModal from '../components/UpdateFoundModal'
import { CopyCommand } from '../components/agentHarness/CopyCommand'
import { useTitleCuedCopy } from '../components/markdown/copyFeedback'
import AssistantMessage from '../pages/chat/AssistantMessage'
import { OAuthAppPanel } from '../pages/connections/OAuthAppPanel'
import { AboutPanel } from '../pages/settings/AboutPanel'
import { NotificationsPanel } from '../pages/settings/NotificationsPanel'
import SttSettings from '../pages/settings/SttSettings'

/* ── harness ──────────────────────────────────────────────────────────────── */

let unmountBand: () => void

beforeEach(() => {
  __resetErrorJournalForTests()
  __resetGatewayConnectedForTests()
  unmountBand = registerOfflineBand()
  // Every clipboard write in this file is refused: that is the local failure.
  vi.mocked(copyToClipboard).mockReset().mockResolvedValue(false)
  vi.mocked(copyCode).mockReset().mockResolvedValue(false)
  vi.mocked(copyRichToClipboard).mockReset().mockResolvedValue(false)
  registry.inputCapped = false
})

afterEach(() => {
  cleanup()
  unmountBand()
  __resetGatewayConnectedForTests()
  __resetErrorJournalForTests()
  vi.unstubAllGlobals()
})

/** The gateway goes away with the band on the page; the notice must stay. */
function goOffline() {
  act(() => { setGatewayConnected(false) })
}

/** Refuse one storage key's writes, as a full or denied storage does. */
function refuseStorageWrite(key: string) {
  const realSet = Storage.prototype.setItem
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, k: string, v: string) {
    if (k === key) throw new DOMException('full', 'QuotaExceededError')
    return realSet.call(this, k, v)
  })
}

/* ── CliPanel ─────────────────────────────────────────────────────────────── */

describe('CliPanel', () => {
  const live: string[] = []
  let seq = 0
  beforeEach(() => {
    // CliPanel reads the selection one frame after the mouseup.
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { cb(0); return 0 })
    vi.stubGlobal('cancelAnimationFrame', () => {})
    xt.FakeTerminal.instances = []
  })
  afterEach(() => {
    cleanup()
    for (const id of live.splice(0)) disposeTerminalSession(id)
  })
  function mount() {
    seq += 1
    const sessionId = `kept-pty-${seq}`
    live.push(sessionId)
    const view = renderWithProviders(<CliPanel sessionId={sessionId} />)
    const term = xt.FakeTerminal.instances[xt.FakeTerminal.instances.length - 1]
    return { ...view, sessionId, term }
  }

  it('CliPanel.tsx:742 keeps the Copy all output failure while offline', async () => {
    const { sessionId } = mount()
    await act(async () => { copyTerminalOutput(sessionId) })
    expect(screen.getByTestId('cli-panel-osc52-copy-error')).toHaveTextContent(i18nT('components.cliPanel.copy_failed'))
    goOffline()
    expect(screen.getByTestId('cli-panel-osc52-copy-error')).toBeInTheDocument()
  })

  it('CliPanel.tsx:754 keeps the dropped early input notice while offline', () => {
    registry.inputCapped = true
    mount()
    expect(screen.getByTestId('cli-panel-early-input-capped')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('cli-panel-early-input-capped')).toBeInTheDocument()
  })

  it('CliPanel.tsx:940 keeps the selection Copy failure while offline', async () => {
    const { term, container } = mount()
    term.selection = 'ls -la output'
    const wrap = container.firstElementChild!.firstElementChild as HTMLElement
    act(() => { fireEvent.mouseUp(wrap, { clientX: 20, clientY: 20 }) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: i18nT('components.cliPanel.copy') })) })
    expect(screen.getByTestId('cli-panel-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('cli-panel-copy-error')).toBeInTheDocument()
  })
})

/* ── KasLoginGate ─────────────────────────────────────────────────────────── */

describe('KasLoginGate device code', () => {
  beforeEach(() => {
    vi.spyOn(api, 'kasLoginStatus').mockResolvedValue({
      authenticated: false, provider: null, identity: null, transport: 'device', expires_at: null,
    } as never)
    vi.spyOn(api, 'kasLoginBeginDevice').mockResolvedValue({
      login_id: 'login-1',
      user_code: 'ABCD-1234',
      verification_uri_complete: 'https://example.com/verify?code=ABCD-1234',
      expires_at: '2026-01-01T00:00:00Z',
    } as never)
    vi.spyOn(api, 'kasLoginPoll').mockResolvedValue({ status: 'pending' } as never)
    vi.spyOn(api, 'kasLoginCancel').mockResolvedValue({} as never)
  })

  it('KasLoginGate.tsx:312 keeps the card\'s Copy link failure while offline', async () => {
    renderWithProviders(<KasLoginEmbedded renderAuthenticated={() => null} />)
    fireEvent.click(await screen.findByText('Continue with GitHub'))
    fireEvent.click(await screen.findByTestId('kas-login-copy-link-text'))
    expect(await screen.findByTestId('kas-login-copy-link-failed')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('kas-login-copy-link-failed')).toBeInTheDocument()
  })

  it('KasLoginGate.tsx:1000 keeps the full screen\'s Copy code failure while offline', async () => {
    renderWithProviders(<KasLoginGate />)
    fireEvent.click(await screen.findByText('Continue with GitHub'))
    fireEvent.click(await screen.findByRole('button', { name: 'Copy code' }))
    expect(await screen.findByTestId('kas-login-copy-error')).toHaveTextContent(i18nT('components.kasLogin.copy_code_failed'))
    goOffline()
    expect(screen.getByTestId('kas-login-copy-error')).toBeInTheDocument()
  })
})

/* ── ShortcutsModal ───────────────────────────────────────────────────────── */

describe('ShortcutsModal', () => {
  it('ShortcutsModal.tsx:413 keeps the shell\'s hotkey fallback notice while offline', () => {
    // The desktop shell answered on load: the chosen chord could not be bound.
    // No gateway call carried that answer, so the band does not speak for it.
    renderWithProviders(<GlobalHotkeyNotice hotkey={{ accelerator: '', requested: 'Alt+Space', default: 'Alt+Space' }} />)
    expect(screen.getByTestId('global-hotkey-notice')).toHaveTextContent(i18nT('components.shortcutsModal.global_hotkey_unavailable'))
    goOffline()
    expect(screen.getByTestId('global-hotkey-notice')).toHaveTextContent(i18nT('components.shortcutsModal.global_hotkey_unavailable'))
  })

  it('ShortcutsModal.tsx:652 keeps the refused shortcut setting notice while offline', () => {
    renderWithProviders(<ShortcutsModal onClose={() => {}} />)
    refuseStorageWrite(SHORTCUTS_ENABLED_KEY)
    fireEvent.click(screen.getByRole('switch', { name: i18nT('components.shortcutsModal.enable_shortcuts') }))
    expect(screen.getByTestId('shortcut-pref-save-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('shortcut-pref-save-error')).toBeInTheDocument()
  })
})

/* ── Connections page card ────────────────────────────────────────────────── */

describe('ConnectionsPageCard prerequisite bubble', () => {
  const MANIFEST = { create_url: 'https://example.invalid/apps/new', manifest: 'display_information:\n' } as ConnectionAppManifest

  it('ConnectionsPageCard.tsx:446 keeps the Copy app manifest failure while offline', async () => {
    renderWithProviders(<PrerequisiteTip label="Before you connect" heading="Before you connect" text="Create the app first." app={{ provider: 'Slack', manifest: MANIFEST }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Before you connect' }))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: i18nT('pages.connectionsPage.copy_app_manifest') })) })
    const message = i18nT('pages.connectionsPage.app_manifest_copy_failed')
    expect(await screen.findByText(message)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(message)).toBeInTheDocument()
  })

  it('ConnectionsPageCard.tsx:494 keeps the Copy redirect address failure while offline', async () => {
    const value = 'http://localhost:48106/callback'
    renderWithProviders(<PrerequisiteTip label="Before you connect" heading="Before you connect" text="Register this address." redirect={{ caption: 'Redirect', values: [value] }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Before you connect' }))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: i18nT('pages.connectionsPage.copy_redirect_address', { address: value }) })) })
    const message = i18nT('pages.connectionsPage.redirect_address_copy_failed')
    expect(await screen.findByText(message)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(message)).toBeInTheDocument()
  })
})

/* ── Slack settings ───────────────────────────────────────────────────────── */

describe('SlackPanel', () => {
  it('SlackPanel.tsx:363 keeps the not-a-valid-ID notice while offline', () => {
    renderWithProviders(<TagListEditor label="Channel IDs" values={[]} placeholder="C0123" onChange={() => {}} validate={() => false} />)
    fireEvent.change(screen.getByRole('textbox', { name: 'Channel IDs' }), { target: { value: 'nope' } })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.slackPanel.add') }))
    const message = i18nT('pages.settings.slackPanel.not_a_valid_id', { name: 'nope' })
    expect(screen.getByText(message)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(message)).toBeInTheDocument()
  })

  it('SlackPanel.tsx:848 keeps the Copy manifest failure while offline', async () => {
    // The restart badge reads the schema; answer it so it draws no notice of its own.
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ entries: [] }) })))
    vi.spyOn(api, 'getSlackConfig').mockResolvedValue({
      connected: true, connect_error: '', configured: true, read_only: false,
      bot_token_set: true, app_token_set: false, bot_token_preview: '', app_token_preview: '',
      owner_id: 'U000OWNER', command: 'kirocrew', allowed_enterprise_ids: [],
      reactions_enabled: false, show_thinking: false,
    } as never)
    vi.spyOn(api, 'getSlackManifest').mockResolvedValue({
      alias: 'tester', manifest: 'display_information:\n', create_url: 'https://example.invalid/apps/new',
    } as never)
    // The panel draws two sections from their own chunks. Loaded first, they
    // resolve while the copy button is awaited, not after the test has ended.
    await import('../pages/settings/SlackOwnerClaim')
    await import('../pages/settings/SlackSharedAccess')
    renderWithProviders(<SlackPanel />)
    const copy = await screen.findByRole('button', { name: 'Copy manifest YAML' })
    await waitFor(() => expect(copy).toBeEnabled())
    await act(async () => { fireEvent.click(copy) })
    const message = i18nT('pages.settings.slackPanel.copy_manifest_failed')
    expect(await screen.findByText(message)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(message)).toBeInTheDocument()
  })
})

/* ── Small copy controls ──────────────────────────────────────────────────── */

describe('copy controls', () => {
  it('KiroCliSignInInTerminal.tsx:133 keeps the Copy sign-in command failure while offline', async () => {
    renderWithProviders(<KiroCliSignInButton signIn={{ run: () => {}, command: 'kiro-cli login', canRun: false }} />)
    await act(async () => { fireEvent.click(screen.getByTestId('kiro-cli-sign-in-copy')) })
    const message = i18nT('components.runYourselfCard.copy_failed')
    expect(screen.getByText(message)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(message)).toBeInTheDocument()
  })

  it('SecretNameCopy.tsx:81 keeps the Copy secret name failure while offline', async () => {
    renderWithProviders(<SecretNameCopy name="SLACK_BOT_TOKEN" />)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: i18nT('components.secretNameCopy.copy') })) })
    expect(screen.getByTestId('secret-name-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('secret-name-copy-error')).toBeInTheDocument()
  })

  it('agentHarness/CopyCommand.tsx:88 keeps the Copy command failure while offline', async () => {
    render(<CopyCommand><code>kiro-cli login</code></CopyCommand>)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: i18nT('components.kiroPrerequisiteGate.copy_command') })) })
    expect(screen.getByTestId('kiro-gate-copy-failed')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('kiro-gate-copy-failed')).toBeInTheDocument()
  })

  it('markdown/copyFeedback.tsx:179 keeps a chip\'s refused copy while offline', async () => {
    function PathChip() {
      const { press, failureBubble } = useTitleCuedCopy('src/app.ts', 'Couldn’t copy the path app.ts')
      return <><button type="button" onClick={e => press(e.currentTarget)}>src/app.ts</button>{failureBubble}</>
    }
    render(<PathChip />)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'src/app.ts' })) })
    expect(await screen.findByTestId('md-chip-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('md-chip-copy-error')).toBeInTheDocument()
  })

  it('AssistantMessage.tsx:1021 keeps the reply Copy failure while offline', async () => {
    render(<AssistantMessage content="A reply." isStreaming={false} slotRunning={false} onQuoteMessage={() => {}} />)
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Copy' })) })
    const message = i18nT('pages.settings.remoteCrewPanel.copy_failed')
    expect(screen.getByText(message)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(message)).toBeInTheDocument()
  })

  it('OAuthAppPanel.tsx:88 keeps the Copy redirect URI failure while offline', async () => {
    vi.spyOn(api, 'connectionsOAuthClients').mockResolvedValue({
      clients: [{
        slug: 'slack', confidential: true, redirect_uri: 'http://localhost:48106/callback',
        registration_guide: 'oauth-app-registration/slack.md', client_id: null,
        client_id_source: null, client_secret_set: false, client_secret_source: null, configured: false,
      }],
    } as never)
    renderWithProviders(<OAuthAppPanel slugs={['slack']} settingSlug="slack" />)
    const copy = await screen.findByRole('button', { name: i18nT('pages.settings.connectionsPanel.copy_redirect_uri') })
    await act(async () => { fireEvent.click(copy) })
    const message = i18nT('pages.settings.connectionsPanel.copy_failed')
    expect(screen.getByText(message)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(message)).toBeInTheDocument()
  })
})

/* ── Update prompts ───────────────────────────────────────────────────────── */

const UPDATE_COMMAND = "curl -fsSL --proto '=https' https://download.crew.kiro.dev/cli.sh | sh -s -- --channel stable"
const UPDATE_STATUS = {
  uptime: '1m', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0,
  platform: 'linux', version: '0.2.0', update_available: true, update_latest_version: '0.3.0',
  update_can_apply: false, update_check_status: 'succeeded', update_command: UPDATE_COMMAND,
}

const MODAL_READY = { timeout: 5000 }

describe('update prompts', () => {
  it('UpdateFoundModal.tsx:713 keeps the Copy command failure while offline', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: {} } as never)
    vi.spyOn(api, 'checkUpdate').mockResolvedValue({ changes: '', check_status: 'succeeded' } as never)
    const store = createConnectedTestStore({ dashboard: { status: UPDATE_STATUS } as never })
    renderWithProviders(<UpdateFoundModal />, { store, route: '/chat' })
    // The modal opens only after its nudge record and reminder reads resolve;
    // the same named ceiling UpdateFoundModal.copyCommand.test.tsx gives it.
    const copy = await screen.findByText('Copy command', undefined, MODAL_READY)
    await act(async () => { fireEvent.click(copy) })
    expect(await screen.findByTestId('update-found-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('update-found-copy-error')).toBeInTheDocument()
  })

  it('AboutPanelGatewayUpdate.tsx:599 keeps the installer command Copy failure while offline', async () => {
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
    vi.stubGlobal('fetch', vi.fn(async (input: unknown) => {
      const url = String(input)
      const body = url.includes('/api/config/kirocrew') ? { auto_update: true }
        : url.includes('/api/update/auto') ? { overlay_override: false }
          : url.includes('/api/changelog') ? { content: '' } : {}
      return {
        ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
        headers: new Headers({ 'content-type': 'application/json' }),
      }
    }))
    const store = createConnectedTestStore({ dashboard: { status: UPDATE_STATUS } as never })
    renderWithProviders(<AboutPanel />, { store })
    const copy = await screen.findByRole('button', { name: /copy command/i })
    await act(async () => { fireEvent.click(copy) })
    expect(await screen.findByTestId('manual-update-copy-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('manual-update-copy-error')).toBeInTheDocument()
  })
})

/* ── Settings stored in this browser ──────────────────────────────────────── */

describe('settings kept in this browser', () => {
  it('NotificationsPanel.tsx:910 keeps the refused sound setting notice while offline', () => {
    vi.stubGlobal('AudioContext', vi.fn(() => ({
      state: 'running', currentTime: 0, destination: {}, resume: () => Promise.resolve(),
    })))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter initialEntries={['/settings?tab=notifications&sub=sound']}>
        <QueryClientProvider client={qc}><NotificationsPanel /></QueryClientProvider>
      </MemoryRouter>,
    )
    refuseStorageWrite('mc-notification-sound')
    fireEvent.click(screen.getByRole('switch', { name: /Play sound on new notifications/i }))
    const message = i18nT('pages.settings.notificationsPanel.sound_save_failed')
    expect(screen.getByText(message)).toBeInTheDocument()
    goOffline()
    expect(screen.getByText(message)).toBeInTheDocument()
  })

  it('SttSettings.tsx:741 keeps the refused push-to-talk setting notice while offline', async () => {
    vi.spyOn(api, 'sttConfig').mockResolvedValue({
      enabled: true, provider: 'whisper', streaming: false, providers: ['whisper'],
      streaming_providers: [], models: { turbo: '1.5 GB' }, installed: ['turbo'], model: 'turbo',
    } as never)
    vi.spyOn(api, 'saveSttConfig').mockResolvedValue({ ok: true } as never)
    renderWithProviders(<SttSettings />)
    fireEvent.click(await screen.findByRole('button', { name: /fine-tuning/i }))
    fireEvent.click(await screen.findByRole('button', { name: /start dictation with a key/i }))
    const toggle = await screen.findByRole('switch', { name: /use a key to start dictation/i })
    refuseStorageWrite('mc-ptt-config')
    fireEvent.click(toggle)
    expect(await screen.findByTestId('ptt-save-error')).toBeInTheDocument()
    goOffline()
    expect(screen.getByTestId('ptt-save-error')).toBeInTheDocument()
  })
})
