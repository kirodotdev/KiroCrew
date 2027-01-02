import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { RECONNECT_SNAPSHOT_WAIT_MS, useWebSocket } from '../hooks/useWebSocket'
import { api } from '../api/client'
import chatReducer, { PANE_HYDRATE_LIMIT, refreshSlot, sseSubagentSpawn, sseSubagentPending, sseSubagentDone } from '../store/chatSlice'
import type { RootState } from '../store'
import { setViewedThreadSlot, _resetViewedThreadForTests } from '../lib/viewedThread'

// Track markSlotUnread dispatches (normalized to the slot key: the payload
// widened to `{slot, ts}` for the read-watermark, and these specs pin WHICH
// slots get marked, not the watermark itself)
const markSlotUnreadCalls: string[] = []

vi.mock('../store/dashboardSlice', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../store/dashboardSlice')>()
  return {
    ...actual,
    markSlotUnread: (slot: string | { slot: string; ts?: string }) => {
      markSlotUnreadCalls.push(typeof slot === 'string' ? slot : slot.slot)
      return actual.markSlotUnread(slot)
    },
  }
})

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

  constructor() {
    WS_INSTANCES.push(this)
  }

  simulateOpen() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }

  simulateMessage(data: object) {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) }))
  }
}

describe('useWebSocket reconnect unread suppression', () => {
  let testStore: ReturnType<typeof createTestStore>

  beforeEach(() => {
    vi.clearAllMocks()
    markSlotUnreadCalls.length = 0
    WS_INSTANCES.length = 0
    testStore = createTestStore({
      chat: { activeSlot: 'chat-active', slotMessages: {}, slotRun: {}, slotHydrated: {}, slotActivity: {} } as RootState['chat'],
    })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    // Unconditional, because the fake-timer installs in this file are restored
    // INLINE at the end of the tests that need them. An assertion that fails
    // before its restore line leaves fake timers installed for every LATER test
    // here, so one real failure reports as a cascade of unrelated ones and the
    // real cause is buried. Idempotent when timers were never faked.
    vi.useRealTimers()
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children)
    )
  }

  it('drops the cards an authoritative snapshot replay does not name', () => {
    vi.useFakeTimers()
    testStore = createTestStore({
      chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: 'chat-active' },
    })
    testStore.dispatch(sseSubagentSpawn({ slot: 'chat-active', id: 'stale-active', task: 'Old active task', agent: 'kirocrew' }))
    testStore.dispatch(sseSubagentSpawn({ slot: 'chat-other', id: 'stale-background', task: 'Old background task', agent: 'kirocrew' }))

    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws1 = WS_INSTANCES[0]
    act(() => { ws1.simulateOpen() })
    // Held until the replay ends: a replay that names a card reconciles into it.
    expect(testStore.getState().chat.subagents['stale-active']).toBeDefined()
    act(() => { ws1.simulateMessage({ type: 'subagent_replay_done', data: {} }) })

    expect(testStore.getState().chat.subagents).toEqual({})
    expect(testStore.getState().chat.slotActivity['chat-other']?.subagents).toEqual({})

    act(() => {
      ws1.simulateMessage({
        type: 'subagent_snapshot',
        data: { id: 'live-1', slot: 'chat-active', task: 'Live task', agent: 'kirocrew', streaming: '', last_tool: '', started: Date.now() / 1000 },
      })
    })
    expect(testStore.getState().chat.subagents['live-1']?.status).toBe('running')

    act(() => { ws1.onclose?.(new CloseEvent('close')) })
    act(() => { vi.advanceTimersByTime(2000) })
    const ws2 = WS_INSTANCES[1]
    act(() => { ws2.simulateOpen() })

    act(() => {
      ws2.simulateMessage({
        type: 'subagent_snapshot',
        data: { id: 'live-2', slot: 'chat-active', task: 'Current live task', agent: 'kirocrew', streaming: '', last_tool: '', started: Date.now() / 1000 },
      })
      ws2.simulateMessage({ type: 'subagent_replay_done', data: {} })
    })
    expect(testStore.getState().chat.subagents['live-2']?.status).toBe('running')
    expect(testStore.getState().chat.subagents['live-1']).toBeUndefined()

    unmount()
    vi.useRealTimers()
  })

  it('stores what the replay left out of a slot, and the next connection clears it', () => {
    vi.useFakeTimers()
    testStore = createTestStore({
      chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: 'chat-active' },
    })
    const first = renderHook(() => useWebSocket(), { wrapper })
    const ws1 = WS_INSTANCES[0]
    act(() => { ws1.simulateOpen() })
    act(() => {
      ws1.simulateMessage({ type: 'subagent_replay_truncated', data: { slots: { 'chat-active': { n: 14, at_least: false } } } })
    })
    expect(testStore.getState().chat.subagentReplayCut).toEqual({ 'chat-active': { n: 14, atLeast: false } })
    first.unmount()

    // A new connection subscribes again, and its replay says again what it cuts.
    const second = renderHook(() => useWebSocket(), { wrapper })
    act(() => { WS_INSTANCES[1].simulateOpen() })
    expect(testStore.getState().chat.subagentReplayCut).toEqual({})
    second.unmount()
    vi.useRealTimers()
  })

  it('preserves pending spawn-approval cards through the reconnect clear', () => {
    vi.useFakeTimers()
    testStore = createTestStore({
      chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: 'chat-active' },
    })
    // A running card (has a backend record, will be re-hydrated by replay) and a
    // pending spawn-approval card (no backend SubagentInfo yet, so nothing replays it).
    testStore.dispatch(sseSubagentSpawn({ slot: 'chat-active', id: 'stale-running', task: 'Old task', agent: 'kirocrew' }))
    testStore.dispatch(sseSubagentPending({ slot: 'chat-active', id: 'spawn:pending-1', task: 'Awaiting approval', approval_id: 'appr-1' }))

    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws1 = WS_INSTANCES[0]
    act(() => { ws1.simulateOpen() })
    act(() => { ws1.simulateMessage({ type: 'subagent_replay_done', data: {} }) })

    // Running card is cleared; the pending approval card survives with its approval_id intact.
    expect(testStore.getState().chat.subagents['stale-running']).toBeUndefined()
    const pending = testStore.getState().chat.subagents['spawn:pending-1']
    expect(pending?.status).toBe('pending')
    expect(pending?.approval_id).toBe('appr-1')

    unmount()
    vi.useRealTimers()
  })

  it('hydrates a native card that completed while disconnected as a terminal done card', () => {
    vi.useFakeTimers()
    testStore = createTestStore({
      chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: 'chat-active' },
    })
    // A native card is live before the drop.
    testStore.dispatch(sseSubagentSpawn({ slot: 'chat-active', id: 'native:s1', task: 'Summarize', agent: 'worker' }))

    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws1 = WS_INSTANCES[0]
    act(() => { ws1.simulateOpen() })
    // Reconnect holds the running card until its replay item arrives.
    act(() => { ws1.onclose?.(new CloseEvent('close')) })
    act(() => { vi.advanceTimersByTime(2000) })
    const ws2 = WS_INSTANCES[1]
    act(() => { ws2.simulateOpen() })
    expect(testStore.getState().chat.subagents['native:s1']?.status).toBe('running')

    // The gateway replays the completion (it finished while the socket was down)
    // as a subagent_done — the card turns terminal and survives the replay's end.
    act(() => {
      ws2.simulateMessage({
        type: 'subagent_done',
        data: { slot: 'chat-active', id: 'native:s1', elapsed: 3, task: 'Summarize', agent: 'worker', result: 'done feed' },
      })
    })
    const done = testStore.getState().chat.subagents['native:s1']
    expect(done?.status).toBe('done')
    expect(done?.elapsed).toBe(3)
    expect(done?.task).toBe('Summarize')
    // Native cards cannot lazy-load from disk, so the replayed result must be
    // preserved inline on the rebuilt terminal card.
    expect(done?.result).toBe('done feed')

    // Subscription starts before replay, so a live completion can arrive before
    // a stale running snapshot captured for the same card. Terminal state is
    // monotonic and must retain its result and elapsed time.
    act(() => {
      ws2.simulateMessage({
        type: 'subagent_snapshot',
        data: { id: 'native:s1', slot: 'chat-active', task: 'Summarize', agent: 'worker', streaming: 'stale', last_tool: 'read', started: Date.now() / 1000 },
      })
    })
    const afterStaleSnapshot = testStore.getState().chat.subagents['native:s1']
    expect(afterStaleSnapshot?.status).toBe('done')
    expect(afterStaleSnapshot?.elapsed).toBe(3)
    expect(afterStaleSnapshot?.result).toBe('done feed')
    // The replay named it, so its end keeps the card.
    act(() => { ws2.simulateMessage({ type: 'subagent_replay_done', data: {} }) })
    expect(testStore.getState().chat.subagents['native:s1']?.status).toBe('done')

    unmount()
    vi.useRealTimers()
  })

  it('stores done result inline for native cards but not managed cards', () => {
    testStore = createTestStore({
      chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: 'chat-active' },
    })
    // Native card: result stored inline (no SubagentManager record to disk-load).
    testStore.dispatch(sseSubagentDone({ slot: 'chat-active', id: 'native:s9', elapsed: 2, task: 'T', agent: 'w', result: 'native feed' }))
    expect(testStore.getState().chat.subagents['native:s9']?.result).toBe('native feed')
    // Managed card: result left unset so the memory-friendly DiskLoader path is
    // preserved even though the event carries a (potentially large) result.
    testStore.dispatch(sseSubagentDone({ slot: 'chat-active', id: 'mgr-1', elapsed: 2, task: 'T', agent: 'w', result: 'x'.repeat(50000) }))
    expect(testStore.getState().chat.subagents['mgr-1']?.result).toBeUndefined()
  })

  /** First connect, a drop and the reconnect's open; returns the new socket. */
  function reconnect(): MockWebSocket {
    const ws1 = WS_INSTANCES[0]
    act(() => { ws1.simulateOpen() })
    act(() => { ws1.onclose?.(new CloseEvent('close')) })
    act(() => { vi.advanceTimersByTime(2000) }) // reconnect backoff
    const ws2 = WS_INSTANCES[1]
    expect(ws2).toBeDefined()
    vi.mocked(api.chatSlots).mockClear()
    act(() => { ws2.simulateOpen() }) // triggers reconnect path (wasConnectedRef = true)
    return ws2
  }

  const otherMessage = (ts: string) =>
    ({ type: 'chat_message', data: { slot: 'chat-other', role: 'assistant', content: 'm' + ts, ts } })

  it('suppresses markSlotUnread from the reconnect until its connect snapshot', () => {
    vi.useFakeTimers()
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })

    // First connect
    const ws1 = WS_INSTANCES[0]
    act(() => { ws1.simulateOpen() })

    // Verify normal messages DO mark unread
    act(() => { ws1.simulateMessage(otherMessage('1')) })
    expect(markSlotUnreadCalls).toContain('chat-other')
    markSlotUnreadCalls.length = 0

    const ws2 = reconnect()

    // Messages during reconnect window should NOT mark unread
    act(() => {
      ws2.simulateMessage(otherMessage('2'))
      ws2.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-other', content: 'chunk', seq: 1 } })
    })
    expect(markSlotUnreadCalls).toEqual([])

    // The connect snapshot ends the window: messages mark unread again.
    act(() => { ws2.simulateMessage({ type: 'slots', data: [{ key: 'chat-active' }, { key: 'chat-other' }] }) })
    act(() => { ws2.simulateMessage(otherMessage('3')) })
    expect(markSlotUnreadCalls).toContain('chat-other')

    unmount()
  })

  it('a reconnect takes the slot list from its connect snapshot and reads none over HTTP', () => {
    vi.useFakeTimers()
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws2 = reconnect()
    act(() => { ws2.simulateMessage({ type: 'slots', data: [{ key: 'chat-active' }, { key: 'chat-other' }] }) })
    expect(testStore.getState().dashboard.slots.map(s => s.key)).toEqual(['chat-active', 'chat-other'])
    // Past the snapshot wait: nothing is read, the snapshot already settled it.
    act(() => { vi.advanceTimersByTime(RECONNECT_SNAPSHOT_WAIT_MS) })
    expect(api.chatSlots).not.toHaveBeenCalled()
    unmount()
  })

  it('an empty connect snapshot is read once over HTTP, and the window ends when that read settles', async () => {
    vi.useFakeTimers()
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws2 = reconnect()
    let answer!: (rows: unknown) => void
    const read = new Promise(resolve => { answer = resolve })
    vi.mocked(api.chatSlots).mockReturnValueOnce(read as never)
    expect(api.chatSlots).not.toHaveBeenCalled()

    act(() => { ws2.simulateMessage({ type: 'slots', data: [] }) })
    expect(api.chatSlots).toHaveBeenCalledTimes(1)
    act(() => { ws2.simulateMessage(otherMessage('2')) })
    expect(markSlotUnreadCalls).toEqual([])

    // The window ends once the read settles: each try below is one more live
    // message, suppressed until then.
    await act(async () => {
      answer([])
      await read
      await vi.waitFor(() => {
        ws2.simulateMessage(otherMessage('3'))
        expect(markSlotUnreadCalls).toContain('chat-other')
      })
    })
    expect(api.chatSlots).toHaveBeenCalledTimes(1)
    unmount()
  })

  it('a reconnect with no connect snapshot reads the slot list once the wait runs out', () => {
    vi.useFakeTimers()
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    reconnect()
    act(() => { vi.advanceTimersByTime(RECONNECT_SNAPSHOT_WAIT_MS - 1) })
    expect(api.chatSlots).not.toHaveBeenCalled()
    act(() => { vi.advanceTimersByTime(1) })
    expect(api.chatSlots).toHaveBeenCalledTimes(1)
    unmount()
  })

  it('a first connect with no list asks the socket for one', () => {
    vi.useFakeTimers()
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    const resyncs = () => ws.send.mock.calls.filter(([m]) => JSON.parse(m as string).type === 'slots_resync').length
    act(() => { vi.advanceTimersByTime(RECONNECT_SNAPSHOT_WAIT_MS - 1) })
    expect(resyncs()).toBe(0)
    act(() => { vi.advanceTimersByTime(1) })
    expect(resyncs()).toBe(1)
    unmount()
  })

  it('a reconnect with no connect snapshot asks the socket once for a list, which drops a chat closed meanwhile', async () => {
    vi.useFakeTimers()
    testStore = createTestStore({ chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: 'chat-active' } })
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const [active, other] = [{ key: 'chat-active' }, { key: 'chat-other' }]
    act(() => { WS_INSTANCES[0].simulateMessage({ type: 'slots', data: [active, other] }) })
    const ws2 = reconnect()
    const resyncs = () => ws2.send.mock.calls.filter(([m]) => JSON.parse(m as string).type === 'slots_resync').length
    const listed = () => testStore.getState().dashboard.slots.map(s => s.key)
    const reply = Promise.resolve([active])
    vi.mocked(api.chatSlots).mockReturnValueOnce(reply as never)
    act(() => { vi.advanceTimersByTime(RECONNECT_SNAPSHOT_WAIT_MS - 1) })
    expect(resyncs()).toBe(0)
    act(() => { vi.advanceTimersByTime(1) })
    expect(resyncs()).toBe(1)
    await act(async () => { await vi.waitFor(() => { expect(testStore.getState().dashboard.slotsLoaded).toBe(true) }) })
    // The reply carries no label, so the chat it leaves out may still be on its way.
    expect(listed().sort()).toEqual(['chat-active', 'chat-other'])
    expect(testStore.getState().dashboard.slotsAwaitSocketList).toBe(true)

    act(() => { ws2.simulateMessage({ type: 'slots', data: [active], slotsSeq: 1 }) })
    expect(testStore.getState().dashboard.slotsAwaitSocketList).toBe(false)
    expect(listed()).toEqual(['chat-active'])
    act(() => { vi.advanceTimersByTime(RECONNECT_SNAPSHOT_WAIT_MS) })
    expect(resyncs()).toBe(1)
    unmount()
  })
})

