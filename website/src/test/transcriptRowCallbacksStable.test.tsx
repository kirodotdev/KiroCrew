/**
 * The transcript renderers memo in transcriptRendering.tsx lists the page's
 * row callbacks as deps, and every settled TurnBlock and AssistantMessage
 * bails out of a re-render only while that memo's value keeps its identity.
 * Three of those callbacks used to close over `messages`, which changes on
 * every streamed frame (a chunk, a tool call, a tool result), so each frame
 * rebuilt the memo and re-rendered EVERY mounted row. On a long session that
 * pinned the main thread for seconds per turn and grew the heap by hundreds of
 * MB, until the dashboard went blank.
 *
 * These tests hold each callback's identity across a `messages` change and
 * check it still acts on the newest rows, read through the page's one
 * `messagesRef`. The ref here is a single object updated per render, the way
 * activeSlotState.ts keeps the page's.
 */
import { describe, it, expect, vi, beforeEach, onTestFinished } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import type { ReactNode } from 'react'

const calls = vi.hoisted(() => ({
  regenerateSlot: vi.fn(async () => undefined),
  rewindWithRollback: vi.fn(),
}))
vi.mock('../api/client', async (orig) => {
  const real = await orig<typeof import('../api/client')>()
  return { ...real, api: { ...real.api, regenerateSlot: calls.regenerateSlot } }
})
vi.mock('../lib/rewindCall', () => ({ rewindWithRollback: calls.rewindWithRollback }))
vi.mock('../hooks/useChatPins', () => ({
  useChatPins: () => ({
    pins: [], loading: false, error: null, clearError: vi.fn(), isPinned: () => false,
    pinMessage: vi.fn(), unpinMessage: vi.fn(), unpinById: vi.fn(), refresh: vi.fn(),
  }),
}))

import { store } from '../store'
import { switchSlot } from '../store/chatSlice'
import type { ChatMessage } from '../types'
import type { DisplayItem } from '../pages/chat/types'
import { useRegenerate } from '../pages/chat/page/turnActions'
import { useTranscriptPins } from '../pages/chat/page/transcriptPins'
import { useMessageActions } from '../pages/chat/page/messageActions'

const msg = (role: string, ts: string, mid?: string): ChatMessage =>
  ({ role, content: `${role} ${ts}`, ts, cls: '', ...(mid ? { meta: { mid } } : {}) }) as unknown as ChatMessage
const rows = (messages: ChatMessage[]): DisplayItem[] => messages.map((m, idx) => ({ kind: 'single', msg: m, idx }))

const first = [msg('user', 't1', 'm1'), msg('assistant', 't2', 'm2')]
/** The next streamed frame: a new array, as the store hands one over per frame. */
const next = [...first, msg('user', 't3', 'm3'), msg('assistant', 't4', 'm4')]

/** One ref per rendered hook, re-pointed on each render like the page's own. */
function latest(messagesRef: { current: ChatMessage[] }, messages: ChatMessage[]) {
  messagesRef.current = messages
  return messagesRef
}

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return (
    <Provider store={store}>
      <MemoryRouter>
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      </MemoryRouter>
    </Provider>
  )
}

beforeEach(() => { vi.clearAllMocks() })

