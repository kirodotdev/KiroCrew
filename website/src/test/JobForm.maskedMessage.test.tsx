/** An edit that leaves a job's message alone must not save the masked copy back.
 *
 *  The Schedule list (`GET /api/crons`) runs every job's message through the
 *  credential mask, so a webhook URL in it reaches the form as
 *  `.../[REDACTED: credential]`. The form is seeded from that copy. If a save
 *  that changes something else (the name, the time limit) sends the message
 *  too, the store takes the mask in place of the URL and every later run gets
 *  the broken text, while the page shows the same masked line as before.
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
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    chatFolders: vi.fn().mockResolvedValue([]),
  },
}))

// What the list returns for a job whose stored message holds a Slack webhook.
const LISTED_MESSAGE =
  'Post the daily summary to https://hooks.slack.com/services/T01ABCDEF/B02GHIJKL/[REDACTED: credential]'

function listedJob(overrides: Partial<CronJob> = {}): CronJob {
  return {
    id: 'wh1', name: 'daily digest', message: LISTED_MESSAGE, schedule: '', enabled: true,
    every_secs: 86400, timeout_secs: 1800, ...overrides,
  } as CronJob
}

async function saveAfter(edit: () => void, layout: 'vertical' | 'horizontal' = 'vertical') {
  const onSaved = vi.fn()
  renderWithProviders(<JobForm layout={layout} agents={[]} onSaved={onSaved} job={listedJob()} />)
  await screen.findByLabelText('Name')
  edit()
  await userEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
  expect(api.updateCron).toHaveBeenCalledOnce()
  return vi.mocked(api.updateCron).mock.calls[0][1] as Record<string, unknown>
}

describe('saving a job edit leaves the stored message alone unless it was edited', () => {
  beforeEach(() => {
    vi.mocked(api.updateCron).mockReset()
    vi.mocked(api.updateCron).mockResolvedValue({})
  })

  it.each(['vertical', 'horizontal'] as const)('a rename does not send the listed message back, %s layout', async layout => {
    const body = await saveAfter(() => {
      fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'morning digest' } })
    }, layout)
    expect(body).toMatchObject({ name: 'morning digest' })
    expect(body).not.toHaveProperty('message')
  })

  it('a changed time limit does not send the listed message back', async () => {
    const body = await saveAfter(() => {
      fireEvent.change(screen.getByLabelText('Time limit in minutes'), { target: { value: '45' } })
    })
    expect(body).toMatchObject({ timeout_secs: 2700 })
    expect(body).not.toHaveProperty('message')
  })

  it('an edited message is sent as typed', async () => {
    const typed = 'Post the daily summary to the team channel'
    const body = await saveAfter(() => {
      fireEvent.change(screen.getByLabelText('Message'), { target: { value: typed } })
    })
    expect(body.message).toBe(typed)
  })

  it('a message saved elsewhere while the form is open is not written back by an unrelated save', async () => {
    const onSaved = vi.fn()
    const opened = listedJob({ message: 'Summarise the board' })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={opened} />)
    await screen.findByLabelText('Name')
    // Another tab or an agent saved a new message, and the list re-fetch hands it to the open form.
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...opened, message: 'Summarise the board and post it' }} />)
    fireEvent.change(screen.getByLabelText('Time limit in minutes'), { target: { value: '45' } })
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).not.toHaveProperty('message')
  })

  it('a job name the list masked is not sent back either', () => {
    const listedName = 'digest to https://hooks.slack.com/services/T01ABCDEF/B02GHIJKL/[REDACTED: credential]'
    const f = { ...parseJobDefaults(listedJob({ name: listedName })), timeLimitMin: 45 }
    const body = buildBody(f, 'UTC', () => {}, { ...parseJobDefaults(listedJob({ name: listedName })), tz: null })!
    expect(body).not.toHaveProperty('name')
    expect(body).not.toHaveProperty('message')
  })

  it('a message typed and then typed back counts as untouched', () => {
    const f = { ...parseJobDefaults(listedJob()), message: LISTED_MESSAGE }
    expect(buildBody(f, 'UTC', () => {}, { ...parseJobDefaults(listedJob()), tz: null })).not.toHaveProperty('message')
  })

  it('a new job still sends its message', () => {
    const f = { ...parseJobDefaults(undefined), name: 'n', message: 'Summarise the board' }
    expect(buildBody(f, 'UTC', () => {})!.message).toBe('Summarise the board')
  })

  it('an empty message on an agent job is still refused', () => {
    const errors: string[] = []
    const f = { ...parseJobDefaults(listedJob()), message: '' }
    expect(buildBody(f, 'UTC', e => errors.push(e), { ...parseJobDefaults(listedJob()), tz: null })).toBeNull()
    expect(errors).toEqual(['Message is required'])
  })
})
