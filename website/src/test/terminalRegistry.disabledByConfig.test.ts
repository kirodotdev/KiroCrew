/**
 * With the terminal off, the gateway accepts the upgrade and closes it with a
 * `terminal_disabled` error frame that says whether a policy is the reason. The
 * registry parks the connection as turned off, writes the answer into the
 * `terminal-enabled` query cache and stops the redial chain; a bodyless close
 * stays a drop and keeps today's backoff. The registry never writes its own
 * enabled flag: the shell's mirror does.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { Terminal } from '@xterm/xterm'
import type { FitAddon } from '@xterm/addon-fit'
import { queryClient } from '../api/queryClient'
import type { TerminalEnabledAnswer } from '../hooks/useTerminalEnabled'
import {
  disposeTerminalConnection,
  ensureTerminalConnection,
  isTerminalEnabled,
  onTerminalReady,
  setTerminalEnabledFlag,
  useAnyTerminalDisabledByConfig,
  useTerminalConnStatus,
  useTerminalDisabledByConfig,
} from '../utils/terminalRegistry'

const WS_INSTANCES: MockWebSocket[] = []

class MockWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  readyState: number = MockWebSocket.CONNECTING
  binaryType = 'blob'
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn(() => { this.readyState = MockWebSocket.CLOSED })
  constructor(public url: string) { WS_INSTANCES.push(this) }
  simulateOpen() { this.readyState = MockWebSocket.OPEN; this.onopen?.(new Event('open')) }
  simulateClose() { this.readyState = MockWebSocket.CLOSED; this.onclose?.(new CloseEvent('close')) }
  /** The gateway's answer while the terminal is off: an accepted socket, the coded error, the close. */
  simulateDisabled(lockedByPolicy = false) {
    this.simulateOpen()
    const frame = { type: 'error', message: 'Terminal panel disabled', code: 'terminal_disabled', locked_by_policy: lockedByPolicy }
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(frame) }))
    this.simulateClose()
  }
  /** A bodyless close that never opened: a drop as far as the browser can tell. */
  simulateRefused() { this.onerror?.(new Event('error')); this.simulateClose() }
}

const fakeTerm = () => ({ reset: vi.fn(), write: vi.fn(), cols: 80, rows: 24, onData: vi.fn(), onResize: vi.fn() }) as unknown as Terminal
const fakeFit = () => ({ fit: vi.fn() }) as unknown as FitAddon

const OWNED: string[] = []
function session(name: string) { const id = `off-${name}`; OWNED.push(id); return id }

/** Let the cache write, which first cancels any read in flight, settle under fake timers. */
const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(0) })

describe('terminalRegistry: a terminal_disabled refusal parks the tab', () => {
  beforeEach(() => {
    WS_INSTANCES.length = 0
    OWNED.length = 0
    queryClient.clear()
    vi.useFakeTimers()
    vi.stubGlobal('WebSocket', MockWebSocket)
    vi.spyOn(Math, 'random').mockReturnValue(0)
  })

  afterEach(() => {
    // Hooks are still mounted here (RTL unmounts after this hook); both notify subscribers.
    act(() => {
      for (const id of OWNED) disposeTerminalConnection(id)
      setTerminalEnabledFlag(false)
    })
    queryClient.clear()
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('T1: a terminal_disabled refusal parks the tab, writes the cache and stops the chain', async () => {
    const id = session('explicit-false')
    const { result } = renderHook(() => ({
      off: useTerminalDisabledByConfig(id),
      status: useTerminalConnStatus(id),
      any: useAnyTerminalDisabledByConfig(),
    }))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())
    const flagBefore = isTerminalEnabled()

    act(() => { WS_INSTANCES[0].simulateDisabled() })
    await settle()

    expect(result.current).toEqual({ off: true, status: 'disconnected', any: true })
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, locked_by_policy: false, sessions: [] })
    expect(isTerminalEnabled()).toBe(flagBefore)
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(WS_INSTANCES).toHaveLength(1)
  })

  it('T17: a policy lock in the refusal is written into the cache with the same mark', async () => {
    const id = session('policy-lock')
    const { result } = renderHook(() => useTerminalDisabledByConfig(id))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())
    act(() => { WS_INSTANCES[0].simulateDisabled(true) })
    await settle()
    expect(result.current).toBe(true)
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, locked_by_policy: true, sessions: [] })
  })

  it('T25: a ready wait registered before the refusal fails once, and a later one fails at once', async () => {
    const id = session('ready-wait')
    ensureTerminalConnection(id, fakeTerm(), fakeFit())
    const onReady = vi.fn()
    const onFailure = vi.fn()
    onTerminalReady(id, onReady, onFailure)

    act(() => { WS_INSTANCES[0].simulateDisabled() })
    expect(onFailure).toHaveBeenCalledTimes(1)

    const lateFailure = vi.fn()
    onTerminalReady(id, onReady, lateFailure)
    expect(lateFailure).toHaveBeenCalledTimes(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(onReady).not.toHaveBeenCalled()
    expect(onFailure).toHaveBeenCalledTimes(1)
  })

  it('T27: a list read in flight when the refusal lands cannot put enabled back', async () => {
    let answerStale: (value: TerminalEnabledAnswer) => void = () => {}
    const stale = queryClient.fetchQuery<TerminalEnabledAnswer>({
      queryKey: ['terminal-enabled'],
      queryFn: () => new Promise<TerminalEnabledAnswer>(resolve => { answerStale = resolve }),
    }).catch(() => undefined)
    // The shell's mirror, so the flag follows the cache as it does in the app.
    const unmirror = queryClient.getQueryCache().subscribe(() => {
      const data = queryClient.getQueryData<TerminalEnabledAnswer>(['terminal-enabled'])
      if (data) setTerminalEnabledFlag(data.enabled !== false)
    })
    try {
      act(() => { setTerminalEnabledFlag(true) })
      const id = session('late-read')
      const { result } = renderHook(() => useTerminalDisabledByConfig(id))
      ensureTerminalConnection(id, fakeTerm(), fakeFit())

      act(() => { WS_INSTANCES[0].simulateDisabled() })
      await settle()
      act(() => { answerStale({ enabled: true, sessions: [] }) })
      await act(async () => { await stale })
      await settle()

      expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, locked_by_policy: false, sessions: [] })
      expect(isTerminalEnabled()).toBe(false)
      expect(result.current).toBe(true)
      expect(WS_INSTANCES).toHaveLength(1)
    } finally {
      unmirror()
    }
  })

  it('T2: a bodyless close that never opened stays a drop: no mark, no cache write, the usual backoff', async () => {
    const id = session('bodyless')
    const { result } = renderHook(() => useTerminalDisabledByConfig(id))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())

    act(() => { WS_INSTANCES[0].simulateRefused() })
    expect(result.current).toBe(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(1000) })
    expect(WS_INSTANCES).toHaveLength(2)
    expect(queryClient.getQueryData(['terminal-enabled'])).toBeUndefined()
  })

  it('T4c: the flag returning to true redials every parked tab by itself', () => {
    const id = session('re-enabled')
    const { result } = renderHook(() => ({
      off: useTerminalDisabledByConfig(id),
      status: useTerminalConnStatus(id),
      any: useAnyTerminalDisabledByConfig(),
    }))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())
    act(() => { WS_INSTANCES[0].simulateDisabled() })
    expect(result.current.off).toBe(true)

    act(() => { setTerminalEnabledFlag(true) })
    expect(result.current).toEqual({ off: false, status: 'reconnecting', any: false })
    expect(WS_INSTANCES).toHaveLength(2)
  })
})
