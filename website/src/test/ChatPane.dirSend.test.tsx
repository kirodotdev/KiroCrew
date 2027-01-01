import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import { i18nT } from '../i18n/t'
import type { ReactNode } from 'react'
import { act, cleanup, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { setQuestionCard, sseChatMessage, selectComposerBusy, selectSlotMessages } from '../store/chatSlice'
import dashboardReducer, { sseSlots } from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { store as appStore } from '../store'
import { TerminalHostContext } from '../hooks/useTerminalCommand'
import * as bottomTerminal from '../hooks/useBottomTerminal'
import * as terminalRegistry from '../utils/terminalRegistry'
import * as terminalPopout from '../utils/terminalPopout'

/* ChatPane sends must follow ChatPage's wire/bubble split for folder tokens
 * (issue #743 review finding): the API payload carries `[attached_dir N] path`
 * markers plus meta.dirs, while the optimistic bubble keeps the raw `@path/`
 * token for the chip. Without this, a split-pane send ships the display token
 * verbatim and history replay has no meta.dirs to resolve. */

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 }),
    sendChat: vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    fileSearch: vi.fn().mockResolvedValue({ root: '/repo', results: [] }),
    chatSlotAgent: vi.fn().mockResolvedValue(undefined),
    // Confirmed local: `!` commands wait for the chat's Session Environment placement.
    chatSlotEnvironment: vi.fn().mockResolvedValue({ profile: null, profiles: [] }),
    // The first ↑ in a chat reads its sent prompts; the server holds none here.
    chatHistoryPrompts: vi.fn().mockResolvedValue({ prompts: [] }),
  },
  SEARCH_MIN_CHARS: 2,
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Test', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [{ name: 'default' }, { name: 'reviewer' }], defaultAgent: 'default' }) }))
vi.mock('../components/MarkdownRenderer', () => ({ default: ({ content }: { content: string }) => <span>{content}</span> }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPane from '../components/ChatPane'
import PreparingReplyBubble from '../components/chat/PreparingReplyBubble'
import { api } from '../api/client'
import { $getRoot, KEY_ARROW_UP_COMMAND, type LexicalEditor } from 'lexical'
import { loadChatConfig, saveChatConfig } from '../pages/chat/ChatSettings'
import { LAZY_COMPOSER_MOUNT } from './lazyComposerReady'

function makeStore(slotKey: string, busy = false, overrides: Partial<RootState['dashboard']['slots'][number]> = {}) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: slotKey, messages: 0, running: false, subagents_running: busy, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined, ...overrides }],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
}

function renderPane(slotKey: string, busy = false, overrides: Partial<RootState['dashboard']['slots'][number]> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = makeStore(slotKey, busy, overrides)
  return renderWithStore(store, qc, slotKey)
}

function renderWithStore(store: ReturnType<typeof makeStore>, qc: QueryClient, slotKey: string) {
  return Object.assign(render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>
            <TerminalHostContext.Provider value="docked"><ChatPane slotKey={slotKey} /></TerminalHostContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>,
  ), { store })
}

// A pane draws one lazily loaded part, and its first mount waits for it. That mount is this one.
beforeAll(async () => {
  await import('../components/chat/PreparingReplyBubbleView')
  render(<PreparingReplyBubble caption="" shown={false} testId="warm-up" />)
  await act(async () => { await new Promise(r => setTimeout(r, 0)) })
  cleanup()
})

beforeEach(() => {
  vi.clearAllMocks()
  // Every test starts from the default answer, so a one-shot answer a recall
  // test leaves queued never reaches the next test.
  vi.mocked(api.chatHistoryPrompts).mockReset()
  vi.mocked(api.chatHistoryPrompts).mockResolvedValue({ prompts: [] })
})

describe('ChatPane busy send echo', () => {
  it.each([false, true])('keeps one user row before the reply with an early receipt: %s', async (earlyReceipt) => {
    let deliverReceipt!: (value: unknown) => void
    vi.mocked(api.sendChat).mockImplementationOnce(() => new Promise(resolve => { deliverReceipt = resolve }))
    const { store } = renderPane('pane-busy', true)
    const box = (await screen.findAllByRole('textbox'))[0]
    await waitFor(() => expect(selectComposerBusy(store.getState(), 'pane-busy')).toBe(true))
    await act(async () => {
      fireEvent.change(box, { target: { value: 'inspect @/tmp/design/ please' } })
      fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })
    })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    const [content, , , , meta] = vi.mocked(api.sendChat).mock.calls[0]
    const receipt = { ok: true, json: async () => ({ ok: true, mid: 'm-pane-user' }) }
    if (earlyReceipt) await act(async () => deliverReceipt(receipt))
    const echo = { slot: 'pane-busy', role: 'user', content, meta: { ...meta, mid: 'm-pane-user' } }
    act(() => {
      store.dispatch(sseChatMessage(echo))
      store.dispatch(sseChatMessage({ slot: 'pane-busy', role: 'chunk', content: 'reading the folder' }))
    })
    if (!earlyReceipt) await act(async () => deliverReceipt(receipt))
    act(() => store.dispatch(sseChatMessage(echo)))
    const rows = store.getState().chat.slotMessages['pane-busy']
    expect(rows.map(m => m.role)).toEqual(['user', 'streaming'])
    expect(rows[0].content).toBe(content)
    expect(rows[0].meta?.dirs).toEqual(['/tmp/design'])
    expect(rows[0].meta?.mid).toBe('m-pane-user')
    expect(rows[0].meta?.optimistic).toBeUndefined()
  })
})

