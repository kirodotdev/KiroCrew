/** Tests for the job form's Telegram destination picker.
 *
 *  A job can report to the Telegram private chat or one of its topics instead of
 *  the conversation that scheduled it. What matters: the picker exists only while
 *  Telegram is connected (read again when the window regains focus) or the job is
 *  already pinned, a failed load says so, it offers the chat and the topics the bot
 *  already talks in (each row named as a topic, and re-read when the window regains
 *  focus), a pick reaches the backend as `send_message`'s `channel_type`/`target_id`
 *  pair, a pick and a Channel ID never coexist, a created job's pick does not carry
 *  over to the next one, and an unrelated edit never re-sends (and so never re-vets)
 *  the pin, even after a refresh brings a newer one.
 */

import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { focusManager } from '@tanstack/react-query'
import { onTestFinished } from 'vitest'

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
    channelTargets: vi.fn(),
    channelTopics: vi.fn(),
  },
}))

const CHAT = { channel_type: 'telegram', target_id: 'user:42', label: 'Telegram DM · 42', available: true, unavailable_reason: '' }
const TOPIC = { channel_type: 'telegram', target_id: 'topic:42:7', label: 'Cron' }
const NEW_TOPIC = { channel_type: 'telegram', target_id: 'topic:42:9', label: 'Digest' }

function makeJob(overrides: Partial<CronJob> = {}): CronJob {
  return {
    id: 'tg1', name: 'digest', message: 'Summarize the inbox.', schedule: '', enabled: true,
    every_secs: 3600, ...overrides,
  } as CronJob
}

beforeEach(() => {
  // Call counts carry over between tests otherwise, and one test asserts a call never happened.
  vi.clearAllMocks()
  vi.mocked(api.channelTargets).mockResolvedValue([CHAT])
  vi.mocked(api.channelTopics).mockResolvedValue([TOPIC])
})

