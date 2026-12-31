/**
 * Sub-agent frames for a session that is not open defer their store
 * notification to one per frame (lib/streamBatch.ts), as the chat-stream
 * frames beside them do: the reducer runs at dispatch, so the sub-agent state
 * is current at once, but subscribers hear about it on the next frame. The
 * open session's sub-agent frames still notify at dispatch, so its cards
 * render on the frame the event arrives.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { SHOULD_AUTOBATCH } from '@reduxjs/toolkit'
import { useWebSocket } from '../hooks/useWebSocket'
import { batchedUnlessAnyOpen } from '../lib/streamBatch'
import { store as globalStore } from '../store'
import { setActiveSlot, clearSlotState, setSlotStatusDetail } from '../store/chatSlice'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockReturnValue(new Promise(() => {})),  // never resolves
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

const OPEN = 'slot-open'
const BACKGROUND = 'slot-background'
const OTHER = 'slot-other'

describe('batchedUnlessAnyOpen', () => {
  afterEach(() => { globalStore.dispatch(setActiveSlot(null)) })

  it('leaves an action untagged when any entry names the open slot', () => {
    globalStore.dispatch(setActiveSlot(OPEN))
    const action = setSlotStatusDetail({ slot: OPEN, kind: 'streaming', ts: 1 })
    expect(batchedUnlessAnyOpen([BACKGROUND, OPEN], action)).toBe(action)
    expect(batchedUnlessAnyOpen([OPEN], action)).toBe(action)
    // An entry with no slot reads as open, as batchedUnlessOpen treats a
    // slotless action.
    expect(batchedUnlessAnyOpen([BACKGROUND, undefined], action)).toBe(action)
  })

  it('tags an action naming only background slots, and an empty one', () => {
    globalStore.dispatch(setActiveSlot(OPEN))
    const action = setSlotStatusDetail({ slot: BACKGROUND, kind: 'streaming', ts: 1 })
    expect(batchedUnlessAnyOpen([BACKGROUND, OTHER], action).meta).toEqual({ [SHOULD_AUTOBATCH]: true })
    expect(batchedUnlessAnyOpen([], action).meta).toEqual({ [SHOULD_AUTOBATCH]: true })
  })
})

describe('useWebSocket defers notifications for background sub-agent frames', () => {
  let queryClient: QueryClient
  let rafQueue: FrameRequestCallback[]
  let notifications: number
  let unsubscribe: () => void

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    rafQueue = []
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
    // The stream buffers' frames are hand-run by runFrames(). The store's own
    // deferred notification captured the real scheduler when it was created,
    // so it is not held in this queue.
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { rafQueue.push(cb); return rafQueue.length })
    vi.stubGlobal('cancelAnimationFrame', (id: number) => { rafQueue[id - 1] = () => {} })
  })

  afterEach(() => {
    unsubscribe?.()
    vi.unstubAllGlobals()
    globalStore.dispatch(clearSlotState())
    globalStore.dispatch(setActiveSlot(null))
  })

  function mount() {
    function wrapper({ children }: { children: React.ReactNode }) {
      return createElement(Provider, {
        store: globalStore,
        children: createElement(QueryClientProvider, { client: queryClient }, children),
      })
    }
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    globalStore.dispatch(clearSlotState())
    globalStore.dispatch(setActiveSlot(OPEN))
    notifications = 0
    unsubscribe = globalStore.subscribe(() => { notifications++ })
    return ws
  }

  const runFrames = () => {
    act(() => {
      while (rafQueue.length) rafQueue.splice(0).forEach(cb => cb(performance.now()))
    })
  }

  const spawn = (slot: string, id: string) => ({ type: 'subagent_spawn', data: { slot, id, task: 'do a thing', agent: 'kirocrew' } })
  const tool = (slot: string, id: string, name: string) => ({ type: 'subagent_tool', data: { slot, id, tool: name, tool_count: 1 } })
  const done = (slot: string, id: string) => ({ type: 'subagent_done', data: { slot, id, elapsed: 2, outcome: 'completed' as const } })

  /** A background slot keeps its agents in slotActivity, not the flat map. */
  const bgAgent = (slot: string, id: string) => globalStore.getState().chat.slotActivity[slot]?.subagents?.[id]
  const openAgent = (id: string) => globalStore.getState().chat.subagents[id]

  it('a background spawn and tool call update state at once and notify later', async () => {
    const ws = mount()
    act(() => {
      ws.simulateMessage(spawn(BACKGROUND, 'a1'))
      ws.simulateMessage(tool(BACKGROUND, 'a1', 'execute_bash'))
    })
    // Sub-agent state is unchanged by the deferral: the reducer ran at dispatch.
    expect(bgAgent(BACKGROUND, 'a1')?.task).toBe('do a thing')
    expect(bgAgent(BACKGROUND, 'a1')?.status).toBe('tool')
    expect(bgAgent(BACKGROUND, 'a1')?.lastTool).toBe('execute_bash')
    expect(notifications).toBe(0)
    // The deferred notification arrives on its own. The mounted hook's own
    // startup requests may dispatch too, so this counts at least one.
    await vi.waitFor(() => expect(notifications).toBeGreaterThanOrEqual(1), { timeout: 2000, interval: 5 })
  })

  it('an open-slot spawn and tool call notify at dispatch', () => {
    const ws = mount()
    act(() => { ws.simulateMessage(spawn(OPEN, 'a1')) })
    expect(notifications).toBe(1)
    act(() => { ws.simulateMessage(tool(OPEN, 'a1', 'execute_bash')) })
    expect(notifications).toBe(2)
    expect(openAgent('a1')?.lastTool).toBe('execute_bash')
  })

  it('a background tool result updates its row at once and notifies later', async () => {
    const ws = mount()
    act(() => {
      ws.simulateMessage(spawn(BACKGROUND, 'a1'))
      ws.simulateMessage({ type: 'subagent_tool', data: { slot: BACKGROUND, id: 'a1', tool: 'execute_bash', tool_count: 1, tool_call_id: 'c1' } })
      ws.simulateMessage({ type: 'subagent_tool_result', data: { slot: BACKGROUND, id: 'a1', tool_call_id: 'c1', output: 'ok' } })
    })
    expect(bgAgent(BACKGROUND, 'a1')?.toolCalls?.find(c => c.id === 'c1')?.output).toBe('ok')
    expect(notifications).toBe(0)
    await vi.waitFor(() => expect(notifications).toBeGreaterThanOrEqual(1), { timeout: 2000, interval: 5 })
  })

  it('an open-slot tool result notifies at dispatch', () => {
    const ws = mount()
    act(() => {
      ws.simulateMessage(spawn(OPEN, 'a1'))
      ws.simulateMessage({ type: 'subagent_tool', data: { slot: OPEN, id: 'a1', tool: 'execute_bash', tool_count: 1, tool_call_id: 'c1' } })
    })
    const before = notifications
    act(() => { ws.simulateMessage({ type: 'subagent_tool_result', data: { slot: OPEN, id: 'a1', tool_call_id: 'c1', output: 'ok' } }) })
    expect(notifications).toBe(before + 1)
    expect(openAgent('a1')?.toolCalls?.find(c => c.id === 'c1')?.output).toBe('ok')
  })

  it('a background done frame still lands after its buffered chunks', () => {
    const ws = mount()
    act(() => {
      ws.simulateMessage(spawn(BACKGROUND, 'a1'))
      // Held in the chunk buffer, not yet dispatched.
      ws.simulateMessage({ type: 'subagent_chunk', data: { slot: BACKGROUND, id: 'a1', text: 'result text' } })
    })
    expect(bgAgent(BACKGROUND, 'a1')?.streaming).toBe('')
    expect(notifications).toBe(0)
    // `subagent_done` flushes the buffer first, so the chunk reaches the
    // reducer BEFORE the transition that clears the streaming text. Deferring
    // the notification moves neither dispatch: a chunk landing after the done
    // would leave text on a finished card, which the frame below would show.
    act(() => { ws.simulateMessage(done(BACKGROUND, 'a1')) })
    expect(bgAgent(BACKGROUND, 'a1')?.status).toBe('done')
    expect(bgAgent(BACKGROUND, 'a1')?.streaming).toBe('')
    expect(notifications).toBe(0)
    runFrames()
    expect(bgAgent(BACKGROUND, 'a1')?.streaming).toBe('')
  })

  it('an open-slot done frame flushes its chunks and notifies at dispatch', () => {
    const ws = mount()
    act(() => { ws.simulateMessage(spawn(OPEN, 'a1')) })
    act(() => { ws.simulateMessage({ type: 'subagent_chunk', data: { slot: OPEN, id: 'a1', text: 'result text' } }) })
    const before = notifications
    act(() => { ws.simulateMessage(done(OPEN, 'a1')) })
    expect(notifications).toBeGreaterThan(before)
    expect(openAgent('a1')?.status).toBe('done')
    expect(openAgent('a1')?.streaming).toBe('')
    runFrames()
    expect(openAgent('a1')?.streaming).toBe('')
  })

  it('a batch update of background slots only is deferred', () => {
    const ws = mount()
    act(() => { ws.simulateMessage(spawn(BACKGROUND, 'a1')) })
    act(() => {
      ws.simulateMessage({ type: 'subagent_batch_update', data: { updates: [{ slot: BACKGROUND, id: 'a1', tool: 'read_file', tool_count: 3 }] } })
    })
    expect(bgAgent(BACKGROUND, 'a1')?.lastTool).toBe('read_file')
    expect(notifications).toBe(0)
  })

  it('a batch update naming the open slot notifies at dispatch', () => {
    const ws = mount()
    act(() => {
      ws.simulateMessage(spawn(BACKGROUND, 'a1'))
      ws.simulateMessage(spawn(OPEN, 'a2'))
    })
    const before = notifications
    act(() => {
      ws.simulateMessage({ type: 'subagent_batch_update', data: { updates: [
        { slot: BACKGROUND, id: 'a1', tool: 'read_file', tool_count: 3 },
        { slot: OPEN, id: 'a2', tool: 'read_file', tool_count: 1 },
      ] } })
    })
    expect(notifications).toBeGreaterThan(before)
    expect(bgAgent(BACKGROUND, 'a1')?.lastTool).toBe('read_file')
    expect(openAgent('a2')?.lastTool).toBe('read_file')
  })

  it('a batch of server-collapsed chunks for background slots only is deferred', () => {
    const ws = mount()
    act(() => { ws.simulateMessage(spawn(BACKGROUND, 'a1')) })
    act(() => {
      ws.simulateMessage({ type: 'subagent_batch_chunks', data: { chunks: [{ slot: BACKGROUND, id: 'a1', text: 'streamed' }] } })
    })
    expect(bgAgent(BACKGROUND, 'a1')?.streaming).toBe('streamed')
    expect(notifications).toBe(0)
  })
})
