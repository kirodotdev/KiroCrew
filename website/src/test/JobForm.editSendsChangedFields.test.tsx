/** An edit's Save sends only the fields the owner changed (#59824).
 *
 *  `PATCH /api/crons/{id}` writes every key it is sent. The form opens on the
 *  job as it was, so sending an untouched control back would undo a change
 *  made since, such as an agent's `cron_update` of `minimal_context`,
 *  `hide_in_chat` or the interval.
 */

import { screen, waitFor, fireEvent } from '@testing-library/react'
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
    chatFolders: vi.fn().mockResolvedValue([]),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
  },
}))

function makeJob(overrides: Partial<CronJob> = {}): CronJob {
  return {
    id: 'ed1', name: 'poller', message: 'Check it.', schedule: 'every 1h', enabled: true,
    every_secs: 3600, timeout_secs: 1800, ...overrides,
  } as CronJob
}

const baselineOf = (job: CronJob) => ({ ...parseJobDefaults(job), tz: job.timezone || null })
const edit = (job: CronJob, moved: Partial<ReturnType<typeof parseJobDefaults>>, tz: string | null = job.timezone || null) =>
  buildBody({ ...parseJobDefaults(job), ...moved }, tz, () => {}, baselineOf(job))

describe('an edit of a job', () => {
  it('that changes only the time limit sends only the time limit', () => {
    expect(edit(makeJob(), { timeLimitMin: 15 })).toEqual({ timeout_secs: 900 })
  })

  it('that changes nothing sends nothing', () => {
    expect(edit(makeJob(), {})).toEqual({})
  })

  it.each([
    [{ silent: true }, { silent: true }],
    [{ strictSchedule: true }, { strict_schedule: true }],
    [{ hideInChat: true }, { hide_in_chat: true }],
    [{ minimalContext: true }, { minimal_context: true }],
    [{ freshTab: true }, { on_tab_close: 'fresh' }],
    [{ agent: 'reviewer' }, { agent: 'reviewer' }],
    [{ model: 'some-model' }, { model: 'some-model' }],
    [{ approvalMode: 'auto' }, { approval_mode: 'auto' }],
  ])('sends a control the owner moved: %j', (moved, sent) => {
    expect(edit(makeJob(), moved)).toEqual(sent)
  })

  it('sends the whole destination when the Slack channel or the Telegram pick moved', () => {
    // Either side may hold a value another writer saved; the PATCH refuses both at once.
    expect(edit(makeJob(), { channel: 'C0123456789' })).toEqual({ channel: 'C0123456789', channel_type: '', target_id: '' })
    expect(edit(makeJob(), { telegramTarget: '12345' })).toEqual({ channel: '', channel_type: 'telegram', target_id: '12345' })
  })

  it('names the folder when the session mode moved, so the update keeps it', () => {
    const job = makeJob({ chat_folder_id: 'f1' })
    expect(edit(job, { newChatPerRun: true })).toEqual({ new_chat_per_run: true, persistent_session: false, chat_folder_id: 'f1' })
  })

  it('sends a cleared override, model and folder alike, so clearing persists', () => {
    const job = makeJob({ model: 'some-model', chat_folder_id: 'f1', approval_mode: 'auto' })
    expect(edit(job, { model: '', chatFolderId: '', approvalMode: '' })).toEqual({ model: '', chat_folder_id: '', approval_mode: '' })
  })

  it('turning a stored flag off sends it as false', () => {
    const job = makeJob({ minimal_context: true, hide_in_chat: true, silent: true })
    expect(edit(job, { minimalContext: false, hideInChat: false, silent: false })).toEqual({
      minimal_context: false, hide_in_chat: false, silent: false,
    })
  })

  it('sends the interval once its count or unit moved', () => {
    expect(edit(makeJob(), { intVal: 2 })).toEqual({ every: 7200 })
    expect(edit(makeJob(), { intUnit: 'days' })).toEqual({ every: 86400 })
  })

  it('sends the new schedule when the mode is switched', () => {
    expect(edit(makeJob(), { schedMode: 'cron', cronExpr: '0 9 * * *' }, 'UTC')).toEqual({ cron: '0 9 * * *', timezone: 'UTC' })
  })

  it('sends a cron expression and its zone each only when it moved', () => {
    const job = makeJob({ every_secs: undefined, schedule: '0 9 * * *', cron_expr: '0 9 * * *', timezone: 'UTC' })
    expect(edit(job, { name: 'renamed' })).toEqual({ name: 'renamed' })
    expect(edit(job, {}, 'Asia/Tokyo')).toEqual({ timezone: 'Asia/Tokyo' })
    expect(edit(job, { cronExpr: '0 10 * * *' })).toEqual({ cron: '0 10 * * *' })
    expect(edit(job, { cronExpr: '0 10 * * *' }, 'Asia/Tokyo')).toEqual({ cron: '0 10 * * *', timezone: 'Asia/Tokyo' })
  })

  it('sends only the zone when a weekly pick moved its zone alone', () => {
    const job = makeJob({ every_secs: undefined, schedule: '0 9 * * 0,1', cron_expr: '0 9 * * 0,1', timezone: 'UTC' })
    expect(edit(job, {}, 'Asia/Tokyo')).toEqual({ timezone: 'Asia/Tokyo' })
  })

  it('leaves a weekly pick out while its days and time are as opened, in any order', () => {
    const job = makeJob({ every_secs: undefined, schedule: '0 9 * * 0,1', cron_expr: '0 9 * * 0,1', timezone: 'UTC' })
    const opened = parseJobDefaults(job)
    expect(opened.schedMode).toBe('weekly')
    expect(edit(job, { weekDays: [...opened.weekDays].reverse() })).toEqual({})
    // The zone stays out with the fields: another writer may have moved it.
    expect(edit(job, { weekTime: '10:30' })).toEqual({ cron: '30 10 * * 0,1' })
  })

  it('leaves the folder off a Crew API schedule even when the save would clear it', () => {
    const job = makeJob({ crew_api_schedule: true, chat_folder_id: 'gone' })
    expect(edit(job, { chatFolderId: '', silent: true })).toEqual({ silent: true })
  })

  it('creates a job with every field, as before', () => {
    const body = buildBody({ ...parseJobDefaults(undefined), name: 'n', message: 'm' }, 'UTC', () => {})
    expect(body).toEqual({
      name: 'n', message: 'm', agent: '', minimal_context: false, new_chat_per_run: false, on_tab_close: 'resume',
      silent: false, strict_schedule: false, hide_in_chat: false, chat_folder_id: '', every: 3600,
    })
  })
})