describe('ChatPane send — folder token serialization', () => {
  it('sends [attached_dir N] wire text with meta.dirs; bubble keeps the raw token', async () => {
    renderPane('pane-1')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'please review @/home/user/design-assets/ thanks' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    const [wireText, slot, , , meta] = (api.sendChat as ReturnType<typeof vi.fn>).mock.calls[0]
    expect(slot).toBe('pane-1')
    expect(wireText).toBe('please review [attached_dir 1] /home/user/design-assets thanks')
    expect(meta).toEqual({ dirs: ['/home/user/design-assets'], sendId: expect.stringMatching(/^s-/) })
  })

  it('sends plain text untouched (sendId only) when there are no folder tokens', async () => {
    renderPane('pane-2')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'just words' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    const [wireText, , , , meta] = (api.sendChat as ReturnType<typeof vi.fn>).mock.calls[0]
    expect(wireText).toBe('just words')
    // sendId always rides meta (same contract as ChatPage) so the server echo
    // reconciles against the optimistic bubble even when wire text diverges.
    expect(meta).toEqual({ sendId: expect.stringMatching(/^s-/) })
  })

  it('says of a message typed in the pane that it is typing', async () => {
    renderPane('pane-typed')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.input(box, { target: { value: 'just words' }, inputType: 'insertText' })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.sendChat).mock.calls[0][4]).toEqual({ sendId: expect.stringMatching(/^s-/), typedOnly: true })
  })
})

/* #4131: the pane's optimistic bubble is confirmed by the send's OWN response.
 * Dashboard sends now also emit a correlated user echo; an accepted response
 * still retires the pending state when that echo is missed.
 * The 30s wall-clock notice that used to read that state is gone precisely
 * because it fired on every dashboard send, delivered ones included. */
describe('ChatPane send — the response confirms the optimistic bubble', () => {
  const userRow = (store: ReturnType<typeof makeStore>, slot: string) =>
    store.getState().chat.slotMessages[slot]?.find(m => m.role === 'user')

  it('retires the pending-confirmation flags when the server accepts', async () => {
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true,
      json: () => Promise.resolve({ ok: true, mid: 'm-server-confirmed' }),
    })
    const { store } = renderPane('pane-confirm')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'confirm me' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(userRow(store, 'pane-confirm')?.meta?.optimistic).toBeUndefined())
    // The correlation id stays so a late echo updates this row in place.
    expect(userRow(store, 'pane-confirm')?.meta?.sendId).toMatch(/^s-/)
    expect(userRow(store, 'pane-confirm')?.meta?.mid).toBe('m-server-confirmed')
  })

  it('leaves the bubble pending when the server rejects the send', async () => {
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ ok: false, json: () => Promise.resolve({ ok: false, error: 'refused' }) })
    const { store } = renderPane('pane-reject')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'refuse me' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    // A refusal is not a receipt, so the pending flag must survive it. What the
    // user is told is the error row the refusal path appends, not this flag.
    expect(userRow(store, 'pane-reject')?.meta?.optimistic).toBe(true)
  })
})

/* The split-view pane is the third dashboard caller of `chatSlotAgent`. It used
 * to swallow failures with `console.error`, so a switch that never happened
 * looked identical to one that did. It now feeds the same shared notice the
 * chat picker and the cycle shortcuts use. */
describe('ChatPane agent switch — failures reach the shared notice', () => {
  async function openAgentPicker() {
    const { store } = renderPane('pane-agent')
    // The picker's own label, not `/agent/i`: the slot key doubles as the
    // pane title, and the rename trigger's name carries the title too
    // ("pane-agent (rename session)"), so the loose regex matches both.
    const trigger = await screen.findByLabelText(/follows the default agent|^Agent: /)
    fireEvent.click(trigger)
    return store
  }

  it('publishes the failure message instead of only logging it', async () => {
    const { ApiError } = await import('../api/client') as unknown as {
      ApiError: new (s: number, m: string, b?: string) => Error
    }
    ;(api.chatSlotAgent as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new ApiError(400, 'invalid agent name', JSON.stringify({ error: 'invalid agent name' })),
    )
    const store = await openAgentPicker()
    fireEvent.click(await screen.findByText('reviewer'))

    await waitFor(() => expect(api.chatSlotAgent).toHaveBeenCalledWith('pane-agent', 'reviewer'))
    await waitFor(() =>
      expect(store.getState().chat.agentSwitchNotice?.message).toBe('invalid agent name'),
    )
  })

  it('reports in the pane without a second live region, so the failure is announced once', async () => {
    const { ApiError } = await import('../api/client') as unknown as {
      ApiError: new (s: number, m: string, b?: string) => Error
    }
    ;(api.chatSlotAgent as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new ApiError(400, 'invalid agent name', JSON.stringify({ error: 'invalid agent name' })),
    )
    const store = await openAgentPicker()
    fireEvent.click(await screen.findByText('reviewer'))

    const inPane = await screen.findByTestId('chat-pane-switch-error')
    expect(inPane).toHaveTextContent('invalid agent name')
    expect(inPane.getAttribute('role')).toBeNull()
    await waitFor(() =>
      expect(store.getState().chat.agentSwitchNotice?.message).toBe('invalid agent name'),
    )
  })

  it('leaves no notice behind when the switch succeeds', async () => {
    ;(api.chatSlotAgent as ReturnType<typeof vi.fn>).mockResolvedValueOnce(undefined)
    const store = await openAgentPicker()
    fireEvent.click(await screen.findByText('reviewer'))

    await waitFor(() => expect(api.chatSlotAgent).toHaveBeenCalledWith('pane-agent', 'reviewer'))
    expect(store.getState().chat.agentSwitchNotice).toBeNull()
  })
})

/* Producer side of the split-view focus contract: `queryComposer()` scopes its
 * lookup to the `[data-chat-pane]` ancestor of the focused element, falling
 * back to the pane marked `data-chat-pane="focused"` when focus sits in a
 * portal (the pane's own pickers render under document.body). The REAL pane
 * wrapper must carry the attribute — with value "focused" exactly when the
 * grid marks the pane focused — and contain the pane's composer. Losing
 * either would not fail any focus test that mounts fake panes; it would only
 * silently degrade split-view shortcuts back to first-pane-wins in
 * production. */
