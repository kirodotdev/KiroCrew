/**
 * A prompt that an external `/chat?new=1&prefill=` or `/chat?sid=<key>&prefill=` link
 * put in the composer is sent only after the person confirms it in a dialog. Every
 * other way text reaches the composer (a pop-out's hand-off, the App SDK, the command
 * bar's pendingInput) sends on the first press.
 */
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, act, waitFor, screen, fireEvent, within, cleanup } from '@testing-library/react'
import type { RootState } from '../store'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore, type Middleware } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { setPendingInput } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { PREFILL_HANDOFF_PARAM, PREFILL_STORAGE_KEY, stagePrefillHandoff, takePrefillHandoff } from '../utils/navIntent'
import { DRAFTS_KEY, __resetForTests as resetDrafts } from '../utils/chatDrafts'
import { __resetForTests as resetPasteDrafts } from '../utils/chatPasteDrafts'
import { __resetSessionRefDraftsForTests as resetSessionRefs } from '../utils/chatSessionRefDrafts'
import { __resetExternalPrefillForTests, markExternalPrefill, useExternalPrefill, isExternalPrefill, passExternalPrefillReview, stageExternalPendingInput, takeExternalPendingInput } from '../utils/externalPrefill'
import { carryComposerDraft, type DraftCarryStores } from '../pages/chat/composerDraftCarry'
import { i18nT } from '../i18n/t'
import { EXTERNAL_PREFILL_ARM_MS, useExternalPrefillReviewDialog } from '../pages/chat/page/externalPrefillGate'


vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
const createChatSlot = vi.fn()
const sendChat = vi.fn()
const chatSlotDetail = vi.fn()
const answerQuestion = vi.fn()
const cancelQueuedRequest = vi.fn()
const deleteChatSlot = vi.fn()
const discardChatSlot = vi.fn()
const slackLink = vi.fn()
const chatSlotAgent = vi.fn()
vi.mock('../api/client', () => ({
  api: {
    chatSlotAgent: (...a: unknown[]) => chatSlotAgent(...a),
    answerQuestion: (...a: unknown[]) => answerQuestion(...a),
    cancelQueuedMessage: (...a: unknown[]) => cancelQueuedRequest(...a),
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: (...a: unknown[]) => chatSlotDetail(...a),
    sendChat: (...a: unknown[]) => sendChat(...a),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    dashboardConfig: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    uploadFiles: vi.fn().mockResolvedValue({ paths: [] }),
    screenshot: vi.fn().mockResolvedValue({ path: null }),
    createChatSlot: (...a: unknown[]) => createChatSlot(...a),
    deleteChatSlot: (...a: unknown[]) => deleteChatSlot(...a),
    discardChatSlot: (...a: unknown[]) => discardChatSlot(...a),
    chatSlotContext: vi.fn().mockResolvedValue({ ok: true }),
    suggestions: vi.fn().mockResolvedValue({ suggestions: [] }),
    slackLink: (...a: unknown[]) => slackLink(...a),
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
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }), emitSlotFocused: () => {}, endSplitPaneFocus: () => {} }))
// The composer's sketch dialog pulls in the excalidraw bundle, which this test
// never opens and which costs seconds to transform.
vi.mock('../components/SketchDialog', () => ({ default: () => null }))

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
})

import ChatPage from '../pages/ChatPage'

const PROMPT = 'Draft the release note for the ACP retry backoff'
const NEW_SLOT = 'chat-new-1'

/** `activeSlot: null` with one known session — the state a cold `/chat?new=1`
 *  load lands in, and the one where a spurious create would be visible. */
