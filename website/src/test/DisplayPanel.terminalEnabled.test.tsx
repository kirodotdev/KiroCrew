/**
 * Settings → Display → Terminal: the owner-only Terminal panel switch
 * (`dashboard.terminal.enabled`). Off always asks first (the gateway's count
 * picks the wording), writes the accepted value into the `terminal-enabled` query cache
 * and asks the list route again, which alone knows a policy lock.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor, act } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { isTerminalEnabled, setTerminalEnabledFlag } from '../utils/terminalRegistry'
import { useTerminalRestoreProbe } from '../shell/boot/terminalRestore'
import { useTerminalSwitchLink } from '../components/TerminalOffNotice'
import { isRelayedPane } from '../lib/basePath'
// These pin what a viewer sees before and after `/api/auth/me` answers, so the owner
// gate runs unmocked.
vi.unmock('../hooks/sharedCrew/useOwnerOnlyAction')

vi.mock('../lib/basePath', async (importOriginal) => {
  const mod = await importOriginal<typeof import('../lib/basePath')>()
  return { ...mod, isRelayedPane: vi.fn(() => false) }
})

/**
 * Settings → Display → Sidebar: the "Show unread dot on session cards" toggle.
 *
 * Server-persisted (dashboard.show_unread_dot) and read by ChatSidebar. Default
 * ON, so today's dot stays; only a literal `false` reads as off, the same rule
 * the sidebar applies.
 */

const { patchConfigMock, kirocrewConfigMock, terminalSessionsMock, ownerOkMock } = vi.hoisted(() => ({
  patchConfigMock: vi.fn((_path: string, _value: unknown) => Promise.resolve({})),
  kirocrewConfigMock: vi.fn(() => Promise.resolve({})),
  terminalSessionsMock: vi.fn((_signal?: AbortSignal) => Promise.resolve(new Response(JSON.stringify({ enabled: true, sessions: [] }), { status: 200 }))),
  ownerOkMock: vi.fn((): Promise<boolean | null> => Promise.resolve(true)),
}))

vi.mock('../api/client', () => {
  class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  }
  return {
    api: {
      kirocrewConfig: kirocrewConfigMock,
      patchConfig: patchConfigMock,
      terminalSessions: terminalSessionsMock,
      viewerOwnerOk: ownerOkMock,
      installTheme: vi.fn(() => Promise.resolve({ ok: true })),
    },
    ApiError,
  }
})

const zoomCtx = {
  zoom: 100,
  zoomSupported: true,
  zoomIn: vi.fn(),
  zoomOut: vi.fn(),
  reset: vi.fn(),
  family: 'sans',
  setFontFamily: vi.fn(),
  cycleFamily: vi.fn(),
}
vi.mock('../hooks/ZoomProvider', () => ({
  useZoomCtx: () => zoomCtx,
}))

vi.mock('../hooks/useTheme', () => ({
  useTheme: () => ({
    preference: 'dark',
    setTheme: vi.fn(),
    colorTheme: 'default',
    setColorTheme: vi.fn(),
    allThemes: [{ value: 'default', label: 'Default', custom: false }],
    theme: 'dark',
    themeVersion: 0,
    themeSwitching: false,
    addCustomTheme: vi.fn(),
    deleteCustomTheme: vi.fn(),
    loadCustomThemes: vi.fn(),
  }),
  ThemeProvider: ({ children }: { children: React.ReactNode }) => children,
  CUSTOM_THEMES_CHANGED_EVENT: 'custom-themes-changed',
}))

vi.mock('../hooks/useUIMode', () => ({
  useUIMode: () => ({
    uiMode: 'chat',
    setUIMode: vi.fn(),
    toggleUIMode: vi.fn(),
  }),
  UIModeProvider: ({ children }: { children: React.ReactNode }) => children,
}))

// The restored-tab reconcile is not under test: only the mirror of the query cache is.
vi.mock('../hooks/useBottomTerminal', () => ({ confirmRestoredTabs: vi.fn(), reconcileRestoredTabs: vi.fn(() => []) }))
vi.mock('../hooks/usePanelTabs', () => ({ confirmRestoredPanelTerminals: vi.fn(), reconcileRestoredPanelTerminals: vi.fn(() => []) }))
vi.mock('../hooks/useSessionPalette', () => ({
  useSessionPalette: () => ({
    paletteColors: ['#ff0000', '#00ff00', '#0000ff'],
    colorMode: 'tint' as const,
    paletteName: 'trailhead',
    intensity: 'clear',
    boost: {
      activePct: [60, 60, 60],
      idlePct: [30, 30, 30],
    },
  }),
}))

