/** The sidebar's needs-me hover card: when it opens, what it lists, and the two
 *  writes it can make (an approval decision on the strict slot route, and a
 *  quick reply through the composer's send). */
import { useRef } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ChatMessage, ChatSlot } from '../../types'

const sendTurn = vi.hoisted(() => vi.fn())
vi.mock('../../chat-core/transport/sendTurn', () => ({ sendTurn, mintSendId: () => 'send-1' }))
const resolveAskAfterSend = vi.hoisted(() => vi.fn(async () => true))
vi.mock('../../lib/resolveAskAfterSend', () => ({ resolveAskAfterSend }))
// No shared-Crew revision read in these tests: the press-time base is simply unknown.
vi.mock('../../hooks/sharedCrew/sendRevisionSeed', () => ({ baseRevisionForPress: async () => undefined }))
vi.mock('mermaid', () => ({ default: { initialize: vi.fn(), render: vi.fn() } }))
const announceSentIn = vi.hoisted(() => vi.fn())
vi.mock('../../hooks/useTranscriptAnnouncement', async importActual => ({
  ...await importActual<typeof import('../../hooks/useTranscriptAnnouncement')>(),
  announceSentIn,
}))

const api = vi.hoisted(() => ({
  approveChatSlot: vi.fn(),
  decideApproval: vi.fn(),
  resolveApproval: vi.fn(),
  sessionSummary: vi.fn(),
  chatSlotDetail: vi.fn(),
}))
vi.mock('../../api/client', async importActual => {
  const actual = await importActual<typeof import('../../api/client')>()
  return { ...actual, api }
})

import mermaid from 'mermaid'
import NeedsMeHoverLayer, { CLOSE_GRACE_MS, FINE_POINTER_QUERY, OPEN_DELAY_MS } from './NeedsMeHoverCard'
import { collectAsks } from './needsMeCard'
import { pickRecap } from '../../types/sessionSummary'
import { store } from '../../store'
import { sseSlots } from '../../store/dashboardSlice'
import { clearQuestionCard, setQuestionCard } from '../../store/chatSlice'
import { sendRaceNoticeFor } from '../../api/sendRace'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../../hooks/useEscapeLayer'

const LONG_COMMAND = "npx playwright test tests/auth --project=chromium --workers=2 --reporter=line --grep '@redirect' && git log --oneline -3"

function permission(over: Record<string, unknown> = {}): ChatMessage {
  return {
    role: 'permission', content: '🔧 Shell', cls: '',
    meta: { approval_id: 'req-1', mid: 'mid-1', tool_name: 'Shell', tool_purpose: 'Run the auth tests, then show the last commits', full_command: LONG_COMMAND, ...over },
  } as ChatMessage
}

const SLOTS: ChatSlot[] = [
  { key: 'gate', title: 'Fix login redirect', messages: 9, running: true, pending_approval: true, last_message: 'Ready to push.' },
  { key: 'blocked', title: 'Blocked only', messages: 4, running: true, pending_approval: true },
  { key: 'idle', title: 'Idle', messages: 3, running: false },
  { key: 'ask', title: 'Release notes', messages: 5, running: true, needs_input: true },
  { key: 'worker', title: 'Crew worker', messages: 6, running: true, pending_approval: true, crew_root: 'conductor-1' },
  { key: 'choice', title: 'Pick a plan', messages: 4, running: false, has_options: true, options: ['Upgrade both', 'Pin until next week'], last_message: 'Upgrade both now, or pin until next week?' },
  { key: 'deploy', title: 'Ship it', messages: 4, running: false, has_options: true, options: ['@deploy', 'Approve $40 spend'], last_message: 'Deploy now?' },
] as ChatSlot[]

let fine = true
function stubMatchMedia() {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true, writable: true,
    value: (q: string) => ({
      matches: q === FINE_POINTER_QUERY ? fine : false, media: q, onchange: null,
      addListener: () => {}, removeListener: () => {}, addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false,
    }),
  })
}

