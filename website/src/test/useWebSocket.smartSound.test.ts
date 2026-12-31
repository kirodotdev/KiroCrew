/**
 * Smart sound (Smart notification) through the real socket handlers:
 * with Smart notification on only what waits on the person rings, a turn rings only
 * when it ended waiting, and a held or unstamped note never rings. What waits rings
 * by the same rules in either state: for the chat on screen too, and once per item.
 * Do Not Disturb, a mute and a worker chat quiet the same turns in either state. With
 * the setting off every trigger plays as it always did.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { renderHook, act, cleanup } from '@testing-library/react'
import { createElement } from 'react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createTestStore } from './helpers'
import { store as globalStore } from '../store'
import { setActiveSlot } from '../store/chatSlice'
import { useWebSocket } from '../hooks/useWebSocket'
import { MC_NOTIFICATION_EVENT, type McNotificationDetail } from '../hooks/notificationEvent'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'
import { NOTIFICATION_DND_KEY } from '../hooks/useNotificationDnd'
import { MC_THEME_SOUND_EVENT, type ThemeSoundDetail } from '../hooks/themeSound'
import { postNativeNotification } from '../lib/nativeNotify'
import { shouldNotifyOnChatComplete } from '../hooks/chatCompleteNotify'

// Opt-in, permission and window-away share a switch; duration and replay still gate.
const toastGate = vi.hoisted(() => ({ open: true, minSeconds: 0 }))
vi.mock('../hooks/chatCompleteNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/chatCompleteNotify')>()),
  shouldNotifyOnChatComplete: vi.fn((opts: { turnSeconds?: number | null; reconnecting: boolean }) =>
    toastGate.open && !opts.reconnecting
    && !(toastGate.minSeconds > 0 && typeof opts.turnSeconds === 'number' && opts.turnSeconds < toastGate.minSeconds)),
}))
vi.mock('../lib/nativeNotify', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/nativeNotify')>()),
  postNativeNotification: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: {
    chatSlots: vi.fn().mockResolvedValue([]),
    voiceConfig: vi.fn().mockResolvedValue({ autoSpeak: false }),
    approvals: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue({ notifications: [], unread: 0 }),
    chatSlotDetail: vi.fn().mockResolvedValue({ messages: [], running: false, has_more: false, total: 0, queue: [] }),
    autonudgeList: vi.fn().mockResolvedValue({ enabled: true, loops: [] }),
    monitorsList: vi.fn().mockResolvedValue({ enabled: true, monitors: [] }),
    workflowRuns: vi.fn().mockResolvedValue({ runs: [] }),
    pendingQuestions: vi.fn().mockResolvedValue([]),
  },
}))

const sockets: MockWebSocket[] = []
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
  constructor() { sockets.push(this) }
  open() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }
  frame(type: string, data: unknown) {
    act(() => this.onmessage?.(new MessageEvent('message', { data: JSON.stringify({ type, data }) })))
  }
}

const SLOT = 'chat-a'
const OTHER = 'chat-b'
const QUESTIONS = [{ question: 'Which branch?', options: [{ label: 'main' }, { label: 'dev' }] }]
let seq = 0
const note = (extra: Record<string, unknown>) => ({ kind: 'agent', title: 'n', body: '', ts: `1700000000.${++seq}`, ...extra })

describe.each([false, true])('smart sound, Smart notification %s', (preview) => {
  let testStore: ReturnType<typeof createTestStore>
  let queryClient: QueryClient
  let kinds: (string | undefined)[]
  const onSound = (event: Event) => kinds.push((event as CustomEvent<McNotificationDetail>).detail.kind)

  beforeEach(() => {
    vi.clearAllMocks()
    toastGate.open = true
    toastGate.minSeconds = 0
    sockets.length = 0
    kinds = []
    seq = 0
    if (preview) localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
    testStore = createTestStore()
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.spyOn(globalStore, 'getState').mockImplementation(testStore.getState)
    vi.spyOn(globalStore, 'subscribe').mockImplementation(testStore.subscribe)
    vi.spyOn(globalStore, 'dispatch').mockImplementation(testStore.dispatch)
    // The person is at the window, on the chat page, with another chat open.
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    window.history.replaceState({}, '', '/chat')
    testStore.dispatch(setActiveSlot(OTHER))
    vi.stubGlobal('WebSocket', MockWebSocket)
    window.addEventListener(MC_NOTIFICATION_EVENT, onSound)
  })

  afterEach(async () => {
    await act(async () => cleanup())
    queryClient.clear()
    localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
    window.removeEventListener(MC_NOTIFICATION_EVENT, onSound)
    window.history.replaceState({}, '', '/')
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  async function connect() {
    const wrapper = ({ children }: { children: React.ReactNode }) => createElement(
      Provider, { store: testStore },
      createElement(QueryClientProvider, { client: queryClient }, children),
    )
    renderHook(() => useWebSocket(), { wrapper })
    await act(async () => sockets[0].open())
    return sockets[0]
  }

  it('a: what waits rings, an approval, a permission prompt, a question card and a waiting note', async () => {
    const ws = await connect()
    ws.frame('approval', { id: 'a1', instance: 'i1', slot: SLOT, tool: 'shell', tool_input: 'ls' })
    ws.frame('chat_message', { slot: SLOT, role: 'permission', content: 'shell', ts: '1', meta: { approval_id: 'r1' } })
    ws.frame('question_card', { slot: SLOT, ask_id: 'q1', questions: QUESTIONS })
    ws.frame('notification', note({ inbox: 'waiting', slot: SLOT, channel: 'system.member' }))
    expect(kinds).toEqual(['approval', 'approval', 'approval', 'agent'])
  })

  it('b: a turn that simply finished is silent; one that ended on [OPTIONS:] or needs input rings', async () => {
    const ws = await connect()
    ws.frame('slots', [{ key: SLOT, messages: 1, running: false }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    expect(kinds).toEqual(preview ? [] : ['turn'])
    // The frame lands while the row still says the turn runs; the slots push decides.
    ws.frame('slots', [{ key: SLOT, messages: 2, running: true }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    ws.frame('slots', [{ key: SLOT, messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'] }])
    ws.frame('chat_done', { slot: SLOT, continuing: false, needs_input: true })
    expect(kinds).toEqual(preview ? ['turn', 'approval'] : ['turn', 'turn', 'approval'])
  })

  it('c: what waits rings for the chat on screen too, in either state', async () => {
    const ws = await connect()
    act(() => { testStore.dispatch(setActiveSlot(SLOT)) })
    ws.frame('approval', { id: 'a1', instance: 'i1', slot: SLOT, tool: 'shell', tool_input: 'ls' })
    ws.frame('question_card', { slot: SLOT, ask_id: 'q1', questions: QUESTIONS })
    ws.frame('notification', note({ inbox: 'waiting', slot: SLOT }))
    expect(kinds).toEqual(['approval', 'approval', 'agent'])
  })

  it('e: a held note and a note with no inbox field never ring; one marked as waiting does', async () => {
    const ws = await connect()
    ws.frame('notification', note({ inbox: 'held', slot: SLOT }))
    ws.frame('notification', note({ slot: SLOT }))
    expect(kinds).toEqual(preview ? [] : ['agent', 'agent'])
    kinds.length = 0
    ws.frame('notification', note({ kind: 'cron', channel: 'system.cron', waits: true }))
    expect(kinds).toEqual(['cron'])
  })

  it('keeps no_sound and passive silent in both states', async () => {
    const ws = await connect()
    ws.frame('notification', note({ inbox: 'waiting', no_sound: true }))
    ws.frame('notification', note({ inbox: 'waiting', priority: 'passive' }))
    expect(kinds).toEqual([])
  })

  it('f: the chat-complete OS toast shows only for a turn that ended waiting', async () => {
    const ws = await connect()
    const toasts = () => vi.mocked(postNativeNotification).mock.calls.map(([, opts]) => opts?.body)
    ws.frame('slots', [{ key: SLOT, messages: 1, running: false }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    expect(toasts()).toEqual(preview ? [] : ['Response ready'])
    ws.frame('slots', [{ key: SLOT, messages: 2, running: true }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    ws.frame('slots', [{ key: SLOT, messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'] }])
    ws.frame('chat_done', { slot: SLOT, continuing: false, needs_input: true })
    expect(toasts()).toEqual(preview
      ? ['Waiting for your input', 'Waiting for your input']
      : ['Response ready', 'Response ready', 'Waiting for your input'])
  })

  it('f2: a toast that waited for the slot row is not posted once the person is back in the chat', async () => {
    onTestFinished(() => { toastGate.open = true })
    const ws = await connect()
    const toasts = () => vi.mocked(postNativeNotification).mock.calls.map(([, opts]) => opts?.body)
    ws.frame('slots', [{ key: SLOT, messages: 2, running: true }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    // The window takes focus again before the row says the turn stopped on a choice.
    toastGate.open = false
    ws.frame('slots', [{ key: SLOT, messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'] }])
    expect(toasts()).toEqual(preview ? [] : ['Response ready'])
  })

  it.each(['after chat_done', 'already idle'])('f3: a short [OPTIONS:] turn bypasses the minimum only with Smart notification on, row %s', async arrival => {
    toastGate.minSeconds = 60
    const ws = await connect()
    const row = { key: SLOT, messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'] }
    ws.frame('slots', [{ ...row, running: arrival === 'after chat_done' }])
    ws.frame('chat_done', { slot: SLOT, continuing: false, needs_input: false, run_seconds: 10 })
    if (arrival === 'after chat_done') ws.frame('slots', [row])
    expect(vi.mocked(postNativeNotification).mock.calls.map(([, opts]) => opts?.body))
      .toEqual(preview ? ['Waiting for your input'] : [])
    expect(shouldNotifyOnChatComplete).toHaveBeenCalledExactlyOnceWith({
      slot: SLOT, reconnecting: false, turnSeconds: preview ? null : 10,
    })
  })

  it.each([
    ['Do Not Disturb', {}, {}],
    ['a session mute', { muted: true }, {}],
    ['a scheduled run', {}, { automation_started: true }],
    ["a Bot's own session", { mate_root: 'bot' }, {}],
  ])('g: %s quiets a finish and an [OPTIONS:] ending alike, with Smart notification on or off', async (quiet, rowExtra, frameExtra) => {
    if (quiet === 'Do Not Disturb') queryClient.setQueryData(NOTIFICATION_DND_KEY, { manual: true })
    const ws = await connect()
    const row = { key: SLOT, messages: 1, running: false, ...rowExtra }
    const bodies = () => vi.mocked(postNativeNotification).mock.calls.map(([, opts]) => opts?.body)
    ws.frame('slots', [row])
    ws.frame('chat_done', { slot: SLOT, continuing: false, ...frameExtra })
    expect([kinds, bodies()]).toEqual([[], []])
    ws.frame('slots', [{ ...row, messages: 2, running: true }])
    ws.frame('chat_done', { slot: SLOT, continuing: false, ...frameExtra })
    ws.frame('slots', [{ ...row, messages: 3, has_options: true, options: ['Rerun', 'Leave it'] }])
    expect([kinds, bodies()]).toEqual([[], []])
    // Input the frame itself asks for still sounds.
    ws.frame('chat_done', { slot: SLOT, continuing: false, needs_input: true, ...frameExtra })
    expect([kinds, bodies()]).toEqual([['approval'], ['Waiting for your input']])
  })

  it('g2: a Crew worker that ended on [OPTIONS:] stays its conductor\'s in either state', async () => {
    const ws = await connect()
    const row = { key: SLOT, messages: 3, running: false, crew_root: 'lead', has_options: true, options: ['Rerun', 'Leave it'] }
    ws.frame('slots', [row])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    expect(kinds).toEqual([])
    expect(postNativeNotification).not.toHaveBeenCalled()
  })

  it('f4: a short routine finish stays below the minimum in either state', async () => {
    toastGate.minSeconds = 60
    const ws = await connect()
    ws.frame('slots', [{ key: SLOT, messages: 1, running: false }])
    ws.frame('chat_done', { slot: SLOT, continuing: false, needs_input: false, run_seconds: 10 })
    expect(postNativeNotification).not.toHaveBeenCalled()
    expect(shouldNotifyOnChatComplete).toHaveBeenCalledTimes(preview ? 0 : 1)
  })

  it('f5: a turn that needs the full chat rings and toasts', async () => {
    const ws = await connect()
    ws.frame('slots', [{ key: SLOT, messages: 1, running: false, needs_full_chat: true }])
    ws.frame('chat_done', { slot: SLOT, continuing: false, needs_input: false })
    expect(kinds).toEqual(['turn'])
    expect(vi.mocked(postNativeNotification).mock.calls.map(([, opts]) => opts?.body))
      .toEqual([preview ? 'Waiting for your input' : 'Response ready'])
  })

  it('f6: a live finish waiting for its row still toasts during reconnect catch-up, without announcing replays', async () => {
    const ws = await connect()
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] })
    ws.frame('slots', [{ key: SLOT, messages: 2, running: true }])
    ws.frame('chat_done', { slot: SLOT, continuing: false })
    act(() => ws.onclose?.(new CloseEvent('close', { code: 1000 })))
    await act(async () => vi.advanceTimersByTimeAsync(0))
    await act(async () => sockets[1].open())
    sockets[1].frame('chat_done', { slot: OTHER, continuing: false, needs_input: true })
    sockets[1].frame('slots', [{ key: SLOT, messages: 3, running: false, has_options: true, options: ['Rerun', 'Leave it'] }])
    expect(vi.mocked(postNativeNotification).mock.calls.map(([, opts]) => opts?.body))
      .toEqual([preview ? 'Waiting for your input' : 'Response ready'])
    expect(shouldNotifyOnChatComplete).toHaveBeenCalledExactlyOnceWith({
      slot: SLOT, reconnecting: false, turnSeconds: null,
    })
  })

  it("g: the theme pack's message-received sound plays only with Smart notification off", async () => {
    const triggers: string[] = []
    const onTheme = (event: Event) => triggers.push((event as CustomEvent<ThemeSoundDetail>).detail.trigger)
    window.addEventListener(MC_THEME_SOUND_EVENT, onTheme)
    try {
      const ws = await connect()
      ws.frame('chat_message', { slot: SLOT, role: 'assistant', content: 'Done.', ts: '5' })
      expect(triggers).toEqual(preview ? [] : ['message-received'])
    } finally {
      window.removeEventListener(MC_THEME_SOUND_EVENT, onTheme)
    }
  })
})
