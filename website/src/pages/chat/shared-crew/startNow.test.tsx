import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { i18next } from '../../../i18n/all'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { AcceptedWork, CapacityResponse } from '../../../api/sharedCrew'
import { api } from '../../../api/client'
import { ALL_UNAVAILABLE } from '../../../api/sharedCrewUi'
import type { ChatMessage } from '../../../types'
import { __resetGatewayConnectedForTests, attachReport, sendErrorToChat, setGatewayConnected } from '../../../utils/errorReport'
import { QueuedSendLabel } from './QueuedSendLabel'
import { queuedAdmissionRow, queuedLabelRow } from './queuedAdmissionRow'

const held = vi.hoisted(() => ({ actions: new Set<string>() }))
vi.mock('../../../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: (action: string) => held.actions.has(action) }))

vi.mock('../../../utils/errorReport', async importOriginal => {
  const mod = await importOriginal<typeof import('../../../utils/errorReport')>()
  return { ...mod, sendErrorToChat: vi.fn(() => true) }
})

vi.mock('../../../api/client', () => ({
  api: {
    chatSlotStartNow: vi.fn(),
    sharedCrewCancelWork: vi.fn(),
    sharedCrewCapabilities: vi.fn(),
    sharedCrewWork: vi.fn(),
    sharedCrewCapacity: vi.fn(),
    sharedCrewViewer: vi.fn(),
    viewerOwnerOk: vi.fn(),
  },
}))

const startNow = vi.mocked(api.chatSlotStartNow)
const cancelWork = vi.mocked(api.sharedCrewCancelWork)
const workRead = vi.mocked(api.sharedCrewWork)

const queued: AcceptedWork = {
  work_id: 'w-shown', session_key: 's1', operation: 'chat_turn', state: 'queued', revision: 1,
  accepted_at: 2, expires_at: 3, deadline_at: null, reason: 'principal_active_limit',
}
const admissionQueued: AcceptedWork = {
  work_id: 'w-admission', session_key: 's1', operation: 'chat_turn', state: 'queued', revision: 7,
  accepted_at: 1, expires_at: 2, deadline_at: null, reason: 'crew_active_limit',
}
const capacity = (over: Partial<CapacityResponse> = {}): CapacityResponse => ({
  schema_version: 1,
  principal: { active: 0, queued: 1, active_limit: 2, queue_limit: 3 },
  crew: { active: 5, queued: 1, active_limit: 4, queue_limit: 4 },
  enforcement: 'hard', limiting_scope: 'crew', reason: null, retry_after_seconds: 5,
  queue_expiry_seconds: 600, run_deadline_seconds: null, ...over,
})

const QUEUE_READ_TIMEOUT = { timeout: 3000 }
// The capability read enables the work query before these elements can render.
const findQueueState = (testId: string) => screen.findByTestId(testId, {}, QUEUE_READ_TIMEOUT)

function mount(options: {
  admissionQueued?: boolean
  admissionWorkId?: string
  parentClick?: () => void
  handOff?: boolean
  ownsCapabilityRead?: boolean
} = {}) {
  const admissionQueued = options.admissionQueued ?? true
  const admissionWorkId = Object.hasOwn(options, 'admissionWorkId')
    ? options.admissionWorkId
    : 'w-admission'
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tree = () => (
    <QueryClientProvider client={qc}>
      <div role="presentation" onClick={options.parentClick}>
        <QueuedSendLabel
          slotKey="tab-1"
          admissionQueued={admissionQueued}
          admissionWorkId={admissionWorkId}
          handOff={options.handOff}
          ownsCapabilityRead={options.ownsCapabilityRead}
        />
      </div>
    </QueryClientProvider>
  )
  const view = render(tree())
  return { rerender: () => view.rerender(tree()) }
}

const failedRequest = (path: string) => attachReport(new Error('request failed'), {
  id: `report-${path}`, at: 1, source: 'api', message: 'request failed', status: 500, code: 'runtime_error', endpoint: path,
} as never)

beforeEach(() => {
  vi.clearAllMocks()
  held.actions.clear()
  setGatewayConnected(true)
  vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({ ...ALL_UNAVAILABLE, queueing: 'available' })
  vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity())
  vi.mocked(api.sharedCrewViewer).mockResolvedValue(null as never)
  vi.mocked(api.viewerOwnerOk).mockResolvedValue(true)
  workRead.mockResolvedValue({ items: [admissionQueued, queued] } as never)
  cancelWork.mockResolvedValue({ ok: true, work: null })
  startNow.mockResolvedValue({ ok: true })
})

