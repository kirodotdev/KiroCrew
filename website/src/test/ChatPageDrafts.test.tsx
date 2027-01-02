import { readdirSync, readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { store as appStore, type RootState } from '../store'
import type { ChatMessage } from '../types'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { setActiveSlot, setSlotRunning, switchSlot, createSlot, PENDING_OPEN_LEASE_MS } from '../store/chatSlice'
import dashboardReducer, { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import {
  consumeChatHandoff,
  handoffToChat,
  installSoftNavigate,
  sendErrorToChat,
  __resetNavSeamForTests,
} from '../utils/errorReport'
import { PREFILL_STORAGE_KEY, writePrefill } from '../utils/navIntent'
import { __resetSteerTakeBacksForTests } from '../hooks/useSteerRetract'
import { api } from '../api/client'
import { DRAFTS_KEY, __resetForTests as resetDrafts } from '../utils/chatDrafts'
import { addStashEntry, loadPromptStash, makeStashEntry } from '../utils/promptStash'
import { captureMockDefaults } from './mockDefaults'

const restoreApiDefaults = captureMockDefaults(api)

vi.mock('react-virtuoso', () => ({
  Virtuoso: ({ data, itemContent }: { data?: unknown[]; itemContent: (index: number, item: unknown) => ReactNode }) => (
    <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div>
  ),
}))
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
    retractSteer: vi.fn().mockResolvedValue({ ok: true, pending: true }),
    createChatSlot: vi.fn().mockResolvedValue({ key: 'new-slot', title: 'new-slot', messages: 0, running: false }),
    setSlotColor: vi.fn().mockResolvedValue({ ok: true }),
    setSlotFolder: vi.fn().mockResolvedValue({ ok: true }),
    chatSlotProject: vi.fn().mockResolvedValue({ ok: true }),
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

function makeStore(
  activeSlot: string,
  slots: { key: string; mode?: string }[],
  slotMessages: Record<string, ChatMessage[]> = {},
  slotRun: Record<string, unknown> = {},
) {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        // connected: true is required for any test that exercises ChatPage.send().
        // send() has a defense-in-depth `if (!connected) return` at its top
        // (covers all 5 call sites: keyboard, follow-up option, reconnect
        // auto-send, widget event, question card). Tests that submit a draft and
        // assert on api.sendChat must opt in explicitly here — dashboardSlice
        // initial state defaults connected to false, which is also the value
        // during a fresh page load before the WS handshake.
        status: null, connected: true, slots: slots.map(s => ({ key: s.key, messages: 1, running: false, mode: s.mode || '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })),
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot, messages: [{ role: 'assistant', content: 'hi', cls: '' }],
        slotRunning: false, slotStopping: false, slotState: 'idle',
        history: [], historyHasMore: false, pendingInput: null,
        subagents: {}, toolLog: [], activityOpen: false, activityTab: 'tools',
        slotHasMore: false, slotOldestIndex: 0, loadingOlder: false,
        slotStatusDetail: {}, slotContextPct: {}, slotActivity: {}, slotHistory: [],
        historyOffset: 0, _wsChunkedDuringFetch: false,
        slotMessages, slotLoading: false, slotRun,
      } as unknown as RootState['chat'],
      notifications: { items: [] } as unknown as RootState['notifications'],
    },
  })
}

async function renderPage(store: ReturnType<typeof makeStore>, mode?: string) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  let result: ReturnType<typeof render>
  await act(async () => {
    result = render(
      <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter><ChatPage mode={mode} /></MemoryRouter>
        </ThemeProvider>
      </Provider>
      </QueryClientProvider>,
    )
  })
  return result!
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

async function renderAndWaitForInput(store: ReturnType<typeof makeStore>, mode?: string) {
  const result = await renderPage(store, mode)
  await waitFor(() => expect(screen.getByLabelText('Message input')).toBeTruthy())
  await act(async () => { await loadLazyParts() })
  return result
}

const messageInput = () => screen.getByLabelText('Message input') as HTMLTextAreaElement
// Anchored to the real clock: the drafts store prunes by a real-clock TTL, so a
// fixed calendar date here expires every draft it stamps once that date is
// older than the TTL.
const TAKE_BACK_NOW = Date.now() // flake-ok: read once, then pinned with vi.spyOn(Date, 'now') in primeEditedSteerTakeBack
const SLOT_A_FILE = '/tmp/a.txt'
const SLOT_B_FILE = '/tmp/b.txt'
const RESTORED_FILE = '/tmp/steer.txt'

function primeEditedSteerTakeBack() {
  vi.spyOn(Date, 'now').mockReturnValue(TAKE_BACK_NOW)
  localStorage.setItem('mc-steer-take-backs', JSON.stringify({
    'slot-b': {
      slot: 'slot-b', mid: 'm-9', action: 'edit',
      content: `steer text\n[attached_file 1] ${RESTORED_FILE}`,
      meta: { files: [RESTORED_FILE] }, observedRunning: true, requestFailed: false,
    },
  }))
  localStorage.setItem('mc-steer-take-backs-ts', JSON.stringify({ 'slot-b': TAKE_BACK_NOW }))
}

const steerRow = (steerState: string): ChatMessage => ({
  role: 'user',
  content: steerState === 'retracted' ? '' : 'steer text',
  cls: '',
  meta: {
    mid: 'm-9', steer: true, steerState,
    ...(steerState === 'retracted' ? { steerRetractAction: 'edit' } : {}),
  },
})

const slotBMessages = (steerState: string): ChatMessage[] => [
  { role: 'user', content: 'first', cls: '', meta: { mid: 'm-1' } },
  { role: 'assistant', content: 'working', cls: '' },
  steerRow(steerState),
]

beforeEach(() => {
  vi.clearAllMocks()
  restoreApiDefaults()
  sessionStorage.clear()
  localStorage.clear()
  __resetNavSeamForTests()
  __resetSteerTakeBacksForTests()
  // The drafts store keeps its TTL stamps in module memory, so a stamp written
  // under one test's mocked clock would otherwise prune the next test's draft.
  resetDrafts()
  vi.mocked(api.chatSlotDetail).mockReset().mockResolvedValue({
    messages: [{ role: 'assistant', content: 'hi', cls: '' }],
    running: false, has_more: false, total: 1,
  })
  vi.mocked(api.retractSteer).mockReset().mockResolvedValue({ ok: true, pending: true })
  installSoftNavigate(() => {})
})

afterEach(() => {
  __resetNavSeamForTests()
  vi.restoreAllMocks()
})

describe('ChatPage error handoff', { timeout: 15_000 }, () => {
  it('opens a staged hard-reload handoff in a fresh seeded session', async () => {
    const prompt = 'Diagnose the browser installation failure'
    localStorage.setItem('mc-chat-drafts', JSON.stringify({ 'slot-a': 'keep this draft' }))
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    const originalMessages = store.getState().chat.messages
    handoffToChat(prompt)

    await renderAndWaitForInput(store)

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-slot'))
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    await waitFor(() => {
      expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe(prompt)
    })
    // The seed raises the prefill hint: it is what lifts the composer to the
    // prefill height cap and says the box was pre-filled. Without it a 13-line
    // error report sat in the ~6-line typing box, showing only its tail.
    // The composer text is an external store and can commit before the hint's
    // state update, so the hint is awaited on its own.
    expect(await screen.findByText(/Prompt pre-filled/)).toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')['slot-a']).toBe('keep this draft')
    expect(store.getState().chat.slotMessages['slot-a']).toEqual(originalMessages)
  })

  it('opens an already-mounted handoff in a fresh session without changing the current draft', async () => {
    const prompt = 'Diagnose the failed PR action'
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'question in progress' } })

    act(() => { sendErrorToChat(prompt) })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-slot'))
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    await waitFor(() => {
      expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe(prompt)
    })
    // Same hint on the in-chat path (an error surface inside chat hands off
    // with no route change). Awaited for the same reason as above.
    expect(await screen.findByText(/Prompt pre-filled/)).toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')['slot-a']).toBe('question in progress')
  })

  it('re-stages a failed handoff without retrying against the mounted subscriber', async () => {
    const prompt = 'Diagnose the persistent session creation failure'
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    vi.mocked(api.createChatSlot).mockRejectedValueOnce(new Error('gateway unavailable'))

    act(() => { sendErrorToChat(prompt) })

    await waitFor(() => {
      expect(store.getState().notifications.items).toEqual([
        expect.objectContaining({
          kind: 'agent',
          priority: 'critical',
          body: expect.stringContaining('Your message was restored'),
        }),
      ])
    })
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    expect(store.getState().chat.activeSlot).toBe('slot-a')
    expect(consumeChatHandoff()).toBe(prompt)
  })

  it('re-stages the full FIFO when keyed prefill persistence fails', async () => {
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    vi.mocked(api.createChatSlot).mockResolvedValueOnce({
      key: 'unseeded-slot', title: 'unseeded-slot', messages: 0, running: false,
    })
    const originalSetItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key, value) {
      if (this === sessionStorage && key === PREFILL_STORAGE_KEY) {
        throw new DOMException('quota exceeded', 'QuotaExceededError')
      }
      return originalSetItem.call(this, key, value)
    })

    act(() => {
      sendErrorToChat('failed prefill diagnostic')
      sendErrorToChat('queued successor')
    })

    await waitFor(() => expect(store.getState().notifications.items).toHaveLength(1))
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    expect(store.getState().chat.activeSlot).toBe('slot-a')
    expect(sessionStorage.getItem(PREFILL_STORAGE_KEY)).toBeNull()
    expect(consumeChatHandoff()).toBe('failed prefill diagnostic')
    expect(consumeChatHandoff()).toBe('queued successor')
    expect(consumeChatHandoff()).toBeNull()
  })

  it('opens rapid handoffs sequentially and keeps each prompt with its fresh slot', async () => {
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    vi.mocked(api.createChatSlot)
      .mockResolvedValueOnce({ key: 'error-one', title: 'error-one', messages: 0, running: false })
      .mockResolvedValueOnce({ key: 'error-two', title: 'error-two', messages: 0, running: false })

    act(() => {
      sendErrorToChat('first diagnostic')
      sendErrorToChat('second diagnostic')
    })

    // The second handoff is not processed until the first has finished its
    // seed confirmation: `processErrorHandoffs` polls up to 300 x 10ms for the
    // composer to take the prompt (or the slot to move on), and only then
    // schedules the next item on a 0ms timer. That is up to ~3s of legitimate
    // internal waiting before `createChatSlot` can be called a second time, so
    // `waitFor`'s 1000ms default was asserting on a moment the code had not
    // reached yet. The widened ceilings name that boundary; nothing sleeps.
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(2), { timeout: 5000 })
    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('error-two'), { timeout: 5000 })
    await waitFor(() => {
      expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('second diagnostic')
    }, { timeout: 5000 })
    await waitFor(() => {
      const drafts = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
      expect(drafts['error-one']).toBe('first diagnostic')
    }, { timeout: 5000 })
    expect(consumeChatHandoff()).toBeNull()
  })

  it('does not overwrite edits typed while the fresh slot detail is loading', async () => {
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    let resolveDetail!: (detail: Awaited<ReturnType<typeof api.chatSlotDetail>>) => void
    const pendingDetail = new Promise<Awaited<ReturnType<typeof api.chatSlotDetail>>>(resolve => {
      resolveDetail = resolve
    })
    vi.mocked(api.createChatSlot).mockResolvedValueOnce({
      key: 'slow-error-slot', title: 'slow-error-slot', messages: 0, running: false,
    })
    vi.mocked(api.chatSlotDetail).mockImplementationOnce(() => pendingDetail)

    act(() => { sendErrorToChat('original diagnostic') })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('slow-error-slot'))
    await waitFor(() => {
      expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('original diagnostic')
    })
    fireEvent.change(screen.getByLabelText('Message input'), {
      target: { value: 'original diagnostic with user edits' },
    })

    await act(async () => {
      resolveDetail({ messages: [], running: false, has_more: false, total: 0 })
      await pendingDetail
    })

    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value)
      .toBe('original diagnostic with user edits')
  })

  it('re-stages the full FIFO after the first create failure and stops processing', async () => {
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    let rejectFirst!: (reason?: unknown) => void
    const firstCreate = new Promise<Awaited<ReturnType<typeof api.createChatSlot>>>((_, reject) => {
      rejectFirst = reject
    })
    vi.mocked(api.createChatSlot).mockImplementationOnce(() => firstCreate)

    act(() => {
      sendErrorToChat('first diagnostic')
      sendErrorToChat('second diagnostic')
    })

    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(1))
    await act(async () => {
      rejectFirst(new Error('first gateway failure'))
      await firstCreate.catch(() => undefined)
    })
    await waitFor(() => expect(store.getState().notifications.items).toHaveLength(1))
    // The successor stays behind the failed head in one ingress FIFO, and the
    // mounted processor does not immediately retry either item.
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    expect(consumeChatHandoff()).toBe('first diagnostic')
    expect(consumeChatHandoff()).toBe('second diagnostic')
    expect(consumeChatHandoff()).toBeNull()
  })

  it('prevents an unmounted processor from clearing a remounted FIFO or stealing focus', async () => {
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    const firstPage = await renderAndWaitForInput(store)
    let resolveAbandoned!: (slot: Awaited<ReturnType<typeof api.createChatSlot>>) => void
    const abandonedCreate = new Promise<Awaited<ReturnType<typeof api.createChatSlot>>>(resolve => {
      resolveAbandoned = resolve
    })
    vi.mocked(api.createChatSlot).mockImplementationOnce(() => abandonedCreate)

    act(() => {
      sendErrorToChat('active diagnostic')
      sendErrorToChat('queued diagnostic')
    })
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(1))

    firstPage.unmount()

    let resolveReplacement!: (slot: Awaited<ReturnType<typeof api.createChatSlot>>) => void
    const replacementCreate = new Promise<Awaited<ReturnType<typeof api.createChatSlot>>>(resolve => {
      resolveReplacement = resolve
    })
    vi.mocked(api.createChatSlot).mockImplementationOnce(() => replacementCreate)
    const replacementPage = await renderAndWaitForInput(store)
    await waitFor(() => expect(api.createChatSlot).toHaveBeenCalledTimes(2))

    await act(async () => {
      resolveAbandoned({ key: 'abandoned-slot', title: 'abandoned-slot', messages: 0, running: false })
      await abandonedCreate
    })

    // The stale processor neither switches the live view nor erases the newer
    // component's active + queued crash snapshot.
    expect(store.getState().chat.activeSlot).toBe('slot-a')
    expect(JSON.parse(sessionStorage.getItem('kirocrew_error_handoff_claimed') || '[]'))
      .toEqual([{ prompt: 'active diagnostic' }, { prompt: 'queued diagnostic' }])

    replacementPage.unmount()
    expect(consumeChatHandoff()).toBe('active diagnostic')
    expect(consumeChatHandoff()).toBe('queued diagnostic')
    expect(consumeChatHandoff()).toBeNull()

    await act(async () => {
      resolveReplacement({ key: 'replacement-slot', title: 'replacement-slot', messages: 0, running: false })
      await replacementCreate
    })
    expect(store.getState().chat.activeSlot).toBe('slot-a')
  })

  it('re-stages locally claimed handoffs if ChatPage unmounts before reconnect', async () => {
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    store.dispatch(sseDisconnected())
    handoffToChat('first disconnected diagnostic')
    handoffToChat('second disconnected diagnostic')

    const page = await renderAndWaitForInput(store)
    expect(consumeChatHandoff()).toBeNull()

    page.unmount()

    expect(consumeChatHandoff()).toBe('first disconnected diagnostic')
    expect(consumeChatHandoff()).toBe('second disconnected diagnostic')
    expect(consumeChatHandoff()).toBeNull()
  })

  it('claims a disconnected handoff before its storage TTL and opens it after reconnect', async () => {
    const prompt = 'Diagnose a gateway connection failure'
    const now = Date.now()
    const nowSpy = vi.spyOn(Date, 'now').mockReturnValue(now)
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    store.dispatch(sseDisconnected())
    handoffToChat(prompt)

    await renderAndWaitForInput(store)

    expect(api.createChatSlot).not.toHaveBeenCalled()
    // Claimed into ChatPage's local FIFO: it is no longer aging in storage.
    expect(consumeChatHandoff()).toBeNull()
    nowSpy.mockReturnValue(now + 10 * 60_000)

    act(() => { store.dispatch(sseConnected()) })

    await waitFor(() => expect(store.getState().chat.activeSlot).toBe('new-slot'))
    expect(api.createChatSlot).toHaveBeenCalledTimes(1)
    await waitFor(() => {
      expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe(prompt)
    })
  })
})

