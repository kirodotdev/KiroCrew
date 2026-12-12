import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { render, screen, waitFor, fireEvent, within, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { AcceptedWork, CapacityResponse, PresenceEntry, SharedDecision } from '../../../api/sharedCrew'
import { api } from '../../../api/client'
import { ALL_UNAVAILABLE } from '../../../api/sharedCrewUi'
import UserMessage from '../UserMessage'
import { QueuedSendLabel, queuedChatTurn } from './QueuedSendLabel'
import { SessionCollabStrip } from './SessionCollabStrip'
import { SendRaceNotice } from './SendRaceNotice'
import { resetSendRaceForTests, setSendRaceNotice } from '../../../api/sendRace'
import { sharedCrewInUse } from '../closedOutsideHere'
import { sharedCrewKeys } from '../../../hooks/sharedCrew/sharedCrewSocket'
import { PresenceChips, SessionPresence } from './PresenceChips'
import { refusalMessage, queuedReason } from './overloadCopy'
import { alreadyResolvedDecision, resolvedByLine, settledElsewhereLine } from '../../../components/chat-input/sharedDecision'
import { readSendReceipt } from '../../../utils/sendDelivery'

vi.mock('../../../api/client', () => ({
  api: {
    sharedCrewCancelWork: vi.fn(),
    sharedCrewCapabilities: vi.fn(),
    sharedCrewWork: vi.fn(),
    sharedCrewCapacity: vi.fn(),
    sharedCrewPresence: vi.fn(),
    sharedCrewDecisions: vi.fn(),
    sharedCrewSendState: vi.fn(),
    sharedCrewViewer: vi.fn(),
    sharedCrewTypingLease: vi.fn(),
    sharedCrewMode: vi.fn(),
    sharedCrewPeople: vi.fn(),
  },
}))

const cancel = vi.mocked(api.sharedCrewCancelWork)
const workRead = vi.mocked(api.sharedCrewWork)

const work = (over: Partial<AcceptedWork>): AcceptedWork => ({
  work_id: 'w1', session_key: 's1', operation: 'chat_turn', state: 'queued', revision: 1,
  accepted_at: 1, expires_at: 2, deadline_at: null, reason: null, ...over,
})
const person = (id: string, name: string) => ({ id, kind: 'human' as const, display: { name, login: '', captured_at: null } })
const capacity = (scope: 'principal' | 'crew' | null): CapacityResponse => ({
  schema_version: 1,
  principal: { active: 2, queued: 1, active_limit: 2, queue_limit: 3 },
  crew: { active: 8, queued: 4, active_limit: 8, queue_limit: 4 },
  enforcement: 'hard', limiting_scope: scope, reason: null, retry_after_seconds: 5,
  queue_expiry_seconds: 600, run_deadline_seconds: null,
})

function mount(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return { qc, ...render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>) }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({ ...ALL_UNAVAILABLE, presence: 'available', attribution: 'available', queueing: 'available' })
  vi.mocked(api.sharedCrewCapacity).mockResolvedValue(capacity('principal'))
  vi.mocked(api.sharedCrewPresence).mockResolvedValue({ entries: [] } as never)
  vi.mocked(api.sharedCrewDecisions).mockResolvedValue({ items: [] } as never)
  vi.mocked(api.sharedCrewSendState).mockResolvedValue({ schema_version: 1, session_key: 's1', revision: 0, last: null } as never)
  vi.mocked(api.sharedCrewViewer).mockResolvedValue(null as never)
  vi.mocked(api.sharedCrewTypingLease).mockResolvedValue(null as never)
  vi.mocked(api.sharedCrewMode).mockResolvedValue(null)
  vi.mocked(api.sharedCrewPeople).mockResolvedValue(null)
})

const STATES = ['submitted', 'queued', 'admitted', 'running', 'cancelling', 'reconciling', 'completed', 'failed', 'cancelled', 'expired'] as const