describe('row callbacks keep their identity across streamed frames', () => {
  it('useRegenerate: handleRegenerate is stable and reads the newest rows', () => {
    const base = {
      activeSlot: 'slot-a', slotRunning: false, activeSlotRemoteBound: false,
      isStreaming: false, setRefusedPress: vi.fn(), showRefusedPress: vi.fn(),
    }
    // A frame whose newest turn is a user row with no reply yet: nothing to regenerate.
    const awaitingReply = [...first, msg('user', 't3', 'm3')]
    const ref = { current: first }
    const { result, rerender } = renderHook((p: { messages: ChatMessage[] }) => useRegenerate({ ...base, ...p, messagesRef: latest(ref, p.messages) }), {
      initialProps: { messages: first },
    })
    const before = result.current.handleRegenerate
    rerender({ messages: awaitingReply })
    expect(result.current.handleRegenerate).toBe(before)
    // The first frame held a reply; the newest does not, so the press is a no-op.
    act(() => { result.current.handleRegenerate() })
    expect(calls.regenerateSlot).not.toHaveBeenCalled()
    rerender({ messages: next })
    expect(result.current.handleRegenerate).toBe(before)
    act(() => { result.current.handleRegenerate() })
    expect(calls.regenerateSlot).toHaveBeenCalledWith('slot-a')
  })

  it('useRegenerate: sends the clicked row and its version, not the newest row', () => {
    const ref = { current: next }
    const { result } = renderHook(() => useRegenerate({
      activeSlot: 'slot-a', messages: next, messagesRef: ref, slotRunning: false, activeSlotRemoteBound: false,
      isStreaming: false, setRefusedPress: vi.fn(), showRefusedPress: vi.fn(),
    }))
    act(() => { result.current.handleRegenerate(first[1], 1) })
    expect(calls.regenerateSlot).toHaveBeenCalledWith('slot-a', { mid: 'm2', variant_idx: 1 })
  })

  it('useRegenerate: steps past a trailing taken-back steer to regenerate its reply', () => {
    const dispatch = vi.fn()
    const messages = [
      msg('user', 't1', 'm1'),
      msg('assistant', 't2', 'm2'),
      { ...msg('user', 't3', 'm3'), content: '', meta: { mid: 'm3', steer: true, steerState: 'retracted' } },
    ]
    const ref = { current: messages }
    const { result } = renderHook(() => useRegenerate({
      dispatch: dispatch as never,
      activeSlot: 'slot-a',
      messages,
      messagesRef: ref,
      slotRunning: false,
      activeSlotRemoteBound: false,
      isStreaming: false,
      setRefusedPress: vi.fn(),
      showRefusedPress: vi.fn(),
    }))

    act(() => { result.current.handleRegenerate() })

    // Nothing is removed on press: the rows after the request wait to be replaced.
    expect(dispatch).not.toHaveBeenCalledWith(expect.objectContaining({ type: 'chat/truncateAfterIndex' }))
    expect([...result.current.replacingMids]).toEqual(['m2', 'm3'])
    expect(calls.regenerateSlot).toHaveBeenCalledWith('slot-a')
  })

  it('useRegenerate: marks the reply after a taken-back steer for replacement', () => {
    const dispatch = vi.fn()
    const messages = [
      msg('user', 't1', 'm1'),
      msg('assistant', 't2', 'm2'),
      { ...msg('user', 't3', 'm3'), content: '', meta: { mid: 'm3', steer: true, steerState: 'retracted' } },
      msg('assistant', 't4', 'm4'),
    ]
    const ref = { current: messages }
    const { result } = renderHook(() => useRegenerate({
      dispatch: dispatch as never,
      activeSlot: 'slot-a',
      messages,
      messagesRef: ref,
      slotRunning: false,
      activeSlotRemoteBound: false,
      isStreaming: false,
      setRefusedPress: vi.fn(),
      showRefusedPress: vi.fn(),
    }))

    act(() => { result.current.handleRegenerate() })

    expect(dispatch).not.toHaveBeenCalledWith(expect.objectContaining({ type: 'chat/truncateAfterIndex' }))
    expect([...result.current.replacingMids]).toEqual(['m2', 'm3', 'm4'])
    expect(calls.regenerateSlot).toHaveBeenCalledWith('slot-a')
  })

  it('useRegenerate: offers Regenerate only on a reply in the turn a press re-runs', () => {
    const base = {
      activeSlot: 'slot-a', slotRunning: false, activeSlotRemoteBound: false,
      isStreaming: false, setRefusedPress: vi.fn(), showRefusedPress: vi.fn(),
    }
    const hidden = (ts: string): ChatMessage => ({ ...msg('assistant', ts), content: '\u200b' })
    const workflow: ChatMessage = { ...msg('inject', 't3'), meta: { injectKind: 'workflow' } }
    const ref = { current: first }
    const { result, rerender } = renderHook((p: { messages: ChatMessage[] }) => useRegenerate({ ...base, ...p, messagesRef: latest(ref, p.messages) }), {
      initialProps: { messages: [...first, msg('user', 't3'), hidden('t4')] },
    })
    // The newest turn's only reply is hidden: the press re-runs that turn, so the
    // reply drawn above it must not carry the button.
    expect(result.current.lastTextIdx).toBe(1)
    expect(result.current.regenerateIdx).toBe(-1)
    rerender({ messages: [...first, workflow, hidden('t4')] })
    expect(result.current.lastTextIdx).toBe(1)
    expect(result.current.regenerateIdx).toBe(-1)
    // A quiet monitor cycle's nudge opens no turn the press stops at.
    rerender({ messages: [...first, msg('nudge', 't3'), hidden('t4')] })
    expect(result.current.lastTextIdx).toBe(1)
    expect(result.current.regenerateIdx).toBe(1)
  })

  it('useTranscriptPins: handleJumpToQuote is stable and finds a row only the newest frame holds', () => {
    const navToMessage = vi.fn(() => true)
    const ref = { current: first }
    // Every non-row prop keeps one identity across renders, as ChatPage's do:
    // only `messages` moves between the two renders.
    const stable = {
      embedded: false, dispatch: vi.fn() as never, isMobile: false, activeSlot: 'slot-a',
      slotRunning: false, splitMode: false, crewWindow: null, slotHasMore: false, slotOldestIndex: 0,
      cursorIsForActiveSlot: true, loadingOlder: false, activeViewIsBoundedPage: false, isWelcomeState: false, activeSlotRemoteBound: false,
      scrollerRef: { current: null }, search: { isOpen: false } as never, navToDisplayIndex: vi.fn(), navToMessage, pinnedJumpChrome: () => 0,
      scrollToPinnedPrompt: vi.fn(), markStep: vi.fn(), markJump: vi.fn(), splitFeatureEnabled: false, regenerating: false, setEditLast: vi.fn(),
      editSeqRef: { current: 0 },
    }
    const build = (messages: ChatMessage[]) => ({
      ...stable, messages, messagesRef: latest(ref, messages),
      renderedDisplayItems: rows(messages), renderedTranscript: { messages, displayItems: rows(messages) },
    })
    const { result, rerender } = renderHook((p: { messages: ChatMessage[] }) => useTranscriptPins(build(p.messages) as never), {
      initialProps: { messages: first }, wrapper,
    })
    const before = result.current.handleJumpToQuote
    rerender({ messages: next })
    expect(result.current.handleJumpToQuote).toBe(before)
    act(() => { result.current.handleJumpToQuote({ ts: 't4', mid: 'm4' } as never) })
    expect(navToMessage).toHaveBeenCalledWith(next[3], expect.anything())
  })

  it('useMessageActions: handleEditResend is stable and snapshots the newest rows', () => {
    const base = {
      dispatch: vi.fn() as never, navigate: vi.fn() as never, filteredSlotsRef: { current: [] }, connected: true, activeSlot: 'slot-a',
      slotRunning: false, activityOpen: false, activeSlotRef: { current: 'slot-a' }, activeSlotRemoteBound: false,
      showActionError: vi.fn(), showRefusedPress: vi.fn(), handleFileOpen: vi.fn() as never, handleFolderOpen: vi.fn(), search: { isOpen: false } as never,
      tabsCtl: {} as never, sessionTitles: new Map(), selectSessionTab: vi.fn(), linkPreviewsOn: false, planTaskId: '',
      setSidebarPinned: vi.fn(), sidebarAutoHidden: { current: null }, sidebarWidth: 280, setRegenerating: vi.fn(),
    }
    const ref = { current: first }
    const { result, rerender } = renderHook((p: { messages: ChatMessage[] }) => useMessageActions({ ...base, ...p, messagesRef: latest(ref, p.messages) }), {
      initialProps: { messages: first }, wrapper,
    })
    const before = result.current.handleEditResend
    rerender({ messages: next })
    expect(result.current.handleEditResend).toBe(before)
    act(() => { result.current.handleEditResend(2, 't3', 'edited') })
    expect(calls.rewindWithRollback).toHaveBeenCalledTimes(1)
    // The edited row's own id goes along; a row the ts does not match gives none.
    expect(calls.rewindWithRollback.mock.calls[0][4]).toBe('m3')
    act(() => { result.current.handleEditResend(2, 'another-ts', 'edited') })
    expect(calls.rewindWithRollback.mock.calls[1][4]).toBeUndefined()
    // The rollback restores the snapshot taken at press time: the newest frame's rows.
    const rollback = calls.rewindWithRollback.mock.calls[0][3] as (e: unknown) => void
    const dispatch = base.dispatch as unknown as ReturnType<typeof vi.fn>
    dispatch.mockClear()
    // The rollback restores rows only while the store still shows the edited chat.
    const shownBefore = store.getState().chat.activeSlot
    store.dispatch(switchSlot.pending('req-edit', 'slot-a'))
    onTestFinished(() => { store.dispatch(switchSlot.pending('req-leave', shownBefore as string)) })
    const refusal = new Error('slot is running')
    act(() => { rollback(refusal) })
    expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({ type: 'chat/replaceMessages', payload: next }))
    expect(base.showRefusedPress).toHaveBeenCalledWith('edit_resend', refusal)
  })

  it("useMessageActions: Edit & Resend sends nothing for a decision card's answer", () => {
    const base = {
      dispatch: vi.fn() as never, navigate: vi.fn() as never, filteredSlotsRef: { current: [] }, connected: true, activeSlot: 'slot-a',
      slotRunning: false, activityOpen: false, activeSlotRef: { current: 'slot-a' }, activeSlotRemoteBound: false,
      showActionError: vi.fn(), showRefusedPress: vi.fn(), handleFileOpen: vi.fn() as never, handleFolderOpen: vi.fn(), search: { isOpen: false } as never,
      tabsCtl: {} as never, sessionTitles: new Map(), selectSessionTab: vi.fn(), linkPreviewsOn: false, planTaskId: '',
      setSidebarPinned: vi.fn(), sidebarAutoHidden: { current: null }, sidebarWidth: 280, setRegenerating: vi.fn(),
    }
    const answered = [{ ...first[0], meta: { mid: 'm1', decisionCardId: 'card-1' } } as ChatMessage, first[1]]
    const { result } = renderHook(() => useMessageActions({ ...base, messages: answered, messagesRef: { current: answered } }), { wrapper })
    let sent: boolean | void = true
    act(() => { sent = result.current.handleEditResend(0, 't1', 'edited') })
    expect(sent).toBe(false)
    expect(calls.rewindWithRollback).not.toHaveBeenCalled()
    expect(base.dispatch).not.toHaveBeenCalled()
  })

  it('useMessageActions: edit-and-resend speaks the resent text', () => {
    const announceSent = vi.fn()
    const base = {
      dispatch: vi.fn() as never, navigate: vi.fn() as never, filteredSlotsRef: { current: [] }, connected: true, activeSlot: 'slot-a',
      slotRunning: false, activityOpen: false, activeSlotRef: { current: 'slot-a' }, activeSlotRemoteBound: false,
      showActionError: vi.fn(), handleFileOpen: vi.fn() as never, handleFolderOpen: vi.fn(), search: { isOpen: false } as never,
      tabsCtl: {} as never, sessionTitles: new Map(), selectSessionTab: vi.fn(), linkPreviewsOn: false, planTaskId: '',
      setSidebarPinned: vi.fn(), sidebarAutoHidden: { current: null }, sidebarWidth: 280, setRegenerating: vi.fn(), announceSent,
    }
    const { result } = renderHook(() => useMessageActions({ ...base, messages: first, messagesRef: { current: first } }), { wrapper })
    act(() => { result.current.handleEditResend(2, 't3', 'edited') })
    expect(announceSent).toHaveBeenCalledWith('edited')
  })

  it('useMessageActions: a refused edit-and-resend answers false so the open editor keeps its draft', () => {
    // An editor opened before a turn started stays open with Send enabled. When
    // the turn is running at the press, nothing is sent; UserMessage keeps the
    // editor only on `=== false`, so any other answer closes it and drops the text.
    const base = {
      dispatch: vi.fn() as never, navigate: vi.fn() as never, filteredSlotsRef: { current: [] }, connected: true, activeSlot: 'slot-a',
      activityOpen: false, activeSlotRef: { current: 'slot-a' }, activeSlotRemoteBound: false,
      showActionError: vi.fn(), showRefusedPress: vi.fn(), handleFileOpen: vi.fn() as never, handleFolderOpen: vi.fn(), search: { isOpen: false } as never,
      tabsCtl: {} as never, sessionTitles: new Map(), selectSessionTab: vi.fn(), linkPreviewsOn: false, planTaskId: '',
      setSidebarPinned: vi.fn(), sidebarAutoHidden: { current: null }, sidebarWidth: 280, setRegenerating: vi.fn(),
    }
    const { result } = renderHook(() => useMessageActions({ ...base, slotRunning: true, messages: first, messagesRef: { current: first } }), { wrapper })
    calls.rewindWithRollback.mockClear()
    let answer: unknown
    act(() => { answer = result.current.handleEditResend(2, 't3', 'edited') })
    expect(answer).toBe(false)
    expect(calls.rewindWithRollback).not.toHaveBeenCalled()
  })
})
