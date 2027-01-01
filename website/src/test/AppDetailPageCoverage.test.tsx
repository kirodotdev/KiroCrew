/**
 * AppDetailPage — the branches the three focused suites leave cold.
 *
 * `AppDetailPage.test.tsx` pins built-in icon/hero resolution,
 * `AppDetailPageAutoAction.test.tsx` pins the deep-link trigger and
 * `AppDetailPageDeniedDeeplink.test.tsx` pins how a trust denial is surfaced.
 * None of them reach the screenshot lightbox, the install-log panel, the
 * client-install card, the uninstall confirmation, the per-lifecycle action sets
 * or the info grid — which is most of what a user actually sees on this page.
 *
 * Harness matches the sibling suites exactly: MemoryRouter over the real route
 * plus a QueryClientProvider, because `useTrustGate` invalidates the
 * ['trusted-apps'] / ['apps'] queries after a grant and needs a client in scope.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { consumeChatHandoff, installSoftNavigate, recordError, __resetErrorJournalForTests, __resetNavSeamForTests } from '../utils/errorReport'

// The resolved colour mode drives screenshot-set and hero selection, so it has
// to be switchable per test. `vi.hoisted` keeps the box defined before the mock
// factory runs during module import.
const theme = vi.hoisted(() => ({ mode: 'light' as 'light' | 'dark' }))

const getApp = vi.fn()
const listRegistry = vi.fn()
const system = vi.fn()
const installFromRegistryStream = vi.fn()
const enableApp = vi.fn()
const disableApp = vi.fn()
const updateApp = vi.fn()
const uninstallApp = vi.fn()
const trustApp = vi.fn()
const untrustApp = vi.fn()
const getAppBotGrants = vi.fn()
const members = vi.fn()

vi.mock('../api/client', () => ({
  api: {
    getApp: (...a: unknown[]) => getApp(...a),
    listApps: async () => [],
    listRegistry: (...a: unknown[]) => listRegistry(...a),
    system: (...a: unknown[]) => system(...a),
    installFromRegistryStream: (...a: unknown[]) => installFromRegistryStream(...a),
    enableApp: (...a: unknown[]) => enableApp(...a),
    disableApp: (...a: unknown[]) => disableApp(...a),
    updateApp: (...a: unknown[]) => updateApp(...a),
    uninstallApp: (...a: unknown[]) => uninstallApp(...a),
    trustApp: (...a: unknown[]) => trustApp(...a),
    untrustApp: (...a: unknown[]) => untrustApp(...a),
    getAppBotGrants: (...a: unknown[]) => getAppBotGrants(...a),
    members: (...a: unknown[]) => members(...a),
    // The browsing sites card reads its own list; an empty one draws nothing.
    getAppBrowserSites: () => Promise.resolve({ sites: [], active: [] }),
    // A staged bots:chat line waits for the Bot memory it describes; read only here.
    getAppBotMemory: () => Promise.resolve({ memory: 'read' }),
    // The Updates card reads app_updates; a config with none follows the default.
    kirocrewConfig: () => Promise.resolve({}),
    patchConfig: vi.fn(),
  },
}))

vi.mock('../hooks/useTheme', () => ({ useTheme: () => ({ theme: theme.mode }) }))
vi.mock('../components/AppIcon', () => ({ default: () => <div data-testid="app-icon" /> }))

import AppDetailPage from '../pages/AppDetailPage'
import { i18next } from '../i18n/all'
import { i18nT } from '../i18n/t'
import { stubAppConfirm } from './appConfirmStub'

/** Not one of the first-party names in APP_MANIFEST_KEY, so display name,
 *  description and highlights fall through to the fixture instead of a catalog. */
const NAME = 'ledger-lens'
const DENIED = 'blocked by execution policy: third-party app execution is disabled'
const TRUST_MODAL = /to run its own code\?/i
const REPO_ALIAS = 'https://example.test/display/ledger-lens'
const TRUST_REPOSITORY = 'https://clone.example.test/Owner/ledger-lens'

type Dict = Record<string, unknown>

/** The /api/apps/{name} shape: an installed, enabled, gateway-managed app. */
function installedApp(overrides: Dict = {}): Dict {
  return {
    name: NAME,
    displayName: 'Ledger Lens',
    version: '1.0.0',
    enabled: true,
    origin: 'registry',
    resources: 'gateway',
    lifecycle: 'gateway',
    installedAt: '2026-07-01T00:00:00Z',
    trustRepository: TRUST_REPOSITORY,
    manifest: {
      displayName: 'Ledger Lens',
      description: 'Reads your books and explains them.',
      author: 'zezhexu',
    },
    ...overrides,
  }
}

/** A /api/apps/registry row for the same name. */
function registryRow(overrides: Dict = {}): Dict {
  return {
    name: NAME,
    displayName: 'Ledger Lens',
    description: 'Reads your books and explains them.',
    version: '1.0.0',
    author: 'zezhexu',
    repo: REPO_ALIAS,
    trustRepository: TRUST_REPOSITORY,
    installed: false,
    ...overrides,
  }
}

