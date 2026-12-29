/**
 * "Silence chats opened by Bots and scheduled jobs" (Settings > Notifications > Desktop alerts), driven over
 * the dashboard socket the way the app wires it.
 *
 * With the opt-in on, a chat another session opened (`created_by`, `mate_root`
 * or `crew_root`) plays no sound and raises no OS toast, for its routine turn
 * ends and for the bell notes it publishes. The person's own chat, a Bot's own
 * thread and a note with no slot keep both. A worker that stops for the person
 * (a question, a failed turn), a tool approval and a critical note still alert,
 * and the unread mark is unchanged. With the opt-in off every case behaves as
 * before, which the same table pins.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, act, cleanup } from '@testing-library/react'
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
    notificationChannels: vi.fn().mockResolvedValue([]),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    autonudgeList: vi.fn().mockResolvedValue({ enabled: false, loops: [] }),
    monitorsList: vi.fn().mockResolvedValue({ enabled: false, monitors: [] }),
    pendingQuestions: vi.fn().mockResolvedValue([]),
    sessions: vi.fn().mockResolvedValue({ sessions: [], has_more: false }),
  },
}))
// The finished-chat toast's own opt-in and away checks are not under test: every
// completion that passes the attention gate reaches the toast.
vi.mock('../hooks/chatCompleteNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/chatCompleteNotify')>()),
  shouldNotifyOnChatComplete: (opts: { slot?: string | null; reconnecting: boolean }) => !!opts.slot && !opts.reconnecting,
}))
vi.mock('../lib/nativeNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/nativeNotify')>()),
  postNativeNotification,
  nativeNotificationPermitted: () => true,
}))
// The person is away, so a feed note may become an OS toast.
vi.mock('../hooks/windowAway', () => ({ isWindowAway: () => true }))

import { useWebSocket } from '../hooks/useWebSocket'
import { useNativeNotification } from '../hooks/useNativeNotification'
import { store as globalStore } from '../store'
import { setActiveSlot, clearMessages } from '../store/chatSlice'
import { markSlotRead, sseSlots } from '../store/dashboardSlice'
import { clearAllNotifications } from '../store/notificationsSlice'
import { _resetSlotReadRelayForTest } from '../lib/slotReadRelay'
import { APPROVAL_KIND, MC_NOTIFICATION_EVENT, TURN_DONE_KIND } from '../hooks/notificationEvent'
import { _resetTurnErrorsForTest } from '../hooks/turnError'
import { __setFeaturePreviewLockKnownForTests } from '../utils/editionLocks'
import { QUIET_WORKER_CHATS_KEY, saveQuietWorkerChats } from '../hooks/quietWorkerChats'

const HUMAN = 'slot-human'
const MATE = 'member-bot.memory-bot'
const MATE_WORKER = 'slot-mate-worker'
const CONDUCTOR = 'slot-conductor'
const CREW_WORKER = 'slot-crew-worker'
const AGENT_CHAT = 'slot-agent-opened'
const CRON = 'cron-job-1'
const CRON_OPENED = 'slot-cron-opened'
const ALL = [HUMAN, MATE, MATE_WORKER, CONDUCTOR, CREW_WORKER, AGENT_CHAT, CRON, CRON_OPENED]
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

describe('Silence chats opened by Bots and scheduled jobs', () => {
  let chimes: string[] = []
  let noteSeq = 0
  const onChime = (e: Event) => { chimes.push((e as CustomEvent<{ kind: string }>).detail.kind) }

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    _resetSlotReadRelayForTest()
    _resetTurnErrorsForTest()
    __setFeaturePreviewLockKnownForTests(true)
    WS_INSTANCES.length = 0
    vi.stubGlobal('WebSocket', MockWebSocket)
    chimes = []
    window.addEventListener(MC_NOTIFICATION_EVENT, onChime)
    globalStore.dispatch(setActiveSlot('slot-elsewhere'))
  })

  afterEach(async () => {
    // Unmount first: the resets below go through the shared store, which a
    // mounted hook would re-render on outside act.
    await act(async () => cleanup())
    window.removeEventListener(MC_NOTIFICATION_EVENT, onChime)
    _resetSlotReadRelayForTest()
    _resetTurnErrorsForTest()
    __setFeaturePreviewLockKnownForTests(false)
    vi.unstubAllGlobals()
    for (const key of ALL) globalStore.dispatch(markSlotRead(key))
    globalStore.dispatch(clearAllNotifications())
    globalStore.dispatch(sseSlots([]))
    globalStore.dispatch(clearMessages())
    globalStore.dispatch(setActiveSlot(null))
  })

  async function mount() {
    const wrapper = ({ children }: { children: ReactNode }) => {
      const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
      return createElement(Provider, { store: globalStore },
        createElement(QueryClientProvider, { client: qc }, children))
    }
    renderHook(() => { useWebSocket(); useNativeNotification('Kiro', '') }, { wrapper })
    const ws = WS_INSTANCES[0]
    act(() => { ws.simulateOpen() })
    act(() => {
      globalStore.dispatch(sseSlots([
        { key: HUMAN, messages: 1, running: false },
        { key: MATE, messages: 1, running: false, mode: 'member' },
        { key: MATE_WORKER, messages: 1, running: true, created_by: MATE, mate_root: MATE },
        { key: CONDUCTOR, messages: 1, running: false, crew_mode_root: true },
        { key: CREW_WORKER, messages: 1, running: true, created_by: CONDUCTOR, crew_root: CONDUCTOR },
        { key: AGENT_CHAT, messages: 1, running: true, created_by: HUMAN },
        { key: CRON, messages: 1, running: true },
        { key: CRON_OPENED, messages: 1, running: true, created_by: 'cron:job-2' },
      ]))
    })
    // Let the boot fetches (the notification list among them) land first, so a
    // later snapshot cannot replace the note a test sends.
    await act(async () => {})
    return ws
  }
  // Async, so the store updates a note's arrival schedules settle inside act.
  const send = (ws: MockWebSocket, frame: unknown) => act(async () => { ws.simulateMessage(frame) })
  const done = (slot: string, extra: Record<string, unknown> = {}) =>
    ({ type: 'chat_done', data: { slot, ts: '2026-12-08T00:00:05Z', continuing: false, ...extra } })
  const errorRow = (slot: string) =>
    ({ type: 'chat_message', data: { slot, role: 'error', content: 'x', ts: '2026-12-08T00:00:01Z' } })
  const note = (slot: string | undefined, extra: Record<string, unknown> = {}) => {
    noteSeq += 1
    return {
      type: 'notification',
      data: {
        kind: 'agent', title: `note ${noteSeq}`, body: 'b', priority: 'default', channel: 'system.agent',
        ts: `2026-12-08T00:00:${String(noteSeq).padStart(2, '0')}.000Z`, ...(slot ? { slot } : {}), ...extra,
      },
    }
  }
  const unread = () => globalStore.getState().dashboard.unreadSlots

  // [chat, routine turn end sound with the opt-in off, with it on]
  const TURN_END: [string, string, string[], string[]][] = [
    ['the person\'s own chat', HUMAN, [TURN_DONE_KIND], [TURN_DONE_KIND]],
    ['a Bot\'s own thread', MATE, [TURN_DONE_KIND], [TURN_DONE_KIND]],
    ['a Bot worker', MATE_WORKER, [], []],
    ['a Crew Mode crew member', CREW_WORKER, [], []],
    ['a chat an agent opened with session_create', AGENT_CHAT, [TURN_DONE_KIND], []],
    ['a chat a script cron opened', CRON_OPENED, [TURN_DONE_KIND], []],
  ]

  describe.each([false, true])('with the opt-in %s', (on) => {
    beforeEach(() => { if (on) saveQuietWorkerChats(true) })

    it.each(TURN_END)('%s: a routine turn end', async (_name, slot, offSound, onSound) => {
      const ws = await mount()
      await send(ws, done(slot))
      const expected = on ? onSound : offSound
      expect(chimes).toEqual(expected)
      expect(postNativeNotification).toHaveBeenCalledTimes(expected.length)
    })

    it('a cron run\'s turn end plays nothing either way', async () => {
      const ws = await mount()
      await send(ws, done(CRON, { automation_started: true }))
      expect(chimes).toEqual([])
      expect(postNativeNotification).not.toHaveBeenCalled()
    })

    it.each([
      ['the person\'s own chat', HUMAN, true],
      ['a Bot\'s own thread', MATE, true],
      ['a Bot worker', MATE_WORKER, false],
      ['a Crew Mode crew member', CREW_WORKER, false],
      ['a chat an agent opened', AGENT_CHAT, false],
      ['no session (a cron or system note)', undefined, true],
    ])('%s: a bell note it published', async (_name, slot, alertsWhenOn) => {
      const ws = await mount()
      await send(ws, note(slot))
      const alerts = !on || alertsWhenOn
      expect(chimes).toEqual(alerts ? ['agent'] : [])
      expect(postNativeNotification).toHaveBeenCalledTimes(alerts ? 1 : 0)
      // The bell row lands whatever the opt-in says.
      expect(globalStore.getState().notifications.items).toHaveLength(1)
    })

    it('a worker note stays without a toast after its worker leaves the slot list', async () => {
      const ws = await mount()
      await send(ws, note(MATE_WORKER))
      act(() => {
        globalStore.dispatch(sseSlots([
          { key: HUMAN, messages: 1, running: false },
          { key: MATE, messages: 1, running: false, mode: 'member' },
        ]))
      })
      expect(postNativeNotification).toHaveBeenCalledTimes(on ? 0 : 1)
    })

    it('a worker chat that stops on a question still sounds, as approval, and toasts', async () => {
      const ws = await mount()
      await send(ws, done(AGENT_CHAT, { needs_input: true }))
      expect(chimes).toEqual([APPROVAL_KIND])
      expect(postNativeNotification).toHaveBeenCalledTimes(1)
    })

    it('a worker chat whose turn ended in a terminal error still sounds, as approval, and toasts', async () => {
      const ws = await mount()
      await send(ws, errorRow(AGENT_CHAT))
      await send(ws, done(AGENT_CHAT))
      expect(chimes).toEqual([APPROVAL_KIND])
      expect(postNativeNotification).toHaveBeenCalledTimes(1)
    })

    it('a tool approval note from a worker chat still sounds and toasts', async () => {
      const ws = await mount()
      await send(ws, note(MATE_WORKER, { kind: 'approval', channel: 'system.approval', priority: 'critical' }))
      expect(chimes).toEqual(['approval'])
      expect(postNativeNotification).toHaveBeenCalledTimes(1)
    })

    it('a worker\'s message that offers the person choices still sounds and toasts', async () => {
      const ws = await mount()
      await send(ws, note(MATE_WORKER, { asks_user: true }))
      expect(chimes).toEqual(['agent'])
      expect(postNativeNotification).toHaveBeenCalledTimes(1)
    })

    it('a worker chat\'s stopped-chat alert (a failed turn) still sounds and toasts', async () => {
      const ws = await mount()
      await send(ws, note(MATE_WORKER, { channel: 'system.turn' }))
      expect(chimes).toEqual(['agent'])
      expect(postNativeNotification).toHaveBeenCalledTimes(1)
    })

    it('a critical note from a worker chat still sounds and toasts', async () => {
      const ws = await mount()
      await send(ws, note(MATE_WORKER, { priority: 'critical' }))
      expect(chimes).toEqual(['agent'])
      expect(postNativeNotification).toHaveBeenCalledTimes(1)
    })

    it('a worker chat\'s finished turn still marks it unread', async () => {
      const ws = await mount()
      await send(ws, done(AGENT_CHAT))
      expect(unread()).toContain(AGENT_CHAT)
    })
  })

  it('stores the opt-in as "1", and anything else reads as off', async () => {
    saveQuietWorkerChats(true)
    expect(localStorage.getItem(QUIET_WORKER_CHATS_KEY)).toBe('1')
    localStorage.setItem(QUIET_WORKER_CHATS_KEY, 'yes')
    const ws = await mount()
    await send(ws, done(AGENT_CHAT))
    expect(chimes).toEqual([TURN_DONE_KIND])
  })
})
