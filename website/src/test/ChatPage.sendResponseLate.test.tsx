/**
 * A plain send whose POST hits the transport deadline before a receipt arrives
 * (`response-late`) must SAY so. Delivery is indeterminate at that point: the
 * request may have reached the gateway late or never left the browser, so the
 * composer keeps the optimistic bubble rather than handing the text back (a
 * duplicate is worse than a visible pending row) -- but a bubble that looks
 * delivered, with no notice under it, is read as a finished turn.
 *
 * Asserted on store state, as the steer-receipt tests are: the notice row and
 * the bubble's `meta.optimistic` / `meta.deliveryUnconfirmed` flags are the
 * inputs the transcript and the composer derive their rendering from, so
 * reading them stays on the production dispatch path. The footer's running
 * indicator is the one rendered surface read directly: whether it shows is the
 * question, not what it says.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, act, waitFor, fireEvent, cleanup } from '@testing-library/react'
import type { RootState } from '../store'
import { store as appStore } from '../store'
import type { ChatMessage } from '../types'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { confirmOptimisticSend, endLocalTurn, refreshSlot, selectTurnInterrupted, sseChatMessage, startLocalTurn } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { i18nT } from '../i18n/t'
import { addStashEntry, loadPromptStash, makeStashEntry, withPromptStashLock } from '../utils/promptStash'
import { DRAFTS_KEY, __resetForTests as resetChatDrafts } from '../utils/chatDrafts'
import { __resetDeliveryWarningsForTests } from '../utils/deliveryWarning'
import { SEND_RECOVERY_KEY, loadSendRecoveries, parkSendRecovery } from '../utils/sendRecoveryStore'
import { UNRECORDED_SEND_READS_MS } from '../components/useDeliveryWarningStrip'

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))

const sendChat = vi.fn()
// The slot's running state for the case under test. Idle by default, so Enter
// on the composer is a plain send, not a steer; the busy case flips it and the
// mount-time refetch must agree with the preloaded store or the slot would
// read idle again before Enter.
let fixtureRunning = false
const slotRow = () => ({
  key: 'slot-a', messages: 1, running: fixtureRunning, mode: '',
  pending_approval: false, waiting_for_input: false, last_activity_ts: undefined,
  subagents_running: false,
})
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockImplementation(() => Promise.resolve([slotRow()])),
    chatSlotDetail: vi.fn().mockImplementation(() => Promise.resolve({ messages: [{ role: 'assistant', content: 'hi', cls: '' }], running: fixtureRunning, has_more: false, total: 1 })),
    chatSlotPage: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    sendChat: (...a: unknown[]) => sendChat(...a),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    // The first ↑ in a chat reads its sent prompts; the server holds none here.
    chatHistoryPrompts: vi.fn().mockResolvedValue({ prompts: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    setSlotColor: vi.fn().mockResolvedValue({ ok: true }),
    setSlotFolder: vi.fn().mockResolvedValue({ ok: true }),
    chatSlotProject: vi.fn().mockResolvedValue({ ok: true }),
    suggestions: vi.fn().mockResolvedValue({ suggestions: [] }),
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../components/WelcomeView', () => ({ default: () => null }))
vi.mock('../components/MarkdownPanel', () => ({ default: () => null }))
vi.mock('../pages/chat/ActivityViewer', () => ({ default: () => null }))
vi.mock('../components/DetailPanel', () => ({ default: () => null }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPage from '../pages/ChatPage'
import { api } from '../api/client'

const SENT_TEXT = 'did this arrive?'

function makeStore({ running = false } = {}) {
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true, slotsLoaded: true,
        slots: [slotRow()],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot: 'slot-a', messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        slotRunning: running, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: null,
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading: false,
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
  // Receipt handlers read the singleton; rendered selectors read Provider.
  // They must see the same transcript, as they do in the running app.
  vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
  return store
}

/** Drive the real path: mount, type, press Enter (a plain send), and let the
 *  transport's deadline abort the POST. With `echo`, a correlated user echo
 *  lands before the abort, the way a channel-linked slot delivers one. With
 *  `busy`, the slot is running and the split button is set to Queue, so Enter
 *  is still a plain send (not a steer) but mints no bubble. With `confirmed`,
 *  the POST answers an ordinary `ok` receipt instead: the control case whose
 *  footer must look exactly as it always did. */
