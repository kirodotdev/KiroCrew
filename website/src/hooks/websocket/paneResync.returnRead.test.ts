/** A reply the live stream lost, landed on the open chat by the return resync
 *  or the behind-the-server re-read (`paneResync.ts`), is relayed as read the
 *  way the reconnect catch-up relays it (`reconnectCatchUp.shownRow.test.ts`),
 *  or the gateway keeps the read from before it and every device badges it. */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { slotMessagesQueryKey } from '../../api/slotMessagesQuery'
import { store } from '../../store'
import { clearSlotState, refreshSlot, selectTurnInterrupted, setActiveSlot } from '../../store/chatSlice'
import { sseSlots, markSlotRead } from '../../store/dashboardSlice'
import { __resetSharedUnreadQueueForTests } from '../../store/dashboard/unread'
import { bindSlotReadSender, shownHere, _resetSlotReadRelayForTest } from '../../lib/slotReadRelay'
import { holdChatTranscriptMount } from '../../lib/mountedChatTranscript'
import { queueRead, queuedReads } from '../../lib/readOutbox'
import { api } from '../../api/client'
import type { ChatSlot } from '../../types'
import type { StreamBuffers } from './streamBuffers'
import { applyServerReads } from './serverReads'
import { useSlotListSync } from './slotList'
import { attachReturnResync, clearBehindReads, RETURN_RESYNC_MIN_HIDDEN_MS } from './paneResync'

vi.mock('../../api/client', () => ({
  api: { chatSlotDetail: vi.fn(), chatSlots: vi.fn().mockReturnValue(new Promise(() => {})) },
}))

const EPOCH = '2026-11-13T08:00:00+00:00'
const OLD_READ = '2026-11-13T10:00:00+00:00'
const SHOWN = '2026-11-13T12:00:00+00:00'
const LATER = '2026-11-13T12:30:00+00:00'
const asked = { role: 'user', content: 'run the Linux cases', cls: 'msg msg-u', ts: OLD_READ, meta: { mid: 'u1' } }
const reply = { role: 'assistant', content: 'while you were away', cls: 'msg msg-a', ts: SHOWN, meta: { mid: 'a1' } }
const page = (messages: object[]) => ({ messages, running: false, has_more: false, total: messages.length, queue: [], turn: 1, turn_gen: 'g' })
const sent: Array<[string, string | undefined]> = []
const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
const buffers = { hasPendingChunks: () => false, flushChunks: () => {} } as unknown as StreamBuffers

/** A row as the gateway lists it once the reply is written: read before it. */
const slotRow = (key: string, extra: Partial<ChatSlot> = {}): ChatSlot => ({
  key, title: key, messages: 2, last_message: reply.content, running: false, interrupted: false,
  last_read_ts: OLD_READ, read_epoch: EPOCH, unread_ts: SHOWN, last_ts: SHOWN, turn: 1, turn_gen: 'g', ...extra,
} as ChatSlot)
/** chat-a as the tab held it when its socket went quiet: the ask, no reply. */
const behindRow = (extra: Partial<ChatSlot> = {}): ChatSlot =>
  slotRow('chat-a', { messages: 1, last_message: asked.content, unread_ts: OLD_READ, last_ts: OLD_READ, ...extra })
const otherRow = (): ChatSlot => slotRow('chat-b', { unread_ts: OLD_READ })

const detailCalls = (slot: string) => vi.mocked(api.chatSlotDetail).mock.calls.filter(c => c[0] === slot).length
const shows = (content: string) => store.getState().chat.messages.some(m => m.content === content)
const readsOf = (slot: string) => sent.filter(([s]) => s === slot)

/** The person opens chat-b, and the next slot list (the gateway still holds the read from before the reply) is applied. */
function unreadAfterSwitchingAway(more: ChatSlot[] = []): string[] {
  store.dispatch(setActiveSlot('chat-b'))
  store.dispatch(sseSlots([slotRow('chat-a'), otherRow(), ...more]))
  applyServerReads(store.getState().dashboard.slots, { dispatch: store.dispatch, queryClient })
  return store.getState().dashboard.unreadSlots
}

