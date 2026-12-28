import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, within, waitFor, fireEvent } from '@testing-library/react'
import { act } from 'react'
import { createTestStore, renderWithProviders } from './helpers'
import { triggerCronRefresh } from '../store/dashboardSlice'
import SchedulePage from '../pages/SchedulePage'
import type { CronJob } from '../types'

// The Schedule list tells a Bot's own schedule (`member_id` set) from the
// user's jobs. The user's jobs sit under "Your schedules" and the Bot jobs under
// "Bot schedules", one group per Bot whose header carries its face and name and
// links to its Bot page. A Bot job's Name cell names the Bot in its hover text, and a "by Bot"
// filter narrows the list to one Bot's group. The Bot comes from the members
// roster: a job's `member_id` is the Bot's durable id, which is the roster row's
// `slug`. A group whose Bot is gone shows its raw id, unlinked.

const mkJob = (overrides: Partial<CronJob> = {}): CronJob => ({
  id: 'job-1',
  name: 'Nightly report',
  schedule: 'every 1d',
  message: 'send report',
  enabled: true,
  ...overrides,
} as CronJob)

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    cronFolders: vi.fn().mockResolvedValue([]),
    deleteCron: vi.fn(),
    batchDeleteCron: vi.fn(),
    createCron: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    updateCron: vi.fn().mockResolvedValue({}),
    toggleCron: vi.fn().mockResolvedValue({}),
    runCron: vi.fn().mockResolvedValue({}),
    cronToChat: vi.fn().mockResolvedValue({}),
    cronHistoryAll: vi.fn().mockResolvedValue({ runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: 'kirocrew', default_template: 'kirocrew' }),
    members: vi.fn(),
    // The owner check behind Import from file (`useViewerIsNotOwner`): the owner.
    viewerOwnerOk: vi.fn(() => Promise.resolve(true)),
  },
}))

const ROSTER = [
  // `slug` is the persisted member_id once the crewmate has one.
  { name: 'radar', slug: 'member-radar-1', slot_key: '', running: false },
  { name: 'scout', slug: 'scout', slot_key: '', running: false },
]

const JOBS = [
  mkJob({ id: 'tpl', name: 'Template job', agent: 'kiro-review' }),
  mkJob({ id: 'radar-1', name: 'Radar triage', member_id: 'member-radar-1' }),
  mkJob({ id: 'scout-1', name: 'Scout sweep', member_id: 'scout' }),
  mkJob({ id: 'gone-1', name: 'Orphan job', member_id: 'member-gone' }),
]

async function renderList() {
  const { api } = await import('../api/client')
  vi.mocked(api).crons.mockResolvedValue({ jobs: JOBS })
  // The roster query sets its own `retry`, so a failed read retries once
  // before its notice shows. With the default delay that retry takes 1s, the
  // same as `findBy*`'s timeout, so the notice would be at the edge of it.
  renderWithProviders(<SchedulePage />, { queryDefaults: { retryDelay: 0 } })
  return screen.findByText('Radar triage')
}

/** The Name cell. Its hover text names the runner (the Bot, the agent, script or command) on line 2. */
const nameCell = (jobName: string) => screen.getByText(jobName).closest('td') as HTMLElement
const runnerOf = (jobName: string) => nameCell(jobName).getAttribute('title')!.split('\n')[1]

/** The Bot group header a job is listed under: the nearest group row above it. */
const groupOf = (jobName: string) => {
  let row = screen.getByText(jobName).closest('tr')!.previousElementSibling
  while (row && row.getAttribute('data-testid') !== 'schedule-bot-group') row = row.previousElementSibling
  return row as HTMLElement
}

/** Body rows in document order, by the text that names them. */
const rowOrder = () => [...document.querySelectorAll('tbody tr')].map(tr => {
  const id = tr.getAttribute('data-testid')
  return id === 'schedule-bot-group' ? `group:${tr.textContent}` : id ? id : tr.querySelectorAll('td')[1]?.textContent ?? ''
})