function makeStore(targetTitle?: string, activeSlot: string | null = null, middleware: Middleware[] = [], extraSlots: string[] = []) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    middleware: getDefault => getDefault().concat(middleware),
    preloadedState: {
      dashboard: {
        status: null, connected: true, slotsLoaded: true,
        slots: [
          { key: 'chat-other', title: targetTitle, messages: 2, running: false, mode: '', pending_approval: false, waiting_for_input: false },
          { key: 'chat-old', messages: 3, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined },
          ...extraSlots.map(key => ({ key, messages: 0, running: false, mode: '', pending_approval: false, waiting_for_input: false })),
        ],
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot, messages: [], switchSlotGone: null,
        slotRunning: false, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: null,
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages: {}, slotLoading: false, followups: {},
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

async function renderAt(route: string, targetTitle?: string, activeSlot?: string, middleware?: Middleware[], extraSlots?: string[]) {
  const store = makeStore(targetTitle, activeSlot, middleware, extraSlots)
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  await act(async () => {
    render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter initialEntries={[route]}><ChatPage /></MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    )
  })
  // The composer is lazy: waiting for it keeps its chunk from resolving after the test's last barrier.
  await screen.findByLabelText('Message input')
  return store
}

const composer = () => screen.getByLabelText('Message input') as HTMLTextAreaElement

afterEach(() => { vi.restoreAllMocks() })

// The composer loads lazy chunks on its first render; rendering once up front settles them
// outside any test, so no test sees a chunk resolve after its last barrier.
beforeAll(async () => {
  await renderAt('/chat?sid=chat-old')
  await waitFor(() => expect(composer()).toBeInTheDocument())
  await act(async () => { await Promise.resolve() })
  cleanup()
})

let NOW = 0
beforeEach(() => {
  NOW = Date.now() // flake-ok: read once as the base of relative seed ages, which only need to be fresh or older than 30 s
  __resetExternalPrefillForTests()
  delete (window as Window & { __mc_chat_launch?: unknown }).__mc_chat_launch
  sessionStorage.clear()
  localStorage.clear()
  resetDrafts()
  resetPasteDrafts()
  resetSessionRefs()
  createChatSlot.mockReset()
  chatSlotDetail.mockReset()
  answerQuestion.mockReset()
  cancelQueuedRequest.mockReset()
  cancelQueuedRequest.mockResolvedValue({ ok: true })
  deleteChatSlot.mockReset()
  deleteChatSlot.mockResolvedValue({ ok: true })
  discardChatSlot.mockReset()
  discardChatSlot.mockResolvedValue({ ok: true })
  answerQuestion.mockResolvedValue({ ok: true })
  chatSlotDetail.mockResolvedValue({ messages: [], running: false, has_more: false, total: 0 })
  sendChat.mockReset()
  sendChat.mockResolvedValue({ ok: true, json: () => Promise.resolve({ ok: true }) })
  chatSlotAgent.mockReset()
  createChatSlot.mockResolvedValue({ key: NEW_SLOT, title: NEW_SLOT, messages: 0, running: false })
})

const coldUrl = `/chat?new=1&prefill=${encodeURIComponent(PROMPT)}`
const enter = () => act(async () => { fireEvent.keyDown(composer(), { key: 'Enter' }) })
const dialog = () => screen.queryByRole('dialog')
const footerButton = (name: string) => within(screen.getByRole('dialog')).getAllByRole('button').find(b => b.textContent === name) as HTMLButtonElement
/** Submit is not ready for `EXTERNAL_PREFILL_ARM_MS` after the dialog opens;
 *  wait until it says it is, with room for a loaded runner. */
const SUBMIT_READY_TIMEOUT_MS = 5_000
const waitOutSubmitArm = () => waitFor(() => expect(footerButton('Submit')).not.toHaveAttribute('aria-disabled'), { timeout: SUBMIT_READY_TIMEOUT_MS })

async function openColdLink() {
  const store = await renderAt(coldUrl)
  await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW_SLOT))
  await waitFor(() => expect(composer().value).toBe(PROMPT))
  return store
}

