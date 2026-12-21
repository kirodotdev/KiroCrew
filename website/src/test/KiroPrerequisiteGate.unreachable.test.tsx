/**
 * KiroPrerequisiteGate: a setup screen whose status re-read gets no answer (the
 * gateway stopped, or the forward to it dropped) gives way to "Can't reach the
 * gateway" once the quiet-reconnect grace is over, and comes back once the
 * gateway answers again.
 */
import { act, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import KiroPrerequisiteGate from '../components/KiroPrerequisiteGate'
import { renderWithProviders } from './helpers'

vi.mock('../api/client', async () => ({
  ApiError: (await import('../api/apiError')).ApiError,
  api: {
    kiroPrerequisite: vi.fn(),
    repairKiroPrerequisiteSpecs: vi.fn(),
    kirocrewConfig: vi.fn(),
    acpBackends: vi.fn(),
    acpBackendRecheck: vi.fn(),
    patchConfig: vi.fn(),
  },
}))

vi.mock('../providers/adapters/acp', () => ({ clearCachedModels: vi.fn(), rereadModelsAfterSwitch: vi.fn() }))

import { api } from '../api/client'
import { status } from './KiroPrerequisiteGateTestUtils'
import { QUIET_RECONNECT_GRACE_MS } from '../utils/reconnectBackoff'

const WAITING = /continues on its own once Kiro CLI is installed/
// Lost-run bound: two chained queries (the setup status, then the config read
// it turns on) resolve before the setup page shows.
const CHAIN = { timeout: 10_000 }

describe('KiroPrerequisiteGate with an unreachable gateway', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    vi.mocked(api.kirocrewConfig).mockResolvedValue({ agent: { acp_backend: 'kiro' } })
    vi.mocked(api.acpBackends).mockResolvedValue({ backends: [] })
  })
  afterEach(() => { vi.useRealTimers() })

  it('hides the cached setup page behind the gateway-offline notice after the grace, then shows it again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status())
    const rendered = renderWithProviders(
      <KiroPrerequisiteGate><div>Dashboard loaded</div></KiroPrerequisiteGate>,
      { outsideApp: true },
    )
    const page = await screen.findByText(WAITING, {}, CHAIN)

    vi.mocked(api.kiroPrerequisite).mockRejectedValue(new TypeError('Failed to fetch'))
    await rendered.queryClient.invalidateQueries({ queryKey: ['kiro-prerequisite'] })
    await waitFor(() => expect(rendered.queryClient.getQueryState(['kiro-prerequisite'])?.status).toBe('error'))
    // Make sure the render that reads the error has committed.
    await act(async () => {})

    // A drop shorter than the grace keeps the screen, as the app does.
    expect(screen.queryByTestId('host-offline')).not.toBeInTheDocument()
    expect(page).toBeVisible()
    act(() => { vi.advanceTimersByTime(QUIET_RECONNECT_GRACE_MS) })
    vi.useRealTimers()

    expect(screen.getByTestId('host-offline')).toBeInTheDocument()
    expect(screen.getByText("Can't reach the gateway.")).toBeInTheDocument()
    // Hidden, not unmounted, so what the user typed on the screen stays.
    expect(page).not.toBeVisible()

    vi.mocked(api.kiroPrerequisite).mockResolvedValue(status())
    await rendered.queryClient.invalidateQueries({ queryKey: ['kiro-prerequisite'] })

    await waitFor(() => expect(screen.queryByTestId('host-offline')).not.toBeInTheDocument())
    expect(screen.getByText(WAITING)).toBe(page)
    expect(page).toBeVisible()
    expect(screen.queryByText('Dashboard loaded')).not.toBeInTheDocument()
  })
})