describe('ChatPane pane boundary — data-chat-pane contract', () => {
  it('the pane wrapper carries data-chat-pane and contains the pane composer', async () => {
    const { container } = renderPane('pane-focus')
    const pane = container.querySelector('[data-chat-pane]')
    expect(pane).not.toBeNull()
    const composer = await screen.findAllByRole('textbox')
    expect(pane!.contains(composer[0])).toBe(true)
    expect(pane!.querySelector('textarea[data-composer-input]')).not.toBeNull()
  })

  it('the wrapper marks the grid-focused pane with the "focused" value', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = makeStore('pane-marked')
    const { container } = render(
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatPane slotKey="pane-marked" focused />
            </MemoryRouter>
          </ThemeProvider>
        </QueryClientProvider>
      </Provider>,
    )
    await screen.findAllByRole('textbox')
    expect(container.querySelector('[data-chat-pane="focused"]')).not.toBeNull()
  })

  it('keyboard focus into the pane claims grid focus, not just mousedown', async () => {
    // Tab into a pane (no mousedown) must move the grid's focused marker,
    // or the "focused" fallback would name a pane the user already left and
    // route Alt+Enter from a portaled picker to the wrong session.
    const onFocus = vi.fn()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = makeStore('pane-kbd')
    render(
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatPane slotKey="pane-kbd" onFocus={onFocus} />
            </MemoryRouter>
          </ThemeProvider>
        </QueryClientProvider>
      </Provider>,
    )
    const box = (await screen.findAllByRole('textbox'))[0]
    box.focus()
    expect(onFocus).toHaveBeenCalled()
  })
})

/* A pane send that fails used to report NOTHING: the composer cleared on the way
 * out, the optimistic bubble stayed on screen, and the rejected fetch was
 * swallowed by `.catch(() => undefined)`, so an undelivered message looked sent
 * forever. The only signal it ever had was a 30s wall-clock "may not have been
 * delivered" notice bolted onto every optimistic row — which fired on delivered
 * messages too and offered no action. These pin the real signal that replaced
 * it: assert the failure where the message was typed, and hand the text back. */
