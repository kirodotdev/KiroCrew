/** A schedule refusal ("Select at least one day", "Enter a valid 5-field cron
 *  expression") clears once the schedule is fixed or no longer shown, rather
 *  than staying on screen until the next submit. Other errors stay. */

import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { renderWithProviders } from './helpers'
import JobForm from '../components/JobForm'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    updateCron: vi.fn(),
    createCron: vi.fn(),
    models: vi.fn().mockResolvedValue([]),
    chatFolders: vi.fn().mockResolvedValue([]),
  },
}))

const DAY_ERROR = 'Select at least one day'
const CRON_ERROR = 'Enter a valid 5-field cron expression'

const renderForm = (prefill: Record<string, unknown>) =>
  renderWithProviders(
    <JobForm layout="vertical" agents={[]} defaultAgent="" onSaved={() => {}} prefill={{ name: 'a', message: 'm', ...prefill } as never} />,
  )

const create = () => userEvent.click(screen.getByRole('button', { name: 'Create' }))

describe('JobForm schedule errors', () => {
  beforeEach(() => {
    vi.mocked(api.createCron).mockReset()
  })

  it('clears "Select at least one day" once a day is picked', async () => {
    renderForm({ schedMode: 'weekly', weekDays: [] })
    await create()
    expect(await screen.findByText(DAY_ERROR)).toBeInTheDocument()
    const group = screen.getByRole('group', { name: 'Days of the week' })
    await userEvent.click(within(group).getAllByRole('button')[0])
    await waitFor(() => expect(screen.queryByText(DAY_ERROR)).not.toBeInTheDocument())
    expect(api.createCron).not.toHaveBeenCalled()
  })

  it('clears the cron refusal once five fields are typed', async () => {
    renderForm({ schedMode: 'cron', cronExpr: '' })
    await create()
    expect(await screen.findByText(CRON_ERROR)).toBeInTheDocument()
    await userEvent.type(screen.getByRole('textbox', { name: 'Cron expression' }), '0 9 * * 1')
    await waitFor(() => expect(screen.queryByText(CRON_ERROR)).not.toBeInTheDocument())
  })

  it('keeps the cron refusal while the text has four fields', async () => {
    renderForm({ schedMode: 'cron', cronExpr: '' })
    await create()
    expect(await screen.findByText(CRON_ERROR)).toBeInTheDocument()
    await userEvent.type(screen.getByRole('textbox', { name: 'Cron expression' }), '0 9 * *')
    expect(screen.getByText(CRON_ERROR)).toBeInTheDocument()
  })

  it('clears a schedule refusal when the schedule mode changes', async () => {
    renderForm({ schedMode: 'weekly', weekDays: [] })
    await create()
    expect(await screen.findByText(DAY_ERROR)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('combobox', { name: 'Schedule' }))
    await userEvent.click(await screen.findByRole('option', { name: 'Cron expression' }))
    await waitFor(() => expect(screen.queryByText(DAY_ERROR)).not.toBeInTheDocument())
  })

  it('keeps a Name refusal when a day is picked', async () => {
    renderForm({ name: '', schedMode: 'weekly', weekDays: [] })
    await create()
    expect(await screen.findByText('Name is required')).toBeInTheDocument()
    const group = screen.getByRole('group', { name: 'Days of the week' })
    await userEvent.click(within(group).getAllByRole('button')[0])
    expect(screen.getByText('Name is required')).toBeInTheDocument()
  })

  it('sends the same request body for a valid weekly and a valid cron job', async () => {
    vi.mocked(api.createCron).mockResolvedValue({ ok: true } as never)
    const weekly = renderForm({ schedMode: 'weekly', weekDays: [1] })
    await create()
    await waitFor(() => expect(api.createCron).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.createCron).mock.calls[0][0]).toMatchObject({ name: 'a', message: 'm', cron: '0 9 * * 1' })
    weekly.unmount()
    renderForm({ schedMode: 'cron', cronExpr: ' 0 9 * * 1-5 ' })
    await create()
    await waitFor(() => expect(api.createCron).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.createCron).mock.calls[1][0]).toMatchObject({ name: 'a', message: 'm', cron: '0 9 * * 1-5' })
  })
})
