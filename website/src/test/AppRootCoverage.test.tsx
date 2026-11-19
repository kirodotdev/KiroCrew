/**
 * Coverage for the App shell surfaces that no other App.*.test.tsx reaches:
 *
 * - the version-change changelog gate (`mc-last-version` diffing + section
 *   filtering) and the changelog modal's own controls
 * - `handleUpdate` (success + both error-shapes) and the `UpdateOverlay`
 *   progress/failed/stuck states it mounts
 * - the header capsule's resource-posture segment and the system-metrics
 *   segment's error / no-totals branches
 * - the Kiro credits modal with a bonus pool and a signed-in identity
 * - the notification popover's pointer-outside and route-change dismissals
 * - the old /developer route and the Electron native-menu bridges
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { namedCeiling } from './namedCeiling'
import { LAZY_ROUTE_CHUNK } from './lazyRouteChunk'
import { setUpdateProgress, sseConnected, sseDisconnected } from '../store/dashboardSlice'

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => <div data-testid="logs-page">LogsPage</div> }))
vi.mock('../pages/DeveloperPage', () => ({ default: () => <div data-testid="developer-page">DeveloperPage</div> }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
vi.mock('../pages/CapabilitiesPage', () => ({ default: () => null }))
vi.mock('../pages/NotificationsPage', () => ({ default: () => null }))
vi.mock('../pages/SchedulePage', () => ({ default: () => null }))
// The real hook marks the gateway connected when its socket opens; this stub's
// socket opens on mount, since a status reply alone never reads as online.
vi.mock('../hooks/useWebSocket', async () => {
  const { useEffect } = await import('react')
  const { useDispatch } = await import('react-redux')
  const { sseConnected } = await import('../store/dashboardSlice')
  return {
    useWebSocket: () => {
      const dispatch = useDispatch()
      useEffect(() => { dispatch(sseConnected()) }, [dispatch])
      return { subscribeLogs: () => {} }
    },
  }
})
vi.mock('../hooks/useAgents', () => ({ useAgents: vi.fn(() => ({ agents: [{ name: 'kirocrew' }], defaultAgent: 'kirocrew' })) }))
vi.mock('../providers/context', () => ({ useProvider: () => ({ id: 'acp' }) }))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [] }),
    status: vi.fn().mockResolvedValue({}),
    sessionsUsage: vi.fn().mockResolvedValue({ usage: { available: false } }),
    listApps: vi.fn().mockResolvedValue([]),
    system: vi.fn().mockResolvedValue({}),
    themes: vi.fn().mockResolvedValue({ themes: [] }),
    themeBoot: vi.fn().mockResolvedValue({ mode: '', color: '', onboarded: true, import_onboarded: true }),
    updateThemeConfig: vi.fn().mockResolvedValue({}),
    listInstances: vi.fn().mockResolvedValue({ instances: [], warm_set_cap: 5 }),
    patchConfig: vi.fn().mockResolvedValue({}),
    chatSlotAgent: vi.fn().mockResolvedValue({}),
    // The left dock reads the roster; an empty one keeps its notice out of these frames.
    members: vi.fn().mockResolvedValue({ members: [] }),
    chatSlotReasoningEffort: vi.fn().mockResolvedValue({}),
    chatSlotModel: vi.fn().mockResolvedValue({}),
    chatMode: vi.fn().mockResolvedValue({}),
    changelog: vi.fn().mockResolvedValue({ content: '' }),
    applyUpdate: vi.fn().mockResolvedValue({}),
    cancelUpdate: vi.fn().mockResolvedValue({}),
    setAutoUpdate: vi.fn().mockResolvedValue({}),
    kirocrewConfig: vi.fn().mockResolvedValue({ auto_update: true }),
  },
  isAuthBannerShown: vi.fn(() => false),
  ApiError: class ApiError extends Error {},
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: query === '(prefers-color-scheme: dark)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })),
})

globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as typeof ResizeObserver

import App from '../App'
import { api } from '../api/client'
import { MORE_BELOW_MASK } from '../components/ModelEffortDropdown'
import { QUIET_RECONNECT_GRACE_MS } from '../utils/reconnectBackoff'
import { WAIT_GAME_DELAY_MS } from '../components/laundry/WaitGame'

/** Status payload the shell diffs `mc-last-version` against. */
// `update_can_apply` is what licenses the in-app "Update Now" path: availability
// says a newer build EXISTS, capability says this install can replace its own
// bytes from here. Only a git checkout can (`POST /api/update` is fetch + reset),
// and these suites drive exactly that path — a wheel or desktop install is offered
// the installer command instead, covered by App.changelogModalApply.test.tsx.
const STATUS = {
  uptime: '1h', sessions: 0, messages: 0, version: '0.4.0',
  update_available: true, update_can_apply: true,
}

/** A two-release changelog: only the 0.4.0 section is newer than 0.3.0. */
const CHANGELOG = '## [0.4.0]\n- adds the resource capsule\n\n## [0.3.0]\n- older entry line\n'