async function sendPastTheDeadline({ echo = false, busy = false, confirmed = false, midFlight }: { echo?: boolean; busy?: boolean; confirmed?: boolean; midFlight?: (store: ReturnType<typeof makeStore>) => void } = {}) {
  fixtureRunning = busy
  if (busy) localStorage.setItem('mc-busy-send-mode:slot-a', 'queue')
  const store = makeStore({ running: busy })
  sendChat.mockImplementation(async (_text, slot, _signal, _files, meta) => {
    if (echo) {
      store.dispatch(sseChatMessage({
        slot, role: 'user', content: SENT_TEXT, cls: 'msg msg-u', ts: '2026-09-28T00:00:00Z',
        meta: { ...meta, mid: 'm-delivered' },
      }))
    }
    if (confirmed) return { ok: true, json: () => Promise.resolve({ ok: true, mid: 'm-ok' }) }
    midFlight?.(store)
    // `sendTurn` maps an AbortError to `response-late`: the deadline fired.
    throw new DOMException('aborted', 'AbortError')
  })
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter><ChatPage /></MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  const input = await waitFor(() => screen.getByLabelText('Message input') as HTMLTextAreaElement)
  fireEvent.change(input, { target: { value: SENT_TEXT } })
  await act(async () => {
    fireEvent.keyDown(input, { key: 'Enter' })
    await Promise.resolve()
  })
  await waitFor(() => expect(sendChat).toHaveBeenCalled())
  // A plain send, not a steer: the steer flag is the 6th positional argument.
  expect(sendChat.mock.calls[0][5]).toBeFalsy()
  // Let send()'s receipt handling run to completion.
  await act(async () => { for (let i = 0; i < 8; i++) await Promise.resolve() })
  const messages = () => store.getState().chat.messages as ChatMessage[]
  // The client-minted correlation id the bubble and the POST share: the two
  // confirmation doors (`confirmOptimisticSend`, a correlated echo) address the
  // row by it, exactly as the receipt and the WS frame do in the running app.
  const sendId = (sendChat.mock.calls[0][4] as { sendId: string }).sendId
  return { store, input, messages, sendId }
}

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  sendChat.mockReset()
  // Each test starts from an empty history read; one test sets its own page.
  vi.mocked(api.chatSlotPage).mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 } as never)
  fixtureRunning = false
})
afterEach(() => vi.restoreAllMocks())

