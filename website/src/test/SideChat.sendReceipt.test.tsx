/**
 * Receipt-policy tests for SideChat's send path under the chat-core transport.
 *
 * The side panel's `/side/open` + `/side/turn` calls have the OPPOSITE receipt
 * semantics from `POST /api/chat?ws=1` (they resolve JSON on 2xx and reject
 * with an `ApiError` on non-2xx). `sideTurnWire` re-expresses them in the fetch
 * seam's shape so `sendTurn` classifies them by the shared rule; these tests
 * pin how SideChat REACTS to each status:
 *
 * - refused (an `ApiError`)      -> optimistic bubble rolled back, text handed
 *                                  back merged, the server's own reason shown.
 * - transport-error              -> same recovery, connection-framed copy.
 * - response-late, no bubble     -> text handed back under an "unconfirmed"
 *   (steer / queue)                 notice (the composer already cleared and no
 *                                  bubble holds a copy).
 * - response-late, with bubble   -> nothing: the bubble is the visible copy;
 *                                  restoring would invite a duplicate.
 * - unknown (unreadable 2xx)     -> the response-late recovery: bubble rolled
 *                                  back, text handed back under the notice
 *                                  (the outage that cut the body can also
 *                                  swallow the SSE frame that clears pending).
 * - dispatched / queued          -> unchanged acceptance handling (covered by
 *                                  SideChat.steerQueue.test.tsx, which passes
 *                                  unmodified -- the compatibility evidence).
 * - a send that throws           -> the refusal recovery. `sendTurn` never
 *                                  rejects, so only a bug reaches it.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor, act, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import reducer from '../store/chatSlice'
import { clearSideChatDrafts, readSideChatDraft } from '../chat-core/composer/sideChatDrafts'
import { renderWithProviders, createTestStore } from './helpers'
import dashboardReducer from '../store/dashboardSlice'
import { ApiError, AcceptedBodyUnreadable } from '../api/apiError'
import { SEND_ABORT_MS } from '../chat-core/transport/sendTurn'
import { SESSION_LOADING_WAIT_MS } from '../api/sessionLoading'

vi.mock('../api/client', () => ({
  api: {
    sideState: vi.fn().mockResolvedValue({ open: false }),
    sideOpen: vi.fn().mockResolvedValue({ ok: true, open: true, messages: 0, last_run_id: '', created_at: '2026-01-01T00:00:00.000Z' }),
    sideTurn: vi.fn().mockResolvedValue({ ok: true, run_id: 'r1', messages: 1 }),
    sideClose: vi.fn().mockResolvedValue({ ok: true, was_open: true }),
    sideStop: vi.fn().mockResolvedValue({ ok: true }),
    sideQueueCancel: vi.fn().mockResolvedValue({ ok: true, content: '', depth: 0 }),
    sideQueueEdit: vi.fn().mockResolvedValue({ ok: true, depth: 1 }),
    // The footer's read-only-tools note (#9609) reads the gateway's side-tools
    // answer; a missing mock renders the side-chat-tools-unknown ErrorNotice
    // (role=alert) that would collide with the send-receipt alerts these tests
    // assert on.
    sideTools: vi.fn().mockResolvedValue({ read_only_tools: true, claude_adapter_outdated: false, config_unavailable: false }),
  },
  SEARCH_MIN_CHARS: 2,
}))

// The real send, so every case above runs it. One case below makes it throw,
// which `sendTurn` itself never does, to reach the mutation's error path.
vi.mock('../chat-core/transport/sendTurn', async importOriginal => {
  const actual = await importOriginal<typeof import('../chat-core/transport/sendTurn')>()
  return { ...actual, sendTurn: vi.fn(actual.sendTurn) }
})

import SideChat from '../pages/chat/SideChat'
import { api } from '../api/client'
import { sendTurn } from '../chat-core/transport/sendTurn'

const dashInitial = { ...dashboardReducer(undefined, { type: '@@INIT' }), connected: true }
const SLOT = 'test-slot-1'
const initial = reducer(undefined, { type: '@@INIT' })

function sideState(streaming: boolean) {
  return createTestStore({
    dashboard: dashInitial,
    chat: {
      ...initial,
      activeSlot: SLOT,
      slotSide: {
        [SLOT]: {
          messages: [
            { role: 'user' as const, content: 'q1', ts: '2026-05-20T00:00:00Z', run_id: 'r1' },
            { role: 'assistant' as const, content: streaming ? 'partial' : 'done', ts: '2026-05-20T00:00:01Z', run_id: 'r1' },
          ],
          lastRunId: 'r1',
          pending: false,
          streaming,
          openedAtTurnCount: 0,
          createdAt: '2026-05-20T00:00:00Z',
        },
      },
    },
  })
}

const box = () => screen.getByLabelText('Ask a side question') as HTMLTextAreaElement
const sideMessages = (store: ReturnType<typeof createTestStore>) => store.getState().chat.slotSide[SLOT]?.messages ?? []

beforeEach(() => {
  localStorage.clear()
  // The Side Chat draft store is module-level: a draft one case restored
  // would otherwise be in the next case's composer.
  clearSideChatDrafts()
  vi.clearAllMocks()
  // Back to the real send, dropping a throw a case queued and never used.
  vi.mocked(sendTurn).mockReset()
  vi.mocked(api.sideStop).mockReset().mockResolvedValue({ ok: true })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('SideChat send receipt policy', () => {
  it("a refused send (ApiError) rolls the bubble back, hands the text back, and shows the server's reason", async () => {
    const user = userEvent.setup()
    vi.mocked(api.sideTurn).mockRejectedValueOnce(new ApiError(429, 'side queue is full (max 20)', ''))
    const store = sideState(false)
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await user.type(box(), 'too many')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(box()).toHaveValue('too many'))
    // Framed as a send failure, rendered through the shared ErrorNotice (role=alert),
    // not a bare red div: a raw reason reads as the agent erroring mid-work.
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't send this message: side queue is full (max 20). Your text is back in the composer.")
    // The optimistic bubble (idle side) is gone again.
    expect(sideMessages(store).filter(m => m.content === 'too many')).toHaveLength(0)
  })

  it('a transport failure on /side/open (the request never left) hands the text back with connection-framed copy', async () => {
    const user = userEvent.setup()
    vi.mocked(api.sideOpen).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    renderWithProviders(<SideChat slot={SLOT} />, { store: sideState(false) })
    await user.type(box(), 'offline')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(box()).toHaveValue('offline'))
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't send — check your connection and try again.")
    expect(api.sideTurn).not.toHaveBeenCalled()
  })

  it('a raw rejection AFTER /side/turn was dispatched is UNCONFIRMED, not a retry-safe failure', async () => {
    // A connection reset before headers: `fetch` rejects with the same
    // `TypeError` a never-left request throws, but `/side/open` just succeeded
    // on the same link and the server may already be running the turn. A
    // steer holds no bubble, so the text is handed back -- under the standing
    // unconfirmed notice, never with the connection copy that invites a resend.
    const user = userEvent.setup()
    vi.mocked(api.sideTurn).mockRejectedValueOnce(new TypeError('Failed to fetch'))
    renderWithProviders(<SideChat slot={SLOT} />, { store: sideState(true) })
    await user.type(box(), 'reset mid-flight')
    await user.click(screen.getByTestId('busy-send-button'))
    await waitFor(() => expect(box()).toHaveValue('reset mid-flight'))
    expect(api.sideTurn).toHaveBeenCalledWith(SLOT, 'reset mid-flight', { steer: true })
    expect(screen.getByText(/^Delivery not confirmed/)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByText(/Couldn't send/)).toBeNull()
  })

  it('a refusal from /side/open is a refusal too (the two-call sequence is one send)', async () => {
    const user = userEvent.setup()
    vi.mocked(api.sideOpen).mockRejectedValueOnce(new ApiError(404, 'not found', ''))
    renderWithProviders(<SideChat slot={SLOT} />, { store: sideState(false) })
    await user.type(box(), 'hello')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(box()).toHaveValue('hello'))
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't send this message: not found. Your text is back in the composer.")
    expect(api.sideTurn).not.toHaveBeenCalled()
  })

  it('a late response on a STEER (no bubble) hands the text back under an unconfirmed notice', async () => {
    vi.useFakeTimers()
    vi.mocked(api.sideTurn).mockImplementationOnce(() => new Promise(() => {}) as ReturnType<typeof api.sideTurn>)
    renderWithProviders(<SideChat slot={SLOT} />, { store: sideState(true) })
    await act(async () => { fireEvent.change(box(), { target: { value: 'steer me' } }) })
    await act(async () => { fireEvent.click(screen.getByTestId('busy-send-button')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(api.sideTurn).toHaveBeenCalledWith(SLOT, 'steer me', { steer: true })
    expect(box()).toHaveValue('')
    await act(async () => { await vi.advanceTimersByTimeAsync(SEND_ABORT_MS + 50) })
    expect(box()).toHaveValue('steer me')
    expect(screen.getByText(/^Delivery not confirmed/)).toBeInTheDocument()
    expect(screen.queryByText(/Couldn't send/)).toBeNull()
    // A STANDING notice: it describes restored text, so it must outlive the
    // transient-notice TTL and hold until the next submit.
    await act(async () => { await vi.advanceTimersByTimeAsync(20_000) })
    expect(screen.getByText(/^Delivery not confirmed/)).toBeInTheDocument()
  })

  /** A settled answer with chips while a steer is still pending. */
  const chipState = () => createTestStore({
      dashboard: dashInitial,
      chat: {
        ...initial,
        activeSlot: SLOT,
        slotSide: {
          [SLOT]: {
            messages: [
              { role: 'user' as const, content: 'q1', ts: '2026-05-20T00:00:00Z', run_id: 'r1' },
              { role: 'assistant' as const, content: 'Next? [OPTIONS: Run tests | Skip]', ts: '2026-05-20T00:00:01Z', run_id: 'r1' },
            ],
            // pending (a steer awaiting consumption) but not streaming: the
            // answer has settled so the chips render, and the side is busy so
            // a chip send is NOT optimistic -- the one shape that reaches the
            // override branch of the response-late policy.
            lastRunId: 'r1', pending: true, streaming: false, openedAtTurnCount: 0, createdAt: '2026-05-20T00:00:00Z',
          },
        },
      },
    })

  it('a late response on a CHIP send says to tap the suggestion again and leaves the draft alone', async () => {
    vi.useFakeTimers()
    vi.mocked(api.sideTurn).mockImplementationOnce(() => new Promise(() => {}) as ReturnType<typeof api.sideTurn>)
    renderWithProviders(<SideChat slot={SLOT} />, { store: chipState() })
    await act(async () => { fireEvent.change(box(), { target: { value: 'my own draft' } }) })
    await act(async () => { fireEvent.click(screen.getByLabelText('Send now: Run tests')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(api.sideTurn).toHaveBeenCalledWith(SLOT, 'Run tests', undefined)
    await act(async () => { await vi.advanceTimersByTimeAsync(SEND_ABORT_MS + 50) })
    expect(box()).toHaveValue('my own draft')
    expect(screen.getByText(/tap the suggestion again/)).toBeInTheDocument()
    expect(screen.queryByText(/back in the composer/)).toBeNull()
  })

  it('a late CHIP send with an EMPTY composer keeps its notice (the empty-draft retirement is for restored text only)', async () => {
    // The common chip case: nothing typed. The notice restored nothing, so an
    // empty composer says nothing about whether the user has seen it.
    vi.useFakeTimers()
    vi.mocked(api.sideTurn).mockImplementationOnce(() => new Promise(() => {}) as ReturnType<typeof api.sideTurn>)
    renderWithProviders(<SideChat slot={SLOT} />, { store: chipState() })
    await act(async () => { fireEvent.click(screen.getByLabelText('Send now: Run tests')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(SEND_ABORT_MS + 100) })
    expect(box()).toHaveValue('')
    expect(screen.getByText(/tap the suggestion again/)).toBeInTheDocument()
  })

  it('Stop ends a question that is asked again while the chat loads: it never goes out, and its text comes back with no notice', async () => {
    vi.useFakeTimers()
    const loading = () => new ApiError(409, 'Session is still loading', JSON.stringify({ error: 'Session is still loading', code: 'session_loading' }))
    vi.mocked(api.sideOpen).mockRejectedValueOnce(loading())
    vi.mocked(api.sideStop).mockRejectedValueOnce(loading())
    const store = sideState(false)
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await act(async () => { fireEvent.change(box(), { target: { value: 'what is this?' } }) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send' })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect([vi.mocked(api.sideOpen).mock.calls.length, box().value]).toEqual([1, ''])

    await act(async () => { fireEvent.click(screen.getByTestId('stop-button-armed')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS) })
    expect([vi.mocked(api.sideOpen).mock.calls.length, vi.mocked(api.sideTurn).mock.calls.length]).toEqual([1, 0])
    expect(box()).toHaveValue('what is this?')
    expect(sideMessages(store).filter(m => m.content === 'what is this?')).toEqual([])
    expect([screen.queryByRole('alert'), screen.queryByText(/^Delivery not confirmed/)]).toEqual([null, null])
  })

  it('Stop while the gateway holds /side/open for a chat that loads: the question never goes out, and its text comes back with no notice', async () => {
    vi.useFakeTimers()
    let opened!: (v: unknown) => void
    vi.mocked(api.sideOpen).mockImplementationOnce(() => new Promise(resolve => { opened = resolve }) as ReturnType<typeof api.sideOpen>)
    renderWithProviders(<SideChat slot={SLOT} />, { store: sideState(false) })
    await act(async () => { fireEvent.change(box(), { target: { value: 'what is this?' } }) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send' })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(api.sideOpen).toHaveBeenCalledTimes(1)

    await act(async () => { fireEvent.click(screen.getByTestId('stop-button-armed')) })
    await act(async () => { opened({ ok: true, open: true }); await vi.advanceTimersByTimeAsync(SESSION_LOADING_WAIT_MS) })
    expect(api.sideTurn).not.toHaveBeenCalled()
    expect(box()).toHaveValue('what is this?')
    expect([screen.queryByRole('alert'), screen.queryByText(/^Delivery not confirmed/)]).toEqual([null, null])
  })

  it('a deadline that fires during /side/open is a FAILURE (nothing accepted): restore + error, never dispatch the turn', async () => {
    // Not `response-late`: the turn request was never sent, so nothing is
    // indeterminate. Classifying it as unconfirmed would strand an idle send's
    // optimistic bubble for a turn that will never run.
    vi.useFakeTimers()
    vi.mocked(api.sideOpen).mockImplementationOnce(() => new Promise(() => {}) as ReturnType<typeof api.sideOpen>)
    const store = sideState(false)
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await act(async () => { fireEvent.change(box(), { target: { value: 'stalled open' } }) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send' })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(sideMessages(store).some(m => m.content === 'stalled open')).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(SEND_ABORT_MS + 50) })
    expect(box()).toHaveValue('stalled open')
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't send")
    expect(screen.queryByText(/Delivery not confirmed/)).toBeNull()
    expect(sideMessages(store).some(m => m.content === 'stalled open')).toBe(false)
    expect(api.sideTurn).not.toHaveBeenCalled()
  })

  it('the standing unconfirmed notice retires when the user empties the restored draft', async () => {
    vi.useFakeTimers()
    vi.mocked(api.sideTurn).mockImplementationOnce(() => new Promise(() => {}) as ReturnType<typeof api.sideTurn>)
    renderWithProviders(<SideChat slot={SLOT} />, { store: sideState(true) })
    await act(async () => { fireEvent.change(box(), { target: { value: 'steer me' } }) })
    await act(async () => { fireEvent.click(screen.getByTestId('busy-send-button')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(SEND_ABORT_MS + 100) })
    expect(screen.getByText(/^Delivery not confirmed/)).toBeInTheDocument()
    await act(async () => { fireEvent.change(box(), { target: { value: '' } }) })
    expect(screen.queryByText(/Delivery not confirmed/)).toBeNull()
  })

  it('an accepted /side/turn whose body is unreadable is UNKNOWN: not an error, but the bubble rolls back and the text comes back under the unconfirmed notice', async () => {
    const user = userEvent.setup()
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    // A stream cut mid-body is a `TypeError` -- the same class `fetch` throws
    // for a request that never left. The client method tags it by phase.
    vi.mocked(api.sideTurn).mockRejectedValueOnce(new AcceptedBodyUnreadable(new TypeError('network error')))
    const store = sideState(false)
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await user.type(box(), 'accepted but mangled')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(api.sideTurn).toHaveBeenCalled())
    // Never a failure: the server probably has the question, so no red alert
    // and no "try again".
    await waitFor(() => expect(screen.getByText(/^Delivery not confirmed/)).toBeInTheDocument())
    expect(screen.queryByRole('alert')).toBeNull()
    // But the panel must not be left pending on a turn whose lifecycle frames
    // the same outage may have swallowed: the bubble rolls back, the text is
    // handed back, and `pending` is clear (the GPT finding this pins).
    expect(box()).toHaveValue('accepted but mangled')
    expect(sideMessages(store).some(m => m.content === 'accepted but mangled')).toBe(false)
    expect(store.getState().chat.slotSide[SLOT]?.pending ?? false).toBe(false)
  })

  it('a receipt that lands after the user switched slots is parked for the ORIGINATING slot, not merged into the other slot\'s draft', async () => {
    // The panel is one instance re-propped across slots. Slot A's refused
    // question must not land in the draft being written for slot B -- and must
    // not be lost either: it is handed back when the user returns to A.
    vi.useFakeTimers()
    const OTHER = 'other-slot'
    let rejectTurn: (e: unknown) => void = () => {}
    vi.mocked(api.sideTurn).mockImplementationOnce(() => new Promise((_, rej) => { rejectTurn = rej }) as ReturnType<typeof api.sideTurn>)
    const store = createTestStore({
      dashboard: dashInitial,
      chat: {
        ...initial,
        activeSlot: SLOT,
        slotSide: {
          [SLOT]: { messages: [], lastRunId: null, pending: false, streaming: false, openedAtTurnCount: 0, createdAt: '2026-05-20T00:00:00Z' },
          [OTHER]: { messages: [], lastRunId: null, pending: false, streaming: false, openedAtTurnCount: 0, createdAt: '2026-05-20T00:00:00Z' },
        },
      },
    })
    const { rerender } = renderWithProviders(<SideChat slot={SLOT} />, { store })
    await act(async () => { fireEvent.change(box(), { target: { value: 'question for A' } }) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send' })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(20) })
    expect(api.sideTurn).toHaveBeenCalledWith(SLOT, 'question for A', undefined)
    // Switch to B and start a draft there; then A's send is refused.
    rerender(<SideChat slot={OTHER} />)
    expect(screen.queryByRole('status')).toBeNull()
    await act(async () => { fireEvent.change(box(), { target: { value: 'draft for B' } }) })
    await act(async () => { rejectTurn(new ApiError(409, 'side turn already in flight')); await vi.advanceTimersByTimeAsync(20) })
    expect(box()).toHaveValue('draft for B')
    expect(screen.queryByRole('alert')).toBeNull()
    // Back to A: the question and its error are handed back there.
    rerender(<SideChat slot={SLOT} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(20) })
    expect(box().value).toContain('question for A')
    expect(screen.getByRole('alert')).toHaveTextContent('side turn already in flight')
  })

  it('a slot\'s send status does not follow the user to another slot, and is back on return', async () => {
    vi.useFakeTimers()
    const OTHER = 'other-slot'
    vi.mocked(api.sideTurn).mockImplementationOnce(() => new Promise(() => {}) as ReturnType<typeof api.sideTurn>)
    const store = createTestStore({
      dashboard: dashInitial,
      chat: {
        ...initial,
        activeSlot: SLOT,
        slotSide: {
          [SLOT]: { messages: [], lastRunId: 'r1', pending: true, streaming: true, openedAtTurnCount: 0, createdAt: '2026-05-20T00:00:00Z' },
          [OTHER]: { messages: [], lastRunId: null, pending: false, streaming: false, openedAtTurnCount: 0, createdAt: '2026-05-20T00:00:00Z' },
        },
      },
    })
    const { rerender } = renderWithProviders(<SideChat slot={SLOT} />, { store })
    await act(async () => { fireEvent.change(box(), { target: { value: 'steer A' } }) })
    await act(async () => { fireEvent.click(screen.getByTestId('busy-send-button')) })
    await act(async () => { await vi.advanceTimersByTimeAsync(SEND_ABORT_MS + 100) })
    expect(screen.getByText(/^Delivery not confirmed/)).toBeInTheDocument()
    rerender(<SideChat slot={OTHER} />)
    expect(screen.queryByText(/Delivery not confirmed/)).toBeNull()
    rerender(<SideChat slot={SLOT} />)
    expect(screen.getByText(/^Delivery not confirmed/)).toBeInTheDocument()
  })

  it('a refusal that lands after the panel was UNMOUNTED still hands the text back when the slot is next shown', async () => {
    // The text rides the per-slot draft store (`restoreDraftTo` ->
    // `sideChatDrafts`), not a component ref, so closing the side panel
    // between the send and its receipt loses nothing.
    vi.useFakeTimers()
    let rejectTurn: (e: unknown) => void = () => {}
    vi.mocked(api.sideTurn).mockImplementationOnce(() => new Promise((_, rej) => { rejectTurn = rej }) as ReturnType<typeof api.sideTurn>)
    const store = sideState(false)
    const { unmount } = renderWithProviders(<SideChat slot={SLOT} />, { store })
    await act(async () => { fireEvent.change(box(), { target: { value: 'orphaned question' } }) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send' })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(20) })
    unmount()
    await act(async () => { rejectTurn(new ApiError(409, 'side turn already in flight')); await vi.advanceTimersByTimeAsync(20) })
    // The draft store holds the text for SLOT -- and the status that explains
    // it lives in the slice, so the next panel showing SLOT renders the text in
    // its composer WITH the failure line rather than an unexplained question.
    expect(readSideChatDraft(SLOT)).toBe('orphaned question')
    expect(store.getState().chat.slotSide[SLOT]?.sendStatus?.error).toContain('side turn already in flight')
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await act(async () => { await vi.advanceTimersByTimeAsync(20) })
    expect(box().value).toContain('orphaned question')
    expect(screen.getByRole('alert')).toHaveTextContent('side turn already in flight')
    expect(store.getState().chat.slotSide[SLOT]?.messages.some(m => m.content === 'orphaned question')).toBe(false)
  })

  it('text a refusal handed back to the MOUNTED composer survives an unmount (tab switch) and is back on remount', async () => {
    // The composer draft is CONTROLLED by the per-slot draft store, and the
    // refusal wrote the text there (`restoreDraftTo`), so an activity-tab
    // switch that unmounts the panel before the user resends loses nothing:
    // the next mount for this slot renders the same draft, and the standing
    // failure line never asserts "your text is back" over an empty box.
    const user = userEvent.setup()
    vi.mocked(api.sideTurn).mockRejectedValueOnce(new ApiError(429, 'side queue is full (max 20)', ''))
    const store = sideState(false)
    const { unmount } = renderWithProviders(<SideChat slot={SLOT} />, { store })
    await user.type(box(), 'keep me')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(box()).toHaveValue('keep me'))
    expect(readSideChatDraft(SLOT)).toBe('keep me')
    unmount()
    expect(readSideChatDraft(SLOT)).toBe('keep me')
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await waitFor(() => expect(box().value).toContain('keep me'))
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't send this message: side queue is full (max 20). Your text is back in the composer.")
  })

  it('a draft typed into a FRESH side panel (no side state yet) survives an unmount and is back on remount', async () => {
    // Open the side tab, type, switch tabs before sending. No frame or send has
    // created `slotSide[slot]`; the draft lives in the per-slot draft store
    // regardless, so the text is back on the next mount for this slot.
    const user = userEvent.setup()
    const store = createTestStore({ dashboard: dashInitial, chat: { ...initial, activeSlot: SLOT } })
    expect(store.getState().chat.slotSide[SLOT]).toBeUndefined()
    const { unmount } = renderWithProviders(<SideChat slot={SLOT} />, { store })
    await user.type(box(), 'not sent yet')
    unmount()
    expect(readSideChatDraft(SLOT)).toBe('not sent yet')
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await waitFor(() => expect(box().value).toContain('not sent yet'))
  })

  it('records the accepted run on an optimistic idle question', async () => {
    const user = userEvent.setup()
    vi.mocked(api.sideTurn).mockResolvedValueOnce({ ok: true, run_id: 'r3', messages: 3 })
    const store = sideState(false)
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await user.type(box(), 'accepted question')
    await user.click(screen.getByRole('button', { name: 'Send' }))

    await waitFor(() => expect(
      sideMessages(store).find(m => m.optimistic && m.content === 'accepted question')?.acceptedRunId,
    ).toBe('r3'))
  })

  it('a late response on an IDLE send rolls the bubble back and hands the text back under the unconfirmed notice (the panel is never left pending for a turn the server may not have)', async () => {
    vi.useFakeTimers()
    vi.mocked(api.sideTurn).mockImplementationOnce(() => new Promise(() => {}) as ReturnType<typeof api.sideTurn>)
    const store = sideState(false)
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await act(async () => { fireEvent.change(box(), { target: { value: 'slow one' } }) })
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send' })) })
    await act(async () => { await vi.advanceTimersByTimeAsync(50) })
    expect(api.sideTurn).toHaveBeenCalled()
    expect(sideMessages(store).some(m => m.content === 'slow one')).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(SEND_ABORT_MS + 50) })
    // The bubble is gone, the text is back, the standing notice explains, and
    // the panel is not stuck busy: no poll exists here that could ever clear a
    // `pending` the server never confirmed (the GPT finding this pins).
    expect(sideMessages(store).some(m => m.content === 'slow one')).toBe(false)
    expect(box()).toHaveValue('slow one')
    expect(screen.getByText(/^Delivery not confirmed/)).toBeInTheDocument()
    expect(store.getState().chat.slotSide[SLOT]?.pending ?? false).toBe(false)
  })

  it('a send that throws recovers like a refusal: the bubble rolls back, the text comes back, and a row says it was not sent', async () => {
    const user = userEvent.setup()
    vi.mocked(sendTurn).mockRejectedValueOnce(new Error('a bug in the wire'))
    const store = sideState(false)
    renderWithProviders(<SideChat slot={SLOT} />, { store })
    await user.type(box(), 'thrown away?')
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(box()).toHaveValue('thrown away?'))
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't send — check your connection and try again.")
    expect(sideMessages(store).filter(m => m.content === 'thrown away?')).toHaveLength(0)
  })

  it('a CHIP send that throws leaves the draft alone, since it never took the composer text, and still says it was not sent', async () => {
    vi.mocked(sendTurn).mockRejectedValueOnce(new Error('a bug in the wire'))
    renderWithProviders(<SideChat slot={SLOT} />, { store: chipState() })
    await act(async () => { fireEvent.change(box(), { target: { value: 'my own draft' } }) })
    await act(async () => { fireEvent.click(screen.getByLabelText('Send now: Run tests')) })
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent("Couldn't send — check your connection and try again."))
    expect(box()).toHaveValue('my own draft')
  })
})
