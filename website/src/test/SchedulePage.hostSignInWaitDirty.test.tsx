import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useState } from 'react'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import { NavigationLeaveGuardProvider, useMayLeaveForNavigation, useNavigationStakeNow } from '../components/NavigationLeaveGuard'
import type { CronJob } from '../types'

// The sign-in wait switch on a blank create starts on. Turning it off and back
// on is no change, so the page must not refuse a leave for it.

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    createCron: vi.fn(),
    updateCron: vi.fn(),
    models: vi.fn().mockResolvedValue([]),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
  },
}))

function LeaveProbe() {
  const mayLeave = useMayLeaveForNavigation()
  const stakeNow = useNavigationStakeNow()
  const [answer, setAnswer] = useState('')
  return <button type="button" data-testid="leave-probe" onClick={() => setAnswer(`stake=${stakeNow()} leave=${mayLeave()}`)}>{answer}</button>
}

describe('SchedulePage blank create and the sign-in wait switch', () => {
  beforeEach(async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockReset().mockResolvedValue({ jobs: [{ id: 'job-1', name: 'Nightly report', schedule: 'every 1d', message: 'send report', enabled: true } as CronJob], default_tz: 'local', host_tz: 'UTC', host_sign_in: true })
  })

  it('lets the page go after the switch is turned off and back on', async () => {
    renderWithProviders(<NavigationLeaveGuardProvider><SchedulePage /><LeaveProbe /></NavigationLeaveGuardProvider>)
    fireEvent.click(await screen.findByRole('button', { name: /Add Job/ }))
    const dialog = await screen.findByRole('dialog')
    const sw = await within(dialog).findByRole('switch', { name: "Wait for this computer's sign-in" })

    fireEvent.click(sw)
    await waitFor(() => {
      fireEvent.click(screen.getByTestId('leave-probe'))
      expect(screen.getByTestId('leave-probe')).toHaveTextContent('stake=true leave=false')
    })

    fireEvent.click(sw)
    await waitFor(() => {
      fireEvent.click(screen.getByTestId('leave-probe'))
      expect(screen.getByTestId('leave-probe')).toHaveTextContent('stake=false leave=true')
    })
  })
})
