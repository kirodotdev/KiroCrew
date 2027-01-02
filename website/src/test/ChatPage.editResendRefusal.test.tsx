/**
 * A refused Edit & resend gives the person's edited text back, and never touches
 * another chat's rows.
 *
 * Edit & resend cuts the transcript and shows the edited row at once, then asks
 * the gateway to rewind. When the gateway refuses (or the request fails) the
 * rollback restores the rows and names the reason. The edit itself used to be
 * dropped: the editor had already closed, so the person's text existed nowhere.
 * And when the refusal landed after the person had switched chats, the rollback
 * replaced the rows of the chat now on screen with the edited chat's rows.
 */
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { render, screen, act, waitFor, fireEvent } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import chatReducer, { appendMessage, drawnMessages, openHistoryWindow, replaceMessages, switchSlot } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import { ThemeProvider } from '../hooks/useTheme'
import type { RootState } from '../store'
import { ApiError } from '../api/apiError'
import { loadDrafts, __resetForTests as resetDrafts } from '../utils/chatDrafts'
import { __heldTextForTests, __resetHeldTextForTests } from '../utils/composerRestore'
import { handBackQuestionDraft } from '../lib/questionDraftHandBack'

interface VirtuosoMockProps {
  data?: unknown[]
  itemContent: (index: number, item: unknown) => ReactNode
}
vi.mock('react-virtuoso', () => ({ Virtuoso: ({ data, itemContent }: VirtuosoMockProps) => <div data-testid="virtuoso">{data?.map((d: unknown, i: number) => <div key={i}>{itemContent(i, d)}</div>)}</div> }))

type Msg = { role: string; content: string; ts?: string }
const details = vi.hoisted(() => ({ rows: {} as Record<string, Msg[]> }))
const rewind = vi.hoisted(() => vi.fn())
vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn(async (slot: string) => {
      const messages = details.rows[slot] ?? []
      return { messages, running: false, has_more: false, total: messages.length }
    }),
    chatHistory: vi.fn().mockResolvedValue({ sessions: [] }),
    dashboardConfig: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    agents: vi.fn().mockResolvedValue([]),
    agentDetail: vi.fn().mockResolvedValue({}),
    workspaces: vi.fn().mockResolvedValue({ workspaces: [] }),
    slackChannels: vi.fn().mockResolvedValue([]),
    spawnList: vi.fn().mockResolvedValue({ agents: [] }),
    rewind: (...a: unknown[]) => rewind(...a),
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

const slotA: Msg[] = [
  { role: 'user', content: 'original question', ts: '2026-05-21T16:00:00Z' },
  { role: 'assistant', content: 'first answer', ts: '2026-05-21T16:00:01Z' },
]
const slotB: Msg[] = [
  { role: 'user', content: 'other chat question', ts: '2026-05-21T17:00:00Z' },
  { role: 'assistant', content: 'other chat answer', ts: '2026-05-21T17:00:01Z' },
]

