/**
 * KiroPrerequisiteGate's first-run Kiro sign-in hold (`FirstRunSignInHold`): on a
 * page load that began before first-run setup finished, the gateway's
 * `chat_needs_sign_in` (`GET /api/kas-bundle`) holds the app, mounted and
 * hidden, behind the full-screen sign-in, which has a Skip. A returning user is
 * never held.
 */
import { useState } from 'react'
import { notifyManager } from '@tanstack/react-query'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import KiroPrerequisiteGate from '../components/KiroPrerequisiteGate'
import { useFirstRunSignInHeld } from '../components/FirstRunSignInHold'
import { applyShortList } from '../store/dashboard/shortList'
import type { ChatSlot } from '../types'
import { createTestStore, renderWithProviders } from './helpers'

vi.mock('../utils/clipboard', () => ({
  copyToClipboard: vi.fn().mockResolvedValue(true),
  copyCode: vi.fn(),
}))

vi.mock('../api/client', async () => ({
  ApiError: (await import('../api/apiError')).ApiError,
  api: {
    kiroPrerequisite: vi.fn(),
    repairKiroPrerequisiteSpecs: vi.fn(),
    updateKiroPrerequisiteCli: vi.fn(),
    kirocrewConfig: vi.fn(),
    acpBackends: vi.fn(),
    acpBackendRecheck: vi.fn(),
    patchConfig: vi.fn(),
    kasLoginStatus: vi.fn(),
    kasBundleStatus: vi.fn(),
    reportOnboardingStep: vi.fn(),
    viewerOwnerOk: vi.fn(async () => true),
  },
}))

vi.mock('../providers/adapters/acp', () => ({ clearCachedModels: vi.fn(), rereadModelsAfterSwitch: vi.fn() }))

import { api } from '../api/client'
import type { KiroPrerequisiteStatus } from '../api/client'
import { status } from './KiroPrerequisiteGateTestUtils'

const firstRun = { installed: true, ready: true, initial_setup_complete: false }
const returning = { ...firstRun, initial_setup_complete: true }
const signedOut = { authenticated: false, provider: null, identity: null, transport: 'loopback' as const }
const signedIn = { authenticated: true, provider: 'Google', identity: 'social', transport: 'loopback' as const }
// Lost-run bound: three chained queries (the setup status, the gateway's answer,
// then the sign-in status) resolve before the screen settles.
const CHAIN = { timeout: 10_000 }
const CHOOSER = { name: 'Continue with Google' }
const SKIP = { name: 'Skip for now' }

// Stands in for App: reads the hold the way App's overlay container reads it.
function AppStub() {
  const held = useFirstRunSignInHeld()
  return <div data-held={held}>Dashboard loaded</div>
}

// An answer the user is typing and has not saved, as on first run's "Tell Kiro about you".
function RoleField() {
  const [role, setRole] = useState('')
  return <input aria-label="Your role" value={role} onChange={e => setRole(e.target.value)} />
}

const renderGate = (queryDefaults?: Record<string, unknown>, app = <AppStub />, store = createTestStore()) =>
  renderWithProviders(<KiroPrerequisiteGate>{app}</KiroPrerequisiteGate>, { queryDefaults, store })

// The session list a page shows first: one chat that holds `messages`.
const chatWith = (key: string, messages: number) =>
  applyShortList({ rows: [{ key, messages, running: false } as ChatSlot], partial: false })

// The status request has answered and React has rendered from it.
async function settledStatus() {
  await waitFor(() => expect(api.kiroPrerequisite).toHaveBeenCalled(), CHAIN)
  await act(async () => {
    await vi.mocked(api.kiroPrerequisite).mock.results[0].value
  })
}

// At least `reads` bundle reads have been made, every one has answered (or
// failed), and React has rendered from them. A first-run load makes two: the
// early read that decides whether the app may paint, then the hold's own.
async function settledBundle(reads: number) {
  await waitFor(() => expect(vi.mocked(api.kasBundleStatus).mock.calls.length).toBeGreaterThanOrEqual(reads), CHAIN)
  await act(async () => {
    await Promise.allSettled(vi.mocked(api.kasBundleStatus).mock.results.map(r => r.value))
  })
}

