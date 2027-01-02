/**
 * A Bot's Pause / Resume pill on its Profile card head, and the Schedules tab's
 * paused line. The pill is conductor mode's Pause all for the Bot's own thread:
 * it asks first (what stops now, what waits, what is not held), opens the thread
 * when it is not open yet, calls the pause route for its key, and reads the
 * paused state from the worker-list query.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactElement } from 'react'
import { ApiError } from '../../api/apiError'
import { api } from '../../api/client'
import type { ConfirmOptions } from '../../components/ConfirmDialog'

const confirm = vi.hoisted(() => ({ answer: true, asked: [] as ConfirmOptions[] }))
vi.mock('../../components/ConfirmDialog', () => ({
  useConfirm: () => ({
    confirm: async (opts: ConfirmOptions) => { confirm.asked.push(opts); return confirm.answer },
    confirmDialog: null, cancel: () => {}, confirmOpen: false,
  }),
}))

const summary = vi.hoisted(() => ({ byRoot: {} as Record<string, { paused: boolean; rootPaused?: boolean; workers: Array<{ status: string }> | undefined; failed?: boolean }> }))
vi.mock('../chat/command-center/CrewWorkerList', () => ({
  crewWorkersQueryKey: (root: string) => ['crew-workers', root] as const,
  // `rootPaused` follows `paused` unless a case sets it: a root a Resume released.
  useCrewWorkerSummary: (root: string) => ({
    paused: false, workers: [], failed: false, savedTitle: '', lastWorkers: undefined, closedOmitted: 0, pausedAt: '',
    rootPaused: summary.byRoot[root]?.paused ?? false,
    ...summary.byRoot[root],
  }),
}))

import CrewBotPauseControl, { CrewBotPausedLine } from './CrewBotPauseControl'

function show(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

describe('CrewBotPauseControl', () => {
  beforeEach(() => {
    confirm.answer = true
    confirm.asked = []
    summary.byRoot = {}
    vi.restoreAllMocks()
    vi.spyOn(api, 'crewPause').mockResolvedValue({ ok: true, paused: true, stopped: ['w1'] })
    vi.spyOn(api, 'crewResume').mockResolvedValue({ ok: true, paused: false, resumed: {} })
    vi.spyOn(api, 'memberThread').mockResolvedValue({ slot_key: 'member-ada', slug: 'ada', member: 'ada' })
  })

  it('offers Pause and, after the confirm, pauses the open thread', async () => {
    summary.byRoot['member-ada'] = { paused: false, workers: [{ status: 'working' }, { status: 'working' }, { status: 'idle' }] }
    show(<CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen />)
    expect(screen.getByTestId('crew-profile-pause-button').textContent).toBe('Pause')
    expect(screen.queryByTestId('crew-profile-paused')).toBeNull()
    fireEvent.click(screen.getByTestId('crew-profile-pause-button'))
    await waitFor(() => expect(api.crewPause).toHaveBeenCalledWith('member-ada'))
    expect(api.memberThread).not.toHaveBeenCalled()
    const [asked] = confirm.asked
    expect(asked.title).toBe('Pause this bot?')
    expect(asked.body).toBe([
      'It stops its current turn and 2 running workers now.',
      'Its Heartbeat, check-ins and own schedules skip, and messages wait, until you resume it.',
      'Not held: a scheduled run already going, a schedule that runs several agents in turn, and chats that run this bot elsewhere.',
    ].join('\n\n'))
  })

  it('does not count a running app wake turn among the workers Pause stops', async () => {
    summary.byRoot['member-ada'] = { paused: false, workers: [{ status: 'working' }, { status: 'working', woken_by: 'Kiro Software Factory' } as { status: string }] }
    show(<CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen />)
    fireEvent.click(screen.getByTestId('crew-profile-pause-button'))
    await waitFor(() => expect(confirm.asked).toHaveLength(1))
    expect(confirm.asked[0].body).toContain('It stops its current turn and 1 running worker now.')
  })

  it('counts the workers whose turn or background command Pause stops', async () => {
    summary.byRoot['member-ada'] = { paused: false, workers: [{ status: 'working', pause_stops: true }, { status: 'working', pause_stops: false }] as { status: string }[] }
    show(<CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen />)
    fireEvent.click(screen.getByTestId('crew-profile-pause-button'))
    await waitFor(() => expect(confirm.asked).toHaveLength(1))
    expect(confirm.asked[0].body).toContain('It stops its current turn and 1 running worker now.')
  })

  it('pauses nothing when the person cancels', async () => {
    confirm.answer = false
    show(<CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen />)
    fireEvent.click(screen.getByTestId('crew-profile-pause-button'))
    await waitFor(() => expect(confirm.asked).toHaveLength(1))
    expect(api.crewPause).not.toHaveBeenCalled()
  })

  it('opens a thread that is not open yet, then pauses the key it answers', async () => {
    vi.mocked(api.memberThread).mockResolvedValue({ slot_key: 'member-ada.memory-s2', slug: 'ada', member: 'ada' })
    show(<CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen={false} />)
    fireEvent.click(screen.getByTestId('crew-profile-pause-button'))
    await waitFor(() => expect(api.crewPause).toHaveBeenCalledWith('member-ada.memory-s2'))
    expect(api.memberThread).toHaveBeenCalledWith('ada')
  })

  it('shows Paused with Resume while paused, and resumes', async () => {
    summary.byRoot['member-ada'] = { paused: true, workers: [] }
    show(<CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen />)
    expect(screen.getByTestId('crew-profile-pause').dataset.paused).toBe('true')
    expect(screen.getByTestId('crew-profile-paused').textContent).toBe('Paused')
    expect(screen.getByTestId('crew-profile-resume').textContent).toBe('Resume')
    // "Paused" sits on its own full-width line, never beside the pill where it
    // would widen the head row and wrap the pill away from the person's pointer.
    expect(screen.getByTestId('crew-profile-pause').classList.contains('contents')).toBe(true)
    const pausedLine = screen.getByTestId('crew-profile-paused').parentElement
    expect(pausedLine).not.toBe(screen.getByTestId('crew-profile-resume').parentElement)
    expect(pausedLine?.classList.contains('basis-full')).toBe(true)
    fireEvent.click(screen.getByTestId('crew-profile-resume'))
    await waitFor(() => expect(api.crewResume).toHaveBeenCalledWith('member-ada'))
    expect(confirm.asked).toEqual([])
  })

  it('says so under the pills when the pause fails', async () => {
    vi.mocked(api.crewPause).mockRejectedValue(new Error('boom'))
    show(<CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen />)
    fireEvent.click(screen.getByTestId('crew-profile-pause-button'))
    await waitFor(() => expect(screen.getByText('Could not pause this bot.')).toBeTruthy())
    expect(screen.getByTestId('crew-profile-pause-button')).not.toBeDisabled()
  })

  it('offers no Pause and says so when the pause state could not be read', () => {
    summary.byRoot['member-ada'] = { paused: false, workers: undefined, failed: true }
    show(<CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen />)
    expect(screen.getByTestId('crew-profile-pause-read-error').textContent)
      .toContain('Could not check whether this bot is paused.')
    expect(screen.queryByTestId('crew-profile-pause-button')).toBeNull()
    expect(screen.queryByTestId('crew-profile-resume')).toBeNull()
  })

  it('asks for another press while the work of an ended credential still stops, and for no agent', async () => {
    summary.byRoot['member-ada'] = { paused: true, workers: [] }
    const still = new ApiError(503, 'still stopping', JSON.stringify({ error: 'still stopping', code: 'still_stopping' }))
    vi.spyOn(api, 'crewResume').mockRejectedValueOnce(still).mockRejectedValueOnce(new Error('boom'))
    show(<CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen />)
    fireEvent.click(screen.getByTestId('crew-profile-resume'))
    const notice = await screen.findByTestId('crew-profile-pause-error')
    expect(notice.textContent).toBe("This bot's earlier work is still being stopped. Press Resume again in a moment.")
    expect(notice.querySelector('button')).toBeNull()
    await waitFor(() => expect(screen.getByTestId('crew-profile-resume')).not.toBeDisabled())
    fireEvent.click(screen.getByTestId('crew-profile-resume'))
    await waitFor(() => expect(screen.getByText('Could not resume this bot.')).toBeTruthy())
  })
})

describe('CrewBotPausedLine', () => {
  beforeEach(() => { summary.byRoot = {} })

  it('says what skips while the Bot is paused', () => {
    summary.byRoot['member-ada'] = { paused: true, workers: [] }
    show(<CrewBotPausedLine threadKey="member-ada" />)
    expect(screen.getByTestId('crew-schedules-paused-line').textContent)
      .toBe('Paused: its Heartbeat, check-ins and own schedules skip until you resume it.')
  })

  it('is not drawn while the Bot runs', () => {
    show(<CrewBotPausedLine threadKey="member-ada" />)
    expect(screen.queryByTestId('crew-schedules-paused-line')).toBeNull()
  })

  it('is not drawn once a Resume released the Bot with a worker still held, while the head keeps Resume', () => {
    summary.byRoot['member-ada'] = { paused: true, rootPaused: false, workers: [] }
    show(<>
      <CrewBotPauseControl slug="ada" threadKey="member-ada" threadOpen />
      <CrewBotPausedLine threadKey="member-ada" />
    </>)
    expect(screen.queryByTestId('crew-schedules-paused-line')).toBeNull()
    expect(screen.getByTestId('crew-profile-resume').textContent).toBe('Resume')
  })
})