function makeStore() {
  return configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null,
        slots: ['slot-a', 'slot-b'].map(key => ({ key, messages: 2, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined })),
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
      chat: {
        activeSlot: 'slot-a', messages: slotA,
        slotRunning: false, slotStopping: false, slotState: 'idle',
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
}

const NOTICE_READY = { timeout: 5000 }

async function renderPage(existing?: ReturnType<typeof makeStore>) {
  details.rows = { 'slot-a': slotA, 'slot-b': slotB }
  const store = existing ?? makeStore()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  let unmount = () => {}
  await act(async () => {
    ({ unmount } = render(
      <QueryClientProvider client={qc}>
        <Provider store={store}>
          <ThemeProvider>
            <MemoryRouter><ChatPage /></MemoryRouter>
          </ThemeProvider>
        </Provider>
      </QueryClientProvider>,
    ))
  })
  return Object.assign(store, { unmountPage: () => unmount() })
}

function editAndResend(text: string) {
  fireEvent.click(screen.getByTestId('edit-message'))
  const editor = screen.getByLabelText('Edit message')
  fireEvent.change(editor, { target: { value: text } })
  fireEvent.keyDown(editor, { key: 'Enter', shiftKey: false })
}

/** What the composer of the chat on screen holds. */
function composerText(): string {
  const box = document.querySelector<HTMLElement>('[data-testid="composer-dock-root"] [contenteditable="true"], [data-testid="composer-dock-root"] textarea')
  return box?.textContent || (box as HTMLTextAreaElement | null)?.value || ''
}

beforeEach(() => {
  rewind.mockReset()
  localStorage.clear()
  resetDrafts()
  __resetHeldTextForTests()
})

describe('a refused Edit & resend gives the edit back', () => {
  const refusals: [string, unknown][] = [
    ['a 409 from the gateway', new ApiError(409, 'slot is running')],
    ['a failed request', new TypeError('Failed to fetch')],
  ]

  it.each(refusals)('puts the edited text in the composer after %s', async (_name, err) => {
    rewind.mockRejectedValue(err)
    const store = await renderPage()

    editAndResend('edited question')

    await screen.findByTestId('refused-press-error', {}, NOTICE_READY)
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['original question', 'first answer'])
    await waitFor(() => expect(composerText()).toBe('edited question'))
  })

  it('keeps the edit when the refusal lands after a switch to another chat', async () => {
    let reject: (e: unknown) => void = () => {}
    rewind.mockImplementation(() => new Promise((_resolve, rej) => { reject = rej }))
    const store = await renderPage()

    editAndResend('edited question')
    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['other chat question', 'other chat answer'])

    await act(async () => { reject(new ApiError(409, 'slot is running')) })

    await waitFor(() => expect(loadDrafts()['slot-a']).toBe('edited question'), NOTICE_READY)
    expect(__heldTextForTests()).toEqual({})
    expect(store.getState().chat.activeSlot).toBe('slot-b')
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['other chat question', 'other chat answer'])
    expect(composerText()).toBe('')
    expect(screen.queryByTestId('refused-press-error')).toBeNull()

    await act(async () => { await store.dispatch(switchSlot('slot-a')) })
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['original question', 'first answer'])
    await waitFor(() => expect(composerText()).toBe('edited question'))
    expect(__heldTextForTests()).toEqual({})
  })

  it('leaves the press of the chat on screen alone when an earlier chat\'s refusal lands', async () => {
    let rejectFirst: (e: unknown) => void = () => {}
    rewind.mockImplementationOnce(() => new Promise((_resolve, rej) => { rejectFirst = rej }))
    rewind.mockImplementationOnce(() => new Promise(() => {}))
    const store = await renderPage()

    editAndResend('edited question')
    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    editAndResend('edited other question')
    await waitFor(() => expect(rewind).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('edit-message')).toBeNull()

    await act(async () => { rejectFirst(new ApiError(409, 'slot is running')) })

    await waitFor(() => expect(loadDrafts()['slot-a']).toBe('edited question'), NOTICE_READY)
    expect(__heldTextForTests()).toEqual({})
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['edited other question'])
    expect(screen.queryByTestId('edit-message')).toBeNull()
  })

  it('keeps the edit for that chat when no composer is mounted and storage refuses it', async () => {
    let reject: (e: unknown) => void = () => {}
    rewind.mockImplementation(() => new Promise((_resolve, rej) => { reject = rej }))
    const store = await renderPage()

    editAndResend('edited question')
    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    store.unmountPage()
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError') })
    onTestFinished(() => refuse.mockRestore())

    await act(async () => { reject(new TypeError('Failed to fetch')) })

    expect(__heldTextForTests()).toEqual({ 'slot-a': 'edited question' })
    expect(store.getState().chat.pendingInput).toBeNull()
  })

  it('keeps the edit for the edited chat and touches no rows when another chat was opened while the page was away', async () => {
    let reject: (e: unknown) => void = () => {}
    rewind.mockImplementation(() => new Promise((_resolve, rej) => { reject = rej }))
    const store = await renderPage()

    editAndResend('edited question')
    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    store.unmountPage()
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError') })
    onTestFinished(() => refuse.mockRestore())

    await act(async () => { reject(new TypeError('Failed to fetch')) })

    expect(__heldTextForTests()).toEqual({ 'slot-a': 'edited question' })
    expect(store.getState().chat.pendingInput).toBeNull()
    expect(store.getState().chat.messages.map(m => m.content)).toEqual(['other chat question', 'other chat answer'])
  })

  it('keeps each chat\'s refused edit when both land with no composer mounted, and gives each back in its own chat', async () => {
    const rejects: ((e: unknown) => void)[] = []
    rewind.mockImplementation(() => new Promise((_resolve, rej) => { rejects.push(rej) }))
    const store = await renderPage()

    editAndResend('edited question')
    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    editAndResend('edited other question')
    await waitFor(() => expect(rewind).toHaveBeenCalledTimes(2))
    store.unmountPage()
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError') })
    onTestFinished(() => refuse.mockRestore())

    await act(async () => { rejects[0](new ApiError(409, 'slot is running')) })
    await act(async () => { rejects[1](new ApiError(409, 'slot is running')) })

    expect(__heldTextForTests()).toEqual({ 'slot-a': 'edited question', 'slot-b': 'edited other question' })
    refuse.mockRestore()
    await renderPage(store)
    await waitFor(() => expect(composerText()).toBe('edited other question'))
    expect(__heldTextForTests()).toEqual({ 'slot-a': 'edited question' })
    await act(async () => { await store.dispatch(switchSlot('slot-a')) })
    await waitFor(() => expect(composerText()).toBe('edited question'))
    expect(__heldTextForTests()).toEqual({})
  })

  it('keeps an edit refused while another chat is on screen when storage refuses it and the page goes away', async () => {
    let reject: (e: unknown) => void = () => {}
    rewind.mockImplementation(() => new Promise((_resolve, rej) => { reject = rej }))
    const store = await renderPage()

    editAndResend('edited question')
    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError') })
    onTestFinished(() => refuse.mockRestore())

    await act(async () => { reject(new ApiError(409, 'slot is running')) })
    store.unmountPage()
    refuse.mockRestore()

    await renderPage(store)
    await act(async () => { await store.dispatch(switchSlot('slot-a')) })
    await waitFor(() => expect(composerText()).toBe('edited question'))
    expect(__heldTextForTests()).toEqual({})
  })

  it('stores an edit refused while another chat is on screen, so a reload brings it back', async () => {
    let reject: (e: unknown) => void = () => {}
    rewind.mockImplementation(() => new Promise((_resolve, rej) => { reject = rej }))
    const store = await renderPage()

    editAndResend('edited question')
    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    await act(async () => { reject(new ApiError(409, 'slot is running')) })

    expect(loadDrafts()['slot-a']).toBe('edited question')
    expect(__heldTextForTests()).toEqual({})
    store.unmountPage()

    await renderPage()
    await waitFor(() => expect(composerText()).toBe('edited question'))
  })

  it('stores an off-screen edit once when only the text draft write succeeds', async () => {
    let reject: (e: unknown) => void = () => {}
    rewind.mockImplementation(() => new Promise((_resolve, rej) => { reject = rej }))
    const store = await renderPage()

    editAndResend('edited question')
    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    const write = Storage.prototype.setItem
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (this: Storage, key: string, value: string) {
      if (this === sessionStorage) throw new DOMException('full', 'QuotaExceededError')
      write.call(this, key, value)
    })
    onTestFinished(() => refuse.mockRestore())

    await act(async () => { reject(new ApiError(409, 'slot is running')) })

    expect(loadDrafts()['slot-a']).toBe('edited question')
    expect(__heldTextForTests()).toEqual({})
    await act(async () => { await store.dispatch(switchSlot('slot-a')) })
    await waitFor(() => expect(composerText()).toBe('edited question'))
  })

  it('holds a retired question card\'s answer for its chat when storage refuses it while another chat is on screen', async () => {
    const store = await renderPage()
    await act(async () => { await store.dispatch(switchSlot('slot-b')) })
    const refuse = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('full', 'QuotaExceededError') })
    onTestFinished(() => refuse.mockRestore())
    const card = { slot: 'slot-a', questions: [{ question: 'Which port?' }], draftAnswers: { 'Which port?': '8080' } } as unknown as Parameters<typeof handBackQuestionDraft>[0]

    act(() => { handBackQuestionDraft(card, store.dispatch) })
    store.unmountPage()
    refuse.mockRestore()

    await renderPage(store)
    await act(async () => { await store.dispatch(switchSlot('slot-a')) })
    await waitFor(() => expect(composerText()).toBe('8080'))
    expect(__heldTextForTests()).toEqual({})
  })

  it('a successful rewind keeps the edit out of the composer', async () => {
    rewind.mockResolvedValue({ ok: true, at_message_index: 0 })
    const store = await renderPage()

    editAndResend('edited question')

    await waitFor(() => expect(rewind).toHaveBeenCalledOnce())
    await waitFor(() => expect(store.getState().chat.messages.map(m => m.content)).toEqual(['edited question']))
    expect(composerText()).toBe('')
    expect(loadDrafts()['slot-a']).toBeUndefined()
  })
})