afterEach(async () => {
  __resetGatewayConnectedForTests()
  await act(async () => { await i18next.changeLanguage('en') })
})

describe('Start now on the queued line', () => {
  it('keeps the action on the admitted turn when a follow-up is parked', () => {
    const messages = [
      { role: 'user', content: 'waiting turn' },
      { role: 'user', content: 'parked follow-up', meta: { queuedEntryId: 'q-follow-up' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, '', [])).toBe(0)
    expect(queuedAdmissionRow(messages, false)).toBe(-1)
  })

  it('keeps the action on the waiting turn while its follow-up is still parked', () => {
    const messages = [
      { role: 'user', content: 'waiting turn' },
      { role: 'user', content: 'parked follow-up', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-a', [])).toBe(0)
  })

  it('moves the action to a drained follow-up once it waits in admission', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'assistant', content: 'done' },
      { role: 'user', content: 'drained follow-up', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-b', [])).toBe(2)
    expect(queuedAdmissionRow(messages, true, 'w-a', [])).toBe(0)
  })

  it('moves the action to the last of the follow-ups a drain merged under a new work id', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'user', content: 'follow-up b', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
      { role: 'user', content: 'follow-up c', meta: { queuedEntryId: 'q-c', sharedCrewWork: 'w-c' } },
      { role: 'assistant', content: 'done', meta: { turn_stats: { elapsed_s: 1 } } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-merged', ['q-b', 'q-c'])).toBe(2)
    expect(queuedAdmissionRow(messages, true, 'w-merged', [])).toBe(0)
    expect(queuedAdmissionRow([...messages, { role: 'user', content: 'merged row' } as ChatMessage], true, 'w-merged', [])).toBe(4)
  })

  it('puts the action on a requeued steer that a drain merged after a waiting send', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'user', content: 'waiting send', meta: { mid: 'm-send', queuedEntryId: 'q-send' } },
      { role: 'user', content: 'requeued steer', meta: { mid: 'm-steer' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-merged', ['q-send', 'q-steer'], 'm-steer')).toBe(2)
    expect(queuedAdmissionRow(messages, true, 'w-merged', ['q-send', 'q-steer'])).toBe(1)
    expect(queuedAdmissionRow(messages, true, 'w-merged', ['q-send', 'q-steer'], 'm-gone')).toBe(1)
  })

  it('puts no action on an answered send when the waiting turn runs on a notification row', () => {
    const messages = [
      { role: 'user', content: 'answered send', ts: 't1', meta: { mid: 'm-send' } },
      { role: 'assistant', content: 'reply', ts: 't2' },
      { role: 'system', content: 'cron notice', ts: 't3', meta: { mid: 'm-cron' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-cron', [], 'm-cron')).toBe(-1)
    expect(queuedAdmissionRow(messages, true, 'w-cron', [])).toBe(0)
    const kept = { slot: 's', ts: 't1', workId: 'w-old' }
    expect(queuedLabelRow(messages, 's', true, 'w-cron', kept, [], 'm-cron')).toEqual({ row: -1, anchor: null })
    expect(queuedLabelRow(messages, 's', false, '', kept, [], 'm-cron')).toEqual({ row: 0, anchor: kept })
  })

  it('puts no action on a row when the gateway does not say which sends the turn runs', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'user', content: 'follow-up b', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
      { role: 'user', content: 'follow-up c', meta: { queuedEntryId: 'q-c', sharedCrewWork: 'w-c' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-merged')).toBe(-1)
    expect(queuedAdmissionRow(messages, true, 'w-c')).toBe(2)
  })

  it('puts no action on a turn queued at send time when the gateway sends no queue ids', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'assistant', content: 'done' },
      { role: 'user', content: 'waiting turn' },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-a')).toBe(-1)
    expect(queuedAdmissionRow(messages, true, 'w-a', [])).toBe(2)
  })

  it('keeps the action on the follow-up its work id names when a later send is parked after the turn end', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'user', content: 'follow-up b', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
      { role: 'assistant', content: 'done', meta: { turn_stats: { elapsed_s: 1 } } },
      { role: 'user', content: 'later c', meta: { queuedEntryId: 'q-c', sharedCrewWork: 'w-c' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-b', [])).toBe(1)
  })

  it('leaves a send parked after the turn end out of a merged turn', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'user', content: 'follow-up b', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
      { role: 'user', content: 'follow-up c', meta: { queuedEntryId: 'q-c', sharedCrewWork: 'w-c' } },
      { role: 'assistant', content: 'done', meta: { turn_stats: { elapsed_s: 1 } } },
      { role: 'user', content: 'later d', meta: { queuedEntryId: 'q-d', sharedCrewWork: 'w-d' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-merged', ['q-b', 'q-c'])).toBe(2)
  })

  it('moves the action to the follow-ups a second merged drain admits', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'user', content: 'follow-up b', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
      { role: 'user', content: 'follow-up c', meta: { queuedEntryId: 'q-c', sharedCrewWork: 'w-c' } },
      { role: 'assistant', content: 'done', meta: { turn_stats: { elapsed_s: 1 } } },
      { role: 'user', content: 'follow-up d', meta: { queuedEntryId: 'q-d', sharedCrewWork: 'w-d' } },
      { role: 'user', content: 'follow-up e', meta: { queuedEntryId: 'q-e', sharedCrewWork: 'w-e' } },
      { role: 'assistant', content: 'merged done', meta: { turn_stats: { elapsed_s: 1 } } },
      { role: 'user', content: 'later f', meta: { queuedEntryId: 'q-f', sharedCrewWork: 'w-f' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-merged-2', ['q-d', 'q-e'])).toBe(5)
  })

  it('keeps the action on the merged follow-ups when a recovery wrote a second turn end', () => {
    const messages = [
      { role: 'user', content: 'turn a' },
      { role: 'user', content: 'follow-up b', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
      { role: 'user', content: 'follow-up c', meta: { queuedEntryId: 'q-c', sharedCrewWork: 'w-c' } },
      { role: 'assistant', content: 'cut reply', meta: { turn_stats: { elapsed_s: 1 } } },
      { role: 'user', content: 'resume', meta: { recovery: true } },
      { role: 'assistant', content: 'recovered', meta: { turn_stats: { elapsed_s: 1 } } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-merged', ['q-b', 'q-c'])).toBe(2)
  })

  it('puts the action on the texts a drain merged after an attachment drained alone', () => {
    const messages = [
      { role: 'user', content: 'turn a' },
      { role: 'user', content: 'attachment', meta: { queuedEntryId: 'q-x', sharedCrewWork: 'w-x' } },
      { role: 'user', content: 'text 1', meta: { queuedEntryId: 'q-1', sharedCrewWork: 'w-1' } },
      { role: 'user', content: 'text 2', meta: { queuedEntryId: 'q-2', sharedCrewWork: 'w-2' } },
      { role: 'assistant', content: 'a done', meta: { turn_stats: { elapsed_s: 1 } } },
      { role: 'assistant', content: 'attachment done', meta: { turn_stats: { elapsed_s: 1 } } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-merged', ['q-1', 'q-2'])).toBe(3)
    expect(queuedAdmissionRow(messages, true, 'w-1', ['q-1', 'q-2'])).toBe(3)
    expect(queuedAdmissionRow(messages, true, 'w-x', [])).toBe(1)
  })

  it('puts the action on the newest message with no parked follow-up', () => {
    const messages = [
      { role: 'user', content: 'earlier' },
      { role: 'assistant', content: 'reply' },
      { role: 'user', content: 'newest' },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-c', [])).toBe(2)
  })

  it('says what Start now does and its limit in one short line, not behind a tooltip', async () => {
    mount()
    const button = await findQueueState('start-now')
    const line = 'Runs your message now, ahead of the limit. Other waiting messages keep their place.'
    expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent(line)
    expect(screen.getByTestId('queued-send-start-now-cost')).toHaveTextContent(line)
    expect(document.body).not.toHaveTextContent('Up to two can start early at once.')
    expect(within(button.parentElement as HTMLElement).queryByRole('button', { name: 'More information' })).toBeNull()
  })

  it('keeps one cost line with an early start free, above the reason and sized to the buttons', async () => {
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity({ start_now: { in_use: 1, max: 2 } }))
    mount()
    const button = await findQueueState('start-now')
    expect(button).toBeEnabled()
    const cost = screen.getByTestId('queued-send-start-now-cost')
    expect(cost).toHaveTextContent('Runs your message now, ahead of the limit. Other waiting messages keep their place.')
    expect(document.body).not.toHaveTextContent('Early starts left')
    const why = screen.getByTestId('queued-send-why')
    expect(cost.compareDocumentPosition(why) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    for (const el of [cost, why]) expect(el).toHaveClass('w-0', 'min-w-full', 'text-balance')
  })

  it('keeps Start now pressable but dimmed when every early start is taken, and says a press is refused until one ends', async () => {
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity({ start_now: { in_use: 2, max: 2 } }))
    startNow.mockResolvedValue({ ok: false, code: 'start_now_limit' })
    mount()
    const button = await findQueueState('start-now')
    const reason = "Two messages already started early. Try again when one ends. Until then, Start now is refused."
    // The capability read enables the capacity query, so this waits as long as a queue read.
    await waitFor(() => expect(screen.getByTestId('queued-send-start-now-cost')).toHaveTextContent(reason), QUEUE_READ_TIMEOUT)
    expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent(reason)
    expect(document.body).not.toHaveTextContent('Runs your message now')
    // The capability read enables the capacity query, so this waits as long as a queue read.
    await waitFor(() => expect(button).toHaveAttribute('aria-disabled', 'true'), QUEUE_READ_TIMEOUT)
    expect(button).toHaveClass('opacity-60')
    expect(button).toBeEnabled()
    fireEvent.click(button)
    expect(await findQueueState('start-now-refusal')).toHaveTextContent(reason)
    expect(screen.queryByTestId('queued-send-start-now-cost')).toBeNull()
    expect(startNow).toHaveBeenCalledTimes(1)
    cleanup()
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity())
    mount()
    await findQueueState('queued-send-why')
    expect(screen.getByTestId('start-now')).toBeEnabled()
    expect(screen.getByTestId('start-now')).not.toHaveAttribute('aria-disabled')
    expect(screen.getByTestId('start-now')).not.toHaveClass('opacity-60')
    expect(screen.getByTestId('queued-send-start-now-cost')).toHaveTextContent('Runs your message now, ahead of the limit. Other waiting messages keep their place.')
  })

  it('names Cancel and Start now by the words they show, so voice control can reach them', async () => {
    mount()
    const start = await findQueueState('start-now')
    const cancel = within(screen.getByTestId('queued-send')).getByRole('button', { name: 'Cancel' })
    expect(cancel).toHaveTextContent('Cancel')
    expect(cancel).not.toHaveAttribute('aria-label')
    expect(start).not.toHaveAttribute('aria-label')
    expect(within(screen.getByTestId('queued-send')).getByRole('button', { name: 'Start now' })).toBe(start)
  })

  it('puts the line on the confirmed send, not on a send the gateway has not echoed yet', () => {
    const messages = [
      { role: 'user', content: 'waiting send', meta: { mid: 'm-a' } },
      { role: 'user', content: 'just typed', meta: { optimistic: true, sendId: 's-b' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-a', [])).toBe(0)
  })

  it("keeps the line off a Bot chat's parked-message bubble", () => {
    const messages = [
      { role: 'user', content: 'waiting send', meta: { mid: 'm-a' } },
      { role: 'user', content: 'parked', meta: { queuedBubble: true } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-a', [])).toBe(0)
  })

  it('offers no hand-off on a line whose host keeps a staged draft', async () => {
    cancelWork.mockRejectedValue(failedRequest('/api/shared-crew/work/cancel'))
    mount({ handOff: false })
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }, QUEUE_READ_TIMEOUT))
    const notice = await findQueueState('queued-send-cancel-error')
    expect(within(notice).queryByRole('button', { name: 'Ask the agent' })).toBeNull()
  })

  it('says a failed capabilities read where no session strip says it', async () => {
    vi.mocked(api.sharedCrewCapabilities).mockRejectedValue(new Error('capabilities read failed'))
    mount({ ownsCapabilityRead: true })
    expect(await findQueueState('queued-send-capabilities-error')).toHaveTextContent('capabilities read failed')
  })

  it('leaves a failed capabilities read to the session strip by default', async () => {
    vi.mocked(api.sharedCrewCapabilities).mockRejectedValue(new Error('capabilities read failed'))
    mount()
    await waitFor(() => expect(api.sharedCrewCapabilities).toHaveBeenCalled())
    expect(screen.queryByTestId('queued-send-capabilities-error')).toBeNull()
  })

  it('uses the admission work id for Start now, Cancel, and the reason', async () => {
    startNow.mockResolvedValue({ ok: true })
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity({
      crew: { active: 3, queued: 1, active_limit: 4, queue_limit: 4 },
    }))
    mount()
    expect(await findQueueState('queued-send-why')).toHaveTextContent('Crew limit')
    fireEvent.click(screen.getByTestId('start-now'))
    await waitFor(() => expect(startNow).toHaveBeenCalledWith('tab-1', 'w-admission'))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(cancelWork).toHaveBeenCalledWith('w-admission', 7))
  })

  it('shows the translated line, not the exception text, when Cancel throws', async () => {
    cancelWork.mockRejectedValue(new Error('cancel failed at runtime'))
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }, QUEUE_READ_TIMEOUT))
    const notice = await findQueueState('queued-send-cancel-error')
    expect(notice).toHaveTextContent('Cancel failed.')
    expect(notice).not.toHaveTextContent('cancel failed at runtime')
  })

  it('hands the failed Cancel request to the agent with its report', async () => {
    cancelWork.mockRejectedValue(failedRequest('/api/shared-crew/work/cancel'))
    mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }, QUEUE_READ_TIMEOUT))
    const notice = await findQueueState('queued-send-cancel-error')
    fireEvent.click(within(notice).getByRole('button', { name: 'Ask the agent' }))
    expect(vi.mocked(sendErrorToChat).mock.calls.at(-1)?.[0]).toContain('runtime_error')
  })

  it('translates the open Cancel failure again after a language change', async () => {
    cancelWork.mockRejectedValue(new Error('cancel failed at runtime'))
    const { rerender } = mount()
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }, QUEUE_READ_TIMEOUT))
    await findQueueState('queued-send-cancel-error')
    await act(async () => { await i18next.changeLanguage('de') })
    rerender()
    expect(screen.getByTestId('queued-send-cancel-error')).toHaveTextContent('Abbruch fehlgeschlagen.')
  })

  it('offers no Cancel when the admission work is absent from the queued items', async () => {
    workRead.mockResolvedValue({ items: [queued] } as never)
    mount()
    await waitFor(() => expect(workRead).toHaveBeenCalled())
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
  })

  it('shows the plain capacity error while the admission work has not loaded', async () => {
    workRead.mockReturnValue(new Promise(() => {}))
    vi.mocked(api.sharedCrewCapacity).mockRejectedValue(new Error('capacity read failed'))
    mount({ admissionQueued: true, admissionWorkId: admissionQueued.work_id })
    const notice = await findQueueState('queued-send-capacity-error')
    expect(within(notice).getByText('Could not check how many turns can start early.')).toBeVisible()
    expect(notice).not.toHaveTextContent('Start now may still work.')
    expect(screen.queryByTestId('start-now')).toBeNull()
  })

  it('hides the action when an older gateway supplies no admission work id', async () => {
    mount({ admissionWorkId: undefined })
    await findQueueState('queued-send')
    expect(screen.queryByTestId('start-now')).toBeNull()
  })

  it('a teammate never sees it on the line the owner gets it on', async () => {
    mount()
    expect(await findQueueState('start-now')).toBeTruthy()
    cleanup()
    held.actions.add('start_now.use')
    mount()
    await findQueueState('queued-send')
    expect(screen.queryByTestId('start-now')).toBeNull()
  })

  it.each([
    ['a memory refusal', () => startNow.mockResolvedValue({ ok: false, code: 'memory_floor' }), 'start-now-refusal'],
    ['a failed press', () => startNow.mockRejectedValue(new Error('network down')), 'start-now-error'],
  ] as const)('keeps the limit line beside %s, since that notice does not say it', async (_name, arrange, noticeId) => {
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity({ start_now: { in_use: 2, max: 2 } }))
    arrange()
    mount()
    const reason = 'Two messages already started early. Try again when one ends. Until then, Start now is refused.'
    // The capability read enables the capacity query, so this waits as long as a queue read.
    await waitFor(() => expect(screen.getByTestId('queued-send-start-now-cost')).toHaveTextContent(reason), QUEUE_READ_TIMEOUT)
    fireEvent.click(screen.getByTestId('start-now'))
    expect(await findQueueState(noticeId)).not.toHaveTextContent(reason)
    expect(screen.getByTestId('queued-send-start-now-cost')).toHaveTextContent(reason)
  })

  it('stops dimming Start now once a capacity refresh fails, and says the count is unknown instead of a free start', async () => {
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity({ start_now: { in_use: 2, max: 2 } }))
    startNow.mockResolvedValue({ ok: false, code: 'not_queued' })
    mount()
    const button = await findQueueState('start-now')
    // The capability read enables the capacity query, so this waits as long as a queue read.
    await waitFor(() => expect(button).toHaveAttribute('aria-disabled', 'true'), QUEUE_READ_TIMEOUT)
    vi.mocked(api.sharedCrewCapacity).mockRejectedValue(new Error('capacity read failed'))
    fireEvent.click(button)
    const notice = await findQueueState('queued-send-capacity-error')
    // Beside Start now, a plain line with its next step, not the read's own error.
    expect(notice).toHaveTextContent('Could not check how many turns can start early. Start now may still work.')
    expect(notice).not.toHaveTextContent('capacity read failed')
    expect(screen.getByTestId('start-now')).not.toHaveAttribute('aria-disabled')
    expect(screen.getByTestId('start-now')).not.toHaveClass('opacity-60')
    const line = screen.getByTestId('queued-send-start-now-cost')
    expect(line).toHaveTextContent('May be refused: the number of early starts is not known. If refused, this turn stays in the queue. Otherwise it runs over the limit it waits on, using one early start. Other queued turns keep their place.')
    expect(line).not.toHaveTextContent('Runs your message now')
    expect(document.getElementById(screen.getByTestId('start-now').getAttribute('aria-describedby') ?? '')).toHaveTextContent('May be refused: the number of early starts is not known. If refused, this turn stays in the queue. Otherwise it runs over the limit it waits on, using one early start. Other queued turns keep their place.')
    // The chat adds no retry control: the line keeps Queued, Cancel and Start now only.
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })

  it('says nothing about a free start beside a limit refusal when the refresh then fails', async () => {
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity({ start_now: { in_use: 2, max: 2 } }))
    startNow.mockResolvedValue({ ok: false, code: 'start_now_limit' })
    mount()
    const button = await findQueueState('start-now')
    // The capability read enables the capacity query, so this waits as long as a queue read.
    await waitFor(() => expect(button).toHaveAttribute('aria-disabled', 'true'), QUEUE_READ_TIMEOUT)
    vi.mocked(api.sharedCrewCapacity).mockRejectedValue(new Error('capacity read failed'))
    fireEvent.click(button)
    const notice = await findQueueState('queued-send-capacity-error')
    expect(within(notice).getByText('Could not check how many turns can start early.')).toBeVisible()
    expect(notice).not.toHaveTextContent('Start now may still work.')
    expect(screen.getByTestId('start-now-refusal')).toHaveTextContent('Until then, Start now is refused.')
    expect(screen.queryByTestId('queued-send-start-now-cost')).toBeNull()
    expect(screen.getByTestId('start-now')).not.toHaveAttribute('aria-disabled')
  })

  it.each([
    ['start_now_limit', 'Two messages already started early. Try again when one ends. Until then, Start now is refused.'],
    ['memory_floor', 'The host cannot confirm enough memory is available. Try again soon.'],
  ] as const)('a %s refusal offers a hand-off and keeps the button', async (code, line) => {
    startNow.mockResolvedValue({ ok: false, code })
    mount()
    fireEvent.click(await findQueueState('start-now'))
    const notice = await findQueueState('start-now-refusal')
    expect(notice).toHaveTextContent(line)
    expect(within(notice).getByRole('button', { name: 'Ask the agent' })).toBeTruthy()
    expect(screen.getByTestId('start-now')).not.toBeDisabled()
  })

  it('puts Ask the agent under a refusal, so the sentence keeps the row width', async () => {
    startNow.mockResolvedValue({ ok: false, code: 'memory_floor' })
    mount()
    fireEvent.click(await findQueueState('start-now'))
    const notice = await findQueueState('start-now-refusal')
    expect(notice).toHaveClass('flex-wrap')
    expect(within(notice).getByText('The host cannot confirm enough memory is available. Try again soon.')).toHaveClass('grow', 'basis-[calc(100%-2rem)]')
  })

  it('shows a refusal below the Queued line, so Start now stays beside Cancel', async () => {
    startNow.mockResolvedValue({ ok: false, code: 'start_now_limit' })
    mount()
    const button = await findQueueState('start-now')
    fireEvent.click(button)
    const notice = await findQueueState('start-now-refusal')
    const row = screen.getByRole('button', { name: 'Cancel' }).parentElement
    expect(row?.contains(button)).toBe(true)
    expect(row?.contains(notice)).toBe(false)
    expect(screen.getByTestId('queued-send').contains(notice)).toBe(true)
  })

  it('stops the error hand-off click before it reaches the session row', async () => {
    const parentClick = vi.fn()
    startNow.mockRejectedValue(new Error('start failed at runtime'))
    mount({ parentClick })
    fireEvent.click(await findQueueState('start-now'))
    const notice = await findQueueState('start-now-error')
    expect(notice).toHaveTextContent('Start now failed.')
    expect(notice).not.toHaveTextContent('start failed at runtime')
    parentClick.mockClear()
    fireEvent.click(within(notice).getByRole('button', { name: 'Ask the agent' }))
    expect(parentClick).not.toHaveBeenCalled()
  })

  it('hands the failed Start now request to the agent with its report', async () => {
    startNow.mockRejectedValue(failedRequest('/api/chat/slots/tab-1/start-now'))
    mount()
    fireEvent.click(await findQueueState('start-now'))
    const notice = await findQueueState('start-now-error')
    fireEvent.click(within(notice).getByRole('button', { name: 'Ask the agent' }))
    const prompt = vi.mocked(sendErrorToChat).mock.calls.at(-1)?.[0]
    expect(prompt).toContain('runtime_error')
    expect(prompt).toContain('500')
  })

  it('translates the open Start now failure again after a language change', async () => {
    startNow.mockRejectedValue(new Error('start failed at runtime'))
    const { rerender } = mount()
    fireEvent.click(await findQueueState('start-now'))
    await findQueueState('start-now-error')
    await act(async () => { await i18next.changeLanguage('de') })
    rerender()
    expect(screen.getByTestId('start-now-error')).toHaveTextContent('Sofortstart fehlgeschlagen.')
  })

  it('keeps keyboard focus while a refused start is busy and after it settles', async () => {
    let resolveStart: (value: { ok: false; code: 'start_now_limit' }) => void = () => {}
    startNow.mockImplementation(() => new Promise(resolve => { resolveStart = resolve }))
    mount()
    const button = await findQueueState('start-now')
    button.focus()
    fireEvent.click(button)
    await waitFor(() => expect(button).toHaveAttribute('aria-busy', 'true'))
    expect(button).not.toBeDisabled()
    expect(document.activeElement).toBe(button)
    resolveStart({ ok: false, code: 'start_now_limit' })
    await findQueueState('start-now-refusal')
    expect(document.activeElement).toBe(button)
  })

  it('a turn no longer queued gets no line, only a fresh read', async () => {
    startNow.mockResolvedValue({ ok: false, code: 'not_queued' })
    mount()
    fireEvent.click(await findQueueState('start-now'))
    await waitFor(() => expect(workRead).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('start-now-refusal')).toBeNull()
    expect(screen.queryByTestId('start-now-error')).toBeNull()
  })
})

