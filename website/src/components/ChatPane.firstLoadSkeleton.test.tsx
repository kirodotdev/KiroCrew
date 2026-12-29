/**
 * The transcript skeleton on a pane's first load (a bot's chat, a bot's
 * session in the side panel). It shows only when the host already knows the
 * chat has history; a chat that never talked, or one the host cannot vouch
 * for, must never draw it, not even for one frame.
 */
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { configureStore } from '@reduxjs/toolkit'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ThemeProvider } from '../hooks/useTheme'
import chatReducer, { OLDER_PAGE_DEADLINE_MS, sseChatMessage } from '../store/chatSlice'
import dashboardReducer from '../store/dashboardSlice'
import notificationsReducer from '../store/notificationsSlice'
import type { RootState } from '../store'
import { FRONT_READ_GATE_WIDTH, asFrontRead, gatedRead } from '../api/readGate'
import { api } from '../api/client'
import ChatPane from './ChatPane'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn(),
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
  },
  SEARCH_MIN_CHARS: 2,
}))
vi.mock('../hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ recording: false, transcribing: false, toggle: vi.fn() }), voiceInputSupported: false }))
vi.mock('../hooks/useBranding', () => ({ useBranding: () => ({ botName: 'Kiro Crew', avatar: '' }) }))
vi.mock('../hooks/useAgents', () => ({ useAgents: () => ({ agents: [], defaultAgent: 'default' }) }))
vi.mock('../hooks/useWebSocket', () => ({ useWebSocket: () => ({ subscribeLogs: () => {} }) }))

type Detail = Awaited<ReturnType<typeof api.chatSlotDetail>>
const SKELETON = 'chat-pane-skeleton'

afterEach(() => { cleanup(); vi.mocked(api.chatSlotDetail).mockReset() })

/** The slot's first page, held until the test lets it land. */
function holdFirstPage() {
  let land!: (d: Detail) => void
  vi.mocked(api.chatSlotDetail).mockReturnValue(new Promise<Detail>((resolve) => { land = resolve }))
  return (messages: unknown[]) => act(async () => {
    land({ messages, running: false, has_more: false, total: messages.length } as unknown as Detail)
  })
}

/** Records whether the skeleton was EVER in the document, from before the
 *  first commit on: a mutation observer sees a node that one render added and
 *  the next removed, which a later query would miss. */
function watchSkeleton() {
  let seen = false
  const selector = `[data-testid="${SKELETON}"]`
  const isSkeleton = (n: Node) => n instanceof Element && (n.matches(selector) || !!n.querySelector(selector))
  // The records' own nodes, not the live DOM: a skeleton that came and went
  // before this callback runs is an added node, or (when it came inside a
  // larger subtree) a removed one.
  const touched = (records: MutationRecord[]) =>
    records.some(r => [...Array.from(r.addedNodes), ...Array.from(r.removedNodes)].some(isSkeleton))
  const observer = new MutationObserver((records) => { if (touched(records)) seen = true })
  observer.observe(document.body, { childList: true, subtree: true })
  return {
    seen: () => {
      if (touched(observer.takeRecords())) seen = true
      if (document.querySelector(selector)) seen = true
      return seen
    },
    stop: () => observer.disconnect(),
  }
}

function renderPane(slot: string, historyKnown: boolean | undefined, qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: vi.fn().mockReturnValue({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
  })
  const store = configureStore({
    reducer: { dashboard: dashboardReducer, chat: chatReducer, notifications: notificationsReducer },
    preloadedState: {
      dashboard: {
        status: null, connected: true,
        slots: [{ key: slot, messages: 3, running: false, mode: '', pending_approval: false, waiting_for_input: false, last_activity_ts: undefined }],
        slotsLoaded: true,
        unreadSlots: [], refreshTrigger: 0, approvalMode: 'normal',
        subagentRunning: {}, subagentDetails: {}, subagentText: {},
      } as unknown as RootState['dashboard'],
    } as Partial<RootState>,
  })
  const pane = (known: boolean | undefined) => (
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <ThemeProvider>
          <MemoryRouter>
            <ChatPane slotKey={slot} frameless crewmate={{ name: 'bot' }} historyKnown={known} />
          </MemoryRouter>
        </ThemeProvider>
      </QueryClientProvider>
    </Provider>
  )
  const view = render(pane(historyKnown))
  return { ...view, store, qc, rerenderPane: (known: boolean | undefined) => view.rerender(pane(known)) }
}

/** React Query hands a landed page to the pane on a zero-delay timer, which an
 *  async act() does not wait for, so the skeleton leaves on a later tick. */
const skeletonGone = () => waitFor(() => expect(screen.queryByTestId(SKELETON)).toBeNull())

const reply = { role: 'assistant', content: 'hello again', cls: '', ts: '2026-11-20T10:00:00Z' }

describe('ChatPane first-load skeleton', () => {
  it('shows while a chat with history loads its first page, and goes once it lands', async () => {
    const land = holdFirstPage()
    const view = renderPane('member-has-history', true)
    expect(screen.getByTestId(SKELETON)).toBeInTheDocument()
    expect(view.container.querySelector('[data-chat-pane]')).toHaveAttribute('aria-busy', 'true')
    await land([reply])
    await skeletonGone()
    expect(view.container.querySelector('[data-chat-pane]')).not.toHaveAttribute('aria-busy')
  })

  it('goes away over a chat that loads with no rows', async () => {
    const land = holdFirstPage()
    renderPane('member-loads-empty', true)
    expect(screen.getByTestId(SKELETON)).toBeInTheDocument()
    await land([])
    await skeletonGone()
  })

  it('never shows on a later visit whose page is already cached', async () => {
    const land = holdFirstPage()
    const first = renderPane('member-revisit', true)
    await land([reply])
    first.unmount()
    const watch = watchSkeleton()
    renderPane('member-revisit', true, first.qc)
    expect(watch.seen()).toBe(false)
    watch.stop()
  })

  it.each([
    ['no history', false],
    ['unknown history', undefined],
  ])('never draws it, not even on the first render, for %s', async (_case, known) => {
    const land = holdFirstPage()
    const watch = watchSkeleton()
    renderPane(`member-${String(known)}`, known)
    expect(watch.seen()).toBe(false)
    await land([])
    expect(watch.seen()).toBe(false)
    watch.stop()
  })

  it('never draws it when the signal arrives later and says no history', async () => {
    const land = holdFirstPage()
    const watch = watchSkeleton()
    const view = renderPane('member-late-no', undefined)
    view.rerenderPane(false)
    expect(watch.seen()).toBe(false)
    await land([])
    expect(watch.seen()).toBe(false)
    watch.stop()
  })

  it('shows once a late signal says history while the page is still loading', async () => {
    const land = holdFirstPage()
    const view = renderPane('member-late-yes', undefined)
    expect(screen.queryByTestId(SKELETON)).toBeNull()
    view.rerenderPane(true)
    expect(screen.getByTestId(SKELETON)).toBeInTheDocument()
    await land([reply])
    await skeletonGone()
  })

  // A card answered or a message sent while the first page is still out: its row is the
  // chat's first, and the skeleton gives way to it.
  const liveRow = (store: ReturnType<typeof renderPane>['store'], slot: string) =>
    act(async () => { store.dispatch(sseChatMessage({ slot, role: 'assistant', content: 'live words', cls: 'msg msg-a', ts: '2026-11-20T10:05:00Z' } as Parameters<typeof sseChatMessage>[0])) })
  const bar = () => screen.queryByTestId('load-earlier-messages')
  const spinner = () => screen.queryByTestId('older-messages-loading')

  it('gives its place to the busy earlier-messages bar once a live row comes first', async () => {
    const land = holdFirstPage()
    const { store } = renderPane('member-live-first', true)
    expect(bar()).toBeNull()
    await liveRow(store, 'member-live-first')
    expect(screen.queryByTestId(SKELETON)).toBeNull()
    expect(bar()).toHaveAttribute('aria-busy', 'true')
    expect(spinner()).toBeInTheDocument()
    await land([reply])
    await waitFor(() => expect(bar()).toBeNull())
    expect(spinner()).toBeNull()
  })

  it('draws no bar over the first row of a chat with no history', async () => {
    holdFirstPage()
    const { store, rerenderPane } = renderPane('member-live-new', false)
    await liveRow(store, 'member-live-new')
    expect(bar()).toBeNull()
    // The chat's own first send marks its roster row as holding a message.
    rerenderPane(true)
    expect(bar()).toBeNull()
  })

  it('draws the bar when the host learns of the history before any row comes', async () => {
    holdFirstPage()
    const { store, rerenderPane } = renderPane('member-late-known', undefined)
    rerenderPane(true)
    await liveRow(store, 'member-late-known')
    expect(spinner()).toBeInTheDocument()
  })

  it('offers a Retry above the live rows when the first page fails', async () => {
    vi.mocked(api.chatSlotDetail).mockRejectedValueOnce(new Error('down'))
    const { store } = renderPane('member-live-failed', true)
    await liveRow(store, 'member-live-failed')
    await screen.findByTestId('chat-pane-hydrate-error')
    expect(spinner()).toBeNull()
    vi.mocked(api.chatSlotDetail).mockResolvedValue({ messages: [reply], running: false, has_more: true, total: 60, next_before: 59 } as unknown as Detail)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(bar()).toHaveAttribute('aria-busy', 'false'))
    expect(screen.queryByTestId('chat-pane-hydrate-error')).toBeNull()
  })

  it('asks for the first page ahead of the reads already waiting', async () => {
    const order: string[] = []
    const never = (name: string) => () => { order.push(name); return new Promise<Response>(() => {}) }
    let free: () => void = () => {}
    void asFrontRead(() => gatedRead('/api/x', null, () => new Promise<Response>((done) => { free = () => done(new Response(null)) })))
    for (let i = 1; i < FRONT_READ_GATE_WIDTH; i++) void asFrontRead(() => gatedRead('/api/x', null, never('out')))
    void gatedRead('/api/x', null, never('background'))
    order.length = 0
    vi.mocked(api.chatSlotDetail).mockImplementation(() => gatedRead('/api/x', null, never('first page')) as unknown as Promise<Detail>)
    renderPane('member-front', true)
    expect(order).toEqual([])
    await act(async () => { free() })
    await waitFor(() => expect(order).toEqual(['first page']))
  })

  it('offers a Retry when the first page is never answered', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    // As the transport does: a read out for good ends only when its signal is aborted.
    vi.mocked(api.chatSlotDetail).mockImplementation((_slot, _limit, _before, signal) => new Promise<Detail>((_done, fail) => { signal?.addEventListener('abort', () => fail(signal.reason)) }))
    renderPane('member-lost', true)
    await act(async () => { await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS / 2) })
    expect(screen.queryByTestId('chat-pane-hydrate-error')).toBeNull()
    vi.mocked(api.chatSlotDetail).mockResolvedValue({ messages: [reply], running: false, has_more: true, total: 60, next_before: 59 } as unknown as Detail)
    await act(async () => { await vi.advanceTimersByTimeAsync(OLDER_PAGE_DEADLINE_MS / 2 + 100) })
    await screen.findByTestId('chat-pane-hydrate-error')
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(bar()).toHaveAttribute('aria-busy', 'false'))
  })
})