function Sidebar() {
  const ref = useRef<HTMLDivElement>(null)
  return (
    <div ref={ref}>
      {SLOTS.map(s => (
        <div key={s.key} data-slot-key={s.key}>
          <div data-session-row={s.key} role="button" tabIndex={0} data-testid={`row-${s.key}`}>{s.title}</div>
        </div>
      ))}
      {/* A peer crew's row whose raw key collides with the local 'gate' slot. */}
      <div data-slot-key="gate"><div data-session-row="peer-1:gate" role="button" tabIndex={0} data-testid="row-peer">Peer gate</div></div>
      <NeedsMeHoverLayer rootRef={ref} />
    </div>
  )
}

function mount(below?: string[]) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<Provider store={store}><QueryClientProvider client={qc}>{below && <FlyoutBelow log={below} />}<Sidebar /></QueryClientProvider></Provider>)
}

/** A lower Escape layer, as the sidebar flyout the rows sit in registers one. */
function FlyoutBelow({ log }: { log: string[] }) {
  useEscapeLayer(true, () => { log.push('flyout'); return 'take' }, ESCAPE_PRIORITY.flyout)
  return null
}

function hover(key: string) {
  fireEvent.pointerOver(screen.getByTestId(`row-${key}`))
  act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS + 10) })
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  fine = true
  stubMatchMedia()
  store.dispatch(sseSlots(SLOTS))
  store.dispatch(clearQuestionCard({ slot: 'ask' }))
  api.sessionSummary.mockResolvedValue({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null })
  api.chatSlotDetail.mockImplementation(async (slot: string) => ({
    key: slot, running: true, total: 2, has_more: false, next_before: 0,
    messages: slot === 'choice'
      ? [{ role: 'assistant', content: 'Two packages have major updates. Upgrade both now, or pin until next week?', cls: '' } as ChatMessage]
      : slot === 'deploy'
      ? [{ role: 'assistant', content: 'The build is green. Deploy now?', cls: '' } as ChatMessage]
      : slot === 'blocked'
      ? [permission({ approval_id: 'req-9', mid: 'mid-9', deny_override_rule: 'rm-rf' })]
      : [permission()],
  }))
  api.decideApproval.mockResolvedValue({ ok: true })
  sendTurn.mockResolvedValue({ status: 'dispatched' })
})
afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('NeedsMeHoverCard', () => {
  it('opens on hover for a needs-me row and lists the full command, with no Open control', async () => {
    mount()
    hover('gate')
    const card = await screen.findByTestId('needs-me-card')
    expect(card.getAttribute('role')).toBe('dialog')
    expect(screen.getByTestId('needs-me-command').textContent).toBe(LONG_COMMAND)
    expect(screen.getByTestId('needs-me-recap').textContent).toBe('Ready to push.')
    expect(screen.queryByRole('button', { name: /^open/i })).toBeNull()
    expect(screen.getByTestId('needs-me-purpose').textContent).toBe('Run the auth tests, then show the last commits')
    expect(screen.getByText('Replies go to the chat. To decide, use the buttons above.')).toBeTruthy()
    expect(screen.getByTestId('needs-me-decision-hint').textContent).toBe('Approve lets the agent do this once. Deny skips it.')
  })

  it('does not open a local card for a peer row whose key collides with a local slot', async () => {
    mount()
    hover('peer')
    await act(async () => { await Promise.resolve() })
    expect(api.chatSlotDetail).not.toHaveBeenCalled()
    expect(screen.queryByTestId('needs-me-card')).toBeNull()
  })

  it('opens for an idle session whose last reply asks for a choice', async () => {
    mount()
    hover('choice')
    const ask = await screen.findByText('Two packages have major updates. Upgrade both now, or pin until next week?')
    const row = ask.closest('[data-kind="reply"]')!
    expect(row.textContent).toContain('Upgrade both')
    expect(row.textContent).toContain('Pin until next week')
    expect(screen.getByTestId('needs-me-recap').textContent).toBe('No recap yet.')
  })

  it('still shows the reply when every option is command-shaped, listed as text', async () => {
    mount()
    hover('deploy')
    const ask = await screen.findByText('The build is green. Deploy now?')
    const row = ask.closest('[data-kind="reply"]')!
    expect(row.textContent).toContain('@deploy')
    expect(row.textContent).toContain('Approve $40 spend')
    expect(row.querySelector('button')).toBeNull()
  })

  it('shows a notice when the approvals cannot be loaded', async () => {
    api.chatSlotDetail.mockRejectedValue(new Error('503'))
    mount()
    hover('gate')
    await screen.findByText('Could not load the approvals. Click the session to see them.')
  })

  it('keeps the reply when the send gets no receipt in time', async () => {
    sendTurn.mockResolvedValue({ status: 'response-late' })
    mount()
    hover('gate')
    const box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'did this land?' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await screen.findByText('Not confirmed yet. Check the session before sending again.')
    expect((box as HTMLTextAreaElement).value).toBe('did this land?')
  })

  it('does not open when the pointer leaves the row before the delay', async () => {
    const { container } = mount()
    fireEvent.pointerOver(screen.getByTestId('row-gate'))
    fireEvent.pointerOver(container.firstElementChild!)
    act(() => { vi.advanceTimersByTime(OPEN_DELAY_MS + 10) })
    await act(async () => { await Promise.resolve() })
    expect(api.chatSlotDetail).not.toHaveBeenCalled()
  })

  it('does not allow a second send after reopening mid-send', async () => {
    let finish: (v: unknown) => void = () => {}
    sendTurn.mockReturnValue(new Promise(r => { finish = r }))
    mount()
    hover('gate')
    let box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'once' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(sendTurn).toHaveBeenCalledTimes(1))
    fireEvent.keyDown(box, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
    hover('gate')
    box = await screen.findByTestId('needs-me-reply')
    fireEvent.keyDown(box, { key: 'Enter' })
    // The send awaits the press-time revision before posting: let that settle.
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(sendTurn).toHaveBeenCalledTimes(1)
    await act(async () => { finish({ status: 'dispatched' }) })
  })

  it('a reply releases the open question card, as the composer send does', async () => {
    store.dispatch(setQuestionCard({ slot: 'ask', ask_id: 'a1', questions: [{ question: 'Which tone?', options: [{ label: 'Short' }] }] }))
    sendTurn.mockResolvedValue({ status: 'queued', body: { ok: true, queued: true } })
    mount()
    hover('ask')
    const box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'Short, please' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(resolveAskAfterSend).toHaveBeenCalledWith({ ok: true, queued: true }, 'a1', expect.any(Function), 'ask'))
  })

  it('does not bring back a sent reply when the card closed before the receipt', async () => {
    let finish: (v: unknown) => void = () => {}
    sendTurn.mockReturnValue(new Promise(r => { finish = r }))
    mount()
    hover('gate')
    const box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'sent once' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(sendTurn).toHaveBeenCalled())
    fireEvent.keyDown(box, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
    await act(async () => { finish({ status: 'dispatched' }) })
    hover('gate')
    expect(((await screen.findByTestId('needs-me-reply')) as HTMLTextAreaElement).value).toBe('')
  })

  it('names the verdict when another tab answered first', async () => {
    const { ApiError } = await vi.importActual<typeof import('../../api/client')>('../../api/client')
    api.decideApproval.mockRejectedValue(new ApiError(409, 'already resolved', JSON.stringify({ code: 'already_resolved', decision: { decision_id: 'd1', outcome: 'rejected' } })))
    mount()
    hover('gate')
    fireEvent.click(await screen.findByRole('button', { name: 'Approve Shell' }))
    await screen.findByText('Denied elsewhere')
  })

  it('a card reopened mid-send unlocks when that send settles', async () => {
    let finish: (v: unknown) => void = () => {}
    sendTurn.mockReturnValueOnce(new Promise(r => { finish = r }))
    mount()
    hover('gate')
    let box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'first' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(sendTurn).toHaveBeenCalledTimes(1))
    fireEvent.keyDown(box, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
    hover('gate')
    box = await screen.findByTestId('needs-me-reply')
    await act(async () => { finish({ status: 'dispatched' }) })
    await waitFor(() => expect((box as HTMLTextAreaElement).value).toBe(''))
    fireEvent.change(box, { target: { value: 'second' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(sendTurn).toHaveBeenCalledTimes(2))
  })

  it('a card reopened mid-send shows that send failing', async () => {
    let finish: (v: unknown) => void = () => {}
    sendTurn.mockReturnValueOnce(new Promise(r => { finish = r }))
    mount()
    hover('gate')
    let box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'will fail' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(sendTurn).toHaveBeenCalledTimes(1))
    fireEvent.keyDown(box, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
    hover('gate')
    box = await screen.findByTestId('needs-me-reply')
    await act(async () => { finish({ status: 'refused', reason: 'The session is closed.' }) })
    await screen.findByText('The session is closed.')
    expect((box as HTMLTextAreaElement).value).toBe('will fail')
  })

  it('does not open for a row that owes nothing', () => {
    mount()
    hover('idle')
    expect(screen.queryByTestId('needs-me-card')).toBeNull()
    expect(api.chatSlotDetail).not.toHaveBeenCalled()
  })

  it('does not open on a touch device', async () => {
    fine = false
    mount()
    hover('gate')
    await act(async () => { await Promise.resolve() })
    expect(api.chatSlotDetail).not.toHaveBeenCalled()
    expect(screen.queryByTestId('needs-me-card')).toBeNull()
  })

  it('shows no card for a session that is only blocked by a safety rule', async () => {
    mount()
    hover('blocked')
    await waitFor(() => expect(api.chatSlotDetail).toHaveBeenCalledWith('blocked', 80, undefined, expect.any(AbortSignal)))
    await act(async () => { await Promise.resolve() })
    expect(screen.queryByTestId('needs-me-card')).toBeNull()
  })

  it('Approve posts the strict slot route naming the row, and the row reads Approved in place', async () => {
    mount()
    hover('gate')
    fireEvent.click(await screen.findByRole('button', { name: 'Approve Shell' }))
    await screen.findByText('Approved')
    expect(api.decideApproval).toHaveBeenCalledTimes(1)
    const [target, action, responseId] = api.decideApproval.mock.calls[0]
    expect(target).toEqual({ origin: 'native', id: 'req-1', slot: 'gate', mid: 'mid-1' })
    expect(action).toBe('approve')
    expect(typeof responseId).toBe('string')
    expect(api.resolveApproval).not.toHaveBeenCalled()
    expect(api.approveChatSlot).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: 'Approve Shell' })).toBeNull()
  })

  it('names what a yes covers for the rest of the session', async () => {
    api.chatSlotDetail.mockResolvedValue({
      key: 'gate', running: true, total: 1, has_more: false, next_before: 0, messages: [permission({ session_allow: 'aws ec2' })],
    })
    mount()
    hover('gate')
    const allow = await screen.findByRole('button', { name: 'Allow for this session: all aws ec2 commands Shell' })
    // Not the filled button, and never without the line that it cannot be undone.
    expect(allow).not.toHaveClass('bg-ok')
    expect(screen.getByTestId('high-risk-line')).toBeInTheDocument()
    // No line beside it says the yes is for once.
    expect(screen.queryByTestId('needs-me-decision-hint')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Approve Shell' })).toBeNull()
    fireEvent.click(allow)
    await waitFor(() => expect(api.decideApproval).toHaveBeenCalledWith(expect.objectContaining({ scope: 'session' }), 'approve', expect.any(String)))
  })

  it('warns on a cloud command that cannot be undone outside Trust too', async () => {
    api.chatSlotDetail.mockResolvedValue({
      key: 'gate', running: true, total: 1, has_more: false, next_before: 0, messages: [permission({ soft_confirm: 'aws-s3-rb' })],
    })
    mount()
    hover('gate')
    expect(await screen.findByRole('button', { name: 'Allow once Shell' })).not.toHaveClass('bg-ok')
    expect(screen.getByTestId('high-risk-line')).toBeInTheDocument()
    // No line beside it names an Approve button.
    expect(screen.queryByTestId('needs-me-decision-hint')).toBeNull()
  })

  it.each([['1', 1], [undefined, 0]])('says beside the buttons whether the safety check flagged the call (%s)', async (safety_flagged, shown) => {
    api.chatSlotDetail.mockResolvedValue({
      key: 'gate', running: true, total: 1, has_more: false, next_before: 0, messages: [permission({ safety_flagged })],
    })
    mount()
    hover('gate')
    await screen.findByRole('button', { name: 'Approve Shell' })
    expect(screen.queryAllByTestId('safety-flag')).toHaveLength(shown)
  })

  it('a press refused as no longer pending shows the refusal as status, not the muted expired label (#18203)', async () => {
    const { ApiError } = await vi.importActual<typeof import('../../api/client')>('../../api/client')
    api.decideApproval.mockRejectedValue(new ApiError(404, 'not pending'))
    mount()
    hover('gate')
    fireEvent.click(await screen.findByRole('button', { name: 'Approve Shell' }))
    const notice = await screen.findByText(/no longer waiting on it/)
    expect(notice.closest('[role="status"]')).not.toBeNull()
    expect(notice.closest('[role="alert"]')).toBeNull()
    expect(screen.queryByText('Expired')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Approve Shell' })).toBeNull()
  })

  it('Deny refuses this one call on the strict route', async () => {
    mount()
    hover('gate')
    fireEvent.click(await screen.findByRole('button', { name: 'Deny Shell' }))
    await screen.findByText('Denied')
    expect(api.decideApproval.mock.calls[0][1]).toBe('reject_once')
    expect(api.decideApproval.mock.calls[0][0]).toMatchObject({ origin: 'native', mid: 'mid-1' })
  })

  it('shows a Crew Mode worker approval without decision buttons', async () => {
    mount()
    hover('worker')
    await screen.findByTestId('needs-me-command')
    expect(screen.queryByRole('button', { name: 'Approve Shell' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Deny Shell' })).toBeNull()
    expect(screen.getByText('Decide this on the conductor’s approval card.')).toBeTruthy()
  })

  it('keeps the card and the draft when a click inside it blurs to nothing', async () => {
    mount()
    hover('gate')
    const box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'half typed' } })
    fireEvent.focusOut(box, { relatedTarget: null })
    // Long enough that a closed card would be gone by now.
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(screen.getByTestId('needs-me-card')).toBeTruthy()
    expect((screen.getByTestId('needs-me-reply') as HTMLTextAreaElement).value).toBe('half typed')
  })

  it('a press outside closes the card even while a draft holds it, and reopening brings the draft back', async () => {
    mount()
    hover('gate')
    const box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'half typed' } })
    box.focus()
    fireEvent.pointerDown(screen.getByTestId('needs-me-card'))
    // Long enough that a closed card would be gone by now.
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(screen.getByTestId('needs-me-card')).toBeTruthy()
    fireEvent.pointerDown(document.body)
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
    hover('gate')
    expect((await screen.findByTestId('needs-me-reply') as HTMLTextAreaElement).value).toBe('half typed')
  })

  it('a press inside a viewer the card opened in a portal keeps the card and the viewer', async () => {
    vi.mocked(mermaid.render).mockResolvedValue({ svg: '<svg></svg>' } as never)
    store.dispatch(setQuestionCard({ slot: 'ask', ask_id: 'a1', questions: [{ question: '```mermaid\ngraph TD;A-->B\n```', options: [] }] }))
    mount()
    hover('ask')
    const card = await screen.findByTestId('needs-me-card')
    // Chain: MermaidBlock.draw() -> dynamic import('mermaid') -> render -> SVG install. The wait sits behind that
    // lazy boundary, so it carries an explicit ceiling instead of the 1000 ms default.
    const figure = await waitFor(() => { const f = card.querySelector('figure.cursor-zoom-in'); expect(f).toBeTruthy(); return f as HTMLElement }, { timeout: 5000 })
    fireEvent.click(figure)
    const viewer = await waitFor(() => { const v = document.querySelector('[role="dialog"][aria-modal="true"]'); expect(v).toBeTruthy(); return v as HTMLElement })
    // The viewer is portalled out of the card's DOM: only the React tree joins them.
    expect(card.contains(viewer)).toBe(false)
    fireEvent.pointerDown(viewer)
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(screen.getByTestId('needs-me-card')).toBeTruthy()
    expect(viewer.isConnected).toBe(true)
  })

  it('lists a question card in full with no action button', async () => {
    store.dispatch(setQuestionCard({ slot: 'ask', ask_id: 'a1', questions: [{ question: 'Which tone should the notes use for the release?', options: [{ label: 'Short list' }, { label: 'Paragraphs' }] }] }))
    mount()
    hover('ask')
    await screen.findByText('Which tone should the notes use for the release?')
    await waitFor(() => expect(api.sessionSummary).toHaveBeenCalledWith('ask', expect.any(AbortSignal)))
    // No approval is pending, so the transcript is never fetched.
    expect(api.chatSlotDetail).not.toHaveBeenCalled()
    const q = screen.getAllByTestId('needs-me-ask').find(el => el.dataset.kind === 'question')!
    expect(q.textContent).toContain('Short list')
    expect(q.querySelector('button')).toBeNull()
  })

  it('Enter in the quick reply sends to that slot through sendTurn', async () => {
    mount()
    hover('gate')
    const box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'push after the tests pass' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await screen.findByText('Sent.')
    expect(sendTurn).toHaveBeenCalledWith(expect.objectContaining({ message: 'push after the tests pass', slot: 'gate' }))
    expect(typeof sendTurn.mock.calls[0][0].race.idempotencyKey).toBe('string')
    // Spoken in that session's transcript, as a composer send is.
    expect(announceSentIn).toHaveBeenCalledWith('gate', 'push after the tests pass')
  })

  it('keeps text typed while the send was in flight', async () => {
    let finish: (v: unknown) => void = () => {}
    sendTurn.mockReturnValue(new Promise(r => { finish = r }))
    mount()
    hover('gate')
    const box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'first' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(sendTurn).toHaveBeenCalled())
    fireEvent.change(box, { target: { value: 'second thought' } })
    await act(async () => { finish({ status: 'dispatched' }) })
    await screen.findByText('Sent.')
    expect((box as HTMLTextAreaElement).value).toBe('second thought')
  })

  it('keeps the reply and says so when another person sent first', async () => {
    sendTurn.mockResolvedValue({ status: 'refused', body: { code: 'send_race', current_revision: 3, winner: { principal: null } } })
    mount()
    hover('gate')
    const box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'my take' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await screen.findByText('Your reply was not sent. Someone else replied first.')
    // The composer's notice would offer to send the composer's draft instead: none is published.
    expect(sendRaceNoticeFor('gate')).toBeNull()
    expect((box as HTMLTextAreaElement).value).toBe('my take')
  })

  it('Shift+Enter does not send', async () => {
    mount()
    hover('gate')
    const box = await screen.findByTestId('needs-me-reply')
    fireEvent.change(box, { target: { value: 'line one' } })
    fireEvent.keyDown(box, { key: 'Enter', shiftKey: true })
    expect(sendTurn).not.toHaveBeenCalled()
  })

  it('Esc closes the card and returns focus to the row', async () => {
    mount()
    const row = screen.getByTestId('row-gate')
    row.focus()
    fireEvent.keyDown(row, { key: 'ArrowRight' })
    const box = await screen.findByTestId('needs-me-reply')
    await waitFor(() => expect(box).toHaveFocus())
    fireEvent.keyDown(box, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
    expect(row).toHaveFocus()
  })

  it('one Escape in the reply closes only the card over the flyout; the next reaches the flyout', async () => {
    const log: string[] = []
    mount(log)
    const row = screen.getByTestId('row-gate')
    row.focus()
    fireEvent.keyDown(row, { key: 'ArrowRight' })
    const box = await screen.findByTestId('needs-me-reply')
    await waitFor(() => expect(box).toHaveFocus())
    fireEvent.keyDown(box, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
    expect(row).toHaveFocus()
    expect(log).toEqual([])
    fireEvent.keyDown(row, { key: 'Escape' })
    expect(log).toEqual(['flyout'])
  })

  it('one Escape outside the card closes only the card over the flyout', async () => {
    const log: string[] = []
    mount(log)
    hover('gate')
    await screen.findByTestId('needs-me-card')
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
    expect(log).toEqual([])
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(log).toEqual(['flyout'])
  })

  it('closes when the pointer leaves the sidebar', async () => {
    const { container } = mount()
    hover('gate')
    await screen.findByTestId('needs-me-card')
    fireEvent.pointerLeave(container.firstElementChild!)
    act(() => { vi.advanceTimersByTime(CLOSE_GRACE_MS + 10) })
    await waitFor(() => expect(screen.queryByTestId('needs-me-card')).toBeNull())
  })

  it('stays open when the pointer moves from the row onto the card, and closes after leaving both', async () => {
    const { container } = mount()
    hover('gate')
    const card = await screen.findByTestId('needs-me-card')
    // A browser's order for one move off the row onto the card: the row's out (which
    // React turns into the card's pointer-enter), then the sidebar's own leave. The
    // leave is dispatched raw: RTL's pointerLeave also fires a pointerout, which would
    // run the card's pointer-enter a second time, after the leave, as no browser does.
    fireEvent.pointerOut(screen.getByTestId('row-gate'), { relatedTarget: card })
    container.firstElementChild!.dispatchEvent(new PointerEvent('pointerleave', { relatedTarget: card }))
    await act(async () => { vi.advanceTimersByTime(CLOSE_GRACE_MS * 3) })
    expect(screen.getByTestId('needs-me-card')).toBe(card)
    fireEvent.pointerOut(card, { relatedTarget: document.body })
    await act(async () => { vi.advanceTimersByTime(CLOSE_GRACE_MS * 3) })
    expect(screen.queryByTestId('needs-me-card')).toBeNull()
  })

  it('keeps the card when the pointer crosses another needs-me row on its way onto it', async () => {
    const { container } = mount()
    hover('gate')
    const card = await screen.findByTestId('needs-me-card')
    // Crossing the 'ask' row arms a swap to its card; landing on this card cancels it.
    fireEvent.pointerOver(screen.getByTestId('row-ask'))
    fireEvent.pointerOut(screen.getByTestId('row-ask'), { relatedTarget: card })
    container.firstElementChild!.dispatchEvent(new PointerEvent('pointerleave', { relatedTarget: card }))
    await act(async () => { vi.advanceTimersByTime(OPEN_DELAY_MS + CLOSE_GRACE_MS) })
    expect(screen.getByTestId('needs-me-card')).toBe(card)
    expect(api.chatSlotDetail).not.toHaveBeenCalledWith('ask', 80, undefined, expect.any(AbortSignal))
  })

  describe('closing leaves nothing on screen', () => {
    it('removes the card in the same update as a press outside it', async () => {
      mount()
      hover('gate')
      await screen.findByTestId('needs-me-card')
      fireEvent.pointerDown(document.body)
      expect(screen.queryByTestId('needs-me-card')).toBeNull()
    })

    it('removes the card in the same update as the pointer leaving it', async () => {
      const { container } = mount()
      hover('gate')
      await screen.findByTestId('needs-me-card')
      container.firstElementChild!.dispatchEvent(new PointerEvent('pointerleave', { relatedTarget: document.body }))
      act(() => { vi.advanceTimersByTime(CLOSE_GRACE_MS + 10) })
      expect(screen.queryByTestId('needs-me-card')).toBeNull()
    })

    it('swaps to the next row with one card on screen at every step', async () => {
      mount()
      hover('gate')
      await screen.findByTestId('needs-me-card')
      fireEvent.pointerOver(screen.getByTestId('row-choice'))
      act(() => { vi.advanceTimersByTime(100) })
      await waitFor(() => expect(screen.getByTestId('needs-me-card').getAttribute('aria-label')).toContain('Pick a plan'))
      expect(screen.getAllByTestId('needs-me-card')).toHaveLength(1)
    })

    it('Close button removes the card and returns focus to the row', async () => {
      mount()
      hover('gate')
      await screen.findByTestId('needs-me-card')
      fireEvent.click(screen.getByRole('button', { name: 'Close' }))
      expect(screen.queryByTestId('needs-me-card')).toBeNull()
      expect(document.activeElement).toBe(screen.getByTestId('row-gate'))
    })

    it('Close button closes even while a draft holds the card', async () => {
      mount()
      hover('gate')
      fireEvent.change(await screen.findByTestId('needs-me-reply'), { target: { value: 'half typed' } })
      fireEvent.click(screen.getByRole('button', { name: 'Close' }))
      expect(screen.queryByTestId('needs-me-card')).toBeNull()
      hover('gate')
      expect((await screen.findByTestId('needs-me-reply') as HTMLTextAreaElement).value).toBe('half typed')
    })
  })

  it('renders the ask body as markdown, the way the chat does', async () => {
    api.chatSlotDetail.mockResolvedValue({
      key: 'choice', running: false, total: 1, has_more: false, next_before: 0,
      messages: [{ role: 'assistant', cls: '', content: 'Choose a target:\nprod first\n\nPick **one**:\n\n| Plan | Cost |\n| --- | --- |\n| Upgrade both | 2h |\n\nSee [the notes](https://example.com/notes).\n\nNot [OPTIONS: Now | Later] [STEERING steer-398b: I asked first.]\n\n[OPTIONS: Upgrade both | Pin until next week]' } as ChatMessage],
    })
    mount()
    hover('choice')
    const body = await screen.findByTestId('needs-me-ask-body')
    await waitFor(() => expect(body.querySelector('table')).not.toBeNull())
    expect(body.querySelector('td')?.textContent).toBe('Upgrade both')
    expect(body.querySelector('strong')?.textContent).toBe('one')
    expect(body.querySelector('a')?.getAttribute('href')).toBe('https://example.com/notes')
    expect(body.textContent?.replace('[OPTIONS: Now | Later]', '')).not.toContain('|')
    expect(body.textContent).not.toContain('**')
    // The bubble keeps a marker that a note follows on its line as text, so the card does too.
    expect(body.textContent).toContain('Not [OPTIONS: Now | Later]')
    expect(body.textContent).not.toContain('Pin until')
    expect(body.textContent).not.toContain('STEERING')
    // A single line break stays a break, as in the plain text this replaced.
    expect(body.querySelector('p')?.innerHTML).toMatch(/Choose a target:<br\s*\/?>/)
  })

  it('covers a credential that a steering note stood inside', async () => {
    api.chatSlotDetail.mockResolvedValue({
      key: 'choice', running: false, total: 1, has_more: false, next_before: 0,
      messages: [{ role: 'assistant', cls: '', content: 'Use AKIAIOSF[STEERING steer-1a: ok]ODNN7EXAMPLE?\n\n[OPTIONS: Upgrade both | Pin until next week]' } as ChatMessage],
    })
    mount()
    hover('choice')
    await waitFor(() => expect(screen.getByTestId('needs-me-ask-body').textContent?.trim()).toBe('Use [REDACTED]?'))
  })
})

