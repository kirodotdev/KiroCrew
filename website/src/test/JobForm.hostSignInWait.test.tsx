/** The job form's "Wait for this computer's sign-in" switch.
 *
 *  It exists only on an edition with a host sign-in (the board's `host_sign_in`
 *  for a new job, the job's own field for a stored one), and only for an agent
 *  job: a script or command job never waits.
 */

import { fireEvent, screen, waitFor } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import JobForm, { buildBody, parseJobDefaults } from '../components/JobForm'
import type { CronJob } from '../types'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    updateCron: vi.fn(),
    createCron: vi.fn(),
    crons: vi.fn(),
    models: vi.fn().mockResolvedValue({ models: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    chatFolders: vi.fn().mockResolvedValue([]),
    kirocrewConfig: vi.fn().mockResolvedValue({}),
  },
}))

const LABEL = "Wait for this computer's sign-in"
const board = (host_sign_in?: boolean) => ({ jobs: [], default_tz: 'local', host_tz: 'UTC', host_sign_in })
const job = (over: Partial<CronJob>) => ({ id: 'j', name: 'n', message: 'm', schedule: '', enabled: true, every_secs: 3600, ...over }) as CronJob

describe('the sign-in wait switch', () => {
  beforeEach(() => {
    vi.mocked(api.updateCron).mockReset().mockResolvedValue({})
    vi.mocked(api.crons).mockReset().mockResolvedValue(board(true))
  })

  it.each([true, false])('does not overwrite an untouched %s after a refresh', async value => {
    const onSaved = vi.fn()
    const current = job({ wait_for_host_sign_in: value })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} job={current} onSaved={onSaved} />)
    await screen.findByRole('switch', { name: LABEL })
    rerender(<JobForm layout="vertical" agents={[]} job={{ ...current, wait_for_host_sign_in: !value }} onSaved={onSaved} />)
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'renamed' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).not.toHaveProperty('wait_for_host_sign_in')
  })

  it.each([true, false])('sends a changed %s switch', async value => {
    const onSaved = vi.fn()
    renderWithProviders(<JobForm layout="vertical" agents={[]} job={job({ wait_for_host_sign_in: value })} onSaved={onSaved} />)
    fireEvent.click(await screen.findByRole('switch', { name: LABEL }))
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenCalledWith('j', expect.objectContaining({ wait_for_host_sign_in: !value }))
  })

  it.each([true, false, null])('creates with %s sending only a choice that differs from on', value => {
    const form = { ...parseJobDefaults(job({})), waitForHostSignIn: value }
    const body = buildBody(form, 'UTC', vi.fn())
    if (value === false) expect(body).toHaveProperty('wait_for_host_sign_in', false)
    else expect(body).not.toHaveProperty('wait_for_host_sign_in')
  })

  it('a new job whose switch is turned off and back on is not dirty', async () => {
    const onDirtyChange = vi.fn()
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} onDirtyChange={onDirtyChange} />)
    const sw = await screen.findByRole('switch', { name: LABEL })
    fireEvent.click(sw)
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(true))
    fireEvent.click(sw)
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(false))
  })

  it('starts on for a new job where the edition has a host sign-in', async () => {
    vi.mocked(api.crons).mockResolvedValue(board(true))
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} />)
    expect(await screen.findByRole('switch', { name: LABEL })).toBeChecked()
  })

  it('is absent on a new job where the edition has none', async () => {
    vi.mocked(api.crons).mockResolvedValue(board(false))
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} />)
    await waitFor(() => expect(api.crons).toHaveBeenCalled())
    await screen.findByLabelText('Chat folder')
    expect(screen.queryByText(LABEL)).toBeNull()
  })

  it('is absent on a script job even when the job carries the field', async () => {
    vi.mocked(api.crons).mockResolvedValue(board(true))
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={job({ script: '~/a.py:run', wait_for_host_sign_in: true })} />)
    await waitFor(() => expect(api.crons).toHaveBeenCalled())
    expect(screen.queryByText(LABEL)).toBeNull()
  })

  it('is absent on a stored reminder, whose row the board sends without the field', async () => {
    vi.mocked(api.crons).mockResolvedValue(board(true))
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={job({})} />)
    await waitFor(() => expect(api.crons).toHaveBeenCalled())
    await screen.findByLabelText('Chat folder')
    expect(screen.queryByText(LABEL)).toBeNull()
  })
})