type ElectronBridge = {
  setDevMode?: (v: boolean) => void
  onNavigate?: (cb: (path: string) => void) => () => void
  onFullScreenChanged?: (cb: (fs: boolean) => void) => () => void
  setBadgeCount?: (n: number) => void
}
const setElectronBridge = (bridge: ElectronBridge | undefined) => {
  ;(window as Window & { electronAPI?: ElectronBridge }).electronAPI = bridge
}

/** Mark first run complete so no onboarding chapter covers the shell. */
function completeFirstRun() {
  localStorage.setItem('mc-onboarded', '1')
  localStorage.setItem('mc-import-onboarded', '1')
  localStorage.setItem('mc-privacy-acked', '1')
}

beforeEach(() => {
  localStorage.clear()
  completeFirstRun()
  setElectronBridge(undefined)
  vi.mocked(api.status).mockResolvedValue(STATUS as never)
  vi.mocked(api.changelog).mockResolvedValue({ content: CHANGELOG } as never)
  vi.mocked(api.applyUpdate).mockResolvedValue({} as never)
  vi.mocked(api.cancelUpdate).mockResolvedValue({} as never)
  vi.mocked(api.setAutoUpdate).mockResolvedValue({} as never)
  vi.mocked(api.kirocrewConfig).mockResolvedValue({ auto_update: true } as never)
  vi.mocked(api.system).mockResolvedValue({ mem_used_gb: 4, mem_total_gb: 16, cpu_pct: 25, disk_total_gb: 100, disk_free_gb: 60 } as never)
  vi.mocked(api.sessionsUsage).mockResolvedValue({ usage: { available: false } } as never)
})

afterEach(() => {
  vi.useRealTimers()
  setElectronBridge(undefined)
})

/** Render at /chat with a version the shell will treat as newly installed. */
function renderShell(route = '/chat') {
  localStorage.setItem('mc-last-version', '0.3.0')
  return renderWithProviders(<App />, { route })
}

const changelogDialog = () => screen.findByRole('dialog', { name: 'Changelog' })

describe('baseline probe', () => {
  it('renders the shell', async () => {
    localStorage.setItem('mc-last-version', '0.4.0')
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    expect(screen.getByTestId('dashboard-shell')).toBeInTheDocument()
    // Chain: the shell's mount-time queries (status, system, kiro-usage, apps, ...) each answer and re-render App.
    await waitFor(() => expect(queryClient.isFetching()).toBe(0), namedCeiling('SHELL_QUERIES_SETTLED', 5000))
  })
})

describe('App — version-change changelog gate', () => {
  it('shows only the sections newer than the last seen version', async () => {
    renderShell()
    const dialog = await changelogDialog()
    expect(within(dialog).getByText("What's new")).toBeInTheDocument()
    expect(within(dialog).getByText(/adds the resource capsule/)).toBeInTheDocument()
    expect(within(dialog).queryByText(/older entry line/)).toBeNull()
    // The seen-version baseline advances even though the modal is still open.
    await waitFor(() => expect(localStorage.getItem('mc-last-version')).toBe('0.4.0'))
  })

  it('closes the changelog from its close button', async () => {
    renderShell()
    const dialog = await changelogDialog()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Close' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Changelog' })).toBeNull())
  })

  it('shows nothing when the running build is ahead of every section', async () => {
    // The reported bug. `main` is bumped a minor ahead of the released line and
    // a release's notes are written when it ships, so between releases the
    // newest section in the file is OLDER than the running build: a 0.6.0 build
    // opened a modal titled `v0.6.0` whose body was headed `[0.4.0]` and offered
    // to update to it. There is nothing to say here, so nothing is said.
    vi.mocked(api.status).mockResolvedValue({ ...STATUS, version: '0.6.0' } as never)
    localStorage.setItem('mc-last-version', '0.5.0')
    renderWithProviders(<App />, { route: '/chat' })

    await screen.findByTestId('dashboard-shell')
    // The baseline still advances, so the check does not re-run every load.
    await waitFor(() => expect(localStorage.getItem('mc-last-version')).toBe('0.6.0'))
    expect(screen.queryByRole('dialog', { name: 'Changelog' })).toBeNull()
  })

  it('keeps an unversioned heading out of the section above it', async () => {
    // Any level-2 heading ends the preceding section, matching the renderer.
    // Keying only on `## [` left this body inside 0.4.0's notes.
    vi.mocked(api.changelog).mockResolvedValue({
      content: '## [0.4.0]\n- adds the resource capsule\n\n## Notes\n- housekeeping prose\n',
    } as never)
    renderShell()

    const dialog = await changelogDialog()
    expect(within(dialog).getByText(/adds the resource capsule/)).toBeInTheDocument()
    expect(within(dialog).queryByText(/housekeeping prose/)).toBeNull()
  })

  it('delivers the notes when no further update is pending', async () => {
    // The state right after a successful update is "current", and the body used
    // to be gated on an update being available -- so the one moment the modal
    // exists for replaced its notes with "You're on the latest version".
    vi.mocked(api.status).mockResolvedValue({
      ...STATUS, update_available: false, update_can_apply: false,
    } as never)
    renderShell()

    const dialog = await changelogDialog()
    expect(within(dialog).getByText(/adds the resource capsule/)).toBeInTheDocument()
    expect(within(dialog).getByText("You're on the latest version")).toBeInTheDocument()
    expect(within(dialog).queryByRole('button', { name: 'Update when I restart' })).toBeNull()
  })
})