describe('ChatPage: a prompt prefilled by an external link asks before it is sent', { timeout: 20_000 }, () => {
  afterEach(() => { cleanup() })

  it('prefills the composer from the cold link and opens the review dialog on Enter without sending', async () => {
    await openColdLink()
    expect(dialog()).toBeNull()
    await enter()
    const d = await screen.findByRole('dialog')
    expect(d).toHaveAttribute('aria-modal', 'true')
    expect(d).toHaveAccessibleName(i18nT('pages.chatPage.external_prefill_title'))
    expect(within(d).getByText(i18nT('pages.chatPage.external_prefill_body'))).toBeInTheDocument()
    expect(sendChat).not.toHaveBeenCalled()
    expect(composer().value).toBe(PROMPT)
  })

  it('shows the full prompt as read-only plain text above the confirmation copy', async () => {
    await openColdLink()
    const html = `${PROMPT} <b>bold</b> **md** <img src=x onerror=alert(1)>`
    fireEvent.change(composer(), { target: { value: html } })
    await enter()
    const d = await screen.findByRole('dialog')
    const block = within(d).getByTestId('external-prefill-text')
    expect(block.tagName).toBe('PRE')
    expect(block.textContent).toBe(html)
    expect(block.querySelector('b, img')).toBeNull()
    const body = within(d).getByText(i18nT('pages.chatPage.external_prefill_body'))
    expect(block.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('asks before sending text a session link (?sid=&prefill=) put in that session', async () => {
    const link = `/chat?sid=chat-old&prefill=${encodeURIComponent(PROMPT)}`
    window.history.replaceState(null, '', link)
    try {
      const store = await renderAt(link)
      await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-old'))
      await waitFor(() => expect(composer().value).toBe(PROMPT))
      await enter()
      expect(await screen.findByRole('dialog')).toHaveAccessibleName(i18nT('pages.chatPage.external_prefill_title'))
      expect(sendChat).not.toHaveBeenCalled()
    } finally {
      window.history.replaceState(null, '', '/')
    }
  })

  it('opens the dialog from the send button as well', async () => {
    await openColdLink()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /^send/i })) })
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(sendChat).not.toHaveBeenCalled()
  })

  it('starts with focus on Close, so a repeated Enter cannot submit', async () => {
    await openColdLink()
    await enter()
    await screen.findByRole('dialog')
    expect(document.activeElement).toBe(footerButton('Close'))
    expect(sendChat).not.toHaveBeenCalled()
  })

  it('Close and Escape keep the text and the mark and send nothing', async () => {
    await openColdLink()
    await enter()
    await screen.findByRole('dialog')
    await act(async () => { fireEvent.click(footerButton('Close')) })
    await waitFor(() => expect(dialog()).toBeNull())
    expect(composer().value).toBe(PROMPT)
    await enter()
    await screen.findByRole('dialog')
    await act(async () => { fireEvent.keyDown(window, { key: 'Escape' }) })
    await waitFor(() => expect(dialog()).toBeNull())
    await enter()
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(sendChat).not.toHaveBeenCalled()
  })

  it('Submit sends the current text once and ends the mark', async () => {
    await openColdLink()
    await enter()
    await screen.findByRole('dialog')
    await waitOutSubmitArm()
    await act(async () => { fireEvent.click(footerButton('Submit')) })
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
    expect(sendChat.mock.calls[0][0]).toBe(PROMPT)
    await waitFor(() => expect(dialog()).toBeNull())
    // The next message is the person's own and goes out on the first press.
    fireEvent.change(composer(), { target: { value: 'next question' } })
    await enter()
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(2))
    expect(dialog()).toBeNull()
  })

  it('Submit sends what the composer holds after an edit', async () => {
    await openColdLink()
    fireEvent.change(composer(), { target: { value: `${PROMPT} (edited)` } })
    await enter()
    await screen.findByRole('dialog')
    await waitOutSubmitArm()
    await act(async () => { fireEvent.click(footerButton('Submit')) })
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
    expect(sendChat.mock.calls[0][0]).toBe(`${PROMPT} (edited)`)
  })

  it('keeps the mark while the text is edited', async () => {
    await openColdLink()
    fireEvent.change(composer(), { target: { value: `${PROMPT} plus my own words` } })
    await enter()
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(sendChat).not.toHaveBeenCalled()
  })

  it('ends the mark when the composer is emptied', async () => {
    await openColdLink()
    fireEvent.change(composer(), { target: { value: '' } })
    fireEvent.change(composer(), { target: { value: 'my own question' } })
    await enter()
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
    expect(dialog()).toBeNull()
  })

  it('still asks after a reload restores the saved draft of the link chat', async () => {
    await openColdLink()
    // Unmounting saves the draft, as leaving or reloading the page does; the mark is saved with it.
    cleanup()
    expect(JSON.parse(localStorage.getItem(DRAFTS_KEY) ?? '{}')[NEW_SLOT]).toEqual({ text: PROMPT, external: true })
    // A reload starts with nothing in memory and reads the saved draft again.
    __resetExternalPrefillForTests()
    resetDrafts()
    const store = await renderAt(`/chat?sid=${NEW_SLOT}`, undefined, undefined, [], [NEW_SLOT])
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW_SLOT))
    await waitFor(() => expect(composer().value).toBe(PROMPT))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: /^send/i })) })
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(sendChat).not.toHaveBeenCalled()
  })

  it('copies the mark to the replacement session on a memory mode switch and keeps it on the source', () => {
    markExternalPrefill('old-slot')
    const stores = {
      composerSlotRef: { current: 'old-slot' }, inputRef: { current: PROMPT },
      pendingFilesRef: { current: [] }, pasteBlocksRef: { current: [] }, pendingSessionsRef: { current: [] },
      drafts: { current: {} }, fileDrafts: { current: {} }, pasteDrafts: { current: {} }, sessionRefDrafts: { current: {} },
      pickedFileTokens: { current: {} }, saveDrafts: () => {},
    } as DraftCarryStores
    carryComposerDraft(stores, 'old-slot', 'new-slot')
    function Probe({ slot }: { slot: string }) { return <span data-testid={slot}>{String(useExternalPrefill(slot))}</span> }
    render(<><Probe slot="old-slot" /><Probe slot="new-slot" /></>)
    expect(screen.getByTestId('old-slot').textContent).toBe('true')
    expect(screen.getByTestId('new-slot').textContent).toBe('true')
  })
})

