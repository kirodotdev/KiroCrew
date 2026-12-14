/**
 * A `slots_diff` frame rebuilds the slot list a full `slots` frame would carry.
 *
 * A tab that declares `slot_diff.1` gets a numbered full list (`slotsSeq`) and
 * then only the rows that changed. The hook rebuilds the list from the last one
 * the gateway sent and hands it to the same handler a full frame uses, so the
 * store ends up exactly where the full frame would have put it. A delta built on
 * a list the tab does not hold asks for a resync instead of applying.
 *
 * Deliberately the SINGLETON store, as in useWebSocket.slotsPartial.test.ts: the
 * hook reads slots off the imported singleton.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { store as globalStore } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'
import { useWebSocket } from '../hooks/useWebSocket'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockReturnValue(new Promise(() => {})),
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
  url: string
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn()

  constructor(url: string) {
    this.url = url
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

const rowA = { key: 'slot-a', title: 'A', agent: 'kirocrew', running: false } as ChatSlot
const rowB = { key: 'slot-b', title: 'B', agent: 'kirocrew', running: false } as ChatSlot
const envelope = { yolo: false, channelTrusted: false, folders: [], foldersGeneration: 1, governanceGeneration: 1, gitlabHostsGeneration: 1 }

const listed = () => JSON.stringify(globalStore.getState().dashboard.slots.map(s => ({ key: s.key, title: s.title })))
const resyncs = (ws: MockWebSocket) => ws.send.mock.calls.filter(([m]) => JSON.parse(m).type === 'slots_resync').length

describe('useWebSocket slots_diff', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    globalStore.dispatch(sseSlots([]))
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return createElement(Provider, { store: globalStore },
      createElement(QueryClientProvider, { client: qc }, children),
    )
  }

  function mountOpened() {
    renderHook(() => useWebSocket(), { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    return ws
  }

  it('declares the capability', () => {
    expect(mountOpened().url).toContain('slot_diff.1')
  })

  it('lands where the equivalent full frames land', () => {
    const ws = mountOpened()
    act(() => { ws.simulateMessage({ type: 'slots', data: [rowA, rowB], ...envelope, slotsSeq: 1 }) })
    act(() => { ws.simulateMessage({ type: 'slots_diff', data: { base: 1, seq: 2, rows: [{ key: 'slot-b', row: { ...rowB, title: 'B2' } }], removed: [], envelope: {} } }) })
    const afterDiff = listed()
    act(() => { ws.simulateMessage({ type: 'slots_diff', data: { base: 2, seq: 3, rows: [], removed: ['slot-a'], envelope: { yolo: true } } }) })
    const afterRemoval = listed()
    expect(globalStore.getState().dashboard.approvalMode).toBe('yolo')
    expect(resyncs(ws)).toBe(0)

    // The same lists, as full frames, on a fresh store.
    globalStore.dispatch(sseSlots([]))
    act(() => { ws.simulateMessage({ type: 'slots', data: [rowA, { ...rowB, title: 'B2' }], ...envelope }) })
    expect(listed()).toBe(afterDiff)
    act(() => { ws.simulateMessage({ type: 'slots', data: [{ ...rowB, title: 'B2' }], ...envelope, yolo: true }) })
    expect(listed()).toBe(afterRemoval)
  })

  it('asks once for a resync and leaves the list alone when the base is not the held list', () => {
    const ws = mountOpened()
    act(() => { ws.simulateMessage({ type: 'slots', data: [rowA], ...envelope, slotsSeq: 7 }) })
    const before = listed()
    act(() => { ws.simulateMessage({ type: 'slots_diff', data: { base: 6, seq: 8, rows: [{ key: 'slot-a', row: { ...rowA, title: 'X' } }], removed: [], envelope: {} } }) })
    expect(listed()).toBe(before)
    expect(resyncs(ws)).toBe(1)
    // Deltas before the answering list are ignored, and an unnumbered list (the
    // connect snapshot) is not that answer.
    act(() => { ws.simulateMessage({ type: 'slots_diff', data: { base: 8, seq: 9, rows: [], removed: [], envelope: {} } }) })
    act(() => { ws.simulateMessage({ type: 'slots', data: [rowA], ...envelope }) })
    act(() => { ws.simulateMessage({ type: 'slots_diff', data: { base: 9, seq: 10, rows: [], removed: [], envelope: {} } }) })
    expect(resyncs(ws)).toBe(1)
    // The numbered list ends the wait; a later stray delta asks again.
    act(() => { ws.simulateMessage({ type: 'slots', data: [rowA], ...envelope, slotsSeq: 11 }) })
    act(() => { ws.simulateMessage({ type: 'slots_diff', data: { base: 11, seq: 12, rows: [], removed: [], envelope: {} } }) })
    expect(resyncs(ws)).toBe(1)
    act(() => { ws.simulateMessage({ type: 'slots_diff', data: { base: 5, seq: 13, rows: [], removed: [], envelope: {} } }) })
    expect(resyncs(ws)).toBe(2)
  })
})

/** The server's rule (`state_parts/slots_diff._delta`): rows kept in the held
 *  order, then every row from the first out-of-order one on is added. */
