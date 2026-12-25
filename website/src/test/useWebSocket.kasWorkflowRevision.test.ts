/**
 * `kas_workflow_revision` (owner sockets only): the Kiro Workflows router's
 * revision moved. The frame, and every socket open, must mark the shared KAS
 * state read stale, so every run surface re-reads it without a timer.
 * `kas_step_transcript_changed` does the same for one step's transcript.
 */
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'
import { KAS_STATE_KEY, kasRecipesKey, kasStepTranscriptKey } from '../components/workflows/kas/useKasWorkflows'

vi.mock('../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../api/apiError')>('../api/apiError')).ApiError,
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
  simulateOpen() { this.readyState = MockWebSocket.OPEN; this.onopen?.(new Event('open')) }
  simulateMessage(data: object) { this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) })) }
}

const SNAPSHOT = { runs: [], approvals: [], questions: [], revision: 3, recipesRevision: 0 }

describe('useWebSocket kas_workflow_revision frame', () => {
  let qc: QueryClient
  beforeEach(() => {
    WS_INSTANCES.length = 0
    qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })
  afterEach(() => { vi.unstubAllGlobals() })

  const mount = () => {
    const store = createTestStore()
    renderHook(() => useWebSocket(), {
      wrapper: ({ children }: { children: React.ReactNode }) =>
        createElement(Provider, { store }, createElement(QueryClientProvider, { client: qc }, children)),
    })
    return WS_INSTANCES[0]
  }

  it('marks the KAS state read stale on each frame', () => {
    const ws = mount()
    act(() => { ws.simulateOpen() })
    // Seeded AFTER the open, so only the frame can invalidate it.
    qc.setQueryData(KAS_STATE_KEY, SNAPSHOT)
    expect(qc.getQueryState(KAS_STATE_KEY)?.isInvalidated).toBe(false)
    act(() => { ws.simulateMessage({ type: 'kas_workflow_revision', data: { revision: 4 } }) })
    expect(qc.getQueryState(KAS_STATE_KEY)?.isInvalidated).toBe(true)
  })

  it('marks the KAS state read stale when the socket opens, for a frame sent while it was down', () => {
    const ws = mount()
    // Seeded BEFORE the open, so only the connect handler can invalidate it.
    qc.setQueryData(KAS_STATE_KEY, SNAPSHOT)
    expect(qc.getQueryState(KAS_STATE_KEY)?.isInvalidated).toBe(false)
    act(() => { ws.simulateOpen() })
    expect(qc.getQueryState(KAS_STATE_KEY)?.isInvalidated).toBe(true)
  })

  it('marks every iteration of the named step stale on a transcript frame, and no other step', () => {
    const ws = mount()
    act(() => { ws.simulateOpen() })
    const plan = kasStepTranscriptKey('wf-1', 'plan')
    const planIteration = kasStepTranscriptKey('wf-1', 'plan', 'loop/iter-1/plan')
    const code = kasStepTranscriptKey('wf-1', 'code')
    for (const key of [plan, planIteration, code]) qc.setQueryData(key, { entries: [] })
    act(() => { ws.simulateMessage({ type: 'kas_step_transcript_changed', data: { workflowId: 'wf-1', nodeId: 'plan' } }) })
    expect(qc.getQueryState(plan)?.isInvalidated).toBe(true)
    expect(qc.getQueryState(planIteration)?.isInvalidated).toBe(true)
    expect(qc.getQueryState(code)?.isInvalidated).toBe(false)
  })

  it('ignores a transcript frame that names no step', () => {
    const ws = mount()
    act(() => { ws.simulateOpen() })
    const plan = kasStepTranscriptKey('wf-1', 'plan')
    qc.setQueryData(plan, { entries: [] })
    act(() => { ws.simulateMessage({ type: 'kas_step_transcript_changed', data: { workflowId: 'wf-1' } }) })
    expect(qc.getQueryState(plan)?.isInvalidated).toBe(false)
  })

  it('marks every step transcript stale when the socket opens', () => {
    const ws = mount()
    const plan = kasStepTranscriptKey('wf-1', 'plan')
    qc.setQueryData(plan, { entries: [] })
    act(() => { ws.simulateOpen() })
    expect(qc.getQueryState(plan)?.isInvalidated).toBe(true)
  })

  it("marks every project's recipe list stale when the socket opens, whatever the recipes revision", () => {
    // Given: two projects' recipe lists read before the socket opens, as after a
    // gateway restart whose new process counts recipe changes from 0 again
    const ws = mount()
    const lists = [kasRecipesKey('/work/a'), kasRecipesKey('/work/b')]
    for (const key of lists) qc.setQueryData(key, { recipes: [] })

    // When: the socket opens
    act(() => { ws.simulateOpen() })

    // Then: both lists are re-read, without waiting for the revision to move
    for (const key of lists) expect(qc.getQueryState(key)?.isInvalidated).toBe(true)
  })
})