describe('a plain send whose POST hits the deadline (response-late)', { timeout: 20_000 }, () => {
  it('posts the WARN notice under the bubble and keeps the bubble pending', async () => {
    const { messages, input } = await sendPastTheDeadline()
    const notice = await waitFor(() => {
      const row = messages().find(m => m.role === 'notice')
      expect(row).toBeDefined()
      return row!
    })
    // The notice says the bubble is still pending -- NOT that the text is back
    // in the composer, which is the steer path's copy for the no-bubble case.
    expect(notice.content).toBe('\u26A0\uFE0F ' + i18nT('pages.chatPage.delivery_unconfirmed_pending'))
    expect(notice.content).toMatch(/^\u26A0\uFE0F Delivery not confirmed/)
    // The bubble stays, still marked unconfirmed: the standing rule for a minted
    // bubble on `response-late` is to keep it pending rather than restore the
    // text and risk a duplicate of a turn that did run. The deadline mark is
    // what draws its pending line.
    const bubbles = messages().filter(m => m.role === 'user' && m.content === SENT_TEXT)
    expect(bubbles).toHaveLength(1)
    expect(bubbles[0].meta?.optimistic).toBe(true)
    expect(bubbles[0].meta?.deliveryUnconfirmed).toBe(true)
    // The notice lands directly after the bubble it describes.
    expect(messages().indexOf(notice)).toBe(messages().indexOf(bubbles[0]) + 1)
    // No restore and no error row: nothing proved the send failed.
    expect(input.value).toBe('')
    expect(messages().some(m => m.role === 'error')).toBe(false)
  })

  it('the warning strip removes the pending bubble and hands its text back to the composer', async () => {
    const { messages, input } = await sendPastTheDeadline()
    fireEvent.click(await screen.findByTestId('delivery-exit-dismiss'))
    await waitFor(() => expect(input.value).toBe(SENT_TEXT))
    expect(messages().some(m => m.role === 'user' && m.content === SENT_TEXT)).toBe(false)
  })

  it('says the chat has no record yet of a send both reads missed, ends Stop and keeps the bubble and the strip', async () => {
    // `shouldAdvanceTime` only so the mount's own waits run. Once the deadline passed, every check
    // asserts right after `advanceTimersByTimeAsync`, with no `waitFor` in between.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const { store, messages, input } = await sendPastTheDeadline()
      await waitFor(() => expect(messages().some(m => m.role === 'notice')).toBe(true))
      const reads = () => vi.mocked(api.chatSlotPage).mock.calls.filter(c => c[0] === 'slot-a').length
      const readsAtDeadline = reads()
      vi.mocked(api.chatSlotPage).mockResolvedValue({ key: 'slot-a', messages: [{ role: 'assistant', content: 'hi', cls: '' }], running: false, has_more: false, total: 1 } as never)
      const bubble = () => messages().filter(m => m.role === 'user' && m.content === SENT_TEXT)
      await act(async () => { await vi.advanceTimersByTimeAsync(UNRECORDED_SEND_READS_MS[0] - 500) })
      expect(reads(), 'no read before the first is due').toBe(readsAtDeadline)
      await act(async () => { await vi.advanceTimersByTimeAsync(500) })
      expect(reads()).toBe(readsAtDeadline + 1)
      expect(bubble(), 'one empty read decides nothing').toHaveLength(1)
      expect(store.getState().chat.pendingTurnSlot).toBe('slot-a')
      await act(async () => { await vi.advanceTimersByTimeAsync(UNRECORDED_SEND_READS_MS[1] - UNRECORDED_SEND_READS_MS[0]) })
      expect(reads()).toBe(readsAtDeadline + 2)
      expect(bubble().map(m => !!m.meta?.optimistic), 'the bubble stays').toEqual([true])
      expect(store.getState().chat.pendingTurnSlot, 'Stop goes').toBeNull()
      expect(store.getState().chat.slotRunning).toBe(false)
      expect(screen.getByTestId('delivery-exit-dismiss'), 'the strip and its Remove stay').toBeTruthy()
      expect(screen.getByText(i18nT('pages.chatPage.delivery_no_record_resend') as string)).toBeTruthy()
      expect(input.value, 'no text is moved into the composer').toBe('')
    } finally {
      vi.useRealTimers()
    }
  })

  it('reads nothing once the page unmounts before the check, and keeps the text in its record', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const { messages, sendId } = await sendPastTheDeadline()
      await waitFor(() => expect(messages().some(m => m.role === 'notice')).toBe(true))
      cleanup()
      const reads = vi.mocked(api.chatSlotPage).mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(UNRECORDED_SEND_READS_MS[1]) })
      expect(vi.mocked(api.chatSlotPage).mock.calls.length).toBe(reads)
      expect(loadSendRecoveries('slot-a').map(r => r.sendId)).toContain(sendId)
      expect(messages().some(m => m.role === 'user' && m.content === SENT_TEXT)).toBe(true)
    } finally {
      vi.useRealTimers()
    }
  })

  it('hands back both texts when two timed-out sends are removed with one click', async () => {
    const { store, messages, input } = await sendPastTheDeadline()
    await waitFor(() => expect(messages().some(m => m.role === 'notice')).toBe(true))
    act(() => { store.dispatch(endLocalTurn('slot-a')) })
    fireEvent.change(input, { target: { value: 'the second message' } })
    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter' })
      for (let i = 0; i < 8; i++) await Promise.resolve()
    })
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(messages().filter(m => m.role === 'user' && m.meta?.deliveryUnconfirmed)).toHaveLength(2))
    fireEvent.click(await screen.findByTestId('delivery-exit-dismiss'))
    await waitFor(() => expect(input.value).toContain(SENT_TEXT))
    expect(input.value).toContain('the second message')
    expect(messages().filter(m => m.role === 'user')).toHaveLength(0)
  })

  it('leaves a turn started while the removed send was in flight pending', async () => {
    const { store } = await sendPastTheDeadline({ midFlight: s => s.dispatch(startLocalTurn('slot-a')) })
    expect(store.getState().chat.pendingTurnSlot).toBe('slot-a')
    fireEvent.click(await screen.findByTestId('delivery-exit-dismiss'))
    await waitFor(() => expect(store.getState().chat.messages.some(m => m.role === 'user' && m.content === SENT_TEXT)).toBe(false))
    expect(store.getState().chat.pendingTurnSlot).toBe('slot-a')
  })

  it('does not read the pending bubble as an interrupted turn, so Resume is not offered for it', async () => {
    const { store, messages } = await sendPastTheDeadline()
    await waitFor(() => expect(messages().some(m => m.role === 'notice')).toBe(true))
    expect(selectTurnInterrupted(store.getState())).toBe(false)
  })

  it('stays silent when a correlated echo already proved delivery', async () => {
    const { messages, input } = await sendPastTheDeadline({ echo: true })
    const bubbles = messages().filter(m => m.role === 'user' && m.content === SENT_TEXT)
    expect(bubbles).toHaveLength(1)
    // The echo reconciled the bubble in place: it is the server's row now.
    expect(bubbles[0].meta?.mid).toBe('m-delivered')
    expect(bubbles[0].meta?.optimistic).toBeUndefined()
    expect(bubbles[0].meta?.deliveryUnconfirmed).toBeUndefined()
    expect(messages().some(m => m.role === 'notice' || m.role === 'error')).toBe(false)
    expect(input.value).toBe('')
  })

  it('posts no notice for a busy-slot Queue send, which minted no bubble to describe', async () => {
    // Enter on a running slot with the split button on Queue is a plain send
    // that draws no bubble (the server's queue card would represent it). A
    // notice pointing at "the message above" would point at nothing, so this
    // shape keeps the bare pending verdict. What becomes of its text is the
    // restore decision this change does not take.
    const { messages, input } = await sendPastTheDeadline({ busy: true })
    expect(messages().some(m => m.role === 'user' && m.content === SENT_TEXT)).toBe(false)
    expect(messages().some(m => m.role === 'notice' || m.role === 'error')).toBe(false)
    expect(input.value).toBe('')
  })
})

