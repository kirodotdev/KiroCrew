/**
 * A dashboard opened through the Kiro relay (a Kiro Mobile WebView or a
 * desktop relay Crew window) loses its socket every few minutes on purpose:
 * the relay closes it with 4401 when the token it opened with expires, and with
 * 1012 when it drains. The app has already renewed the token, so the next
 * socket opens about a second later. Those closes must not flash "offline";
 * only a reconnect that fails says so, with the relay's reason.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { useWebSocket } from '../hooks/useWebSocket'
import chatReducer from '../store/chatSlice'

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
  },
}))

// `QUIET_RECONNECT_GRACE_MS` in hooks/websocket/relayClose.ts, pinned by its
// own test: only the facade may import an owner from here.
const QUIET_RECONNECT_GRACE_MS = 5000

const WS_INSTANCES: MockWebSocket[] = []

class MockWebSocket {
  static OPEN = 1
  static CONNECTING = 0
  static CLOSED = 3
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

  simulateClose(code: number) {
    this.readyState = MockWebSocket.CLOSED
    this.onclose?.(new CloseEvent('close', { code }))
  }
}

describe('useWebSocket quiet reconnect through the relay', () => {
  let testStore: ReturnType<typeof createTestStore>
  let disconnects: number

  beforeEach(() => {
    vi.clearAllMocks()
    WS_INSTANCES.length = 0
    vi.useFakeTimers()
    testStore = createTestStore({
      chat: { ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: 'chat-active' },
    })
    disconnects = 0
    let was = testStore.getState().dashboard.connected
    testStore.subscribe(() => {
      const now = testStore.getState().dashboard.connected
      if (was && !now) disconnects++
      was = now
    })
    vi.stubGlobal('WebSocket', MockWebSocket)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  function wrapper({ children }: { children: React.ReactNode }) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    return createElement(Provider, { store: testStore },
      createElement(QueryClientProvider, { client: qc }, children),
    )
  }

  function openFirst() {
    const hook = renderHook(() => useWebSocket(), { wrapper })
    act(() => { WS_INSTANCES[0].simulateOpen() })
    expect(testStore.getState().dashboard.connected).toBe(true)
    return hook
  }

  // 1000: a proxy that ends a long-held socket and forwards no close code.
  it.each([4401, 1012, 1000])('a %i close reconnects at once without ever showing offline', (code) => {
    const { unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(code) })
    expect(testStore.getState().dashboard.connected).toBe(true)

    act(() => { vi.advanceTimersByTime(0) })
    expect(WS_INSTANCES).toHaveLength(2)
    act(() => { WS_INSTANCES[1].simulateOpen() })
    act(() => { vi.advanceTimersByTime(QUIET_RECONNECT_GRACE_MS * 2) })

    expect(testStore.getState().dashboard.connected).toBe(true)
    expect(testStore.getState().dashboard.offlineCause).toBeNull()
    expect(disconnects).toBe(0)
    unmount()
  })

  it('stays quiet across repeated token renewals', () => {
    const { unmount } = openFirst()
    for (let i = 0; i < 3; i++) {
      act(() => { WS_INSTANCES[i].simulateClose(4401) })
      act(() => { vi.advanceTimersByTime(0) })
      act(() => { WS_INSTANCES[i + 1].simulateOpen() })
    }
    expect(disconnects).toBe(0)
    unmount()
  })

  // `QUIET_YOUNG_LIMIT` and `RECONNECT_HEALTHY_MS` in hooks/websocket/connection.ts
  // and utils/reconnectBackoff.ts.
  const QUIET_YOUNG_LIMIT = 5
  const RECONNECT_HEALTHY_MS = 10_000

  it('takes the backoff after five fast quiet closes in a row, and keeps retrying', () => {
    const { unmount } = openFirst()
    for (let i = 0; i < QUIET_YOUNG_LIMIT; i++) {
      act(() => { WS_INSTANCES[i].simulateClose(4401) })
      act(() => { vi.advanceTimersByTime(0) })
      act(() => { WS_INSTANCES[i + 1].simulateOpen() })
    }
    expect(disconnects).toBe(0)

    // The sixth fast close in a row: offline, and the next socket waits for the backoff.
    act(() => { WS_INSTANCES[QUIET_YOUNG_LIMIT].simulateClose(4401) })
    expect(testStore.getState().dashboard.connected).toBe(false)
    act(() => { vi.advanceTimersByTime(0) })
    expect(WS_INSTANCES).toHaveLength(QUIET_YOUNG_LIMIT + 1)
    act(() => { vi.advanceTimersByTime(1000) })
    expect(WS_INSTANCES).toHaveLength(QUIET_YOUNG_LIMIT + 2)

    // Still retrying, never dead: the next open is connected again.
    act(() => { WS_INSTANCES[QUIET_YOUNG_LIMIT + 1].simulateOpen() })
    expect(testStore.getState().dashboard.connected).toBe(true)
    unmount()
  })

  it('a socket that stays open ten seconds starts the count over', () => {
    const { unmount } = openFirst()
    for (let i = 0; i < 10; i++) {
      act(() => { vi.advanceTimersByTime(RECONNECT_HEALTHY_MS) })
      act(() => { WS_INSTANCES[i].simulateClose(4401) })
      act(() => { vi.advanceTimersByTime(0) })
      act(() => { WS_INSTANCES[i + 1].simulateOpen() })
    }
    expect(disconnects).toBe(0)
    unmount()
  })

  it('a laptop sleep after the limit still reconnects once it wakes', () => {
    const { unmount } = openFirst()
    for (let i = 0; i <= QUIET_YOUNG_LIMIT; i++) {
      act(() => { WS_INSTANCES[i].simulateClose(4401) })
      act(() => { vi.advanceTimersByTime(i < QUIET_YOUNG_LIMIT ? 0 : 1000) })
      act(() => { WS_INSTANCES[i + 1].simulateOpen() })
    }
    const last = WS_INSTANCES.length - 1
    // The lid closes: the network drop is a plain 1006, and every retry fails until wake.
    act(() => { WS_INSTANCES[last].simulateClose(1006) })
    expect(testStore.getState().dashboard.connected).toBe(false)
    for (let i = 0; i < 4; i++) {
      act(() => { vi.advanceTimersByTime(10_000) })
      act(() => { WS_INSTANCES[WS_INSTANCES.length - 1].simulateClose(1006) })
    }
    expect(WS_INSTANCES.length).toBe(last + 5)
    // Awake: the next retry opens.
    act(() => { vi.advanceTimersByTime(10_000) })
    act(() => { WS_INSTANCES[WS_INSTANCES.length - 1].simulateOpen() })
    expect(testStore.getState().dashboard.connected).toBe(true)
    unmount()
  })

  it('a gateway restart reconnects with the backoff and a later renewal stays quiet', () => {
    const { unmount } = openFirst()
    act(() => { vi.advanceTimersByTime(RECONNECT_HEALTHY_MS) })
    // The gateway goes away, refuses two handshakes while it starts, then answers.
    act(() => { WS_INSTANCES[0].simulateClose(1006) })
    act(() => { vi.advanceTimersByTime(1000) })
    act(() => { WS_INSTANCES[1].simulateClose(1006) })
    act(() => { vi.advanceTimersByTime(2000) })
    act(() => { WS_INSTANCES[2].simulateClose(1006) })
    act(() => { vi.advanceTimersByTime(4000) })
    act(() => { WS_INSTANCES[3].simulateOpen() })
    expect(testStore.getState().dashboard.connected).toBe(true)
    const before = disconnects

    act(() => { vi.advanceTimersByTime(RECONNECT_HEALTHY_MS) })
    act(() => { WS_INSTANCES[3].simulateClose(4401) })
    act(() => { vi.advanceTimersByTime(0) })
    act(() => { WS_INSTANCES[4].simulateOpen() })
    expect(disconnects).toBe(before)
    unmount()
  })

  it('says the session ended when the socket after a 4401 is refused at its upgrade', () => {
    const { unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(4401) })
    act(() => { vi.advanceTimersByTime(0) })
    // The relay's plain 401 at the upgrade: the browser reports 1006, never an open.
    act(() => { WS_INSTANCES[1].simulateClose(1006) })

    expect(testStore.getState().dashboard.connected).toBe(false)
    expect(testStore.getState().dashboard.offlineCause).toBe('session_ended')
    unmount()
  })

  it('says the session ended when the reconnect after a 4401 does not open within the grace', () => {
    const { unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(4401) })
    act(() => { vi.advanceTimersByTime(QUIET_RECONNECT_GRACE_MS - 1) })
    expect(testStore.getState().dashboard.connected).toBe(true)
    act(() => { vi.advanceTimersByTime(1) })

    expect(testStore.getState().dashboard.connected).toBe(false)
    expect(testStore.getState().dashboard.offlineCause).toBe('session_ended')
    // That socket's own close later keeps the reason.
    act(() => { WS_INSTANCES[1].simulateClose(1006) })
    expect(testStore.getState().dashboard.offlineCause).toBe('session_ended')
    unmount()
  })

  it('stops retrying once the reconnect after a 4401 fails at its handshake', () => {
    const { unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(4401) })
    act(() => { vi.advanceTimersByTime(0) })
    // The relay's 401 at the upgrade: 1006, never an open.
    act(() => { WS_INSTANCES[1].simulateClose(1006) })
    act(() => { vi.advanceTimersByTime(120_000) })

    expect(WS_INSTANCES).toHaveLength(2)
    expect(testStore.getState().dashboard.connected).toBe(false)
    expect(testStore.getState().dashboard.offlineCause).toBe('session_ended')
    unmount()
  })

  it('stops retrying when the reconnect after a 4401 outlives the grace and then fails', () => {
    const { unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(4401) })
    act(() => { vi.advanceTimersByTime(QUIET_RECONNECT_GRACE_MS) })
    act(() => { WS_INSTANCES[1].simulateClose(1006) })
    act(() => { vi.advanceTimersByTime(120_000) })

    expect(WS_INSTANCES).toHaveLength(2)
    expect(testStore.getState().dashboard.offlineCause).toBe('session_ended')
    unmount()
  })

  it('the health probe still brings a stopped session back, and an open clears the reason', () => {
    const { result, unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(4401) })
    act(() => { vi.advanceTimersByTime(0) })
    act(() => { WS_INSTANCES[1].simulateClose(1006) })
    // With no live socket the probe brings the reconnect forward to at most 1s.
    act(() => { result.current.forceReconnect() })
    act(() => { vi.advanceTimersByTime(1000) })
    expect(WS_INSTANCES).toHaveLength(3)
    act(() => { WS_INSTANCES[2].simulateOpen() })
    expect(testStore.getState().dashboard.connected).toBe(true)
    expect(testStore.getState().dashboard.offlineCause).toBeNull()
    unmount()
  })

  it('the health probe brings a stopped session back after an earlier early drop', () => {
    const { result, unmount } = openFirst()
    // A drop before the socket proved healthy, then a reconnect that opens.
    act(() => { WS_INSTANCES[0].simulateClose(1006) })
    act(() => { vi.advanceTimersByTime(1000) })
    act(() => { WS_INSTANCES[1].simulateOpen() })
    // Its token expires and the reconnect after the 4401 is refused at its upgrade.
    act(() => { WS_INSTANCES[1].simulateClose(4401) })
    act(() => { vi.advanceTimersByTime(0) })
    act(() => { WS_INSTANCES[2].simulateClose(1006) })
    act(() => { result.current.forceReconnect() })
    act(() => { vi.advanceTimersByTime(1000) })

    expect(WS_INSTANCES).toHaveLength(4)
    unmount()
  })

  it('a health-probe reconnect that drops after the stop goes back to retrying', () => {
    const { result, unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(4401) })
    act(() => { vi.advanceTimersByTime(0) })
    act(() => { WS_INSTANCES[1].simulateClose(1006) })
    act(() => { result.current.forceReconnect() })
    act(() => { vi.advanceTimersByTime(1000) })
    // A network blip before the probe's socket opens.
    act(() => { WS_INSTANCES[2].simulateClose(1006) })
    act(() => { vi.advanceTimersByTime(1000) })

    expect(WS_INSTANCES).toHaveLength(4)
    expect(testStore.getState().dashboard.offlineCause).toBe('session_ended')
    unmount()
  })

  it('a direct dashboard whose handshakes keep failing stays plain offline and keeps retrying', () => {
    const { unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(1006) })
    for (let i = 1; i <= 6; i++) {
      act(() => { vi.advanceTimersByTime(10_000) })
      expect(WS_INSTANCES).toHaveLength(i + 1)
      act(() => { WS_INSTANCES[i].simulateClose(1006) })
      expect(testStore.getState().dashboard.connected).toBe(false)
      expect(testStore.getState().dashboard.offlineCause).toBeNull()
    }
    unmount()
  })

  // `HANDSHAKE_PATIENCE_MS` in hooks/websocket/connection.ts.
  const HANDSHAKE_PATIENCE_MS = 10_000

  it('the health probe leaves a slow handshake alone and replaces a stuck one', () => {
    // The probe forces on every 3s tick that answers, so a handshake slower than
    // a tick (an SSH tunnel) must not be torn down and restarted each time.
    const { result, unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(1006) })
    act(() => { vi.advanceTimersByTime(1000) })
    expect(WS_INSTANCES).toHaveLength(2)

    act(() => { result.current.forceReconnect() })
    act(() => { vi.advanceTimersByTime(0) })
    expect(WS_INSTANCES).toHaveLength(2)
    expect(WS_INSTANCES[1].close).not.toHaveBeenCalled()

    act(() => { vi.advanceTimersByTime(HANDSHAKE_PATIENCE_MS) })
    act(() => { result.current.forceReconnect() })
    act(() => { vi.advanceTimersByTime(0) })
    expect(WS_INSTANCES[1].close).toHaveBeenCalled()
    expect(WS_INSTANCES).toHaveLength(3)
    unmount()
  })

  // `HOST_FIRST_FRAME_MS` in hooks/websocket/connection.ts; the probe's tick.
  const HOST_FIRST_FRAME_MS = 15_000
  const PROBE_TICK_MS = 3_000

  it('the health probe leaves an open socket waiting for its first frame to its own deadline', () => {
    // After Remote Control off the relay accepts the upgrade without the host, so
    // the open socket waits for a frame; one slower than the probe's ticks must
    // not be torn down by each of them. Its own first-frame deadline still drops it.
    const { result, unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(4410) })
    act(() => { vi.advanceTimersByTime(1000) })
    expect(WS_INSTANCES).toHaveLength(2)
    act(() => { WS_INSTANCES[1].simulateOpen() })
    expect(testStore.getState().dashboard.connected).toBe(false)

    for (let tick = 0; tick < 4; tick++) {
      act(() => { vi.advanceTimersByTime(PROBE_TICK_MS) })
      act(() => { result.current.forceReconnect() })
      act(() => { vi.advanceTimersByTime(0) })
    }
    expect(WS_INSTANCES[1].close).not.toHaveBeenCalled()
    expect(WS_INSTANCES).toHaveLength(2)

    act(() => { vi.advanceTimersByTime(HOST_FIRST_FRAME_MS - 4 * PROBE_TICK_MS) })
    expect(WS_INSTANCES[1].close).toHaveBeenCalled()
    expect(testStore.getState().dashboard.connected).toBe(false)
    act(() => { vi.advanceTimersByTime(10_000) })  // RECONNECT_MAX_MS, the longest backoff
    expect(WS_INSTANCES).toHaveLength(3)

    // Once a frame came, the socket is no longer waiting, and a force replaces it.
    act(() => { WS_INSTANCES[2].simulateOpen() })
    act(() => { WS_INSTANCES[2].onmessage?.(new MessageEvent('message', { data: JSON.stringify({ type: 'dashboard' }) })) })
    expect(testStore.getState().dashboard.connected).toBe(true)
    act(() => { result.current.forceReconnect() })
    act(() => { vi.advanceTimersByTime(0) })
    expect(WS_INSTANCES[2].close).toHaveBeenCalled()
    expect(WS_INSTANCES).toHaveLength(4)
    unmount()
  })

  it('keeps the reason when the health probe replaces a reconnect that outlived the grace', () => {
    const { result, unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(4401) })
    act(() => { vi.advanceTimersByTime(QUIET_RECONNECT_GRACE_MS) })
    act(() => { result.current.forceReconnect() })
    act(() => { vi.advanceTimersByTime(0) })
    act(() => { WS_INSTANCES[WS_INSTANCES.length - 1].simulateClose(1006) })

    expect(testStore.getState().dashboard.offlineCause).toBe('session_ended')
    unmount()
  })

  it('a drain whose reconnect fails is a plain offline', () => {
    const { unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(1012) })
    act(() => { vi.advanceTimersByTime(0) })
    act(() => { WS_INSTANCES[1].simulateClose(1006) })

    expect(testStore.getState().dashboard.connected).toBe(false)
    expect(testStore.getState().dashboard.offlineCause).toBeNull()
    unmount()
  })

  it('a relay refusal shows at once with its reason', () => {
    const { unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(4429) })

    expect(testStore.getState().dashboard.connected).toBe(false)
    expect(testStore.getState().dashboard.offlineCause).toBe('refused')
    unmount()
  })

  it('a plain drop still shows offline at once, and the next open clears the reason', () => {
    const { unmount } = openFirst()
    act(() => { WS_INSTANCES[0].simulateClose(1006) })
    expect(testStore.getState().dashboard.connected).toBe(false)
    expect(testStore.getState().dashboard.offlineCause).toBeNull()

    act(() => { vi.advanceTimersByTime(1000) })
    act(() => { WS_INSTANCES[1].simulateOpen() })
    expect(testStore.getState().dashboard.connected).toBe(true)
    unmount()
  })
})