describe('App — changelog modal controls', () => {
  it('persists the auto-update preference from the changelog switch', async () => {
    renderShell()
    const dialog = await changelogDialog()
    const toggle = await within(dialog).findByRole('switch', { name: 'Update the gateway automatically' })
    // Held until the saved value has been read.
    await waitFor(() => expect(toggle).not.toHaveAttribute('aria-disabled'))
    expect(toggle.getAttribute('aria-checked')).toBe('true')

    // The gateway now holds what it was sent, as the re-read after the save shows.
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ auto_update: false } as never)
    fireEvent.click(toggle)
    await waitFor(() => expect(api.setAutoUpdate).toHaveBeenCalledWith(false))
    await waitFor(() => expect(toggle.getAttribute('aria-checked')).toBe('false'))
  })
})

/** Open the changelog and click Update when I restart (it arms; nothing installs now). */
async function startUpdate(route = '/chat') {
  const rendered = renderShell(route)
  const dialog = await changelogDialog()
  // applyUpdate's failure lands in App a few microtasks after the click: keep it inside the act.
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Update when I restart' })) })
  return rendered
}

/** Open the overlay the way a running apply does: the click's POST stays pending. */
async function startProgress(route = '/chat') {
  vi.mocked(api.applyUpdate).mockReturnValueOnce(new Promise(() => {}) as never)
  return startUpdate(route)
}

describe('App — applying an update', () => {
  it('arms the update, closes the changelog and shows no progress overlay', async () => {
    await startUpdate()
    await waitFor(() => expect(api.applyUpdate).toHaveBeenCalled())
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Changelog' })).toBeNull())
    // Nothing installs or restarts now, so there is no overlay to wait behind.
    expect(screen.queryByText('Updating Kiro Crew…')).toBeNull()
  })

  it('surfaces the server-supplied reason when applying fails', async () => {
    vi.mocked(api.applyUpdate).mockRejectedValueOnce(new Error(JSON.stringify({ error: 'gateway is mid-restart' })))
    await startUpdate()

    const dialog = await screen.findByRole('dialog', { name: 'Update error' })
    expect(within(dialog).getByText('Update Failed')).toBeInTheDocument()
    expect(within(dialog).getByText('gateway is mid-restart')).toBeInTheDocument()
    // The overlay is not mounted: the apply never started.
    expect(screen.queryByText('Updating Kiro Crew…')).toBeNull()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Dismiss' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Update error' })).toBeNull())
  })

  it('keeps focus inside the failure dialog and dismisses it on Escape', async () => {
    vi.mocked(api.applyUpdate).mockRejectedValueOnce(new Error('no space left on device'))
    await startUpdate()

    const dialog = await screen.findByRole('dialog', { name: 'Update error' })
    // Focus moves in once the dialog's effects have run.
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true))
    // The agent hand-off stays beside Dismiss.
    const ask = within(dialog).getByRole('button', { name: /ask the agent/i })
    const dismiss = within(dialog).getByRole('button', { name: 'Dismiss' })
    dismiss.focus()
    fireEvent.keyDown(dismiss, { key: 'Tab' })
    expect(document.activeElement).toBe(ask)
    fireEvent.keyDown(ask, { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(dismiss)

    // A page shortcut typed inside the dialog stays inside it.
    const pageKeys = vi.fn()
    window.addEventListener('keydown', pageKeys)
    try {
      fireEvent.keyDown(dismiss, { key: 'k', ctrlKey: true })
      expect(pageKeys).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('keydown', pageKeys)
    }

    fireEvent.keyDown(dismiss, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Update error' })).toBeNull())
  })

  it('falls back to the raw failure text when it is not a JSON body', async () => {
    vi.mocked(api.applyUpdate).mockRejectedValueOnce(new Error('no space left on device'))
    await startUpdate()
    const dialog = await screen.findByRole('dialog', { name: 'Update error' })
    expect(within(dialog).getByText('no space left on device')).toBeInTheDocument()
  })
})

