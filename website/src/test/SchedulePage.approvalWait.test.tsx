import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import JobLogsView from '../components/JobLogsView'
import { api } from '../api/client'

/** A run whose agent asks for an approval: the page shows the request beside Running, as the run may wait or go on. */

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    approvals: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    cronHistory: vi.fn().mockResolvedValue({ runs: [], total: 0 }),
  },
}))

const WAITS = 'Waiting for your approval'
const running = (id: string) => ({ id, name: id, schedule: 'every 1d', message: 'go', enabled: true, is_running: true, running_since: 1_770_000_000 })

const review = (inside: HTMLElement) => {
  const link = within(inside).getByRole('link', { name: 'Review' })
  expect(link).toHaveAttribute('href', '/notifications?note=1770000060.25')
  return link
}

describe('a run that waits for an approval', () => {
  beforeEach(() => {
    vi.mocked(api.crons).mockResolvedValue({ jobs: [running('job-1'), running('job-2')] } as never)
    vi.mocked(api.approvals).mockResolvedValue([{ id: 'other', ts: 1 }, { id: 'req-1', job_id: 'job-1', ts: 1_770_000_060.25 }, { id: 'req-2', job_id: 'job-1', ts: 1_770_000_090 }])
  })

  it('says so in its own row, and leaves the other row alone', async () => {
    renderWithProviders(<SchedulePage />)
    // Chain: the job list answers, its rows mount, the approval list answers.
    const row = (await screen.findByText(WAITS, undefined, { timeout: 5000 })).closest('tr') as HTMLElement
    expect(within(row).getByText('job-1')).toBeInTheDocument()
    expect(within(row).getByText('Running')).toBeInTheDocument()
    expect(screen.getAllByText('Running')).toHaveLength(2)
    fireEvent.click(review(row))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('says so on its Logs, and not on those of another job', async () => {
    renderWithProviders(<><JobLogsView jobId="job-1" isRunning /><JobLogsView jobId="job-2" isRunning /></>)
    const banner = (await screen.findByText(WAITS)).closest('div') as HTMLElement
    review(banner)
    expect(within(banner).getByText('Currently running…')).toBeInTheDocument()
    expect(screen.getAllByText('Currently running…')).toHaveLength(2)
  })

  it.each([
    ['row', <SchedulePage key="row" />, 'Running'],
    ['Logs', <JobLogsView key="logs" jobId="job-1" isRunning />, 'Currently running…'],
  ])('links the next request in its %s once the oldest is answered, and says only that it runs after the last', async (_where, ui, runs) => {
    vi.mocked(api.crons).mockResolvedValue({ jobs: [running('job-1')] } as never)
    const { queryClient } = renderWithProviders(ui)
    // Chain: the job list answers, its row mounts, the approval list answers.
    await screen.findByText(WAITS, undefined, { timeout: 5000 })
    expect(screen.getByText(runs)).toBeInTheDocument()
    act(() => { queryClient.setQueryData(['global-approvals'], [{ id: 'req-2', job_id: 'job-1', ts: 1_770_000_090 }]) })
    await waitFor(() => expect(screen.getByRole('link', { name: 'Review' })).toHaveAttribute('href', '/notifications?note=1770000090'))
    act(() => { queryClient.setQueryData(['global-approvals'], []) })
    await waitFor(() => expect(screen.queryByText(WAITS)).not.toBeInTheDocument())
    expect(screen.getByText(runs)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Review' })).not.toBeInTheDocument()
  })

  it.each([
    ['page', <SchedulePage key="page" />],
    ['Logs', <JobLogsView key="logs" jobId="job-1" isRunning />],
  ])('says on the %s that the requests could not be read, through a new try, until one succeeds', async (_where, ui) => {
    vi.mocked(api.approvals).mockRejectedValue(new Error('HTTP 502'))
    const { queryClient } = renderWithProviders(ui)
    // Chain: the job list answers, its rows mount, the approval list fails.
    const notice = await screen.findByTestId('job-approvals-error', undefined, { timeout: 5000 })
    expect(notice).toHaveTextContent('Approvals HTTP 502')
    let answer: (rows: []) => void = () => {}
    vi.mocked(api.approvals).mockReturnValue(new Promise(resolve => { answer = resolve }))
    act(() => { void queryClient.invalidateQueries({ queryKey: ['global-approvals'] }) })
    await waitFor(() => expect(queryClient.isFetching({ queryKey: ['global-approvals'] })).toBe(1))
    expect(screen.getByTestId('job-approvals-error')).toHaveTextContent('Approvals HTTP 502')
    await act(async () => { answer([]) })
    await waitFor(() => expect(screen.queryByTestId('job-approvals-error')).not.toBeInTheDocument())
  })

  it('reads nothing and shows no failure for a job that does not run', async () => {
    vi.mocked(api.approvals).mockClear().mockRejectedValue(new Error('HTTP 502'))
    renderWithProviders(<JobLogsView jobId="job-1" />)
    await screen.findByText('No execution history yet')
    expect(api.approvals).not.toHaveBeenCalled()
    expect(screen.queryByTestId('job-approvals-error')).not.toBeInTheDocument()
  })
})