describe('above the composer', () => {
  it.each(STATES)('shows no work status for %s work', async (state) => {
    workRead.mockResolvedValue({ items: [work({ state })] } as never)
    const { container } = mount(<SessionCollabStrip sessionKey="s1" />)
    await waitFor(() => expect(api.sharedCrewPresence).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 0))
    expect(screen.queryByTestId('work-status-list')).toBeNull()
    expect(screen.queryByRole('button')).toBeNull()
    expect(container).toBeEmptyDOMElement()
  })

  // The strip enables mode and People only after the capabilities query resolves, so these
  // waits sit behind that chain and use CHAIN_TIMEOUT_MS (declared below).
  it('with the Shared Crew preview off, reads the mode once and never People, and the Crew is not in use', async () => {
    vi.mocked(api.sharedCrewMode).mockResolvedValue({ schema_version: 1, mode: 'personal', crew_id: 'c1' } as never)
    const { qc } = mount(<SessionCollabStrip sessionKey="s1" />)
    await waitFor(() => expect(api.sharedCrewMode).toHaveBeenCalledTimes(1), { timeout: CHAIN_TIMEOUT_MS })
    await waitFor(() => expect(qc.getQueryData(sharedCrewKeys.mode)).toBeDefined(), { timeout: CHAIN_TIMEOUT_MS })
    expect(api.sharedCrewPeople).not.toHaveBeenCalled()
    expect(sharedCrewInUse(qc)).toBe(false)
  })

  it('with the Shared Crew preview on, reads People and the mode once', async () => {
    vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({ ...ALL_UNAVAILABLE, presence: 'available', attribution: 'available', shared_crew_preview: true })
    mount(<SessionCollabStrip sessionKey="s1" />)
    await waitFor(() => expect(api.sharedCrewPeople).toHaveBeenCalledTimes(1), { timeout: CHAIN_TIMEOUT_MS })
    expect(api.sharedCrewMode).toHaveBeenCalledTimes(1)
  })

  it('draws nothing of its own while others are present: presence lives in the context row', async () => {
    const me = person('p_me', 'Me')
    vi.mocked(api.sharedCrewViewer).mockResolvedValue(me as never)
    vi.mocked(api.sharedCrewPresence).mockResolvedValue({ entries: [{ principal: person('p_bob', 'Bob'), session_key: 's1', activity: 'typing', connections: 1, expires_at: 0 }] } as never)
    const { container } = mount(<SessionCollabStrip sessionKey="s1" />)
    await waitFor(() => expect(api.sharedCrewPresence).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 0))
    expect(container).toBeEmptyDOMElement()
  })

  it.each(['presence', 'decisions', 'typing lease'] as const)('a failed %s read shows the error notice, not an empty strip', async (which) => {
    const failed = which === 'presence' ? api.sharedCrewPresence : which === 'decisions' ? api.sharedCrewDecisions : api.sharedCrewTypingLease
    vi.mocked(failed).mockRejectedValue(new Error(`${which} read failed`))
    mount(<SessionCollabStrip sessionKey="s1" />)
    expect(await screen.findByTestId('session-collab-error', {}, { timeout: CHAIN_TIMEOUT_MS })).toHaveTextContent(`${which} read failed`)
  })

  it('closes the notice until that read succeeds and then fails again', async () => {
    vi.mocked(api.sharedCrewPresence).mockRejectedValue(new Error('presence read failed'))
    const { qc } = mount(<SessionCollabStrip sessionKey="s1" />)
    const notice = await screen.findByTestId('session-collab-error', {}, { timeout: CHAIN_TIMEOUT_MS })
    fireEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('session-collab-error')).toBeNull()
    const presenceKey = sharedCrewKeys.presence('s1')
    // A failed read stays stale (react-query marks it invalidated), so the next window focus retries it.
    expect(qc.getQueryState(presenceKey)?.isInvalidated).toBe(true)
    // Failing again without a success in between keeps it closed.
    const calls = vi.mocked(api.sharedCrewPresence).mock.calls.length
    await act(async () => { await qc.refetchQueries({ queryKey: presenceKey }) })
    expect(vi.mocked(api.sharedCrewPresence).mock.calls.length).toBe(calls + 1)
    expect(screen.queryByTestId('session-collab-error')).toBeNull()
    vi.mocked(api.sharedCrewPresence).mockResolvedValue({ entries: [] } as never)
    await act(async () => { await qc.refetchQueries({ queryKey: presenceKey }) })
    vi.mocked(api.sharedCrewPresence).mockRejectedValue(new Error('presence read failed again'))
    await act(async () => { await qc.refetchQueries({ queryKey: presenceKey }) })
    expect(await screen.findByTestId('session-collab-error')).toHaveTextContent('presence read failed again')
  })

  it('a notice closed in one session still shows for the same failure in another', async () => {
    vi.mocked(api.sharedCrewPresence).mockRejectedValue(new Error('presence read failed'))
    const { qc, rerender } = mount(<SessionCollabStrip sessionKey="s1" />)
    const notice = await screen.findByTestId('session-collab-error', {}, { timeout: CHAIN_TIMEOUT_MS })
    fireEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('session-collab-error')).toBeNull()
    rerender(<QueryClientProvider client={qc}><SessionCollabStrip sessionKey="s2" /></QueryClientProvider>)
    expect(await screen.findByTestId('session-collab-error', {}, { timeout: CHAIN_TIMEOUT_MS })).toHaveTextContent('presence read failed')
  })

  it('after one closed notice, the strip shows the next failing read', async () => {
    vi.mocked(api.sharedCrewPresence).mockRejectedValue(new Error('presence read failed'))
    vi.mocked(api.sharedCrewDecisions).mockRejectedValue(new Error('decisions read failed'))
    mount(<SessionCollabStrip sessionKey="s1" />)
    await waitFor(() => expect(api.sharedCrewDecisions).toHaveBeenCalled(), { timeout: CHAIN_TIMEOUT_MS })
    const first = await screen.findByTestId('session-collab-error', {}, { timeout: CHAIN_TIMEOUT_MS })
    await waitFor(() => expect(first).toHaveTextContent('presence read failed'), { timeout: CHAIN_TIMEOUT_MS })
    fireEvent.click(within(first).getByRole('button', { name: 'Dismiss' }))
    expect(await screen.findByTestId('session-collab-error')).toHaveTextContent('decisions read failed')
  })

  it('with the Shared Crew preview off, a failed mode read on an ordinary Crew shows no notice', async () => {
    window.localStorage.clear()
    vi.mocked(api.sharedCrewMode).mockRejectedValue(new Error('mode read failed'))
    const { qc, container } = mount(<SessionCollabStrip sessionKey="s1" />)
    await waitFor(() => expect(qc.getQueryState(sharedCrewKeys.mode)?.status).toBe('error'), { timeout: CHAIN_TIMEOUT_MS })
    await new Promise(r => setTimeout(r, 0))
    expect(screen.queryByTestId('session-collab-error')).toBeNull()
    expect(container).toBeEmptyDOMElement()
  })

  it('with the Shared Crew preview off, a failed mode read on a Crew a good read named a relay team Crew shows the notice', async () => {
    window.localStorage.clear()
    onTestFinished(() => window.localStorage.clear())
    vi.mocked(api.sharedCrewMode).mockResolvedValue({ schema_version: 1, mode: 'network', crew_id: 'c1', sources: [{ id: 'kiro_login', state: 'available', reason: '', people: 1 }] } as never)
    const earlier = mount(<SessionCollabStrip sessionKey="s1" />)
    await waitFor(() => expect(earlier.qc.getQueryState(sharedCrewKeys.mode)?.status).toBe('success'), { timeout: CHAIN_TIMEOUT_MS })
    earlier.unmount()
    vi.mocked(api.sharedCrewMode).mockRejectedValue(new Error('mode read failed'))
    mount(<SessionCollabStrip sessionKey="s1" />)
    expect(await screen.findByTestId('session-collab-error', {}, { timeout: CHAIN_TIMEOUT_MS })).toHaveTextContent('mode read failed')
  })

  // The composer dock floats over the transcript: a surface with no pane of its
  // own lets the text scrolled under the dock show through its words.
  it('draws the session-state failure on the dock glass', async () => {
    vi.mocked(api.sharedCrewPresence).mockRejectedValue(new Error('presence read failed'))
    mount(<SessionCollabStrip sessionKey="s1" />)
    const notice = await screen.findByTestId('session-collab-error', {}, { timeout: CHAIN_TIMEOUT_MS })
    expect(notice.parentElement).toHaveClass('liquid-glass', 'glass-thick')
    // Red text on a red-mixed pane falls below AA in some dark palettes.
    expect(notice.parentElement).not.toHaveClass('glass-danger')
  })

  it('draws the lost send race on the dock glass', () => {
    onTestFinished(resetSendRaceForTests)
    const winner = { revision: 4, principal: person('p_alice', 'alice'), message_id: 'm-alice', accepted_at: 1 }
    setSendRaceNotice('s1', { error: 'someone else sent first', code: 'send_race', session_key: 's1', current_revision: 4, winner })
    mount(<SendRaceNotice sessionKey="s1" onSendNow={vi.fn()} />)
    expect(screen.getByTestId('send-race-notice')).toHaveClass('liquid-glass', 'glass-thick')
  })
})

