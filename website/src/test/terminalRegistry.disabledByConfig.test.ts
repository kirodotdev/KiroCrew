/**
 * With the terminal off, the gateway accepts the upgrade and closes it with a
 * `terminal_disabled` error frame. The registry parks the connection as turned
 * off, stops the redial chain and asks the list route again; it never writes the
 * `terminal-enabled` cache or its own enabled flag, so a refusal sent before an
 * enable cannot hide the terminal. A bodyless close stays a drop and keeps
 * today's backoff.
 */
import { createElement, type ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import type { Terminal } from '@xterm/xterm'
import type { FitAddon } from '@xterm/addon-fit'
import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { publishTerminalEnabled, type TerminalEnabledAnswer } from '../hooks/useTerminalEnabled'
import { useTerminalRestoreProbe } from '../shell/boot/terminalRestore'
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

// The restored-tab ruling is not under test: only the shell's mirror of the query.
vi.mock('../hooks/useBottomTerminal', () => ({ confirmRestoredTabs: vi.fn(), reconcileRestoredTabs: vi.fn(() => []) }))
vi.mock('../hooks/usePanelTabs', () => ({ confirmRestoredPanelTerminals: vi.fn(), reconcileRestoredPanelTerminals: vi.fn(() => []) }))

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

/** Let the list route's refetch settle under fake timers. */
const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(0) })

const listAnswer = (body: TerminalEnabledAnswer) => new Response(JSON.stringify(body), { status: 200 })

