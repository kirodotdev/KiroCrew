/** The history search's "Show in chat" in the main chat (transcriptPins.ts `handleJumpToSearchHit`): it lands a loaded hit with the
 *  flash, pages older history in for one that is not loaded while it says so, and reports a hit that left the chat. */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
vi.mock('../hooks/useChatPins', () => ({
  useChatPins: () => ({ pins: [], loading: false, error: null, clearError: vi.fn(), isPinned: () => false, pinMessage: vi.fn(), unpinMessage: vi.fn(), unpinById: vi.fn(), refresh: vi.fn() }),
}))
vi.mock('../hooks/usePanelTabs', async (orig) => ({ ...(await orig<typeof import('../hooks/usePanelTabs')>()), openPanelView: vi.fn() }))

import { i18nT } from '../i18n/t'
import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'
import { useTranscriptPins } from '../pages/chat/page/transcriptPins'

type Props = Parameters<typeof useTranscriptPins>[0]

function withQueryClient() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
}
const msg = (role: string, ts: string, mid: string) =>
  ({ role, content: `${role} ${ts}`, ts, cls: '', meta: { mid } }) as unknown as ChatMessage
const rows = (messages: ChatMessage[]): DisplayItem[] => messages.map((m, idx) => ({ kind: 'single', msg: m, idx }))

const pagingDispatch = (page: () => Promise<unknown>) => vi.fn((action: unknown) => (typeof action === 'function' ? { unwrap: page } : action))

const LOADING = i18nT('pages.chatPage.loading_earlier_messages')
const LOADED = [msg('assistant', 't2', 'm2'), msg('assistant', 't3', 'm3')]

function props(over: Partial<Props> = {}): Props {
  const messages = over.messages ?? LOADED
  return {
    embedded: false, dispatch: pagingDispatch(async () => ({})) as never, isMobile: false, activeSlot: 'slot-a', messages,
    messagesRef: { current: messages }, slotRunning: false, splitMode: false, crewWindow: null, slotHasMore: true, slotOldestIndex: 40,
    cursorIsForActiveSlot: true, loadingOlder: false, activeViewIsBoundedPage: false, isWelcomeState: false, activeSlotRemoteBound: false,
    scrollerRef: { current: null }, search: { isOpen: true } as never, navToDisplayIndex: vi.fn(), navToMessage: vi.fn(() => true), pinnedJumpChrome: () => 0,
    scrollToPinnedPrompt: vi.fn(), markStep: vi.fn(), markJump: vi.fn(), splitFeatureEnabled: false, regenerating: false, setEditLast: vi.fn(),
    editSeqRef: { current: 0 }, renderedDisplayItems: rows(messages), renderedTranscript: { messages, displayItems: rows(messages) },
    rowsTrailList: false, insertIntoComposer: vi.fn(),
    rowOfMessage: vi.fn((m: ChatMessage) => messages.indexOf(m)),
    ...over,
  } as Props
}

function landedWith(hit: ChatMessage): Partial<Props> {
  const landed = [hit, ...LOADED]
  return {
    messages: landed, messagesRef: { current: landed }, slotHasMore: false, slotOldestIndex: 0,
    renderedDisplayItems: rows(landed), renderedTranscript: { messages: landed, displayItems: rows(landed) },
    rowOfMessage: vi.fn((m: ChatMessage) => landed.indexOf(m)),
  }
}

function mount(base: Props) {
  return renderHook((over: Partial<Props>) => useTranscriptPins({ ...base, ...over }), {
    initialProps: {} as Partial<Props>, wrapper: withQueryClient(),
  })
}

beforeEach(() => { vi.clearAllMocks() })