describe('App — update progress overlay', () => {
  it('marks earlier steps done and times the active one', async () => {
    const { store } = await startProgress()
    await screen.findByText('Updating Kiro Crew…')

    act(() => { store.dispatch(setUpdateProgress({ step: 'building', detail: 'compiling the wheel' })) })

    expect(screen.getByText('compiling the wheel')).toBeInTheDocument()
    // Every step label is listed; the two before "building" have completed.
    expect(screen.getByText('Pulling latest changes')).toBeInTheDocument()
    expect(screen.getByText('Rebuilding package')).toBeInTheDocument()
    expect(screen.getByText('Restarting gateway')).toBeInTheDocument()
    expect(screen.getByText('0s')).toBeInTheDocument()
  })

  it('names the restart when the socket drops mid-update', async () => {
    // The restart step kills the socket BY DESIGN (the gateway execs itself)
    // and progress events stop with it. Before this state existed the overlay
    // froze on the last step with its idle waiting copy — indistinguishable
    // from a hang. Disconnected-while-updating must say the gateway is
    // restarting and that reconnection is in progress.
    const { store } = await startProgress()
    await screen.findByText('Updating Kiro Crew…')

    await act(async () => { store.dispatch(setUpdateProgress({ step: 'restarting', detail: 'Restarting server…' })) })
    expect(screen.getByText('Page will reconnect when ready…')).toBeInTheDocument()

    await act(async () => { store.dispatch(sseDisconnected()) })
    const note = screen.getByTestId('update-reconnecting')
    expect(note.textContent).toContain('Gateway is restarting — reconnecting…')
    // The idle copy stands down: both lines together would say "waiting" and
    // "dialing" about the same moment.
    expect(screen.queryByText('Page will reconnect when ready…')).toBeNull()
    // The restart wait offers the laundry game below its line (after 30 s, or on Space); the line stays.
    act(() => { document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true, cancelable: true })) })
    expect(screen.getByTestId('wait-game')).toBeInTheDocument()
    expect(screen.getByTestId('update-reconnecting')).toBeInTheDocument()

    // Reconnected (the gateway is back, the reload latch takes it from here):
    // the transient line yields back to the idle copy, and the game goes with it.
    await act(async () => { store.dispatch(sseConnected()) })
    expect(screen.queryByTestId('update-reconnecting')).toBeNull()
    expect(screen.queryByTestId('wait-game')).toBeNull()
    expect(screen.getByText('Page will reconnect when ready…')).toBeInTheDocument()
  })

  it('is a modal: focus stays inside and keys do not reach the page shortcuts behind it', async () => {
    await startProgress()
    const overlay = await screen.findByRole('dialog', { name: 'Updating Kiro Crew…' })
    expect(overlay).toHaveAttribute('aria-modal', 'true')
    expect(overlay.contains(document.activeElement)).toBe(true)
    const pageKeys = vi.fn()
    window.addEventListener('keydown', pageKeys)
    act(() => { document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: ',', metaKey: true, bubbles: true, cancelable: true })) })
    window.removeEventListener('keydown', pageKeys)
    expect(pageKeys).not.toHaveBeenCalled()
    // With no focus stop inside it yet, Tab stays put rather than walking onto the shell.
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    act(() => { document.activeElement!.dispatchEvent(tab) })
    expect(tab.defaultPrevented).toBe(true)
  })

  it('swallows Escape too: the overlay has no Escape action, so Escape must not reach the page behind it', async () => {
    await startProgress()
    await screen.findByRole('dialog', { name: 'Updating Kiro Crew…' })
    const pageKeys = vi.fn()
    window.addEventListener('keydown', pageKeys)
    try {
      act(() => { document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })) })
      expect(pageKeys).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('keydown', pageKeys)
    }
  })

  it('pin: once the overlay has a focus stop, Tab is left to the focus trap', async () => {
    const { store } = await startProgress()
    const overlay = await screen.findByRole('dialog', { name: 'Updating Kiro Crew…' })
    act(() => { store.dispatch(setUpdateProgress({ step: 'failed', detail: 'boom' })) })
    const [first] = within(overlay).getAllByRole('button')
    first.focus()
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    act(() => { first.dispatchEvent(tab) })
    expect(tab.defaultPrevented).toBe(false)
  })

  it('holds the update-found prompt while the overlay is up, so focus returns to the prompt, not the page behind', async () => {
    vi.mocked(api.status).mockResolvedValue({ ...STATUS, update_latest_version: '0.4.1' } as never)
    let finish!: () => void
    vi.mocked(api.applyUpdate).mockReturnValueOnce(new Promise<never>(r => { finish = r as () => void }) as never)
    const behind = document.createElement('button')
    behind.textContent = 'behind'
    document.body.appendChild(behind)
    try {
      behind.focus()
      await startUpdate()
      const overlay = await screen.findByRole('dialog', { name: 'Updating Kiro Crew…' })
      await waitFor(() => expect(overlay.contains(document.activeElement)).toBe(true))
      await act(async () => { finish() })
      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Updating Kiro Crew…' })).toBeNull())
      // Chain: the lazy UpdateFoundModal import resolves, then its mc-config-update-nudge query answers and it opens.
      const prompt = await screen.findByRole('dialog', {}, namedCeiling('UPDATE_PROMPT_READY', 5000))
      await waitFor(() => expect(prompt.contains(document.activeElement)).toBe(true))
    } finally {
      behind.remove()
    }
  })

  it('a container below the minimum version gets its prompt, though it reports no update', async () => {
    // The lazy prompt mounted on `update_available` alone, which a container
    // never sets, so its prompt never reached the page of a real dashboard.
    const pull = 'docker pull ghcr.io/kirodotdev/kirocrew:0.4.1'
    vi.mocked(api.status).mockResolvedValue({
      ...STATUS, update_available: null, update_can_apply: false, update_managed_by: 'container',
      update_required: true, update_min_version: '0.4.1', update_required_by_policy: true,
      update_image_version: '0.4.1', update_image_command: pull,
    } as never)
    localStorage.setItem('mc-last-version', '0.4.0')
    renderWithProviders(<App />, { route: '/chat' })
    // Chain: the status answers, the lazy UpdateFoundModal import resolves, and it opens without a verdict record.
    const prompt = await screen.findByRole('dialog', { name: 'Update required' }, namedCeiling('IMAGE_PROMPT_READY', 5000))
    expect(within(prompt).getByText(pull)).toBeInTheDocument()
  })

  it('keeps the required container prompt exclusive when a desktop download finishes', async () => {
    const pull = 'docker pull ghcr.io/kirodotdev/kirocrew:0.4.1'
    vi.mocked(api.status).mockResolvedValue({
      ...STATUS, update_available: null, update_can_apply: false, update_managed_by: 'container',
      update_required: true, update_min_version: '0.4.1', update_required_by_policy: true,
      update_image_version: '0.4.1', update_image_command: pull,
    } as never)
    const onState = vi.fn<(cb: (state: UpdateState) => void) => () => void>(() => () => {})
    const previousBridge = window.updateAPI
    ;(window as unknown as { updateAPI?: unknown }).updateAPI = {
      onState, getInfo: async () => ({ channel: 'stable', autoDownload: true }),
      armsOnQuit: true, install: vi.fn(),
    }
    localStorage.setItem('mc-last-version', '0.4.0')
    const { unmount, queryClient } = renderWithProviders(<App />, { route: '/chat' })
    try {
      // Chain: status arrives, then the lazy container prompt mounts.
      const prompt = await screen.findByRole('dialog', { name: 'Update required' }, namedCeiling('IMAGE_PROMPT_READY', 5000))
      // The desktop feed can finish a build still below the connected container's floor.
      await act(async () => { onState.mock.calls[0][0]({ state: 'downloaded', version: '0.4.0' }) })
      await waitFor(() => expect(queryClient.isFetching()).toBe(0), namedCeiling('SHELL_QUERIES_SETTLED', 5000))
      expect(queryClient.getQueryData(['update-state'])).toEqual({ state: 'downloaded', version: '0.4.0' })
      expect(screen.getAllByRole('dialog', { hidden: true })).toEqual([prompt])
      expect(within(prompt).getByText(pull)).toBeInTheDocument()
      expect(screen.queryByRole('dialog', { name: 'Update ready', hidden: true })).toBeNull()
      expect(prompt.contains(document.activeElement)).toBe(true)
    } finally {
      unmount()
      window.updateAPI = previousBridge
    }
  })

  it('keeps one game, the overlay\'s, when the host-offline cover comes up behind it', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { store } = await startProgress()
    await act(async () => { store.dispatch(setUpdateProgress({ step: 'restarting', detail: 'Restarting server…' })) })
    await act(async () => { store.dispatch(sseConnected()) })
    await act(async () => { store.dispatch(sseDisconnected()) })
    act(() => { vi.advanceTimersByTime(QUIET_RECONNECT_GRACE_MS) })
    expect(screen.getByTestId('host-offline')).toBeTruthy() // the cover is up behind the overlay
    // At 30 s every wait surface starts its own game (Space starts only the first listener's): the cover's would sit behind the modal.
    act(() => { vi.advanceTimersByTime(WAIT_GAME_DELAY_MS) })
    expect(screen.getAllByTestId('wait-game')).toHaveLength(1)
    expect(within(screen.getByTestId('update-overlay')).getByTestId('wait-game')).toBeTruthy()
    vi.useRealTimers()
  })

  it('keeps one game, the dialog\'s, when the restart-to-update dialog is waiting and the host-offline cover then comes up', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    ;(api as unknown as Record<string, unknown>).restartGateway = vi.fn().mockResolvedValue({})
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ auto_update: true, dashboard: { update_nudge: {} } } as never)
    localStorage.setItem('mc-last-version', '0.4.0') // no changelog gate
    vi.mocked(api.status).mockResolvedValue({ ...STATUS, update_latest_version: '8.8.8', update_restart_ready: true } as never)
    const { store } = renderWithProviders(<App />, { route: '/chat' })
    // Chain: the lazy UpdateFoundModal import resolves, then its mc-config-update-nudge query answers and it opens.
    const dialog = await screen.findByRole('dialog', { name: /Update/ }, namedCeiling('UPDATE_PROMPT_READY', 5000))
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Restart to update' })) })
    await within(dialog).findByText('Updating and restarting…')
    await act(async () => { store.dispatch(sseDisconnected()) })
    act(() => { vi.advanceTimersByTime(QUIET_RECONNECT_GRACE_MS) })
    expect(screen.getByTestId('host-offline')).toBeTruthy() // the cover is up behind the dialog
    act(() => { vi.advanceTimersByTime(WAIT_GAME_DELAY_MS) })
    expect(screen.getAllByTestId('wait-game')).toHaveLength(1)
    expect(within(dialog).getByTestId('wait-game')).toBeTruthy()
    vi.useRealTimers()
  })

  describe('bottom edge cue', () => {
    // jsdom does no layout: the overlay's root and its scroll box get a stubbed geometry, keyed by test id.
    const stub = (hidden: number) => {
      vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(200)
      vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) {
        return 200 + (['update-overlay', 'update-overlay-scroll'].includes(this.dataset.testid ?? '') ? hidden : 0)
      })
    }
    afterEach(() => { vi.restoreAllMocks() })
    const mask = MORE_BELOW_MASK.split(' ')[0]
    const faded = (root: HTMLElement) => [root, ...root.querySelectorAll<HTMLElement>('*')].filter(el => el.className.includes?.(mask))
    const measure = async () => {
      const root = await screen.findByTestId('update-overlay')
      for (const el of [root, root.querySelector<HTMLElement>('[data-testid="update-overlay-scroll"]')]) if (el) fireEvent.scroll(el) // the scroll listener re-measures, as the observer's first delivery does
      return root
    }

    it('fades the overlay\'s bottom edge while its content runs past a short window', async () => {
      stub(120)
      await startProgress()
      expect(faded(await measure())).toHaveLength(1)
    })

    it('puts the fade on the scroll box, never on the element that paints the backdrop it would thin', async () => {
      stub(120)
      await startProgress()
      const root = await measure()
      const [box] = faded(root)
      expect(box.dataset.testid).toBe('update-overlay-scroll')
      expect(root.className).toMatch(/bg-bg\/80/)
      expect(root.className).toContain('backdrop-blur')
      expect(box.className).not.toMatch(/bg-bg|backdrop-blur/)
    })

    it('leaves the overlay unfaded when its content fits', async () => {
      stub(0)
      await startProgress()
      expect(faded(await measure())).toHaveLength(0)
    })
  })

  it.each(['failed', 'error'] as const)('treats the %s step as terminal', async (step) => {
    // The apply worker pushes `failed` from its outer handler and `error` from
    // its per-step handlers (a fast-forward that will not apply, pip refusing
    // the merged revision). Both must end the overlay with the failure card:
    // an unrecognised step rendered as a stall until the five-minute stuck
    // timer, with the spinner still pulsing above the reason.
    const { store } = await startProgress()
    await screen.findByText('Updating Kiro Crew…')

    act(() => { store.dispatch(setUpdateProgress({ step, detail: 'Fast-forward to 9f8202496fcf failed (git merge --ff-only)' })) })

    const card = screen.getByTestId('update-overlay-error')
    expect(card.textContent).toContain('Fast-forward to 9f8202496fcf failed')
    // Scoped to the overlay: app-level notices (the Kiro sign-in notice on a
    // failed settings read in this env) carry their own Dismiss.
    const overlay = screen.getByTestId('update-overlay-step-icon').parentElement!
    expect(within(overlay).getByRole('button', { name: 'Dismiss' })).toBeInTheDocument()
    // No step is "active", and the header glyph is the terminal one, not the
    // in-progress spinner.
    expect(screen.queryByText('Page will reconnect when ready…')).toBeNull()
    const icon = screen.getByTestId('update-overlay-step-icon')
    expect(icon.className).not.toContain('animate-pulse')
    expect(icon.className).toContain('text-danger')
  })

})