describe('ChatPane send — a failed send is reported on the pane', () => {
  const errorsIn = (store: ReturnType<typeof makeStore>, slot: string) =>
    (store.getState().chat.slotMessages[slot] || []).filter(m => m.role === 'error')
  const noticesIn = (store: ReturnType<typeof makeStore>, slot: string) =>
    (store.getState().chat.slotMessages[slot] || []).filter(m => m.role === 'notice')

  it('reports a rejected send and hands the text back to the composer', async () => {
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('offline'))
    const { store } = renderPane('pane-reject')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'this one never left' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(errorsIn(store, 'pane-reject')).toHaveLength(1))
    // Asserted as a non-empty error row rather than by copy: the string comes
    // from the shared `pages.chatPage.send_failed` catalog entry, and pinning
    // its wording here would fail on any locale and on the test env's fallback.
    expect(errorsIn(store, 'pane-reject')[0].content.trim().length).toBeGreaterThan(0)
    // The payload is recoverable rather than lost, which is the action the
    // removed notice never offered.
    await waitFor(() => expect((box as HTMLTextAreaElement).value).toBe('this one never left'))
  })

  it('reports a body the server accepted as neither ok nor queued', async () => {
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true, json: () => Promise.resolve({ error: 'slot is stopping' }),
    })
    const { store } = renderPane('pane-refused')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'refused at the guard' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(errorsIn(store, 'pane-refused')).toHaveLength(1))
    // The server's own reason survives — FRAMED with what happened and where
    // the text went, never bare: "check your connection" would be wrong AND
    // unactionable for a 409 the caller can actually do something about, and
    // a bare "slot is stopping" reads as the agent erroring, not as a send
    // that never went out.
    expect(errorsIn(store, 'pane-refused')[0].content).toBe("Couldn't send this message: slot is stopping. Your text is back in the composer.")
    await waitFor(() => expect((box as HTMLTextAreaElement).value).toBe('refused at the guard'))
  })

  it('says nothing when a 2xx receipt will not parse, and keeps the composer clear (#4217)', async () => {
    // A truncated or proxy-mangled body on an ACCEPTED post is not a refusal:
    // the request got through and the turn may be streaming. The pane treats it
    // exactly as it treats the 10s abort below — no error row, and the payload
    // stays out of the composer so a retry cannot duplicate a delivered turn.
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true, json: () => Promise.reject(new Error('unexpected end of JSON input')),
    })
    const { store } = renderPane('pane-unreadable')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'maybe it landed' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    expect(errorsIn(store, 'pane-unreadable')).toHaveLength(0)
    expect((box as HTMLTextAreaElement).value).toBe('')
  })

  it('states the cause when the transport rejects: the shared connection copy, not a bare "Send failed"', async () => {
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('offline'))
    const { store } = renderPane('pane-generic')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'no body to read' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    // No response means no server reason, so the connectivity copy is correct here.
    await waitFor(() => expect(errorsIn(store, 'pane-generic')).toHaveLength(1))
    expect(errorsIn(store, 'pane-generic')[0].content).toBe(i18nT('pages.chatPage.send_failed_connection'))
  })

  it('reports a REFUSED question-card answer instead of losing it (#4217)', async () => {
    // The card clears the instant the user submits, so this is the one send in
    // the pane whose payload nothing else carries. A 200 answering `{ok:false}`
    // used to pass a status-only check as a success: the answer vanished and the
    // agent kept waiting, with nothing on screen saying either.
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true, json: () => Promise.resolve({ ok: false, error: 'slot is stopping' }),
    })
    const { store } = renderPane('pane-ask')
    act(() => {
      store.dispatch(setQuestionCard({
        slot: 'pane-ask',
        card_id: 'delivery-1',
        questions: [{ question: 'Pick a trust model', options: [{ label: 'Public only' }] }],
      }))
    })
    fireEvent.click(await screen.findByText('Public only'))
    fireEvent.click(screen.getByText('Submit'))

    await waitFor(() => expect(errorsIn(store, 'pane-ask')).toHaveLength(1))
    expect(errorsIn(store, 'pane-ask')[0].content).toBe("Couldn't send this message: slot is stopping. Your text is back in the composer.")
    // ...and the answer comes back so it can be sent again.
    const box = (await screen.findAllByRole('textbox'))[0] as HTMLTextAreaElement
    await waitFor(() => expect(box.value).toBe('Public only'))
  })

  it('restores a cleared question-card answer and warns delivery-unconfirmed when its receipt is late', async () => {
    // The transport normalizes AbortError to response-late. The idle card
    // answer mints an optimistic user row, but that row is client-only and NOT
    // persisted -- a response-late may mean the POST never reached the gateway,
    // so leaving the row pending would silently drop the answer on reload
    // (#10634 F1, second head). Instead the answer is handed back to the
    // composer and a delivery-unconfirmed notice warns the user; the phantom
    // optimistic row is dropped so nothing lingers looking sent.
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new DOMException('The operation was aborted.', 'AbortError'),
    )
    const { store } = renderPane('pane-ask-late')
    act(() => {
      store.dispatch(setQuestionCard({
        slot: 'pane-ask-late',
        card_id: 'delivery-late',
        questions: [{ question: 'Pick a trust model', options: [{ label: 'Public only' }] }],
      }))
    })
    fireEvent.click(await screen.findByText('Public only'))
    fireEvent.click(screen.getByText('Submit'))

    // The answer is restored to the composer for the user to inspect/resend...
    const box = (await screen.findAllByRole('textbox'))[0] as HTMLTextAreaElement
    await waitFor(() => expect(box.value).toBe('Public only'))
    // ...and a delivery-unconfirmed NOTICE (not an error) warns it is unconfirmed,
    // so the answer survives a reload via the composer and the user is told.
    await waitFor(() => expect(noticesIn(store, 'pane-ask-late')).toHaveLength(1))
    expect(errorsIn(store, 'pane-ask-late')).toHaveLength(0)
  })

  it('passes an abort signal so a hung send cannot sit silent', async () => {
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true, json: () => Promise.resolve({ ok: true }),
    })
    renderPane('pane-abort')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'might hang' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    // A hung POST settles neither way, so without a bound the message sits on
    // screen looking sent until the browser's own network timeout. `ChatPage`
    // has always passed one; the pane now does too.
    const signal = (api.sendChat as ReturnType<typeof vi.fn>).mock.calls[0][3]
    expect(signal).toBeInstanceOf(AbortSignal)
  })

  it('does NOT report an abort — the request was received, only the reply is late', async () => {
    // The 10s bound stops waiting on the response; it does not mean the send
    // failed. Reporting it would hand the payload back and invite a retry that
    // duplicates a turn already running, with its side effects. `ChatPage`
    // records the same rule at its own timeout.
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new DOMException('The operation was aborted.', 'AbortError'),
    )
    const { store } = renderPane('pane-aborted')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'slow to answer' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    expect(errorsIn(store, 'pane-aborted')).toHaveLength(0)
    // The composer stays clear: the message is on its way, not recoverable work.
    expect((box as HTMLTextAreaElement).value).toBe('')
  })

  it('reports an attachment-only send the backend refuses', async () => {
    // The pane must surface a refusal of a file-only send: nothing else
    // carries the attachment once the composer clears. The wire text is no
    // longer empty for such a send (it carries the `[attached_file N]` marker,
    // as ChatPage's always has), so the refusal here stands in for any server
    // rejection rather than the old `message_required` for an empty text.
    ;(api.uploadFiles as ReturnType<typeof vi.fn>).mockResolvedValueOnce({ paths: ['/tmp/report.pdf'] })
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: false, status: 400, json: () => Promise.resolve({ error: 'refused', code: 'refused' }),
    })
    const { store, container } = renderPane('pane-dropped')
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['x'], 'report.pdf', { type: 'application/pdf' })
    Object.defineProperty(fileInput, 'files', { value: [file] })
    fireEvent.change(fileInput)
    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalled())

    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    // A file-only send carries its marker on the wire (ChatPage parity), so
    // the agent can resolve the path and the server has a message to accept.
    expect((api.sendChat as ReturnType<typeof vi.fn>).mock.calls[0][0]).toBe('[attached_file 1] /tmp/report.pdf')
    await waitFor(() => expect(errorsIn(store, 'pane-dropped')).toHaveLength(1))
  })

  it('does NOT report a queued send that carried wire text', async () => {
    // The control for the guard above: a real queued message owns its own
    // `queue_push` card, so treating every `queued` as a drop would cry wolf on
    // the ordinary busy-slot path.
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true, json: () => Promise.resolve({ ok: true, queued: true }),
    })
    const { store } = renderPane('pane-queued')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'wait your turn' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    expect(errorsIn(store, 'pane-queued')).toHaveLength(0)
    expect((box as HTMLTextAreaElement).value).toBe('')
  })

  it('reports nothing when the server accepts the send', async () => {
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true, json: () => Promise.resolve({ ok: true }),
    })
    const { store } = renderPane('pane-ok')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'this one landed' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    expect(errorsIn(store, 'pane-ok')).toHaveLength(0)
    expect((box as HTMLTextAreaElement).value).toBe('')
  })

  it('appends the failed payload below a message typed while the send was in flight', async () => {
    let reject: (e: Error) => void = () => {}
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockReturnValueOnce(
      new Promise((_res, rej) => { reject = rej }),
    )
    renderPane('pane-merge')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'the failing one' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })
    // The user starts a fresh message before the POST settles. NEITHER payload
    // may win: preferring the newer one silently discards the message the error
    // row is telling the user to try again, and preferring the older one loses
    // work they just did.
    fireEvent.change(box, { target: { value: 'newer work' } })
    reject(new Error('offline'))

    await waitFor(() =>
      expect((box as HTMLTextAreaElement).value).toBe('newer work\n\nthe failing one'),
    )
  })

  it('does not duplicate the failed text when the composer already holds it', async () => {
    let reject: (e: Error) => void = () => {}
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockReturnValueOnce(
      new Promise((_res, rej) => { reject = rej }),
    )
    renderPane('pane-dup')
    const box = (await screen.findAllByRole('textbox'))[0]
    fireEvent.change(box, { target: { value: 'same text' } })
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })
    // Retyping the same message while the first attempt is in flight is the
    // common recovery reflex; it must not come back doubled.
    fireEvent.change(box, { target: { value: 'same text' } })
    reject(new Error('offline'))

    await waitFor(() => expect((box as HTMLTextAreaElement).value).toBe('same text'))
  })
})

