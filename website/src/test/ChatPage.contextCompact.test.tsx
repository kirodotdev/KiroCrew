// The context popover's Compact now, through the page's real send: one press
// posts the chat's own `/compact` and nothing else of the composer's, so the
// draft is still there for the person's next message.
import { describe, it, expect, vi, beforeAll, beforeEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { switchSlot } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { RootState } from '../store'
import * as transport from '../chat-core/transport/sendTurn'
import * as revisionSeed from '../hooks/sharedCrew/sendRevisionSeed'

vi.mock('react-virtuoso', () => ({ Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (i: number, d: unknown) => React.ReactNode }) => <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div> }))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [{ role: 'assistant', content: 'hi', cls: '' }], running: false, has_more: false, total: 1 }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    // The composer's environment chip reads this; without an answer its query throws and
    // retries every 250 ms, and each retry lands in whatever test is running then.
    chatSlotEnvironment: vi.fn().mockResolvedValue({ profile: null, profiles: [] }),
    chatSlotAutocompact: vi.fn().mockResolvedValue({ pct: null, global_pct: 70, agent_pct: null, agent: null, harness_managed: null, manual_compact_unsupported: null, min: 5, max: 90 }),
    sessionCrewLogProjections: vi.fn().mockResolvedValue({ folds: {} }),
    createChatSlot: vi.fn().mockResolvedValue({ key: 'new-slot' }),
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
// The popover's cache hit rate reads under the module's own query key.
vi.mock('../hooks/useWebSocket', async importOriginal => ({
  ...(await importOriginal<typeof import('../hooks/useWebSocket')>()),
  useWebSocket: () => ({ subscribeLogs: () => {} }),
}))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPage from '../pages/ChatPage'
import { api } from '../api/client'

function makeStore(
  activeSlot: string,
  slots: { key: string; mode?: string }[],
  pendingInput: string | null = null,
  // 'blocking' carries an `ask_id` (the turn waits on it); 'stateless' has none.
  question: 'blocking' | 'stateless' | null = null,
) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        // connected: true seed required for tests that exercise ChatPage.send().
        // send() begins with `if (!connected) return` defense-in-depth (covers
        // all 5 call sites — keyboard, follow-up option, reconnect auto-send,
        // widget event, question card), so without this seed send() bails before
        // api.sendChat is invoked. dashboardSlice initial state defaults connected
        // to false (= fresh page load before WS handshake).
        status: null, connected: true, slotsLoaded: true, slots: slots.map(s => ({ key: s.key, messages: 1, running: false, mode: s.mode || '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })),
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot, messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        slotRunning: false, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput,
        pendingQuestions: question ? {
          [activeSlot]: {
            slot: activeSlot,
            ...(question === 'blocking' ? { ask_id: 'ask-1' } : {}),
            questions: [{ question: 'Choose', options: [{ label: 'One' }] }],
          },
        } : {},
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: { [activeSlot]: 62 }, slotContextTokens: { [activeSlot]: { used: 124_000, window: 200_000 } }, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading: false,
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

// Every wait names its own bound: the default second is short on a loaded
// runner for a page render, and for the popover's auto-compact read (a React
// Query) that the Compact control draws behind.
const QUERY_WAIT = { timeout: 5000 }

async function renderAndWaitForInput(
  store: ReturnType<typeof makeStore>,
  embedded = false,
  route = '/chat',
) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter initialEntries={[route]}><ChatPage embedded={embedded} /></MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  await waitFor(() => expect(screen.getByLabelText('Message input')).toBeTruthy(), QUERY_WAIT)
  await act(async () => { await loadLazyParts() })
  return qc
}

// ChatPage lazy-loads these parts. A chunk's first load is a transform that can outlast
// the test that asked for it, and its late resolve is an update outside act in whichever
// test is running then. Loaded once here, a part resolves within a few ticks, and each
// render settles them inside act with this same call.
const loadLazyParts = () => Promise.all([
  import('../pages/chat/page/UnrestoredTabsNotice'),
  import('../components/SessionEnvironmentChip'),
  import('../components/SessionAutomationPopover'),
  import('../pages/chat/ThinkingTip'),
])
beforeAll(async () => { await loadLazyParts() })

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  vi.mocked(api.sendChat).mockReset()
  vi.mocked(api.sendChat).mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) } as Response)
  vi.mocked(api.createChatSlot).mockReset()
  vi.mocked(api.createChatSlot).mockResolvedValue(
    { key: 'new-slot' } as Awaited<ReturnType<typeof api.createChatSlot>>,
  )
})

