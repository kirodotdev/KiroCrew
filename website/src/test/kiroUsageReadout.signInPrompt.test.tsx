import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import React from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, notifyManager } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'
import { ApiError } from '../api/apiError'
import { useKiroUsageReadout } from '../shell/topbar/kiroUsageReadout'

/**
 * The capsule's quiet "Sign in to Kiro" segment: on a harness with no balance
 * here, a build that offers Kiro sign-in says when none is stored. It is read
 * from Crew's own sign-in status, never from the usage read, which off KAS goes
 * through kiro-cli and fails there by construction.
 */

vi.mock('../api/client', () => ({
  api: {
    sessionsUsage: vi.fn(),
    kirocrewConfig: vi.fn(),
    kasLoginStatus: vi.fn(),
    viewerOwnerOk: vi.fn(async () => true),
  },
}))

const offered = vi.hoisted(() => ({ value: true as boolean | undefined }))
vi.mock('../pages/developer/useKiroSignInOffered', () => ({
  useKiroSignInOffered: () => offered.value,
}))

const SIGNIN_REQUIRED = { usage: { available: false, reason: 'signin_required' } }

async function mount(acp_backend: string, authenticated: boolean, botOnKas = false, usage: object = SIGNIN_REQUIRED) {
  const { api } = await import('../api/client')
  vi.mocked(api).kirocrewConfig.mockResolvedValue({ agent: { acp_backend }, ...(botOnKas ? { kas_in_use: true } : {}) } as never)
  // Off KAS the usage read is refused (503 before kiro-cli is ready). With a Bot on
  // KAS it reads Crew's own sign-in: by default "sign in", as with none stored or
  // one that cannot refresh. An Error as `usage` makes that read fail.
  const read = botOnKas ? usage : new Error('kiro_prerequisite_required')
  if (read instanceof Error) vi.mocked(api).sessionsUsage.mockRejectedValue(read)
  else vi.mocked(api).sessionsUsage.mockResolvedValue(read as never)
  vi.mocked(api).kasLoginStatus.mockResolvedValue({ authenticated } as never)
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore()
  function Wrapper({ children }: { children: React.ReactNode }) {
    return <Provider store={store}><QueryClientProvider client={queryClient}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider></Provider>
  }
  const view = renderHook(() => useKiroUsageReadout(), { wrapper: Wrapper })
  await waitFor(() => expect(queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('success'))
  await waitFor(() => expect(queryClient.getQueryState(['kiro-usage'])?.status).toBe(read instanceof Error ? 'error' : 'success'))
  return { api, queryClient, ...view }
}

describe('the capsule says "Sign in to Kiro" off the Kiro harnesses', () => {
  beforeEach(async () => {
    // Each test sets its own answers; none carries over from the last test.
    const { api } = await import('../api/client')
    vi.mocked(api).kirocrewConfig.mockReset()
    vi.mocked(api).sessionsUsage.mockReset()
    vi.mocked(api).kasLoginStatus.mockReset()
  })

  afterEach(() => {
    offered.value = true
    vi.clearAllMocks()
  })

  it('shows on Claude when no Kiro sign-in is stored', async () => {
    const { result } = await mount('claude', false)
    await waitFor(() => expect(result.current.kiroSignInPrompt).toBe(true))
    expect(result.current.usageSegmentHidden).toBe(true)
  })

  it('shows on Claude beside a Bot on KAS when no Kiro sign-in is stored, in place of the credits dash', async () => {
    const { result } = await mount('claude', false, true)
    await waitFor(() => expect(result.current.kiroSignInPrompt).toBe(true))
    expect(result.current.kiroUsageState).toBe('signin-required')
    // The dash is not hidden: the header draws the prompt in its place.
    expect(result.current.usageSegmentHidden).toBe(false)
  })

  it('keeps the credits dash on Claude beside a Bot on KAS when the stored Kiro sign-in cannot refresh', async () => {
    // The read says "sign in" while the status still reports the sign-in stored:
    // the dash's modal names the re-sign-in, and Settings keeps its Credits card.
    // Synchronous notification, so the render each landed read causes has run
    // before the checks below.
    notifyManager.setScheduler(cb => cb())
    try {
      const { result, queryClient } = await mount('claude', true, true)
      await waitFor(() => expect(result.current.kiroUsageState).toBe('signin-required'))
      // The sign-in status read has landed, stored.
      await waitFor(() => expect(queryClient.getQueryState(['kas-login'])?.status).toBe('success'))
      expect(result.current.usageSegmentHidden).toBe(false)
      expect(result.current.kiroAccountEntry).toBe(true)
      expect(result.current.kiroSignInPrompt).toBe(false)
    } finally {
      notifyManager.setScheduler(cb => setTimeout(cb, 0))
    }
  })

  it('keeps the credits dash on Claude beside a Bot on KAS when the Kiro sign-in status cannot be read', async () => {
    const { api } = await import('../api/client')
    // Only a settled "none stored" replaces it; a failed status read is no verdict.
    vi.mocked(api).kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' }, kas_in_use: true } as never)
    vi.mocked(api).sessionsUsage.mockResolvedValue(SIGNIN_REQUIRED as never)
    vi.mocked(api).kasLoginStatus.mockRejectedValue(new Error('token store unreadable'))
    // Synchronous notification, so the render each landed read causes has run
    // before the checks below.
    notifyManager.setScheduler(cb => cb())
    try {
      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const store = createTestStore()
      function Wrapper({ children }: { children: React.ReactNode }) {
        return <Provider store={store}><QueryClientProvider client={queryClient}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider></Provider>
      }
      const { result } = renderHook(() => useKiroUsageReadout(), { wrapper: Wrapper })
      await waitFor(() => expect(queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('success'))
      await waitFor(() => expect(result.current.kiroUsageState).toBe('signin-required'))
      await waitFor(() => expect(queryClient.getQueryState(['kas-login'])?.status).toBe('error'))
      expect(result.current.usageSegmentHidden).toBe(false)
      expect(result.current.kiroSignInPrompt).toBe(false)
    } finally {
      notifyManager.setScheduler(cb => setTimeout(cb, 0))
    }
  })

  it('keeps the credits dash on Claude beside a Bot on KAS with no Kiro sign-in stored while the build\'s sign-in offer is unknown', async () => {
    // "Sign in to Kiro" cannot show yet, so the dash keeps the slot. Synchronous
    // notification, so the render each landed read causes has run before the
    // checks below.
    offered.value = undefined
    notifyManager.setScheduler(cb => cb())
    try {
      const { result, api } = await mount('claude', false, true)
      await waitFor(() => expect(result.current.kiroUsageState).toBe('signin-required'))
      // The owner read and any sign-in status read have both landed.
      await act(async () => {
        const reads = [...vi.mocked(api).viewerOwnerOk.mock.results, ...vi.mocked(api).kasLoginStatus.mock.results]
        await Promise.allSettled(reads.map(r => r.value))
      })
      expect(vi.mocked(api).kasLoginStatus).not.toHaveBeenCalled()
      expect(result.current.usageSegmentHidden).toBe(false)
      expect(result.current.kiroSignInPrompt).toBe(false)
    } finally {
      notifyManager.setScheduler(cb => setTimeout(cb, 0))
    }
  })

  it('keeps the kiro-cli "sign in" dash on Claude with nothing on KAS, and never reads Kiro Crew\'s sign-in for it', async () => {
    const { api } = await import('../api/client')
    // The read is kiro-cli's, so Kiro Crew's sign-in says nothing about it. Its
    // status would answer "none stored", which shows the quiet segment if read.
    vi.mocked(api).kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' } } as never)
    vi.mocked(api).sessionsUsage.mockResolvedValue(SIGNIN_REQUIRED as never)
    vi.mocked(api).kasLoginStatus.mockResolvedValue({ authenticated: false } as never)
    // Synchronous notification, so the render each landed read causes has run
    // before the checks below.
    notifyManager.setScheduler(cb => cb())
    try {
      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const store = createTestStore()
      function Wrapper({ children }: { children: React.ReactNode }) {
        return <Provider store={store}><QueryClientProvider client={queryClient}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider></Provider>
      }
      const { result } = renderHook(() => useKiroUsageReadout(), { wrapper: Wrapper })
      await waitFor(() => expect(queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('success'))
      await waitFor(() => expect(result.current.kiroUsageState).toBe('signin-required'))
      // The owner read and any sign-in status read have both landed.
      await act(async () => {
        const reads = [...vi.mocked(api).viewerOwnerOk.mock.results, ...vi.mocked(api).kasLoginStatus.mock.results]
        await Promise.allSettled(reads.map(r => r.value))
      })
      expect(result.current.usageSegmentHidden).toBe(false)
      expect(result.current.kiroSignInPrompt).toBe(false)
      expect(vi.mocked(api).kasLoginStatus).not.toHaveBeenCalled()
    } finally {
      notifyManager.setScheduler(cb => setTimeout(cb, 0))
    }
  })

  it.each([
    ['api-key', { usage: { available: false, reason: 'api_key' } }],
    ['none', { usage: { available: false } }],
    ['failed', new Error('usage read timed out')],
  ] as const)('keeps the %s credits dash on Claude beside a Bot on KAS, not "Sign in to Kiro"', async (state, usage) => {
    const { api } = await import('../api/client')
    // Synchronous notification, so the render each landed read causes has run
    // before the negative check below.
    notifyManager.setScheduler(cb => cb())
    try {
      const { result } = await mount('claude', false, true, usage)
      await waitFor(() => expect(result.current.kiroUsageState).toBe(state))
      expect(result.current.usageSegmentHidden).toBe(false)
      // The owner read and any sign-in status read have both landed.
      await act(async () => {
        const reads = [...vi.mocked(api).viewerOwnerOk.mock.results, ...vi.mocked(api).kasLoginStatus.mock.results]
        await Promise.allSettled(reads.map(r => r.value))
      })
      expect(result.current.kiroSignInPrompt).toBe(false)
      expect(vi.mocked(api).kasLoginStatus).not.toHaveBeenCalled()
    } finally {
      notifyManager.setScheduler(cb => setTimeout(cb, 0))
    }
  })

  it('turns a sign-in-required reading into the config-unreadable dash while the config read is refused, since which sign-in it names is unknown', async () => {
    const { api } = await import('../api/client')
    // The config read is the owner's; the usage read still answers other viewers.
    const message = 'owner authorization required'
    vi.mocked(api).kirocrewConfig.mockRejectedValue(new ApiError(403, message, JSON.stringify({ error: message, code: 'owner_only' })))
    vi.mocked(api).sessionsUsage.mockResolvedValue(SIGNIN_REQUIRED as never)
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = createTestStore()
    function Wrapper({ children }: { children: React.ReactNode }) {
      return <Provider store={store}><QueryClientProvider client={queryClient}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider></Provider>
    }
    const { result } = renderHook(() => useKiroUsageReadout(), { wrapper: Wrapper })
    await waitFor(() => expect(queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('error'))
    await waitFor(() => expect(queryClient.getQueryState(['kiro-usage'])?.status).toBe('success'))
    await waitFor(() => expect(result.current.kiroUsageState).toBe('config-unreadable'))
    expect(result.current.usageSegmentHidden).toBe(false)
  })

  it('keeps a sign-in-required reading loading until the config read lands, since which sign-in it names is not known yet', async () => {
    const { api } = await import('../api/client')
    // The usage read answers before the config read does, as on a dashboard reload.
    let resolveConfig!: (cfg: object) => void
    vi.mocked(api).kirocrewConfig.mockReturnValue(new Promise(resolve => { resolveConfig = resolve }) as never)
    vi.mocked(api).sessionsUsage.mockResolvedValue(SIGNIN_REQUIRED as never)
    vi.mocked(api).kasLoginStatus.mockResolvedValue({ authenticated: true } as never)
    // Synchronous notification, so the render each landed read causes has run
    // before the checks below.
    notifyManager.setScheduler(cb => cb())
    try {
      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      const store = createTestStore()
      function Wrapper({ children }: { children: React.ReactNode }) {
        return <Provider store={store}><QueryClientProvider client={queryClient}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider></Provider>
      }
      const { result } = renderHook(() => useKiroUsageReadout(), { wrapper: Wrapper })
      await waitFor(() => expect(queryClient.getQueryState(['kiro-usage'])?.status).toBe('success'))
      expect(vi.mocked(api).kirocrewConfig).toHaveBeenCalled()
      expect(queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('pending')
      expect(result.current.kiroUsageState).toBeNull()
      expect(result.current.usageSegmentHidden).toBe(false)
      await act(async () => {
        resolveConfig({ agent: { acp_backend: 'claude' }, kas_in_use: true })
      })
      await waitFor(() => expect(result.current.kiroUsageState).toBe('signin-required'))
    } finally {
      notifyManager.setScheduler(cb => setTimeout(cb, 0))
    }
  })

  it("stays away for a Shared Crew teammate, since signing the Crew in is the owner's", async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).viewerOwnerOk.mockResolvedValueOnce(false)
    // Synchronous notification, so the render each landed read causes has run
    // before the negative check below.
    notifyManager.setScheduler(cb => cb())
    try {
      const { result } = await mount('claude', false)
      await waitFor(() => expect(result.current.usageSegmentHidden).toBe(true))
      await waitFor(() => expect(vi.mocked(api).viewerOwnerOk).toHaveBeenCalled())
      // The owner read and any sign-in status read it raced have both landed.
      await act(async () => {
        const reads = [...vi.mocked(api).viewerOwnerOk.mock.results, ...vi.mocked(api).kasLoginStatus.mock.results]
        await Promise.allSettled(reads.map(r => r.value))
      })
      expect(result.current.kiroSignInPrompt).toBe(false)
    } finally {
      notifyManager.setScheduler(cb => setTimeout(cb, 0))
    }
  })

  it('stays away once a Kiro sign-in is stored, and shows no balance', async () => {
    const { result, api } = await mount('claude', true)
    await waitFor(() => expect(vi.mocked(api).kasLoginStatus).toHaveBeenCalled())
    await waitFor(() => expect(result.current.kiroSignInPrompt).toBe(false))
    expect(result.current.usageSegmentHidden).toBe(true)
  })

  it('stays away on a build that offers no Kiro sign-in, and never reads it', async () => {
    offered.value = false
    const { result, api } = await mount('claude', false)
    expect(result.current.kiroSignInPrompt).toBe(false)
    expect(vi.mocked(api).kasLoginStatus).not.toHaveBeenCalled()
  })

  it('leaves a Kiro harness to its own credits segment', async () => {
    const { result, api } = await mount('kiro', false)
    expect(result.current.kiroSignInPrompt).toBe(false)
    expect(vi.mocked(api).kasLoginStatus).not.toHaveBeenCalled()
  })
})