describe('queued send on its bubble', () => {
  it('a failed work read shows the error notice, not nothing', async () => {
    workRead.mockRejectedValue(new Error('work read failed'))
    mount(<QueuedSendLabel slotKey="s1" />)
    expect(await screen.findByTestId('queued-send-read-error')).toHaveTextContent('work read failed')
  })

  it('a failed capacity read beside a queued send shows the error notice', async () => {
    workRead.mockResolvedValue({ items: [work({})] } as never)
    vi.mocked(api.sharedCrewCapacity).mockRejectedValue(new Error('capacity read failed'))
    mount(<QueuedSendLabel slotKey="s1" />)
    expect(await screen.findByTestId('queued-send-capacity-error')).toHaveTextContent('capacity read failed')
    expect(screen.getByTestId('queued-send')).toBeInTheDocument()
  })

  it('picks the newest chat turn waiting for capacity', () => {
    expect(queuedChatTurn([work({ work_id: 'a' }), work({ work_id: 'b' }), work({ work_id: 'c', state: 'running' })])?.work_id).toBe('b')
    expect(queuedChatTurn([work({ operation: 'app_launch' as never })])).toBeNull()
    expect(queuedChatTurn([work({ state: 'completed' })])).toBeNull()
  })

  it('shows Queued with its own Cancel, naming whose limit holds it', async () => {
    workRead.mockResolvedValue({ items: [work({ reason: 'principal_active_limit' })] } as never)
    mount(<QueuedSendLabel slotKey="s1" />)
    expect(await screen.findByText('Queued')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('queued-send-why')).toHaveTextContent('Your limit: 2 of 2 running'))
    expect(screen.getByRole('button', { name: 'Cancel this queued message' })).toBeInTheDocument()
  })

  it('says nothing more than Queued when the reason is not known', async () => {
    workRead.mockResolvedValue({ items: [work({ reason: null })] } as never)
    vi.mocked(api.sharedCrewCapacity).mockResolvedValue(null as never)
    mount(<QueuedSendLabel slotKey="s1" />)
    expect(await screen.findByText('Queued')).toBeInTheDocument()
    await waitFor(() => expect(api.sharedCrewCapacity).toHaveBeenCalled())
    expect(screen.queryByTestId('queued-send-why')).toBeNull()
  })

  it.each(['running', 'cancelling', 'completed', 'failed'] as const)('shows nothing for %s work', async (state) => {
    workRead.mockResolvedValue({ items: [work({ state })] } as never)
    const { container } = mount(<QueuedSendLabel slotKey="s1" />)
    await waitFor(() => expect(workRead).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 0))
    expect(container).toBeEmptyDOMElement()
  })

  it('cancel calls the API once at the shown revision and the label goes away', async () => {
    workRead.mockResolvedValue({ items: [work({ revision: 1 })] } as never)
    let settle: (v: Awaited<ReturnType<typeof api.sharedCrewCancelWork>>) => void = () => {}
    cancel.mockReturnValue(new Promise(r => { settle = r }))
    mount(<QueuedSendLabel slotKey="s1" />)
    const btn = await screen.findByRole('button', { name: 'Cancel this queued message' })
    fireEvent.click(btn)
    fireEvent.click(btn)
    settle({ ok: true, work: work({ state: 'cancelled', revision: 2 }) })
    await waitFor(() => expect(screen.queryByTestId('queued-send')).toBeNull())
    expect(cancel).toHaveBeenCalledTimes(1)
    expect(cancel).toHaveBeenCalledWith('w1', 1)
  })

  it('a stale cancel adopts the server state and says so', async () => {
    workRead.mockResolvedValue({ items: [work({ revision: 1 })] } as never)
    cancel.mockResolvedValue({ ok: false, conflict: true, current: work({ state: 'running', revision: 5 }), code: 'stale_revision' })
    const { qc } = mount(<QueuedSendLabel slotKey="s1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel this queued message' }))
    expect(await screen.findByText('Not cancelled: it already started.')).toBeInTheDocument()
    expect((qc.getQueryData(['shared-crew', 'work', 's1']) as { items: AcceptedWork[] }).items[0].revision).toBe(5)
  })

  it.each(['admitted', 'running', 'cancelling', 'reconciling'] as const)('a stale cancel that finds the work %s says it already started', async (state) => {
    workRead.mockResolvedValue({ items: [work({ revision: 1 })] } as never)
    cancel.mockResolvedValue({ ok: false, conflict: true, current: work({ state, revision: 2 }), code: 'stale_revision' })
    mount(<QueuedSendLabel slotKey="s1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel this queued message' }))
    expect(await screen.findByText('Not cancelled: it already started.')).toBeInTheDocument()
  })

  it.each(['expired', 'completed', 'failed'] as const)('a stale cancel that finds the work %s says it ended, never that it started', async (state) => {
    workRead.mockResolvedValue({ items: [work({ revision: 1 })] } as never)
    cancel.mockResolvedValue({ ok: false, conflict: true, current: work({ state, revision: 2 }), code: 'stale_revision' })
    mount(<QueuedSendLabel slotKey="s1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel this queued message' }))
    expect(await screen.findByText('Not cancelled: it already ended.')).toBeInTheDocument()
    expect(screen.queryByText('Not cancelled: it already started.')).toBeNull()
  })

  it('a stale cancel on work someone else already cancelled does not claim it started', async () => {
    workRead.mockResolvedValue({ items: [work({ revision: 1 })] } as never)
    cancel.mockResolvedValue({ ok: false, conflict: true, current: work({ state: 'cancelled', revision: 2 }), code: 'stale_revision' })
    mount(<QueuedSendLabel slotKey="s1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel this queued message' }))
    await waitFor(() => expect(cancel).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(screen.queryByTestId('queued-send')).toBeNull())
    expect(screen.queryByText('Not cancelled: it already started.')).toBeNull()
  })

  it('rides only the bubble the transcript flags, running turn or not', async () => {
    workRead.mockResolvedValue({ items: [work({})] } as never)
    const bubble = (show: boolean) => (
      <UserMessage content="hi" renderContent={c => <p>{c}</p>} slotKey="s1" slotRunning showQueuedSend={show} />
    )
    const { unmount } = mount(bubble(true))
    expect(await screen.findByTestId('queued-send')).toBeInTheDocument()
    unmount()
    mount(bubble(false))
    await new Promise(r => setTimeout(r, 0))
    expect(screen.queryByTestId('queued-send')).toBeNull()
  })
})

describe('PresenceChips', () => {
  const entry = (id: string, name: string, activity: PresenceEntry['activity'], connections = 1): PresenceEntry =>
    ({ principal: person(id, name), session_key: 's1', activity, connections, expires_at: 0 })

  it('shows one chip per person and leaves the viewer out', () => {
    mount(<PresenceChips viewer={person('p_me', 'Me')} entries={[
      entry('p_me', 'Me', 'typing', 3),
      entry('p_bob', 'Bob Example', 'typing', 4),
      entry('p_ann', 'Ann', 'viewing'),
    ]} />)
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
  })

  it('names each chip by the person, with the name as its hover title and no text beside it', () => {
    mount(<PresenceChips viewer={person('p_me', 'Me')} entries={[entry('p_bob', 'Bob Example', 'viewing')]} />)
    const chip = screen.getByLabelText('Bob Example')
    expect(chip).toHaveAttribute('title', 'Bob Example')
    expect(chip.textContent).toBe('BE')
    expect(chip).toHaveAttribute('tabindex', '0')
  })

  it('folds everyone past the third into +N', () => {
    mount(<PresenceChips viewer={person('p_me', 'Me')} entries={[
      entry('p_a', 'Ann', 'viewing'), entry('p_b', 'Bob', 'viewing'), entry('p_c', 'Cy', 'viewing'), entry('p_d', 'Di', 'viewing'), entry('p_e', 'Ed', 'viewing'),
    ]} />)
    expect(screen.getAllByRole('listitem')).toHaveLength(4)
    const more = screen.getByText('+2').closest('li')
    expect(more).toHaveAttribute('title', 'Di, Ed')
    expect(more).toHaveAttribute('tabindex', '0')
    expect(screen.queryByLabelText('Di')).toBeNull()
  })

  it('exactly three people draw three chips and no overflow', () => {
    mount(<PresenceChips viewer={null} entries={[entry('p_a', 'Ann', 'viewing'), entry('p_b', 'Bob', 'viewing'), entry('p_c', 'Cy', 'viewing')]} />)
    expect(screen.getAllByRole('listitem')).toHaveLength(3)
    expect(screen.queryByText(/^\+/)).toBeNull()
  })

  it('never says who is typing: the locked composer says it once', () => {
    mount(<PresenceChips viewer={person('p_me', 'Me')} entries={[entry('p_bob', 'Bob Example', 'typing')]} />)
    expect(screen.getByLabelText('Bob Example')).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/typing/i)
    expect(document.body.innerHTML).not.toMatch(/typing/i)
  })

  it('handles a long name and an Unattributed person without breaking', () => {
    const long = 'A'.repeat(200)
    mount(<PresenceChips viewer={null} entries={[entry('p_l', long, 'viewing'), { ...entry('p_unknown', '', 'viewing'), principal: { id: 'p_unknown', kind: 'unknown', display: { name: '', login: '', captured_at: null } } }]} />)
    expect(screen.getByLabelText(long)).toBeInTheDocument()
    expect(screen.getByLabelText('Unattributed')).toBeInTheDocument()
  })

  it('renders nothing when nobody else is here', () => {
    const { container } = mount(<PresenceChips viewer={person('p_me', 'Me')} entries={[entry('p_me', 'Me', 'viewing')]} />)
    expect(container).toBeEmptyDOMElement()
  })
})

// The chips wait on capabilities, then mode and people, then the viewer and presence:
// each hop is its own query, so the waits that sit behind that chain get a longer bound.
const CHAIN_TIMEOUT_MS = 5000

describe('SessionPresence', () => {
  const bob = person('p_bob', 'Bob')
  const here = (p: ReturnType<typeof person>, activity: PresenceEntry['activity'] = 'viewing') =>
    ({ principal: p, session_key: 's1', activity, connections: 1, expires_at: 0 })
  const team = () => {
    vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({ ...ALL_UNAVAILABLE, presence: 'available', attribution: 'available', shared_crew_preview: true })
    vi.mocked(api.sharedCrewMode).mockResolvedValue({ schema_version: 1, mode: 'network', crew_id: 'c1' } as never)
    vi.mocked(api.sharedCrewPeople).mockResolvedValue({ schema_version: 1, directory: { state: 'unavailable' }, people: [{ principal: bob, sources: ['observed'], is_viewer: false }] } as never)
    vi.mocked(api.sharedCrewViewer).mockResolvedValue(person('p_me', 'Me') as never)
  }

  it('draws one chip row for a teammate, however they are active', async () => {
    team()
    vi.mocked(api.sharedCrewPresence).mockResolvedValue({ entries: [here(person('p_me', 'Me')), here(bob, 'typing')] } as never)
    mount(<SessionPresence sessionKey="s1" />)
    const chips = await screen.findByTestId('presence-chips', {}, { timeout: CHAIN_TIMEOUT_MS })
    expect(chips.querySelectorAll('li')).toHaveLength(1)
    expect(screen.getAllByTestId('presence-chips')).toHaveLength(1)
  })

  it('draws nothing in a solo session, where only the viewer is present', async () => {
    team()
    vi.mocked(api.sharedCrewPresence).mockResolvedValue({ entries: [here(person('p_me', 'Me'))] } as never)
    const { container, qc } = mount(<SessionPresence sessionKey="s1" />)
    await waitFor(() => expect(qc.getQueryData(['shared-crew', 'presence', 's1'])).toBeDefined(), { timeout: CHAIN_TIMEOUT_MS })
    await waitFor(() => expect(qc.getQueryData(['shared-crew', 'viewer'])).toBeDefined(), { timeout: CHAIN_TIMEOUT_MS })
    expect(container).toBeEmptyDOMElement()
  })

  it('draws nothing while the viewer read is pending, so the viewer never flashes as a teammate', async () => {
    team()
    const me = person('p_me', 'Me')
    let resolveViewer: (v: unknown) => void = () => {}
    vi.mocked(api.sharedCrewViewer).mockImplementation(() => new Promise(r => { resolveViewer = r }) as never)
    vi.mocked(api.sharedCrewPresence).mockResolvedValue({ entries: [here(me)] } as never)
    const { container, qc } = mount(<SessionPresence sessionKey="s1" />)
    await waitFor(() => expect(qc.getQueryData(['shared-crew', 'presence', 's1'])).toBeDefined(), { timeout: CHAIN_TIMEOUT_MS })
    expect(container).toBeEmptyDOMElement()
    resolveViewer(me)
    await waitFor(() => expect(qc.getQueryData(['shared-crew', 'viewer'])).toBeDefined())
    expect(container).toBeEmptyDOMElement()
  })

  it('draws nothing while the Shared Crew preview is off', async () => {
    team()
    vi.mocked(api.sharedCrewCapabilities).mockResolvedValue({ ...ALL_UNAVAILABLE, presence: 'available', attribution: 'available', shared_crew_preview: false })
    vi.mocked(api.sharedCrewPresence).mockResolvedValue({ entries: [here(bob)] } as never)
    const { container, qc } = mount(<SessionPresence sessionKey="s1" />)
    await waitFor(() => expect(qc.getQueryData(['shared-crew', 'presence', 's1'])).toBeDefined(), { timeout: CHAIN_TIMEOUT_MS })
    expect(container).toBeEmptyDOMElement()
  })
})

describe('shared decisions', () => {
  const decision = (state: SharedDecision['state'], outcome = ''): SharedDecision => ({
    decision_id: 'approval:2:s1:7', kind: 'approval', session_key: 's1', state, revision: 2,
    initiator: person('p_a', 'Alice'), responder: state === 'resolved' ? person('p_b', 'Bob') : null,
    outcome, resolved_at: state === 'resolved' ? 10 : null,
  })
  const question = (state: SharedDecision['state'], outcome = ''): SharedDecision => ({ ...decision(state, outcome), kind: 'question' })

  it('reads every settled verdict, for a person and for the viewer', () => {
    expect(resolvedByLine(decision('resolved', 'approved'))).toBe('Bob approved')
    expect(resolvedByLine(decision('resolved', 'rejected'))).toBe('Bob rejected')
    expect(resolvedByLine(question('resolved', 'answered'))).toBe('Bob answered')
    // The viewer is named by every id the server lists for them, not only the first.
    const viewer = ['p_b_local', 'p_b']
    expect(resolvedByLine(decision('resolved', 'approved'), viewer)).toBe('You approved')
    expect(resolvedByLine(decision('resolved', 'rejected'), viewer)).toBe('You rejected')
    expect(resolvedByLine(question('resolved', 'answered'), viewer)).toBe('You answered')
    expect(resolvedByLine(decision('resolved', 'approved'), ['p_b_local'])).toBe('Bob approved')
  })

  it('reads a lost race as the winning decision, not a failure', () => {
    const err = { status: 409, body: JSON.stringify({ code: 'already_resolved', decision: decision('resolved', 'rejected') }) }
    const won = alreadyResolvedDecision(err)
    expect(won?.responder?.display.name).toBe('Bob')
    expect(resolvedByLine(won!)).toBe('Bob rejected')
    expect(alreadyResolvedDecision({ status: 404, body: '{}' })).toBeNull()
    expect(alreadyResolvedDecision({ status: 409, body: 'not json' })).toBeNull()
  })

  const local = (name: string) => person('p_local', name)
  const byLocal = (name: string): SharedDecision => ({ ...decision('resolved', 'approved'), initiator: local(name), responder: local(name) })

  it.each(['local-app', 'local-startup'])('never names the local token subject %s', (name) => {
    expect(resolvedByLine(byLocal(name))).toBe('Crew owner approved')
    expect(resolvedByLine(byLocal(name), ['p_local'])).toBe('You approved')
  })

  it('names a teammate whose display name looks like the local token', () => {
    const mate = { ...byLocal('local-app'), responder: { id: 'p_t', kind: 'human' as const, display: { name: 'local-app', login: 'mate@example.com', captured_at: null } } }
    expect(resolvedByLine(mate)).toBe('local-app approved')
  })

  it('tells a lost race without a name', () => {
    expect(settledElsewhereLine(decision('resolved', 'approved'))).toBe('Already approved elsewhere')
    expect(settledElsewhereLine(decision('resolved', 'rejected'))).toBe('Already rejected elsewhere')
  })
})

describe('overload copy', () => {
  it('separates a personal limit from a Crew-wide one and says the draft is kept', () => {
    const mine = refusalMessage({ code: 'principal_active_limit', capacity: capacity('principal') })
    const crew = refusalMessage({ code: 'crew_active_limit', capacity: capacity('crew') })
    expect(mine).toBe("You're at your limit (2 of 2 running). Your draft is kept. Try again soon.")
    expect(crew).toBe('Crew is at its limit (8 of 8 running). Your draft is kept. Try again soon.')
    for (const s of [mine, crew]) expect(s).not.toMatch(/second|minute/i)
  })

  it('leaves non Shared Crew refusals to the caller', () => {
    expect(refusalMessage({ code: 'slot_busy' })).toBeNull()
    expect(refusalMessage({})).toBeNull()
  })

  it('falls back to the reason when no capacity is known', () => {
    expect(queuedReason('crew_queue_full', null)).toBe('Waiting on the Crew limit')
    expect(queuedReason(null, null)).toBeNull()
  })
})

describe('send receipt', () => {
  const response = (status: number, body: unknown) => ({
    ok: status < 300, status, headers: { get: () => 'application/json' }, json: async () => body,
  }) as unknown as Response

  it('counts a host-accepted queued work item as accepted, not refused', async () => {
    const r = await readSendReceipt(response(202, { work: work({}) }))
    expect(r.outcome).toBe('accepted')
  })

  it('still reads a limit refusal as refused, so the draft is restored', async () => {
    const r = await readSendReceipt(response(429, { error: 'limit', code: 'principal_active_limit' }))
    expect(r.outcome).toBe('refused')
  })
})