describe('ChatPage context popover: Compact now', { timeout: 15_000 }, () => {
  it('sends /compact to the open chat and leaves the draft in the composer', async () => {
    const store = makeStore('slot-c', [{ key: 'slot-c' }])
    await renderAndWaitForInput(store)

    const ta = screen.getByLabelText('Message input') as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: 'half-written message' } })

    fireEvent.click(screen.getByLabelText('Context usage'))
    // The button draws once the popover's auto-compact read has settled.
    const button = await screen.findByRole('button', { name: 'Compact now' }, QUERY_WAIT)
    await act(async () => { fireEvent.click(button) })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1), QUERY_WAIT)
    const [message, slot, , , meta] = vi.mocked(api.sendChat).mock.calls[0]
    expect(message).toBe('/compact')
    expect(slot).toBe('slot-c')
    // Nothing of the composer's rides along: no files, pastes or quote.
    expect(Object.keys(meta ?? {}).filter(k => k !== 'sendId')).toEqual([])
    // The press is not the composer's send: the draft is still the person's.
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('half-written message')
    expect(screen.queryByTestId('context-usage-popover')).toBeNull()
  })

  it('targets the open chat when a failed new-chat launch has re-armed its intent', async () => {
    vi.mocked(api.createChatSlot).mockRejectedValue(new Error('gateway unavailable'))
    const store = makeStore('slot-c', [{ key: 'slot-c' }], 'launch message')
    await renderAndWaitForInput(store, false, '/chat?autoSend=1&newSession=1')

    // The launch consumed then re-armed the one-shot new-chat intent when its
    // create failed. Its text is back in this chat's draft.
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(1), QUERY_WAIT)
    await waitFor(() => expect(screen.getByLabelText('Message input')).toHaveValue('launch message'), QUERY_WAIT)

    fireEvent.click(screen.getByLabelText('Context usage'))
    const compact = await screen.findByRole('button', { name: 'Compact now' }, QUERY_WAIT)
    await act(async () => { fireEvent.click(compact) })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1), QUERY_WAIT)
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    expect(vi.mocked(api.sendChat).mock.calls[0][0]).toBe('/compact')
    expect(vi.mocked(api.sendChat).mock.calls[0][1]).toBe('slot-c')
    expect(screen.getByLabelText('Message input')).toHaveValue('launch message')
  })

  it('removes a refused /compact row, shows the reason and preserves the draft', async () => {
    vi.mocked(api.sendChat).mockResolvedValueOnce({
      ok: false,
      status: 409,
      json: () => Promise.resolve({ error: 'busy' }),
    } as unknown as Response)
    const store = makeStore('slot-c', [{ key: 'slot-c' }])
    await renderAndWaitForInput(store)

    const input = screen.getByLabelText('Message input')
    fireEvent.change(input, { target: { value: 'half-written message' } })
    fireEvent.click(screen.getByLabelText('Context usage'))
    const compact = await screen.findByRole('button', { name: 'Compact now' }, QUERY_WAIT)
    await act(async () => { fireEvent.click(compact) })

    const refusal = await screen.findByTestId('refused-press-error', {}, QUERY_WAIT)
    // Titled for the press, like the dock's other refusals, so it reads as that press's answer.
    expect(refusal).toHaveTextContent("Couldn't compact")
    // The gateway's own reason; the send path frames it in words this test does not pin.
    expect(refusal).toHaveTextContent('busy')
    expect(store.getState().chat.messages.some(m => m.role === 'user' && m.content === '/compact')).toBe(false)
    expect(screen.queryByText('/compact')).toBeNull()
    expect(input).toHaveValue('half-written message')
  })

  // A refusal with no reason of the gateway's (a proxy's error page, a body
  // with no `error`) is still a refusal: the press gets the send's own words.
  it('shows a refusal that carries no reason', async () => {
    vi.mocked(api.sendChat).mockResolvedValueOnce({
      ok: false,
      status: 502,
      json: () => Promise.resolve({}),
    } as unknown as Response)
    const store = makeStore('slot-c', [{ key: 'slot-c' }])
    await renderAndWaitForInput(store)

    fireEvent.click(screen.getByLabelText('Context usage'))
    const compact = await screen.findByRole('button', { name: 'Compact now' }, QUERY_WAIT)
    await act(async () => { fireEvent.click(compact) })

    const refusal = await screen.findByTestId('refused-press-error', {}, QUERY_WAIT)
    expect(refusal).toHaveTextContent("Couldn't compact")
    expect(store.getState().chat.messages.some(m => m.role === 'user' && m.content === '/compact')).toBe(false)
  })

  // The person's own Stop is not a refusal: nothing was sent and nothing
  // failed, so the press ends with its row gone and no notice.
  it('shows no refusal when a Stop lands before the press is sent', async () => {
    let release: (v: number | undefined) => void = () => {}
    const wait = vi.spyOn(revisionSeed, 'baseRevisionForPress').mockReturnValue(new Promise((resolve) => { release = resolve }))
    const store = makeStore('slot-c', [{ key: 'slot-c' }])
    await renderAndWaitForInput(store)

    const input = screen.getByLabelText('Message input')
    fireEvent.change(input, { target: { value: 'half-written message' } })
    fireEvent.click(screen.getByLabelText('Context usage'))
    const compact = await screen.findByRole('button', { name: 'Compact now' }, QUERY_WAIT)
    await act(async () => { fireEvent.click(compact) })
    // The press is waiting for the session's revision, its row already on screen.
    await waitFor(() => expect(wait).toHaveBeenCalled(), QUERY_WAIT)
    await waitFor(() => expect(store.getState().chat.messages.some(
      m => m.role === 'user' && m.content === '/compact',
    )).toBe(true), QUERY_WAIT)

    await act(async () => {
      // The first thing requestStop does, while the send waits for the revision.
      transport.abortPendingSends('slot-c')
      release(undefined)
    })
    // The row leaves in the same step that reports the send, so once it is
    // gone the press has said everything it is going to say.
    await waitFor(() => expect(store.getState().chat.messages.some(
      m => m.role === 'user' && m.content === '/compact',
    )).toBe(false), QUERY_WAIT)
    expect(screen.queryByTestId('refused-press-error')).toBeNull()
    expect(api.sendChat).not.toHaveBeenCalled()
    expect(input).toHaveValue('half-written message')
  })

  it('does not show a late refusal after the compacting chat is left', async () => {
    let answer: (response: Response) => void = () => {}
    vi.mocked(api.sendChat).mockReturnValueOnce(new Promise<Response>(resolve => { answer = resolve }))
    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)

    fireEvent.click(screen.getByLabelText('Context usage'))
    const compact = await screen.findByRole('button', { name: 'Compact now' }, QUERY_WAIT)
    await act(async () => { fireEvent.click(compact) })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1), QUERY_WAIT)

    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    await waitFor(() => expect(store.getState().chat.slotMessages['slot-a']?.some(
      m => m.role === 'user' && m.content === '/compact',
    )).toBe(true), QUERY_WAIT)

    await act(async () => {
      answer({
        ok: false,
        status: 409,
        json: () => Promise.resolve({ error: 'busy' }),
      } as unknown as Response)
    })
    await waitFor(() => expect(store.getState().chat.slotMessages['slot-a']?.some(
      m => m.role === 'user' && m.content === '/compact',
    )).toBe(false), QUERY_WAIT)
    expect(screen.queryByTestId('refused-press-error')).toBeNull()
  })

  // A press is taken as the person's answer: it releases a blocking card, and
  // its user row retires a stateless one on the server.
  it.each(['blocking', 'stateless'] as const)('does not offer Compact now while a %s question card is pending', async (kind) => {
    const store = makeStore('slot-c', [{ key: 'slot-c' }], null, kind)
    const queryClient = await renderAndWaitForInput(store)
    expect(screen.getByTestId('composer-question-card')).toBeInTheDocument()

    fireEvent.click(screen.getByLabelText('Context usage'))
    // No CompactGroup is mounted in this state, so waiting for the slider fully
    // establishes the popover before the absence assertion.
    expect(await screen.findByText('Auto-compact at', {}, QUERY_WAIT)).toBeInTheDocument()
    expect(queryClient.getQueryState(['slot-manual-compact', 'slot-c'])).toBeUndefined()
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
    expect(api.sendChat).not.toHaveBeenCalled()
  })

  it('holds the button while the gateway has not answered the press, and sends once', async () => {
    let answer: (response: Response) => void = () => {}
    vi.mocked(api.sendChat).mockReturnValueOnce(new Promise<Response>(resolve => { answer = resolve }))
    const store = makeStore('slot-c', [{ key: 'slot-c' }])
    await renderAndWaitForInput(store)

    fireEvent.click(screen.getByLabelText('Context usage'))
    const button = await screen.findByRole('button', { name: 'Compact now' }, QUERY_WAIT)
    await act(async () => { fireEvent.click(button) })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1), QUERY_WAIT)

    // The page's send marked its turn at the press, so the control is held
    // before any frame of that turn arrives.
    fireEvent.click(screen.getByLabelText('Context usage'))
    const again = await screen.findByRole('button', { name: 'Compact now' }, QUERY_WAIT)
    expect(again).toBeDisabled()
    expect(screen.getByTestId('context-compact-note')).toHaveTextContent('Available after the current response')
    fireEvent.click(again)
    expect(api.sendChat).toHaveBeenCalledTimes(1)
    await act(async () => { answer({ ok: true, json: () => Promise.resolve({ ok: true }) } as unknown as Response) })
  })

  it('offers no Compact now in a chat embedded in another page', async () => {
    const store = makeStore('slot-c', [{ key: 'slot-c' }])
    const queryClient = await renderAndWaitForInput(store, true)

    fireEvent.click(screen.getByLabelText('Context usage'))
    expect(await screen.findByText('Auto-compact at', {}, QUERY_WAIT)).toBeInTheDocument()
    // The control draws behind a read of its own, which can land after the
    // slider's. No such read was ever asked for, so none is on its way.
    expect(queryClient.getQueryState(['slot-manual-compact', 'slot-c'])).toBeUndefined()
    expect(screen.queryByTestId('context-compact-now')).toBeNull()
  })
})
