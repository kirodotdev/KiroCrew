/**
 * A jump to a prompt above the loaded rows, from any origin, pages older history in
 * without waiting for the rows of the page that just landed, and a scroll event
 * does not abort that page while the jump is pending
 * (pages/chat/page/transcriptPins.ts, pages/chat/page/transcriptPaging.ts).
 *
 * Both hooks run in one component here, sharing the ref the page hands them, over a
 * scroller whose scroll events the test sends. A prompt already in the list still waits
 * for its row, and a scroll event with no jump pending still aborts the in-flight page.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import type { ReactNode } from 'react'

const h = vi.hoisted(() => ({
  chat: {} as Record<string, unknown>,
  virt: null as null | Record<string, unknown>,
}))
vi.mock('../hooks/useChatPins', () => ({
  useChatPins: () => ({
    pins: [], loading: false, error: null, clearError: vi.fn(), isPinned: () => false,
    pinMessage: vi.fn(async () => undefined), unpinMessage: vi.fn(async () => undefined), unpinById: vi.fn(async () => undefined), refresh: vi.fn(),
  }),
}))
vi.mock('../hooks/usePanelTabs', async (orig) => ({ ...(await orig<typeof import('../hooks/usePanelTabs')>()), openPanelView: vi.fn() }))
vi.mock('../store', async (orig) => ({
  ...(await orig<typeof import('../store')>()),
  store: { getState: () => ({ chat: h.chat }), dispatch: vi.fn(), subscribe: vi.fn() },
}))
vi.mock('../store/chatSlice', async (orig) => ({
  ...(await orig<typeof import('../store/chatSlice')>()),
  loadOlderMessages: vi.fn(() => 'LOAD_OLDER'),
  abortActiveOlderFetch: vi.fn(),
}))
vi.mock('../hooks/virtualizer/useVirtualChat', () => ({ useVirtualChat: () => h.virt }))

import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'
import { abortActiveOlderFetch } from '../store/chatSlice'
import { useTranscriptPins } from '../pages/chat/page/transcriptPins'
import { useTranscriptPaging } from '../pages/chat/page/transcriptPaging'
import { i18nT } from '../i18n/t'
import { useTranscriptJumps } from '../pages/chat/page/transcriptJumps'
import { clearMessageJump, requestMessageJump } from '../lib/pendingMessageJump'
import { createTestStore } from './helpers'

type PinsProps = Parameters<typeof useTranscriptPins>[0]
type PagingProps = Parameters<typeof useTranscriptPaging>[0]

const msg = (role: string, ts: string, mid: string) =>
  ({ role, content: `${role} ${ts}`, ts, cls: '', meta: { mid } }) as unknown as ChatMessage
const rows = (messages: ChatMessage[]): DisplayItem[] => messages.map((m, idx) => ({ kind: 'single', msg: m, idx }))
const NOT_FOUND = i18nT('components.chatPane.earlier_messages_unavailable')

// What the older-page request answers: a page, nothing, or an error.
let older: () => Promise<unknown> = async () => ({})
const dispatch = vi.fn((action: unknown) => (action === 'LOAD_OLDER' ? { unwrap: () => older() } : action))
const pageLoads = () => dispatch.mock.calls.filter(([a]) => a === 'LOAD_OLDER').length

function scroller() {
  const el = document.createElement('div')
  Object.defineProperty(el, 'clientHeight', { configurable: true, get: () => 500 })
  Object.defineProperty(el, 'scrollHeight', { configurable: true, get: () => 5000 })
  document.body.appendChild(el)
  return el
}
/** A scroll event on the transcript; true when it aborted the in-flight page. */
const scrollAborts = (el: HTMLElement): boolean => {
  vi.mocked(abortActiveOlderFetch).mockClear()
  el.dispatchEvent(new Event('scroll'))
  return vi.mocked(abortActiveOlderFetch).mock.calls.length === 1
}

const target = msg('user', 't1', 'm1')
const loaded = [msg('assistant', 't2', 'm2'), msg('assistant', 't3', 'm3')]

/** The page's props for a list; the rows drawn trail it unless `rowsTrailList` is false. */
function listProps(messages: ChatMessage[], drawn: ChatMessage[], over: Partial<PinsProps> = {}): Partial<PinsProps> {
  return {
    messages, messagesRef: { current: messages }, rowsTrailList: drawn !== messages,
    renderedDisplayItems: rows(drawn), renderedTranscript: { messages: drawn, displayItems: rows(drawn) },
    rowOfMessage: vi.fn((m: ChatMessage) => drawn.indexOf(m)),
    ...over,
  }
}