describe('ChatPage: text that did not come from an external link sends on the first press', { timeout: 20_000 }, () => {
  afterEach(() => { cleanup() })

  it("a pop-out's hand-off (?sid=&prefillFrom=) seeds that session unmarked", async () => {
    expect(stagePrefillHandoff('handoff-1', PROMPT)).toBe(true)
    const link = `/chat?sid=chat-old&${PREFILL_HANDOFF_PARAM}=handoff-1`
    window.history.replaceState(null, '', link)
    try {
      const store = await renderAt(link)
      await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-old'))
      await waitFor(() => expect(composer().value).toBe(PROMPT))
      expect(window.location.search).not.toContain(PREFILL_HANDOFF_PARAM)
      expect(takePrefillHandoff('handoff-1')).toBeNull()
      await enter()
      await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
      expect(dialog()).toBeNull()
    } finally {
      window.history.replaceState(null, '', '/')
    }
  })

  it('a keyed prefill a main window staged for a pop-out is not marked', async () => {
    sessionStorage.setItem(PREFILL_STORAGE_KEY, JSON.stringify({ slotKey: 'chat-old', prompt: PROMPT, ts: NOW }))
    const store = await renderAt('/chat?sid=chat-old')
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-old'))
    await waitFor(() => expect(composer().value).toBe(PROMPT))
    await enter()
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
    expect(dialog()).toBeNull()
  })

  it('an App SDK openChat draft is not marked', async () => {
    ;(window as Window & { __mc_chat_launch?: unknown }).__mc_chat_launch = { message: PROMPT, memoryMode: 'persistent', ts: NOW }
    const store = await renderAt('/chat?new=1')
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe(NEW_SLOT))
    await waitFor(() => expect(composer().value).toBe(PROMPT))
    await enter()
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
    expect(dialog()).toBeNull()
  })

  it('a pendingInput seed (command bar, Chat about this file) is not marked', async () => {
    const store = await renderAt('/chat?sid=chat-old')
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('chat-old'))
    await act(async () => { store.dispatch(setPendingInput(PROMPT)) })
    await waitFor(() => expect(composer().value).toBe(PROMPT))
    await enter()
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
    expect(dialog()).toBeNull()
  })

  it('an expired cold-link seed is dropped, never marked', async () => {
    sessionStorage.setItem(PREFILL_STORAGE_KEY, JSON.stringify({ slotKey: 'chat-old', prompt: PROMPT, ts: NOW - 60_000, external: true }))
    await renderAt('/chat?sid=chat-old')
    await waitFor(() => expect(sessionStorage.getItem(PREFILL_STORAGE_KEY)).toBeNull())
    expect(composer().value).toBe('')
    fireEvent.change(composer(), { target: { value: 'typed' } })
    await enter()
    await waitFor(() => expect(sendChat).toHaveBeenCalledTimes(1))
    expect(dialog()).toBeNull()
  })
})

