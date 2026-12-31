/** The job form's interval fields for an interval they can only show rounded.
 *
 *  `kirocrew cron add --every 90` stores 90 s, which the minutes/hours/days
 *  fields show as 2 minutes. The form says so beside the fields, and a save
 *  that did not touch them keeps the stored interval.
 */

import { screen, waitFor, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { renderWithProviders } from './helpers'
import JobForm from '../components/JobForm'
import type { CronJob } from '../types'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    updateCron: vi.fn(),
    createCron: vi.fn(),
    models: vi.fn().mockResolvedValue({ models: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
  },
}))

function makeJob(every_secs: number): CronJob {
  return { id: 'iv1', name: 'poller', message: 'Check the timestamp.', schedule: '', enabled: true, every_secs } as CronJob
}

const note = 'The saved interval is 1m 30s. It is shown rounded here, and saving keeps 1m 30s unless you change the interval.'

describe('an interval the job form can only show rounded', () => {
  it.each(['vertical', 'horizontal'] as const)('is named beside the fields until they change, %s layout', async layout => {
    renderWithProviders(<JobForm layout={layout} agents={[]} onSaved={() => {}} job={makeJob(90)} />)
    const count = await screen.findByLabelText('Interval amount')
    expect(count).toHaveValue(2)
    expect(count).toHaveAccessibleDescription(note)
    fireEvent.change(count, { target: { value: '3' } })
    expect(screen.queryByText(note)).toBeNull()
  })

  it('is named for the interval the form opened with, not one a refresh brings', async () => {
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob(60)} />)
    const count = await screen.findByLabelText('Interval amount')
    rerender(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob(90)} />)
    fireEvent.change(count, { target: { value: '2' } })
    // A save sends 120 s now, so no note may promise to keep 90 s.
    expect(screen.queryByText(note)).toBeNull()
  })

  it('is dropped once a refresh brings another interval', async () => {
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob(90)} />)
    expect(await screen.findByLabelText('Interval amount')).toHaveAccessibleDescription(note)
    rerender(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob(3600)} />)
    // The job runs hourly now, and a save leaves that as stored.
    await waitFor(() => expect(screen.queryByText(note)).toBeNull())
  })

  it('gets no note when it is a whole number of minutes', async () => {
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob(5400)} />)
    const count = await screen.findByLabelText('Interval amount')
    expect(count).not.toHaveAttribute('aria-describedby')
  })

  it('survives a rename saved through the form', async () => {
    const onSaved = vi.fn()
    vi.mocked(api.updateCron).mockResolvedValue({})
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={makeJob(90)} />)
    const name = await screen.findByLabelText('Name')
    await userEvent.clear(name)
    await userEvent.type(name, 'renamed')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    // The interval is left out, so the stored 90 s stays.
    expect(api.updateCron).toHaveBeenCalledWith('iv1', { name: 'renamed' })
  })
})