function mount(first: Partial<PinsProps>, { withRef = true, searchJump = false } = {}) {
  const el = scroller()
  h.virt = {
    scrollerRef: { current: el }, getFollow: () => false, scrollToBottom: vi.fn(), farmIsMeasured: () => true,
    mountIndex: () => false, estimateRowTop: () => null, isAtBottom: true, virtualItems: [], retainRange: vi.fn(),
  }
  const walking = withRef ? { current: false } : undefined
  const reduxStore = createTestStore()
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const base = {
    embedded: false, dispatch: dispatch as never, isMobile: false, activeSlot: 'slot-a', slotRunning: false, splitMode: false, crewWindow: null,
    slotHasMore: true, slotOldestIndex: 40, cursorIsForActiveSlot: true, loadingOlder: false, activeViewIsBoundedPage: false, isWelcomeState: false,
    activeSlotRemoteBound: false, scrollerRef: { current: el }, search: { isOpen: false } as never, navToDisplayIndex: vi.fn(), navToMessage: vi.fn(() => true),
    pinnedJumpChrome: () => 0, scrollToPinnedPrompt: vi.fn(), markStep: vi.fn(), markJump: vi.fn(), splitFeatureEnabled: false, regenerating: false,
    setEditLast: vi.fn(), editSeqRef: { current: 0 }, insertIntoComposer: vi.fn(),
    ...first,
  } as PinsProps
  const view = renderHook((over: Partial<PinsProps>) => {
    const p = { ...base, ...over }
    const pins = useTranscriptPins({ ...p, jumpWalkingRef: walking })
    // Search all chats files its jump through the same hook the chat page runs.
    useTranscriptJumps({
      messages: p.messages ?? [], messageToDisplayIdx: new Map(), navToMessage: vi.fn(() => true), rowOfMessage: p.rowOfMessage ?? (() => -1),
      activeSlot: p.activeSlot ?? 'slot-a', cursorIsForActiveSlot: p.cursorIsForActiveSlot ?? true, slotHasMore: p.slotHasMore ?? true, slotOldestIndex: p.slotOldestIndex ?? 0,
      initialMsgRef: { current: null }, initialMidRef: { current: null }, initialSidRef: { current: null }, markJump: vi.fn(),
      handleJumpToPinnedMessage: searchJump ? pins.handleJumpToPinnedMessage : vi.fn(),
    })
    useTranscriptPaging({
      dispatch: p.dispatch, activeSlot: p.activeSlot, slotRunning: false, slotHasMore: p.slotHasMore, scrollerRef: { current: el as HTMLDivElement },
      canMeasure: () => true, scrollerWidthBucket: 1, vGetFollowRef: { current: () => true }, vScrollerElRef: { current: el }, lastRealInputAtRef: { current: 0 },
      sentinelPagesSinceInputRef: { current: 0 }, walkPagesSinceInputRef: { current: 0 }, walkLastInputAtRef: { current: Number.NEGATIVE_INFINITY },
      vScrollToBottomRef: { current: () => {} }, vFarmIsMeasuredRef: { current: () => true }, earlierBarInViewRef: { current: () => false },
      mountIndexRef: { current: () => false }, estimateRowTopRef: { current: () => null }, displayItemsRef: { current: [{ kind: 'single' } as never] },
      setPinExpanded: vi.fn(), setPinned: vi.fn(), updatePinnedPrompt: vi.fn(), isStreaming: false, setRefusedPress: vi.fn(),
      renderedDisplayItems: [], anchorAltId: () => '', prefetchStartIndex: undefined, stableAnchorId: () => '', virtualKey: (_it, i) => String(i),
      jumpWalkingRef: walking,
    } as PagingProps)
    return pins
  }, { initialProps: {} as Partial<PinsProps>, wrapper: ({ children }: { children: ReactNode }) => <Provider store={reduxStore}><QueryClientProvider client={client}>{children}</QueryClientProvider></Provider> })
  return { el, base, ...view }
}

const cardJump = { origin: 'earlier', landUnderCard: true } as const

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'setTimeout', 'clearTimeout', 'Date', 'requestAnimationFrame', 'cancelAnimationFrame'] })
  vi.setSystemTime(new Date('2026-03-01T12:00:00Z'))
  h.chat = { loadingOlder: false, slotHasMore: true, slotOlderError: null, slotCursorKey: 'slot-a', activeSlot: 'slot-a' }
  dispatch.mockClear()
  vi.mocked(abortActiveOlderFetch).mockClear()
  older = async () => ({})
})
afterEach(() => {
  vi.useRealTimers()
  clearMessageJump(null)
  document.body.replaceChildren()
})