describe('unread fires on chat_done not chat_chunk', () => {
  let testStore: ReturnType<typeof createTestStore>

  beforeEach(() => {
    vi.clearAllMocks()
    markSlotUnreadCalls.length = 0
    WS_INSTANCES.length = 0
    testStore = createTestStore({
      chat: { activeSlot: 'chat-active', slotMessages: {}, slotRun: {}, slotHydrated: {}, slotActivity: {} } as RootState['chat'],
    })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    // Unconditional, because the fake-timer installs in this file are restored
    // INLINE at the end of the tests that need them. An assertion that fails
    // before its restore line leaves fake timers installed for every LATER test
    // here, so one real failure reports as a cascade of unrelated ones and the
    // real cause is buried. Idempotent when timers were never faked.
    vi.useRealTimers()
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children)
    )
  }

  it('chat_chunk on non-active slot does NOT mark unread', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-other', content: 'thinking...', seq: 1 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-other', content: 'more thinking', seq: 2 } })
    })
    expect(markSlotUnreadCalls).toEqual([])
    unmount()
  })

  it('chat_done on non-active slot DOES mark unread', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => {
      ws.simulateMessage({ type: 'chat_done', data: { slot: 'chat-other' } })
    })
    expect(markSlotUnreadCalls).toContain('chat-other')
    unmount()
  })

  it('chat_done on active slot does NOT mark unread', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => {
      ws.simulateMessage({ type: 'chat_done', data: { slot: 'chat-active' } })
    })
    expect(markSlotUnreadCalls).toEqual([])
    unmount()
  })
})