function renderDetail() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[{ pathname: `/apps/detail/${NAME}` }]}>
        <Routes>
          <Route path="/apps/detail/:name" element={<AppDetailPage />} />
          <Route path="/apps" element={<div>apps list</div>} />
          <Route path="/chat" element={<div>chat page</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

/** Wait until the loaded page (not the spinner) is on screen. */
async function loaded() {
  await screen.findByTestId('app-icon')
}

/** Collect `mc:apps-changed` dispatches for the duration of one test. */
/** The next enable fails as the transport fails it: journaled with its code, then thrown. */
function rejectEnableWithConsentRequired(message: string): void {
  const code = 'session_approval_consent_required'
  enableApp.mockImplementationOnce(async () => {
    recordError({ source: 'api', message, status: 400, code, endpoint: `/api/apps/${NAME}/enable` })
    throw Object.assign(new Error(message), { code })
  })
}

function watchAppsChanged(): { count: () => number; stop: () => void } {
  let n = 0
  const onChange = () => { n += 1 }
  window.addEventListener('mc:apps-changed', onChange)
  return { count: () => n, stop: () => window.removeEventListener('mc:apps-changed', onChange) }
}

describe('AppDetailPage — uncovered surfaces', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    theme.mode = 'light'
    system.mockResolvedValue({ hostname: '' })
    listRegistry.mockResolvedValue({ apps: [], serverPlatform: { os: 'linux', arch: 'arm64' } })
    getApp.mockResolvedValue(null)
    installFromRegistryStream.mockResolvedValue({ ok: true })
    enableApp.mockResolvedValue({ ok: true })
    disableApp.mockResolvedValue({ ok: true })
    updateApp.mockResolvedValue({ ok: true })
    uninstallApp.mockResolvedValue({ ok: true })
    trustApp.mockResolvedValue({ ok: true })
    untrustApp.mockResolvedValue({ ok: true })
  })

  afterEach(() => {
    __resetErrorJournalForTests()
    __resetNavSeamForTests()
    sessionStorage.clear()
  })

  // --- Not found / load failure --------------------------------------------

  it('renders the not-found page when neither the app nor the registry knows the name', async () => {
    renderDetail()

    expect(await screen.findByText('App Not Found')).toBeInTheDocument()
    // A genuine miss reads as absence, with no error notice: nothing failed.
    expect(screen.getByText(`"${NAME}" doesn't exist`)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /back to apps/i }))
    expect(await screen.findByText('apps list')).toBeInTheDocument()
  })

  it('surfaces a malformed registry payload instead of crashing the page', async () => {
    // Resolves (so the inline .catch does not fire) but has no `apps` — the
    // outer try/catch is the only thing between this and a blank route.
    listRegistry.mockResolvedValue(null)
    renderDetail()

    // A load FAILURE is not "not found": the header says so, and the reason
    // goes through the shared ErrorNotice (with the agent hand-off) plus Retry.
    expect(await screen.findByText('Failed to load app')).toBeInTheDocument()
    expect(screen.queryByText('App Not Found')).not.toBeInTheDocument()
    const notice = screen.getByRole('alert')
    expect(notice.textContent).toMatch(/Cannot read properties of null/)
    expect(within(notice).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('renders the app even when the registry and system endpoints fail, and says so', async () => {
    // Both are enrichment, so a failure must degrade to the installed record
    // rather than taking the page down with it — but it is still a failed
    // request, so the reader is told through the shared notice instead of the
    // catalog silently reading as empty.
    getApp.mockResolvedValue(installedApp())
    listRegistry.mockRejectedValue(new Error('registry offline'))
    system.mockRejectedValue(new Error('no system info'))
    renderDetail()
    await loaded()

    expect(screen.getByText('Reads your books and explains them.')).toBeInTheDocument()
    const notice = screen.getByRole('alert')
    expect(notice.textContent).toContain('registry offline')
    expect(within(notice).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
  })

  // --- Screenshot gallery + lightbox ---------------------------------------

  const WITH_SHOTS = {
    displayName: 'Ledger Lens',
    description: 'Reads your books and explains them.',
    author: 'zezhexu',
    screenshots: ['/app-assets/shots/light-one.png', '/app-assets/shots/light-two.png', '/app-assets/shots/light-three.png'],
    screenshotsDark: ['/app-assets/shots/dark-one.png', '/app-assets/shots/dark-two.png'],
  }

  it('steps through the lightbox with the next and previous controls', async () => {
    getApp.mockResolvedValue(installedApp({ manifest: WITH_SHOTS }))
    renderDetail()
    await loaded()

    expect(screen.getByText('Screenshots')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Open screenshot 1' }))

    const box = screen.getByRole('dialog')
    expect(within(box).getByText('1 / 3')).toBeInTheDocument()
    // On the first frame there is nothing before it.
    expect(within(box).queryByRole('button', { name: 'Previous' })).not.toBeInTheDocument()

    fireEvent.click(within(box).getByRole('button', { name: 'Next' }))
    expect(within(box).getByText('2 / 3')).toBeInTheDocument()
    fireEvent.click(within(box).getByRole('button', { name: 'Next' }))
    expect(within(box).getByText('3 / 3')).toBeInTheDocument()
    expect(within(box).queryByRole('button', { name: 'Next' })).not.toBeInTheDocument()

    fireEvent.click(within(box).getByRole('button', { name: 'Previous' }))
    expect(within(box).getByText('2 / 3')).toBeInTheDocument()

    fireEvent.click(within(box).getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('drives the lightbox from the keyboard and closes on Escape', async () => {
    getApp.mockResolvedValue(installedApp({ manifest: WITH_SHOTS }))
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: 'Open screenshot 2' }))
    const box = screen.getByRole('dialog')
    expect(within(box).getByText('2 / 3')).toBeInTheDocument()

    fireEvent.keyDown(box, { key: 'ArrowRight' })
    expect(within(box).getByText('3 / 3')).toBeInTheDocument()
    // Already on the last frame: ArrowRight must not run past the end.
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'ArrowRight' })
    expect(within(screen.getByRole('dialog')).getByText('3 / 3')).toBeInTheDocument()

    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'ArrowLeft' })
    expect(within(screen.getByRole('dialog')).getByText('2 / 3')).toBeInTheDocument()

    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('dismisses the lightbox on the backdrop but not on the image itself', async () => {
    getApp.mockResolvedValue(installedApp({ manifest: WITH_SHOTS }))
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: 'Open screenshot 1' }))
    const box = screen.getByRole('dialog')

    // The wrapper around the full-size image stops the backdrop-dismiss, so a
    // click on the picture the user came to look at does not close it.
    fireEvent.click(box.firstElementChild as HTMLElement)
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('dialog'))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('hides a screenshot thumbnail whose image fails to load', async () => {
    getApp.mockResolvedValue(installedApp({ manifest: WITH_SHOTS }))
    renderDetail()
    await loaded()

    const thumb = screen.getByAltText('Screenshot 1') as HTMLImageElement
    fireEvent.error(thumb)
    // #6864/#6886 review: a terminal thumbnail unmounts its button entirely —
    // the old display:none shape left an invisible, tabbable "Open screenshot"
    // button that opened a broken lightbox for keyboard users.
    expect(screen.queryByAltText('Screenshot 1')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Open screenshot 1')).not.toBeInTheDocument()
  })

  it('prefers the dark screenshot set when the resolved mode is dark', async () => {
    theme.mode = 'dark'
    getApp.mockResolvedValue(installedApp({ manifest: WITH_SHOTS }))
    renderDetail()
    await loaded()

    expect((screen.getByAltText('Screenshot 1') as HTMLImageElement).getAttribute('src'))
      .toBe('/app-assets/shots/dark-one.png')
    // The dark set is shorter, so the third light shot must not leak through.
    expect(screen.queryByAltText('Screenshot 3')).not.toBeInTheDocument()
  })

  it('renders no screenshots section when the app ships none', async () => {
    getApp.mockResolvedValue(installedApp())
    renderDetail()
    await loaded()

    expect(screen.queryByText('Screenshots')).not.toBeInTheDocument()
  })

  it('hides a hero banner whose image fails to load', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: {
        displayName: 'Ledger Lens',
        description: 'Reads your books and explains them.',
        // The detail-ratio banner wins over the Browse hero and sizes its own
        // container, so both resolution arms are exercised here.
        heroImageDetail: '/app-assets/hero/detail-light.png',
        heroImage: '/app-assets/hero/browse-light.png',
      },
    }))
    renderDetail()
    await loaded()

    const hero = document.querySelector('img[src="/app-assets/hero/detail-light.png"]') as HTMLImageElement
    expect(hero).not.toBeNull()
    expect(hero.parentElement?.className).toContain('aspect-[25/6]')
    expect(document.querySelector('img[src="/app-assets/hero/browse-light.png"]')).toBeNull()

    fireEvent.error(hero)
    // #6864: the terminal state is now an UNMOUNTED banner. The fallback
    // candidate here is the identical URL (no registry row, so the local art
    // already won the precedence), nothing is retried, and no empty bordered
    // box is left where the banner was.
    expect(document.querySelector('img[src="/app-assets/hero/detail-light.png"]')).toBeNull()
    expect(document.querySelector('.aspect-\\[25\\/6\\]')).toBeNull()
  })

  // --- Install log panel ---------------------------------------------------

  it('streams install log lines and hands a failed install to the agent', async () => {
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'linux', arch: 'arm64' } })
    installFromRegistryStream.mockImplementation(async (_n: string, onLine: (l: string) => void) => {
      onLine('cloning repository')
      onLine('installing dependencies')
      return { ok: false, error: 'pip exploded' }
    })
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))

    expect(await screen.findByText('Install failed')).toBeInTheDocument()
    const log = document.querySelector('pre') as HTMLPreElement
    expect(log.textContent).toContain('cloning repository')
    expect(log.textContent).toContain('installing dependencies')
    expect(screen.getByText('pip exploded')).toBeInTheDocument()

    // The hand-off is the shared ErrorNotice's "Ask the agent", not a bespoke
    // button: the failed headline and the page banner both resolve the journal
    // entry `reportInstallFailure` wrote, so the staged prompt carries the log
    // tail the old button used to paste by hand.
    const navigated: string[] = []
    installSoftNavigate(to => { navigated.push(to) })
    try {
      const [handoff] = screen.getAllByRole('button', { name: /ask the agent/i })
      expect(handoff).toBeInTheDocument()
      fireEvent.click(handoff)
      const prompt = consumeChatHandoff()
      expect(prompt).toContain('pip exploded')
      expect(prompt).toContain('installing dependencies')
      expect(prompt).toContain('/api/apps/registry/install-stream')
      expect(navigated).toEqual(['/chat'])
    } finally {
      __resetNavSeamForTests()
    }
  })

  it('closes the install log once a successful install has landed', async () => {
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'linux', arch: 'arm64' } })
    installFromRegistryStream.mockImplementation(async (_n: string, onLine: (l: string) => void) => {
      onLine('done in 4s')
      return { ok: true }
    })
    const changed = watchAppsChanged()
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    expect(await screen.findByText('Install complete')).toBeInTheDocument()
    await waitFor(() => expect(changed.count()).toBeGreaterThan(0))
    changed.stop()

    fireEvent.click(screen.getByRole('button', { name: 'Close' }))
    expect(screen.queryByText('Install complete')).not.toBeInTheDocument()
  })

  it('reports a rejected install stream with the thrown message', async () => {
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'linux', arch: 'arm64' } })
    installFromRegistryStream.mockRejectedValue(new Error('network down'))
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    expect(await screen.findByText('network down')).toBeInTheDocument()
    expect(screen.getByText('Install failed')).toBeInTheDocument()
  })

  it('aborts an in-flight install when the page unmounts', async () => {
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'linux', arch: 'arm64' } })
    let seen: AbortSignal | undefined
    installFromRegistryStream.mockImplementation(
      (_n: string, _l: unknown, signal: AbortSignal) => new Promise((_res, rej) => {
        seen = signal
        signal.addEventListener('abort', () => {
          rej(Object.assign(new Error('aborted'), { name: 'AbortError' }))
        })
      }),
    )
    const view = renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    // Both the action button and the log card title read "Installing…".
    await screen.findAllByText('Installing…')

    view.unmount()
    await waitFor(() => expect(seen?.aborted).toBe(true))
  })

  // --- Client-side install ------------------------------------------------

  it('shows the terminal instructions and copies the resolved command', async () => {
    system.mockResolvedValue({ hostname: 'dev-desk-1' })
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'darwin', arch: 'arm64' } })
    installFromRegistryStream.mockResolvedValue({
      needsClientInstall: true,
      clientInstall: {
        shell: 'curl {{gateway_url}}/install.sh | sh',
        postInstall: 'open ssh://{{gateway_host}}',
      },
    })
    const writeText = vi.fn()
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    expect(await screen.findByText('Install on your Mac')).toBeInTheDocument()

    const resolved = `curl ${window.location.origin}/install.sh | sh`
    expect(screen.getByText(resolved)).toBeInTheDocument()
    expect(screen.getByText('open ssh://dev-desk-1')).toBeInTheDocument()
    // The Get button is replaced by a statement of the requirement.
    expect(screen.getByText('Requires local install')).toBeInTheDocument()
    // The streaming log panel is dropped: nothing landed on the gateway.
    expect(screen.queryByText('Install complete')).not.toBeInTheDocument()

    const copy = screen.getByRole('button', { name: 'Copy command' })
    fireEvent.click(copy)
    expect(writeText).toHaveBeenCalledWith(resolved)
    await waitFor(() => expect(copy.querySelector('.lucide-check')).not.toBeNull())
  })

  it('falls back to the app platform block and a host placeholder', async () => {
    // No hostname from the gateway and no clientInstall on the stream result:
    // both fallbacks fire at once.
    listRegistry.mockResolvedValue({
      apps: [registryRow({ platform: { installMode: 'client', clientInstall: { shell: 'brew install lens --host {{gateway_host}}' } } })],
      serverPlatform: { os: 'darwin', arch: 'arm64' },
    })
    installFromRegistryStream.mockResolvedValue({ needsClientInstall: true })
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    expect(await screen.findByText('brew install lens --host <your-cloud-desktop-host>')).toBeInTheDocument()
    expect(screen.queryByText(/After installation, run/)).not.toBeInTheDocument()
  })

  it('clears the copied confirmation after two seconds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'darwin', arch: 'arm64' } })
      installFromRegistryStream.mockResolvedValue({
        needsClientInstall: true,
        clientInstall: { shell: 'brew install lens' },
      })
      const writeText = vi.fn()
      Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
      renderDetail()
      await loaded()

      fireEvent.click(screen.getByRole('button', { name: /install/i }))
      const copy = await screen.findByRole('button', { name: 'Copy command' })

      fireEvent.click(copy)
      await waitFor(() => expect(copy.querySelector('.lucide-check')).not.toBeNull())

      act(() => { vi.advanceTimersByTime(2100) })
      await waitFor(() => expect(copy.querySelector('.lucide-check')).toBeNull())
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows no checkmark when the resolved-shell copy fails outright', async () => {
    // Both clipboard layers fail: writeText rejects, and jsdom's execCommand
    // (no real backing implementation) reports false via the shared helper's
    // fallback — the boolean-gated confirmation must never fire.
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'darwin', arch: 'arm64' } })
    installFromRegistryStream.mockResolvedValue({
      needsClientInstall: true,
      clientInstall: { shell: 'brew install lens' },
    })
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
      configurable: true,
    })
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    const copy = await screen.findByRole('button', { name: 'Copy command' })

    fireEvent.click(copy)
    await waitFor(() => expect(copy).toBeInTheDocument())
    expect(copy.querySelector('.lucide-check')).toBeNull()
  })

  // --- Trust consent retry -------------------------------------------------

  it('opens the consent modal when the install REJECTS with the denial code', async () => {
    // The non-streaming route answers 403 with the same code, and the client
    // keeps the payload as a JSON string on .body — so the catch arm has to
    // recognise it too, not only the resolved-payload arm.
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'linux', arch: 'arm64' } })
    installFromRegistryStream.mockRejectedValue(Object.assign(new Error(DENIED), {
      name: 'ApiError',
      status: 403,
      body: JSON.stringify({ ok: false, error: DENIED, code: 'app_execution_denied' }),
    }))
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    expect(await screen.findByText(TRUST_MODAL)).toBeInTheDocument()
    // A refusal is a consent prompt, not an error: no log panel, no red card.
    expect(screen.queryByText('Install failed')).not.toBeInTheDocument()
  })

  it('reports a second denial inline instead of closing on a silent no-op', async () => {
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'linux', arch: 'arm64' } })
    installFromRegistryStream.mockResolvedValue({ ok: false, error: DENIED, code: 'app_execution_denied' })
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    await screen.findByText(TRUST_MODAL)
    fireEvent.click(screen.getByRole('button', { name: /^trust this app$/i }))

    // The grant did not take effect, so it is withdrawn and the modal stays up.
    await waitFor(() => expect(untrustApp).toHaveBeenCalledWith(NAME))
    expect(screen.getByText(TRUST_MODAL)).toBeInTheDocument()
  })

  it('re-runs the install after consent and closes the modal', async () => {
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'linux', arch: 'arm64' } })
    installFromRegistryStream
      .mockResolvedValueOnce({ ok: false, error: DENIED, code: 'app_execution_denied' })
      .mockResolvedValueOnce({ ok: true })
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    expect(await screen.findByText(TRUST_MODAL)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /^trust this app$/i }))

    await waitFor(() => expect(trustApp).toHaveBeenCalledWith(NAME, TRUST_REPOSITORY))
    await waitFor(() => expect(screen.queryByText(TRUST_MODAL)).not.toBeInTheDocument())
    expect(installFromRegistryStream).toHaveBeenCalledTimes(2)
  })

  it('keeps the modal open and rolls the grant back when the retry still fails', async () => {
    listRegistry.mockResolvedValue({ apps: [registryRow()], serverPlatform: { os: 'linux', arch: 'arm64' } })
    installFromRegistryStream
      .mockResolvedValueOnce({ ok: false, error: DENIED, code: 'app_execution_denied' })
      .mockResolvedValueOnce({ ok: false, error: 'still broken' })
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /install/i }))
    await screen.findByText(TRUST_MODAL)
    fireEvent.click(screen.getByRole('button', { name: /^trust this app$/i }))

    // The retry rejected, so the grant it was written for owns nothing — the
    // gate withdraws it rather than leaving it over an absent app.
    await waitFor(() => expect(untrustApp).toHaveBeenCalledWith(NAME))
    expect(screen.getByText(TRUST_MODAL)).toBeInTheDocument()
  })

  // --- Installed-app actions ----------------------------------------------

  it('disables an installed app and announces the change', async () => {
    getApp.mockResolvedValue(installedApp())
    const changed = watchAppsChanged()
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /disable/i }))
    await waitFor(() => expect(disableApp).toHaveBeenCalledWith(NAME))
    await waitFor(() => expect(changed.count()).toBeGreaterThan(0))
    changed.stop()
  })

  it('enables a disabled app through the shared enable path', async () => {
    getApp.mockResolvedValue(installedApp({ enabled: false }))
    const changed = watchAppsChanged()
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /^enable$/i }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, undefined, false))
    await waitFor(() => expect(changed.count()).toBeGreaterThan(0))
    changed.stop()
  })

  it('confirms pending session approval from the detail disclosure', async () => {
    getApp.mockResolvedValue(installedApp({ enabled: false, sessionApprovalConsentPending: true }))
    renderDetail()
    await loaded()

    const consentButton = screen.getByRole('button', { name: 'Enable and allow chat control' })
    expect(screen.queryByRole('button', { name: /^enable$/i })).not.toBeInTheDocument()
    fireEvent.click(consentButton)
    // One ceremony on every path: the click restates the grant in a dialog and
    // nothing is enabled until it is confirmed there.
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/Allow .* to control your chats\?/)).toBeInTheDocument()
    expect(within(dialog).getByText(/Can send messages and choose response options/)).toBeInTheDocument()
    // A grant that stops at the owner's own chats says nothing about Bots.
    expect(within(dialog).queryByText(/Bots/)).not.toBeInTheDocument()
    expect(enableApp).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enable and allow chat control' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, true, undefined, false))
  })

  it.each([
    [['/api/channels/*/agents/*/approve'], true],
    [['/api/chat'], false],
  ])('names Channels on the page and in the consent dialog only when a declared path admits the approve route: %j', async (api, shown) => {
    getApp.mockResolvedValue(installedApp({
      enabled: false,
      sessionApprovalConsentPending: true,
      manifest: { displayName: 'Ledger Lens', permissions: { sessionApproval: true, api } },
    }))
    renderDetail()
    await loaded()

    const what = /Where its paths reach Channels, it can approve or deny agents' tool prompts/
    const lasting = /That trust stays after the app is turned off or removed/
    expect(screen.queryAllByText(what)).toHaveLength(shown ? 1 : 0)
    expect(screen.queryAllByText(lasting)).toHaveLength(shown ? 1 : 0)
    fireEvent.click(screen.getByRole('button', { name: 'Enable and allow chat control' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/Can send messages and choose response options/)).toBeInTheDocument()
    expect(within(dialog).queryAllByText(what)).toHaveLength(shown ? 1 : 0)
    expect(within(dialog).queryAllByText(lasting)).toHaveLength(shown ? 1 : 0)
  })

  it('names the member threads in the consent dialog when the manifest widens to them', async () => {
    // An update that only adds `memberThreads` to a held grant leaves the app
    // disabled pending re-consent; on a trusted repository this dialog is the
    // whole ceremony, so it must say what the owner is now consenting to.
    getApp.mockResolvedValue(installedApp({
      enabled: false,
      sessionApprovalConsentPending: true,
      manifest: {
        displayName: 'Ledger Lens',
        permissions: { sessionApproval: true, memberThreads: true },
      },
    }))
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: 'Enable and allow chat control' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/Can send messages and choose response options/)).toBeInTheDocument()
    expect(within(dialog).getByText("This includes your own chats with your Bots. The app can send your Bots messages in your name.")).toBeInTheDocument()
    expect(enableApp).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enable and allow chat control' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, true, undefined, true))
  })

  it('reloads the grant when the server refuses a consent that missed a new scope', async () => {
    // The chat-only dialog was open when an update added `memberThreads`: the
    // server refuses that click, and the page re-reads the app so the next
    // dialog names the scope instead of repeating the stale one.
    getApp.mockResolvedValueOnce(installedApp({ enabled: false, sessionApprovalConsentPending: true }))
    getApp.mockResolvedValue(installedApp({
      enabled: false,
      sessionApprovalConsentPending: true,
      manifest: {
        displayName: 'Ledger Lens',
        permissions: { sessionApproval: true, memberThreads: true },
      },
    }))
    // The server's sentence is English whatever the page language, so it differs
    // here from the catalog's on purpose: the banner must show the catalog's.
    rejectEnableWithConsentRequired('server sentence for the missing scope')
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: 'Enable and allow chat control' }))
    let dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enable and allow chat control' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, true, undefined, false))
    expect(await screen.findByText(
      'This app now also asks to reach your chats with your bots. Review it and enable again.',
    )).toBeInTheDocument()
    expect(screen.queryByText('server sentence for the missing scope')).not.toBeInTheDocument()
    // The stale dialog has closed; only the page's own button is left.
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Enable and allow chat control' })).toHaveLength(1))

    fireEvent.click(screen.getByRole('button', { name: 'Enable and allow chat control' }))
    dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText("This includes your own chats with your Bots. The app can send your Bots messages in your name.")).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enable and allow chat control' }))
    await waitFor(() => expect(enableApp).toHaveBeenLastCalledWith(NAME, true, undefined, true))
  })

  it('keeps the server sentence for a consent refusal when the manifest declares no member threads', async () => {
    // The same code also answers an enable whose grant went pending after the
    // page loaded; with no scope declared, the Bots sentence would be wrong.
    getApp.mockResolvedValue(installedApp({ enabled: false }))
    rejectEnableWithConsentRequired('session approval consent must be confirmed from a disclosure surface')
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /^enable$/i }))
    expect(await screen.findByText(
      'session approval consent must be confirmed from a disclosure surface',
    )).toBeInTheDocument()
    expect(screen.queryByText(/your chats with your Bots/)).not.toBeInTheDocument()
  })

  it('a disabled self-managed app pending chat-control consent can be enabled from the detail page (#23336)', async () => {
    getApp.mockResolvedValue(installedApp({ resources: 'app', enabled: false, sessionApprovalConsentPending: true }))
    renderDetail()
    await loaded()

    expect(screen.getByText('Self-managed')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Enable and allow chat control' }))
    const dialog = await screen.findByRole('dialog')
    expect(enableApp).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enable and allow chat control' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, true, undefined, false))
  })

  it('a disabled self-managed app keeps two controls: Enable plus an overflow menu holding Update and Uninstall', async () => {
    getApp.mockResolvedValue(installedApp({ resources: 'app', enabled: false }))
    listRegistry.mockResolvedValue({
      apps: [registryRow({ installed: true, updateAvailable: true })],
      serverPlatform: { os: 'linux', arch: 'arm64' },
    })
    renderDetail()
    await loaded()

    expect(screen.getByRole('button', { name: /^enable$/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^update$/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^uninstall$/i })).not.toBeInTheDocument()
    const more = screen.getByRole('button', { name: 'More actions for Ledger Lens' })
    fireEvent.pointerDown(more, { button: 0, ctrlKey: false })
    const menu = await screen.findByRole('menu')
    expect(within(menu).getByRole('menuitem', { name: /uninstall/i })).toBeInTheDocument()
    fireEvent.click(within(menu).getByRole('menuitem', { name: /update/i }))
    await waitFor(() => expect(installFromRegistryStream).toHaveBeenCalled())
  })

  it('Uninstall from the overflow menu moves focus into the dialog and back to the menu button on close', async () => {
    getApp.mockResolvedValue(installedApp({ resources: 'app', enabled: false }))
    renderDetail()
    await loaded()

    const more = screen.getByRole('button', { name: 'More actions for Ledger Lens' })
    // Fake timers from here, so the deferred open and Radix's deferred trigger
    // restore both run before the assertions (LaunchpadTile.uninstallFocus).
    vi.useFakeTimers()
    try {
      more.focus()
      fireEvent.keyDown(more, { key: 'Enter' })
      act(() => { vi.runOnlyPendingTimers() })
      fireEvent.click(within(screen.getByRole('menu')).getByRole('menuitem', { name: /uninstall/i }))
      act(() => { vi.runOnlyPendingTimers() })
      act(() => { vi.runOnlyPendingTimers() })
      const dialog = screen.getByRole('dialog', { name: /uninstall/i })
      expect(dialog.contains(document.activeElement)).toBe(true)

      fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' })
      act(() => { vi.runOnlyPendingTimers() })
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(document.activeElement).toBe(more)
    } finally {
      vi.useRealTimers()
    }
  })

  it('an enabled self-managed app shows no Enable button', async () => {
    getApp.mockResolvedValue(installedApp({ resources: 'app', enabled: true }))
    renderDetail()
    await loaded()

    expect(screen.getByText('Self-managed')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^enable/i })).not.toBeInTheDocument()
  })

  it('cancelling the consent dialog enables nothing', async () => {
    getApp.mockResolvedValue(installedApp({ enabled: false, sessionApprovalConsentPending: true }))
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: 'Enable and allow chat control' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(enableApp).not.toHaveBeenCalled()
  })

  it('lists a held selection action alone and approves it on click', async () => {
    const entry = 'save:chat:1-8000:copy'
    // Only a selection action is held: the notice must still show and approve it.
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', contributes: { selectionActions: [{ id: 'save', title: 'Save to notes', entry: 'dist/s.mjs' }] } },
      selectionActionGrant: { approved: [], staged: [entry] },
    }))
    renderDetail()
    await loaded()
    // The owner reads the item, its reach and its buttons, never the raw entry.
    const row = within(screen.getByTestId('staged-selection-actions')).getByText(/Save to notes/)
    expect(row.textContent).toBe('Save to notes: up to 8,000 characters of text you select in chat replies, and a Copy button')
    expect(screen.queryByText(entry)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ selectionActions: [entry] })))
  })

  it('re-reads the Bot card after the owner approves a held-back Bot scope', async () => {
    members.mockResolvedValue({ members: [] })
    enableApp.mockResolvedValue({ ok: true })
    getAppBotGrants.mockResolvedValue({ bots: [], declaredScopes: ['read'], scopes: [] })
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], bots: ['read'] } },
      approvedGrants: { api: [], events: [], bots: [] },
    }))
    renderDetail()
    await loaded()
    const card = await screen.findByTestId('app-bot-grants')
    await waitFor(() => expect(card).toHaveTextContent('not approved'))
    getAppBotGrants.mockResolvedValue({ bots: [], declaredScopes: ['read'], scopes: ['read'] })
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], bots: ['read'] } },
      approvedGrants: { api: [], events: [], bots: ['read'] },
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Approve these permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ bots: ['read'] })))
    await waitFor(() => expect(card).not.toHaveTextContent('not approved'))
  })

  it('names the per-tool switches, not disabling the app, when held-back agent tools are shown', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [] } },
      approvedGrants: { api: [], events: [] },
      agentToolsGrant: { approved: [], staged: [{ name: 'lens_tag', description: 'Tag a ledger row.', entry: 'lens_tag@cccccccccccc' }] },
    }))
    renderDetail()
    await loaded()

    const undo = await screen.findByTestId('grants-reconsent-undo')
    expect(undo.textContent).toBe('After you approve, you can turn off each tool with its own switch on this page.')
    expect(screen.queryByText(/using them by disabling it/)).not.toBeInTheDocument()
  })

  it('says in plain words that held-back attach entries let the app attach a machine', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: {
        displayName: 'Ledger Lens',
        permissions: { api: ['=/api/hosts/attached', '/api/hosts/attached/*/detach'], events: [] },
      },
      approvedGrants: { api: [], events: [] },
    }))
    renderDetail()
    await loaded()

    const notice = screen.getByText(/asks for new permissions\. They stay off until you approve them\./).closest('[role="status"]') as HTMLElement
    expect(within(notice).getByText('=/api/hosts/attached')).toBeInTheDocument()
    expect(within(notice).getByText(/attach a machine you already have over SSH/)).toBeInTheDocument()
  })

  it('lists held-back permissions and approves them on click', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: {
        displayName: 'Ledger Lens',
        permissions: { api: ['/api/sessions', '/api/memory'], events: ['slots:own', 'log'] },
      },
      approvedGrants: { api: ['/api/sessions'], events: ['slots:own'] },
    }))
    renderDetail()
    await loaded()

    const notice = screen.getByText(/asks for new permissions\. They stay off until you approve them\./).closest('[role="status"]') as HTMLElement
    expect(notice).not.toBeNull()
    expect(within(notice).getByText(/API access: lets the app call/)).toBeInTheDocument()
    expect(within(notice).getByText('/api/memory')).toBeInTheDocument()
    expect(within(notice).getByText(/WebSocket events: lets the app receive or send/)).toBeInTheDocument()
    expect(within(notice).getByText('log')).toBeInTheDocument()
    expect(within(notice).queryByText('/api/sessions')).not.toBeInTheDocument()
    expect(notice.textContent).toContain('Ignore this to keep Ledger Lens on the permissions you already approved.')
    // The disable note follows the lists rather than closing the lead sentence.
    expect(notice.textContent!.indexOf('/api/memory')).toBeLessThan(notice.textContent!.indexOf('you can stop Ledger Lens using them by disabling it'))
    // The Permissions card marks the held-back entries, and only those.
    expect(screen.getAllByText(/not approved/)).toHaveLength(2)
    getApp.mockResolvedValue(installedApp({
      manifest: {
        displayName: 'Ledger Lens',
        permissions: { api: ['/api/sessions', '/api/memory'], events: ['slots:own', 'log'] },
      },
      approvedGrants: { api: ['/api/sessions', '/api/memory'], events: ['slots:own', 'log'] },
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, {
      api: ['/api/memory'], events: ['log'], linkPreviewHosts: [], linkPreviewTextPatterns: [], linkPreviewFullUrl: [], messageActions: [], linkOpenHosts: [], linkOpenFullUrl: [],
      api: ['/api/memory'], events: ['log'], bots: [], linkPreviewHosts: [], linkPreviewTextPatterns: [], linkPreviewFullUrl: [], messageActions: [], composerActions: [], selectionActions: [], workerAutoApprove: [], members: [], unattended: [], slack: [], pods: [], pullRequests: [], hosts: [], webhookConnections: [], reachableByUserSessions: [], desktopCapabilities: [], frameSources: [], browserSites: [], kiroOperations: [], browserRecipes: [], browser: [],
    }))
    expect(await screen.findByText('Approved: /api/memory, log. The app can use them now.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve new permissions' })).not.toBeInTheDocument()
  })

  // An update's added path asks for no consent dialog, so the box that holds it is where
  // the owner reads the two sentences the install and enable dialogs show. One row per
  // input of that box: the app, then how many times each sentence shows in the box and on
  // the whole page (the Permissions card shows them for a declared path, held or not).
  const CH = '/api/channels'
  const ROUTE = '/api/channels/*/agents/*/approve'
  type HeldOptions = { approved?: string[]; grant?: unknown; events?: string[]; approvedEvents?: string[]; perms?: Dict; app?: Dict }
  /** An installed app with the grant (JSON true unless `grant` says otherwise; `undefined` leaves the key out) and `/api/chat` approved. */
  const heldApp = (api: string[], { approved = ['/api/chat'], events, approvedEvents = [], perms, app, ...o }: HeldOptions = {}): Dict => ({
    manifest: { displayName: 'Ledger Lens', permissions: { api, ...('grant' in o ? (o.grant === undefined ? {} : { sessionApproval: o.grant }) : { sessionApproval: true }), ...(events ? { events } : {}), ...perms } },
    approvedGrants: { api: approved, events: approvedEvents },
    ...app,
  })
  const HELD_BOX_ROWS: [string, Dict | null, number, number][] = [
    ['A grant, held approve route', heldApp(['/api/chat', ROUTE]), 1, 2],
    ['B grant, held /api/channels', heldApp(['/api/chat', CH]), 1, 2],
    ['C grant, held one-channel entry', heldApp(['/api/chat', '/api/channels/0a1b2c3d/agents/*/approve']), 1, 2],
    ['D grant, held exact entry', heldApp(['/api/chat', '=/api/channels/0a1b2c3d/agents/4e5f6a7b/approve']), 1, 2],
    ['E grant, held catch-all /api/*', heldApp(['/api/chat', '/api/*']), 1, 2],
    ['F grant, Channels approved before, /api/memory held', heldApp(['/api/chat', CH, '/api/memory'], { approved: ['/api/chat', CH] }), 0, 1],
    ['G no grant, held /api/channels', heldApp(['/api/chat', CH], { grant: undefined }), 0, 0],
    ['H grant, held presets path', heldApp(['/api/chat', '/api/channels/presets']), 0, 0],
    ['I grant, held path outside Channels', heldApp(['/api/chat', '/api/memory']), 0, 0],
    ['J grant and Channels, nothing held', heldApp(['/api/chat', CH], { approved: ['/api/chat', CH] }), 0, 1],
    ['K not installed (registry row only)', null, 0, 1],
    ['L disabled app, grant, held /api/channels', heldApp(['/api/chat', CH], { app: { enabled: false } }), 1, 2],
    ['M disabled, consent pending, held /api/channels', heldApp(['/api/chat', CH], { app: { enabled: false, sessionApprovalConsentPending: true } }), 1, 2],
    ['N grant, held Channels + attach + inner star + event', heldApp(['/api/chat', CH, '=/api/hosts/attached', '/api/crons/*/enable'], { events: ['slots:own', 'log'], approvedEvents: ['slots:own'] }), 1, 2],
    ['O grant, Channels approved, only an event held', heldApp(['/api/chat', CH], { approved: ['/api/chat', CH], events: ['log'] }), 0, 1],
    ['P grant written as the text true, held /api/channels', heldApp(['/api/chat', CH], { grant: 'true' }), 0, 1],
    ['Q grant, Channels declared, no stored approvals at all', heldApp(['/api/chat', CH], { app: { approvedGrants: undefined } }), 0, 1],
    ['R grant, held agent id of another form', heldApp(['/api/chat', '/api/channels/*/agents/main/approve']), 0, 0],
    ['S grant false, held /api/channels', heldApp(['/api/chat', CH], { grant: false }), 0, 0],
    ['T grant, memberThreads, held /api/channels', heldApp(['/api/chat', CH], { perms: { memberThreads: true } }), 1, 2],
    ['c01 trailing slash /api/channels/', heldApp(['/api/chat', '/api/channels/']), 0, 0],
    ['c02 upper case /API/Channels', heldApp(['/api/chat', '/API/Channels']), 0, 0],
    ['c03 /api/channels*', heldApp(['/api/chat', '/api/channels*']), 1, 2],
    ['c04 /api/channel*', heldApp(['/api/chat', '/api/channel*']), 1, 2],
    ['c05 /api/c*', heldApp(['/api/chat', '/api/c*']), 1, 2],
    ['c06 /api', heldApp(['/api/chat', '/api']), 1, 2],
    ['c07 /*', heldApp(['/api/chat', '/*']), 1, 2],
    ['c08 bare *', heldApp(['/api/chat', '*']), 1, 2],
    ['c09 /api/channels/*', heldApp(['/api/chat', '/api/channels/*']), 1, 2],
    ['c10 /api/channels/*/agents', heldApp(['/api/chat', '/api/channels/*/agents']), 1, 2],
    ['c11 /api/channels/*/agents/*', heldApp(['/api/chat', '/api/channels/*/agents/*']), 1, 2],
    ['c12 route + trailing slash', heldApp(['/api/chat', `${ROUTE}/`]), 0, 0],
    ['c13 route + /*', heldApp(['/api/chat', `${ROUTE}/*`]), 1, 2],
    ['c14 route cut with star: .../approv*', heldApp(['/api/chat', '/api/channels/*/agents/*/approv*']), 1, 2],
    ['c15 longer: route/extra', heldApp(['/api/chat', `${ROUTE}/extra`]), 0, 0],
    ['c16 shorter sibling: /api/channel', heldApp(['/api/chat', '/api/channel']), 0, 0],
    ['c17 sibling route: .../agents/*/steer', heldApp(['/api/chat', '/api/channels/*/agents/*/steer']), 0, 0],
    ['c18 encoded star %2A', heldApp(['/api/chat', '/api/channels/%2A/agents/%2A/approve']), 0, 0],
    ['c19 encoded slash', heldApp(['/api/chat', '/api%2Fchannels']), 0, 0],
    ['c20 query on the entry', heldApp(['/api/chat', '/api/channels?x=1']), 0, 0],
    ['c21 route with a query', heldApp(['/api/chat', `${ROUTE}?x=1`]), 0, 0],
    ['c22 spaces around the entry', heldApp(['/api/chat', '  /api/channels  ']), 1, 2],
    ['c23 tab and newline around the route', heldApp(['/api/chat', '\t/api/channels/*/agents/*/approve\n']), 1, 2],
    ['c24 exact =/api/channels', heldApp(['/api/chat', '=/api/channels']), 0, 0],
    ['c25 exact with stars (read literally)', heldApp(['/api/chat', '=/api/channels/*/agents/*/approve']), 0, 0],
    ['c26 upper-case hex id', heldApp(['/api/chat', '/api/channels/0A1B2C3D/agents/*/approve']), 0, 0],
    ['c27 double star /api/channels/**', heldApp(['/api/chat', '/api/channels/**']), 0, 0],
    ['c28 double slash //api/channels', heldApp(['/api/chat', '//api/channels']), 0, 0],
    ['c29 id stem: /api/channels/0a1b*', heldApp(['/api/chat', '/api/channels/0a1b*']), 1, 2],
    ['c30 id stem not hex: /api/channels/pre*', heldApp(['/api/chat', '/api/channels/pre*']), 0, 0],
    ['c31 no leading slash: api/channels', heldApp(['/api/chat', 'api/channels']), 0, 0],
    ['c32 three held, only the last reaches', heldApp(['/api/chat', '/api/memory', '/api/channels/presets', ROUTE]), 1, 2],
    ['c33 three held, none reaches', heldApp(['/api/chat', '/api/memory', '/api/channels/presets', '/api/channels/*/agents/*/steer']), 0, 0],
    ['c34 no path approved before (an empty stored api list)', heldApp([CH], { approved: [] }), 1, 2],
    ['c35 approvedGrants without an api list', heldApp(['/api/chat', CH], { app: { approvedGrants: { events: [] } } }), 1, 2],
    ['c36 route approved before, wider /api/channels held', heldApp(['/api/chat', ROUTE, CH], { approved: ['/api/chat', ROUTE] }), 1, 2],
    ['c37 /api/channels approved before, the route held', heldApp(['/api/chat', CH, ROUTE], { approved: ['/api/chat', CH] }), 1, 2],
    ['c38 /api/channels approved, /api/channels/ held', heldApp(['/api/chat', CH, '/api/channels/'], { approved: ['/api/chat', CH] }), 0, 1],
    ['c39 /api/* approved before, presets held', heldApp(['/api/chat', '/api/*', '/api/channels/presets'], { approved: ['/api/chat', '/api/*'] }), 0, 1],
    ['c40 grant 1', heldApp(['/api/chat', CH], { grant: 1 }), 0, 1],
    ['c41 grant text yes', heldApp(['/api/chat', CH], { grant: 'yes' }), 0, 1],
    ['c42 grant empty object', heldApp(['/api/chat', CH], { grant: {} }), 0, 1],
    ['c43 grant null', heldApp(['/api/chat', CH], { grant: null }), 0, 0],
    ['c44 grant text True', heldApp(['/api/chat', CH], { grant: 'True' }), 0, 1],
    ['c45 grant list [true]', heldApp(['/api/chat', CH], { grant: [true] }), 0, 1],
    ['c46 only memberThreads, no grant', heldApp(['/api/chat', CH], { grant: undefined, perms: { memberThreads: true } }), 0, 0],
    ['c47 app off, no grant, held /api/channels', heldApp(['/api/chat', CH], { grant: undefined, app: { enabled: false } }), 0, 0],
    ['c48 app off, grant, held presets', heldApp(['/api/chat', '/api/channels/presets'], { app: { enabled: false } }), 0, 0],
    ['c49 enabled, consent pending, held /api/channels', heldApp(['/api/chat', CH], { app: { sessionApprovalConsentPending: true } }), 1, 2],
    ['c50 update holds only events, no Channels path', heldApp(['/api/chat'], { events: ['log', 'slots:own'] }), 0, 0],
    ['c51 update holds only events, Channels never approved (not declared)', heldApp(['/api/chat'], { events: ['log'] }), 0, 0],
    ['c52 no grant, held route + attach + inner star + events', heldApp(['/api/chat', CH, '=/api/hosts/attached', '/api/crons/*/enable'], { grant: undefined, events: ['slots:own', 'log'], approvedEvents: ['slots:own'] }), 0, 0],
    ['c53 builtin origin, grant, held /api/channels', heldApp(['/api/chat', CH], { app: { origin: 'builtin' } }), 1, 2],
    ['c54 tallest: 7 held paths, 4 held events, grant', heldApp(['/api/chat', CH, '=/api/hosts/attached', '/api/crons/*/enable', '/api/memory', '/api/sessions', '/api/artifacts', '/api/knowledge'], { events: ['log', 'slots:own', 'cron', 'apps'] }), 1, 2],
    // No row above reaches the box's other plain-words rule, the hosts-attach path, on its own.
    ['x01 grant, held hosts-attach path, no Channels path', heldApp(['/api/chat', '=/api/hosts/attached']), 0, 0],
  ]
  it.each(HELD_BOX_ROWS)('names Channels in the held-paths box as the row says: %s', async (_row, app, inBox, onPage) => {
    if (app === null) {
      listRegistry.mockResolvedValue({ apps: [registryRow({ manifest: { permissions: { sessionApproval: true, api: ['/api/chat', CH] } } })], serverPlatform: { os: 'linux', arch: 'arm64' } })
    } else getApp.mockResolvedValue(installedApp(app))
    renderDetail()
    await loaded()

    // Each sentence by its whole text, as the catalog has it: an element whose own text holds more or less is not one.
    const what = i18nT('components.appstore.trustAppModal.session_approval_channels')
    const lasting = i18nT('components.appstore.trustAppModal.session_approval_channels_lasting')
    expect(`${what} ${lasting}`).toMatch(/^Where its paths reach Channels, .* for that channel\. That trust stays after .* Kiro Crew restarts, .* across restarts\.$/)
    // The held-paths box is the status box that lists what waits as chips.
    const box = [...document.querySelectorAll<HTMLElement>('[role="status"]')].find(el => el.querySelector('code')) ?? null
    const inside = (text: string) => (box ? within(box).queryAllByText(text) : [])
    expect(inside(what)).toHaveLength(inBox)
    expect(inside(lasting)).toHaveLength(inBox)
    expect(screen.queryAllByText(what)).toHaveLength(onPage)
    expect(screen.queryAllByText(lasting)).toHaveLength(onPage)
    if (box && app?.enabled !== false) expect(within(box).getByRole('button', { name: 'Approve new permissions' })).toBeEnabled()
    if (!inBox) return
    // Place: under every held path and the block's two older plain-words lines, above the
    // held events and the box's closing note. A part the row does not show is left out.
    const text = box!.textContent!
    const permissions = (app!.manifest as { permissions: { api: string[] } }).permissions
    const approved = (app!.approvedGrants as { api?: string[] } | undefined)?.api ?? []
    const parts = [
      'API access: lets the app call', ...permissions.api.filter(path => !approved.includes(path)),
      'attach a machine you already have over SSH', 'A * in the middle of a path',
      what, lasting,
      'WebSocket events: lets the app receive or send', 'you can stop Ledger Lens using them by disabling it',
    ].filter(part => text.includes(part))
    expect(parts).toEqual(expect.arrayContaining(['API access: lets the app call', what, lasting]))
    const at = parts.map(part => text.indexOf(part))
    expect(at).toEqual([...at].sort((x, y) => x - y))
  })

  it('lists a held-back composer button and approves its grant entry', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [] } },
      approvedGrants: { api: [], events: [] },
      composerActionGrant: { actions: [{ id: 'insert', title: 'Insert snippet' }], staged: ['summarize'] },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByText(/Composer buttons: lets the app add these buttons/)).toBeInTheDocument()
    expect(screen.getByText('summarize')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ composerActions: ['summarize:insert'] })))
  })

  it('lists held harness requirements with the install-screen sentence and approves them on click', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], harnessRequirements: ['tools_allowlist'] } },
      approvedGrants: { api: [], events: [] },
      harnessRequirementsGrant: { approved: [], staged: ['tools_allowlist'] },
    }))
    renderDetail()
    await loaded()
    const staged = await screen.findByTestId('staged-harness-requirements')
    expect(staged.parentElement!.textContent).toContain('This app may ask that its background agents run only where they are held to their tool list. Such a run may use a harness other than your default.')
    expect(within(staged).getByText('tools_allowlist')).toBeInTheDocument()
    // The Permissions card marks the held name before the approval.
    const card = screen.getByTestId('harness-requirements')
    expect(within(within(card).getByTestId('harness-requirement-tools_allowlist')).getByText('not approved')).toBeInTheDocument()
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], harnessRequirements: ['tools_allowlist'] } },
      approvedGrants: { api: [], events: [] },
      harnessRequirementsGrant: { approved: ['tools_allowlist'], staged: [] },
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Approve these permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ harnessRequirements: ['tools_allowlist'] })))
    expect(await screen.findByText('Approved: tools_allowlist. The app can use them now.')).toBeInTheDocument()
    expect(screen.queryByTestId('staged-harness-requirements')).not.toBeInTheDocument()
    // After the reload the card still names it, with no "not approved" mark.
    await waitFor(() => expect(within(screen.getByTestId('harness-requirement-tools_allowlist')).queryByText('not approved')).not.toBeInTheDocument())
    expect(within(screen.getByTestId('harness-requirements')).getByText('tools_allowlist')).toBeInTheDocument()
  })

  it('lists a held-back worker auto-approve grant and approves its one entry', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], workerAutoApprove: true } },
      approvedGrants: { api: [], events: [] },
      workerAutoApproveGrant: { approved: false, staged: true },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByText(/Approving tool calls in its own background sessions/)).toBeInTheDocument()
    expect(screen.getByText(/Can approve tool calls in the background sessions it starts itself/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ workerAutoApprove: ['ownSlots'] })))
  })

  it('lists a held-back desktop capability and approves only that one', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], desktopCapabilities: ['localFiles', 'gatewayChoice', 'everything'] } },
      approvedGrants: { api: [], events: [] },
      desktopCapabilitiesGrant: { approved: ['localFiles'], staged: ['gatewayChoice'] },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByTestId('staged-desktop-capability')).toHaveTextContent('In the desktop app, its windows can switch to another of your crews, on this computer or a remote one.')
    const files = screen.getByTestId('desktop-capability-localFiles')
    const gateways = screen.getByTestId('desktop-capability-gatewayChoice')
    expect(files).toHaveTextContent('In the desktop app, its windows can show a file in your file manager and open an image in your image viewer.')
    expect(files).not.toHaveTextContent('not approved')
    expect(gateways).toHaveTextContent('not approved')
    expect(screen.queryByTestId('desktop-capability-everything')).toBeNull()
    expect(screen.getByTestId('desktop-capabilities')).toHaveTextContent('desktopCapabilities')
    fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ desktopCapabilities: ['gatewayChoice'] })))
  })

  it('lists a held-back framed site and approves only that one', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [] }, ui: { frameSources: ['https://ok.example.com', 'https://new.example.com'] } },
      approvedGrants: { api: [], events: [] },
      frameSourcesGrant: { approved: ['https://ok.example.com'], staged: ['https://new.example.com'] },
    }))
    renderDetail()
    await loaded()
    const staged = screen.getByTestId('staged-frame-sources')
    expect(staged).toHaveTextContent('https://new.example.com')
    expect(staged).not.toHaveTextContent('https://ok.example.com')
    fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ frameSources: ['https://new.example.com'] })))
  })

  it('says what an inner * stands for when an update narrows an api entry to one route', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: ['/api/crons/*/enable'], events: [] } },
      approvedGrants: { api: ['/api/crons/*'], events: [] },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByText("A * in the middle of a path stands for any one part of it, such as one job's ID.")).toBeTruthy()
  })

  it('lists the browsing sites an install held back, with what they allow, and approves them', async () => {
    const sites = ['https://www.example.com/watch', 'https://video.example.org/v/*']
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], browserSites: sites } },
      approvedGrants: { api: [], events: [] },
      browserSitesGrant: { approved: [], staged: sites },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByText(/the app's own agent can open, read, type and click on these pages/)).toBeInTheDocument()
    const staged = screen.getByTestId('staged-browser-sites')
    for (const site of sites) expect(staged).toHaveTextContent(site)
    // Nothing was approved before: a first approval, not an update asking for more.
    expect(screen.getByText('Ledger Lens asks for these permissions. They stay off until you approve them.')).toBeInTheDocument()
    expect(screen.queryByText(/This version|asks for new permissions|permissions you already approved/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Approve these permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ browserSites: sites })))
  })

  it('names the first-approval button in the browser note while no verb was approved', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], browser: ['view'] } },
      approvedGrants: { api: [], events: [] },
      browserGrant: { approved: [], staged: ['view'], preview: false },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByTestId('staged-browser-note')).toHaveTextContent('Approve these permissions lets the app do each thing below')
    expect(screen.getByRole('button', { name: 'Approve these permissions' })).toBeInTheDocument()
  })

  it('keeps the update wording when a Bot scope arrives beside an approved browser verb', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], bots: ['read'], browser: ['view'] } },
      approvedGrants: { api: [], events: [], bots: [] },
      browserGrant: { approved: ['view'], staged: [], preview: false },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByText(/This version of Ledger Lens asks for new permissions/)).toBeInTheDocument()
    expect(screen.getByText('Ignore this to keep Ledger Lens on the permissions you already approved.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve new permissions' })).toBeInTheDocument()
  })

  it.each([
    ['their names', ['Scout'], 'Its Bots are the ones Ledger Lens created. Bots you created are not among them.ScoutAny Bot Ledger Lens creates later is covered too.'],
    ['that there are none yet', [], 'Its Bots are the ones Ledger Lens created. Bots you created are not among them.It has not created any yet. The first one it creates is covered, and so is every later one.'],
    ['nothing when they could not be read', null, ''],
  ])('the approval for the app\'s own Bots says %s', async (_case, ownBots, text) => {
    for (const staged of [['turns.unattended.bots:fs_read'], ['bots:chat', 'turns.unattended.bots:fs_read']]) {
      getApp.mockResolvedValue(installedApp({
        manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], crewApi: ['turns.unattended:fs_read'], members: true } },
        approvedGrants: { api: [], events: [] },
        crewApiGrant: { approved: ['turns.unattended:fs_read'], staged, ownBots },
      }))
      const { unmount } = renderDetail()
      await loaded()
      // The notice names them, alone and among other permissions alike. With no list there
      // is no approval, and the button's own line is the one error.
      if (ownBots === null) expect(screen.queryByTestId('own-bot-names')).toBeNull()
      else expect(screen.getByTestId('own-bot-names').textContent).toBe(text)
      const approve = screen.getByRole('button', { name: staged.length === 1 ? 'Let its Bots skip asking' : 'Approve new permissions' })
      if (ownBots === null) {
        expect(approve).toBeDisabled()
        expect(approve).toHaveAccessibleDescription('You can approve this once the list of its Bots can be read. If you edited config.json by hand, check it for mistakes. Then restart Kiro Crew and open this page again. Ask the agent')
      } else {
        // A staged bots:chat waits for the Bot memory its line describes.
        await waitFor(() => expect(approve).toBeEnabled())
        expect(screen.queryByText(/restart Kiro Crew/)).not.toBeInTheDocument()
      }
      unmount()
    }
  })

  it.each([true, false])('asks before it approves the app\'s own Bots alone (answer: %s)', async yes => {
    const ask = stubAppConfirm(yes)
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], crewApi: ['turns.unattended:fs_read'], members: true } },
      approvedGrants: { api: [], events: [] },
      crewApiGrant: { approved: ['turns.unattended:fs_read'], staged: ['turns.unattended.bots:fs_read'], ownBots: ['Scout'] },
    }))
    renderDetail()
    await loaded()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Let its Bots skip asking' })) })
    expect(ask).toHaveBeenCalledTimes(1)
    expect(ask.mock.calls[0][0]).toMatchObject({ title: 'Let its Bots skip asking', confirmLabel: 'Let its Bots skip asking' })
    // The notice names the Bots; the question says that they stop asking and for what, then how to make them ask again.
    expect(screen.getByTestId('own-bot-names')).toHaveTextContent('Scout')
    const { body } = ask.mock.calls[0][0] as { body: string }
    expect(body).toBe('These Bots will not ask you before they use the tools below.\n• Read files on this computer\n\nTo make its Bots ask again, press “Disable” under the app’s name on this page. That turns the whole App off.')
    if (yes) await waitFor(() => expect(enableApp).toHaveBeenCalledWith('ledger-lens', false, expect.objectContaining({ crewApi: ['turns.unattended.bots:fs_read'] })))
    else expect(enableApp).not.toHaveBeenCalled()
  })

  it('does not say a new version asked when only the tools for the app\'s own Bots wait', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], crewApi: ['turns.unattended:fs_read'], members: true } },
      approvedGrants: { api: [], events: [] },
      crewApiGrant: { approved: ['turns.unattended:fs_read'], staged: ['turns.unattended.bots:fs_read'] },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByText("You already let Ledger Lens use these tools without asking in the chats it starts. This lets the Bots it creates do the same. Commands you block in Settings → Security stay blocked.")).toBeInTheDocument()
    expect(screen.queryByText(/This version of/)).not.toBeInTheDocument()
    // Its own heading, and a way to say no: ignoring it keeps the Bots asking.
    expect(screen.getByText('Let the Bots this app creates skip asking you?')).toBeInTheDocument()
    expect(screen.getByText('Ignore this to keep its Bots asking you before each of these tools, as they do now.')).toBeInTheDocument()
    expect(screen.queryByText(/Ignore this to keep Ledger Lens/)).not.toBeInTheDocument()
    expect(screen.queryByTestId('grants-reconsent-undo')).toBeNull()
    expect(screen.getByTestId('staged-crew-api')).toHaveTextContent(/^Bots this app creates: Read files on this computer without asking you$/)
    // The button says what it turns on, and nothing here speaks of Bots to tick.
    expect(screen.getByRole('button', { name: 'Let its Bots skip asking' })).toBeInTheDocument()
    // The tools come first, then what this repeats.
    expect(screen.getByTestId('staged-crew-api').compareDocumentPosition(screen.getByText(/^You already let Ledger Lens/)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Approve new permissions' })).not.toBeInTheDocument()
    expect(screen.queryByText(/Crew API scopes:/)).not.toBeInTheDocument()
  })

  it.each([
    ['only other scopes', ['bots:chat'], /^Crew API scopes: .* and the Bots you tick on its page\.$/],
    ['only other scopes, none for Bots to tick', ['artifacts:read'], /^Crew API scopes: .* reaches only what it started or made itself\.$/],
    ['both, with Bots to tick', ['bots:read', 'turns.unattended.bots:fs_read'], /^Crew API scopes: .* and the Bots you tick on its page\.$/],
    ['both, with none to tick', ['artifacts:read', 'turns.unattended.bots:fs_read'], /^Crew API scopes: .* reaches only what it started or made itself\.$/],
    ['another scope beside an approved one that reaches ticked Bots', ['bots:create'], /^Crew API scopes: .* and the Bots you tick on its page\.$/, ['bots:chat']],
  ])('keeps the general button and names the grant\'s reach: %s', async (_case, staged, heading, held: string[] = []) => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], crewApi: ['turns.unattended:fs_read'], members: true } },
      approvedGrants: { api: [], events: [] },
      crewApiGrant: { approved: ['turns.unattended:fs_read', ...held], staged },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByRole('button', { name: 'Approve new permissions' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Let its Bots/ })).not.toBeInTheDocument()
    expect(screen.getByText(heading)).toBeInTheDocument()
    expect(!!screen.queryByText('To make its Bots ask again, press “Disable” under the app’s name on this page. That turns the whole App off.')).toBe(staged.some(e => e.startsWith('turns.unattended.bots:')))
    expect(screen.getByText(/This version of Ledger Lens asks for new permissions/)).toBeInTheDocument()
  })

  it('does not say a new version asked when what an install left waits beside the own Bots\' tools', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], browser: ['view'], crewApi: ['turns.unattended:fs_read'], members: true } },
      approvedGrants: { api: [], events: [] },
      browserGrant: { approved: [], staged: ['view'], preview: false },
      crewApiGrant: { approved: ['turns.unattended:fs_read'], staged: ['turns.unattended.bots:fs_read'] },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByText('Ledger Lens asks for these permissions. They stay off until you approve them.')).toBeInTheDocument()
    expect(screen.queryByText(/This version of/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve new permissions' })).toBeInTheDocument()
  })

  it('keeps the general button when another kind of permission waits beside the own Bots\' tools', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: ['/api/memory/*'], events: [], crewApi: ['turns.unattended:fs_read'], members: true } },
      approvedGrants: { api: [], events: [] },
      crewApiGrant: { approved: ['turns.unattended:fs_read'], staged: ['turns.unattended.bots:fs_read'] },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByRole('button', { name: 'Approve new permissions' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Let its Bots/ })).not.toBeInTheDocument()
  })

  it('names the remote hosts that wait beside the own Bots\' tools, and approves both', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], hosts: true, crewApi: ['turns.unattended:fs_read'], members: true } },
      approvedGrants: { api: [], events: [] },
      hostsGrant: { approved: false, staged: true },
      crewApiGrant: { approved: ['turns.unattended:fs_read'], staged: ['turns.unattended.bots:fs_read'], ownBots: ['Scout'] },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByTestId('hosts-staged')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Let its Bots/ })).not.toBeInTheDocument()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' })) })
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith('ledger-lens', false, expect.objectContaining({ hosts: ['ownLaunches'], crewApi: ['turns.unattended.bots:fs_read'] })))
  })

  it('keeps the update wording when a new version also adds a tool', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], crewApi: ['turns.unattended:grep'], members: true } },
      approvedGrants: { api: [], events: [] },
      crewApiGrant: { approved: [], staged: ['turns.unattended:grep', 'turns.unattended.bots:grep'] },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByText(/This version of Ledger Lens asks for new permissions/)).toBeInTheDocument()
  })

  it('keeps the update wording when one waiting tool of its Bots is approved for its chats and one is new', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], crewApi: ['turns.unattended:fs_read', 'turns.unattended:grep'], members: true } },
      approvedGrants: { api: [], events: [] },
      crewApiGrant: { approved: ['turns.unattended:fs_read'], staged: ['turns.unattended:grep', 'turns.unattended.bots:fs_read', 'turns.unattended.bots:grep'] },
    }))
    renderDetail()
    await loaded()
    expect(screen.getByText(/This version of Ledger Lens asks for new permissions/)).toBeInTheDocument()
    expect(screen.queryByText(/lets the Bots it creates do the same/)).not.toBeInTheDocument()
  })

  it('lists the browser verbs an install held back, says the preview is off, and approves them', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], browser: ['view', 'act'] } },
      approvedGrants: { api: [], events: [] },
      browserGrant: { approved: ['view'], staged: ['act'], preview: false },
    }))
    renderDetail()
    await loaded()
    // Only the held-back verb waits in the notice; the card lists both and tags it.
    expect(screen.getAllByTestId('staged-browser-verb').map(n => n.textContent)).toEqual(['Open pages on that tab, and click and type there for you.'])
    expect(screen.getByTestId('staged-browser-note')).toHaveTextContent('right away, with no further prompt')
    expect(screen.getByTestId('browser-verb-act')).toHaveTextContent('not approved')
    expect(screen.getByTestId('browser-verb-view')).not.toHaveTextContent('not approved')
    expect(screen.getByTestId('browser-preview-off')).toBeInTheDocument()
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], browser: ['view', 'act'] } },
      approvedGrants: { api: [], events: [] },
      browserGrant: { approved: ['view', 'act'], staged: [], preview: false },
    }))
    fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ browser: ['act'] })))
    expect(await screen.findByText('Approved: Open pages on that tab, and click and type there for you. The app can use them now.')).toBeInTheDocument()
  })

  it('reads the App browser access switch for a row with no browser grant, such as a store row', async () => {
    const { BrowserVerbsBox } = await import('../pages/AppDetailGrantBoxes')
    const { PREVIEW_APP_BROWSER_SDK } = await import('../utils/previewFlags')
    localStorage.setItem(PREVIEW_APP_BROWSER_SDK, '1')
    const on = render(<BrowserVerbsBox declared={['view']} staged={[]} />)
    expect(screen.queryByTestId('browser-preview-off')).not.toBeInTheDocument()
    on.unmount()
    localStorage.removeItem(PREVIEW_APP_BROWSER_SDK)
    render(<BrowserVerbsBox declared={['view']} staged={[]} />)
    expect(screen.getByTestId('browser-preview-off')).toBeInTheDocument()
  })

  it('lists a held-back session reach verb and approves only that verb', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], reachableByUserSessions: ['read', 'send'] } },
      approvedGrants: { api: [], events: [] },
      userSessionReachGrant: { approved: ['read'], staged: ['send'] },
    }))
    renderDetail()
    await loaded()
    // The notice lists the held-back verb; the Permissions card lists both and marks only the held-back one.
    expect(screen.getByTestId('staged-user-session-reach')).toHaveTextContent('Your chats can send messages to the sessions this app runs.')
    const read = screen.getByTestId('user-session-reach-read')
    const send = screen.getByTestId('user-session-reach-send')
    expect(read).toHaveTextContent('Your chats can read the sessions this app runs.')
    expect(read).not.toHaveTextContent('not approved')
    expect(send).toHaveTextContent('Your chats can send messages to the sessions this app runs.')
    expect(send).toHaveTextContent('not approved')
    expect(screen.getByTestId('user-session-reach')).toHaveTextContent('reachableByUserSessions')
    fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ reachableByUserSessions: ['send'] })))
  })

  it('offers no approval on a disabled app, whose enable would switch it on', async () => {
    getApp.mockResolvedValue(installedApp({
      enabled: false,
      manifest: { displayName: 'Ledger Lens', permissions: { api: ['/api/sessions', '/api/memory'] } },
      approvedGrants: { api: ['/api/sessions'], events: [] },
    }))
    renderDetail()
    await loaded()

    expect(screen.getByText(/is off\. Turn it on, then approve these new permissions here\./)).toBeInTheDocument()
    expect(screen.queryByText(/asks for new permissions/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Ignore this to keep/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve new permissions' })).not.toBeInTheDocument()
  })

  it('shows no staged-permission notice when nothing is staged', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: { displayName: 'Ledger Lens', permissions: { api: ['/api/memory'] } },
    }))
    renderDetail()
    await loaded()

    expect(screen.queryByRole('button', { name: 'Approve new permissions' })).not.toBeInTheDocument()
  })

  it('syncs a gateway-managed app that has no update waiting', async () => {
    getApp.mockResolvedValue(installedApp())
    renderDetail()
    await loaded()

    expect(screen.queryByRole('button', { name: /^update$/i })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /sync/i }))
    await waitFor(() => expect(updateApp).toHaveBeenCalledWith(NAME))
  })

  it('says the app is disabled pending consent when an update widens the grant', async () => {
    getApp
      .mockResolvedValueOnce(installedApp())
      .mockResolvedValueOnce(installedApp({
        enabled: false,
        sessionApprovalConsentPending: true,
      }))
    // The backend left the app disabled because the new version newly asks for
    // session control; a generic "updated" toast would report success over an
    // app that just stopped running.
    updateApp.mockResolvedValue({ ok: true, notice: 'session_approval_reconsent' })
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /sync/i }))
    const notice = await screen.findByText(/stays off until you allow it to control your chats/)
    expect(notice).toHaveTextContent('Review the permission on this page before enabling it.')
    expect(screen.getByRole('button', { name: 'Enable and allow chat control' })).toBeInTheDocument()
    expect(screen.queryByText(/from the registry\./)).not.toBeInTheDocument()
    // Warn-styled, not the green success box: the text says the app is disabled.
    const box = notice.closest('[role="status"]')
    expect(box).not.toBeNull()
    expect(box?.className).toContain('bg-warn-subtle')
    expect(box?.className).not.toContain('bg-ok')
  })

  it('restores the consent warning after leaving and reopening the page', async () => {
    getApp.mockResolvedValue(installedApp({
      enabled: false,
      sessionApprovalConsentPending: true,
    }))

    renderDetail()
    await loaded()

    const notice = await screen.findByText(/stays off until you allow it to control your chats/)
    expect(notice).toHaveTextContent('Review the permission on this page before enabling it.')
    expect(notice.closest('[role="status"]')).not.toBeNull()
  })

  it('shows one calm notice on a fresh install that awaits consent and holds browsing sites', async () => {
    const sites = ['https://www.example.com/watch']
    getApp.mockResolvedValue(installedApp({
      enabled: false,
      sessionApprovalConsentPending: true,
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], sessionApproval: true, browserSites: sites } },
      approvedGrants: { api: [], events: [] },
      browserSitesGrant: { approved: [], staged: sites },
    }))
    renderDetail()
    await loaded()

    // A fresh install sets the same pending flag as a widening update, so the
    // copy holds for both: it claims nothing was "newly" added or disabled.
    const notice = screen.getByText(/stays off until you allow it to control your chats/)
    expect(screen.getAllByText(/control your chats\. Review/)).toHaveLength(1)
    expect(screen.queryByText(/newly asks|is disabled because/)).not.toBeInTheDocument()
    expect(screen.queryByText(/is off\. Turn it on/)).not.toBeInTheDocument()
    // The held-back sites are listed in the same box, not a second one.
    const box = notice.closest('[role="status"]')
    expect(box).not.toBeNull()
    expect(within(box as HTMLElement).getByTestId('staged-browser-sites')).toHaveTextContent(sites[0])
    expect(screen.getByRole('button', { name: 'Enable and allow chat control' })).toBeInTheDocument()
  })

  it('still says a disabled app is off, in first-approval words, when it holds permissions without a consent step', async () => {
    const sites = ['https://www.example.com/watch']
    getApp.mockResolvedValue(installedApp({
      enabled: false,
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], browserSites: sites } },
      approvedGrants: { api: [], events: [] },
      browserSitesGrant: { approved: [], staged: sites },
    }))
    renderDetail()
    await loaded()

    const notice = screen.getByText('Ledger Lens is off. Turn it on, then approve these permissions here.')
    expect(notice.closest('[role="status"]')).not.toBeNull()
    expect(screen.queryByText(/allow it to control your chats/)).not.toBeInTheDocument()
  })

  it('keeps "new permissions" on a disabled app once some site was approved before', async () => {
    getApp.mockResolvedValue(installedApp({ enabled: false, manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], browserSites: ['https://a.example/x', 'https://a.example/y'] } }, approvedGrants: { api: [], events: [] }, browserSitesGrant: { approved: ['https://a.example/y'], staged: ['https://a.example/x'] } }))
    renderDetail()
    await loaded()
    expect(screen.getByText('Ledger Lens is off. Turn it on, then approve these new permissions here.')).toBeInTheDocument()
  })

  it('reports a failed sync inline and lets the user dismiss it', async () => {
    getApp.mockResolvedValue(installedApp())
    updateApp.mockRejectedValue(new Error('git conflict'))
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /sync/i }))
    expect(await screen.findByText('git conflict')).toBeInTheDocument()
    // A raw backend sentence is a dead end on its own, so the card offers the
    // hand-off alongside it.
    expect(screen.getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByText('git conflict')).not.toBeInTheDocument()
  })

  it('offers the registry install path for a self-managed app with an update', async () => {
    getApp.mockResolvedValue(installedApp({ resources: 'app' }))
    listRegistry.mockResolvedValue({
      apps: [registryRow({ installed: true, updateAvailable: true })],
      serverPlatform: { os: 'linux', arch: 'arm64' },
    })
    renderDetail()
    await loaded()

    expect(screen.getByText('Self-managed')).toBeInTheDocument()
    expect(screen.getByText('Installed (v1.0.0)')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /^update$/i }))
    await waitFor(() => expect(installFromRegistryStream).toHaveBeenCalled())
  })

  it('a locked built-in offers enable with the desktop requirement and no uninstall', async () => {
    getApp.mockResolvedValue(installedApp({
      origin: 'builtin',
      lifecycle: 'locked',
      enabled: false,
      manifest: {
        displayName: 'Ledger Lens',
        description: 'Reads your books and explains them.',
        platform: { requiresDesktopApp: true },
      },
    }))
    renderDetail()
    await loaded()

    expect(screen.getByText('Built-in')).toBeInTheDocument()
    expect(screen.getByText('Built-in · kirocrew')).toBeInTheDocument()
    expect(screen.getByText('Disabled')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /enable/i })).toBeInTheDocument()
    // Stated in text, not only in a hover title: a tooltip is unreachable by
    // touch or keyboard, and this page is where the decision happens.
    expect(screen.getByText(/the app's own window needs the Kiro Crew desktop app/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /uninstall/i })).not.toBeInTheDocument()
  })

  // --- Uninstall confirmation ---------------------------------------------

  /** Open the uninstall dialog on a gateway-managed installed app. */
  async function openUninstall() {
    getApp.mockResolvedValue(installedApp())
    renderDetail()
    await loaded()
    fireEvent.click(screen.getByRole('button', { name: /uninstall/i }))
    return screen.findByRole('dialog', { name: /confirm uninstall/i })
  }

  it('titles the uninstall dialog as one sentence with the quoted app name', async () => {
    const box = await openUninstall()
    expect(within(box).getByText('Uninstall “Ledger Lens”?')).toBeInTheDocument()
  })

  it('words the uninstall dialog title in German with the name first', async () => {
    await act(async () => { await i18next.changeLanguage('de') })
    try {
      getApp.mockResolvedValue(installedApp())
      renderDetail()
      await loaded()
      fireEvent.click(screen.getByRole('button', { name: 'Deinstallieren' }))
      const box = await screen.findByRole('dialog')
      expect(within(box).getByText('„Ledger Lens“ deinstallieren?')).toBeInTheDocument()
    } finally {
      await act(async () => { await i18next.changeLanguage('en') })
    }
  })

  it('keeps app data by default and cancels without calling the API', async () => {
    const box = await openUninstall()

    const keep = within(box).getByRole('checkbox', { name: /keep app data/i })
    expect(keep).toBeChecked()

    fireEvent.click(within(box).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /confirm uninstall/i })).not.toBeInTheDocument())
    expect(uninstallApp).not.toHaveBeenCalled()
  })

  it('passes the keep-data choice through and returns to the list', async () => {
    uninstallApp.mockResolvedValue({ ok: true, uninstall_log: 'removed 3 files' })
    const box = await openUninstall()

    fireEvent.click(within(box).getByRole('checkbox', { name: /keep app data/i }))
    fireEvent.click(within(box).getByRole('button', { name: 'Uninstall' }))

    await waitFor(() => expect(uninstallApp).toHaveBeenCalledWith(NAME, false))
    expect(await screen.findByText('apps list')).toBeInTheDocument()
  })

  it('keeps the data when the checkbox is left alone', async () => {
    const box = await openUninstall()

    fireEvent.click(within(box).getByRole('button', { name: 'Uninstall' }))
    await waitFor(() => expect(uninstallApp).toHaveBeenCalledWith(NAME, true))
  })

  it('focuses the uninstall dialog once, so ticking Keep data keeps focus on the checkbox', async () => {
    const box = await openUninstall()
    // Focus moves to the dialog's first control (the shared dialog contract).
    expect(document.activeElement).toBe(within(box).getByRole('checkbox', { name: /keep app data/i }))

    // A re-render (here the checkbox's own state change) must not pull focus
    // back to the dialog box: the user's Tab position would reset each time.
    const keep = within(box).getByRole('checkbox', { name: /keep app data/i })
    keep.focus()
    fireEvent.click(keep)
    expect(keep).not.toBeChecked()
    expect(document.activeElement).toBe(keep)
  })

  it('keeps Tab inside the uninstall dialog and returns focus on close', async () => {
    getApp.mockResolvedValue(installedApp())
    renderDetail()
    await loaded()
    const opener = screen.getByRole('button', { name: /uninstall/i })
    // A real click focuses the button; fireEvent.click does not.
    opener.focus()
    fireEvent.click(opener)
    const box = await screen.findByRole('dialog', { name: /confirm uninstall/i })
    const keep = within(box).getByRole('checkbox', { name: /keep app data/i })
    const confirm = within(box).getByRole('button', { name: /^uninstall$/i })

    confirm.focus()
    fireEvent.keyDown(confirm, { key: 'Tab' })
    expect(document.activeElement).toBe(keep)
    fireEvent.keyDown(keep, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(confirm)

    fireEvent.keyDown(confirm, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /confirm uninstall/i })).not.toBeInTheDocument())
    expect(document.activeElement).toBe(opener)
  })

  it('dismisses the uninstall dialog on Escape', async () => {
    const box = await openUninstall()

    fireEvent.keyDown(box, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: /confirm uninstall/i })).not.toBeInTheDocument())
  })

  it('closes the dialog and reports a failed uninstall', async () => {
    uninstallApp.mockRejectedValue(new Error('app is busy'))
    const box = await openUninstall()

    fireEvent.click(within(box).getByRole('button', { name: 'Uninstall' }))
    expect(await screen.findByText('app is busy')).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: /confirm uninstall/i })).not.toBeInTheDocument()
  })

  // --- Info grid ----------------------------------------------------------

  it('renders features, permissions, MCP servers, tags, resources and details', async () => {
    getApp.mockResolvedValue(installedApp({
      manifest: {
        displayName: 'Ledger Lens',
        description: 'Reads your books and explains them.',
        author: 'zezhexu',
        minKiroCrewVersion: '0.2.0',
        highlights: ['Explains a balance sheet', 'Flags odd entries'],
        tags: ['finance', 'reporting'],
        agents: ['agents/auditor.json', 'agents/scribe.json'],
        skills: ['skills/ledger-read/SKILL.md'],
        crons: [{ name: 'nightly-close' }],
        permissions: {
          api: ['GET /api/ledger'],
          events: ['ledger.updated'],
          mcpTools: ['ledger_query'],
          storage: true,
          cron: true,
          network: true,
          memory: 'read',
          sessionApproval: true,
        },
        mcpServers: {
          ledgerd: {
            url: 'http://127.0.0.1:9911/mcp',
            command: 'uvx ledgerd',
            autoApprove: ['ledger_read_only'],
          },
        },
      },
    }))
    listRegistry.mockResolvedValue({
      apps: [registryRow({ installed: true, repo: 'https://example.invalid/ledger-lens' })],
      serverPlatform: { os: 'linux', arch: 'arm64' },
    })
    renderDetail()
    await loaded()

    expect(screen.getByText('Features')).toBeInTheDocument()
    expect(screen.getByText('Explains a balance sheet')).toBeInTheDocument()

    expect(screen.getByText('Permissions')).toBeInTheDocument()
    expect(screen.getByText('API Access')).toBeInTheDocument()
    expect(screen.getByText('GET /api/ledger')).toBeInTheDocument()
    expect(screen.getByText('WebSocket Events')).toBeInTheDocument()
    expect(screen.getByText('ledger.updated')).toBeInTheDocument()
    expect(screen.getByText('MCP Tools')).toBeInTheDocument()
    expect(screen.getByText('ledger_query')).toBeInTheDocument()
    expect(screen.getByText('Keep data of its own')).toBeInTheDocument()
    expect(screen.getByText('Run on a schedule')).toBeInTheDocument()
    expect(screen.getByText('Use the network')).toBeInTheDocument()
    expect(screen.getByText(/Memory:/)).toBeInTheDocument()
    expect(screen.getByText(/Can send messages and choose response options in your chats/)).toBeInTheDocument()
    expect(screen.getByText('Chat approval modes it can set')).toBeInTheDocument()
    // Each mode carries the picker's gloss, so "Trust" here cannot be read as
    // the consent verb.
    expect(screen.getByText(/It usually asks before making changes/)).toBeInTheDocument()
    expect(screen.getByText('sessionApproval')).toBeInTheDocument()
    expect(screen.getByText('Normal')).toBeInTheDocument()
    expect(screen.getByText('Reads')).toBeInTheDocument()
    expect(screen.getByText('Trust (chat mode)')).toBeInTheDocument()
    // YOLO is process-global and dashboard-only, so it is not offered to apps.
    expect(screen.queryByText('YOLO')).toBeNull()

    expect(screen.getByText('MCP Servers')).toBeInTheDocument()
    expect(screen.getByText('ledgerd')).toBeInTheDocument()
    expect(screen.getByText('http://127.0.0.1:9911/mcp')).toBeInTheDocument()
    expect(screen.getByText('uvx ledgerd')).toBeInTheDocument()
    expect(screen.getByText('ledger_read_only')).toBeInTheDocument()

    expect(screen.getByText('Tags')).toBeInTheDocument()
    expect(screen.getByText('finance')).toBeInTheDocument()

    expect(screen.getByText('Resources')).toBeInTheDocument()
    // Agent paths are shown as bare stems, not manifest paths.
    expect(screen.getByText('auditor, scribe')).toBeInTheDocument()
    expect(screen.getByText('SKILL.md')).toBeInTheDocument()
    expect(screen.getByText('nightly-close')).toBeInTheDocument()

    expect(screen.getByText('Details')).toBeInTheDocument()
    expect(screen.getByText(/https:\/\/example\.invalid\/ledger-lens/)).toBeInTheDocument()
    expect(screen.getByText(/2026/)).toBeInTheDocument()
    expect(screen.getByText(/Origin:/)).toBeInTheDocument()
    expect(screen.getByText(/Min Kiro Crew: v0\.2\.0/)).toBeInTheDocument()
  })

  it('shows the platform list for a registry app and no resources card', async () => {
    listRegistry.mockResolvedValue({
      apps: [registryRow({ platform: { os: ['darwin', 'linux'] } })],
      serverPlatform: { os: 'darwin', arch: 'arm64' },
    })
    renderDetail()
    await loaded()

    expect(screen.getByText(/darwin, linux/)).toBeInTheDocument()
    expect(screen.queryByText('Resources')).not.toBeInTheDocument()
    expect(screen.queryByText('Permissions')).not.toBeInTheDocument()
  })

  it('links back to the apps list from the page header', async () => {
    getApp.mockResolvedValue(installedApp())
    renderDetail()
    await loaded()

    fireEvent.click(screen.getByRole('button', { name: /back to apps/i }))
    expect(await screen.findByText('apps list')).toBeInTheDocument()
  })
})

