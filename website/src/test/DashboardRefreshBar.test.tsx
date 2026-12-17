// @vitest-environment jsdom
/**
 * The Dashboard tab's Refresh bar: hidden for a page with no refresh scripts,
 * each script's age shown, and the button held after a press.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { api } from '../api/client'
import { renderWithProviders } from './helpers'
import DashboardRefreshBar from '../pages/members/DashboardRefreshBar'

const source = (type: string, extra: Record<string, unknown> = {}) => ({
  type, every_min: 10, at: null, stale_after: null, failed_at: null, last_error: null, ...extra,
})

describe('DashboardRefreshBar', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('draws nothing for a page with no refresh scripts', async () => {
    const read = vi.spyOn(api, 'memberDashboardRefreshState').mockResolvedValue({ sources: [], wait_s: 0 })
    renderWithProviders(<DashboardRefreshBar slug="ada" member="Ada" />)
    await waitFor(() => expect(read).toHaveBeenCalled())
    expect(screen.queryByTestId('dashboard-refresh-bar')).toBeNull()
  })

  it('shows each source and holds the button after a press', async () => {
    vi.spyOn(api, 'memberDashboardRefreshState').mockResolvedValue({
      sources: [source('ci', { at: new Date(Date.now() - 3 * 60_000).toISOString() }), source('tickets'), source('deploys', { failed_at: '2026-01-01T00:00:00Z' })],
      wait_s: 0,
    })
    const press = vi.spyOn(api, 'memberDashboardRefresh').mockResolvedValue({ sources: [source('ci')], wait_s: 30, started: 1 })
    renderWithProviders(<DashboardRefreshBar slug="ada" member="Ada" />)
    const lines = await screen.findAllByTestId('dashboard-refresh-source')
    expect(lines.map((l) => l.textContent)).toEqual([
      expect.stringMatching(/^ci · updated /),
      'tickets · no data yet',
      'deploys · last run failed',
    ])
    const button = screen.getByTestId('dashboard-refresh-button')
    expect(button).not.toBeDisabled()
    fireEvent.click(button)
    await waitFor(() => expect(press).toHaveBeenCalledWith('ada', 'Ada'))
    await waitFor(() => expect(screen.getByTestId('dashboard-refresh-button')).toBeDisabled())
  })
})
