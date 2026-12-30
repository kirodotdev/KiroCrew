/**
 * KiroPrerequisiteGate: the way from a setup screen to Settings. The screen
 * covers the whole app, so it carries the button itself.
 */
import { useEffect } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render as renderUi, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { BrowserRouter, useLocation, useNavigate } from 'react-router-dom'
import { beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import KiroPrerequisiteGate from '../components/KiroPrerequisiteGate'
import { ThemeProvider } from '../hooks/useTheme'
import { recallActivePane, rememberActivePane } from '../lib/activePaneMemory'
import { applyShortList } from '../store/dashboard/shortList'
import { setActiveId } from '../store/instancesSlice'
import type { ChatSlot } from '../types'
import { createTestStore, renderWithProviders } from './helpers'

vi.mock('../api/client', async () => ({
  ApiError: (await import('../api/apiError')).ApiError,
  api: {
    kiroPrerequisite: vi.fn(),
    repairKiroPrerequisiteSpecs: vi.fn(),
    kirocrewConfig: vi.fn(),
    acpBackends: vi.fn(),
    kasBundleStatus: vi.fn(),
    onboardingImportScan: vi.fn(),
  },
}))

vi.mock('../providers/adapters/acp', () => ({ clearCachedModels: vi.fn(), rereadModelsAfterSwitch: vi.fn() }))

import { api } from '../api/client'
import { FirstRunChapters, requestOnboardingReplay, useFirstRunChapters } from '../shell/boot/firstRun'
import { status } from './KiroPrerequisiteGateTestUtils'

// Waits cover the chain: prerequisite status -> config and backends reads -> setup screen.
const WAIT = { timeout: 5_000 }
const noop = () => {}

/** The app behind the gate: where it opened, and the real first-run chapters, both still owed unless the import is done. */
function App({ seen = noop, importOnboarded = false }: { seen?: (open: boolean) => void; importOnboarded?: boolean }) {
  const flags = { onboarded: false, importOnboarded, markOnboarded: noop }
  const firstRun = useFirstRunChapters({ ...flags, themeBootReady: true })
  const open = firstRun.showAgentImport || firstRun.showOnboarding
  useEffect(() => { seen(open) }, [open, seen])
  return (
    <>
      <div data-testid="app-at">{useLocation().pathname}</div>
      <div data-testid="chapter">{String(open)}</div>
      <FirstRunChapters firstRun={firstRun} {...flags} markImportOnboarded={noop} />
    </>
  )
}

const render = (store = createTestStore()) =>
  renderWithProviders(<KiroPrerequisiteGate><App /></KiroPrerequisiteGate>, { store })
const openSettings = () => screen.findByRole('button', { name: 'Open Settings' }, WAIT)

describe('KiroPrerequisiteGate way to Settings', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status())
    vi.mocked(api.repairKiroPrerequisiteSpecs).mockReset()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kiro' } })
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [] })
    vi.mocked(api.kasBundleStatus).mockResolvedValue({ engine_choice: 'engine' } as never)
    vi.mocked(api.onboardingImportScan).mockResolvedValue({ sources: [], skipped: [], merge_only: true } as never)
  })

  it.each([
    { name: 'Set up Kiro', overrides: {} },
    { name: 'no Kiro CLI', overrides: { kiro_cli_unused: true } },
    { name: 'Kiro Agent', overrides: { kas_bundle_route: true, kiro_cli_unused: true } },
    { name: 'sandbox', overrides: { sandbox_unavailable: true, sandbox_failure_kind: 'no_backend' } },
    { name: 'outdated CLI, established install', overrides: { installed: true, acp_supported: false, initial_setup_complete: true } },
  ])('opens Agent Harness from the $name screen, with nothing over it', async ({ overrides }) => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status(overrides))
    render()

    fireEvent.click(await openSettings())

    expect(await screen.findByTestId('app-at')).toHaveTextContent('/settings/agent')
    expect(screen.getByTestId('app-at')).toBeVisible()
    expect(screen.getByTestId('chapter')).toHaveTextContent('false')
    expect(screen.queryByTestId('setup-settings-exit')).toBeNull()
  })

  describe('before setup is decided', () => {
    let answer!: (value: ReturnType<typeof status>) => void
    const homeInUse = () => {
      const store = createTestStore()
      store.dispatch(applyShortList({ rows: [{ key: 'old', messages: 2, running: false } as ChatSlot], partial: false }))
      return store
    }
    beforeEach(() => {
      vi.mocked(api.kiroPrerequisite).mockReturnValue(new Promise(resolve => { answer = resolve }))
    })

    it('a home in use keeps its chat on screen with no chapter over it, and opens the one it owes after', async () => {
      render(homeInUse())
      await waitFor(() => expect(api.kasBundleStatus).toHaveBeenCalled(), WAIT)
      await act(async () => { await vi.mocked(api.kasBundleStatus).mock.results[0].value })
      expect(screen.getByTestId('app-at')).toBeVisible()
      expect(screen.getByTestId('chapter')).toHaveTextContent('false')

      await act(async () => { answer(status({ installed: true, authenticated: true, ready: true, initial_setup_complete: true })) })
      await waitFor(() => expect(screen.getByTestId('chapter')).toHaveTextContent('true'), WAIT)
      expect(screen.getByTestId('app-at')).toBeVisible()
    })

    it.each([
      { name: 'a home in use', store: homeInUse },
      { name: 'a new home', store: () => createTestStore() },
    ])('$name opens it without an answer once the gate stops waiting', async ({ store }) => {
      vi.useFakeTimers()
      onTestFinished(() => { vi.useRealTimers() })
      render(store())
      await act(() => vi.advanceTimersByTimeAsync(29_900))
      expect(screen.getByTestId('chapter')).toHaveTextContent('false')
      await act(() => vi.advanceTimersByTimeAsync(200))
      expect(screen.getByTestId('chapter')).toHaveTextContent('true')
    })

    it('a slow answer: the app is painted after 4 s, and still no chapter opens before the setup screen', async () => {
      vi.useFakeTimers()
      onTestFinished(() => { vi.useRealTimers() })
      const chapters: string[] = []
      vi.mocked(api.kasBundleStatus).mockResolvedValue({ engine_choice: 'engine', chat_needs_sign_in: true } as never)
      renderWithProviders(<KiroPrerequisiteGate><App seen={open => { chapters.push(`${open}, setup ${!!screen.queryByTestId('harness-setup-later')}`) }} /></KiroPrerequisiteGate>)
      await act(() => vi.advanceTimersByTimeAsync(3_900))
      expect(screen.getByTestId('app-at')).not.toBeVisible()
      await act(() => vi.advanceTimersByTimeAsync(5_100))
      expect(screen.getByTestId('app-at')).toBeVisible()
      expect(chapters).toEqual(['false, setup false'])

      vi.useRealTimers()
      await act(async () => { answer(status({ installed: true, ready: true })) })
      expect(await screen.findByTestId('harness-setup-later', undefined, WAIT)).toBeVisible()
      await waitFor(() => expect(screen.getByTestId('chapter')).toHaveTextContent('true'), WAIT)
      expect(chapters).not.toContain('true, setup false')
    })

    it('a new home opens no chapter before the setup screen, and then keeps it behind that screen', async () => {
      const chapters: string[] = []
      vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ installed: true, ready: true }))
      vi.mocked(api.kasBundleStatus).mockResolvedValue({ engine_choice: 'engine', chat_needs_sign_in: true } as never)
      renderWithProviders(<KiroPrerequisiteGate><App seen={open => { chapters.push(`${open}, setup ${!!screen.queryByTestId('harness-setup-later')}`) }} /></KiroPrerequisiteGate>)
      expect(await screen.findByTestId('harness-setup-later', undefined, WAIT)).toBeVisible()
      await waitFor(() => expect(screen.getByTestId('chapter')).toHaveTextContent('true'), WAIT)
      expect(screen.getByTestId('app-at')).not.toBeVisible()
      expect(chapters).not.toContain('true, setup false')
    })

    it('a replay that was asked for on /onboarding waits for the decision too', async () => {
      const chapters: string[] = []
      vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ installed: true, ready: true }))
      vi.mocked(api.kasBundleStatus).mockResolvedValue({ engine_choice: 'engine', chat_needs_sign_in: true } as never)
      requestOnboardingReplay()
      renderWithProviders(<KiroPrerequisiteGate><App seen={open => { chapters.push(`${open}, setup ${!!screen.queryByTestId('harness-setup-later')}`) }} /></KiroPrerequisiteGate>)
      expect(await screen.findByTestId('harness-setup-later', undefined, WAIT)).toBeVisible()
      await waitFor(() => expect(screen.getByTestId('chapter')).toHaveTextContent('true'), WAIT)
      expect(chapters).not.toContain('true, setup false')
    })

    it('the tour of someone who finished the import waits for the decision after Try again', async () => {
      localStorage.setItem('mc-import-onboarded', '1')
      const chapters: boolean[] = []
      vi.mocked(api.kiroPrerequisite).mockRejectedValue(new Error('no answer'))
      renderWithProviders(<KiroPrerequisiteGate><App importOnboarded seen={open => { chapters.push(open) }} /></KiroPrerequisiteGate>, { store: homeInUse() })
      const again = await screen.findByRole('button', { name: 'Try again' }, WAIT)
      chapters.length = 0
      vi.mocked(api.kiroPrerequisite).mockReturnValue(new Promise(resolve => { answer = resolve }))
      fireEvent.click(again)
      expect(await screen.findByTestId('app-at', undefined, WAIT)).toBeVisible()
      expect(chapters).toEqual([false])

      await act(async () => { answer(status({ installed: true, authenticated: true, ready: true, initial_setup_complete: true })) })
      await waitFor(() => expect(screen.getByTestId('chapter')).toHaveTextContent('true'), WAIT)
    })

    it('a home that was set up and never answered the import still gets it', async () => {
      render()
      await waitFor(() => expect(api.kasBundleStatus).toHaveBeenCalled(), WAIT)
      expect(screen.getByTestId('chapter')).toHaveTextContent('false')
      await act(async () => { answer(status({ installed: true, authenticated: true, ready: true, initial_setup_complete: true })) })
      await waitFor(() => expect(screen.getByTestId('chapter')).toHaveTextContent('true'), WAIT)
      expect(screen.getByTestId('app-at')).toBeVisible()
    })
  })

  it('mounts the app at Settings only, though the router applies a navigation in a transition', async () => {
    const before = window.location.href
    onTestFinished(() => window.history.replaceState(null, '', before))
    window.history.replaceState(null, '', '/chat')
    const mountedAt: string[] = []
    // As the chat page does: mounted at /chat, it writes its own address over the current entry.
    function ChatApp() {
      const { pathname } = useLocation()
      const navigate = useNavigate()
      useEffect(() => {
        mountedAt.push(pathname)
        if (pathname === '/chat') navigate('/chat?sid=new', { replace: true })
      }, []) // eslint-disable-line react-hooks/exhaustive-deps
      return <div data-testid="app-at">{pathname}</div>
    }
    renderUi(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Provider store={createTestStore()}>
          <ThemeProvider>
            <BrowserRouter><KiroPrerequisiteGate><ChatApp /></KiroPrerequisiteGate></BrowserRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )

    const button = await openSettings()
    mountedAt.length = 0 // the app was also mounted while the status was unread
    fireEvent.click(button)

    expect(await screen.findByTestId('app-at')).toHaveTextContent('/settings/agent')
    expect(mountedAt).toEqual(['/settings/agent'])
    expect(window.location.pathname).toBe('/settings/agent')
  })

  it.each(['/popout/app/apps/notes', '/popout/chat', '/embed/chat'])('offers no Settings in the %s window, which cannot show it', async path => {
    const before = window.location.href
    onTestFinished(() => window.history.replaceState(null, '', before))
    window.history.replaceState(null, '', path)
    render()

    await screen.findByTestId('gate-scroll-region', undefined, WAIT)
    expect(screen.queryByRole('button', { name: 'Open Settings' })).toBeNull()
  })

  it('holds the owner while a repair runs, so its failure shows before they leave', async () => {
    const missing = status({ installed: true, authenticated: true, initial_setup_complete: true, missing_agent_specs: ['kirocrew.json'] })
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(missing)
    let fail = (_: Error) => {}
    vi.mocked(api.repairKiroPrerequisiteSpecs).mockReturnValue(new Promise((_, reject) => { fail = reject }))
    render()

    expect(await openSettings()).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }))
    await waitFor(async () => expect(await openSettings()).toBeDisabled(), WAIT)

    await act(async () => fail(new Error('specs directory is not writable')))
    expect(await screen.findByTestId('kiro-gate-repair-error', undefined, WAIT)).toHaveTextContent('specs directory is not writable')
    await waitFor(async () => expect(await openSettings()).toBeEnabled(), WAIT)
  })

  it('brings the local Crew forward', async () => {
    rememberActivePane('work-box')
    onTestFinished(() => rememberActivePane(null))
    const store = createTestStore()
    store.dispatch(setActiveId('work-box'))
    render(store)
    fireEvent.click(await openSettings())
    expect(await screen.findByTestId('app-at')).toBeVisible()
    expect(recallActivePane()).toBeNull()
    expect(store.getState().instances.activeId).toBeNull()
  })

  it('stops the setup polling once left, and probes again for a closed LTS gate', async () => {
    const { queryClient } = render()
    const refetch = () => act(() => queryClient.refetchQueries({ queryKey: ['kiro-prerequisite'] }))
    const interval = (key: string) => {
      const query = queryClient.getQueryCache().find({ queryKey: [key] })!
      const every = query.observers[0].options.refetchInterval
      return typeof every === 'function' ? every(query) : every
    }
    await openSettings()
    await waitFor(() => expect(interval('acpBackends')).toBe(30_000), WAIT)
    expect(interval('kiro-prerequisite')).toBe(5_000)

    fireEvent.click(await openSettings())
    await screen.findByTestId('app-at')
    expect([interval('kiro-prerequisite'), interval('acpBackends')]).toEqual([30_000, false])
    await refetch()
    expect(api.kiroPrerequisite).toHaveBeenLastCalledWith(false)

    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status({ lts_login_required: true }))
    await refetch()
    expect(interval('kiro-prerequisite')).toBe(5_000)
    await refetch()
    expect(api.kiroPrerequisite).toHaveBeenLastCalledWith('auto')
  })

  it.each([
    { name: 'a teammate', overrides: { setup_allowed: false } },
    { name: 'a closed LTS gate', overrides: { lts_login_required: true } },
  ])('offers no way past the screen to $name', async ({ overrides }) => {
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status(overrides))
    render()

    await screen.findByRole('main', undefined, WAIT)
    await waitFor(() => expect(screen.queryByTestId('app-at')).toBeNull(), WAIT)
    expect(screen.queryByRole('button', { name: 'Open Settings' })).toBeNull()
  })
})