describe('the member whose turn was jumped', () => {
  const sentence = 'The Crew owner started a turn ahead of the queue.'

  beforeEach(() => {
    held.actions.add('start_now.use')
    vi.mocked(api.viewerOwnerOk).mockResolvedValue(false)
  })

  it('reads one generic sentence while a forced turn runs under a set Crew limit', async () => {
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity({ crew_concurrency_set: true, start_now: { in_use: 1, max: 2 } }))
    mount()
    expect(await findQueueState('queued-send-started-ahead')).toHaveTextContent(sentence)
  })

  it.each([
    ['no Crew limit is set', { crew_concurrency_set: false, start_now: { in_use: 1, max: 2 } }],
    ['no forced turn runs', { crew_concurrency_set: true, start_now: { in_use: 0, max: 2 } }],
  ])('reads nothing extra when %s', async (_name, over) => {
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity({ crew_concurrency_set: true, start_now: { in_use: 1, max: 2 } }))
    mount()
    expect(await findQueueState('queued-send-started-ahead')).toBeTruthy()
    cleanup()
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity(over))
    mount()
    expect(await findQueueState('queued-send-why')).toHaveTextContent('Crew limit: 5 of 4 running')
    await waitFor(() => expect(api.viewerOwnerOk).toHaveBeenCalled())
    await waitFor(() => expect(screen.queryByTestId('queued-send-started-ahead')).toBeNull())
  })
})