describe('the rows that an Edit & resend cuts', () => {
  const old: Msg[] = [
    { role: 'user', content: 'old question', ts: '2026-05-20T16:00:00Z' },
    { role: 'assistant', content: 'old answer', ts: '2026-05-20T16:00:01Z' },
  ]
  const drawn = (store: ReturnType<typeof makeStore>) => drawnMessages(store.getState().chat).map(m => m.content)

  async function renderOldRows() {
    const store = await renderPage()
    await act(async () => { await store.dispatch(switchSlot('slot-a')) })
    act(() => {
      store.dispatch(openHistoryWindow.fulfilled(
        { kind: 'page', slot: 'slot-a', target: { ts: old[0].ts }, rows: old as never, firstIndex: 0, endIndex: 2, hasOlder: false },
        'jump-1', { slot: 'slot-a', target: { ts: old[0].ts } },
      ))
    })
    expect(drawn(store)).toEqual(['old question', 'old answer'])
    return store
  }

  it.each([
    ['old rows', renderOldRows, [], []],
    ['live rows, and an older page', renderPage, [], old],
    ['a chat opened again meanwhile', renderPage, ['slot-b', 'slot-a'], []],
  ])('are back after a refusal, above a message that came in since: %s', async (_which, open, opened, older) => {
    let reject: (e: unknown) => void = () => {}
    rewind.mockImplementation(() => new Promise((_resolve, rej) => { reject = rej }))
    const store = await open()
    const said = () => store.getState().chat.messages.map(m => m.content)
    // Of `older`, the last row is above the edited one before the edit. The first lands after it.
    const land = (rows: Msg[]) => store.dispatch(replaceMessages([...rows, ...store.getState().chat.messages] as never))
    act(() => { land(older.slice(1)) })
    const [shown, live] = [drawn(store), said()]
    editAndResend('edited question')
    expect(drawn(store)).toEqual([...shown.slice(0, -2), 'edited question'])
    await act(async () => {
      for (const slot of opened) await store.dispatch(switchSlot(slot))
      land(older.slice(0, 1))
      store.dispatch(appendMessage({ role: 'user', content: 'from another tab', cls: '' }))
      reject(new ApiError(409, 'slot is running'))
    })
    await screen.findByTestId('refused-press-error', {}, NOTICE_READY)
    expect(said()).toEqual([...older.slice(0, 1).map(m => m.content), ...live, 'from another tab'])
    expect(drawn(store)).toEqual(open === renderOldRows ? shown : said())
  })
})
