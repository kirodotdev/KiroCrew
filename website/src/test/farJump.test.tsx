/**
 * A jump to a message that is not in the rows on screen asks the server once for the
 * rows around it, and the transcript draws those in place of the live list. The page's
 * own hooks run over a real store, and the real API client reads from a small copy of
 * the server's page contract, which counts. One display row stands for one message.
 */
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useMemo, useRef, type ReactNode } from 'react'
import { Provider, shallowEqual } from 'react-redux'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../hooks/useChatPins', () => ({
  useChatPins: () => ({
    pins: [], loading: false, error: null, clearError: vi.fn(), isPinned: () => false,
    pinMessage: vi.fn(async () => undefined), unpinMessage: vi.fn(async () => undefined), unpinById: vi.fn(async () => undefined), refresh: vi.fn(),
  }),
}))

import { resetPromptAboveForTests } from '../api/promptAbove'
import { clearScrollAnchor, loadScrollAnchor, saveScrollAnchor } from '../hooks/virtualizer/ScrollAnchorCache'
import { i18nT } from '../i18n/t'
import { useDrawnTranscript, useScrollToLiveEnd } from '../pages/chat/page/drawnTranscript'
import { useFarJump } from '../pages/chat/page/farJump'
import { useTranscriptJumps } from '../pages/chat/page/transcriptJumps'
import { useTranscriptPins } from '../pages/chat/page/transcriptPins'
import type { DisplayItem } from '../pages/chat/types'
import { useAppSelector } from '../store'
import chatReducer, {
  appendMessage, appendSlotMessage, drawnPaging, historyWindowOf, openActivityToTool, openHistoryWindow, sseChatMessage, type ChatState,
} from '../store/chatSlice'
import type { ChatMessage } from '../types'
import { fakeTranscriptServer, savedRow, savedRows, type FakeTranscript } from './fakeTranscriptServer'
import { createTestStore } from './helpers'

const SLOT = 'far-1'
const ROWS = 3000
const LIVE_ROWS = 100
const NOT_FOUND = i18nT('components.chatPane.earlier_messages_unavailable')
const LOAD_FAILED = i18nT('components.chatPane.earlier_messages_load_failed')

let server: FakeTranscript
const at = (i: number) => savedRow(i)
const mid = (i: number) => `m-${i}`
const mids = (rows: readonly ChatMessage[]) => rows.map(m => m.meta?.mid)
const run = (from: number, to: number) => Array.from({ length: to - from }, (_, i) => mid(from + i))
/** What each read asked for, without the prompt above the page. */
const asked = () => server.reads.map(q => Object.fromEntries([...q].filter(([k]) => k !== 'prompt_above')))