describe('externalPrefill staging and queries', () => {
  beforeEach(() => { __resetExternalPrefillForTests() })

  it('reports whether a session is marked', () => {
    expect(isExternalPrefill('a')).toBe(false)
    expect(isExternalPrefill(null)).toBe(false)
    markExternalPrefill('a')
    expect(isExternalPrefill('a')).toBe(true)
  })

  it('hands the in-memory fallback text its mark once, and only for that text', () => {
    stageExternalPendingInput(PROMPT)
    expect(takeExternalPendingInput('other text')).toBe(false)
    expect(takeExternalPendingInput(PROMPT)).toBe(true)
    expect(takeExternalPendingInput(PROMPT)).toBe(false)
  })
})

describe('ChatPage: the in-memory fallback still asks before sending', { timeout: 20_000 }, () => {
  afterEach(() => { cleanup() })

  it('marks the chat that receives the text when storage refuses the staged prefill', async () => {
    const setItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === PREFILL_STORAGE_KEY) throw new DOMException('full', 'QuotaExceededError')
      return setItem.call(this, key, value)
    })
    await renderAt(coldUrl)
    await waitFor(() => expect(composer().value).toBe(PROMPT))
    await enter()
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(sendChat).not.toHaveBeenCalled()
  })
})

describe('ChatPage: the fallback never auto-sends link text', { timeout: 20_000 }, () => {
  afterEach(() => { cleanup() })

  it('keeps the text in the guarded composer even when the link says autoSend=1', async () => {
    const setItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (key === PREFILL_STORAGE_KEY) throw new DOMException('full', 'QuotaExceededError')
      return setItem.call(this, key, value)
    })
    await renderAt(`${coldUrl}&autoSend=1`)
    await waitFor(() => expect(composer().value).toBe(PROMPT))
    expect(sendChat).not.toHaveBeenCalled()
    await enter()
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(sendChat).not.toHaveBeenCalled()
  })
})

describe('useExternalPrefillReviewDialog', () => {
  afterEach(() => { cleanup() })

  it('runs the held send it was handed (a steer with its options) on Submit, and ends the mark', async () => {
    markExternalPrefill('slot-1')
    const steer = vi.fn((_opts: { auto: boolean }) => true)
    function Harness() {
      const reviewDialog = useExternalPrefillReviewDialog('slot-1')
      const press = () => { if (passExternalPrefillReview(['slot-1'], () => steer({ auto: true }))) steer({ auto: true }) }
      return <><button onClick={press}>press steer</button>{reviewDialog}</>
    }
    render(<Harness />)
    await act(async () => { fireEvent.click(screen.getByText('press steer')) })
    expect(steer).not.toHaveBeenCalled()
    await waitOutSubmitArm()
    await act(async () => { fireEvent.click(footerButton('Submit')) })
    await waitFor(() => expect(steer).toHaveBeenCalledWith({ auto: true }))
    expect(steer).toHaveBeenCalledTimes(1)
    expect(isExternalPrefill('slot-1')).toBe(false)
  })

  it('refuses a marked send when no dialog is mounted to ask', () => {
    markExternalPrefill('slot-1')
    const run = vi.fn()
    expect(passExternalPrefillReview([null, 'slot-1'], run)).toBe(false)
    expect(run).not.toHaveBeenCalled()
    expect(passExternalPrefillReview(['slot-2'], run)).toBe(true)
  })

  it.each([
    ['the other page mounted first', ['other', 'chat']],
    ['the other page mounted last', ['chat', 'other']],
  ])('still asks on the chat page when a second chat page unmounts (%s)', (_name, order) => {
    markExternalPrefill('slot-1')
    function Dialog({ slot }: { slot: string }) { return <>{useExternalPrefillReviewDialog(slot)}</> }
    const pages: Record<string, ReturnType<typeof render>> = {}
    for (const name of order) pages[name] = render(<Dialog slot={name === 'chat' ? 'slot-1' : 'slot-9'} />)
    pages.other.unmount()
    const run = vi.fn()
    let passed = true
    act(() => { passed = passExternalPrefillReview(['slot-1'], run, 'held text') })
    expect(passed).toBe(false)
    expect(run).not.toHaveBeenCalled()
    expect(within(screen.getByRole('dialog')).getByText('held text')).toBeInTheDocument()
  })

  it.each([
    ['the other page mounted first', ['other', 'chat']],
    ['the other page mounted last', ['chat', 'other']],
  ])('opens the dialog of the page showing the marked slot while a page showing another slot stays mounted (%s)', (_name, order) => {
    markExternalPrefill('slot-1')
    function Dialog({ slot }: { slot: string }) { return <>{useExternalPrefillReviewDialog(slot)}</> }
    for (const name of order) render(<Dialog slot={name === 'chat' ? 'slot-1' : 'slot-9'} />)
    const run = vi.fn()
    let passed = true
    act(() => { passed = passExternalPrefillReview(['slot-1'], run, 'held text') })
    expect(passed).toBe(false)
    expect(run).not.toHaveBeenCalled()
    expect(within(screen.getByRole('dialog')).getByText('held text')).toBeInTheDocument()
  })
})