/** The shell's probe and its mirror of the `terminal-enabled` query into the registry flag. */
function mountShell() {
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client: queryClient }, children)
  return renderHook(() => useTerminalRestoreProbe(), { wrapper })
}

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

  it('T1: a terminal_disabled refusal parks the tab, asks the list route again and stops the chain', async () => {
    const list = vi.spyOn(api, 'terminalSessions').mockImplementation(async () => listAnswer({ enabled: false, sessions: [] }))
    mountShell()
    await settle()
    const id = session('explicit-false')
    const { result } = renderHook(() => ({
      off: useTerminalDisabledByConfig(id),
      status: useTerminalConnStatus(id),
      any: useAnyTerminalDisabledByConfig(),
    }))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())

    act(() => { WS_INSTANCES[0].simulateDisabled() })
    await settle()

    expect(result.current).toEqual({ off: true, status: 'disconnected', any: true })
    expect(list).toHaveBeenCalledTimes(2)
    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, sessions: [] })
    expect(isTerminalEnabled()).toBe(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(WS_INSTANCES).toHaveLength(1)
  })

  it('T17: a policy lock reaches the cache from the list route the refusal asks again', async () => {
    let locked = false
    vi.spyOn(api, 'terminalSessions').mockImplementation(async () => listAnswer(
      locked ? { enabled: false, locked_by_policy: true, sessions: [] } : { enabled: false, sessions: [] }))
    mountShell()
    await settle()
    locked = true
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
    let answerStale: (r: Response) => void = () => {}
    vi.spyOn(api, 'terminalSessions')
      .mockImplementationOnce(() => new Promise<Response>(resolve => { answerStale = resolve }))
      .mockImplementation(async () => listAnswer({ enabled: false, sessions: [] }))
    mountShell()
    const id = session('late-read')
    const { result } = renderHook(() => useTerminalDisabledByConfig(id))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())

    act(() => { WS_INSTANCES[0].simulateDisabled() })
    await settle()
    act(() => { answerStale(listAnswer({ enabled: true, sessions: [] })) })
    await settle()

    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, sessions: [] })
    expect(isTerminalEnabled()).toBe(false)
    expect(result.current).toBe(true)
    expect(WS_INSTANCES).toHaveLength(1)
  })

  it('T28: a refusal sent before an enable lands after it and leaves the terminal on and redialling', async () => {
    vi.spyOn(api, 'terminalSessions').mockImplementation(async () => listAnswer({ enabled: true, sessions: [] }))
    mountShell()
    await settle()
    const id = session('stale-refusal')
    const { result } = renderHook(() => ({ off: useTerminalDisabledByConfig(id), any: useAnyTerminalDisabledByConfig() }))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())
    // The Settings switch's accepted enable, then the refusal the gateway sent before it.
    await act(async () => { await publishTerminalEnabled(queryClient, { enabled: true, locked_by_policy: false, sessions: [] }) })

    act(() => { WS_INSTANCES[0].simulateDisabled() })
    await settle()

    expect(queryClient.getQueryData<TerminalEnabledAnswer>(['terminal-enabled'])?.enabled).toBe(true)
    expect(isTerminalEnabled()).toBe(true)
    expect(result.current).toEqual({ off: false, any: false })
    expect(WS_INSTANCES).toHaveLength(2)
  })

  it('T29: tabs refused together all stay parked once the list route says off', async () => {
    vi.spyOn(api, 'terminalSessions')
      .mockImplementationOnce(async () => listAnswer({ enabled: true, sessions: [] }))
      .mockImplementation(async () => listAnswer({ enabled: false, sessions: [] }))
    mountShell()
    await settle()
    const ids = ['a', 'b', 'c', 'd'].map(n => session(`burst-${n}`))
    const { result } = renderHook(() => ids.map(id => useTerminalDisabledByConfig(id)))
    for (const id of ids) ensureTerminalConnection(id, fakeTerm(), fakeFit())

    // Two frames in one task, two more in later tasks.
    act(() => { WS_INSTANCES[0].simulateDisabled(); WS_INSTANCES[1].simulateDisabled() })
    await settle()
    act(() => { WS_INSTANCES[2].simulateDisabled() })
    await settle()
    act(() => { WS_INSTANCES[3].simulateDisabled() })
    await settle()

    expect(queryClient.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, sessions: [] })
    expect(result.current).toEqual([true, true, true, true])
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })
    expect(WS_INSTANCES).toHaveLength(4)
  })

  it('T30: a refetch that answers the same enabled body still redials the parked tab', async () => {
    vi.spyOn(api, 'terminalSessions').mockImplementation(async () => listAnswer({ enabled: true, sessions: [] }))
    mountShell()
    await settle()
    const id = session('same-answer')
    const { result } = renderHook(() => useTerminalDisabledByConfig(id))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())

    // Refused before another window turned the terminal back on; the list
    // route now answers the body the cache already holds, in the same
    // millisecond as the read before it (fake timers keep the clock still).
    act(() => { WS_INSTANCES[0].simulateDisabled() })
    await settle()

    expect(result.current).toBe(false)
    expect(WS_INSTANCES).toHaveLength(2)
  })

  it('T31: failed list reads after a refusal leave the tab parked, with no redial loop', async () => {
    const list = vi.spyOn(api, 'terminalSessions').mockImplementation(async () => new Response(null, { status: 429 }))
    mountShell()
    await settle()
    const id = session('failed-reads')
    const { result } = renderHook(() => useTerminalDisabledByConfig(id))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())

    act(() => { WS_INSTANCES[0].simulateDisabled() })
    await settle()
    for (let i = 0; i < 3; i += 1) {
      await act(async () => { await queryClient.invalidateQueries({ queryKey: ['terminal-enabled'] }) })
    }
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })

    expect(list.mock.calls.length).toBeGreaterThanOrEqual(5)
    expect(result.current).toBe(true)
    expect(WS_INSTANCES).toHaveLength(1)
  })

  it('T32: a refusal while the first list read is out, then a failed read, leaves the tab parked', async () => {
    vi.spyOn(api, 'terminalSessions')
      .mockImplementationOnce(() => new Promise<Response>(() => {}))
      .mockImplementation(async () => new Response(null, { status: 429 }))
    mountShell()
    const id = session('first-read-race')
    const { result } = renderHook(() => useTerminalDisabledByConfig(id))
    ensureTerminalConnection(id, fakeTerm(), fakeFit())

    act(() => { WS_INSTANCES[0].simulateDisabled() })
    await settle()
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000) })

    expect(result.current).toBe(true)
    expect(WS_INSTANCES).toHaveLength(1)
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

  it('T36: a refused redial leaves the retained screen, which a real attach resets before its replay', () => {
    vi.spyOn(api, 'terminalSessions').mockImplementation(async () => listAnswer({ enabled: false, sessions: [] }))
    const id = session('scrollback')
    const term = fakeTerm()
    ensureTerminalConnection(id, term, fakeFit())

    act(() => { WS_INSTANCES[0].simulateDisabled() })
    expect(term.reset).not.toHaveBeenCalled()

    act(() => { setTerminalEnabledFlag(true) })
    act(() => {
      WS_INSTANCES[1].simulateOpen()
      WS_INSTANCES[1].onmessage?.(new MessageEvent('message', { data: new Uint8Array([0x24]).buffer }))
    })
    expect(term.reset).toHaveBeenCalledTimes(1)
    expect(vi.mocked(term.reset).mock.invocationCallOrder[0]).toBeLessThan(vi.mocked(term.write).mock.invocationCallOrder[0])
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