function mount(over: Partial<ChatState> = {}) {
  const live = server.rows.slice(-LIVE_ROWS)
  const store = createTestStore({
    chat: {
      ...chatReducer(undefined, { type: '@@INIT' }), activeSlot: SLOT, messages: live,
      slotHasMore: true, slotOldestIndex: server.rows.length - LIVE_ROWS, slotCursorKey: SLOT, ...over,
    },
  })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const spies = {
    navToMessage: vi.fn(), markJump: vi.fn(), scrollToPinnedPrompt: vi.fn(), setEditLast: vi.fn(), scrollToListEnd: vi.fn(),
    /** The transcript follows its end. */
    follows: vi.fn(() => true),
  }
  const view = renderHook(() => {
    const activeSlot = useAppSelector(s => s.chat.activeSlot)
    const liveMessages = useAppSelector(s => s.chat.messages)
    const liveRef = useRef(liveMessages)
    liveRef.current = liveMessages
    const paging = useAppSelector(s => drawnPaging(s.chat), shallowEqual)
    const drawn = useDrawnTranscript({ dispatch: store.dispatch, activeSlot, transcriptShown: true })
    const farJump = useFarJump({ dispatch: store.dispatch, activeSlot, inHistory: drawn.inHistory, entry: drawn.entry })
    const items = useMemo<DisplayItem[]>(() => drawn.messages.map((msg, idx) => ({ kind: 'single', msg, idx })), [drawn.messages])
    const itemsRef = useRef(items)
    itemsRef.current = items
    const rowOf = (m: ChatMessage) => itemsRef.current.findIndex(it => it.kind === 'single' && it.msg.meta?.mid === m.meta?.mid && it.msg.ts === m.ts)
    const navToMessage = useRef((m: ChatMessage, opts?: unknown) => { const on = rowOf(m) >= 0; if (on) spies.navToMessage(m.meta?.mid, opts); return on }).current
    const scroller = useRef<HTMLDivElement>(document.createElement('div'))
    const endReturnRef = useRef(() => {})
    const pins = useTranscriptPins({
      embedded: false, dispatch: store.dispatch, isMobile: false, activeSlot, messages: drawn.messages, messagesRef: drawn.messagesRef, liveMessagesRef: liveRef,
      slotRunning: false, splitMode: false, crewWindow: null, slotHasMore: paging.slotHasMore, slotOldestIndex: paging.slotOldestIndex,
      cursorIsForActiveSlot: paging.cursorIsForActiveSlot, loadingOlder: paging.loadingOlder, activeViewIsBoundedPage: false, isWelcomeState: false,
      activeSlotRemoteBound: false, scrollerRef: scroller, search: { isOpen: false } as never, navToDisplayIndex: vi.fn(), navToMessage,
      pinnedJumpChrome: () => 64, scrollToPinnedPrompt: spies.scrollToPinnedPrompt, rowOfMessage: rowOf, markStep: vi.fn(), markJump: spies.markJump,
      splitFeatureEnabled: false, regenerating: false, setEditLast: spies.setEditLast, editSeqRef: { current: 0 }, renderedDisplayItems: items,
      renderedTranscript: { messages: drawn.messages, displayItems: items }, rowsTrailList: false, insertIntoComposer: vi.fn(), farJump, endReturnRef,
    } as unknown as Parameters<typeof useTranscriptPins>[0])
    useTranscriptJumps({
      messages: drawn.messages, liveMessages, farJump, messageToDisplayIdx: pins.messageToDisplayIdx, navToMessage, rowOfMessage: rowOf, activeSlot,
      cursorIsForActiveSlot: paging.cursorIsForActiveSlot, slotHasMore: paging.slotHasMore, slotOldestIndex: paging.slotOldestIndex,
      initialMsgRef: { current: null }, initialMidRef: { current: null }, initialSidRef: { current: null }, markJump: spies.markJump,
      handleJumpToPinnedMessage: pins.handleJumpToPinnedMessage,
    })
    const { scrollBottom, followAllowed } = useScrollToLiveEnd({ dispatch: store.dispatch, scrollListEnd: spies.scrollToListEnd, autoFollowAllowed: spies.follows, endReturnRef })
    return { drawn, pins, scrollToEnd: scrollBottom, followAllowed }
  }, { wrapper: ({ children }: { children: ReactNode }) => <Provider store={store}><QueryClientProvider client={client}>{children}</QueryClientProvider></Provider> })
  const pins = () => view.result.current.pins
  const settled = () => waitFor(() => expect(pins().pageWalkShown).toBe(false))
  const jump = (i: number, opts: Parameters<ReturnType<typeof useTranscriptPins>['handleJumpToPinnedMessage']>[2] = { origin: 'pin' }, id: string | null = mid(i)) =>
    act(() => { pins().handleJumpToPinnedMessage(at(i).ts ?? '', id ?? undefined, opts) })
  const chat = () => store.getState().chat
  const drawnMids = () => mids(view.result.current.drawn.messages)
  return {
    ...view, ...spies, store, pins, settled, jump, chat, drawnMids,
    /** A jump, and all that it brings. */
    async go(...how: Parameters<typeof jump>) { jump(...how); await settled() },
    /** The rows `from` to `to` are drawn. */
    shows: (from: number, to: number) => expect(drawnMids()).toEqual(run(from, to)),
    showsLive: () => expect(historyWindowOf(chat())).toBeNull(),
    /** Every scroll to a row: one, to row `i`. */
    wentTo: (i: number, behavior: ScrollBehavior) => expect(spies.navToMessage.mock.calls).toEqual([[mid(i), { behavior, align: 'center' }]]),
    /** What the page says of the jump. */
    said: () => [pins().pinStatus, pins().pinError],
    /** A scroll to the live end; `now` when the reader asks for it. */
    toEnd: (now?: boolean) => act(() => view.result.current.scrollToEnd(now)),
  }
}
/** A page with old rows on screen, from the top of the chat. */
async function inHistory() {
  const page = mount()
  page.jump(40)
  await page.settled()
  page.shows(0, 140)
  server.reads.length = 0
  page.navToMessage.mockClear()
  return page
}
/** A page whose jump to the top of the chat is on its way, until `release`. */
async function onItsWay() {
  const release = server.hold()
  const page = mount()
  page.jump(40)
  await waitFor(() => expect(server.reads).toHaveLength(1))
  return { page, release }
}