describe('useExternalPrefillReviewDialog: Submit is not ready right after the dialog comes up', () => {
  afterEach(() => { cleanup() })

  const send = vi.fn()
  function Harness({ slot }: { slot: string }) {
    const reviewDialog = useExternalPrefillReviewDialog(slot)
    const press = () => { if (passExternalPrefillReview([slot], () => send())) send() }
    return <><button onClick={press}>press send</button>{reviewDialog}</>
  }
  const submit = () => act(() => { fireEvent.click(footerButton('Submit')) })
  const wait = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

  beforeEach(() => { send.mockReset(); markExternalPrefill('slot-1') })

  it('ignores Submit until the delay has passed, then sends once', () => {
    vi.useFakeTimers()
    try {
      render(<Harness slot="slot-1" />)
      act(() => { fireEvent.click(screen.getByText('press send')) })
      submit()
      wait(100)
      expect(footerButton('Submit')).toHaveAttribute('aria-disabled', 'true')
      submit()
      expect(send).not.toHaveBeenCalled()
      wait(EXTERNAL_PREFILL_ARM_MS)
      expect(footerButton('Submit')).not.toHaveAttribute('aria-disabled')
      submit()
      expect(send).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('asks again, with a new delay, when the text changed under the open dialog', () => {
    vi.useFakeTimers()
    try {
      let text = 'reviewed text'
      const run = vi.fn()
      function Live() {
        const reviewDialog = useExternalPrefillReviewDialog('slot-1')
        const press = () => { if (passExternalPrefillReview(['slot-1'], press, text)) run(text) }
        return <><button onClick={press}>press live</button>{reviewDialog}</>
      }
      render(<Live />)
      act(() => { fireEvent.click(screen.getByText('press live')) })
      wait(EXTERNAL_PREFILL_ARM_MS)
      // Dictation or a widget adds words while the dialog shows the old text.
      text = 'reviewed text plus words nobody saw'
      submit()
      expect(run).not.toHaveBeenCalled()
      expect(within(screen.getByRole('dialog')).getByText(text)).toBeInTheDocument()
      expect(footerButton('Submit')).toHaveAttribute('aria-disabled', 'true')
      wait(EXTERNAL_PREFILL_ARM_MS)
      submit()
      expect(run).toHaveBeenCalledTimes(1)
      expect(run).toHaveBeenCalledWith(text)
    } finally {
      vi.useRealTimers()
    }
  })

  it('starts the delay again when the window comes back to the front', () => {
    vi.useFakeTimers()
    try {
      render(<Harness slot="slot-1" />)
      act(() => { fireEvent.click(screen.getByText('press send')) })
      wait(EXTERNAL_PREFILL_ARM_MS)
      act(() => { fireEvent.blur(window); fireEvent.focus(window) })
      submit()
      expect(send).not.toHaveBeenCalled()
      wait(EXTERNAL_PREFILL_ARM_MS)
      submit()
      expect(send).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('starts the delay again when the dialog comes back on return to the session', async () => {
    vi.useFakeTimers()
    try {
      const { rerender } = render(<Harness slot="slot-1" />)
      act(() => { fireEvent.click(screen.getByText('press send')) })
      wait(EXTERNAL_PREFILL_ARM_MS)
      rerender(<Harness slot="slot-2" />)
      // The dialog leaves through its exit animation, which runs on real frames.
      vi.useRealTimers()
      await waitFor(() => expect(dialog()).toBeNull())
      vi.useFakeTimers()
      rerender(<Harness slot="slot-1" />)
      submit()
      expect(send).not.toHaveBeenCalled()
      wait(EXTERNAL_PREFILL_ARM_MS)
      submit()
      expect(send).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })
})