// The Details rows are each one catalog sentence, and the origin, resources
// and lifecycle values are shown as words, not as the raw record values.
describe('AppDetailPage — Details rows in other languages', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    system.mockResolvedValue({ hostname: '' })
    listRegistry.mockResolvedValue({ apps: [], serverPlatform: { os: 'darwin', arch: 'arm64' } })
  })
  afterEach(async () => { await act(async () => { await i18next.changeLanguage('en') }) })

  it('names the origin and lifecycle in English words', async () => {
    getApp.mockResolvedValue(installedApp({ origin: 'builtin', lifecycle: 'locked' }))
    renderDetail()
    await loaded()

    expect(screen.getByText('Origin: Built-in | Resources: Gateway | Lifecycle: Locked')).toBeInTheDocument()
  })

  it('words the rows in German with no English record values', async () => {
    await act(async () => { await i18next.changeLanguage('de') })
    getApp.mockResolvedValue(installedApp({ origin: 'builtin', lifecycle: 'locked' }))
    renderDetail()
    await loaded()

    expect(screen.getByText('Ursprung: Integriert | Ressourcen: Gateway | Lebenszyklus: Gesperrt')).toBeInTheDocument()
    expect(screen.queryByText(/builtin|locked/)).toBeNull()
  })

  it('lists installed resources with the Japanese list mark, not an English comma', async () => {
    await act(async () => { await i18next.changeLanguage('ja') })
    getApp.mockResolvedValue(installedApp({
      manifest: {
        displayName: 'Ledger Lens',
        description: 'Reads your books and explains them.',
        agents: ['agents/auditor.json', 'agents/scribe.json'],
        skills: ['skills/ledger-read/SKILL.md', 'skills/ledger-write/NOTES.md'],
        crons: [{ name: 'nightly-close' }, { name: 'weekly-sum' }],
      },
    }))
    renderDetail()
    await loaded()

    expect(screen.getByText('auditor、scribe')).toBeInTheDocument()
    expect(screen.getByText('SKILL.md、NOTES.md')).toBeInTheDocument()
    expect(screen.getByText('nightly-close、weekly-sum')).toBeInTheDocument()
    expect(screen.queryByText('auditor, scribe')).toBeNull()
  })

  it('lists a registry app platforms with the Japanese list mark', async () => {
    await act(async () => { await i18next.changeLanguage('ja') })
    getApp.mockResolvedValue(null)
    listRegistry.mockResolvedValue({
      apps: [registryRow({ platform: { os: ['darwin', 'linux'] } })],
      serverPlatform: { os: 'darwin', arch: 'arm64' },
    })
    renderDetail()
    await loaded()

    expect(screen.getByText(/darwin、linux/)).toBeInTheDocument()
    expect(screen.queryByText(/darwin, linux/)).toBeNull()
  })

  it('shows a value it has no word for as it is', async () => {
    getApp.mockResolvedValue(installedApp({ origin: 'mirror', resources: 'app', lifecycle: 'app' }))
    renderDetail()
    await loaded()

    expect(screen.getByText('Origin: mirror | Resources: App | Lifecycle: App')).toBeInTheDocument()
  })
})

