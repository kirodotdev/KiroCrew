/** Tests for the job form's "Reopen the chat tab empty after you close it" switch (issue #33952).
 *
 *  The switch is `on_tab_close`: on (`fresh`), the first run after the person
 *  closed the job's tab reopens it with none of its earlier messages; off
 *  (`resume`, the default), the tab comes back with its history. Only a job
 *  whose runs share one tab has a tab to reopen, so it is refused otherwise.
 */

import { screen, waitFor } from '@testing-library/react'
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
    chatFolders: vi.fn(),
    kirocrewConfig: vi.fn(),
  },
}))

const SWITCH = 'Reopen the chat tab empty after you close it'

function makeJob(overrides: Partial<CronJob> = {}): CronJob {
  return {
    id: 'ft1', name: 'queue summary', message: 'Summarize the queue.', schedule: '', enabled: true,
    cron_expr: '0 9 * * *', ...overrides,
  } as CronJob
}

beforeEach(() => {
  vi.mocked(api.chatFolders).mockResolvedValue([])
  vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { folder_sort: 'custom' } })
  vi.mocked(api.createCron).mockResolvedValue({})
  vi.mocked(api.updateCron).mockResolvedValue({})
})

describe('the fresh-tab switch', () => {
  it('starts off and creates a job that reopens its tab empty', async () => {
    const onSaved = vi.fn()
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} />)
    await userEvent.type(await screen.findByLabelText('Name'), 'queue summary')
    await userEvent.type(screen.getByLabelText('Message'), 'Summarize the queue.')
    const toggle = screen.getByLabelText(SWITCH)
    expect(toggle).not.toBeChecked()
    await userEvent.click(toggle)
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.createCron).toHaveBeenCalledWith(expect.objectContaining({ on_tab_close: 'fresh' }))
  })

  it('loads a saved fresh job and saves turning it off', async () => {
    const onSaved = vi.fn()
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={makeJob({ on_tab_close: 'fresh' })} />)
    const toggle = await screen.findByLabelText(SWITCH)
    expect(toggle).toBeChecked()
    await userEvent.click(toggle)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenCalledWith('ft1', expect.objectContaining({ on_tab_close: 'resume' }))
  })

  it('refuses the switch on a job with no tab of its own, and says why', async () => {
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob({ persistent_session: false })} />)
    const toggle = await screen.findByLabelText(SWITCH)
    // The switch is a `role="switch"` div, so its disabled state is aria-disabled.
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByText('Only a job whose runs all post to one chat tab has a tab to reopen.')).toBeVisible()
  })

  it('refuses the switch on a job that starts a new chat per run', async () => {
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob({ persistent_session: false, new_chat_per_run: true })} />)
    expect(await screen.findByLabelText(SWITCH)).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByText('Only a job whose runs all post to one chat tab has a tab to reopen.')).toBeVisible()
  })

  it('names Hide in chat as the reason on a hidden job', async () => {
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob({ hide_in_chat: true })} />)
    expect(await screen.findByLabelText(SWITCH)).toHaveAttribute('aria-disabled', 'true')
    // The same sentence is the new-chat-per-run switch's reason, so a hidden job shows it twice.
    expect(screen.getAllByText('Turn off “Hide in chat” to use this. A hidden job\'s runs open no chat tab.')).toHaveLength(2)
  })

  it('names the missing tab, not Hide in chat, on a hidden job with no tab of its own', async () => {
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob({ hide_in_chat: true, persistent_session: false })} />)
    expect(await screen.findByLabelText(SWITCH)).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByText('Only a job whose runs all post to one chat tab has a tab to reopen.')).toBeVisible()
  })
})