/* The footer's running indicator ("Thinking…") under a bubble that says
 * "Delivery pending…" over a notice that says "Delivery not confirmed" is three
 * signals for two states: the UI claims the agent is working on a message
 * nothing proves it received. The indicator yields while the trailing send is
 * unconfirmed and returns by itself through either confirmation door; a send
 * whose receipt came back is untouched. */
describe('the footer running indicator while the trailing send is unconfirmed', { timeout: 20_000 }, () => {
  const thinking = () => screen.queryByRole('status', { name: i18nT('pages.chat.chatFooter.thinking') })

  it('hides the indicator while the trailing bubble is unconfirmed', async () => {
    const { store, messages } = await sendPastTheDeadline()
    await waitFor(() => expect(messages().some(m => m.role === 'notice')).toBe(true))
    // The local turn is still pending -- the send did start one -- so only the
    // unconfirmed mark can be what hides the indicator.
    expect(store.getState().chat.slotRunning).toBe(true)
    expect(screen.getByTestId('send-pending')).toBeInTheDocument()
    expect(thinking()).toBeNull()
  })

  it('brings the indicator back once the receipt confirms the send after all', async () => {
    const { store, messages, sendId } = await sendPastTheDeadline()
    await waitFor(() => expect(messages().some(m => m.role === 'notice')).toBe(true))
    expect(thinking()).toBeNull()
    await act(async () => { store.dispatch(confirmOptimisticSend({ slot: 'slot-a', sendId, mid: 'm-late-receipt' })) })
    await waitFor(() => expect(thinking()).toBeInTheDocument())
    expect(screen.queryByTestId('send-pending')).toBeNull()
  })

  it('brings the indicator back once a correlated echo clears the mark', async () => {
    const { store, messages, sendId } = await sendPastTheDeadline()
    await waitFor(() => expect(messages().some(m => m.role === 'notice')).toBe(true))
    expect(thinking()).toBeNull()
    await act(async () => {
      store.dispatch(sseChatMessage({
        slot: 'slot-a', role: 'user', content: SENT_TEXT, cls: 'msg msg-u', ts: '2026-09-28T00:00:05Z',
        meta: { sendId, mid: 'm-late-echo' },
      }))
    })
    await waitFor(() => expect(thinking()).toBeInTheDocument())
    expect(screen.queryByTestId('send-pending')).toBeNull()
    // The echo reconciled the bubble in place rather than adding a second row.
    expect(messages().filter(m => m.role === 'user' && m.content === SENT_TEXT)).toHaveLength(1)
  })

  it('leaves the indicator alone for a send whose receipt came back', async () => {
    const { store, messages } = await sendPastTheDeadline({ confirmed: true })
    const bubbles = messages().filter(m => m.role === 'user' && m.content === SENT_TEXT)
    expect(bubbles).toHaveLength(1)
    expect(bubbles[0].meta?.optimistic).toBeUndefined()
    expect(bubbles[0].meta?.deliveryUnconfirmed).toBeUndefined()
    expect(store.getState().chat.slotRunning).toBe(true)
    await waitFor(() => expect(thinking()).toBeInTheDocument())
    expect(screen.queryByTestId('send-pending')).toBeNull()
    expect(messages().some(m => m.role === 'notice' || m.role === 'error')).toBe(false)
  })
})