describe('needsMeCard model', () => {
  it('drops a safety-rule refusal and a resolved row, keeps a row this card settled', () => {
    const asks = collectAsks([
      permission({ deny_override_rule: 'rm-rf' }),
      permission({ approval_id: 'old', mid: 'm-old', resolved: 'approved' }),
      permission({ approval_id: 'mine', mid: 'm-mine', resolved: 'approved' }),
    ], undefined, { settled: new Set(['mine\u0000m-mine']) })
    expect(asks).toHaveLength(1)
    expect(asks[0]).toMatchObject({ kind: 'approval', requestId: 'mine' })
  })

  it('shows the command of a card whose exact command cannot be granted', () => {
    const [ask] = collectAsks([permission({ full_command: undefined, shown_command: './build.sh', tool_input: '{"command":"./build.sh"}' })], undefined)
    expect(ask).toMatchObject({ kind: 'approval', command: './build.sh' })
  })

  it('never parses the display title for the tool name', () => {
    const [ask] = collectAsks([{ role: 'permission', content: '🔧 [cron] Looks like a tool', cls: '', meta: { approval_id: 'r', mid: 'm', full_command: 'ls' } } as ChatMessage], undefined)
    expect(ask).toMatchObject({ kind: 'approval', tool: '' })
  })

  it('recaps from the newest live intent, else the last reply', () => {
    const intent = (title: string, turn: number, state = 'in-progress') => ({ title, progress: ['Tests pass'], state, last_touched_turn: turn })
    const summary = { enabled: true, intents: [intent('Old', 1), intent('New goal', 5), intent('Dropped', 9, 'dropped')] }
    expect(pickRecap(summary as never, 'last')).toEqual({ text: 'New goal. Tests pass', fromSummary: true })
    expect(pickRecap(undefined, 'last line')).toEqual({ text: 'last line', fromSummary: false })
    expect(pickRecap(undefined, '')).toBeNull()
  })
})
