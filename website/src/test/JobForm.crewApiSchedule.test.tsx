/** The job form on a Crew API schedule.
 *
 *  Such a schedule runs as that API's own turn, which reads none of the chat,
 *  model, approval, minimal-context or channel settings, and the update refuses a
 *  new value for any of them. So the form offers none of them and its save sends
 *  none; an ordinary job keeps every one.
 */

import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { renderWithProviders } from './helpers'
import JobForm, { buildBody, parseJobDefaults } from '../components/JobForm'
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

/** The controls of the settings the run does not read, by accessible name. */
const UNUSED_CONTROLS = [
  'Model', 'Channel ID', 'Approval', 'Hide in chat', 'Start each run in a new chat',
  'Reopen the chat tab empty after you close it', 'Chat folder', 'Minimal context',
  'Fresh session each run',
]
/** The fields those controls save. */
const UNUSED_FIELDS = [
  'model', 'channel', 'channel_type', 'target_id', 'approval_mode', 'hide_in_chat',
  'new_chat_per_run', 'on_tab_close', 'chat_folder_id', 'minimal_context',
  'persistent_session',
]

function makeJob(overrides: Partial<CronJob> = {}): CronJob {
  return {
    id: 'cj1', name: 'Morning summary', message: 'Summarize', schedule: '', enabled: true,
    cron_expr: '0 9 * * *', agent: 'reviewer', ...overrides,
  } as CronJob
}

/** Saves after turning on each named switch: an edit sends only what moved. */
async function saveBody(job: CronJob, switches: string[]): Promise<Record<string, unknown>> {
  for (const name of switches) await userEvent.click(screen.getByLabelText(name))
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(api.updateCron).toHaveBeenCalledOnce())
  const [id, body] = vi.mocked(api.updateCron).mock.calls[0]
  expect(id).toBe(job.id)
  return body as Record<string, unknown>
}

beforeEach(() => {
  vi.mocked(api.chatFolders).mockReset()
  vi.mocked(api.chatFolders).mockResolvedValue([])
  vi.mocked(api.kirocrewConfig).mockReset()
  vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { folder_sort: 'custom' } })
  vi.mocked(api.updateCron).mockReset()
  vi.mocked(api.updateCron).mockResolvedValue({})
})

describe('the job form on a Crew API schedule', () => {
  it.each(['vertical', 'horizontal'] as const)('offers none of the settings its run does not read, and its save sends none (%s layout)', async (layout) => {
    const job = makeJob({ crew_api_schedule: true })
    renderWithProviders(<JobForm layout={layout} agents={[]} onSaved={() => {}} job={job} />)
    expect(await screen.findByLabelText('Name')).toBeInTheDocument()
    for (const name of UNUSED_CONTROLS) expect(screen.queryByLabelText(name)).toBeNull()
    // What the run does read stays.
    expect(screen.getByLabelText('Message')).toBeInTheDocument()
    expect(screen.getByLabelText('Strict schedule')).toBeInTheDocument()
    const body = await saveBody(job, ['Strict schedule'])
    for (const field of UNUSED_FIELDS) expect(body).not.toHaveProperty(field)
    expect(body).toHaveProperty('strict_schedule', true)
  })

  it('sends none of them from an edit that moved every one', () => {
    const job = makeJob({ crew_api_schedule: true })
    const opened = parseJobDefaults(job)
    const moved = {
      ...opened, model: 'other-model', channel: 'C1', approvalMode: 'auto', hideInChat: true,
      newChatPerRun: true, freshTab: true, chatFolderId: 'f1', minimalContext: true, freshSession: true,
    }
    const body = buildBody(moved, null, () => {}, { ...opened, tz: null })
    expect(body).not.toBeNull()
    for (const field of UNUSED_FIELDS) expect(body).not.toHaveProperty(field)
  })

  it('offers every one of them on an ordinary job, and sends those that moved', async () => {
    const job = makeJob()
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={job} />)
    expect(await screen.findByLabelText('Name')).toBeInTheDocument()
    for (const name of UNUSED_CONTROLS) expect(screen.getByLabelText(name)).toBeInTheDocument()
    const body = await saveBody(job, ['Minimal context', 'Hide in chat'])
    expect(body).toMatchObject({ minimal_context: true, hide_in_chat: true })
  })
})