describe('unread-marker honours the thread a non-chat surface is showing', () => {
  // The Crew Members page mounts a member thread without moving
  // `chat.activeSlot`; it registers the thread in `viewedThread` instead. A
  // message landing there is being watched, so it must not be flagged --
  // flagging it lit the parent dashboard's crew-tab badge for one render on
  // every message (the page's read effect then cleared it): a flicker.
  let testStore: ReturnType<typeof createTestStore>

  beforeEach(() => {
    vi.clearAllMocks()
    markSlotUnreadCalls.length = 0
    WS_INSTANCES.length = 0
    _resetViewedThreadForTests()
    testStore = createTestStore({
      chat: { activeSlot: 'chat-active', slotMessages: {}, slotRun: {}, slotHydrated: {}, slotActivity: {} } as RootState['chat'],
    })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    _resetViewedThreadForTests()
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children)
    )
  }

  it('chat_message in the registered thread does NOT mark unread', () => {
    setViewedThreadSlot('member-oncall')
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => {
      ws.simulateMessage({ type: 'chat_message', data: { slot: 'member-oncall', role: 'assistant', content: 'hi', ts: '1' } })
    })
    expect(markSlotUnreadCalls).toEqual([])
    unmount()
  })

  it('chat_done in the registered thread does NOT mark unread', () => {
    setViewedThreadSlot('member-oncall')
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => {
      ws.simulateMessage({ type: 'chat_done', data: { slot: 'member-oncall' } })
    })
    expect(markSlotUnreadCalls).toEqual([])
    unmount()
  })

  it('the registration is per slot: other slots still mark unread, and chat.activeSlot still counts', () => {
    setViewedThreadSlot('member-oncall')
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => {
      ws.simulateMessage({ type: 'chat_message', data: { slot: 'member-research', role: 'assistant', content: 'hi', ts: '1' } })
      ws.simulateMessage({ type: 'chat_message', data: { slot: 'chat-active', role: 'assistant', content: 'hi', ts: '2' } })
    })
    expect(markSlotUnreadCalls).toEqual(['member-research'])
    unmount()
  })

  it('once the registration is retired the thread marks unread again', () => {
    setViewedThreadSlot('member-oncall')
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    _resetViewedThreadForTests()

    act(() => {
      ws.simulateMessage({ type: 'chat_message', data: { slot: 'member-oncall', role: 'assistant', content: 'hi', ts: '1' } })
    })
    expect(markSlotUnreadCalls).toEqual(['member-oncall'])
    unmount()
  })
})

