import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'
import { store } from '../store'
import { setActiveSlot } from '../store/chatSlice'
import { sseSlots } from '../store/dashboardSlice'
import type { PullRequestStatusBatch } from '../types'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
  },
}))

const WS_INSTANCES: MockWebSocket[] = []

class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn()

  constructor() { WS_INSTANCES.push(this) }

  simulateOpen() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }

  simulateMessage(data: object) {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) }))
  }
}

const URL_A = 'https://github.com/acme/repo/pull/7'
const STATUS_KEY = ['pull-request-statuses', [URL_A]] as const

/**
 * The sidebar chips and the Changes-strip detail panel read two independent
 * caches that a plain agent turn does not invalidate, so without a push they can
 * render different lifecycles for the same pull request until a manual Refresh.
 * The gateway pushes a `source_status` delta when a status changes and forces a
 * re-read at turn boundaries; these tests pin the client half.
 */
describe('useWebSocket pull-request status sync', () => {
  let qc: QueryClient
  let testStore: ReturnType<typeof createTestStore>

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    testStore = createTestStore()
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    qc.setQueryData<PullRequestStatusBatch>(STATUS_KEY, {
      statuses: { [URL_A]: { state: 'open', ci: 'running' } },
      refreshing: [URL_A],
      ttlSecs: 60,
    })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    store.dispatch(setActiveSlot(null))
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children),
    )
  }

  function connect() {
    const rendered = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    // A connected socket has had its first frame (the connect snapshot), and the
    // one branding re-read it makes; the spies below start after it.
    act(() => { ws.simulateMessage({ type: 'log', data: { level: 'info', msg: 'connected' } }) })
    return { ws, unmount: rendered.unmount }
  }

  it('patches the cached strip status from a delta without waiting for a poll', () => {
    const { ws, unmount } = connect()

    act(() => {
      ws.simulateMessage({ type: 'source_status', data: { url: URL_A, state: 'merged', origin: 'chip' } })
    })

    const batch = qc.getQueryData<PullRequestStatusBatch>(STATUS_KEY)
    expect(batch?.statuses[URL_A]).toEqual({ state: 'merged' })
    // No longer awaiting a refresh, so the panel returns to TTL pacing.
    expect(batch?.refreshing).toEqual([])
    unmount()
  })

  it('refetches the detail payload when the change came from the chip path', () => {
    const { ws, unmount } = connect()
    const invalidate = vi.spyOn(qc, 'invalidateQueries')

    act(() => {
      ws.simulateMessage({ type: 'source_status', data: { url: URL_A, ci: 'failed', origin: 'chip' } })
    })

    // The gateway dropped its full payload for this URL, so the panel must not
    // keep rendering the copy it fetched on mount (staleTime: Infinity).
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['pull-request-source', URL_A] })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['pull-request-checks', URL_A] })
    unmount()
  })

  it('refetches on a detail-origin delta so other owner windows converge', () => {
    const { ws, unmount } = connect()
    const invalidate = vi.spyOn(qc, 'invalidateQueries')

    act(() => {
      ws.simulateMessage({ type: 'source_status', data: { url: URL_A, state: 'merged', origin: 'detail' } })
    })

    // A detail-origin delta is produced by ONE window's full fetch; only that
    // window received the fresh payload. Every other owner window still holds a
    // staleTime:Infinity detail query, so it must refetch too — otherwise it
    // keeps rendering the pre-change lifecycle (the cross-window echo of the
    // very divergence this feature fixes). The initiator's refetch just hits the
    // gateway's warm cache, so it costs nothing and cannot loop.
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['pull-request-source', URL_A] })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['pull-request-checks', URL_A] })
    expect(qc.getQueryData<PullRequestStatusBatch>(STATUS_KEY)?.statuses[URL_A]).toEqual({ state: 'merged' })
    unmount()
  })

  it('ignores a delta with no usable url', () => {
    const { ws, unmount } = connect()
    const invalidate = vi.spyOn(qc, 'invalidateQueries')

    act(() => { ws.simulateMessage({ type: 'source_status', data: { state: 'merged' } }) })

    expect(invalidate).not.toHaveBeenCalled()
    expect(qc.getQueryData<PullRequestStatusBatch>(STATUS_KEY)?.statuses[URL_A]).toEqual({
      state: 'open', ci: 'running',
    })
    unmount()
  })

  it('refetches the open pull request when the active slot finishes a turn', () => {
    store.dispatch(setActiveSlot('chat-active'))
    store.dispatch(sseSlots([
      {
        key: 'chat-active', messages: 1, running: false,
        source_links: [{ provider: 'github', number: 7, label: '#7', url: URL_A }],
      },
    ] as never))
    const { ws, unmount } = connect()
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const refetch = vi.spyOn(qc, 'refetchQueries')

    act(() => { ws.simulateMessage({ type: 'chat_done', data: { slot: 'chat-active' } }) })

    // Lifecycle/CI deltas don't cover review comments or mergeability, so the
    // turn boundary itself re-reads the payload the panel is showing (the
    // MOUNTED detail query — `refetchQueries` with `type: 'active'` touches
    // nothing off-screen and marks nothing stale) and marks the slot's own
    // chips stale for their next mount.
    expect(refetch).toHaveBeenCalledWith({ queryKey: ['pull-request-source'], type: 'active' })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['pull-request-source', URL_A], refetchType: 'none' })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['pull-request-statuses'], refetchType: 'active' })
    // Never the bare family: `invalidateQueries` would mark EVERY session's
    // cached PR stale regardless of `refetchType`.
    expect(invalidate).not.toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['pull-request-source'] }))
    unmount()
  })

  it('marks only a background slot\'s OWN PRs stale, without refetching them', () => {
    store.dispatch(setActiveSlot('chat-active'))
    store.dispatch(sseSlots([
      { key: 'chat-active', messages: 1, running: false, source_links: [] },
      {
        key: 'chat-other', messages: 1, running: false,
        source_links: [
          { provider: 'github', number: 7, label: '#7', url: URL_A },
          { provider: 'github', number: 9, label: '#9', url: 'https://github.com/acme/repo/issues/9', kind: 'issue' },
        ],
      },
    ] as never))
    const { ws, unmount } = connect()
    const invalidate = vi.spyOn(qc, 'invalidateQueries')
    const refetch = vi.spyOn(qc, 'refetchQueries')

    act(() => { ws.simulateMessage({ type: 'chat_done', data: { slot: 'chat-other' } }) })

    // A background slot's detail query is staleTime:Infinity, so if its turn is
    // never marked stale it renders pre-turn data when the user later switches
    // to it. Mark it stale (refetchType: 'none') so it refetches on next mount —
    // but do NOT refetch an off-screen PR now (pure provider load), and do NOT
    // touch other sessions' PRs: an unscoped invalidation made every panel
    // reopen refetch while any chat anywhere was running.
    expect(refetch).not.toHaveBeenCalled()
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['pull-request-source', URL_A], refetchType: 'none' })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['pull-request-statuses'], refetchType: 'none' })
    expect(invalidate).not.toHaveBeenCalledWith(expect.objectContaining({ queryKey: ['pull-request-source'] }))
    expect(invalidate).not.toHaveBeenCalledWith(expect.objectContaining({ refetchType: 'active' }))
    const sourceCalls = invalidate.mock.calls.filter(([f]) => (f as { queryKey: unknown[] }).queryKey[0] === 'pull-request-source')
    expect(sourceCalls).toHaveLength(1)
    unmount()
  })

  it('leaves every detail query alone when the finished slot links no PR', () => {
    store.dispatch(setActiveSlot('chat-active'))
    store.dispatch(sseSlots([{ key: 'chat-other', messages: 1, running: false, source_links: [] }] as never))
    const { ws, unmount } = connect()
    const invalidate = vi.spyOn(qc, 'invalidateQueries')

    act(() => { ws.simulateMessage({ type: 'chat_done', data: { slot: 'chat-other' } }) })

    expect(invalidate).not.toHaveBeenCalledWith(expect.objectContaining({ queryKey: expect.arrayContaining(['pull-request-source']) }))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['pull-request-statuses'], refetchType: 'none' })
    unmount()
  })

  it('patches the sidebar chip (Redux slots) from a delta, not just react-query', () => {
    // Seed a slot that links URL_A — the sidebar renders its chip from this.
    testStore.dispatch(sseSlots([
      {
        key: 'chat-a', messages: 1, running: false,
        source_links: [{ provider: 'github', number: 7, label: '#7', url: URL_A, state: 'open', ci: 'running' }],
      },
    ] as never))
    const { ws, unmount } = connect()

    act(() => {
      ws.simulateMessage({ type: 'source_status', data: { url: URL_A, state: 'merged', ci: 'passed', origin: 'chip' } })
    })

    // BOTH caches updated: the react-query strip batch...
    expect(qc.getQueryData<PullRequestStatusBatch>(STATUS_KEY)?.statuses[URL_A]).toEqual({ state: 'merged', ci: 'passed' })
    // ...and the Redux slots the sidebar chip reads.
    const link = testStore.getState().dashboard.slots[0].source_links?.[0]
    expect(link).toMatchObject({ url: URL_A, state: 'merged', ci: 'passed' })
    unmount()
  })

  it('patches a chip in the expanded "+N" list, which the slots payload never holds', () => {
    // The expanded list is a react-query read of every link. Chips behind "+N"
    // are not in the Redux slots, so a delta for one of them only helps if it
    // lands in this cache too.
    const URL_B = 'https://github.com/acme/repo/pull/8'
    const expandedKey = ['session-source-links', 'chat-a', 'sig'] as const
    const bare = { provider: 'github' as const, number: 8, label: '#8', url: URL_B }
    qc.setQueryData(expandedKey, [
      { provider: 'github', number: 7, label: '#7', url: URL_A, state: 'open', ci: 'running' },
      bare,
    ])
    const { ws, unmount } = connect()

    act(() => {
      ws.simulateMessage({ type: 'source_status', data: { url: URL_B, state: 'merged', ci: 'passed', origin: 'chip' } })
    })

    const links = qc.getQueryData<Array<{ url: string; state?: string; ci?: string }>>(expandedKey)
    expect(links?.[1]).toMatchObject({ url: URL_B, state: 'merged', ci: 'passed' })
    // The sibling chip is untouched.
    expect(links?.[0]).toMatchObject({ url: URL_A, state: 'open', ci: 'running' })
    unmount()
  })
})