/* The composer is empty once the send is under way, so the pending bubble is
 * the prompt's only on-screen copy. A slot refresh that rebuilds the transcript
 * from a server that never received the POST drops that bubble; ↑ must still
 * return the prompt. */
describe('↑ recall after the unconfirmed bubble leaves the transcript', { timeout: 20_000 }, () => {
  it('the first ↑ returns the lost prompt, the second the earlier one', async () => {
    const { store, input, messages, sendId } = await sendPastTheDeadline()
    expect(store.getState().chat.sendAttempts?.['slot-a']).toEqual([{ text: SENT_TEXT, sendId }])
    // The real refresh thunk, answered by a server that never got the POST:
    // an earlier prompt and its reply, no row for this send.
    vi.mocked(api.chatSlotDetail).mockResolvedValueOnce({
      messages: [
        { role: 'user', content: 'earlier prompt', cls: 'msg msg-u', ts: '2026-09-27T00:00:00Z', meta: { mid: 'm-earlier' } },
        { role: 'assistant', content: 'hi', cls: '' },
      ],
      running: false, has_more: false, total: 2,
    } as unknown as Awaited<ReturnType<typeof api.chatSlotDetail>>)
    await act(async () => { await store.dispatch(refreshSlot('slot-a')) })
    expect(messages().map(m => m.content)).toEqual(['earlier prompt', 'hi'])
    input.focus()
    await act(async () => { fireEvent.keyDown(input, { key: 'ArrowUp' }) })
    // The send's record answers the first ↑ at once, though no row carries it.
    expect(input.value).toBe(SENT_TEXT)
    await act(async () => { fireEvent.keyDown(input, { key: 'ArrowUp' }) })
    expect(input.value).toBe('earlier prompt')
  })

  it('offers a prompt once while its bubble is still on screen', async () => {
    const { input, messages } = await sendPastTheDeadline()
    expect(messages().filter(m => m.role === 'user' && m.content === SENT_TEXT)).toHaveLength(1)
    input.focus()
    await act(async () => { fireEvent.keyDown(input, { key: 'ArrowUp' }) })
    expect(input.value).toBe(SENT_TEXT)
    // Nothing older: ↑ stays on the one entry instead of offering a twin.
    await act(async () => { fireEvent.keyDown(input, { key: 'ArrowUp' }) })
    expect(input.value).toBe(SENT_TEXT)
  })

  it('records nothing for a busy-slot Queue send, which minted no bubble', async () => {
    const { store } = await sendPastTheDeadline({ busy: true })
    expect(store.getState().chat.sendAttempts?.['slot-a']).toBeUndefined()
  })
})