beforeEach(() => {
  // A place in old rows lives as long as the page, and every test here is a new page.
  clearScrollAnchor(SLOT)
  server = fakeTranscriptServer(SLOT, savedRows(ROWS))
  vi.stubGlobal('fetch', vi.fn(server.fetch))
})
afterEach(() => {
  vi.unstubAllGlobals()
  resetPromptAboveForTests()
})

describe('a jump to a message that is not loaded', () => {
  it('asks once, however far it is, and lands on the row with its mark', async () => {
    const page = mount()
    const live = page.chat().messages
    page.jump(40)
    expect(page.pins().pageWalkShown).toBe(true)
    await page.settled()
    expect(asked()).toEqual([{ around: mid(40), around_ts: at(40).ts, limit: '200' }])
    page.shows(0, 140)
    expect(page.chat().messages).toBe(live)
    // Nothing lies between there and here, so the view does not glide.
    page.wentTo(40, 'auto')
    expect(page.markJump).toHaveBeenCalledWith(at(40).ts, false, mid(40))
    expect(page.said()).toEqual([null, null])
  })

  it('a message written before ids existed is found by its time', async () => {
    server.rows = server.rows.map((m, i) => (i === 40 ? { ...m, meta: {} } : m))
    const page = mount()
    await page.go(40, undefined, null)
    expect(asked()).toEqual([{ around: '', around_ts: at(40).ts, limit: '200' }])
    expect(page.markJump).toHaveBeenCalledTimes(1)
  })

  it('a loaded message needs no request and glides, as any jump on screen', () => {
    const page = mount()
    // By its id: the time in a saved pin can be the sender's own.
    page.jump(ROWS - 21, undefined, mid(ROWS - 20))
    expect(server.reads).toHaveLength(0)
    page.wentTo(ROWS - 20, 'smooth')
    expect(page.pins().pageWalkShown).toBe(false)
  })

  it('the pinned card\'s jump enters the list with the prompt under the card', async () => {
    const page = mount()
    await page.go(40, { origin: 'earlier', landUnderCard: true })
    expect(page.chat().historyEntry?.target).toMatchObject({ mid: mid(40), top: 64 })
    expect(page.scrollToPinnedPrompt).toHaveBeenCalledWith(40)
    expect(page.navToMessage).not.toHaveBeenCalled()
  })

  it.each([
    ['the server does not have', []],
    // A superseded steer whose successor is not in the page either draws nothing.
    ['the transcript does not draw', [savedRow(40, { role: 'permission', meta: { resolved: 'allow' } })]],
  ])('reports a row that %s as gone, and the list stays', async (_what, row) => {
    server.rows = [...server.rows.slice(0, 40), ...row, ...server.rows.slice(41)]
    const page = mount()
    const before = page.chat()
    await page.go(40, { origin: 'earlier' })
    expect(server.reads).toHaveLength(1)
    expect(page.said()).toEqual([NOT_FOUND, null])
    expect(page.chat()).toEqual(before)
  })

  it('reports a failed request, and the next jump works', async () => {
    server.failWith = 500
    const page = mount()
    await page.go(40, { origin: 'search' })
    expect(page.pins().pinError).toBe(LOAD_FAILED)
    page.showsLive()
    server.failWith = null
    await page.go(40, { origin: 'search' })
    expect(page.drawnMids()).toContain(mid(40))
    expect(page.pins().pinError).toBeNull()
  })

  it('a second jump while the first loads replaces it', async () => {
    const { page, release } = await onItsWay()
    // Outside `act`, as in the browser, the second jump is drawn in a later task than the one
    // in which the request it ends settles.
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', false)
    page.pins().handleJumpToPinnedMessage(at(1500).ts ?? '', mid(1500), { origin: 'pin' })
    await waitFor(() => expect(server.reads).toHaveLength(2))
    release()
    await page.settled()
    page.shows(1400, 1600)
    expect(page.navToMessage.mock.calls.map(([m]) => m)).toEqual([mid(1500)])
    // The list was replaced once: the first answer never reached it.
    expect(page.chat().historyEntry?.n).toBe(1)
  })

  it('the reader\'s own scroll ends it, and its rows never replace the list', async () => {
    const { page, release } = await onItsWay()
    act(() => { page.pins().cancelPageWalk() })
    expect(page.pins().pageWalkShown).toBe(false)
    expect(vi.mocked(fetch).mock.lastCall?.[1]?.signal?.aborted).toBe(true)
    await act(async () => { release() })
    page.shows(ROWS - LIVE_ROWS, ROWS)
    expect(page.said()).toEqual([null, null])
  })

  it('leaving the chat ends it', async () => {
    const { page, release } = await onItsWay()
    act(() => { page.store.dispatch({ type: 'chat/setActiveSlot', payload: 'other' }) })
    await page.settled()
    await act(async () => { release() })
    expect(page.chat().historyWindow ?? null).toBeNull()
    expect(page.navToMessage).not.toHaveBeenCalled()
  })

  it('waits while the chat is still being opened', async () => {
    const page = mount({ slotSwitchRequestId: 'switch-1', slotSwitchTarget: SLOT })
    page.jump(40)
    expect(server.reads).toHaveLength(0)
    expect(page.pins().pageWalkShown).toBe(true)
    act(() => { page.store.dispatch({ type: 'chat/switchSlot/rejected', meta: { requestId: 'switch-1', arg: SLOT, aborted: true }, error: {} }) })
    await page.settled()
    expect(server.reads).toHaveLength(1)
    page.shows(0, 140)
  })

  it('rows that arrive meanwhile reach the live list and do not ask again', async () => {
    const { page, release } = await onItsWay()
    for (let i = ROWS; i < ROWS + 5; i++) {
      server.append(at(i))
      act(() => { page.store.dispatch(sseChatMessage({ slot: SLOT, ...at(i) } as never)) })
    }
    release()
    await page.settled()
    expect(server.reads).toHaveLength(1)
    page.shows(0, 140)
    expect(mids(page.chat().messages)).toEqual(run(ROWS - LIVE_ROWS, ROWS + 5))
  })
})