describe('chat-stream-perf: chunk coalescing + background cache warm', () => {
  let testStore: ReturnType<typeof createTestStore>
  let rafCbs: FrameRequestCallback[]

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    rafCbs = []
    testStore = createTestStore({ chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: 'chat-active' } })
    vi.stubGlobal('WebSocket', MockWebSocket)
    // Capture rAF callbacks instead of running them, so we can prove that
    // multiple chunks within a frame coalesce into a single flush.
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { rafCbs.push(cb); return rafCbs.length })
  })

  afterEach(() => { vi.unstubAllGlobals() })

  function wrapper({ children }: { children: React.ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children))
  }

  /** Seed the active slot's replay floor the way production does: a refresh
   *  snapshot whose trailing streaming row carries the newest folded seq. The
   *  reducer raises `lastChunkSeq` from it and later drops batched parts at or
   *  below that floor. */
  const snapshotWithFloor = (seq: number) => refreshSlot.fulfilled({
    key: 'chat-active', running: true, hasMore: false, total: 1, queue: [], stopping: false,
    messages: [{ role: 'streaming', content: 'SNAPSHOT', cls: 'msg msg-a', seq }],
  }, 'r1', 'chat-active')

  it('coalesces multiple chunks in a frame into one deferred flush', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'a', seq: 1 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'b', seq: 2 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'c', seq: 3 } })
    })
    // Deferred: nothing in the store yet, and only one flush scheduled for the 3 chunks.
    expect(testStore.getState().chat.messages.find(m => m.role === 'streaming')).toBeUndefined()
    expect(rafCbs.length).toBe(1)

    act(() => { rafCbs[0](0) })
    const streaming = testStore.getState().chat.messages.find(m => m.role === 'streaming')
    expect(streaming?.content).toBe('abc')
    unmount()
  })

  it('a buffered chunk a later snapshot already covers is dropped by the reducer at flush', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    // A chunk arrives first, so the buffer entry exists and nothing has flushed.
    act(() => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'a', seq: 1 } })
    })
    // The slot is then refreshed by a snapshot whose trailing streaming row
    // already holds text up to seq 3 (a variant switch keeps the entry alive).
    act(() => { testStore.dispatch(snapshotWithFloor(3)) })
    expect(testStore.getState().chat.lastChunkSeq).toBe(3)
    act(() => {
      // seq 2 and 3 are replays of text the snapshot already contains; seq 4 is new.
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'b', seq: 2 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'c', seq: 3 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'd', seq: 4 } })
    })
    act(() => { rafCbs.forEach(cb => cb(0)) })
    const streaming = testStore.getState().chat.messages.find(m => m.role === 'streaming')
    // 'a' (seq 1) was still buffered when the snapshot with floor 3 arrived, so
    // the snapshot already holds it and the buffered copy is discarded; of the
    // later chunks only 'd' may be appended, onto the snapshot's own row.
    expect(streaming?.content).toBe('SNAPSHOTd')
    expect(testStore.getState().chat.lastChunkSeq).toBe(4)
    unmount()
  })

  it('a snapshot that covers only part of the buffer drops exactly the covered chunks', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    // Chunks 1..3 are buffered and nothing has flushed.
    act(() => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'a', seq: 1 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'b', seq: 2 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'c', seq: 3 } })
    })
    // A refreshed snapshot holds text up to seq 2 only: 'a' and 'b' are covered,
    // 'c' is not and must still reach the transcript.
    act(() => { testStore.dispatch(snapshotWithFloor(2)) })
    act(() => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'd', seq: 4 } })
    })
    act(() => { rafCbs.forEach(cb => cb(0)) })
    const streaming = testStore.getState().chat.messages.find(m => m.role === 'streaming')
    expect(streaming?.content).toBe('SNAPSHOTcd')
    unmount()
  })

  it('a snapshot that lands after the chunks but before the frame still governs the flush', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    act(() => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'a', seq: 1 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'b', seq: 2 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'c', seq: 3 } })
    })
    // No further chunk arrives; the refreshed snapshot (floor 2) lands during
    // the requestAnimationFrame window. The reducer applies the floor when the
    // batched frame is dispatched, so the covered parts never reach the row.
    act(() => { testStore.dispatch(snapshotWithFloor(2)) })
    act(() => { rafCbs.forEach(cb => cb(0)) })
    const streaming = testStore.getState().chat.messages.find(m => m.role === 'streaming')
    expect(streaming?.content).toBe('SNAPSHOTc')
    unmount()
  })

  it('flushes buffered chunks before finalizing on chat_done', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    act(() => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'hello ', seq: 1 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'world', seq: 2 } })
      // No rAF run; chat_done must flush synchronously so content isn't lost.
      ws.simulateMessage({ type: 'chat_done', data: { slot: 'chat-active' } })
    })
    const assistant = testStore.getState().chat.messages.find(m => m.role === 'assistant')
    expect(assistant?.content).toBe('hello world')
    unmount()
  })

  it('warms the per-slot cache when a background slot finishes', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    ;(api.chatSlotDetail as ReturnType<typeof vi.fn>).mockClear()

    act(() => { ws.simulateMessage({ type: 'chat_done', data: { slot: 'chat-other' } }) })
    // The background warm is bounded (see PANE_HYDRATE_LIMIT); the active slot
    // still hydrates unbounded.
    expect(api.chatSlotDetail).toHaveBeenCalledWith('chat-other', PANE_HYDRATE_LIMIT)
    unmount()
  })

  it('surfaces a missed-chunk marker when buffered chunks have a seq gap', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })

    // seq jumps 1 -> 4: the buffer (not the reducer, since these coalesce into
    // one batched dispatch) must inline the gap marker for the 2 missed chunks.
    act(() => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'a', seq: 1 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'b', seq: 4 } })
    })
    act(() => { rafCbs[0](0) })
    const streaming = testStore.getState().chat.messages.find(m => m.role === 'streaming')
    expect(streaming?.content).toBe('a\n[2 chunk(s) missed]\nb')
    unmount()
  })

  it('falls back to setTimeout to flush when requestAnimationFrame is unavailable', () => {
    vi.stubGlobal('requestAnimationFrame', undefined)
    vi.useFakeTimers()
    try {
      const { unmount } = renderHook(() => useWebSocket(), { wrapper })
      const ws = WS_INSTANCES[0]
      act(() => { ws.simulateOpen() })
      act(() => {
        ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'x', seq: 1 } })
      })
      // Not flushed until the timer fires.
      expect(testStore.getState().chat.messages.find(m => m.role === 'streaming')).toBeUndefined()
      act(() => { vi.advanceTimersByTime(16) })
      expect(testStore.getState().chat.messages.find(m => m.role === 'streaming')?.content).toBe('x')
      unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('flushes buffered chunks before finalizing on chat_segment', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    act(() => {
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'hello ', seq: 1 } })
      ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'world', seq: 2 } })
      // No rAF run; chat_segment must flush synchronously so content isn't lost
      // before the streaming message is finalized into an assistant message.
      ws.simulateMessage({ type: 'chat_segment', data: { slot: 'chat-active' } })
    })
    const finalized = testStore.getState().chat.messages.find(m => m.role === 'assistant')
    expect(finalized?.content).toBe('hello world')
    unmount()
  })

  it('cancels a pending chunk flush on unmount', () => {
    const cancelSpy = vi.fn()
    vi.stubGlobal('cancelAnimationFrame', cancelSpy)
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    // Buffer a chunk → schedules a rAF flush (id = rafCbs.length = 1) we never run.
    act(() => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'x', seq: 1 } }) })
    expect(rafCbs.length).toBe(1)
    act(() => { unmount() })
    expect(cancelSpy).toHaveBeenCalledWith(1)
  })

  it('cancels a pending chunk flush on reconnect', () => {
    const cancelSpy = vi.fn()
    vi.stubGlobal('cancelAnimationFrame', cancelSpy)
    vi.useFakeTimers()
    // Re-install the capturing rAF stub over vitest's fake-timer rAF so the
    // pending frame id is deterministic (rafCbs.length).
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { rafCbs.push(cb); return rafCbs.length })
    try {
      const { unmount } = renderHook(() => useWebSocket(), { wrapper })
      const ws1 = WS_INSTANCES[0]
      act(() => { ws1.simulateOpen() })
      // Buffer a chunk → schedules a rAF flush (id = 1) we never run.
      act(() => { ws1.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'x', seq: 1 } }) })
      expect(rafCbs.length).toBe(1)
      // Disconnect → reconnect: the reconnect branch must cancel the pending frame.
      act(() => { ws1.onclose?.(new CloseEvent('close')) })
      act(() => { vi.advanceTimersByTime(2000) })
      const ws2 = WS_INSTANCES[1]
      act(() => { ws2.simulateOpen() })
      expect(cancelSpy).toHaveBeenCalledWith(1)
      unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('cancels a pending scheduled frame when flushed synchronously (no orphaned flush)', () => {
    const cancelSpy = vi.fn()
    vi.stubGlobal('cancelAnimationFrame', cancelSpy)
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    // Buffer a chunk → schedules a rAF flush (id = 1) we never run directly.
    act(() => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'hi', seq: 1 } }) })
    expect(rafCbs.length).toBe(1)
    // A synchronous flush (chat_done) must cancel the still-pending frame so it
    // can't fire a stale flush after the buffer is drained.
    act(() => { ws.simulateMessage({ type: 'chat_done', data: { slot: 'chat-active' } }) })
    expect(cancelSpy).toHaveBeenCalledWith(1)
    // And if the (now-cancelled) frame somehow still fires, it is a harmless
    // no-op: buffer already drained, so no duplicate/extra content.
    const before = testStore.getState().chat.messages.find(m => m.role === 'assistant')?.content
    act(() => { rafCbs[0](0) })
    expect(testStore.getState().chat.messages.find(m => m.role === 'assistant')?.content).toBe(before)
    expect(testStore.getState().chat.messages.filter(m => m.role === 'streaming')).toHaveLength(0)
    unmount()
  })

  it('skips slots with no buffered content on flush (empty-entry guard)', () => {
    const { unmount } = renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    // Active slot buffers + flushes; its buffer entry is retained but emptied.
    act(() => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'A', seq: 1 } }) })
    act(() => { rafCbs[0](0) })
    expect(testStore.getState().chat.messages.find(m => m.role === 'streaming')?.content).toBe('A')
    // A second flush (triggered by a different slot) iterates the now-empty
    // active entry — the guard `continue`s, so no empty re-dispatch duplicates it.
    act(() => { ws.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-bg', content: 'B', seq: 1 } }) })
    act(() => { rafCbs[1](0) })
    expect(testStore.getState().chat.messages.find(m => m.role === 'streaming')?.content).toBe('A')
    unmount()
  })

  it('a fresh buffer entry after reconnect does not re-append chunks the snapshot holds', () => {
    vi.useFakeTimers()
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { rafCbs.push(cb); return rafCbs.length })
    try {
      const { unmount } = renderHook(() => useWebSocket(), { wrapper })
      const ws1 = WS_INSTANCES[0]
      act(() => { ws1.simulateOpen() })
      // Disconnect → reconnect clears the buffer, so the next chunk builds a
      // FRESH entry with no delivery seq of its own.
      act(() => { ws1.onclose?.(new CloseEvent('close')) })
      act(() => { vi.advanceTimersByTime(2000) })
      const ws2 = WS_INSTANCES[1]
      act(() => { ws2.simulateOpen() })
      // The reconnect refresh lands: the snapshot already holds "Hello wor" and
      // says the newest chunk folded into it is seq 3. The reducer raises the
      // slot's replay floor from that row.
      const refreshed = refreshSlot.fulfilled({
        key: 'chat-active', running: true, hasMore: false, total: 2, queue: [], stopping: false,
        messages: [
          { role: 'user', content: 'hi', cls: '', meta: { mid: 'u1' } },
          { role: 'streaming', content: 'Hello wor', cls: 'msg msg-a', seq: 3 },
        ],
      }, 'r1', 'chat-active')
      act(() => { testStore.dispatch(refreshed) })
      expect(testStore.getState().chat.lastChunkSeq).toBe(3)
      // The frames that raced the snapshot are batched by the flush buffer and
      // handed to the reducer with each part's seq; the reducer drops the parts
      // at or below the floor and appends only the rest.
      act(() => {
        ws2.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'Hello ', seq: 2 } })
        ws2.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'wor', seq: 3 } })
        ws2.simulateMessage({ type: 'chat_chunk', data: { slot: 'chat-active', content: 'ld', seq: 4 } })
      })
      act(() => { for (const cb of rafCbs.splice(0)) cb(0) })
      const streaming = testStore.getState().chat.messages.filter(m => m.role === 'streaming')
      expect(streaming).toHaveLength(1)
      expect(streaming[0].content).toBe('Hello world')
      unmount()
    } finally {
      vi.useRealTimers()
    }
  })
})
