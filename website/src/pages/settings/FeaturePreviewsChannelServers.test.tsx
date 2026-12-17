/**
 * Settings > Developer > Feature previews: the "Give each bot its own Slack app and full Slack tools" row.
 *
 * The switch is read once at gateway start, so a flip shows the restart pill and,
 * under the row, the restart button with what a restart stops. The row's own
 * restart settles it: accepted, the controls go away; refused, it says so; declined
 * at the running-work confirmation or never answered, the flip stays waiting. A tab switch (a remount) keeps
 * an unapplied flip on screen.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { WorkConfirmDeclined } from '../../utils/workInFlight'
import { FeaturePreviewsSection, resetChannelServersAtLoadForTests } from './FeaturePreviewsSection'
import { applyLockedControls } from '../../utils/editionLocks'

const SWITCH = 'Give each bot its own Slack app and full Slack tools'

function renderSection() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })}>
      <MemoryRouter initialEntries={['/settings']}>
        <FeaturePreviewsSection />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

async function flipOn() {
  renderSection()
  const toggle = await screen.findByRole('switch', { name: SWITCH })
  expect(toggle).toHaveAttribute('aria-checked', 'false')
  expect(screen.queryByTestId('channel-servers-restart')).toBeNull()
  await act(async () => { toggle.click() })
  await screen.findByTestId('channel-servers-restart')
}

function pressRestart() {
  return act(async () => { screen.getByTestId('channel-servers-restart-button').click() })
}

beforeEach(() => {
  localStorage.clear()
  applyLockedControls([])
  resetChannelServersAtLoadForTests()
  vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: false } as never)
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ dashboard: { feature_previews: {} } } as never)
  vi.spyOn(api, 'sharedCrewPreview').mockResolvedValue(null as never)
  vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
  vi.spyOn(api, 'status').mockResolvedValue({ channel_servers_configured: true } as never)
  vi.spyOn(api, 'getDecisionsConsent').mockResolvedValue({
    enabled: false, endpoint: '', configured_endpoint: '', permits: false,
  })
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('Feature previews: Channel servers', () => {
  it('shows the restart controls only once the switch is flipped', async () => {
    await flipOn()
    const controls = screen.getByTestId('channel-servers-restart')
    expect(controls).toHaveTextContent('If chats are running, you are asked before they stop.')
  })

  it('an accepted restart applies the flip and the controls go away', async () => {
    const restart = vi.spyOn(api, 'restartGateway').mockResolvedValue({} as never)
    await flipOn()
    await pressRestart()
    await waitFor(() => expect(screen.queryByTestId('channel-servers-restart')).toBeNull())
    expect(restart).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('channel-servers-restarted')).toHaveTextContent('Restarted.')
  })

  it('a refused restart says so and keeps the controls', async () => {
    vi.spyOn(api, 'restartGateway').mockRejectedValue(new ApiError(500, 'no'))
    await flipOn()
    await pressRestart()
    expect(await screen.findByTestId('channel-servers-restart-error')).toBeInTheDocument()
    expect(screen.getByTestId('channel-servers-restart')).toBeInTheDocument()
  })

  it('a declined confirmation changes nothing', async () => {
    vi.spyOn(api, 'restartGateway').mockRejectedValue(new WorkConfirmDeclined('kept running'))
    await flipOn()
    await pressRestart()
    await waitFor(() => expect(api.restartGateway).toHaveBeenCalled())
    expect(screen.queryByTestId('channel-servers-restart-error')).toBeNull()
    expect(screen.getByTestId('channel-servers-restart')).toBeInTheDocument()
  })

  it('a request that got no answer leaves the flip waiting and says it is unsure', async () => {
    vi.spyOn(api, 'restartGateway').mockRejectedValue(new TypeError('Failed to fetch'))
    await flipOn()
    await pressRestart()
    expect(await screen.findByTestId('channel-servers-restart-unanswered')).toBeInTheDocument()
    expect(screen.getByTestId('channel-servers-restart')).toBeInTheDocument()
    expect(screen.queryByTestId('channel-servers-restart-error')).toBeNull()
  })

  it('after a reload, a saved flip the gateway has not applied still asks for a restart', async () => {
    // The gateway started with the switch on; the saved value is off.
    vi.spyOn(api, 'status').mockResolvedValue({ channel_servers_at_start: true, channel_servers_configured: true } as never)
    renderSection()
    const toggle = await screen.findByRole('switch', { name: SWITCH })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(await screen.findByTestId('channel-servers-restart')).toBeInTheDocument()
  })

  it('a later status read from a restarted gateway replaces the first baseline', async () => {
    const status = vi.spyOn(api, 'status')
    status.mockResolvedValue({ channel_servers_at_start: false, channel_servers_configured: true } as never)
    await flipOn()
    cleanup()
    // Restarted outside this row: the new gateway started with the switch on.
    status.mockResolvedValue({ channel_servers_at_start: true, channel_servers_configured: true } as never)
    renderSection()
    const toggle = await screen.findByRole('switch', { name: SWITCH })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    await waitFor(() => expect(screen.queryByTestId('channel-servers-restart')).toBeNull())
  })

  it('with no server in config, turning on offers no restart', async () => {
    vi.spyOn(api, 'status').mockResolvedValue({ channel_servers_configured: false } as never)
    renderSection()
    const toggle = await screen.findByRole('switch', { name: SWITCH })
    await waitFor(() => expect(api.status).toHaveBeenCalled())
    await act(async () => { toggle.click() })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(screen.queryByTestId('channel-servers-restart')).toBeNull()
    expect(screen.getByTestId('channel-servers-setup-link')).toBeInTheDocument()
  })

  it('a status read that fails says so and still offers the restart', async () => {
    vi.spyOn(api, 'status').mockRejectedValue(new Error('offline'))
    await flipOn()
    expect(await screen.findByTestId('channel-servers-status-error')).toBeInTheDocument()
    expect(screen.getByTestId('channel-servers-restart-button')).toBeInTheDocument()
  })

  it('the setup line links to the Config page', async () => {
    renderSection()
    const link = await screen.findByTestId('channel-servers-setup-link')
    expect(link).toHaveAttribute('href', '/settings/developer/config')
    expect(link).toHaveTextContent('Developer > Config')
  })

  it('a tab switch keeps an unapplied flip on screen', async () => {
    await flipOn()
    cleanup()
    renderSection()
    expect(await screen.findByTestId('channel-servers-restart')).toBeInTheDocument()
  })
})