// The composer must re-render from the draft store itself: nothing else
// re-renders it after a send since #23423 (dd2799cf6).
describe('↑ recall right after a send', { timeout: 20_000 }, () => {
  it('↑ right after a delivered send puts the prompt back in the box', async () => {
    const { input } = await sendPastTheDeadline({ confirmed: true })
    expect(input.value).toBe('')
    input.focus()
    await act(async () => { fireEvent.keyDown(input, { key: 'ArrowUp' }) })
    expect(input.value).toBe(SENT_TEXT)
  })
})

/* A draft restored from the prompt stash keeps its stash entry until the
 * server confirms the send. `send()` counts a `response-late` plain send as
 * delivered (the bubble stays pending rather than restoring), but that is a
 * guess, and the stash entry is the draft's only durable copy: if the late
 * POST never landed, a reload would otherwise lose the prompt. */
describe('a restored stash draft sent from the main chat', { timeout: 20_000 }, () => {
  const STASHED = 'restored draft'
  const flushStash = () => act(async () => { await withPromptStashLock(() => undefined) })

  /** With `running`, the slot is mid-turn and Enter takes the default steer
   *  path (`busyTurnControls.ts` `steer`), not a plain send. */
  async function restoreAndSend({ confirmed = false, running = false } = {}) {
    expect(addStashEntry('slot-a', makeStashEntry(STASHED, []))).toBe(true)
    fixtureRunning = running
    const store = makeStore({ running })
    sendChat.mockImplementation(async () => {
      if (confirmed) return { ok: true, json: () => Promise.resolve({ ok: true, mid: 'm-ok' }) }
      throw new DOMException('aborted', 'AbortError')
    })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const view = await act(async () => render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter><ChatPage /></MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    ))
    const input = await waitFor(() => screen.getByLabelText('Message input') as HTMLTextAreaElement)
    fireEvent.keyDown(input, { key: 's', ctrlKey: true })
    await waitFor(() => expect(input.value).toBe(STASHED))
    await act(async () => {
      fireEvent.keyDown(input, { key: 'Enter' })
      await Promise.resolve()
    })
    await waitFor(() => expect(sendChat).toHaveBeenCalled())
    await act(async () => { for (let i = 0; i < 8; i++) await Promise.resolve() })
    await flushStash()
    return view
  }

  it('keeps the entry when the send hits the deadline unconfirmed, across a reload', async () => {
    const view = await restoreAndSend()
    view.unmount()
    await flushStash()
    expect(loadPromptStash('slot-a').map(e => e.text)).toEqual([STASHED])
  })

  it('removes the entry once the server confirms the send', async () => {
    await restoreAndSend({ confirmed: true })
    await waitFor(() => expect(loadPromptStash('slot-a')).toEqual([]))
  })

  // Mid-turn, Enter steers. The steer's receipt is the verdict: a confirmed
  // steer consumes the entry, so it is not restored and sent a second time.
  it('removes the entry once the server confirms a mid-turn steer', async () => {
    await restoreAndSend({ confirmed: true, running: true })
    // The steer flag is the 6th positional argument.
    expect(sendChat.mock.calls[0][5]).toBeTruthy()
    await waitFor(() => expect(loadPromptStash('slot-a')).toEqual([]))
  })

  it('keeps the entry when a mid-turn steer hits the deadline unconfirmed', async () => {
    const view = await restoreAndSend({ running: true })
    expect(sendChat.mock.calls[0][5]).toBeTruthy()
    view.unmount()
    await flushStash()
    expect(loadPromptStash('slot-a').map(e => e.text)).toEqual([STASHED])
  })
})