describe('a gateway that cannot read the rows around a message', () => {
  it('is asked once and then paged back, page by page, to the message', async () => {
    server.knowsAround = false
    const page = mount()
    await page.go(2650)
    expect(asked()).toEqual([
      { around: mid(2650), around_ts: at(2650).ts, limit: '200' },
      { limit: '100', before: '2900' }, { limit: '100', before: '2800' }, { limit: '100', before: '2700' },
    ])
    page.showsLive()
    expect(mids(page.chat().messages)).toEqual(run(2600, ROWS))
    expect(page.navToMessage).toHaveBeenCalledWith(mid(2650), { behavior: 'smooth', align: 'center' })
  })
})

describe('a scroll to the end that was decided for the live list', () => {
  // The start of a turn asks whether the reader follows, and scrolls a moment later.
  it.each([
    ['leaves the reader at the message they jumped to in that moment', true, undefined, false],
    ['goes there when the reader asks for it', true, true, true],
    ['goes there when the reader did not follow: that leaves no note behind', false, undefined, true],
  ])('%s', async (_what, follows, now, atEnd) => {
    const page = mount()
    page.follows.mockReturnValue(follows)
    expect(page.result.current.followAllowed()).toBe(follows)
    await page.go(40)
    page.toEnd(now)
    expect(page.drawnMids()).toEqual(atEnd ? run(ROWS - LIVE_ROWS, ROWS) : run(0, 140))
    // A list that is entered opens at its end.
    expect(page.scrollToListEnd).not.toHaveBeenCalled()
    // It was about that one scroll: the next press of "jump to latest" counts.
    page.toEnd()
    page.showsLive()
  })

  it('runs when no list replaced the live one', () => {
    const page = mount()
    page.result.current.followAllowed()
    page.toEnd()
    page.toEnd(true)
    expect(page.scrollToListEnd.mock.calls).toEqual([[undefined], [true]])
  })
})

describe('a chat that was left from old rows', () => {
  beforeEach(() => {
    localStorage.clear()
    saveScrollAnchor(SLOT, { key: 'a-1', top: -30, row: { mid: mid(40), ts: at(40).ts } })
  })

  it('opens them again at the row, with one request and no mark', async () => {
    const page = mount()
    await page.settled()
    expect(asked()).toEqual([{ around: mid(40), around_ts: at(40).ts, limit: '200' }])
    expect(page.chat().historyEntry?.target).toEqual({ mid: mid(40), ts: at(40).ts, top: -30 })
    expect(page.navToMessage).not.toHaveBeenCalled()
    expect(page.markJump).not.toHaveBeenCalled()
    expect(loadScrollAnchor(SLOT)?.row?.mid).toBe(mid(40))
  })

  it.each([
    ['the row is gone, and forgets the place', () => { server.rows = server.rows.slice(41) }, true],
    ['the server cannot read around a row, and forgets the place', () => { server.knowsAround = false }, true],
    ['the request fails, and keeps the place', () => { server.failWith = 500 }, false],
  ])('opens at its live end and says nothing when %s', async (_why, before, forgotten) => {
    before()
    const page = mount()
    const live = page.drawnMids()
    await page.settled()
    expect(server.reads).toHaveLength(1)
    expect(page.drawnMids()).toEqual(live)
    expect(page.said()).toEqual([null, null])
    expect(loadScrollAnchor(SLOT) === null).toBe(forgotten)
  })

  it.each(['before its rows are there', 'from its rows'])('goes to the live end when the reader asks for it %s, and forgets the place', async when => {
    const page = mount()
    if (when === 'from its rows') await page.settled()
    page.toEnd(true)
    await page.settled()
    page.shows(ROWS - LIVE_ROWS, ROWS)
    expect(loadScrollAnchor(SLOT)).toBeNull()
  })
})