// The memory permission row is one catalog sentence per manifest value, not a
// translated label glued to the raw `permissions.memory` value.
describe('AppDetailPage — memory permission row', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    system.mockResolvedValue({ hostname: '' })
    listRegistry.mockResolvedValue({ apps: [], serverPlatform: { os: 'darwin', arch: 'arm64' } })
  })
  afterEach(async () => { await act(async () => { await i18next.changeLanguage('en') }) })

  const withMemory = (memory: boolean | string) => installedApp({
    manifest: {
      displayName: 'Ledger Lens',
      description: 'Reads your books and explains them.',
      permissions: { storage: true, memory },
    },
  })

  it.each([
    ['app-scoped', 'Memory: app-scoped'],
    ['shared', 'Memory: shared'],
    [true, 'Memory: yes'],
    ['True', 'Memory: yes'],
    ['read', 'Memory: read'],
  ] as const)('words memory %s as one sentence', async (memory, text) => {
    getApp.mockResolvedValue(withMemory(memory))
    renderDetail()
    await loaded()

    expect(screen.getByText(text)).toBeInTheDocument()
  })

  it('words the memory row in German with no English value', async () => {
    await act(async () => { await i18next.changeLanguage('de') })
    getApp.mockResolvedValue(withMemory('app-scoped'))
    renderDetail()
    await loaded()

    expect(screen.getByText('Gedächtnis: nur für diese App')).toBeInTheDocument()
    expect(screen.queryByText(/app-scoped/)).toBeNull()
  })
})