// the per-slot draft fix relies on a load-bearing effect ORDER --
// ALL THREE per-composer persist effects (text, files, pastes) must be declared
// before the effect that advances composerSlotRef.current. React runs effects
// in declaration order, so if the advance ran first a persist effect batched
// with a slot switch would see the already-advanced ref and smear the outgoing
// slot's value onto the incoming one. A behavioral test can't reach this (RTL
// flushes effects between a keystroke and a dispatch, so the two never share a
// commit); this static source-order assertion does, and goes red the instant
// someone reorders the effects or moves the advance up. All three persist
// writes are asserted (not just text) because the advance now guards all three.
describe('ChatPage composerSlotRef effect ordering', () => {
  // ChatPage composes owners under pages/chat/page/ (and its useChatPage* siblings),
  // so the pins read the page and those owners; `skip` drops an owner a test reads alone.
  const pageAndOwners = (here: string, skip: readonly string[] = []): string => {
    const pagesDir = resolve(here, '../pages')
    const ownerDir = resolve(pagesDir, 'chat/page')
    const read = (dir: string, name: RegExp) => readdirSync(dir)
      .filter(f => name.test(f) && !/\.test\./.test(f) && !skip.includes(f)).sort()
      .map(f => readFileSync(resolve(dir, f), 'utf8'))
    return [readFileSync(resolve(pagesDir, 'ChatPage.tsx'), 'utf8'), ...read(ownerDir, /\.tsx?$/), ...read(pagesDir, /^useChatPage.*\.tsx?$/)].join('\n')
  }
  it('declares all three composer-persist effects before advancing composerSlotRef', () => {
    // Deliberately brittle: this matches exact code substrings from ChatPage.tsx
    // and its draft owner (pages/chat/page/composerDrafts.ts) to lock a
    // load-bearing effect-declaration order. An innocuous rename/reformat will
    // trip it. The fix is to UPDATE the substrings below to the new form, never
    // to delete the guard (the ordering invariant it protects is real).
    const here = dirname(fileURLToPath(import.meta.url))
    // composerDrafts.ts defines both hooks and holds the one advance, so it is read alone as `owner`.
    const src = pageAndOwners(here, ['composerDrafts.ts'])
    const owner = readFileSync(resolve(here, '../pages/chat/page/composerDrafts.ts'), 'utf8')
    // The text draft persists from `onComposerDraftCommit`, which the
    // `ComposerDraftSync` CHILD calls from its effect: a child's effects run
    // before its parent's in the same commit, so the text write lands ahead
    // of the advance whatever the declaration order. The declaration-order
    // check still applies to the file, paste and session-ref effects below.
    expect(src, 'ComposerDraftSync must stay a child of the page').toContain('<ComposerDraftSync store={composerDraft}')
    // The page runs the slot-change restore, then the persistence hook that
    // ends with the advance; the advance itself lives only in that hook.
    const lifecycleCall = src.indexOf('useComposerDraftLifecycle({')
    const persistCall = src.indexOf('useStagedDraftPersistence({')
    expect(lifecycleCall, 'the draft lifecycle hook call not found').toBeGreaterThan(-1)
    expect(persistCall, 'the staged persistence hook must be called AFTER the draft lifecycle hook').toBeGreaterThan(lifecycleCall)
    expect(src, 'the page must not advance composerSlotRef itself').not.toContain('composerSlotRef.current = activeSlot')
    expect(owner.split('composerSlotRef.current = activeSlot').length - 1, 'exactly one composerSlotRef advance').toBe(1)
    const persistStart = owner.indexOf('export function useStagedDraftPersistence(')
    expect(persistStart, 'useStagedDraftPersistence not found').toBeGreaterThan(-1)
    const persist = owner.slice(persistStart)
    const textIdx = owner.indexOf('setDraft(drafts.current, s, text)')
    const fileIdx = persist.indexOf('setFileDraft(fileDrafts.current, s, pendingFiles)')
    const pasteIdx = persist.indexOf('setPasteDraft(pasteDrafts.current, s, pasteBlocks)')
    const refsIdx = persist.indexOf('setSessionRefDraft(sessionRefDrafts.current, s, pendingSessions)')
    const advanceIdx = persist.indexOf('composerSlotRef.current = activeSlot')
    expect(textIdx, 'text-persist (setDraft off composerSlotRef) not found').toBeGreaterThan(-1)
    expect(textIdx, 'the text-persist sink belongs to the lifecycle hook, ahead of the persistence hook').toBeLessThan(persistStart)
    expect(fileIdx, 'file-persist effect (setFileDraft off composerSlotRef) not found').toBeGreaterThan(-1)
    expect(pasteIdx, 'paste-persist effect (setPasteDraft off composerSlotRef) not found').toBeGreaterThan(-1)
    expect(refsIdx, 'session-ref-persist effect (setSessionRefDraft off composerSlotRef) not found').toBeGreaterThan(-1)
    expect(advanceIdx, 'composerSlotRef advance not found').toBeGreaterThan(-1)
    const order = 'persist effect must be declared BEFORE the composerSlotRef advance (draft-smear guard). If effects moved, UPDATE the substrings; do not delete this guard.'
    expect(fileIdx, order).toBeLessThan(advanceIdx)
    expect(pasteIdx, order).toBeLessThan(advanceIdx)
    expect(refsIdx, order).toBeLessThan(advanceIdx)
  })

  // Symptom B (send routing to the slot the user already left) can't be covered
  // behaviorally: the ref-vs-closure divergence it fixes is a same-tick race
  // between the reducer's activeSlot flip and send()'s re-memoization, and RTL
  // flushes a render between any dispatch and the Enter event, so the closure
  // and activeSlotRef never disagree in a test. Guard the fix statically
  // instead: send() must resolve its target from uiSlot (= activeSlotRef.current),
  // never the bare closure activeSlot. Goes red if someone reverts `?? uiSlot`.
  it('sends to uiSlot (activeSlotRef), not the stale closure activeSlot (Symptom B)', () => {
    // Same brittle-by-design string match: if the send-target lines are renamed,
    // UPDATE the substrings to the new form; do not delete this guard.
    const here = dirname(fileURLToPath(import.meta.url))
    const src = pageAndOwners(here)
    expect(src, 'uiSlot must be read from the activeSlot ref').toContain('const uiSlot = activeSlotRef.current')
    expect(src, 'send target must resolve from uiSlot').toContain('let slot = targetSlot ?? uiSlot')
    expect(src, 'send target must NOT fall back to the stale closure activeSlot').not.toContain('let slot = targetSlot ?? activeSlot')
  })
})