describe('while old rows are on screen', () => {
  it('a jump to another of them asks for nothing and keeps the list', async () => {
    const page = await inHistory()
    page.jump(100)
    expect(server.reads).toHaveLength(0)
    page.wentTo(100, 'smooth')
    expect(page.chat().historyEntry?.n).toBe(1)
  })

  it('a jump to a row of the live list draws that list again, without a request', async () => {
    const page = await inHistory()
    await page.go(ROWS - 20)
    expect(server.reads).toHaveLength(0)
    page.showsLive()
    expect(page.chat().historyEntry).toMatchObject({ n: 2, target: { mid: mid(ROWS - 20) } })
    page.wentTo(ROWS - 20, 'auto')
  })

  it('a jump far from both lists asks once and replaces the old rows', async () => {
    const page = await inHistory()
    await page.go(1500)
    expect(server.reads).toHaveLength(1)
    page.shows(1400, 1600)
    expect(page.chat().historyEntry).toMatchObject({ n: 2, target: { mid: mid(1500) } })
  })

  it('a message of anybody reaches the live list and moves no reader', async () => {
    const page = await inHistory()
    const { historyEntry } = page.chat()
    const rows = page.drawnMids()
    const from = (content: string, meta: object) => ({ role: 'user', content, cls: 'msg msg-u', ts: '2026-12-05T00:00:00Z', meta }) as unknown as ChatMessage
    act(() => {
      // Sent here with "jump to the bottom when you send" off, and steered in from elsewhere.
      page.store.dispatch(appendMessage(from('mine', { clientTs: 1 })))
      page.store.dispatch(appendSlotMessage({ slot: SLOT, message: from('theirs', { steer: true, sendId: 's-9' }) }))
    })
    expect(page.chat().messages.slice(-2).map(m => m.content)).toEqual(['mine', 'theirs'])
    expect(page.drawnMids()).toEqual(rows)
    expect(page.chat().historyEntry).toBe(historyEntry)
  })

  it('going to another chat leaves the place that one was left at', async () => {
    const page = await inHistory()
    const place = { key: 'b-1', top: 12 }
    saveScrollAnchor('other', place)
    act(() => { page.store.dispatch({ type: 'chat/setActiveSlot', payload: 'other' }) })
    expect(loadScrollAnchor('other')).toEqual(place)
  })

  it('editing the last request draws the live list and opens its newest request', async () => {
    const page = await inHistory()
    act(() => { page.pins().handleEditLastRequest() })
    page.showsLive()
    page.wentTo(ROWS - 2, 'auto')
    expect(page.setEditLast).toHaveBeenCalledWith({ seq: 1, ts: at(ROWS - 2).ts, index: LIVE_ROWS - 2 })
  })

  it('"Show in chat" for a call in the live list draws that list at the call', async () => {
    server.rows = server.rows.map((m, i) => (i === ROWS - 1 ? savedRow(i, { role: 'tool', meta: { tool_call_id: 'call-9' } }) : m))
    const page = await inHistory()
    act(() => { page.store.dispatch(openActivityToTool('call-9')) })
    page.showsLive()
    expect(page.navToMessage).toHaveBeenLastCalledWith(mid(ROWS - 1), { behavior: 'smooth', align: 'center' })
  })

  it('a request another read of this chat ended is asked again', async () => {
    const page = await inHistory()
    const release = server.hold()
    page.jump(1500)
    await waitFor(() => expect(server.reads).toHaveLength(1))
    // The window opened again around the row on screen, as a rewound chat does.
    void act(() => { void page.store.dispatch(openHistoryWindow({ slot: SLOT, target: { mid: mid(60) } })) })
    await waitFor(() => expect(server.reads).toHaveLength(3))
    release()
    await page.settled()
    page.shows(1400, 1600)
  })
})