function diffOf(held: ChatSlot[], next: ChatSlot[], base: number, seq: number) {
  const position = new Map(held.map((row, i) => [row.key, i]))
  const heldText = new Map(held.map(row => [row.key, JSON.stringify(row)]))
  let last = -1
  let tail = next.length
  for (let i = 0; i < next.length; i++) {
    const at = position.get(next[i].key) ?? -1
    if (at <= last) { tail = i; break }
    last = at
  }
  const kept = new Set(next.slice(0, tail).map(row => row.key))
  return {
    base, seq,
    rows: next.slice(0, tail).filter(row => heldText.get(row.key) !== JSON.stringify(row)).map(row => ({ key: row.key, row })),
    removed: held.filter(row => !kept.has(row.key)).map(row => row.key),
    envelope: {},
    added: next.slice(tail).map(row => ({ key: row.key, row })),
  }
}

describe('useWebSocket slots_diff added rows (slot_diff.2)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    globalStore.dispatch(sseSlots([]))
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function mountOpened() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderHook(() => useWebSocket(), {
      wrapper: ({ children }: { children: React.ReactNode }) => createElement(Provider, { store: globalStore },
        createElement(QueryClientProvider, { client: qc }, children)),
    })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    return ws
  }

  const stored = () => JSON.stringify(globalStore.getState().dashboard.slots)

  it('declares slot_diff.2 beside slot_diff.1', () => {
    expect(mountOpened().url).toContain('slot_diff.1,slot_diff.2')
  })

  it('after N diffs that add, remove, rename and move rows, holds exactly the full list', () => {
    const ws = mountOpened()
    let server: ChatSlot[] = [rowA, rowB]
    let seq = 1
    act(() => { ws.simulateMessage({ type: 'slots', data: server, ...envelope, slotsSeq: seq }) })
    let n = 0
    // A fixed script, no randomness: each step is one coalesced list.
    const steps: Array<(list: ChatSlot[]) => ChatSlot[]> = []
    for (let i = 0; i < 40; i++) {
      steps.push(list => [...list, ...Array.from({ length: (i % 7) + 1 }, () => ({ key: `w${n++}`, title: `w${n}`, agent: 'kirocrew-worker', running: true } as ChatSlot))])
      if (i % 3 === 0) steps.push(list => list.map((row, j) => (j === i % list.length ? { ...row, title: `${row.title}!`, running: false } : row)))
      if (i % 5 === 0) steps.push(list => list.filter((_row, j) => j !== (i * 3) % list.length))
      if (i % 4 === 0) steps.push(list => { const j = (i * 7) % list.length; return [...list.slice(0, j), ...list.slice(j + 1), list[j]] })
    }
    for (const step of steps) {
      const next = step(server)
      act(() => { ws.simulateMessage({ type: 'slots_diff', data: diffOf(server, next, seq, seq + 1) }) })
      server = next
      seq += 1
      const viaDiffs = stored()
      // The same list as a full frame lands in the same place.
      act(() => { ws.simulateMessage({ type: 'slots', data: server, ...envelope, slotsSeq: seq }) })
      expect(stored()).toBe(viaDiffs)
    }
    expect(server.length).toBeGreaterThan(100)
    expect(resyncs(ws)).toBe(0)
  })

  it('asks for a resync when an added row is one it already holds', () => {
    const ws = mountOpened()
    act(() => { ws.simulateMessage({ type: 'slots', data: [rowA], ...envelope, slotsSeq: 1 }) })
    const before = listed()
    act(() => { ws.simulateMessage({ type: 'slots_diff', data: { base: 1, seq: 2, rows: [], removed: [], envelope: {}, added: [{ key: 'slot-a', row: rowA }] } }) })
    expect(listed()).toBe(before)
    expect(resyncs(ws)).toBe(1)
  })
})

describe('useWebSocket in the look-preview frame', () => {
  beforeEach(() => {
    WS_INSTANCES.length = 0
    vi.stubGlobal('WebSocket', MockWebSocket)
    window.history.replaceState(null, '', '/chat?look-preview=1')
  })

  afterEach(() => {
    window.history.replaceState(null, '', '/')
    vi.unstubAllGlobals()
  })

  // Main's path: the frame opens its socket like any tab (the runtime fabric rework
  // keeps it; the client cannot read the gateway's switch).
  it('opens one socket, as main does', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    renderHook(() => useWebSocket(), {
      wrapper: ({ children }: { children: React.ReactNode }) => createElement(Provider, { store: globalStore },
        createElement(QueryClientProvider, { client: qc }, children)),
    })
    expect(WS_INSTANCES).toHaveLength(1)
  })
})