describe("the pinned card's jump while its prompt is above the loaded rows", () => {
  it('asks for the next older page while the rows trail the list', () => {
    const { result } = mount(listProps(loaded, [loaded[0]]))
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', cardJump) })
    expect(pageLoads()).toBe(1)
  })

  it('asks for the next page again after a landing that still lacks the prompt', () => {
    const { result, rerender } = mount(listProps(loaded, [loaded[0]]))
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', cardJump) })
    const next = [msg('assistant', 't0', 'm0'), ...loaded]
    rerender({ ...listProps(next, loaded), slotOldestIndex: 30 })
    expect(pageLoads()).toBe(2)
  })

  it('does not abort the in-flight page on a scroll event while the jump is pending', () => {
    const { result, el } = mount(listProps(loaded, [loaded[0]]))
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', cardJump) })
    expect(scrollAborts(el)).toBe(false)
  })

  it('aborts the in-flight page on a scroll event when no card jump is pending', () => {
    const { el } = mount(listProps(loaded, loaded))
    expect(scrollAborts(el)).toBe(true)
  })

  it('with no ref given, a scroll event aborts as before and the jump still pages on', () => {
    const { result, el } = mount(listProps(loaded, [loaded[0]]), { withRef: false })
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', cardJump) })
    expect(pageLoads()).toBe(1)
    expect(scrollAborts(el)).toBe(true)
  })

  it('aborts on a scroll event again once the reader dismisses the loading notice', () => {
    const { result, el } = mount(listProps(loaded, [loaded[0]]))
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', cardJump) })
    expect(scrollAborts(el)).toBe(false)
    act(() => { result.current.dismissPinStatus() })
    expect(scrollAborts(el)).toBe(true)
  })

  it.each([
    ['lands', async () => {}, (v: ReturnType<typeof mount>) => {
      const landed = [target, ...loaded]
      v.rerender(listProps(landed, landed))
    }],
    ['fails', async () => { older = async () => { throw new Error('page failed') } }, async () => {}],
    ['finds nothing', async () => { older = async () => null }, async () => {}],
    ['is left with the chat', async () => {}, (v: ReturnType<typeof mount>) => { v.rerender({ activeSlot: 'slot-b' }) }],
  ])('aborts on a scroll event again once the card jump %s', async (_name, arrange, settle) => {
    await arrange()
    const v = mount(listProps(loaded, [loaded[0]]))
    act(() => { v.result.current.handleJumpToPinnedMessage('t1', 'm1', cardJump) })
    await act(async () => { await settle(v) })
    expect(scrollAborts(v.el)).toBe(true)
  })

  it('waits for the row of a prompt already in the list, and reports nothing missing', () => {
    const inList = [target, ...loaded]
    const { result, base, rerender } = mount(listProps(inList, loaded, { slotHasMore: false, slotOldestIndex: 0 }))
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', cardJump) })
    expect(pageLoads()).toBe(0)
    expect(result.current.pinStatus).not.toBe(NOT_FOUND)
    expect(base.scrollToPinnedPrompt).not.toHaveBeenCalled()
    rerender(listProps(inList, inList, { slotHasMore: false, slotOldestIndex: 0 }))
    expect(base.scrollToPinnedPrompt).toHaveBeenCalledWith(0)
  })

  it('waits for the row of a prompt already in the list while older history remains', () => {
    const { result } = mount(listProps([target, ...loaded], loaded))
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', cardJump) })
    expect(pageLoads()).toBe(0)
  })

  it('gives the not-found answer once, when the history ends without the prompt', async () => {
    older = async () => null
    const { result, rerender } = mount(listProps(loaded, loaded))
    await act(async () => { result.current.handleJumpToPinnedMessage('t1', 'm1', cardJump) })
    expect(pageLoads()).toBe(1)
    expect(result.current.pinStatus).toBe(NOT_FOUND)
    rerender({ slotOldestIndex: 40 })
    expect(pageLoads()).toBe(1)
  })
})

describe('every jump origin whose prompt is above the loaded rows pages on while the rows trail the list', () => {
  it.each(['pin', 'quote', 'link', 'earlier'] as const)('the %s jump asks for the next older page, and a scroll event does not abort it', (origin) => {
    const { result, el } = mount(listProps(loaded, [loaded[0]]))
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', { origin }) })
    expect(pageLoads()).toBe(1)
    expect(scrollAborts(el)).toBe(false)
  })

  it.each(['pin', 'quote', 'link', 'earlier'] as const)('the %s jump to a prompt already in the list waits for its row', (origin) => {
    const { result } = mount(listProps([target, ...loaded], loaded))
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', { origin }) })
    expect(pageLoads()).toBe(0)
  })

  it('the split-pane collapse jump pages on too, and a scroll event does not abort it', () => {
    const { result, el } = mount(listProps(loaded, [loaded[0]]))
    act(() => { result.current.setPendingPinnedJump({ slotKey: 'slot-a', messageTs: 't1', mid: 'm1', origin: 'earlier' }) })
    expect(pageLoads()).toBe(1)
    expect(scrollAborts(el)).toBe(false)
  })

  it('a jump Search all chats asks for pages on too, and a scroll event does not abort it', () => {
    const { el } = mount(listProps(loaded, [loaded[0]]), { searchJump: true })
    act(() => { requestMessageJump({ slotKey: 'slot-a', ts: 't1', mid: 'm1' }) })
    expect(pageLoads()).toBe(1)
    expect(scrollAborts(el)).toBe(false)
  })
})