/* #10634: a NATIVE AskUserQuestion card is raised WHILE its own turn is still
 * running and waiting on the answer. It is server-owned like every card (a
 * `card_id`) and the server marks it `native` on the frame — the one
 * thing that tells it apart from the non-blocking `ask_question` MCP card.
 * Answering it must STEER into the live turn, not queue behind it — the
 * queue path is what left the question unanswered until timeout. When the turn
 * has ended, the same card answer starts an ordinary next turn, exactly as the
 * non-blocking card always does. */
describe('ChatPane native question card (#10634) — steer while the turn is live', () => {
  function nativeStore(slotKey: string, busy: boolean) {
    const store = configureStore({
      reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
      preloadedState: {
        dashboard: {
          status: null, connected: true,
          // subagents_running is the slots-stream flag selectComposerBusy reads
          // for a busy-without-active-turn slot; it makes the pane busy here.
          slots: [{ key: slotKey, messages: 0, running: false, subagents_running: busy, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
          unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
          subagentRunning: {}, subagentDetails: {}, subagentText: {},
        } as unknown as RootState['dashboard'],
      } as Partial<RootState>,
    })
    // doSend's receipt adapter reads the module store; keep it in sync so the
    // optimistic-bubble reconciliation resolves against the same state.
    vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
    return store
  }

  function renderNative(slotKey: string, busy: boolean) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const store = nativeStore(slotKey, busy)
    return Object.assign(render(
      <Provider store={store}>
        <QueryClientProvider client={qc}>
          <ThemeProvider>
            <MemoryRouter>
              <ChatPane slotKey={slotKey} />
            </MemoryRouter>
          </ThemeProvider>
        </QueryClientProvider>
      </Provider>,
    ), { store })
  }

  function seedNativeCard(store: ReturnType<typeof nativeStore>, slot: string) {
    // The native card shape: a server `card_id` plus the `native` mark
    // (chat_turn/native_cards.py posts it through post_question_card(native=True)).
    act(() => {
      store.dispatch(setQuestionCard({
        slot,
        card_id: 'card-native',
        native: true,
        questions: [{ question: 'Which region?', options: [{ label: 'us-east-1' }] }],
      }))
    })
  }

  afterEach(() => vi.restoreAllMocks())

  it('steers the answer (steer flag set) when the slot turn is live', async () => {
    const { store } = renderNative('pane-native-live', true)
    await waitFor(() => expect(selectComposerBusy(store.getState(), 'pane-native-live')).toBe(true))
    seedNativeCard(store, 'pane-native-live')
    fireEvent.click(await screen.findByText('us-east-1'))
    fireEvent.click(screen.getByText('Submit'))

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    const [wireText, slot, , , , steer] = vi.mocked(api.sendChat).mock.calls[0]
    expect(wireText).toBe('us-east-1')
    expect(slot).toBe('pane-native-live')
    // The 6th arg is the steer flag: true == inject into the running turn.
    expect(steer).toBe(true)
    // A busy steer skips the optimistic bubble; the server echo supplies it. No
    // error/notice means the receipt-aware path did not report a loss.
    const rows = selectSlotMessages(store.getState(), 'pane-native-live')
    expect(rows.some(m => m.role === 'error' || m.role === 'notice')).toBe(false)
  })

  it('starts an ordinary next turn (no steer flag) when the turn has ended', async () => {
    const { store } = renderNative('pane-native-idle', false)
    await waitFor(() => expect(selectComposerBusy(store.getState(), 'pane-native-idle')).toBe(false))
    seedNativeCard(store, 'pane-native-idle')
    fireEvent.click(await screen.findByText('us-east-1'))
    fireEvent.click(screen.getByText('Submit'))

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    const [wireText, slot, , , , steer] = vi.mocked(api.sendChat).mock.calls[0]
    expect(wireText).toBe('us-east-1')
    expect(slot).toBe('pane-native-idle')
    // No steer: an idle slot has no live turn to inject into, so the answer
    // starts a plain next turn — the non-blocking card's behaviour.
    expect(steer).toBeFalsy()
    // #10634 F1: the idle answer mints an optimistic user row so it is never
    // lost from the transcript when the backend does not echo the user frame.
    // It carries a sendId and, on the dispatched (turn) receipt, is DEMOTED to a
    // plain user row by resolveOptimisticSteer (the steer flag, if any, cleared).
    await waitFor(() => {
      const answer = selectSlotMessages(store.getState(), 'pane-native-idle')
        .find(m => m.role === 'user' && m.content === 'us-east-1')
      expect(answer).toBeTruthy()
      expect(answer?.meta?.sendId).toBeTruthy()
      expect(answer?.meta?.steer).toBeFalsy()
    })
  })

  it('does NOT steer a busy non-blocking ask_question card (card_id), and drops its optimistic bubble when queued', async () => {
    // The non-blocking ask_question card carries a card_id and is posted after
    // the turn ends, but sub-agents can keep the slot busy. It must still take
    // the plain next-turn path, never steer into a still-finishing turn. When
    // the server QUEUES it (queue_push), the optimistic bubble must be dropped
    // so it does not duplicate the QueueStack card (#10634 F1, busy branch).
    ;(api.sendChat as ReturnType<typeof vi.fn>).mockResolvedValueOnce({
      ok: true, json: () => Promise.resolve({ ok: true, queued: true }),
    })
    const { store } = renderNative('pane-nonblocking-busy', true)
    await waitFor(() => expect(selectComposerBusy(store.getState(), 'pane-nonblocking-busy')).toBe(true))
    act(() => {
      store.dispatch(setQuestionCard({
        slot: 'pane-nonblocking-busy',
        card_id: 'delivery-nb',
        questions: [{ question: 'Which region?', options: [{ label: 'us-east-1' }] }],
      }))
    })
    fireEvent.click(await screen.findByText('us-east-1'))
    fireEvent.click(screen.getByText('Submit'))

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    const [wireText, slot, , , , steer] = vi.mocked(api.sendChat).mock.calls[0]
    expect(wireText).toBe('us-east-1')
    expect(slot).toBe('pane-nonblocking-busy')
    // No steer even though the slot is busy: a card_id card is not native.
    expect(steer).toBeFalsy()
    // #10634 F1 (busy branch): the queued receipt drops the optimistic bubble,
    // so no user row lingers to duplicate the QueueStack card.
    await waitFor(() => {
      const rows = selectSlotMessages(store.getState(), 'pane-nonblocking-busy')
      expect(rows.some(m => m.role === 'user' && m.content === 'us-east-1')).toBe(false)
    })
  })

  it('does NOT restore a CONFIRMED steer whose HTTP receipt is late (echo already reconciled)', async () => {
    // The exact fenced finding: a live steer whose steer_push/user echo already
    // confirmed delivery must NOT be handed back as failed when the HTTP receipt
    // times out -- that would invite a duplicate answer. The echo short-circuit
    // in applySteerReceipt suppresses the restore.
    let deliverReceipt!: (value: unknown) => void
    let rejectReceipt!: (err: unknown) => void
    vi.mocked(api.sendChat).mockImplementationOnce(() => new Promise((resolve, reject) => { deliverReceipt = resolve; rejectReceipt = reject }))
    const { store } = renderNative('pane-native-confirmed', true)
    await waitFor(() => expect(selectComposerBusy(store.getState(), 'pane-native-confirmed')).toBe(true))
    seedNativeCard(store, 'pane-native-confirmed')
    fireEvent.click(await screen.findByText('us-east-1'))
    fireEvent.click(screen.getByText('Submit'))

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    const [content, , , , meta] = vi.mocked(api.sendChat).mock.calls[0]
    void deliverReceipt
    // The server echo carrying this send's sendId reconciles the bubble --
    // proof the steer landed.
    act(() => store.dispatch(sseChatMessage({ slot: 'pane-native-confirmed', role: 'user', content, meta: { ...(meta as object), mid: 'm-confirmed', steer: true } })))
    // Now the HTTP call rejects late (deadline fired): indeterminate, but the
    // echo already proved delivery.
    await act(async () => { rejectReceipt(new DOMException('The operation was aborted.', 'AbortError')); await Promise.resolve() })

    const rows = selectSlotMessages(store.getState(), 'pane-native-confirmed')
    // No failure, no unconfirmed notice, and the answer is NOT re-restored.
    expect(rows.some(m => m.role === 'error')).toBe(false)
    expect(rows.some(m => m.role === 'notice')).toBe(false)
    const box = (await screen.findAllByRole('textbox'))[0] as HTMLTextAreaElement
    expect(box.value).toBe('')
  })

  it('recovers the answer when a live steer times out (response-late), never silently dropping it', async () => {
    // The card clears on Submit, so the answer exists nowhere else. A busy steer
    // mints no optimistic bubble, so a response-late must hand the answer back
    // AND warn — the doSend receipt-aware path, not send()'s bare return.
    vi.mocked(api.sendChat).mockRejectedValueOnce(new DOMException('The operation was aborted.', 'AbortError'))
    const { store } = renderNative('pane-native-late', true)
    await waitFor(() => expect(selectComposerBusy(store.getState(), 'pane-native-late')).toBe(true))
    seedNativeCard(store, 'pane-native-late')
    fireEvent.click(await screen.findByText('us-east-1'))
    fireEvent.click(screen.getByText('Submit'))

    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    // The answer is handed back to the composer for the user to inspect/resend.
    const box = (await screen.findAllByRole('textbox'))[0] as HTMLTextAreaElement
    await waitFor(() => expect(box.value).toBe('us-east-1'))
  })
})

describe('ChatPane file drop', () => {
  it('shows the pane overlay and uploads a dropped file exactly once', async () => {
    renderPane('pane-drop')
    const box = (await screen.findAllByRole('textbox'))[0]
    const file = new File(['hello'], 'hello.txt', { type: 'text/plain' })
    const dataTransfer = {
      types: ['Files'],
      items: [{
        kind: 'file',
        type: file.type,
        getAsFile: () => file,
        webkitGetAsEntry: () => ({ isDirectory: false }),
      }],
      files: [file],
      dropEffect: 'none',
    } as unknown as DataTransfer

    fireEvent.dragEnter(box, { dataTransfer })
    expect(screen.getByTestId('chat-drop-overlay')).toBeInTheDocument()

    fireEvent.drop(box, { dataTransfer })
    await waitFor(() => expect(api.uploadFiles).toHaveBeenCalledTimes(1))
    await waitFor(() => {
      expect(screen.queryByTestId('chat-drop-overlay')).not.toBeInTheDocument()
    })
  })
})

describe('ChatPane terminal attachment and session boundaries', () => {
  beforeEach(() => {
    terminalRegistry.setTerminalEnabledFlag(true)
    vi.spyOn(bottomTerminal, 'addTab').mockReturnValue('pane-terminal')
    vi.spyOn(terminalRegistry, 'sendToTerminalSession').mockReturnValue(true)
    vi.spyOn(terminalRegistry, 'onTerminalReady').mockImplementation((_id, ready) => {
      ready()
      return vi.fn()
    })
    vi.spyOn(terminalPopout, 'bringBack').mockImplementation(() => {})
  })
  afterEach(() => {
    // The pane is still mounted here, and the flag feeds the composer's
    // terminal hook through useSyncExternalStore, so flip it inside act().
    act(() => { terminalRegistry.setTerminalEnabledFlag(false) })
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('refuses a dropped folder until its chip removes the token, then reviews the pane workspace', async () => {
    const user = userEvent.setup()
    vi.stubGlobal('kirocrew', { getPathForFile: () => '/work/docs' })
    renderPane('pane-terminal-folder', false, { project: '/work/pane-project' })
    const box = await screen.findByRole('textbox', { name: 'Message input' })
    const folder = new File([], 'docs')
    const dataTransfer = {
      types: ['Files'], files: [folder],
      items: [{ kind: 'file', getAsFile: () => folder, webkitGetAsEntry: () => ({ isDirectory: true }) }],
    }
    fireEvent.drop(box, { dataTransfer })
    expect(box).toHaveValue('@/work/docs/ ')
    fireEvent.change(box, { target: { value: '! pwd @/work/docs/ ' } })
    const run = screen.getByRole('button', { name: 'Review terminal command' })
    expect(run).toBeDisabled()
    expect(screen.getByText('Remove folder attachments before running. Removing a folder also removes its @path reference from the command.')).toBeVisible()
    await user.click(run)
    await user.click(box)
    await user.keyboard('{Enter}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(box).toHaveValue('! pwd @/work/docs/ ')
    expect(bottomTerminal.addTab).not.toHaveBeenCalled()
    expect(terminalRegistry.sendToTerminalSession).not.toHaveBeenCalled()
    expect(terminalPopout.bringBack).not.toHaveBeenCalled()
    expect(api.sendChat).not.toHaveBeenCalled()
    expect(api.uploadFiles).not.toHaveBeenCalled()

    await user.click(within(screen.getByRole('group', { name: '/work/docs/' })).getByRole('button', { name: 'Remove folder' }))
    expect(box).toHaveValue('! pwd ')
    expect(run).toBeEnabled()
    await user.click(run)
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('/work/pane-project')
    expect(bottomTerminal.addTab).not.toHaveBeenCalled()
    await user.click(within(dialog).getByRole('button', { name: 'Run', exact: true }))
    expect(bottomTerminal.addTab).toHaveBeenCalledExactlyOnceWith('/work/pane-project', 'pane-terminal-folder')
    expect(terminalRegistry.sendToTerminalSession).toHaveBeenCalledExactlyOnceWith('pane-terminal', 'pwd ', { preserveTrailingWhitespace: true })
    expect(box).toHaveValue('! pwd ')
    expect(api.sendChat).not.toHaveBeenCalled()
  })

  it('keeps a retained remote pane blocked when its row disappears, without replay on rehydration', async () => {
    const user = userEvent.setup()
    const { store } = renderPane('pane-remote-retained', false, { executor: 'remote', project: '/peer/project' })
    const row = store.getState().dashboard.slots[0]
    act(() => store.dispatch(sseSlots([row])))
    const box = await screen.findByRole('textbox', { name: 'Message input' })
    fireEvent.change(box, { target: { value: '! pwd' } })
    expect(screen.getByText('Terminal commands are unavailable for sessions on another server. Remove the leading ! to return to chat.')).toBeVisible()
    act(() => store.dispatch(sseSlots([])))
    expect(store.getState().dashboard.slots).toHaveLength(0)
    expect(screen.getByText('Wait for session details to load, or select another session.')).toBeVisible()
    const run = screen.getByRole('button', { name: 'Review terminal command' })
    expect(run).toBeDisabled()
    await user.click(run)
    await user.click(box)
    await user.keyboard('{Enter}')
    expect(box).toHaveValue('! pwd')
    act(() => store.dispatch(sseSlots([row])))
    expect(screen.getByText('Terminal commands are unavailable for sessions on another server. Remove the leading ! to return to chat.')).toBeVisible()
    expect(run).toBeDisabled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(box).toHaveValue('! pwd')
    expect(bottomTerminal.addTab).not.toHaveBeenCalled()
    expect(terminalRegistry.onTerminalReady).not.toHaveBeenCalled()
    expect(terminalRegistry.sendToTerminalSession).not.toHaveBeenCalled()
    expect(terminalPopout.bringBack).not.toHaveBeenCalled()
    expect(api.sendChat).not.toHaveBeenCalled()
  })
})

/* The grid pane's composer recalls with ↑ on the same terms as ChatPage (it
 * was passed no history list before), and its send is recorded the same way. */
describe('ChatPane ↑ prompt recall', () => {
  it('recalls a prompt from the pane transcript', async () => {
    let answer!: (reply: { prompts: { text: string; id: string }[] }) => void
    // Every read of this chat gets the one reply the test answers by hand.
    const reply = new Promise<{ prompts: { text: string; id: string }[] }>(resolve => { answer = resolve })
    vi.mocked(api.chatHistoryPrompts).mockImplementation(() => reply)
    const { store } = renderPane('pane-recall')
    const box = await screen.findByRole('textbox', { name: 'Message input' })
    act(() => store.dispatch(sseChatMessage({ slot: 'pane-recall', role: 'user', content: 'from the transcript', meta: { mid: 'm-1' } })))
    box.focus()
    await act(async () => { fireEvent.keyDown(box, { key: 'ArrowUp' }) })
    // The transcript's prompt answers the first ↑ at once, while the read it starts is still out.
    expect(box).toHaveValue('from the transcript')
    expect(api.chatHistoryPrompts).toHaveBeenCalledTimes(1)
    // The read finds nothing older, so the recalled prompt stays.
    await act(async () => answer({ prompts: [] }))
    expect(box).toHaveValue('from the transcript')
  })

  it('waits for the server prompts when no loaded row holds a prompt, then lands the newest', async () => {
    let answer!: (reply: { prompts: { text: string; id: string }[] }) => void
    vi.mocked(api.chatHistoryPrompts).mockImplementationOnce(() => new Promise(resolve => { answer = resolve }))
    const { store } = renderPane('pane-server')
    const box = await screen.findByRole('textbox', { name: 'Message input' })
    act(() => store.dispatch(sseChatMessage({ slot: 'pane-server', role: 'chunk', content: 'a long agent run' })))
    box.focus()
    await act(async () => { fireEvent.keyDown(box, { key: 'ArrowUp' }) })
    expect(api.chatHistoryPrompts).toHaveBeenCalledTimes(1)
    expect(box).toHaveValue('')
    await act(async () => answer({ prompts: [{ text: 'older prompt', id: 's-1' }, { text: 'newest prompt', id: 's-2' }] }))
    await waitFor(() => expect(box).toHaveValue('newest prompt'))
  })

  it('an Enter that leaves the composer empty drops the held ↑', async () => {
    let answer!: (reply: { prompts: { text: string; id: string }[] }) => void
    // Every read of this chat gets the one reply the test answers by hand.
    const reply = new Promise<{ prompts: { text: string; id: string }[] }>(resolve => { answer = resolve })
    vi.mocked(api.chatHistoryPrompts).mockImplementation(() => reply)
    const { store } = renderPane('pane-held-enter')
    const box = await screen.findByRole('textbox', { name: 'Message input' })
    act(() => store.dispatch(sseChatMessage({ slot: 'pane-held-enter', role: 'chunk', content: 'a long agent run' })))
    box.focus()
    await act(async () => { fireEvent.keyDown(box, { key: 'ArrowUp' }) })
    expect(api.chatHistoryPrompts).toHaveBeenCalledTimes(1)
    await act(async () => { fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' }) })
    expect(api.sendChat).not.toHaveBeenCalled()
    await act(async () => answer({ prompts: [{ text: 'older prompt', id: 's-1' }, { text: 'newest prompt', id: 's-2' }] }))
    // A fresh ↑ lands the newest prompt. A held ↑ the Enter kept would land it
    // first (or take this ↑ with it), and this ↑ would step to the older one.
    await act(async () => { fireEvent.keyDown(box, { key: 'ArrowUp' }) })
    await waitFor(() => expect(box).toHaveValue('newest prompt'))
  })

  it('a follow-up chip send drops the held ↑', async () => {
    let answer!: (reply: { prompts: { text: string; id: string }[] }) => void
    // Every read of this chat gets the one reply the test answers by hand.
    const reply = new Promise<{ prompts: { text: string; id: string }[] }>(resolve => { answer = resolve })
    vi.mocked(api.chatHistoryPrompts).mockImplementation(() => reply)
    const { store } = renderPane('pane-held-chip')
    const box = await screen.findByRole('textbox', { name: 'Message input' })
    act(() => store.dispatch(sseChatMessage({ slot: 'pane-held-chip', role: 'assistant', content: 'Ready.\n\n[OPTIONS: Alpha | Beta]' })))
    const sendNow = await screen.findByRole('button', { name: 'Send now: Alpha' })
    box.focus()
    await act(async () => { fireEvent.keyDown(box, { key: 'ArrowUp' }) })
    expect(api.chatHistoryPrompts).toHaveBeenCalledTimes(1)
    expect(box).toHaveValue('')
    await act(async () => { fireEvent.click(sendNow) })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.sendChat).mock.calls[0][0]).toBe('Alpha')
    await act(async () => answer({ prompts: [{ text: 'older prompt', id: 's-1' }] }))
    // A fresh ↑ lands the chip's send, the newest prompt. A held ↑ the send
    // kept would land it first (or take this ↑ with it), and this ↑ would step
    // to the older one.
    await act(async () => { fireEvent.keyDown(box, { key: 'ArrowUp' }) })
    await waitFor(() => expect(box).toHaveValue('Alpha'))
  })

  it('the rich-text composer lands a loaded prompt at once and joins a later ↑ to the held one', async () => {
    let answer!: (reply: { prompts: { text: string; id: string }[] }) => void
    // Every read of this chat gets the one reply the test answers by hand.
    const reply = new Promise<{ prompts: { text: string; id: string }[] }>(resolve => { answer = resolve })
    vi.mocked(api.chatHistoryPrompts).mockImplementation(() => reply)
    const config = loadChatConfig()
    saveChatConfig({ ...config, inlineMarkdown: true })
    try {
      const { store } = renderPane('pane-rich-held')
      const box = await screen.findByRole('textbox', { name: 'Message input' }, LAZY_COMPOSER_MOUNT)
      expect(box).toHaveAttribute('data-lexical-composer')
      act(() => store.dispatch(sseChatMessage({ slot: 'pane-rich-held', role: 'user', content: 'loaded prompt', meta: { mid: 'm-1' } })))
      const editor = (box as unknown as { __lexicalEditor: LexicalEditor }).__lexicalEditor
      box.focus()
      const up = async () => {
        act(() => { editor.update(() => $getRoot().selectStart(), { discrete: true }) })
        await act(async () => { editor.dispatchCommand(KEY_ARROW_UP_COMMAND, new KeyboardEvent('keydown', { key: 'ArrowUp' })) })
      }
      // The loaded row answers the first ↑ at once, and that ↑ starts the read.
      await up()
      expect(box).toHaveTextContent(/^loaded prompt$/)
      expect(api.chatHistoryPrompts).toHaveBeenCalledTimes(1)
      // The ↑ past the oldest loaded prompt is held, and the next ↑ joins it.
      await up()
      await up()
      expect(box).toHaveTextContent(/^loaded prompt$/)
      await act(async () => answer({ prompts: [{ text: 'older prompt', id: 's-1' }, { text: 'middle prompt', id: 's-2' }, { text: 'loaded prompt', id: 'm-1' }] }))
      // Both held keys step: the joined ↑ takes the walk past the middle prompt.
      await waitFor(() => expect(box).toHaveTextContent(/^older prompt$/))
    } finally {
      act(() => saveChatConfig(config))
    }
  })

  it('records its send for recall, and ↑ offers it once', async () => {
    vi.mocked(api.sendChat).mockImplementationOnce(() => new Promise(() => {}))
    const { store } = renderPane('pane-sent')
    const box = await screen.findByRole('textbox', { name: 'Message input' })
    await act(async () => {
      fireEvent.change(box, { target: { value: 'lost in the pane' } })
      fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })
    })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(1))
    const sendId = (vi.mocked(api.sendChat).mock.calls[0][4] as { sendId: string }).sendId
    expect(store.getState().chat.sendAttempts?.['pane-sent']).toEqual([{ text: 'lost in the pane', sendId }])
    expect(box).toHaveValue('')
    box.focus()
    await act(async () => { fireEvent.keyDown(box, { key: 'ArrowUp' }) })
    // The send's bubble, a loaded row, answers the first ↑ at once.
    expect(box).toHaveValue('lost in the pane')
    // Its bubble is still on screen, so the record adds no second entry.
    await act(async () => { fireEvent.keyDown(box, { key: 'ArrowUp' }) })
    expect(box).toHaveValue('lost in the pane')
  })
})
