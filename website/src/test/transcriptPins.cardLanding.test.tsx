/**
 * Where the pinned card's older-history jump lands (pages/chat/page/transcriptPins.ts).
 *
 * The card's jump to a prompt older than the loaded rows pages history in, then
 * lands through the card's own loaded-row jump (`scrollToPinnedPrompt`), so the
 * prompt's top sits under the card as it does for a loaded prompt. Every other
 * entry point (pins, quotes, links, a split pane collapsing back) centers its row.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

vi.mock('../hooks/useChatPins', () => ({
  useChatPins: () => ({
    pins: [], loading: false, error: null, clearError: vi.fn(), isPinned: () => false,
    pinMessage: vi.fn(async () => undefined), unpinMessage: vi.fn(async () => undefined), unpinById: vi.fn(async () => undefined), refresh: vi.fn(),
  }),
}))
vi.mock('../hooks/usePanelTabs', async (orig) => ({ ...(await orig<typeof import('../hooks/usePanelTabs')>()), openPanelView: vi.fn() }))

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
const pagingDispatch = () => vi.fn((action: unknown) => (typeof action === 'function' ? { unwrap: async () => ({}) } : action))

function props(over: Partial<Props> = {}): Props {
  const messages = over.messages ?? [msg('user', 't1', 'm1'), msg('assistant', 't2', 'm2')]
  return {
    embedded: false, dispatch: pagingDispatch() as never, isMobile: false, activeSlot: 'slot-a', messages,
    messagesRef: { current: messages }, slotRunning: false, splitMode: false, crewWindow: null, slotHasMore: false, slotOldestIndex: 0,
    cursorIsForActiveSlot: true, loadingOlder: false, activeViewIsBoundedPage: false, isWelcomeState: false, activeSlotRemoteBound: false,
    scrollerRef: { current: null }, search: { isOpen: false } as never, navToDisplayIndex: vi.fn(), navToMessage: vi.fn(() => true), pinnedJumpChrome: () => 0,
    scrollToPinnedPrompt: vi.fn(), markStep: vi.fn(), markJump: vi.fn(), splitFeatureEnabled: false, regenerating: false, setEditLast: vi.fn(),
    editSeqRef: { current: 0 }, renderedDisplayItems: rows(messages), renderedTranscript: { messages, displayItems: rows(messages) },
    rowsTrailList: false, insertIntoComposer: vi.fn(),
    // The row on screen that draws a message: its position in the loaded list here.
    rowOfMessage: vi.fn((m: ChatMessage) => (over.messages ?? messages).indexOf(m)),
    ...over,
  } as Props
}

beforeEach(() => { vi.clearAllMocks() })

describe("the pinned card's jump to a prompt above the loaded rows", () => {
  it('pages the prompt in and lands it through the card jump, not the centered one, then marks it once', async () => {
    const loaded = [msg('assistant', 't2', 'm2'), msg('assistant', 't3', 'm3')]
    const dispatch = pagingDispatch()
    const base = props({ messages: loaded, dispatch: dispatch as never, slotHasMore: true, slotOldestIndex: 40 })
    const { result, rerender } = renderHook((over: Partial<Props>) => useTranscriptPins({ ...base, ...over }), {
      initialProps: {} as Partial<Props>, wrapper: withQueryClient(),
    })
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', { origin: 'earlier', landUnderCard: true }) })
    await waitFor(() => expect(dispatch.mock.calls.some(([a]) => typeof a === 'function')).toBe(true))
    expect(base.scrollToPinnedPrompt).not.toHaveBeenCalled()
    // The page lands with the prompt and its rows draw.
    const prompt = msg('user', 't1', 'm1')
    const landed = [prompt, ...loaded]
    const after = {
      messages: landed, messagesRef: { current: landed }, slotHasMore: false, slotOldestIndex: 0,
      renderedDisplayItems: rows(landed), renderedTranscript: { messages: landed, displayItems: rows(landed) },
      rowOfMessage: vi.fn((m: ChatMessage) => landed.indexOf(m)),
    }
    rerender(after)
    expect(base.scrollToPinnedPrompt).toHaveBeenCalledTimes(1)
    expect(base.scrollToPinnedPrompt).toHaveBeenCalledWith(0)
    expect(base.navToMessage).not.toHaveBeenCalled()
    expect(base.markJump).toHaveBeenCalledWith('t1', false, 'm1')
    expect(result.current.pinStatus).toBeNull()
    // The pending jump is spent: another change of the list does not jump again.
    const more = [...landed, msg('assistant', 't4', 'm4')]
    rerender({ ...after, messages: more, messagesRef: { current: more } })
    expect(base.scrollToPinnedPrompt).toHaveBeenCalledTimes(1)
  })

  it('lands a prompt whose row is already drawn under the card at once', () => {
    const p = props()
    const { result } = renderHook(() => useTranscriptPins(p), { wrapper: withQueryClient() })
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', { origin: 'earlier', landUnderCard: true }) })
    expect(p.scrollToPinnedPrompt).toHaveBeenCalledWith(0)
    expect(p.navToMessage).not.toHaveBeenCalled()
    expect(p.markJump).toHaveBeenCalledWith('t1', false, 'm1')
  })

  it('waits, landing nothing, while no row on screen draws the prompt', () => {
    const p = props({ rowsTrailList: true, rowOfMessage: vi.fn(() => -1) })
    const { result } = renderHook(() => useTranscriptPins(p), { wrapper: withQueryClient() })
    act(() => { result.current.handleJumpToPinnedMessage('t1', 'm1', { origin: 'earlier', landUnderCard: true }) })
    expect(p.scrollToPinnedPrompt).not.toHaveBeenCalled()
    expect(p.markJump).not.toHaveBeenCalled()
    // The wait shows the older-messages spinner, not a text line.
    expect(result.current.pinStatus).toBeNull()
    expect(result.current.pageWalkShown).toBe(true)
  })
})

describe('every other jump to a message keeps centering its row', () => {
  const centered = { behavior: 'smooth', align: 'center' }
  it('a pin, a quote, a link and a split pane collapsing back', () => {
    const p = props()
    const { result } = renderHook(() => useTranscriptPins(p), { wrapper: withQueryClient() })
    act(() => { result.current.handleJumpToPin('t2', 'm2') })
    act(() => { result.current.handleJumpToQuote({ role: 'user', content: 'x', ts: 't1', mid: 'm1' } as never) })
    act(() => { result.current.handleJumpToPinnedMessage('t2', 'm2', { origin: 'link' }) })
    act(() => { result.current.setPendingPinnedJump({ slotKey: 'slot-a', messageTs: 't1', mid: 'm1', origin: 'earlier' }) })
    expect(p.navToMessage).toHaveBeenNthCalledWith(1, p.messages[1], centered)
    expect(p.navToMessage).toHaveBeenNthCalledWith(2, p.messages[0], centered)
    expect(p.navToMessage).toHaveBeenNthCalledWith(3, p.messages[1], centered)
    expect(p.navToMessage).toHaveBeenNthCalledWith(4, p.messages[0], centered)
    expect(p.scrollToPinnedPrompt).not.toHaveBeenCalled()
  })
})