async function refetch(queryClient: ReturnType<typeof renderGate>['queryClient'], key: string) {
  await act(async () => {
    await queryClient.refetchQueries({ queryKey: [key] })
  })
}

const storedKeys = () => Array.from({ length: localStorage.length }, (_, i) => localStorage.key(i)).sort()

const nextStatus = (overrides: Partial<KiroPrerequisiteStatus>) =>
  vi.mocked(api.kiroPrerequisite).mockResolvedValue(status(overrides))

const signInNeeded = (needed: boolean) =>
  vi.mocked(api.kasBundleStatus).mockResolvedValue({ chat_needs_sign_in: needed } as never)

describe('KiroPrerequisiteGate first-run Kiro sign-in hold', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kas' } })
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [] })
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedOut)
    // Observers are notified on a timer by default. Synchronous notification lets
    // `act` flush the render a resolved query causes, so a test that read the
    // status has also seen the gate render from it.
    notifyManager.setScheduler((cb) => cb())
  })
  afterEach(() => {
    notifyManager.setScheduler((cb) => setTimeout(cb, 0))
    vi.mocked(api.viewerOwnerOk).mockReset()
  })

  it('holds a first run behind the sign-in, with a Skip', async () => {
    nextStatus(firstRun)
    signInNeeded(true)
    renderGate()
    expect(await screen.findByRole('button', CHOOSER, CHAIN)).toBeInTheDocument()
    expect(screen.getByRole('button', SKIP)).toBeInTheDocument()
    expect(screen.getByText('Dashboard loaded')).not.toBeVisible()
    expect(screen.getByText('Dashboard loaded')).toHaveAttribute('data-held', 'true')
  })

  it('Skip renders the app and keeps it mounted through later reads', async () => {
    nextStatus(firstRun)
    signInNeeded(true)
    const { queryClient } = renderGate()
    const skip = await screen.findByRole('button', SKIP, CHAIN)
    const stored = storedKeys()
    fireEvent.click(skip)
    const admitted = screen.getByText('Dashboard loaded')
    await waitFor(() => expect(admitted).toBeVisible(), CHAIN)
    // Skip saves nothing: the gateway still says a sign-in is needed.
    expect(storedKeys()).toEqual(stored)
    expect(api.patchConfig).not.toHaveBeenCalled()
    await refetch(queryClient, 'kiro-prerequisite')
    await refetch(queryClient, 'kas-bundle')
    await refetch(queryClient, 'kas-login')
    expect(queryClient.getQueryData(['kas-bundle'])).toMatchObject({ chat_needs_sign_in: true })
    expect(screen.getByText('Dashboard loaded')).toBe(admitted)
    expect(admitted).toBeVisible()
    expect(admitted).toHaveAttribute('data-held', 'false')
    expect(screen.queryByRole('button', CHOOSER)).not.toBeInTheDocument()
  })

  it('keeps what the user typed before the answer through the hold and its Skip', async () => {
    nextStatus(firstRun)
    let answer!: (value: { chat_needs_sign_in: boolean }) => void
    vi.mocked(api.kasBundleStatus).mockReturnValue(new Promise(resolve => { answer = resolve }) as never)
    // The early read says the built-in engine is off, so the app paints while the hold's own read is pending.
    vi.mocked(api.kasBundleStatus).mockResolvedValueOnce({ engine_choice: 'kiro_cli', chat_needs_sign_in: false } as never)
    renderGate(undefined, <RoleField />)
    await waitFor(() => expect(api.kasBundleStatus).toHaveBeenCalledTimes(2), CHAIN)
    const role = await screen.findByRole('textbox', { name: 'Your role' }, CHAIN)
    fireEvent.change(role, { target: { value: 'Data engineer' } })
    await act(async () => {
      answer({ chat_needs_sign_in: true })
    })
    const skip = await screen.findByRole('button', SKIP, CHAIN)
    expect(role).not.toBeVisible()
    fireEvent.click(skip)
    await waitFor(() => expect(role).toBeVisible(), CHAIN)
    expect(screen.getByRole('textbox', { name: 'Your role' })).toBe(role)
    expect(role).toHaveValue('Data engineer')
  })

  it('never holds a returning user, even signed out', async () => {
    nextStatus(returning)
    signInNeeded(true)
    renderGate()
    await settledStatus()
    expect(screen.getByText('Dashboard loaded')).toBeVisible()
    expect(screen.queryByRole('button', CHOOSER)).not.toBeInTheDocument()
    // At most the early read that decides the paint while the status was pending; never the hold's own.
    expect(vi.mocked(api.kasBundleStatus).mock.calls.length).toBeLessThanOrEqual(1)
    expect(api.kasLoginStatus).not.toHaveBeenCalled()
  })

  it("never holds a Shared Crew teammate, since signing the Crew in is the owner's", async () => {
    vi.mocked(api.viewerOwnerOk).mockResolvedValueOnce(false)
    nextStatus(firstRun)
    signInNeeded(true)
    renderGate()
    await settledStatus()
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled(), CHAIN)
    await act(async () => {
      await vi.mocked(api.viewerOwnerOk).mock.results[0].value
    })
    await settledBundle(2)
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(screen.getByText('Dashboard loaded')).toHaveAttribute('data-held', 'false')
    expect(screen.queryByRole('button', CHOOSER)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', SKIP)).not.toBeInTheDocument()
  })

  it('keeps holding after the first-run marker is written mid-load', async () => {
    nextStatus(firstRun)
    signInNeeded(true)
    const { queryClient } = renderGate()
    expect(await screen.findByRole('button', CHOOSER, CHAIN)).toBeInTheDocument()
    nextStatus(returning)
    await refetch(queryClient, 'kiro-prerequisite')
    expect(queryClient.getQueryData(['kiro-prerequisite'])).toMatchObject({ initial_setup_complete: true })
    expect(screen.getByRole('button', CHOOSER)).toBeInTheDocument()
    expect(screen.getByText('Dashboard loaded')).not.toBeVisible()
  })

  it('admits once a sign-in is stored, and a later signed-out read keeps the app', async () => {
    nextStatus(firstRun)
    signInNeeded(true)
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedIn)
    const { queryClient } = renderGate()
    await settledStatus()
    await waitFor(() => expect(api.kasLoginStatus).toHaveBeenCalled(), CHAIN)
    const admitted = screen.getByText('Dashboard loaded')
    await waitFor(() => expect(admitted).toBeVisible(), CHAIN)
    // Another reader of the sign-in status (the sign-in notice, the Settings card)
    // brings a sign-out made elsewhere into the shared cache.
    act(() => {
      queryClient.setQueryData(['kas-login'], signedOut)
    })
    expect(screen.getByText('Dashboard loaded')).toBe(admitted)
    expect(admitted).toBeVisible()
    expect(screen.queryByRole('button', CHOOSER)).not.toBeInTheDocument()
  })

  it('admits when the sign-in status cannot be read', async () => {
    nextStatus(firstRun)
    signInNeeded(true)
    vi.mocked(api.kasLoginStatus).mockRejectedValue(new Error('token_store_failed'))
    renderGate()
    await settledStatus()
    await waitFor(() => expect(api.kasLoginStatus).toHaveBeenCalled(), CHAIN)
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(screen.queryByTestId('kas-login-status-error')).not.toBeInTheDocument()
  })

  it('holds nothing when the gateway cannot say whether a sign-in is needed', async () => {
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockRejectedValue(new Error('kas_bundle_status_failed'))
    renderGate()
    await settledStatus()
    await settledBundle(2)
    expect(screen.getByText('Dashboard loaded')).toBeVisible()
    expect(screen.queryByRole('button', CHOOSER)).not.toBeInTheDocument()
    expect(api.kasLoginStatus).not.toHaveBeenCalled()
  })

  it('does not hold an app already shown unheld when the field turns on', async () => {
    nextStatus(firstRun)
    signInNeeded(false)
    const { queryClient } = renderGate()
    await settledStatus()
    await settledBundle(2)
    const admitted = screen.getByText('Dashboard loaded')
    // Another reader of the field (the chat's sign-in prompt) brings a later
    // answer into the shared cache.
    act(() => {
      queryClient.setQueryData(['kas-bundle'], { chat_needs_sign_in: true })
    })
    expect(screen.getByText('Dashboard loaded')).toBe(admitted)
    expect(admitted).toBeVisible()
    expect(api.kasLoginStatus).not.toHaveBeenCalled()
  })

  it('with the built-in engine on, hides the app while the first-run answer is still being read', async () => {
    nextStatus(firstRun)
    let answer!: (value: { chat_needs_sign_in: boolean }) => void
    vi.mocked(api.kasBundleStatus).mockReturnValue(new Promise(resolve => { answer = resolve }) as never)
    vi.mocked(api.kasBundleStatus).mockResolvedValueOnce({ engine_choice: 'engine', chat_needs_sign_in: false } as never)
    renderGate()
    await waitFor(() => expect(api.kasBundleStatus).toHaveBeenCalledTimes(2), CHAIN)
    const app = screen.getByText('Dashboard loaded')
    expect(app).not.toBeVisible()
    expect(app).toHaveAttribute('data-held', 'true')
    await act(async () => {
      answer({ chat_needs_sign_in: false })
    })
    await waitFor(() => expect(app).toBeVisible(), CHAIN)
    expect(app).toHaveAttribute('data-held', 'false')
  })

  it('hides a new home until setup is decided, and shows one whose list names a chat with a message', async () => {
    vi.mocked(api.kiroPrerequisite).mockReturnValue(new Promise(() => {}) as never)
    vi.mocked(api.kasBundleStatus).mockResolvedValue({ engine_choice: 'engine', chat_needs_sign_in: true } as never)
    const store = createTestStore()
    renderGate(undefined, undefined, store)
    await settledBundle(1)
    const app = screen.getByText('Dashboard loaded')
    expect(app).not.toBeVisible()
    // The empty chat a new home's first page opens.
    act(() => { store.dispatch(chatWith('new', 0)) })
    expect(app).not.toBeVisible()
    act(() => { store.dispatch(chatWith('old', 2)) })
    expect(app).toBeVisible()
    expect(app).toHaveAttribute('data-held', 'false')
  })

  it('keeps a home with chats on screen while the gateway decides, and still shows the setup it asks for', async () => {
    nextStatus(firstRun)
    let answer!: (value: { engine_choice: string; chat_needs_sign_in: boolean }) => void
    vi.mocked(api.kasBundleStatus).mockReturnValue(new Promise(resolve => { answer = resolve }) as never)
    // The early read has said the built-in engine is on; the hold's own read is pending.
    vi.mocked(api.kasBundleStatus).mockResolvedValueOnce({ engine_choice: 'engine', chat_needs_sign_in: true } as never)
    const store = createTestStore()
    store.dispatch(chatWith('old', 2))
    renderGate(undefined, undefined, store)
    await waitFor(() => expect(api.kasBundleStatus).toHaveBeenCalledTimes(2), CHAIN)
    await act(async () => { await vi.mocked(api.kasBundleStatus).mock.results[0].value })
    const app = screen.getByText('Dashboard loaded')
    expect(app).toBeVisible()
    await act(async () => { answer({ engine_choice: 'engine', chat_needs_sign_in: true }) })
    expect(await screen.findByRole('heading', { name: 'How do you want to start?' }, CHAIN)).toBeInTheDocument()
    expect(app).not.toBeVisible()
  })

  it('with the built-in engine off, paints the app at once while the first-run answer is still being read', async () => {
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockReturnValue(new Promise(() => {}) as never)
    vi.mocked(api.kasBundleStatus).mockResolvedValueOnce({ engine_choice: 'kiro_cli', chat_needs_sign_in: false } as never)
    renderGate()
    await waitFor(() => expect(api.kasBundleStatus).toHaveBeenCalledTimes(2), CHAIN)
    // The early read's "off" has answered; the hold's own read never does.
    await act(async () => {
      await vi.mocked(api.kasBundleStatus).mock.results[0].value
    })
    const app = screen.getByText('Dashboard loaded')
    expect(app).toBeVisible()
    expect(app).toHaveAttribute('data-held', 'false')
  })

  it('with the built-in engine on, shows the harness setup instead, and Set up later admits', async () => {
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockResolvedValue(
      { enabled: true, engine_choice: 'engine', chat_needs_sign_in: true } as never,
    )
    renderGate()
    expect(await screen.findByRole('heading', { name: 'How do you want to start?' }, CHAIN)).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: /Builder ID/ }, CHAIN)).toBeInTheDocument()
    expect(screen.getByTestId('harness-setup-bring-your-harness')).toBeInTheDocument()
    expect(screen.queryByRole('button', SKIP)).not.toBeInTheDocument()
    expect(screen.getByText('Dashboard loaded')).not.toBeVisible()
    fireEvent.click(screen.getByTestId('harness-setup-later'))
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(api.patchConfig).not.toHaveBeenCalled()
  })

  it('with the built-in engine on, a failed save stays on the two choices and says so', async () => {
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockResolvedValue(
      { enabled: true, engine_choice: 'engine', chat_needs_sign_in: true } as never,
    )
    vi.mocked(api.patchConfig).mockRejectedValue(new Error('failed to write config file'))
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedIn)
    renderGate()
    await screen.findByRole('heading', { name: 'How do you want to start?' }, CHAIN)
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, CHAIN))
    expect(await screen.findByTestId('harness-setup-save-error', {}, CHAIN)).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'How do you want to start?' })).toBeInTheDocument()
    expect(screen.queryByTestId('harness-setup-ready')).not.toBeInTheDocument()
    expect(screen.getByTestId('harness-setup-continue-with-kiro')).toBeInTheDocument()
  })

  it('with the built-in engine on, a saved pick drops the old harness model list', async () => {
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockResolvedValue(
      { enabled: true, engine_choice: 'engine', chat_needs_sign_in: true } as never,
    )
    vi.mocked(api.patchConfig).mockResolvedValue({} as never)
    // The helper drops the saved list and the query (useAvailableModels.savedList.test.tsx).
    const { rereadModelsAfterSwitch } = await import('../providers/adapters/acp')
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedIn)
    renderGate()
    await screen.findByRole('heading', { name: 'How do you want to start?' }, CHAIN)
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, CHAIN))
    await waitFor(() => expect(rereadModelsAfterSwitch).toHaveBeenCalled(), CHAIN)
    expect(api.patchConfig).toHaveBeenCalledWith('agent.acp_backend', 'kas')
  })

  it('with the built-in engine on, someone who may not do setup gets no harness step', async () => {
    nextStatus({ ...firstRun, setup_allowed: false })
    vi.mocked(api.kasBundleStatus).mockResolvedValue(
      { enabled: true, engine_choice: 'engine', chat_needs_sign_in: false } as never,
    )
    renderGate()
    await settledStatus()
    await settledBundle(2)
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(screen.queryByTestId('harness-setup-later')).not.toBeInTheDocument()
  })

  it('with the built-in engine on, a teammate known only after the answer is let go from the harness step', async () => {
    let owner!: (ok: boolean) => void
    vi.mocked(api.viewerOwnerOk).mockReturnValueOnce(new Promise<boolean>(resolve => { owner = resolve }))
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockResolvedValue(
      { enabled: true, engine_choice: 'engine', chat_needs_sign_in: true } as never,
    )
    renderGate()
    await settledStatus()
    await settledBundle(2)
    // The hold has latched the harness step before the owner read answers.
    expect(await screen.findByRole('heading', { name: 'How do you want to start?' }, CHAIN)).toBeInTheDocument()
    await act(async () => {
      owner(false)
    })
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(screen.getByText('Dashboard loaded')).toHaveAttribute('data-held', 'false')
    expect(screen.queryByTestId('harness-setup-later')).not.toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'How do you want to start?' })).not.toBeInTheDocument()
    expect(api.reportOnboardingStep).not.toHaveBeenCalled()
  })

  it('with the built-in engine off, keeps the plain sign-in hold', async () => {
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockResolvedValue(
      { enabled: false, engine_choice: 'kiro_cli', chat_needs_sign_in: true } as never,
    )
    renderGate()
    expect(await screen.findByRole('button', SKIP, CHAIN)).toBeInTheDocument()
    expect(screen.queryByTestId('harness-setup-later')).not.toBeInTheDocument()
  })

  it('decides from the answer read when setup admits, not one cached on the setup screen', async () => {
    nextStatus({ installed: true, acp_supported: false })
    signInNeeded(true)
    // The shipped client's default: a cached answer stays fresh until something refetches it.
    const { queryClient } = renderGate({ staleTime: Infinity })
    await screen.findByRole('button', { name: 'Update Kiro CLI' }, CHAIN)
    // An earlier reader of the field left the setup screen's answer in the shared cache.
    await act(async () => {
      await queryClient.prefetchQuery({ queryKey: ['kas-bundle'], queryFn: () => api.kasBundleStatus() })
    })
    expect(queryClient.getQueryData(['kas-bundle'])).toMatchObject({ chat_needs_sign_in: true })
    // Setup finished on kiro-cli, so the next chat runs on its relay.
    nextStatus(firstRun)
    signInNeeded(false)
    await refetch(queryClient, 'kiro-prerequisite')
    await settledBundle(3)
    expect(screen.getByText('Dashboard loaded')).toBeVisible()
    expect(screen.queryByRole('button', CHOOSER)).not.toBeInTheDocument()
    expect(api.kasLoginStatus).not.toHaveBeenCalled()
  })
})