import { DisplayPanel } from '../pages/settings/DisplayPanel'

const KEY = 'dashboard.terminal.enabled'
const ROUTE = '/settings?tab=display&sub=terminal'
const ROW = '[data-setting-key="dashboard.terminal.enabled"]'

const list = (status: number, body?: unknown) =>
  terminalSessionsMock.mockImplementation(() => Promise.resolve(new Response(body === undefined ? null : JSON.stringify(body), { status })))
/** The gateway's `owner_ok` for this tab (`/api/auth/me`); a number is a refused read. */
const ownerOk = (answer: boolean | null | number) =>
  ownerOkMock.mockImplementation(() => typeof answer === 'number'
    ? Promise.reject(Object.assign(new Error('refused'), { status: answer }))
    : Promise.resolve(answer))

/** The shell's mirror beside the panel, so the cache write reaches the registry flag. */
function Mirror() { useTerminalRestoreProbe(); return null }
/** What the shared settings-link predicate rules for this tab. */
function LinkProbe() { return <span data-testid="link-probe">{useTerminalSwitchLink() ? 'link' : 'no link'}</span> }

const toggle = () => screen.findByRole('switch', { name: 'Terminal panel' })

describe('DisplayPanel → Terminal panel switch', () => {
  beforeEach(() => {
    patchConfigMock.mockReset()
    patchConfigMock.mockImplementation(() => Promise.resolve({}))
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { terminal: {} } }))
    terminalSessionsMock.mockReset()
    ownerOkMock.mockClear()
    list(200, { enabled: true, sessions: [] })
    ownerOk(true)
    vi.mocked(isRelayedPane).mockReset().mockReturnValue(false)
    setTerminalEnabledFlag(true)
  })
  afterEach(() => { act(() => { setTerminalEnabledFlag(false) }) })

  it('T7: reads as on for the owner, asks before ending one live shell, writes the cache and lets the list route rule', async () => {
    list(200, { enabled: true, sessions: [{ session_id: 'a', alive: true }] })
    const { queryClient } = renderWithProviders(<><Mirror /><DisplayPanel /></>, { route: ROUTE })
    queryClient.setQueryData(['terminal-enabled'], { enabled: true, sessions: [] })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))

    fireEvent.click(sw)
    expect(await screen.findByRole('dialog')).toHaveTextContent('1 terminal shell is running')
    expect(patchConfigMock).not.toHaveBeenCalled()

    patchConfigMock.mockImplementation(async () => { list(200, { enabled: false, sessions: [] }); return {} })
    fireEvent.click(screen.getByRole('button', { name: 'Turn off and end shells' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(1))
    expect(patchConfigMock).toHaveBeenCalledWith(KEY, false)
    await waitFor(() => expect(isTerminalEnabled()).toBe(false))
    const terminalEnabledCalls = invalidate.mock.calls.filter(c => JSON.stringify((c[0] as { queryKey?: unknown })?.queryKey) === JSON.stringify(['terminal-enabled']))
    expect(terminalEnabledCalls).toHaveLength(1)
    await waitFor(() => expect(queryClient.getQueryState(['terminal-enabled'])?.fetchStatus).toBe('idle'))
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, sessions: [] })
  })

  it('T7: cancel leaves the setting alone', async () => {
    list(200, { enabled: true, sessions: [{ session_id: 'a', alive: true }] })
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('T74: a confirm click that lands after the dialog was dismissed writes nothing', async () => {
    list(200, { enabled: true, sessions: [{ session_id: 'a', alive: true }] })
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await screen.findByRole('dialog')
    const confirm = screen.getByRole('button', { name: 'Turn off and end shells' })
    fireEvent.keyDown(window, { key: 'Escape' })
    // The dialog plays out its exit with the button still mounted.
    expect(confirm.isConnected).toBe(true)
    fireEvent.click(confirm)
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('T7: no listed shell still asks, in the form that names no number', async () => {
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    expect(await screen.findByRole('dialog')).toHaveTextContent('ends every running terminal shell')
    expect(patchConfigMock).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Turn off and end shells' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, false))
  })

  it('T33: a list look whose body stalls is cut off by the deadline and asks in the form that names no number', async () => {
    terminalSessionsMock.mockImplementation((signal?: AbortSignal) => Promise.resolve({
      ok: true,
      status: 200,
      json: () => new Promise((_resolve, reject) => { signal?.addEventListener('abort', () => reject(signal.reason)) }),
    } as unknown as Response))
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    vi.useFakeTimers()
    try {
      fireEvent.click(sw)
      await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    } finally { vi.useRealTimers() }
    expect(await screen.findByRole('dialog')).toHaveTextContent('ends every running terminal shell')
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('T45: a shell that has exited but is still listed is not counted as running', async () => {
    list(200, { enabled: true, sessions: [{ session_id: 'a', alive: true }, { session_id: 'b', alive: false }] })
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    expect(await screen.findByRole('dialog')).toHaveTextContent('1 terminal shell is running')
  })

  it('T7: a refused list asks in the unknown form; several shells use the plural', async () => {
    list(403)
    const { unmount } = renderWithProviders(<DisplayPanel />, { route: ROUTE })
    let sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    expect(await screen.findByRole('dialog')).toHaveTextContent('ends every running terminal shell')
    unmount()

    list(200, { enabled: true, sessions: [{ session_id: 'a', alive: true }, { session_id: 'b', alive: true }] })
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    expect(await screen.findByRole('dialog')).toHaveTextContent('2 terminal shells are running')
  })

  it('T7: turning on needs no confirm', async () => {
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { terminal: { enabled: false } } }))
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, true))
    expect(terminalSessionsMock).not.toHaveBeenCalled()
  })

  it('T46: a stored falsy value the gateway reads as off shows the switch off, and a click enables with no dialog', async () => {
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { terminal: { enabled: 0 } } }))
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, true))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('T7: a non-owner gets no row and no list look; a failed or unanswered owner read reads as not owner', async () => {
    ownerOk(false)
    const { container, unmount } = renderWithProviders(<DisplayPanel />, { route: ROUTE })
    await screen.findByRole('switch', { name: 'Command completion' })
    await waitFor(() => expect(ownerOkMock).toHaveBeenCalled())
    expect(container.querySelector(ROW)).toBeNull()
    expect(terminalSessionsMock).not.toHaveBeenCalled()
    unmount()

    ownerOk(403)
    const second = renderWithProviders(<DisplayPanel />, { route: ROUTE })
    await screen.findByRole('switch', { name: 'Command completion' })
    await waitFor(() => expect(ownerOkMock).toHaveBeenCalledTimes(2))
    expect(second.container.querySelector(ROW)).toBeNull()
    second.unmount()

    ownerOk(null)
    const third = renderWithProviders(<DisplayPanel />, { route: ROUTE })
    await screen.findByRole('switch', { name: 'Command completion' })
    await waitFor(() => expect(ownerOkMock).toHaveBeenCalledTimes(3))
    expect(third.container.querySelector(ROW)).toBeNull()
  })

  it('T34: a non-owner sees the shell row read-only while completion and reuse stay editable, as the gateway rules', async () => {
    ownerOk(false)
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const completion = await screen.findByRole('switch', { name: 'Command completion' })
    await waitFor(() => expect(ownerOkMock).toHaveBeenCalled())
    await waitFor(() => expect(completion).not.toHaveAttribute('aria-disabled'))
    expect(screen.getByRole('switch', { name: 'Reuse the current terminal' })).not.toHaveAttribute('aria-disabled')
    expect(screen.getByRole('textbox', { name: 'Default shell' })).toBeDisabled()
  })

  it('T62: the host owner viewing through a relayed Remote Crew pane gets no switch and a read-only shell row, as the gateway refuses those writes', async () => {
    vi.mocked(isRelayedPane).mockReturnValue(true)
    const { container } = renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const completion = await screen.findByRole('switch', { name: 'Command completion' })
    await waitFor(() => expect(ownerOkMock).toHaveBeenCalled())
    await waitFor(() => expect(completion).not.toHaveAttribute('aria-disabled'))
    expect(container.querySelector(ROW)).toBeNull()
    expect(screen.getByRole('textbox', { name: 'Default shell' })).toBeDisabled()
    expect(terminalSessionsMock).not.toHaveBeenCalled()
  })

  it('T63: a relayed Remote Crew pane offers no settings link, since the switch it would open is hidden there', async () => {
    vi.mocked(isRelayedPane).mockReturnValue(true)
    list(200, { enabled: false, sessions: [] })
    const { queryClient } = renderWithProviders(<><Mirror /><LinkProbe /></>, { route: '/' })
    await waitFor(() => expect(queryClient.getQueryState(['terminal-enabled'])?.status).toBe('success'))
    await waitFor(() => expect(ownerOkMock).toHaveBeenCalled())
    await act(async () => { await Promise.resolve() })
    expect(screen.getByTestId('link-probe')).toHaveTextContent('no link')
  })

  it('T7: the embed Settings page carries no row', async () => {
    const { container } = renderWithProviders(<DisplayPanel embed />, { route: ROUTE })
    await screen.findByRole('switch', { name: 'Command completion' })
    expect(container.querySelector(ROW)).toBeNull()
  })

  it('T21: a policy lock disables the row with the locked note and makes no request', async () => {
    const { container, queryClient } = renderWithProviders(<DisplayPanel />, { route: ROUTE })
    act(() => { queryClient.setQueryData(['terminal-enabled'], { enabled: false, locked_by_policy: true, sessions: [] }) })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(sw).toHaveAttribute('aria-disabled', 'true'))
    expect(screen.getByTestId('terminal-locked-note')).toHaveTextContent("Your organization's policy controls this setting")
    fireEvent.click(sw)
    expect(patchConfigMock).not.toHaveBeenCalled()
    expect(terminalSessionsMock).not.toHaveBeenCalled()
    expect(container.querySelector(ROW)).not.toBeNull()
  })

  it('T59: under a policy lock a stored on reads as off, the state the gateway enforces, and nothing is written', async () => {
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { terminal: { enabled: true } } }))
    const { queryClient } = renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    act(() => { queryClient.setQueryData(['terminal-enabled'], { enabled: false, locked_by_policy: true, sessions: [] }) })
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    expect(sw).toHaveAttribute('aria-disabled', 'true')
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('T60: a lock answer followed by a failed refresh is no ruling, so the switch shows the stored on and stays usable', async () => {
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { terminal: { enabled: true } } }))
    const { queryClient } = renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    act(() => { queryClient.setQueryData(['terminal-enabled'], { enabled: false, locked_by_policy: true, sessions: [] }) })
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(sw).toHaveAttribute('aria-disabled', 'true'))
    await act(async () => {
      await queryClient.fetchQuery({ queryKey: ['terminal-enabled'], queryFn: () => Promise.reject(new Error('terminal sessions 500')), retry: false, staleTime: 0 }).catch(() => {})
    })
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, locked_by_policy: true, sessions: [] })
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    expect(sw).not.toHaveAttribute('aria-disabled')
    expect(screen.queryByTestId('terminal-locked-note')).toBeNull()
  })

  it('T58: a second Off click while the shell count is still being read starts no second look, so a cancelled dialog stays closed', async () => {
    let answer: (r: Response) => void = () => {}
    terminalSessionsMock.mockImplementation(() => new Promise<Response>(resolve => { answer = resolve }))
    renderWithProviders(<DisplayPanel />, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await waitFor(() => expect(terminalSessionsMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(sw).toHaveAttribute('aria-disabled', 'true'))
    fireEvent.click(sw)
    await act(async () => { answer(new Response(JSON.stringify({ enabled: true, sessions: [] }), { status: 200 })) })
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(terminalSessionsMock).toHaveBeenCalledTimes(1)
    expect(patchConfigMock).not.toHaveBeenCalled()
  })

  it('T23: the list read after the accepted write reports the lock, so the row locks instead of reading as off', async () => {
    list(200, { enabled: false, locked_by_policy: true, sessions: [] })
    terminalSessionsMock.mockImplementationOnce(() => Promise.resolve(new Response(JSON.stringify({ enabled: true, sessions: [] }), { status: 200 })))
    const { queryClient } = renderWithProviders(<><Mirror /><DisplayPanel /></>, { route: ROUTE })
    queryClient.setQueryData(['terminal-enabled'], { enabled: true, sessions: [] })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    await waitFor(() => expect(terminalSessionsMock).toHaveBeenCalledTimes(1))

    fireEvent.click(sw)
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: 'Turn off and end shells' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, false))
    await waitFor(() => expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, locked_by_policy: true, sessions: [] }))
    await waitFor(() => expect(sw).toHaveAttribute('aria-disabled', 'true'))
    expect(screen.getByTestId('terminal-locked-note')).toBeInTheDocument()
    await waitFor(() => expect(isTerminalEnabled()).toBe(false))
  })

  it('T56: an off look that failed claims no lock state, so the write offers no settings link and the list read locks the row', async () => {
    let reads = 0
    terminalSessionsMock.mockImplementation(() => {
      reads += 1
      if (reads === 1) return Promise.resolve(new Response(JSON.stringify({ enabled: true, sessions: [] }), { status: 200 }))
      if (reads === 2) return Promise.resolve(new Response(null, { status: 500 }))
      return Promise.resolve(new Response(JSON.stringify({ enabled: false, locked_by_policy: true, sessions: [] }), { status: 200 }))
    })
    const { queryClient } = renderWithProviders(<><Mirror /><LinkProbe /><DisplayPanel /></>, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    await waitFor(() => expect(reads).toBe(1))

    fireEvent.click(sw)
    await screen.findByRole('dialog')
    expect(reads).toBe(2)
    fireEvent.click(screen.getByRole('button', { name: 'Turn off and end shells' }))
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, false))
    await waitFor(() => expect(screen.getByTestId('terminal-locked-note')).toBeInTheDocument())
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, locked_by_policy: true, sessions: [] })
    expect(screen.getByTestId('link-probe')).toHaveTextContent('no link')
  })

  it('T22: a policy imposed under an open config-off panel locks the row on the refused enable', async () => {
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { terminal: { enabled: false } } }))
    const { ApiError } = await import('../api/client')
    patchConfigMock.mockImplementation(() => Promise.reject(new ApiError(403, 'locked', JSON.stringify({ code: 'terminal_locked_by_policy' }))))
    list(200, { enabled: false, sessions: [] })
    const { queryClient } = renderWithProviders(<><Mirror /><DisplayPanel /></>, { route: ROUTE })
    queryClient.setQueryData(['terminal-enabled'], { enabled: false, sessions: [] })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    expect(screen.queryByTestId('terminal-locked-note')).toBeNull()
    await waitFor(() => expect(terminalSessionsMock).toHaveBeenCalledTimes(1))

    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.getByTestId('terminal-locked-note')).toBeInTheDocument())
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, locked_by_policy: true, sessions: [] })
    await waitFor(() => expect(sw).toHaveAttribute('aria-disabled', 'true'))
    expect(sw).toHaveAttribute('aria-checked', 'false')
    expect(terminalSessionsMock).toHaveBeenCalledTimes(1)
    expect(screen.queryByText(/Could not save the Terminal panel setting/)).toBeNull()
    expect(isTerminalEnabled()).toBe(false)
  })

  it('T26: a list read in flight when the enable is accepted cannot put the old answer back', async () => {
    kirocrewConfigMock.mockImplementation(() => Promise.resolve({ dashboard: { terminal: { enabled: false } } }))
    let answerStale: (r: Response) => void = () => {}
    let reads = 0
    terminalSessionsMock.mockImplementation(() => {
      reads += 1
      return reads === 1
        ? new Promise<Response>(resolve => { answerStale = resolve })
        : Promise.resolve(new Response(JSON.stringify({ enabled: true, sessions: [] }), { status: 200 }))
    })
    const { queryClient } = renderWithProviders(<><Mirror /><DisplayPanel /></>, { route: ROUTE })
    const sw = await toggle()
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'))
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    await waitFor(() => expect(terminalSessionsMock).toHaveBeenCalledTimes(1))

    fireEvent.click(sw)
    await waitFor(() => expect(patchConfigMock).toHaveBeenCalledWith(KEY, true))
    await waitFor(() => expect(reads).toBe(2))
    await act(async () => {
      answerStale(new Response(JSON.stringify({ enabled: false, sessions: [] }), { status: 200 }))
      await new Promise(resolve => setTimeout(resolve, 0))
    })
    await waitFor(() => expect(queryClient.getQueryState(['terminal-enabled'])?.fetchStatus).toBe('idle'))
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: true, sessions: [] })
    expect(isTerminalEnabled()).toBe(true)
  })

  it('T8: an overlay-pinned key reports why and leaves the cache alone', async () => {
    const { ApiError } = await import('../api/client')
    patchConfigMock.mockImplementation(() => Promise.reject(new ApiError(409, 'overlay', JSON.stringify({ code: 'config_overlay_owned' }))))
    const { queryClient } = renderWithProviders(<DisplayPanel />, { route: ROUTE })
    queryClient.setQueryData(['terminal-enabled'], { enabled: true, sessions: [] })
    const sw = await toggle()
    await waitFor(() => expect(sw).not.toHaveAttribute('aria-disabled'))
    fireEvent.click(sw)
    await screen.findByRole('dialog')
    fireEvent.click(screen.getByRole('button', { name: 'Turn off and end shells' }))
    await screen.findByText('A config.local.json entry overrides this switch. Change or remove it there.')
    await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'))
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: true, sessions: [] })
  })
})