describe('App — header capsule resource posture', () => {
  it('flags a critical host posture with the free-memory reason and subagent cap', async () => {
    localStorage.setItem('mc-last-version', '0.4.0')
    vi.mocked(api.system).mockResolvedValue({
      mem_used_gb: 15, mem_total_gb: 16, cpu_pct: 95, disk_total_gb: 100, disk_free_gb: 5,
      resource_posture: 'critical', resource_available_gb: 1.25, subagent_cap: 2,
    } as never)
    renderWithProviders(<App />, { route: '/chat' })

    const chip = await screen.findByRole('button', { name: 'Critical' })
    expect(screen.getByText('· cap: 2')).toBeInTheDocument()
    expect(chip).toHaveAccessibleDescription(/Memory is very low on this computer \(1.3 GB free\).*Up to 2 subagents can run at once/)
  })

  it('flags a tight host posture', async () => {
    localStorage.setItem('mc-last-version', '0.4.0')
    vi.mocked(api.system).mockResolvedValue({
      mem_used_gb: 12, mem_total_gb: 16, cpu_pct: 60, disk_total_gb: 100, disk_free_gb: 30,
      resource_posture: 'tight', resource_available_gb: 3,
    } as never)
    renderWithProviders(<App />, { route: '/chat' })

    const chip = await screen.findByRole('button', { name: 'Tight' })
    expect(chip).toHaveAccessibleDescription('Memory is low on this computer (3.0 GB free). Heavy work may be slower.')
    // No cap reported, so no cap clause is appended.
    expect(screen.queryByText(/cap:/)).toBeNull()
  })

  it('leaves the capsule clean when the host has ample headroom', async () => {
    localStorage.setItem('mc-last-version', '0.4.0')
    vi.mocked(api.system).mockResolvedValue({
      mem_used_gb: 2, mem_total_gb: 16, cpu_pct: 5, disk_total_gb: 100, disk_free_gb: 90,
      resource_posture: 'ample', resource_available_gb: 12,
    } as never)
    renderWithProviders(<App />, { route: '/chat' })

    await screen.findByTestId('chat-page')
    expect(screen.queryByText('Tight')).toBeNull()
    expect(screen.queryByText('Critical')).toBeNull()
  })
})