describe('a send an earlier page load warned about, handed back while the drafts store refused it, then sent again', { timeout: 20_000 }, () => {
  const resendRecovered = async (sendId: string, { confirmed, steer }: { confirmed: boolean | 'unparsed'; steer: boolean }) => {
    __resetDeliveryWarningsForTests(); resetChatDrafts()
    fixtureRunning = steer
    let refused = DRAFTS_KEY
    const write = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) { if (key === refused) throw new DOMException('quota', 'QuotaExceededError'); write.call(this, key, value) })
    parkSendRecovery('slot-a', { sendId, surface: 'page', sent: { inlined: SENT_TEXT, pastes: [], sessionRefs: [], quote: null } })
    const store = makeStore({ running: steer })
    sendChat.mockImplementation(async () => { if (confirmed === 'unparsed') return { ok: true, status: 200, json: () => Promise.reject(new SyntaxError('unparsed')) }; if (confirmed) return { ok: true, json: () => Promise.resolve({ ok: true, mid: 'm-ok', ...(steer ? { steered: true } : {}) }) }; refused = SEND_RECOVERY_KEY; throw new DOMException('aborted', 'AbortError') })
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    await act(async () => { render(<QueryClientProvider client={qc}><Provider store={store}><ThemeProvider><MemoryRouter><ChatPage /></MemoryRouter></ThemeProvider></Provider></QueryClientProvider>) })
    const input = await waitFor(() => screen.getByLabelText('Message input') as HTMLTextAreaElement)
    await waitFor(() => expect(input.value).toBe(SENT_TEXT))
    expect(loadSendRecoveries('slot-a').map(r => r.sendId)).toEqual([sendId])
    refused = ''
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }); await Promise.resolve() })
    await waitFor(() => expect(sendChat).toHaveBeenCalled())
    expect(!!sendChat.mock.calls[0][5]).toBe(steer)
    return { store, input, refuse: (key: string) => { refused = key } }
  }
  const rows = (store: { getState: () => RootState }) => store.getState().chat.messages as ChatMessage[]

  it.each([[false, ['r-twin']], [true, []]] as const)('keeps its record unless the resend is delivered (delivered: %s)', async (confirmed, left) => {
    const { store, refuse } = await resendRecovered('r-twin', { confirmed, steer: false })
    await waitFor(() => expect(rows(store).some(m => confirmed ? m.role === 'user' && m.content === SENT_TEXT && !m.meta?.optimistic : m.role === 'notice' && !!m.meta?.deliveryNoticeFor)).toBe(true))
    refuse('')
    expect(loadSendRecoveries('slot-a').map(r => r.sendId)).toEqual(left)
  })

  it('retires its record when a steer of it lands', async () => {
    await resendRecovered('r-steer', { confirmed: true, steer: true })
    await waitFor(() => expect(loadSendRecoveries('slot-a')).toEqual([]))
  })

  it('retires its record when a steer of it gets an answer that does not parse', async () => {
    await resendRecovered('r-steer-unknown', { confirmed: 'unparsed', steer: true })
    await waitFor(() => expect(loadSendRecoveries('slot-a')).toEqual([]))
  })

  it('keeps its record, with its id back on the stored draft, when a steer of it is handed back', async () => {
    const { store, input } = await resendRecovered('r-steer-late', { confirmed: false, steer: true })
    await waitFor(() => expect(rows(store).some(m => m.role === 'notice' && m.content === '\u26A0\uFE0F ' + i18nT('pages.chatPage.delivery_unconfirmed'))).toBe(true))
    expect(input.value).toBe(SENT_TEXT)
    expect(loadSendRecoveries('slot-a').map(r => r.sendId)).toEqual(['r-steer-late'])
    expect(JSON.parse(localStorage.getItem(DRAFTS_KEY) ?? '{}')['slot-a']).toEqual({ text: SENT_TEXT, applied: ['r-steer-late'] })
  })
})
