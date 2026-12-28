import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { AcceptedWork, CapacityResponse } from '../../../api/sharedCrew'
import { api } from '../../../api/client'
import { ALL_UNAVAILABLE } from '../../../api/sharedCrewUi'
import type { ChatMessage } from '../../../types'
import { __resetGatewayConnectedForTests, setGatewayConnected } from '../../../utils/errorReport'
import { QueuedSendLabel } from './QueuedSendLabel'
import { queuedAdmissionRow } from './queuedAdmissionRow'

const held = vi.hoisted(() => ({ actions: new Set<string>() }))
vi.mock('../../../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: (action: string) => held.actions.has(action) }))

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
} = {}) {
  const admissionQueued = options.admissionQueued ?? true
  const admissionWorkId = Object.hasOwn(options, 'admissionWorkId')
    ? options.admissionWorkId
    : 'w-admission'
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <div role="presentation" onClick={options.parentClick}>
        <QueuedSendLabel
          slotKey="tab-1"
          admissionQueued={admissionQueued}
          admissionWorkId={admissionWorkId}
        />
      </div>
    </QueryClientProvider>,
  )
}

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

afterEach(() => __resetGatewayConnectedForTests())

describe('Start now on the queued line', () => {
  it('keeps the action on the admitted turn when a follow-up is parked', () => {
    const messages = [
      { role: 'user', content: 'waiting turn' },
      { role: 'user', content: 'parked follow-up', meta: { queuedEntryId: 'q-follow-up' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true)).toBe(0)
    expect(queuedAdmissionRow(messages, false)).toBe(-1)
  })

  it('keeps the action on the waiting turn while its follow-up is still parked', () => {
    const messages = [
      { role: 'user', content: 'waiting turn' },
      { role: 'user', content: 'parked follow-up', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-a')).toBe(0)
  })

  it('moves the action to a drained follow-up once it waits in admission', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'assistant', content: 'done' },
      { role: 'user', content: 'drained follow-up', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-b')).toBe(2)
    expect(queuedAdmissionRow(messages, true, 'w-a')).toBe(0)
  })

  it('moves the action to the last of the follow-ups a drain merged under a new work id', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'user', content: 'follow-up b', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
      { role: 'user', content: 'follow-up c', meta: { queuedEntryId: 'q-c', sharedCrewWork: 'w-c' } },
      { role: 'assistant', content: 'done', meta: { turn_stats: { elapsed_s: 1 } } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-merged')).toBe(2)
    expect(queuedAdmissionRow([...messages, { role: 'user', content: 'merged row' } as ChatMessage], true, 'w-merged')).toBe(4)
  })

  it('keeps the action on the follow-up its work id names when a later send is parked after the turn end', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'user', content: 'follow-up b', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
      { role: 'assistant', content: 'done', meta: { turn_stats: { elapsed_s: 1 } } },
      { role: 'user', content: 'later c', meta: { queuedEntryId: 'q-c', sharedCrewWork: 'w-c' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-b')).toBe(1)
  })

  it('leaves a send parked after the turn end out of a merged turn', () => {
    const messages = [
      { role: 'user', content: 'finished turn' },
      { role: 'user', content: 'follow-up b', meta: { queuedEntryId: 'q-b', sharedCrewWork: 'w-b' } },
      { role: 'user', content: 'follow-up c', meta: { queuedEntryId: 'q-c', sharedCrewWork: 'w-c' } },
      { role: 'assistant', content: 'done', meta: { turn_stats: { elapsed_s: 1 } } },
      { role: 'user', content: 'later d', meta: { queuedEntryId: 'q-d', sharedCrewWork: 'w-d' } },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-merged')).toBe(2)
  })

  it('puts the action on the newest message with no parked follow-up', () => {
    const messages = [
      { role: 'user', content: 'earlier' },
      { role: 'assistant', content: 'reply' },
      { role: 'user', content: 'newest' },
    ] as ChatMessage[]
    expect(queuedAdmissionRow(messages, true, 'w-c')).toBe(2)
  })

  it('says what Start now costs beside the button', async () => {
    mount()
    const button = await findQueueState('start-now')
    expect(document.getElementById(button.getAttribute('aria-describedby') ?? '')).toHaveTextContent('Runs this turn past the Crew limit. Other queued turns keep their place. Up to two can start early at once.')
    expect(within(button.parentElement as HTMLElement).getByRole('button', { name: 'More information' })).toBeInTheDocument()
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
    fireEvent.click(screen.getByRole('button', { name: 'Cancel this queued message' }))
    await waitFor(() => expect(cancelWork).toHaveBeenCalledWith('w-admission', 7))
  })

  it('offers no Cancel when the admission work is absent from the queued items', async () => {
    workRead.mockResolvedValue({ items: [queued] } as never)
    mount()
    await waitFor(() => expect(workRead).toHaveBeenCalled())
    expect(screen.queryByRole('button', { name: 'Cancel this queued message' })).toBeNull()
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
    ['start_now_limit', 'Both early starts are in use. Try again when one ends.'],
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

  it('shows a refusal below the Queued line, so Start now stays beside Cancel', async () => {
    startNow.mockResolvedValue({ ok: false, code: 'start_now_limit' })
    mount()
    const button = await findQueueState('start-now')
    fireEvent.click(button)
    const notice = await findQueueState('start-now-refusal')
    const row = screen.getByRole('button', { name: 'Cancel this queued message' }).parentElement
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
    parentClick.mockClear()
    fireEvent.click(within(notice).getByRole('button', { name: 'Ask the agent' }))
    expect(parentClick).not.toHaveBeenCalled()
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