describe('App — system metrics segment', () => {
  beforeEach(() => {
    localStorage.setItem('mc-last-version', '0.4.0')
    localStorage.setItem('mc-topbar-metrics', '1')
  })

  it('shows an unavailable notice when the metrics fetch fails, and hides on click', async () => {
    vi.mocked(api.system).mockRejectedValue(new Error('probe unreachable'))
    renderWithProviders(<App />, { route: '/chat' })

    expect(await screen.findByText('metrics unavailable')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'System metrics' }))
    await waitFor(() => expect(localStorage.getItem('mc-topbar-metrics')).toBe('0'))
    expect(screen.queryByText('metrics unavailable')).toBeNull()
  })

  it('renders placeholders for readouts the host cannot report', async () => {
    vi.mocked(api.system).mockResolvedValue({
      mem_used_gb: 0, mem_total_gb: 0, cpu_pct: null, disk_total_gb: 0, disk_free_gb: 0,
    } as never)
    renderWithProviders(<App />, { route: '/chat' })

    expect(await screen.findByText('CPU —')).toBeInTheDocument()
    expect(screen.getByText('MEM —')).toBeInTheDocument()
    expect(screen.getByText('DSK —')).toBeInTheDocument()
  })
})

describe('App — Kiro credits modal', () => {
  const usageWithBonus = (startUrl: string, accountType = 'Social') => ({
    usage: {
      credits_used: 8000, credits_plan: 10000, credits_overage: 0,
      bonus_credits: [{ name: 'Welcome credits', used: 500, total: 2000, days_left: 19 }],
      plan: 'KIRO POWER', resets: '2026-09-01', overage_rate: '0.04', cost_usd: 1.5,
      account_type: accountType, email: 'builder@example.com', start_url: startUrl,
    },
  })

  beforeEach(() => { localStorage.setItem('mc-last-version', '0.4.0') })

  it('breaks the total into a bonus pool and a plan pool', async () => {
    vi.mocked(api.sessionsUsage).mockResolvedValue(usageWithBonus('https://example.awsapps.com/start') as never)
    renderWithProviders(<App />, { route: '/chat' })

    fireEvent.click(await screen.findByRole('button', { description: /Kiro account & credits/ }))
    const dialog = await screen.findByRole('dialog')
    // Plan pool: the progressbar tracks the plan only, not bonus grants.
    expect(within(dialog).getByText('KIRO POWER')).toBeInTheDocument()
    expect(within(dialog).getByText('8,000')).toBeInTheDocument()
    expect(within(dialog).getByText(/\/\s*10,000\s*credits/)).toBeInTheDocument()
    expect(within(dialog).getByText(/Resets\s*Sep 1/)).toBeInTheDocument()
    // Bonus pool: its own section with per-grant balance and expiry.
    expect(within(dialog).getByText('Bonus credits')).toBeInTheDocument()
    expect(within(dialog).getByText('Welcome credits')).toBeInTheDocument()
    expect(within(dialog).getByText('Remaining credit balance: 1,500')).toBeInTheDocument()
    expect(within(dialog).getByText('Days until expiration: 19')).toBeInTheDocument()
    expect(within(dialog).getByText('$1.50')).toBeInTheDocument()
    expect(within(dialog).getByText('Signed in with Social login')).toBeInTheDocument()
  })

  it('drops the issuer host when the start URL will not parse', async () => {
    vi.mocked(api.sessionsUsage).mockResolvedValue(usageWithBonus('not-a-url', 'IamIdentityCenter') as never)
    renderWithProviders(<App />, { route: '/chat' })

    fireEvent.click(await screen.findByRole('button', { description: /Kiro account & credits/ }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Signed in with IAM Identity Center')).toBeInTheDocument()
  })
})

describe('App — notification popover dismissal', () => {
  beforeEach(() => { localStorage.setItem('mc-last-version', '0.4.0') })

  it('closes on a pointer press outside the bell and its popover', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const bell = await screen.findByLabelText('Notifications')

    fireEvent.click(bell)
    expect(bell.getAttribute('aria-expanded')).toBe('true')

    fireEvent.pointerDown(document.body)
    expect(bell.getAttribute('aria-expanded')).toBe('false')
    // Chain: closePanel starts the slide-out; its settle callback flips the sheet to `closed` and unmounts it.
    await waitFor(() => expect(document.querySelector('[data-nc-phase]')).toBeNull(), namedCeiling('NC_SHEET_SLID_OUT', 5000))
  })

  it('stays open when the press lands on the bell itself', async () => {
    renderWithProviders(<App />, { route: '/chat' })
    const bell = await screen.findByLabelText('Notifications')

    fireEvent.click(bell)
    fireEvent.pointerDown(bell)
    expect(bell.getAttribute('aria-expanded')).toBe('true')
  })

  it('closes when the route changes underneath it', async () => {
    let navigateFromMenu: ((path: string) => void) | undefined
    setElectronBridge({ onNavigate: cb => { navigateFromMenu = cb; return () => { navigateFromMenu = undefined } } })
    renderWithProviders(<App />, { route: '/chat' })
    const bell = await screen.findByLabelText('Notifications')

    fireEvent.click(bell)
    expect(bell.getAttribute('aria-expanded')).toBe('true')

    act(() => navigateFromMenu?.('/logs'))
    await screen.findByTestId('logs-page')
    expect(bell.getAttribute('aria-expanded')).toBe('false')
  })
})

describe('App — Electron bridges', () => {
  beforeEach(() => { localStorage.setItem('mc-last-version', '0.4.0') })

  it('asks the native shell to show its Developer Tools menu item at boot', async () => {
    const setDevMode = vi.fn()
    setElectronBridge({ setDevMode })
    renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    expect(setDevMode).toHaveBeenCalledWith(true)
    expect(setDevMode).not.toHaveBeenCalledWith(false)
  })

  it('routes a plain in-app path from the native menu and ignores a host-relative one', async () => {
    let navigateFromMenu: ((path: string) => void) | undefined
    setElectronBridge({ onNavigate: cb => { navigateFromMenu = cb; return () => { navigateFromMenu = undefined } } })
    renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')

    act(() => navigateFromMenu?.('/logs'))
    expect(await screen.findByTestId('logs-page')).toBeInTheDocument()

    // Protocol-relative targets are refused by construction, so the route holds.
    act(() => navigateFromMenu?.('//example.com/steal'))
    expect(screen.getByTestId('logs-page')).toBeInTheDocument()
  })

  it('a session deep link SELECTS the session, not just the route', async () => {
    // The Crew Companion's "Open session" CTA arrives on this same channel. A
    // bare navigate would be enough only from another page: ChatPage reads `?sid`
    // while it MOUNTS, so from an already-open /chat the window would come
    // forward with the previous session still on screen — the notification would
    // appear to have opened nothing, which is the bug the CTA is meant to fix.
    let navigateFromMain: ((path: string) => void) | undefined
    setElectronBridge({ onNavigate: cb => { navigateFromMain = cb; return () => { navigateFromMain = undefined } } })
    const { store } = renderWithProviders(<App />, { route: '/chat' })
    await screen.findByTestId('chat-page')
    expect(store.getState().chat.activeSlot).not.toBe('chat-2-200')

    act(() => navigateFromMain?.('/chat?sid=chat-2-200'))

    expect(store.getState().chat.activeSlot).toBe('chat-2-200')
    expect(screen.getByTestId('chat-page')).toBeInTheDocument()
  })
})

describe('App — Developer page route', () => {
  beforeEach(() => { localStorage.setItem('mc-last-version', '0.4.0') })

  it('has no Developer rail entry, even with the old dev-mode key set', async () => {
    localStorage.setItem('mc-dev-mode', '1')
    try {
      renderWithProviders(<App />, { route: '/chat' })
      await screen.findByTestId('chat-page')
      expect(screen.queryByRole('button', { name: 'Developer' })).toBeNull()
    } finally {
      localStorage.removeItem('mc-dev-mode')
    }
  })

  it('still serves the old /developer route', async () => {
    renderWithProviders(<App />, { route: '/developer' })
    expect(await screen.findByTestId('developer-page', undefined, LAZY_ROUTE_CHUNK)).toBeInTheDocument()
  })
})
