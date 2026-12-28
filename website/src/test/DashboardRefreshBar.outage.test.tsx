// @vitest-environment jsdom
/**
 * The summary list's Retry hides while its read notice waits for the connection
 * banner, whose Retry is the one on screen during an outage.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { screen } from '@testing-library/react'
import { api } from '../api/client'
import { renderWithProviders } from './helpers'
import DashboardRefreshBar from '../pages/members/DashboardRefreshBar'

const stand = vi.hoisted(() => ({ value: 'shown' as 'shown' | 'waits' | 'hidden' }))
vi.mock('../hooks/useOutageStand', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/useOutageStand')>()),
  useOutageStand: () => stand.value,
}))

const source = { type: 'ci', every_min: 10, at: null, stale_after: null, failed_at: null, last_error: null }

describe('DashboardRefreshBar during an outage', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(api, 'viewerOwnerOk').mockResolvedValue(true)
    vi.spyOn(api, 'memberDashboardRefreshState').mockResolvedValue({
      sources: [source], wait_s: 0, summaries: [], summaries_unreadable: true, summary_calls_an_hour: 24,
    })
  })

  it('shows the summary list Retry when the notice is shown', async () => {
    stand.value = 'shown'
    renderWithProviders(<DashboardRefreshBar slug="ada" member="Ada" />)
    expect(await screen.findByTestId('dashboard-refresh-summaries-retry')).toBeInTheDocument()
  })

  it('hides the summary list Retry while the notice waits', async () => {
    stand.value = 'waits'
    renderWithProviders(<DashboardRefreshBar slug="ada" member="Ada" />)
    await screen.findByTestId('dashboard-refresh-button')
    expect(screen.queryByTestId('dashboard-refresh-summaries-retry')).toBeNull()
  })
})