describe('ChatPage draft persistence', { timeout: 15_000 }, () => {
  it('restores an edited steer into its cached chat draft when switching back', async () => {
    localStorage.setItem('mc-chat-drafts', JSON.stringify({ 'slot-b': 'B draft' }))
    sessionStorage.setItem('mc-chat-file-drafts', JSON.stringify({
      'slot-a': [SLOT_A_FILE], 'slot-b': [SLOT_B_FILE],
    }))
    primeEditedSteerTakeBack()
    vi.mocked(api.chatSlotDetail).mockImplementation((slot: string) => Promise.resolve(
      slot === 'slot-b'
        ? { messages: slotBMessages('retracted'), running: false, has_more: false, total: 3 }
        : { messages: [{ role: 'assistant', content: 'hi', cls: '' }], running: false, has_more: false, total: 1 },
    ) as never)
    const store = makeStore(
      'slot-a',
      [{ key: 'slot-a' }, { key: 'slot-b' }],
      { 'slot-b': slotBMessages('retracted') },
    )
    await renderAndWaitForInput(store)
    fireEvent.change(messageInput(), { target: { value: 'A text' } })
    await waitFor(() => expect(messageInput().value).toBe('A text'))

    await act(async () => { await store.dispatch(switchSlot('slot-b')) })

    await waitFor(() => expect(messageInput().value).toBe('B draft\n\nsteer text'))
    const drafts = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
    expect(drafts['slot-a']).toBe('A text')
    expect(drafts['slot-b']).toBe('B draft\n\nsteer text')
    const fileDrafts = JSON.parse(sessionStorage.getItem('mc-chat-file-drafts') || '{}')
    expect(fileDrafts['slot-a']).toEqual([SLOT_A_FILE])
    expect(fileDrafts['slot-b']).toEqual([SLOT_B_FILE, RESTORED_FILE])
    expect(messageInput().value).not.toContain('A text')
    expect(localStorage.getItem('mc-steer-take-backs')).toBeNull()
  })

  it('keeps the edited-steer recovery record when the real composer draft write fails', async () => {
    localStorage.setItem('mc-chat-drafts', JSON.stringify({ 'slot-b': 'B draft' }))
    const store = makeStore(
      'slot-a',
      [{ key: 'slot-a' }, { key: 'slot-b' }],
      { 'slot-b': slotBMessages('retracted') },
    )
    await renderAndWaitForInput(store)
    primeEditedSteerTakeBack()
    vi.mocked(api.chatSlotDetail).mockImplementation((slot: string) => Promise.resolve(
      slot === 'slot-b'
        ? { messages: slotBMessages('retracted'), running: false, has_more: false, total: 3 }
        : { messages: [{ role: 'assistant', content: 'hi', cls: '' }], running: false, has_more: false, total: 1 },
    ) as never)
    const originalSetItem = Storage.prototype.setItem
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key, value) {
      if (this === localStorage && key === 'mc-chat-drafts') {
        throw new DOMException('quota exceeded', 'QuotaExceededError')
      }
      return originalSetItem.call(this, key, value)
    })

    await act(async () => { await store.dispatch(switchSlot('slot-b')) })

    await waitFor(() => expect(messageInput().value).toBe('B draft\n\nsteer text'))
    expect(localStorage.getItem('mc-steer-take-backs')).not.toBeNull()
  })

  it('keeps an edited steer through a live chunk before an uncached transcript loads', async () => {
    localStorage.setItem('mc-chat-drafts', JSON.stringify({ 'slot-b': 'B draft' }))
    sessionStorage.setItem('mc-chat-file-drafts', JSON.stringify({
      'slot-a': [SLOT_A_FILE], 'slot-b': [SLOT_B_FILE],
    }))
    primeEditedSteerTakeBack()
    let releaseSlotB!: () => void
    const slotBGate = new Promise<void>(resolveGate => { releaseSlotB = resolveGate })
    vi.mocked(api.chatSlotDetail).mockImplementation((slot: string) => (slot === 'slot-b'
      ? slotBGate.then(() => ({
          messages: slotBMessages('retracted'), running: false, has_more: false, total: 3,
        }))
      : Promise.resolve({
          messages: [{ role: 'assistant', content: 'hi', cls: '' }],
          running: false, has_more: false, total: 1,
        })) as never)
    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)
    fireEvent.change(messageInput(), { target: { value: 'A text' } })
    await waitFor(() => expect(messageInput().value).toBe('A text'))

    let pendingSwitch!: Promise<unknown>
    await act(async () => {
      pendingSwitch = store.dispatch(switchSlot('slot-b')) as unknown as Promise<unknown>
    })
    expect(store.getState().chat.messages).toEqual([])
    expect(localStorage.getItem('mc-steer-take-backs')).not.toBeNull()

    await act(async () => {
      store.dispatch({
        type: 'chat/sseChatMessage',
        payload: { slot: 'slot-b', role: 'chunk', content: 'partial reply', seq: 1 },
      })
      await Promise.resolve()
    })
    expect(store.getState().chat.messages.some(message => message.role === 'streaming')).toBe(true)
    expect(localStorage.getItem('mc-steer-take-backs')).not.toBeNull()

    await act(async () => {
      releaseSlotB()
      await pendingSwitch
    })

    await waitFor(() => expect(messageInput().value).toBe('B draft\n\nsteer text'))
    const drafts = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
    expect(drafts['slot-a']).toBe('A text')
    expect(drafts['slot-b']).toBe('B draft\n\nsteer text')
    const fileDrafts = JSON.parse(sessionStorage.getItem('mc-chat-file-drafts') || '{}')
    expect(fileDrafts['slot-a']).toEqual([SLOT_A_FILE])
    expect(fileDrafts['slot-b']).toEqual([SLOT_B_FILE, RESTORED_FILE])
    expect(messageInput().value).not.toContain('A text')
    expect(localStorage.getItem('mc-steer-take-backs')).toBeNull()
  })
  it('leaves the draft alone when a staged prefill belongs to another slot', async () => {
    // A prefill is addressed to ONE slot. Landing on a different slot must not
    // seed the composer with it, and must not consume it either — the slot it
    // was written for may become active next.
    localStorage.setItem('mc-chat-drafts', JSON.stringify({ 'slot-a': 'mine, still here' }))
    writePrefill('slot-b', 'prompt for B')
    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)

    await waitFor(() => expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('mine, still here'))
    expect(JSON.parse(sessionStorage.getItem(PREFILL_STORAGE_KEY)!).slotKey).toBe('slot-b')
  })

  it('discards an unreadable prefill and restores the persisted draft', async () => {
    localStorage.setItem('mc-chat-drafts', JSON.stringify({ 'slot-a': 'mine, still here' }))
    sessionStorage.setItem(PREFILL_STORAGE_KEY, '{not json')
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)

    await waitFor(() => expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('mine, still here'))
    expect(sessionStorage.getItem(PREFILL_STORAGE_KEY)).toBeNull()
  })

  it('holds the prefill hint until the user edits the seed, then lets it expire', async () => {
    // A seeded error report is a dozen lines the user reads before typing. The
    // hint (and the taller cap it drives) must not collapse on a clock started at
    // the seed; the first edit is what arms the 10s expiry.
    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    writePrefill('slot-a', 'seeded report')
    await renderAndWaitForInput(store)
    await waitFor(() => expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('seeded report'))
    expect(screen.getByText(/Prompt pre-filled/)).toBeInTheDocument()

    vi.useFakeTimers()
    try {
      act(() => { vi.advanceTimersByTime(30_000) })
      // Untouched for 30s: still up.
      expect(screen.getByText(/Prompt pre-filled/)).toBeInTheDocument()

      fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'seeded report\nplus context' } })
      act(() => { vi.advanceTimersByTime(9_000) })
      expect(screen.getByText(/Prompt pre-filled/)).toBeInTheDocument()
      act(() => { vi.advanceTimersByTime(1_500) })
      expect(screen.queryByText(/Prompt pre-filled/)).not.toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('drops the prefill hint when the user switches to a session with a plain draft', async () => {
    // The hint describes the seeded composer. It no longer expires on its own,
    // so a switch that restores an ordinary draft has to take it down.
    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    writePrefill('slot-a', 'seeded report')
    await renderAndWaitForInput(store)
    await waitFor(() => expect(screen.getByText(/Prompt pre-filled/)).toBeInTheDocument())

    act(() => { store.dispatch(setActiveSlot('slot-b')) })
    expect(screen.queryByText(/Prompt pre-filled/)).not.toBeInTheDocument()
  })

  it('preserves draft when switching sessions', async () => {
    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)

    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'draft for A' } })

    act(() => { store.dispatch(setActiveSlot('slot-b')) })

    const saved = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
    expect(saved['slot-a']).toBe('draft for A')

    act(() => { store.dispatch(setActiveSlot('slot-a')) })
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('draft for A')
  })

  it('persists draft to localStorage on every keystroke', async () => {
    const store = makeStore('slot-x', [{ key: 'slot-x' }])
    await renderAndWaitForInput(store)

    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'live' } })

    await waitFor(() => {
      const saved = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
      expect(saved['slot-x']).toBe('live')
    })
  })

  it('removes draft when input is cleared', async () => {
    const store = makeStore('slot-x', [{ key: 'slot-x' }])
    await renderAndWaitForInput(store)

    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'temp' } })
    await waitFor(() => {
      expect(JSON.parse(localStorage.getItem('mc-chat-drafts')!)['slot-x']).toBe('temp')
    })

    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: '' } })
    await waitFor(() => {
      expect(JSON.parse(localStorage.getItem('mc-chat-drafts')!)['slot-x']).toBeUndefined()
    })
  })

  it('keeps drafts for multiple sessions independently', async () => {
    const store = makeStore('s1', [{ key: 's1' }, { key: 's2' }, { key: 's3' }])
    await renderAndWaitForInput(store)

    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'one' } })

    act(() => { store.dispatch(setActiveSlot('s2')) })
    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'two' } })

    act(() => { store.dispatch(setActiveSlot('s3')) })
    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'three' } })

    const saved = await waitFor(() => {
      const s = JSON.parse(localStorage.getItem('mc-chat-drafts')!)
      expect(s['s3']).toBe('three')
      return s
    })
    expect(saved['s1']).toBe('one')
    expect(saved['s2']).toBe('two')
    expect(saved['s3']).toBe('three')

    act(() => { store.dispatch(setActiveSlot('s1')) })
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('one')
  })

  it('does not overwrite target draft with source input on slot switch (race condition)', async () => {
    // Pre-seed a draft for slot-b
    localStorage.setItem('mc-chat-drafts', JSON.stringify({ 'slot-b': 'B draft' }))

    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)

    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'A text' } })

    // Switch to slot-b — should restore "B draft", NOT "A text"
    act(() => { store.dispatch(setActiveSlot('slot-b')) })
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('B draft')

    // Verify slot-a draft was saved correctly
    const saved = JSON.parse(localStorage.getItem('mc-chat-drafts')!)
    expect(saved['slot-a']).toBe('A text')
  })

  it('localStorage rehydration does not clobber in-memory draft (regression)', async () => {
    // Scenario: type in slot-a, localStorage is stale (doesn't have the draft yet),
    // switch to slot-b — the in-memory draft for slot-a must survive rehydration.
    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)

    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'fresh text' } })

    // Simulate stale localStorage (e.g. another tab wrote an older version)
    localStorage.setItem('mc-chat-drafts', JSON.stringify({ 'slot-a': 'stale' }))

    // Switch to slot-b
    act(() => { store.dispatch(setActiveSlot('slot-b')) })

    // Switch back to slot-a — should have 'fresh text', not 'stale'
    act(() => { store.dispatch(setActiveSlot('slot-a')) })
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('fresh text')
  })

  it('draft survives round-trip through three slots', async () => {
    const store = makeStore('a', [{ key: 'a' }, { key: 'b' }, { key: 'c' }])
    await renderAndWaitForInput(store)

    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'alpha' } })

    act(() => { store.dispatch(setActiveSlot('b')) })
    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'beta' } })

    act(() => { store.dispatch(setActiveSlot('c')) })
    // Don't type anything in c

    act(() => { store.dispatch(setActiveSlot('a')) })
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('alpha')

    act(() => { store.dispatch(setActiveSlot('b')) })
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('beta')

    act(() => { store.dispatch(setActiveSlot('c')) })
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('')
  })

  it('pre-seeded per-slot file drafts survive slot switches without cross-leak', async () => {
    // Regression guard for screenshot-leak bug: pendingFiles was a single shared
    // useState, so files attached in slot-a appeared in slot-b's compose box
    // when the user switched tabs before sending.
    sessionStorage.setItem('mc-chat-file-drafts', JSON.stringify({
      'slot-a': ['/tmp/screenshot-a.png'],
      'slot-b': ['/tmp/screenshot-b1.png', '/tmp/screenshot-b2.png'],
    }))

    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)

    // Switch to slot-b, then back to slot-a. The slot-switch effect flushes
    // fileDrafts on each transition; the pre-seeded per-slot entries must
    // round-trip unchanged (no cross-leak, no reset-to-empty).
    act(() => { store.dispatch(setActiveSlot('slot-b')) })
    act(() => { store.dispatch(setActiveSlot('slot-a')) })

    await waitFor(() => {
      const saved = JSON.parse(sessionStorage.getItem('mc-chat-file-drafts')!)
      expect(saved['slot-a']).toEqual(['/tmp/screenshot-a.png'])
      expect(saved['slot-b']).toEqual(['/tmp/screenshot-b1.png', '/tmp/screenshot-b2.png'])
    })
  })

  it('async upload resolving after slot switch lands in the request slot', async () => {
    // Regression guard for the async-upload race:
    // user starts an upload in slot-a, switches to slot-b before the promise
    // resolves, and the uploaded file must land in slot-a's persisted draft —
    // not silently appear in slot-b's live state.
    let resolveUpload!: (v: { paths: string[] }) => void
    const deferred = new Promise<{ paths: string[] }>(r => { resolveUpload = r })
    vi.mocked(api.uploadFiles).mockReturnValueOnce(deferred)

    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)

    // Fire a drop event on the chat input area to trigger uploadFiles.
    const input = screen.getByLabelText('Message input')
    const dropTarget = input.closest('div') as HTMLElement
    const file = new File(['x'], 'test.png', { type: 'image/png' })
    await act(async () => {
      fireEvent.drop(dropTarget, { dataTransfer: { files: [file], types: ['Files'] } })
    })

    // Switch to slot-b while the upload is still pending.
    act(() => { store.dispatch(setActiveSlot('slot-b')) })

    // Now resolve the upload — the file must wait for slot-a, persisted.
    await act(async () => {
      resolveUpload({ paths: ['/tmp/uploaded.png'] })
      await deferred
    })

    await waitFor(() => {
      const waiting = JSON.parse(sessionStorage.getItem('mc-composer-arrivals') || '{}')
      expect(waiting['slot-a']).toEqual(['/tmp/uploaded.png'])
      expect(waiting['slot-b']).toBeUndefined()
      const saved = JSON.parse(sessionStorage.getItem('mc-chat-file-drafts') || '{}')
      expect(saved['slot-b']).toBeUndefined()
    })

    // Back on slot-a, its composer takes the file.
    act(() => { store.dispatch(setActiveSlot('slot-a')) })
    await waitFor(() => {
      const saved = JSON.parse(sessionStorage.getItem('mc-chat-file-drafts') || '{}')
      expect(saved['slot-a']).toEqual(['/tmp/uploaded.png'])
    })
  })

  it('collapsed paste survives slot switch and sends expanded, not literal token', async () => {
    // Regression for the dead-token bug: a collapsed paste becomes a
    // `[ Paste #N · M lines ]` chip backed by an in-memory PasteBlock. Switching
    // slots used to clear the blocks while the token text was restored from the
    // text draft, so the chip went dead and the literal token was sent.
    vi.mocked(api.sendChat).mockClear()

    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)

    const input = screen.getByLabelText('Message input') as HTMLTextAreaElement
    const pasted = 'line1\nline2\nline3\nline4\nline5'  // >= PASTE_THRESHOLD_LINES

    // Fire a text paste — ChatInput collapses it into a token + PasteBlock.
    await act(async () => {
      fireEvent.paste(input, {
        clipboardData: { items: [], getData: (t: string) => (t === 'text' ? pasted : '') },
      })
    })
    // The textarea now holds the token, not the raw content.
    await waitFor(() => expect(input.value).toMatch(/\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 5 lines \]/))

    // Switch away and back WITHOUT sending.
    act(() => { store.dispatch(setActiveSlot('slot-b')) })
    act(() => { store.dispatch(setActiveSlot('slot-a')) })

    // Token text is restored AND still backed by its block.
    await waitFor(() => expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toMatch(/\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 5 lines \]/))

    // Send — the LLM must receive the EXPANDED content, never the literal token.
    await act(async () => { fireEvent.keyDown(screen.getByLabelText('Message input'), { key: 'Enter' }) })

    await waitFor(() => expect(api.sendChat).toHaveBeenCalled())
    const llmText = vi.mocked(api.sendChat).mock.calls[0][0] as string
    expect(llmText).toContain('line1\nline2\nline3\nline4\nline5')
    expect(llmText).not.toMatch(/\[ Paste #/)
  })

  it('restores paste blocks to the active slot on connection error', async () => {
    // The restore path puts the token text back in the input; the
    // backing blocks must come back too, or the restored draft shows a dead token.
    vi.mocked(api.sendChat).mockRejectedValueOnce(new Error('Network error'))

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)

    const input = screen.getByLabelText('Message input') as HTMLTextAreaElement
    const pasted = 'alpha\nbeta\ngamma\ndelta'
    await act(async () => {
      fireEvent.paste(input, {
        clipboardData: { items: [], getData: (t: string) => (t === 'text' ? pasted : '') },
      })
    })
    await waitFor(() => expect(input.value).toMatch(/\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 4 lines \]/))

    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })

    // After the failed send, the paste draft must be persisted for the slot so a
    // subsequent reload/switch can re-pair the token (not just left in the text).
    await waitFor(() => {
      const pasteDrafts = JSON.parse(localStorage.getItem('mc-chat-paste-drafts') || '{}')
      expect(pasteDrafts['slot-a']).toBeTruthy()
      expect(pasteDrafts['slot-a'][0].content).toBe(pasted)
    })
  })

  it('two refused paste sends landing in one batch both come back, each with its own block', async () => {
    // Both receipts resolve inside one act, so React batches the two
    // restores into one commit. Each must carry against the blocks and text the
    // previous one installed, or the second drops the first's block while its
    // token stays in the text (the ChatPane pasteSidecar scene, on ChatPage).
    const settle: Array<(v: unknown) => void> = []
    const pending = () => new Promise(resolve => { settle.push(resolve) }) as unknown as Promise<Response>
    vi.mocked(api.sendChat).mockImplementationOnce(pending).mockImplementationOnce(pending)
    // The first send leaves the slot running: Queue keeps Enter a plain send.
    localStorage.setItem('mc-busy-send-mode:slot-a', 'queue')

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    // Only the first send carries a session reference, so the second restore
    // must keep the chip the first one put back.
    sessionStorage.setItem('mc-chat-session-ref-drafts', JSON.stringify({
      'slot-a': [{ key: 'chat-ref-batch', title: 'Release notes' }],
    }))
    await renderAndWaitForInput(store)
    const input = screen.getByLabelText('Message input') as HTMLTextAreaElement
    const first = 'one\ntwo\nthree\nfour\nfive'
    const second = 'aa\nbb\ncc\ndd'
    const paste = async (text: string) => {
      await act(async () => {
        fireEvent.paste(input, { clipboardData: { items: [], getData: (t: string) => (t === 'text' ? text : '') } })
      })
    }

    await paste(first)
    await waitFor(() => expect(input.value).toMatch(/\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 5 lines \]/))
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })
    await waitFor(() => expect(input.value).toBe(''))
    await paste(second)
    await waitFor(() => expect(input.value).toMatch(/\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · 4 lines \]/))
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })
    await waitFor(() => expect(settle).toHaveLength(2))

    const refused = { ok: false, json: async () => ({ ok: false, error: 'refused' }) }
    await act(async () => { settle[0](refused); settle[1](refused) })

    // Both tokens are back, re-numbered apart (two blocks cannot share #1).
    await waitFor(() => expect(input.value).toMatch(/\[ Paste #1(?:\u2063[\u200b\u200c]+\u2063)? · \d lines \][\s\S]*\[ Paste #2(?:\u2063[\u200b\u200c]+\u2063)? · \d lines \]/))
    await waitFor(() => {
      const pasteDrafts = JSON.parse(localStorage.getItem('mc-chat-paste-drafts') || '{}')
      expect((pasteDrafts['slot-a'] ?? []).map((b: { content: string }) => b.content).sort()).toEqual([first, second].sort())
      const refs = JSON.parse(sessionStorage.getItem('mc-chat-session-ref-drafts') || '{}')
      expect((refs['slot-a'] ?? []).map((r: { key: string }) => r.key)).toEqual(['chat-ref-batch'])
    })

    // The retry sends both pastes' content, and no token is left unexpanded.
    vi.mocked(api.sendChat).mockResolvedValueOnce({ ok: true, json: () => Promise.resolve({ ok: true }) } as unknown as Response)
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })
    await waitFor(() => expect(api.sendChat).toHaveBeenCalledTimes(3))
    const retryText = vi.mocked(api.sendChat).mock.calls[2][0] as string
    expect(retryText).toContain(first)
    expect(retryText).toContain(second)
    expect(retryText).not.toMatch(/\[ Paste #\d/)
  })

  it('slow New Chat that resolves after a slot switch does not steal the typed text', async () => {
    // Symptom A: memory is high, user clicks New Chat, the create backend call
    // hangs. User switches to slot-b and types. When the slow create finally
    // resolves it must NOT hijack the view and drag slot-b's text into the new
    // chat. The text stays in slot-b, and the new chat opens empty.
    let resolveCreate!: (v: { key: string; title: string; messages: number; running: boolean }) => void
    const deferred = new Promise<{ key: string; title: string; messages: number; running: boolean }>(r => { resolveCreate = r })
    vi.mocked(api.createChatSlot).mockReturnValueOnce(deferred as ReturnType<typeof api.createChatSlot>)

    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    await renderAndWaitForInput(store)

    // Kick off a slow New Chat (stays pending).
    let createPromise: Promise<unknown>
    act(() => { createPromise = store.dispatch(createSlot(undefined)) })

    // User gives up waiting, switches to slot-b, and types there.
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    fireEvent.change(screen.getByLabelText('Message input'), { target: { value: 'text meant for slot-b' } })

    // The slow create finally resolves.
    await act(async () => {
      resolveCreate({ key: 'new-slot', title: 'new-slot', messages: 0, running: false })
      await createPromise
    })

    // The view must still be on slot-b with the typed text intact...
    expect(store.getState().chat.activeSlot).toBe('slot-b')
    expect((screen.getByLabelText('Message input') as HTMLTextAreaElement).value).toBe('text meant for slot-b')

    // ...and once the debounced draft save flushes, the text must be keyed to
    // slot-b, never leaked into the new chat's draft.
    const saved = await waitFor(() => {
      const s = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
      expect(s['slot-b']).toBe('text meant for slot-b')
      return s
    })
    expect(saved['new-slot']).toBeUndefined()
  })

  it('keeps the restored stash entry when the normal debounced draft save hits quota', async () => {
    const restoredText = 'safe restored draft'
    expect(addStashEntry('slot-a', makeStashEntry(restoredText, []))).toBe(true)

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    const originalSetItem = Storage.prototype.setItem
    let failedDraftWrites = 0
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (key: string, value: string) {
      if (key === DRAFTS_KEY && value.includes(restoredText)) {
        failedDraftWrites += 1
        throw new DOMException('quota', 'QuotaExceededError')
      }
      return originalSetItem.call(this, key, value)
    })

    const input = screen.getByLabelText('Message input')
    await act(async () => {
      fireEvent.keyDown(input, { key: 's', ctrlKey: true })
      await Promise.resolve()
    })

    expect(input).toHaveValue(restoredText)
    await waitFor(() => expect(failedDraftWrites).toBeGreaterThan(0))
    expect(loadPromptStash('slot-a').map(entry => entry.text)).toEqual([restoredText])
  })

  it('restores draft to localStorage on connection error', async () => {
    // Override sendChat to simulate network failure for this test only
    vi.mocked(api.sendChat).mockRejectedValueOnce(new Error('Network error'))

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)

    const input = screen.getByLabelText('Message input') as HTMLTextAreaElement
    await act(async () => { fireEvent.change(input, { target: { value: 'precious prompt' } }) })

    // Send triggers connection error (sendChat rejects)
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })

    // Draft should be restored to localStorage after error
    await waitFor(() => {
      const drafts = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
      expect(drafts['slot-a']).toBe('precious prompt')
    })
  })

  it('restores a staged session reference as a chip, not as raw link text', async () => {
    // The transport-failure path restores what the user TYPED plus the staged
    // references, rather than the link-appended text. That puts the composer back
    // in its exact pre-send state, and is what keeps the retry from appending
    // each link a second time (see sessionRefs.test.ts for the duplication half).
    vi.mocked(api.sendChat).mockRejectedValueOnce(new Error('Network error'))

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    sessionStorage.setItem('mc-chat-session-ref-drafts', JSON.stringify({
      'slot-a': [{ key: 'chat-ref-1', title: 'Release notes' }],
    }))
    await renderAndWaitForInput(store)

    const input = screen.getByLabelText('Message input') as HTMLTextAreaElement
    await act(async () => { fireEvent.change(input, { target: { value: 'compare these' } }) })
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })

    await waitFor(() => {
      const drafts = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
      const restored = drafts['slot-a'] ?? ''
      // The typed text came back WITHOUT the serialized link spliced into it.
      expect(restored).toContain('compare these')
      expect(restored).not.toContain('sid=chat-ref-1')
      // The reference came back as a staged ref instead.
      const refs = JSON.parse(sessionStorage.getItem('mc-chat-session-ref-drafts') || '{}')
      expect((refs['slot-a'] ?? []).map((r: { key: string }) => r.key)).toContain('chat-ref-1')
    })
  })

  it('a REJECTED response (403, not a transport error) also restores the composer', async () => {
    // The two failure shapes lose the same thing and must recover the same way.
    // Previously only the transport branch restored, so a dropped connection kept
    // the user's message while a rejected response threw it away. `sendChat`
    // RESOLVES here with a non-ok body — it does not reject — which is why this
    // path needs its own test rather than being covered by the one above.
    vi.mocked(api.sendChat).mockResolvedValueOnce({
      json: async () => ({ ok: false, error: 'forbidden' }),
    } as unknown as Response)

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    sessionStorage.setItem('mc-chat-session-ref-drafts', JSON.stringify({
      'slot-a': [{ key: 'chat-ref-9', title: 'Release notes' }],
    }))
    await renderAndWaitForInput(store)

    const input = screen.getByLabelText('Message input') as HTMLTextAreaElement
    await act(async () => { fireEvent.change(input, { target: { value: 'do not lose me' } }) })
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })

    await waitFor(() => {
      const drafts = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
      expect(drafts['slot-a']).toContain('do not lose me')
      const refs = JSON.parse(sessionStorage.getItem('mc-chat-session-ref-drafts') || '{}')
      expect((refs['slot-a'] ?? []).map((r: { key: string }) => r.key)).toContain('chat-ref-9')
    })
  })

  it('does not clobber a newer draft typed while the send was in flight', async () => {
    // The send is in flight for up to 10s and the user can type a fresh message.
    // Recovery must MERGE, not overwrite — otherwise it loses newer work to
    // recover older. The failed payload is appended after the newer text.
    let rejectSend: (e: Error) => void = () => {}
    vi.mocked(api.sendChat).mockImplementationOnce(
      () => new Promise((_res, rej) => { rejectSend = rej }) as unknown as Promise<Response>,
    )

    const store = makeStore('slot-a', [{ key: 'slot-a' }])
    await renderAndWaitForInput(store)
    const input = screen.getByLabelText('Message input') as HTMLTextAreaElement

    await act(async () => { fireEvent.change(input, { target: { value: 'first message' } }) })
    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })
    // Composer cleared on send; the user types something new while it is pending.
    await act(async () => { fireEvent.change(input, { target: { value: 'second thought' } }) })
    await act(async () => { rejectSend(new Error('Network error')) })

    await waitFor(() => {
      const drafts = JSON.parse(localStorage.getItem('mc-chat-drafts') || '{}')
      const restored = drafts['slot-a'] ?? ''
      expect(restored).toContain('second thought')   // newer work survived
      expect(restored).toContain('first message')    // failed payload recovered
      expect(restored.indexOf('second thought')).toBeLessThan(restored.indexOf('first message'))
    })
  })
})

