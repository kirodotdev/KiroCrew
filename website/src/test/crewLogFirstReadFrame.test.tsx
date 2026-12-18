/**
 * A `session_projection` frame that lands while the crew-log panel's FIRST read
 * is still on the wire.
 *
 * The read folded before the entry the frame carries, so when it lands the panel
 * holds the older fold. A frame during a LATER read is answered with one more
 * read after it settles (`refetch`); a frame during the first read, when the
 * cache holds no data yet, must be answered the same way, or the panel shows the
 * pre-frame fold until some other signal re-reads it.
 *
 * Driven through the real socket hook and the real CrewLogTab: the frame goes in
 * as a socket message, and the assertion is what the panel renders and how many
 * reads it made.
 */
import { act, render, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'
import { CrewLogTab, CREW_LOG_FOLDS } from '../pages/chat/CrewLogPanel'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
    sessionCrewLogProjections: vi.fn(),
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

const reads = vi.mocked(api.sessionCrewLogProjections)
const SLOT = 'chat-7'
const UNIT = 'acp-unit-1'

/** The panel's read: every fold at *revision*, the approvals fold holding *pending*. */
function read(revision: number, pending: number) {
  const folds = Object.fromEntries(CREW_LOG_FOLDS.map(name => [name, {
    name, seq: 40, revision, value: name === 'approvals'
      ? { requested: pending, decided: 0, pending, pending_requests: [], pending_omitted: 0, by_decision: {} }
      : { lifecycle: 'open', entries: 40 },
  }]))
  return {
    folds, unit: UNIT, resolved: true, writesDrained: true, recording: true,
    flagValue: '', flagRecognised: true, envFile: '.env',
  }
}

/** The approvals fold the gateway pushes when the turn asks for one approval. */
function approvalAsked(name = 'approvals') {
  return {
    type: 'session_projection',
    data: {
      session_id: UNIT,
      slot: `dashboard:${SLOT}`,
      name,
      seq: 41,
      revision: 5,
      value: {
        requested: 1, decided: 0, pending: 1,
        pending_requests: [{ approval_id: 'a-1', tool: 'execute_bash', reason: '', turn: 3, time: 1789822922000, seq: 41 }],
        pending_omitted: 0, by_decision: {},
      },
    },
  }
}

/** Generous on purpose: waitFor resolves on the DOM signal, never on this clock. */
const SIGNAL = { timeout: 30_000 }

function Harness({ panel }: { panel: boolean }) {
  useWebSocket()
  return panel ? <CrewLogTab slot={SLOT} /> : null
}

async function openPanelWithReadInFlight() {
  WS_INSTANCES.length = 0
  vi.stubGlobal('WebSocket', MockWebSocket)
  const store = createTestStore()
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  // The first read is on the wire: it folded BEFORE the approval request.
  let landFirst: (value: unknown) => void = () => undefined
  reads
    .mockImplementationOnce(() => new Promise(resolve => { landFirst = resolve }) as never)
    // Any later read sees the record as it is after the approval request.
    .mockResolvedValue(read(5, 1) as never)
  const tree = (panel: boolean) => (
    <Provider store={store}>
      <QueryClientProvider client={qc}><Harness panel={panel} /></QueryClientProvider>
    </Provider>
  )
  const { rerender } = render(tree(false))
  await act(async () => { WS_INSTANCES[0].simulateOpen(); await Promise.resolve() })
  // The person opens the panel: its first read starts.
  rerender(tree(true))
  await waitFor(() => expect(reads).toHaveBeenCalledTimes(1), SIGNAL)
  return { reads, socket: WS_INSTANCES[0], land: (value: unknown) => landFirst(value) }
}

describe('a session_projection frame during the crew-log panel\'s first read', () => {
  beforeEach(() => { reads.mockReset() })
  afterEach(() => { vi.unstubAllGlobals() })

  it('re-reads after that read lands, so the panel shows the pushed fold', async () => {
    const { reads, socket, land } = await openPanelWithReadInFlight()
    // The turn asks for an approval; the gateway pushes the moved fold.
    act(() => { socket.simulateMessage(approvalAsked()) })
    // The first read lands with the fold from before that frame.
    await act(async () => { land(read(4, 0)); await Promise.resolve() })
    // What the person must see: the approval the turn is waiting on.
    await waitFor(() => expect(screen.getByText('asked: 1 · pending: 1')).toBeInTheDocument(), SIGNAL)
    expect(reads).toHaveBeenCalledTimes(2)
  }, 60_000)

  it('leaves a malformed frame alone: one read', async () => {
    const { reads, socket, land } = await openPanelWithReadInFlight()
    act(() => { socket.simulateMessage({ ...approvalAsked(), data: { ...approvalAsked().data, revision: 0 } }) })
    await act(async () => { land(read(4, 0)); await Promise.resolve() })
    await waitFor(() => expect(screen.getByText('asked: 0 · pending: 0')).toBeInTheDocument(), SIGNAL)
    expect(reads).toHaveBeenCalledTimes(1)
  }, 60_000)

  it('leaves another slot\'s frame alone: one read', async () => {
    const { reads, socket, land } = await openPanelWithReadInFlight()
    act(() => { socket.simulateMessage({ ...approvalAsked(), data: { ...approvalAsked().data, slot: 'dashboard:chat-9' } }) })
    await act(async () => { land(read(4, 0)); await Promise.resolve() })
    await waitFor(() => expect(screen.getByText('asked: 0 · pending: 0')).toBeInTheDocument(), SIGNAL)
    expect(reads).toHaveBeenCalledTimes(1)
  }, 60_000)
})