describe('Show in chat from the history search', () => {
  it('lands a loaded hit by its id and flashes it as a jump made in this chat', () => {
    const base = props()
    const { result } = mount(base)
    act(() => { result.current.handleJumpToSearchHit('t3', 'm3') })
    expect(base.navToMessage).toHaveBeenCalledWith(LOADED[1], { behavior: 'smooth', align: 'center' })
    // `false`: the flash, not the landing highlight a link from elsewhere gets.
    expect(base.markJump).toHaveBeenCalledWith('t3', false, 'm3')
    expect(result.current.pinStatus).toBeNull()
  })

  it('pages older history in for a hit that is not loaded, saying so, and lands it when its page arrives', async () => {
    const dispatch = pagingDispatch(async () => ({}))
    const base = props({ dispatch: dispatch as never })
    const { result, rerender } = mount(base)
    act(() => { result.current.handleJumpToSearchHit('t1', 'm1') })
    expect(result.current.pinStatus).toBe(LOADING)
    await waitFor(() => expect(dispatch).toHaveBeenCalledTimes(1))
    expect(base.markJump).not.toHaveBeenCalled()
    rerender(landedWith(msg('assistant', 't1', 'm1')))
    expect(base.markJump).toHaveBeenCalledWith('t1', false, 'm1')
    expect(result.current.pinStatus).toBeNull()
  })

  it("reports a hit that is no longer in the chat with the share link's copy", async () => {
    const base = props({ dispatch: pagingDispatch(async () => null) as never })
    const { result } = mount(base)
    act(() => { result.current.handleJumpToSearchHit('t1', 'm1') })
    await waitFor(() => expect(result.current.pinStatus).toBe(i18nT('pages.chat.deepLink.message_unavailable')))
  })

  it('stops a search jump and keeps its error visible when an in-flight older-page request fails', async () => {
    let rejectPage!: (reason: Error) => void
    const page = new Promise<unknown>((_resolve, reject) => { rejectPage = reject })
    const dispatch = pagingDispatch(() => page)
    const base = props({ dispatch: dispatch as never })
    const { result, rerender } = mount(base)

    act(() => { result.current.handleJumpToSearchHit('t1', 'm1') })
    await waitFor(() => expect(dispatch).toHaveBeenCalledTimes(1))
    rerender({ loadingOlder: true })
    await act(async () => {
      rejectPage(new Error('boom'))
      await page.catch(() => undefined)
    })

    await waitFor(() => expect(result.current.pinError).toBe(i18nT('components.chatPane.earlier_messages_load_failed')))
    expect(result.current.pinStatus).toBeNull()
    rerender({ loadingOlder: false })
    expect(dispatch).toHaveBeenCalledTimes(1)
    expect(result.current.pinError).toBe(i18nT('components.chatPane.earlier_messages_load_failed'))
  })

  it('ignores a failed page that belongs to a replaced search jump', async () => {
    let rejectPage!: (reason: Error) => void
    const page = new Promise<unknown>((_resolve, reject) => { rejectPage = reject })
    const dispatch = pagingDispatch(() => page)
    const base = props({ dispatch: dispatch as never })
    const { result, rerender } = mount(base)

    act(() => { result.current.handleJumpToSearchHit('t1', 'm1') })
    await waitFor(() => expect(dispatch).toHaveBeenCalledTimes(1))
    rerender({ loadingOlder: true })
    act(() => { result.current.handleJumpToSearchHit('t0', 'm0') })
    await act(async () => {
      rejectPage(new Error('stale failure'))
      await page.catch(() => undefined)
    })

    expect(dispatch).toHaveBeenCalledTimes(1)
    expect(result.current.pinError).toBeNull()
    expect(result.current.pinStatus).toBe(LOADING)
  })

  it('ignores a failed page after the reader switches chats', async () => {
    let rejectPage!: (reason: Error) => void
    const page = new Promise<unknown>((_resolve, reject) => { rejectPage = reject })
    const dispatch = pagingDispatch(() => page)
    const base = props({ dispatch: dispatch as never })
    const { result, rerender } = mount(base)

    act(() => { result.current.handleJumpToSearchHit('t1', 'm1') })
    await waitFor(() => expect(dispatch).toHaveBeenCalledTimes(1))
    rerender({ activeSlot: 'slot-b' })
    await act(async () => {
      rejectPage(new Error('stale failure'))
      await page.catch(() => undefined)
    })

    expect(dispatch).toHaveBeenCalledTimes(1)
    expect(result.current.pinError).toBeNull()
    expect(result.current.pinStatus).toBeNull()
  })

  // The page-ownership check is shared: a pin or quote jump owns its page the same way.
  const otherOrigins = [
    ['pin', 'pages.chat.pins.message_unavailable', (r: ReturnType<typeof useTranscriptPins>, ts: string, mid: string) => r.handleJumpToPin(ts, mid)],
    ['quote', 'pages.chat.quoteCard.message_unavailable', (r: ReturnType<typeof useTranscriptPins>, ts: string, mid: string) => r.handleJumpToQuote({ ts, mid } as never)],
  ] as const

  it.each(otherOrigins)('keeps the %s copy visible when the page that jump owns fails', async (_origin, copy, jump) => {
    let rejectPage!: (reason: Error) => void
    const page = new Promise<unknown>((_resolve, reject) => { rejectPage = reject })
    const dispatch = pagingDispatch(() => page)
    const { result, rerender } = mount(props({ dispatch: dispatch as never }))

    act(() => { jump(result.current, 't1', 'm1') })
    await waitFor(() => expect(dispatch).toHaveBeenCalledTimes(1))
    rerender({ loadingOlder: true })
    await act(async () => {
      rejectPage(new Error('boom'))
      await page.catch(() => undefined)
    })
    await waitFor(() => expect(result.current.pinError).toBe(i18nT(copy)))
  })

  it.each(otherOrigins)('ignores a failed page that belongs to a replaced %s jump', async (_origin, _copy, jump) => {
    let rejectPage!: (reason: Error) => void
    const page = new Promise<unknown>((_resolve, reject) => { rejectPage = reject })
    const dispatch = pagingDispatch(() => page)
    const { result, rerender } = mount(props({ dispatch: dispatch as never }))

    act(() => { jump(result.current, 't1', 'm1') })
    await waitFor(() => expect(dispatch).toHaveBeenCalledTimes(1))
    rerender({ loadingOlder: true })
    act(() => { jump(result.current, 't0', 'm0') })
    await act(async () => {
      rejectPage(new Error('stale failure'))
      await page.catch(() => undefined)
    })
    expect(dispatch).toHaveBeenCalledTimes(1)
    expect(result.current.pinError).toBeNull()
  })

  it('drops the jump when the reader dismisses the wait, so it lands nothing later', () => {
    const base = props()
    const { result, rerender } = mount(base)
    act(() => { result.current.handleJumpToSearchHit('t1', 'm1') })
    expect(result.current.pinStatus).toBe(LOADING)
    act(() => { result.current.dismissPinStatus() })
    expect(result.current.pinStatus).toBeNull()
    rerender(landedWith(msg('assistant', 't1', 'm1')))
    expect(base.markJump).not.toHaveBeenCalled()
  })
})