describe('a re-read that lands a lost reply on the open chat', () => {
  let hidden = false
  let clock = 1_000_000
  let focus: ReturnType<typeof vi.spyOn>
  let detach: () => void = () => {}

  const setHidden = (value: boolean) => {
    hidden = value
    act(() => { document.dispatchEvent(new Event('visibilitychange')) })
  }
  const returnAfter = (ms: number) => {
    setHidden(true)
    clock += ms
    setHidden(false)
  }

  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    __resetSharedUnreadQueueForTests()
    _resetSlotReadRelayForTest()
    clearBehindReads()
    sent.length = 0
    bindSlotReadSender((slot, ts) => { queueRead(slot, ts); sent.push([slot, ts]) })
    vi.mocked(api.chatSlotDetail).mockReset()
    vi.mocked(api.chatSlotDetail).mockResolvedValue(page([asked, reply]) as never)
    window.history.pushState({}, '', '/chat')
    hidden = false
    clock = 1_000_000
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
    focus = vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    store.dispatch(clearSlotState())
    store.dispatch(sseSlots([behindRow(), otherRow()]))
    store.dispatch(setActiveSlot('chat-a'))
    for (const key of [...store.getState().dashboard.unreadSlots]) store.dispatch(markSlotRead(key))
    detach = attachReturnResync(store.dispatch, queryClient, () => clock)
  })

  afterEach(() => {
    detach()
    focus.mockRestore()
    delete (document as unknown as { hidden?: boolean }).hidden
    store.dispatch(setActiveSlot(null))
    store.dispatch(sseSlots([]))
    store.dispatch(clearSlotState())
    queryClient.clear()
    _resetSlotReadRelayForTest()
    window.history.pushState({}, '', '/')
  })

  it.each([
    ['after a hide of 5 s', () => returnAfter(RETURN_RESYNC_MIN_HIDDEN_MS)],
    ['on a restore from the back-forward cache', () => act(() => { window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true })) })],
  ])('%s, relays the reply the resync landed as read, so switching away does not badge it', async (_when, comeBack) => {
    comeBack()
    await vi.waitFor(() => expect(readsOf('chat-a')).toEqual([['chat-a', SHOWN]]))
    expect(shows(reply.content)).toBe(true)
    expect(queuedReads()).toEqual({ 'chat-a': SHOWN })
    expect(unreadAfterSwitchingAway()).toEqual([])
  })

  it("covers a crew conductor's member approval rows with its read, as every conductor read does, and keeps the member's own badge", async () => {
    const member = slotRow('worker', { crew_root: 'chat-a', running: true, pending_approval: true, last_agent_ts: LATER })
    store.dispatch(sseSlots([behindRow(), otherRow(), member]))
    returnAfter(RETURN_RESYNC_MIN_HIDDEN_MS)
    await vi.waitFor(() => expect(readsOf('chat-a')).toEqual([['chat-a', LATER]]))
    expect(unreadAfterSwitchingAway([member])).toEqual(['worker'])
  })

  it('warms a mounted pane that is not the open chat and sends no read for it', async () => {
    const stop = new QueryObserver(queryClient, {
      queryKey: slotMessagesQueryKey('member-bot', undefined),
      queryFn: () => new Promise(() => {}),
      staleTime: Infinity,
    }).subscribe(() => {})
    onTestFinished(stop)
    returnAfter(RETURN_RESYNC_MIN_HIDDEN_MS)
    await vi.waitFor(() => expect(detailCalls('member-bot')).toBe(1))
    await vi.waitFor(() => expect(shows(reply.content)).toBe(true))
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(readsOf('member-bot')).toEqual([])
    expect(shownHere('member-bot')).toBeUndefined()
  })

  it('in an unfocused window sends no read and keeps the reply as shown here', async () => {
    focus.mockReturnValue(false)
    returnAfter(RETURN_RESYNC_MIN_HIDDEN_MS)
    await vi.waitFor(() => expect(shownHere('chat-a')).toBe(SHOWN))
    expect(sent).toEqual([])
    expect(unreadAfterSwitchingAway()).toEqual([])
  })

  it.each([
    ['/settings', false],
    ['/apps/notes', true],
  ])('on %s (an app chat panel mounted: %s) relays and keeps nothing, so the reply still badges', async (path, panel) => {
    const release = panel ? holdChatTranscriptMount() : () => {}
    onTestFinished(release)
    window.history.pushState({}, '', path)
    returnAfter(RETURN_RESYNC_MIN_HIDDEN_MS)
    await vi.waitFor(() => expect(shows(reply.content)).toBe(true))
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(sent).toEqual([])
    expect(shownHere('chat-a')).toBeUndefined()
    release()
    expect(unreadAfterSwitchingAway()).toEqual(['chat-a'])
  })

  it('after a hide under 5 s reads nothing and relays nothing', async () => {
    returnAfter(RETURN_RESYNC_MIN_HIDDEN_MS - 1)
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(detailCalls('chat-a')).toBe(0)
    expect(sent).toEqual([])
  })

  /** The open chat holds the ask with no reply; then a slot list says the turn was answered. */
  async function reReadBehindServer() {
    detach()
    detach = () => {}
    store.dispatch(clearSlotState())
    store.dispatch(setActiveSlot('chat-a'))
    vi.mocked(api.chatSlotDetail).mockResolvedValueOnce(page([asked]) as never)
    await act(async () => { await store.dispatch(refreshSlot('chat-a')) })
    expect(selectTurnInterrupted(store.getState(), 'chat-a')).toBe(true)
    const sync = renderHook(() => useSlotListSync(store.dispatch, queryClient, buffers)).result.current
    for (const rows of [[behindRow({ interrupted: true }), otherRow()], [slotRow('chat-a'), otherRow()]]) {
      act(() => { sync.onSlots({ type: 'slots', data: rows }, rows, JSON.stringify(rows)) })
    }
    await vi.waitFor(() => expect(shows(reply.content)).toBe(true))
  }

  it('the behind-the-server re-read of the open chat relays the reply it landed as read', async () => {
    await reReadBehindServer()
    await vi.waitFor(() => expect(readsOf('chat-a')).toEqual([['chat-a', SHOWN]]))
    expect(unreadAfterSwitchingAway()).toEqual([])
  })

  it('in a hidden tab the behind-the-server re-read sends no read and keeps the reply as shown here, as a live row', async () => {
    hidden = true
    await reReadBehindServer()
    await vi.waitFor(() => expect(shownHere('chat-a')).toBe(SHOWN))
    expect(sent).toEqual([])
  })
})