describe('Enter while a new chat is being made', { timeout: 15_000 }, () => {
  type Slot = Awaited<ReturnType<typeof api.createChatSlot>>
  const made = (key: string) => ({ key, title: key, messages: 0, running: false }) as Slot
  const enter = async (text?: string) => {
    if (text) fireEvent.change(messageInput(), { target: { value: text } })
    await act(async () => { fireEvent.keyDown(messageInput(), { key: 'Enter' }) })
  }
  const held = () => screen.queryByTestId('composer-send-held')?.textContent
  const sent = () => vi.mocked(api.sendChat).mock.calls.map(call => JSON.stringify(call))

  afterEach(() => { vi.useRealTimers() })

  /** The page on slot-a, with New pressed `times` and no answer yet: one answer or refusal for each press. */
  async function pressNew(times = 1, running = false, beforePress = () => {}) {
    const store = makeStore('slot-a', [{ key: 'slot-a' }, { key: 'slot-b' }])
    vi.spyOn(appStore, 'getState').mockImplementation(store.getState)
    await renderAndWaitForInput(store)
    act(() => { store.dispatch(setSlotRunning(running)) })
    beforePress()
    const presses: { answer: (key: string) => Promise<void>; refuse: () => Promise<void> }[] = []
    for (let n = 0; n < times; n++) {
      let resolve!: (slot: Slot) => void, reject!: (error: Error) => void
      vi.mocked(api.createChatSlot).mockReturnValueOnce(new Promise<Slot>((yes, no) => { resolve = yes; reject = no }))
      let done!: Promise<unknown>
      await act(async () => { done = store.dispatch(createSlot({ mode: '', memory_mode: 'persistent' })) })
      presses.push({
        answer: key => act(async () => { resolve(made(key)); await done }),
        refuse: () => act(async () => { reject(new Error('no')); await done }),
      })
    }
    return { store, presses }
  }

  it.each([['an idle', false], ['a running', true]])('sends nothing to %s chat being left, and the text is in the new one', async (_name, running) => {
    const { presses: [press] } = await pressNew(1, running)
    await enter('for the new chat')
    expect(sent()).toEqual([])
    expect(held()).toBe('Creating…')
    await press.answer('new-slot')
    expect(held()).toBeUndefined()
    expect(messageInput().value).toBe('for the new chat')
    await enter()
    expect(sent()).toEqual([expect.stringContaining('"new-slot"')])
  })

  it('sends where the person is once the new chat will not take the view', async () => {
    const { store, presses: [press] } = await pressNew()
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    await enter('for slot-b')
    await press.refuse()
    await act(async () => { await store.dispatch(switchSlot('slot-a')) })
    await enter('for slot-a')
    expect(sent()).toEqual([expect.stringContaining('"slot-b"'), expect.stringContaining('"slot-a"')])
  })

  it('sends in the chat that the first of two presses opened', async () => {
    const { presses: [first] } = await pressNew(2)
    await first.answer('new-slot')
    await enter('for the first')
    expect(sent()).toEqual([expect.stringContaining('"new-slot"')])
  })

  it('sends again once the request counts as hung', async () => {
    await pressNew(1, false, () => { vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] }) })
    await enter('still here')
    expect(held()).toBe('Creating…')
    await act(async () => { await vi.advanceTimersByTimeAsync(PENDING_OPEN_LEASE_MS) })
    expect(held()).toBeUndefined()
    await enter()
    expect(sent()).toEqual([expect.stringContaining('"slot-a"')])
  })
})