describe('Schedule list mate schedules', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    const { api } = await import('../api/client')
    vi.mocked(api).members.mockResolvedValue({ members: ROSTER })
  })

  it('lists the user jobs above one group per bot, each header linking to its bot', async () => {
    await renderList()
    await waitFor(() => expect(within(groupOf('Radar triage')).getByRole('link')).toBeInTheDocument())
    expect(screen.getByTestId('schedule-section-yours')).toHaveTextContent('Your schedules1')
    expect(screen.getByTestId('schedule-section-bots')).toHaveTextContent('Bot schedules3')
    const order = rowOrder()
    expect(order.indexOf('schedule-section-yours')).toBeLessThan(order.findIndex(t => t.startsWith('Template job')))
    expect(order.findIndex(t => t.startsWith('Template job'))).toBeLessThan(order.indexOf('schedule-section-bots'))
    expect(order.filter(t => t.startsWith('group:')).map(t => t.split(/\d/)[0])).toEqual(['group:member-gone', 'group:radar', 'group:scout'])
    const header = groupOf('Radar triage')
    expect(within(header).getByRole('link', { name: 'Open bot' })).toHaveAttribute('href', '/members?member=radar')
    const cell = nameCell('Radar triage')
    expect(cell.getAttribute('title')).toBe('Radar triage\nradar\nNo owning session')
    expect(within(cell).queryByRole('link')).toBeNull()
  })

  it('collapses one bot group from its header', async () => {
    await renderList()
    fireEvent.click(within(groupOf('Radar triage')).getByRole('button', { name: /radar/ }))
    await waitFor(() => expect(screen.queryByText('Radar triage')).toBeNull())
    expect(screen.getByText('Scout sweep')).toBeInTheDocument()
    expect(screen.getByText('Template job')).toBeInTheDocument()
  })

  it('leaves the jobs of a collapsed bot group out of select-all', async () => {
    await renderList()
    const radarToggle = within(groupOf('Radar triage')).getByRole('button', { name: /radar/ })
    fireEvent.click(radarToggle)
    await waitFor(() => expect(screen.queryByText('Radar triage')).toBeNull())
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all jobs' }))
    expect(screen.getByRole('checkbox', { name: 'Select Scout sweep' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Select Template job' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Select all jobs' })).toBeChecked()

    fireEvent.click(screen.getByRole('button', { name: /radar/ }))
    expect(await screen.findByRole('checkbox', { name: 'Select Radar triage' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Select all jobs' })).not.toBeChecked()
  })

  it('counts a bot job filed in a collapsed folder as visible for select-all', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Ops', order: 1 }])
    localStorage.setItem('kc-cron-folders-collapsed', JSON.stringify(['f1']))
    try {
      vi.mocked(api).crons.mockResolvedValue({ jobs: [
        mkJob({ id: 'own-f1', name: 'Folder user job', folder_id: 'f1' }),
        mkJob({ id: 'radar-f1', name: 'Radar triage', member_id: 'member-radar-1', folder_id: 'f1' }),
      ] })
      renderWithProviders(<SchedulePage />)
      await screen.findByText('Radar triage')
      await screen.findByLabelText('Expand folder Ops')
      expect(screen.queryByText('Folder user job')).toBeNull()

      fireEvent.click(screen.getByRole('checkbox', { name: 'Select all jobs' }))
      expect(screen.getByRole('checkbox', { name: 'Select Radar triage' })).toBeChecked()
      expect(screen.getByRole('checkbox', { name: 'Select all jobs' })).toBeChecked()

      // The user's own job in that folder stays hidden, so stays unselected.
      fireEvent.click(screen.getByLabelText('Expand folder Ops'))
      expect(await screen.findByRole('checkbox', { name: 'Select Folder user job' })).not.toBeChecked()
    } finally {
      localStorage.removeItem('kc-cron-folders-collapsed')
      vi.mocked(api).cronFolders.mockResolvedValue([])
    }
  })

  it('shows no section headers when no job belongs to a bot', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [JOBS[0]] })
    renderWithProviders(<SchedulePage />)
    await screen.findByText('Template job')
    expect(screen.queryByTestId('schedule-section-yours')).toBeNull()
    expect(screen.queryByTestId('schedule-bot-group')).toBeNull()
  })

  it('shows bot groups without section headers when every job belongs to a bot', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: JOBS.filter(j => j.member_id) })
    renderWithProviders(<SchedulePage />)
    await screen.findByText('Radar triage')
    expect(screen.queryByTestId('schedule-section-yours')).toBeNull()
    expect(screen.queryByTestId('schedule-section-bots')).toBeNull()
    expect(screen.getAllByTestId('schedule-bot-group')).toHaveLength(3)
  })

  it('names a template job by its agent and links nothing', async () => {
    await renderList()
    expect(runnerOf('Template job')).toBe('kiro-review')
    expect(within(nameCell('Template job')).queryByRole('link')).toBeNull()
  })

  it('drops a mate filter whose mate no longer owns a listed job', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: JOBS })
    const store = createTestStore()
    renderWithProviders(<SchedulePage />, { store })
    await screen.findByText('Radar triage')
    fireEvent.click(await screen.findByLabelText('Filter by bot'))
    fireEvent.click(await screen.findByRole('option', { name: /radar/ }))
    await waitFor(() => expect(screen.queryByText('Scout sweep')).toBeNull())

    // Radar's last schedule is deleted elsewhere; the list reloads.
    vi.mocked(api).crons.mockResolvedValue({ jobs: JOBS.filter(j => j.id !== 'radar-1') })
    act(() => { store.dispatch(triggerCronRefresh()) })

    expect(await screen.findByText('Scout sweep')).toBeInTheDocument()
    expect(screen.getByText('Template job')).toBeInTheDocument()
    expect(screen.getByLabelText('Filter by bot')).toHaveTextContent('All bots')
  })

  it('finds a mate job by the display name its row shows', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).members.mockResolvedValue({ members: [
      { ...ROSTER[0], display_name: 'Radar Bot' },
      ROSTER[1],
    ] })
    await renderList()
    await waitFor(() => expect(groupOf('Radar triage')).toHaveTextContent('Radar Bot'))
    fireEvent.change(screen.getByPlaceholderText('Filter jobs…'), { target: { value: 'Radar Bot' } })
    await waitFor(() => expect(screen.queryByText('Scout sweep')).toBeNull())
    expect(screen.getByText('Radar triage')).toBeInTheDocument()
    expect(runnerOf('Radar triage')).toBe('Radar Bot')
  })

  it('names nobody when two roster rows share the stored slug', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).members.mockResolvedValue({ members: [
      ...ROSTER,
      { name: 'Radar Legacy', slug: 'member-radar-1', slot_key: '', running: false },
    ] })
    await renderList()
    await waitFor(() => expect(within(groupOf('Scout sweep')).getByRole('link')).toBeInTheDocument())
    const header = groupOf('Radar triage')
    expect(within(header).getByText('member-radar-1')).toBeInTheDocument()
    expect(within(header).queryByRole('link')).toBeNull()
  })

  it('shows the raw id, unlinked, for a mate that is gone', async () => {
    await renderList()
    expect(runnerOf('Orphan job')).toBe('member-gone')
    const header = groupOf('Orphan job')
    expect(within(header).getByText('member-gone')).toBeInTheDocument()
    expect(within(header).queryByRole('link')).toBeNull()
  })

  it('reports a failed mate roster, keeps raw ids, and recovers on retry', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).members.mockRejectedValue(new Error('Members request failed (HTTP 500)'))
    await renderList()

    const notice = await screen.findByTestId('schedule-crewmate-roster-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent('Could not load your bots.')
    expect(notice).toHaveTextContent('Members request failed (HTTP 500)')
    for (const job of JOBS.filter(j => j.member_id)) {
      expect(runnerOf(job.name)).toBe(job.member_id)
      const header = groupOf(job.name)
      expect(within(header).getByText(job.member_id!)).toBeInTheDocument()
      expect(within(header).queryByRole('link')).toBeNull()
    }
    expect(screen.queryByLabelText('Filter by bot')).toBeNull()

    vi.mocked(api).members.mockResolvedValue({ members: ROSTER })
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

    expect(await within(groupOf('Radar triage')).findByRole('link', { name: 'Open bot' })).toHaveAttribute('href', '/members?member=radar')
    expect(await screen.findByLabelText('Filter by bot')).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByTestId('schedule-crewmate-roster-error')).toBeNull())
  })

  it('keeps the mate roster notice, its message and a focused, inert Retry up while the retry runs', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).members.mockRejectedValue(new Error('Members request failed (HTTP 500)'))
    await renderList()
    await screen.findByTestId('schedule-crewmate-roster-error')

    let settle!: (v: { members: typeof ROSTER }) => void
    vi.mocked(api).members.mockReturnValue(new Promise(resolve => { settle = resolve }))
    const callsBefore = vi.mocked(api).members.mock.calls.length
    const retry = screen.getByRole('button', { name: 'Retry' })
    retry.focus()
    fireEvent.click(retry)

    await waitFor(() => expect(retry).toHaveAttribute('aria-disabled', 'true'))
    expect(retry).toBeInTheDocument()
    expect(retry).toHaveFocus()
    expect(retry).toHaveAttribute('aria-busy', 'true')
    expect(screen.getByTestId('schedule-crewmate-roster-error')).toHaveTextContent('Members request failed (HTTP 500)')
    fireEvent.click(retry)
    expect(vi.mocked(api).members.mock.calls.length).toBe(callsBefore + 1)

    await act(async () => { settle({ members: ROSTER }) })
    await waitFor(() => expect(screen.queryByTestId('schedule-crewmate-roster-error')).toBeNull())
    expect(await within(groupOf('Radar triage')).findByRole('link', { name: 'Open bot' })).toBeInTheDocument()
  })

  it('the mate filter narrows the list to one mate', async () => {
    await renderList()
    fireEvent.click(await screen.findByLabelText('Filter by bot'))
    fireEvent.click(await screen.findByRole('option', { name: /radar/ }))
    await waitFor(() => expect(screen.queryByText('Scout sweep')).toBeNull())
    expect(screen.getByText('Radar triage')).toBeInTheDocument()
    expect(screen.queryByText('Template job')).toBeNull()
    expect(screen.queryByText('Orphan job')).toBeNull()
  })

  // A re-read of a default-agent readout that never loaded clears `error`
  // while it runs (the failed read re-reads every 30s): the notice and its
  // message hold through it.
  it('keeps the default-agent notice and its message up while the failed read re-reads', async () => {
    const { api } = await import('../api/client')
    const answer = { default_agent: 'kirocrew', default_template: 'kirocrew' }
    vi.mocked(api).defaultAgent.mockRejectedValue(new Error('Default agent read failed (HTTP 500)'))
    try {
      vi.mocked(api).crons.mockResolvedValue({ jobs: JOBS })
      const { queryClient } = renderWithProviders(<SchedulePage />)
      expect(await screen.findByTestId('schedule-default-agent-error', {}, { timeout: 5000 })).toHaveTextContent('Default agent read failed (HTTP 500)')
      vi.mocked(api).defaultAgent.mockReturnValue(new Promise(() => {}))
      const calls = vi.mocked(api).defaultAgent.mock.calls.length
      void queryClient.refetchQueries({ queryKey: ['default-agent'] })
      await waitFor(() => expect(vi.mocked(api).defaultAgent.mock.calls.length).toBe(calls + 1))
      expect(queryClient.getQueryState(['default-agent'])?.fetchStatus).toBe('fetching')
      expect(screen.getByTestId('schedule-default-agent-error')).toHaveTextContent('Default agent read failed (HTTP 500)')
    } finally {
      vi.mocked(api).defaultAgent.mockResolvedValue(answer)
    }
  })

  it('offers no mate filter when no job belongs to a mate', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [JOBS[0]] })
    renderWithProviders(<SchedulePage />)
    await screen.findByText('Template job')
    expect(screen.queryByLabelText('Filter by bot')).toBeNull()
  })
})