describe('the Save of an open edit', () => {
  beforeEach(() => {
    vi.mocked(api.updateCron).mockReset()
    vi.mocked(api.updateCron).mockResolvedValue({})
  })

  it("keeps an agent's change made while the panel was open", async () => {
    const onSaved = vi.fn()
    const opened = makeJob()
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={opened} />)
    await screen.findByLabelText('Name')
    // The agent's cron_update lands, and the list re-fetch hands it to the open form.
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...opened, minimal_context: true, hide_in_chat: true, every_secs: 86400, schedule: 'every 1d' }} />)
    fireEvent.change(screen.getByLabelText('Time limit in minutes'), { target: { value: '15' } })
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenCalledWith('ed1', { timeout_secs: 900 })
  })

  it("of a member's job sends only what moved, not its identity and template", async () => {
    const onSaved = vi.fn()
    const memberJob = makeJob({ member_id: 'radar', agent: 'reviewer' })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={memberJob} />)
    await screen.findByLabelText('Name')
    // The member's own cron_update moved its template while the panel was open.
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...memberJob, agent: 'planner' }} />)
    fireEvent.change(screen.getByLabelText('Time limit in minutes'), { target: { value: '15' } })
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenCalledWith('ed1', { timeout_secs: 900 })
  })

  it('that changed nothing sends no request and still ends the save', async () => {
    const onSaved = vi.fn()
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={makeJob()} />)
    await screen.findByLabelText('Name')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).not.toHaveBeenCalled()
  })
})