describe('first run counts how the person got past its first page', () => {
  const engineOn = { enabled: true, engine_choice: 'engine', chat_needs_sign_in: true }
  const reports = () => vi.mocked(api.reportOnboardingStep).mock.calls.map(([sent]) => sent)

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kas' } })
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [] })
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedOut)
    vi.mocked(api.patchConfig).mockResolvedValue({} as never)
    vi.mocked(api.reportOnboardingStep).mockResolvedValue(undefined as never)
    notifyManager.setScheduler((cb) => cb())
  })
  afterEach(() => {
    notifyManager.setScheduler((cb) => setTimeout(cb, 0))
  })

  it('Skip on the sign-in is one skip', async () => {
    nextStatus(firstRun)
    signInNeeded(true)
    renderGate()
    fireEvent.click(await screen.findByRole('button', SKIP, CHAIN))
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(reports()).toEqual([{ step: 'start', action: 'skip' }])
  })

  it('a sign-in made on the page is one sign-in', async () => {
    nextStatus(firstRun)
    signInNeeded(true)
    const { queryClient } = renderGate()
    await screen.findByRole('button', CHOOSER, CHAIN)
    expect(reports()).toEqual([])
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedIn)
    await refetch(queryClient, 'kas-login')
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(reports()).toEqual([{ step: 'start', action: 'sign_in' }])
  })

  it('an admission the person did not choose is not an answer', async () => {
    nextStatus(firstRun)
    signInNeeded(true)
    // A sign-in already stored, then one whose status cannot be read.
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedIn)
    const first = renderGate()
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    first.unmount()
    vi.mocked(api.kasLoginStatus).mockRejectedValue(new Error('token_store_failed'))
    renderGate()
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(reports()).toEqual([])
  })

  it('a returning user, never held, reports nothing', async () => {
    nextStatus(returning)
    signInNeeded(true)
    renderGate()
    await settledStatus()
    expect(screen.getByText('Dashboard loaded')).toBeVisible()
    expect(reports()).toEqual([])
  })

  it('with the built-in engine on, Set up later is one skip', async () => {
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engineOn as never)
    renderGate()
    fireEvent.click(await screen.findByTestId('harness-setup-later', {}, CHAIN))
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(reports()).toEqual([{ step: 'start', action: 'skip' }])
  })

  it('with the built-in engine on, a saved Kiro sign-in is one sign-in, and Start chatting adds nothing', async () => {
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engineOn as never)
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedIn)
    renderGate()
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, CHAIN))
    fireEvent.click(await screen.findByTestId('harness-setup-start', {}, CHAIN))
    await waitFor(() => expect(screen.getByText('Dashboard loaded')).toBeVisible(), CHAIN)
    expect(reports()).toEqual([{ step: 'start', action: 'sign_in' }])
  })

  it('with the built-in engine on, a save that fails is not an answer yet', async () => {
    nextStatus(firstRun)
    vi.mocked(api.kasBundleStatus).mockResolvedValue(engineOn as never)
    vi.mocked(api.kasLoginStatus).mockResolvedValue(signedIn)
    vi.mocked(api.patchConfig).mockRejectedValue(new Error('failed to write config file'))
    renderGate()
    fireEvent.click(await screen.findByTestId('harness-setup-continue-with-kiro', {}, CHAIN))
    expect(await screen.findByTestId('harness-setup-save-error', {}, CHAIN)).toBeInTheDocument()
    expect(reports()).toEqual([])
  })
})