describe('Telegram destination in the job form', () => {
  it('is not offered while Telegram is not connected', async () => {
    vi.mocked(api.channelTargets).mockResolvedValue([])
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} />)
    await waitFor(() => expect(api.channelTargets).toHaveBeenCalled())
    expect(screen.queryByLabelText('Telegram destination')).not.toBeInTheDocument()
    expect(api.channelTopics).not.toHaveBeenCalled()
  })

  it('keeps a saved pin on screen while Telegram is not connected, so it can be cleared', async () => {
    vi.mocked(api.channelTargets).mockResolvedValue([])
    const job = makeJob({ channel_type: 'telegram', target_id: 'topic:42:7' })
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={job} />)
    expect(await screen.findByLabelText('Telegram destination')).toHaveTextContent('topic:42:7')
  })

  it('says so when the destinations cannot be loaded', async () => {
    vi.mocked(api.channelTargets).mockRejectedValue(new Error('gateway unavailable'))
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} />)
    expect(await screen.findByText('Could not load your Telegram destinations.')).toBeInTheDocument()
  })

  it('points an existing job at a known topic, keeping its id', async () => {
    const onSaved = vi.fn()
    vi.mocked(api.updateCron).mockResolvedValue({})
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={makeJob()} />)
    await userEvent.click(await screen.findByLabelText('Telegram destination'))
    expect(await screen.findByText('Private chat · 42')).toBeInTheDocument()
    await userEvent.click(await screen.findByText('Topic · Cron'))
    expect(screen.getByLabelText('Telegram destination')).toHaveTextContent('Topic · Cron')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenCalledWith('tg1', expect.objectContaining({
      channel_type: 'telegram', target_id: 'topic:42:7',
    }))
  })

  it('lists a topic that first appears after the window regains focus', async () => {
    onTestFinished(() => { focusManager.setFocused(undefined) })
    // The shipped client's default: no read goes stale on its own.
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob()} />, {
      queryDefaults: { staleTime: Infinity },
    })
    await userEvent.click(await screen.findByLabelText('Telegram destination'))
    expect(await screen.findByText('Topic · Cron')).toBeInTheDocument()
    expect(screen.queryByText('Topic · Digest')).not.toBeInTheDocument()
    vi.mocked(api.channelTopics).mockResolvedValue([TOPIC, NEW_TOPIC])
    act(() => { focusManager.setFocused(false) })
    act(() => { focusManager.setFocused(true) })
    expect(await screen.findByText('Topic · Digest')).toBeInTheDocument()
  })

  it('appears once Telegram is connected and the window regains focus', async () => {
    onTestFinished(() => { focusManager.setFocused(undefined) })
    vi.mocked(api.channelTargets).mockResolvedValue([])
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} />, {
      queryDefaults: { staleTime: Infinity },
    })
    await waitFor(() => expect(api.channelTargets).toHaveBeenCalled())
    expect(screen.queryByLabelText('Telegram destination')).not.toBeInTheDocument()
    vi.mocked(api.channelTargets).mockResolvedValue([CHAT])
    act(() => { focusManager.setFocused(false) })
    act(() => { focusManager.setFocused(true) })
    expect(await screen.findByLabelText('Telegram destination')).toBeInTheDocument()
  })

  it('keeps one destination: a pick empties the Channel ID, and a Channel ID turns the pick off', async () => {
    const onSaved = vi.fn()
    vi.mocked(api.updateCron).mockResolvedValue({})
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={makeJob({ channel: 'C0AP77JJSN6' })} />)
    const picker = await screen.findByLabelText('Telegram destination')
    await userEvent.click(picker)
    await userEvent.click(await screen.findByText('Topic · Cron'))
    expect(screen.getByLabelText('Channel ID')).toHaveValue('')
    await userEvent.type(screen.getByLabelText('Channel ID'), 'C1')
    expect(picker).toHaveTextContent('Telegram: off')
    await userEvent.click(picker)
    await userEvent.click(await screen.findByText('Topic · Cron'))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenCalledWith('tg1', expect.objectContaining({
      channel: '', channel_type: 'telegram', target_id: 'topic:42:7',
    }))
  })

  it('starts the next new job with no destination after one is created', async () => {
    vi.mocked(api.createCron).mockResolvedValue({})
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} />)
    await userEvent.type(screen.getByLabelText('Name'), 'digest')
    await userEvent.type(screen.getByLabelText('Message'), 'Summarize the inbox.')
    const picker = await screen.findByLabelText('Telegram destination')
    await userEvent.click(picker)
    await userEvent.click(await screen.findByText('Topic · Cron'))
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(api.createCron).toHaveBeenCalledWith(expect.objectContaining({ target_id: 'topic:42:7' })))
    await waitFor(() => expect(picker).toHaveTextContent('Telegram: off'))
  })

  it('does not send back an untouched pin after a refresh brings a newer one', async () => {
    vi.mocked(api.updateCron).mockResolvedValue({})
    const onSaved = vi.fn()
    const onDirtyChange = vi.fn()
    const job = makeJob({ channel_type: 'telegram', target_id: 'topic:42:7' })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} onDirtyChange={onDirtyChange} job={job} />)
    // Another tab saved topic 9; the crons refresh hands the same mounted form the newer job.
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} onDirtyChange={onDirtyChange} job={{ ...job, target_id: 'topic:42:9' }} />)
    expect(onDirtyChange).not.toHaveBeenCalledWith(true)
    await userEvent.type(screen.getByLabelText('Name'), ' renamed')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    const body = vi.mocked(api.updateCron).mock.calls[0][1]
    expect(body).not.toHaveProperty('target_id')
    expect(body).not.toHaveProperty('channel_type')
  })

  it('leaves a saved pin out of an unrelated edit, and clears it when unpicked', () => {
    const pinned = parseJobDefaults(makeJob({ channel_type: 'telegram', target_id: 'topic:42:7' }))
    const baseline = { ...pinned, tz: null }
    expect(buildBody({ ...pinned, name: 'renamed' }, 'UTC', () => {}, baseline)).not.toHaveProperty('target_id')
    expect(buildBody({ ...pinned, telegramTarget: '' }, 'UTC', () => {}, baseline)).toMatchObject({
      channel_type: '', target_id: '',
    })
  })
})
