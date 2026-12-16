/**
 * A prompt that an external `/chat?new=1&prefill=` link put in the composer is sent
 * only after the person confirms it in a dialog. Every other way text reaches the
 * composer (a session link's prefill, the App SDK, the command bar's pendingInput)
 * sends on the first press, as before.
 */
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import { useState, type ReactNode } from 'react'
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
import { PREFILL_STORAGE_KEY } from '../utils/navIntent'
import { __resetForTests as resetDrafts } from '../utils/chatDrafts'
import { __resetForTests as resetPasteDrafts } from '../utils/chatPasteDrafts'
import { __resetSessionRefDraftsForTests as resetSessionRefs } from '../utils/chatSessionRefDrafts'
import { __resetExternalPrefillForTests, markExternalPrefill, useExternalPrefill, isExternalPrefill, passExternalPrefillReview, stageExternalPendingInput, takeExternalPendingInput } from '../utils/externalPrefill'
import { carryComposerDraft, type DraftCarryStores } from '../pages/chat/composerDraftCarry'
import { i18nT } from '../i18n/t'
import { useExternalPrefillReviewDialog } from '../pages/chat/page/externalPrefillGate'
import { CONFIRM_DEAD_TIME_MS } from '../components/useOverLimitSendConfirm'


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
function makeStore(targetTitle?: string, activeSlot: string | null = null, middleware: Middleware[] = []) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    middleware: getDefault => getDefault().concat(middleware),
    preloadedState: {
      dashboard: {
        status: null, connected: true, slotsLoaded: true,
        slots: [
          { key: 'chat-other', title: targetTitle, messages: 2, running: false, mode: '', pending_approval: false, waiting_for_input: false },
          { key: 'chat-old', messages: 3, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined },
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

async function renderAt(route: string, targetTitle?: string, activeSlot?: string, middleware?: Middleware[]) {
  const store = makeStore(targetTitle, activeSlot, middleware)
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

/** Clicks Submit as a person would once the dialog's arm delay has passed. */
async function submitPastArmDelay() {
  const realNow = Date.now.bind(Date) // flake-ok: shifted by a fixed offset; only the gap past the arm time matters
  vi.spyOn(Date, 'now').mockImplementation(() => realNow() + CONFIRM_DEAD_TIME_MS)
  await act(async () => { fireEvent.click(footerButton('Submit')) })
}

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
    await submitPastArmDelay()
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
    await submitPastArmDelay()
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

  it('?sid=&prefill= is not marked', async () => {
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
    await submitPastArmDelay()
    await waitFor(() => expect(steer).toHaveBeenCalledWith({ auto: true }))
    expect(steer).toHaveBeenCalledTimes(1)
    expect(isExternalPrefill('slot-1')).toBe(false)
  })

  it('ignores Submit until the arm delay has passed since the dialog opened or the window regained focus', async () => {
    markExternalPrefill('slot-1')
    const run = vi.fn(() => true)
    const clock = vi.spyOn(Date, 'now').mockReturnValue(1_000)
    function Harness() {
      const reviewDialog = useExternalPrefillReviewDialog('slot-1')
      const press = () => { if (passExternalPrefillReview(['slot-1'], run)) run() }
      return <><button onClick={press}>press send</button>{reviewDialog}</>
    }
    render(<Harness />)
    await act(async () => { fireEvent.click(screen.getByText('press send')) })
    await act(async () => { fireEvent.click(footerButton('Submit')) })
    clock.mockReturnValue(1_000 + CONFIRM_DEAD_TIME_MS - 1)
    await act(async () => { fireEvent.click(footerButton('Submit')) })
    expect(run).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    // Coming back to the window starts the delay again.
    await act(async () => { window.dispatchEvent(new Event('focus')) })
    clock.mockReturnValue(1_000 + 2 * CONFIRM_DEAD_TIME_MS - 2)
    await act(async () => { fireEvent.click(footerButton('Submit')) })
    expect(run).not.toHaveBeenCalled()

    clock.mockReturnValue(1_000 + 2 * CONFIRM_DEAD_TIME_MS - 1)
    await act(async () => { fireEvent.click(footerButton('Submit')) })
    await waitFor(() => expect(run).toHaveBeenCalledTimes(1))
    expect(isExternalPrefill('slot-1')).toBe(false)
  })

  it('restarts the arm delay when a held dialog comes back after a session switch', async () => {
    markExternalPrefill('slot-1')
    const run = vi.fn(() => true)
    const clock = vi.spyOn(Date, 'now').mockReturnValue(1_000)
    function Harness() {
      const [slot, setSlot] = useState('slot-1')
      const reviewDialog = useExternalPrefillReviewDialog(slot)
      const press = () => { if (passExternalPrefillReview(['slot-1'], run)) run() }
      return <><button onClick={press}>press send</button><button onClick={() => setSlot(s => (s === 'slot-1' ? 'slot-2' : 'slot-1'))}>switch</button>{reviewDialog}</>
    }
    render(<Harness />)
    await act(async () => { fireEvent.click(screen.getByText('press send')) })
    await act(async () => { fireEvent.click(screen.getByText('switch')) })
    await waitFor(() => expect(dialog()).toBeNull())
    // Long after the first open, the person returns; the dialog shows again.
    clock.mockReturnValue(1_000 + 10 * CONFIRM_DEAD_TIME_MS)
    await act(async () => { fireEvent.click(screen.getByText('switch')) })
    await act(async () => { fireEvent.click(footerButton('Submit')) })
    expect(run).not.toHaveBeenCalled()
    clock.mockReturnValue(1_000 + 11 * CONFIRM_DEAD_TIME_MS)
    await act(async () => { fireEvent.click(footerButton('Submit')) })
    await waitFor(() => expect(run).toHaveBeenCalledTimes(1))
  })

  it('keeps the page dialog when a second chat panel mounts beside it and unmounts', async () => {
    markExternalPrefill('slot-1')
    const run = vi.fn(() => true)
    function Panel() { return <>{useExternalPrefillReviewDialog('slot-2')}</> }
    function Harness({ panel }: { panel: boolean }) {
      const reviewDialog = useExternalPrefillReviewDialog('slot-1')
      const press = () => { if (passExternalPrefillReview(['slot-1'], run)) run() }
      return <><button onClick={press}>press send</button>{reviewDialog}{panel && <Panel />}</>
    }
    const { rerender } = render(<Harness panel />)
    rerender(<Harness panel={false} />)
    await act(async () => { fireEvent.click(screen.getByText('press send')) })
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
    expect(run).not.toHaveBeenCalled()
  })

  it('refuses a marked send when no dialog is mounted to ask', () => {
    markExternalPrefill('slot-1')
    const run = vi.fn()
    expect(passExternalPrefillReview([null, 'slot-1'], run)).toBe(false)
    expect(run).not.toHaveBeenCalled()
    expect(passExternalPrefillReview(['slot-2'], run)).toBe(true)
  })
})
