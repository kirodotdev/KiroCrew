/**
 * A loaded crew pane plays its sounds on the hub's computer, so the hub's Do Not
 * Disturb, relayed in the host model, quiets the pane's routine notes and finished
 * turns. What the gateway's own Do Not Disturb exempts still alerts, and the
 * notes stay unread in the pane's bell. The crew's own Do Not Disturb is off
 * throughout. Driven through the real bridge and the dashboard socket.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { render, renderHook, act } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const { postNativeNotification } = vi.hoisted(() => ({ postNativeNotification: vi.fn() }))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    notificationDnd: vi.fn().mockResolvedValue({ until: null, manual: false }),
    notificationChannels: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    autonudgeList: vi.fn().mockResolvedValue({ enabled: false, loops: [] }),
    monitorsList: vi.fn().mockResolvedValue({ enabled: false, monitors: [] }),
    pendingQuestions: vi.fn().mockResolvedValue([]),
    sessions: vi.fn().mockResolvedValue({ sessions: [], has_more: false }),
  },
}))
// The opt-in and away checks are not under test: let every eligible
// completion reach the toast so the spy records the attention gate alone.
vi.mock('../hooks/chatCompleteNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/chatCompleteNotify')>()),
  shouldNotifyOnChatComplete: (opts: { slot?: string | null; reconnecting: boolean }) => !!opts.slot && !opts.reconnecting,
}))
vi.mock('../lib/nativeNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/nativeNotify')>()),
  postNativeNotification,
}))

vi.mock('../lib/embedded', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/embedded')>()),
  isEmbeddedPane: () => true,
}))

import EmbeddedHostBridge from '../components/EmbeddedHostBridge'
import { hostDndActive } from '../hooks/hostDnd'
import { useNativeNotification } from '../hooks/useNativeNotification'
import { useWebSocket } from '../hooks/useWebSocket'
import { store as globalStore } from '../store'
import { setActiveSlot, clearMessages } from '../store/chatSlice'
import { markSlotRead, sseSlots } from '../store/dashboardSlice'
import { _resetSlotReadRelayForTest } from '../lib/slotReadRelay'
import { APPROVAL_KIND, MC_LIVE_NOTIFICATION_EVENT, MC_NOTIFICATION_EVENT, TURN_DONE_KIND } from '../hooks/notificationEvent'
import { _resetTurnErrorsForTest } from '../hooks/turnError'
import { clearAllNotifications } from '../store/notificationsSlice'

// A fixed clock: only Date is faked, so the socket hooks keep real timers.
const NOW = new Date(2026, 10, 6, 21, 0).getTime()
const SLOT = 'slot-own'
const ON_SCREEN = 'slot-on-screen'
const WS_INSTANCES: MockWebSocket[] = []

class MockWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  send = vi.fn()
  close = vi.fn(() => { this.readyState = MockWebSocket.CLOSED })
  constructor(public url: string) { WS_INSTANCES.push(this) }
  simulateOpen() { this.readyState = MockWebSocket.OPEN; this.onopen?.(new Event('open')) }
  simulateMessage(data: unknown) { this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) })) }
}

describe("the hub's Do Not Disturb in a loaded crew pane", () => {
  let chimes: string[] = []
  const originalParent = window.parent
  const onChime = (e: Event) => { chimes.push((e as CustomEvent<{ kind: string }>).detail.kind) }

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSlotReadRelayForTest()
    _resetTurnErrorsForTest()
    WS_INSTANCES.length = 0
    vi.stubGlobal('WebSocket', MockWebSocket)
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW)
    Object.defineProperty(window, 'parent', { configurable: true, value: { postMessage: vi.fn() } })
    Object.defineProperty(document, 'referrer', { configurable: true, value: 'http://127.0.0.1:8787/' })
    // Away, so an eligible note also reaches the OS toast.
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => true })
    chimes = []
    window.addEventListener(MC_NOTIFICATION_EVENT, onChime)
    globalStore.dispatch(clearAllNotifications())
    globalStore.dispatch(setActiveSlot(ON_SCREEN))
  })

  afterEach(() => {
    window.removeEventListener(MC_NOTIFICATION_EVENT, onChime)
    delete (document as { hidden?: boolean }).hidden
    delete (document as { referrer?: string }).referrer
    Object.defineProperty(window, 'parent', { configurable: true, value: originalParent })
    _resetSlotReadRelayForTest()
    _resetTurnErrorsForTest()
    vi.unstubAllGlobals()
    vi.useRealTimers()
    act(() => {
      globalStore.dispatch(clearAllNotifications())
      globalStore.dispatch(markSlotRead(SLOT))
      globalStore.dispatch(sseSlots([]))
      globalStore.dispatch(clearMessages())
      globalStore.dispatch(setActiveSlot(null))
    })
  })

  const relay = (fields: Record<string, unknown>) => act(() => {
    window.dispatchEvent(new MessageEvent('message', {
      source: window.parent, origin: 'http://127.0.0.1:8787', data: { type: 'mc-host-model', v: 1, tabs: [], ...fields },
    }))
  })

  async function mount(fields: Record<string, unknown>) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(Provider, { store: globalStore }, createElement(QueryClientProvider, { client: qc }, children))
    render(createElement(EmbeddedHostBridge), { wrapper })
    relay(fields)
    renderHook(() => { useWebSocket(); useNativeNotification('Crew', '') }, { wrapper })
    const ws = WS_INSTANCES[0]
    await act(async () => { ws.simulateOpen() })
    act(() => {
      globalStore.dispatch(sseSlots([
        { key: ON_SCREEN, messages: 1, running: false },
        { key: SLOT, messages: 1, running: true },
      ]))
    })
    return ws
  }
  const note = (ws: MockWebSocket, fields: Record<string, unknown> = {}) => act(() => {
    ws.simulateMessage({ type: 'notification', data: { kind: 'info', title: 'Report ready', body: '', ts: '2026-11-06T21:00:00Z', priority: 'default', ...fields } })
  })
  const turn = (ws: MockWebSocket, done: Record<string, unknown> = {}) => act(() => {
    ws.simulateMessage({ type: 'chat_message', data: { slot: SLOT, role: 'assistant', content: 'x', ts: '2026-11-05T00:00:01Z' } })
    ws.simulateMessage({ type: 'chat_done', data: { slot: SLOT, ts: '2026-11-05T00:00:05Z', continuing: false, ...done } })
  })
  const ON = { dnd: { until: null, manual: true } }
  const TIMED = { dnd: { until: NOW / 1000 + 3600, manual: false } }
  const alerts = () => [chimes.length, postNativeNotification.mock.calls.length]

  it.each([['manual', ON], ['timed', TIMED]])('a routine note makes no sound or toast while it is on (%s), and stays unread', async (_state, on) => {
    note(await mount(on))
    expect(alerts()).toEqual([0, 0])
    const row = globalStore.getState().notifications.items.find(n => n.title === 'Report ready')
    expect(row).toMatchObject({ priority: 'default' })
    expect(row?.acked).toBeFalsy()
  })

  it.each([
    ['a critical note', { priority: 'critical' }],
    ['a note that asks now', { asks_now: true }],
    ['an approval', { kind: 'approval', channel: 'system.approval' }],
  ])('%s still alerts', async (_what, fields) => {
    note(await mount(ON), fields)
    expect(alerts()).toEqual([1, 1])
  })

  it('a note whose app says it asks is held, since the gateway did not spare it', async () => {
    note(await mount(ON), { asks_user: true, channel: 'app.tracker' })
    expect(alerts()).toEqual([0, 0])
  })

  it('the arrival still reaches its other listeners, which mark a run on screen read', async () => {
    const arrivals = vi.fn()
    window.addEventListener(MC_LIVE_NOTIFICATION_EVENT, arrivals)
    note(await mount(ON))
    window.removeEventListener(MC_LIVE_NOTIFICATION_EVENT, arrivals)
    expect(arrivals).toHaveBeenCalledTimes(1)
  })

  it('a routine finish is quiet; one that waits on the person still sounds', async () => {
    const ws = await mount(ON)
    turn(ws)
    expect(chimes).toEqual([])
    expect(postNativeNotification).not.toHaveBeenCalled()
    turn(ws, { needs_input: true })
    expect(chimes).toEqual([APPROVAL_KIND])
  })

  it('alerts again when the hub turns it off, and never replays what it held', async () => {
    const ws = await mount(ON)
    note(ws)
    relay({ dnd: { until: null, manual: false } })
    expect(alerts()).toEqual([0, 0])
    note(ws, { title: 'Second report', ts: '2026-11-06T21:01:00Z' })
    expect(alerts()).toEqual([1, 1])
    expect(postNativeNotification).toHaveBeenLastCalledWith('Second report', expect.anything())
  })

  it('a relay Crew page follows the state its desktop app wrote', () => {
    const page = window as { __kiroCrewHostDnd?: unknown }
    onTestFinished(() => { delete page.__kiroCrewHostDnd })
    expect(hostDndActive()).toBe(false)
    page.__kiroCrewHostDnd = { until: null, manual: true }
    expect(hostDndActive()).toBe(true)
    page.__kiroCrewHostDnd = 'on'
    expect(hostDndActive()).toBe(false)
  })

  it.each([
    ['an older hub that relays none', {}],
    ['an end time already past', { dnd: { until: NOW / 1000 - 1, manual: false } }],
    ['an unreadable value', { dnd: 'on' }],
  ])('%s leaves the pane as it was', async (_what, fields) => {
    const ws = await mount(fields)
    note(ws)
    turn(ws)
    expect(chimes).toEqual(['info', TURN_DONE_KIND])
  })
})
