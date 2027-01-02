import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, useState, type KeyboardEvent, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ChatMessage } from '../types'
import type { PromptHistoryItem } from '../components/composerPromptHistory'
import type { PasteBlock } from '../utils/pasteTokens'

const chatHistoryPrompts = vi.fn()
vi.mock('../api/client', () => ({
  api: { chatHistoryPrompts: (...args: unknown[]) => chatHistoryPrompts(...args) },
}))
const NO_ATTEMPTS: never[] = []
vi.mock('../store', () => ({ useAppSelector: () => NO_ATTEMPTS }))
vi.mock('../store/chatSlice', () => ({ selectSendAttempts: () => NO_ATTEMPTS }))

import { promptHistoryQueryKey, promptHistoryReads, useSentPromptHistory } from '../components/useSentPromptHistory'
import { HELD_RECALL_STALL_MS, useHeldPromptRecall } from '../components/chat-input/heldPromptRecall'
import { usePromptHistory } from '../components/chat-input/draftHistory'

const agent: ChatMessage = { role: 'assistant', content: 'step', cls: 'msg msg-a' }
function user(content: string, mid: string, pastes?: PasteBlock[]): ChatMessage {
  return { role: 'user', content, cls: 'msg msg-u', meta: { mid, ...(pastes ? { pastes } : {}) } }
}

const legacyPasteToken = '[ Paste #1 · 4 lines ]'
const newerPaste: PasteBlock = { id: '', seq: 1, lines: 4, content: 'newer\npaste\nblock\ncontent' }
const olderPaste: PasteBlock = { id: '', seq: 1, lines: 4, content: 'older\npaste\nblock\ncontent' }

/** The chat page's wiring: the list from its owner, the composer's text, its held ↑ and recall. */
function useComposer(messages: readonly ChatMessage[], slot: string) {
  const [value, setValue] = useState('')
  const [blocks, setBlocks] = useState<PasteBlock[]>([])
  const sentMessages = useSentPromptHistory(messages, slot)
  const held = useHeldPromptRecall(slot, sentMessages, value)
  return { sentMessages, held, history: usePromptHistory(held), setValue, blocks, setBlocks }
}

describe('the first ↑ that recalls in a chat', () => {
  let client: QueryClient
  let ta: HTMLTextAreaElement
  let resolveRead: (prompts: PromptHistoryItem[]) => void
  let rejectRead: () => void
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client }, children)

  beforeEach(() => {
    client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
    ta = document.createElement('textarea')
    document.body.appendChild(ta)
    ta.focus()
    chatHistoryPrompts.mockReset()
    chatHistoryPrompts.mockImplementation(() => new Promise((resolve, reject) => {
      resolveRead = prompts => resolve({ prompts })
      rejectRead = () => reject(new Error('history_unreadable'))
    }))
  })

  afterEach(() => {
    vi.useRealTimers()
    client.clear()
    ta.remove()
  })

  /** The composer's text, set the way the composer sets it: the field and its owner's state. */
  function type(composer: { current: ReturnType<typeof useComposer> }, text: string) {
    ta.value = text
    act(() => composer.current.setValue(text))
  }

  function press(composer: { current: ReturnType<typeof useComposer> }, key: 'ArrowUp' | 'ArrowDown') {
    const preventDefault = vi.fn()
    const e = { key, currentTarget: ta, preventDefault } as unknown as KeyboardEvent<HTMLTextAreaElement>
    act(() => composer.current.history.recall(e, {
      sentMessages: composer.current.sentMessages, current: ta.value, blocks: composer.current.blocks,
      onChange: v => { ta.value = v }, onBlocksChange: composer.current.setBlocks, inputRef: { current: ta },
    }))
    return preventDefault
  }

  it('waits for the server prompts, then recalls the newest, when the loaded rows hold none', async () => {
    const { result } = renderHook(() => useComposer([agent, agent], 'a'), { wrapper })
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(ta.value).toBe('')
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(1)
    await act(async () => resolveRead([{ text: 'one', id: 'm1' }, { text: 'two', id: 'm2' }]))
    await waitFor(() => expect(ta.value).toBe('two'))
  })

  it('lands at once on the loaded rows, and waits only for an ↑ past the oldest of them', async () => {
    const { result } = renderHook(() => useComposer([user('x1', 'r1'), agent, user('x2', 'r2')], 'a'), { wrapper })
    press(result, 'ArrowUp')
    expect(ta.value).toBe('x2')
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(1)
    press(result, 'ArrowUp')
    expect(ta.value).toBe('x1')
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(ta.value).toBe('x1')
    await act(async () => resolveRead([{ text: 'old', id: 'o1' }, { text: 'x1', id: 'r1' }, { text: 'x2', id: 'r2' }]))
    await waitFor(() => expect(ta.value).toBe('old'))
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(1)
  })

  it('ends the hold on the loaded rows once the read has stalled, and a late reply moves nothing', async () => {
    const { result } = renderHook(() => useComposer([user('x1', 'r1'), agent, user('x2', 'r2')], 'a'), { wrapper })
    press(result, 'ArrowUp')
    press(result, 'ArrowUp')
    expect(ta.value).toBe('x1')
    vi.useFakeTimers()
    press(result, 'ArrowUp')
    press(result, 'ArrowDown')
    act(() => { vi.advanceTimersByTime(HELD_RECALL_STALL_MS - 1) })
    expect(ta.value).toBe('x1')
    act(() => { vi.advanceTimersByTime(1) })
    // The held ↑ finds nothing older on the loaded rows; the held ↓ steps back to x2.
    expect(ta.value).toBe('x2')
    press(result, 'ArrowUp')
    expect(ta.value).toBe('x1')
    // Past the oldest loaded prompt, ↑ is no longer held while the read is still out.
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(ta.value).toBe('x1')
    await act(async () => {
      resolveRead([{ text: 'old', id: 'o1' }, { text: 'x1', id: 'r1' }, { text: 'x2', id: 'r2' }])
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0)
    expect(ta.value).toBe('x1')
  })

  it('lands every ↑/↓ pressed while the read runs where each would have landed', async () => {
    const { result } = renderHook(() => useComposer([agent], 'a'), { wrapper })
    press(result, 'ArrowUp')
    press(result, 'ArrowUp')
    press(result, 'ArrowUp')
    press(result, 'ArrowDown')
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(1)
    await act(async () => resolveRead([{ text: 'one', id: 'm1' }, { text: 'two', id: 'm2' }, { text: 'three', id: 'm3' }]))
    await waitFor(() => expect(ta.value).toBe('two'))
  })

  it('replays held keys to the older paste blocks when legacy token text repeats', async () => {
    const { result } = renderHook(() => useComposer([user(legacyPasteToken, 'new', [newerPaste])], 'a'), { wrapper })
    press(result, 'ArrowUp')
    await waitFor(() => expect(result.current.blocks).toEqual([newerPaste]))
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()

    await act(async () => resolveRead([
      { text: legacyPasteToken, id: 'old', pastes: [olderPaste] },
      { text: 'between', id: 'middle' },
      { text: legacyPasteToken, id: 'new', pastes: [newerPaste] },
    ]))
    await waitFor(() => expect(result.current.blocks).toEqual([olderPaste]))
    expect(ta.value).toBe(legacyPasteToken)
    press(result, 'ArrowDown')
    expect(ta.value).toBe('between')
  })

  it('keeps the oldest multi-line prompt when a held ↓ would only move its caret', async () => {
    const { result } = renderHook(() => useComposer([user('line 1\nline 2', 'r1'), agent, user('x2', 'r2')], 'a'), { wrapper })
    press(result, 'ArrowUp')
    press(result, 'ArrowUp')
    expect(ta.value).toBe('line 1\nline 2')
    // The recall puts the caret at the end on the next frame; the person then moves it to line 1.
    await act(async () => { await new Promise(resolve => requestAnimationFrame(resolve)) })
    ta.setSelectionRange(0, 0)
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(press(result, 'ArrowDown')).toHaveBeenCalled()
    await act(async () => resolveRead([{ text: 'line 1\nline 2', id: 'r1' }, { text: 'x2', id: 'r2' }]))
    await waitFor(() => expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0))
    expect(ta.value).toBe('line 1\nline 2')
  })

  it('drops the held ↑ once a send empties the composer', async () => {
    const { result } = renderHook(() => useComposer([agent], 'a'), { wrapper })
    press(result, 'ArrowUp')
    type(result, 'a reply')
    type(result, '')
    await act(async () => resolveRead([{ text: 'one', id: 'm1' }]))
    // The commit that brings the server prompts is the one whose effect would replay.
    await waitFor(() => expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0))
    expect(ta.value).toBe('')
  })

  it('drops the held ↑ on a send that leaves the composer text as it was', async () => {
    const { result } = renderHook(() => useComposer([agent], 'a'), { wrapper })
    press(result, 'ArrowUp')
    act(() => result.current.held.drop())
    await act(async () => resolveRead([{ text: 'one', id: 'm1' }]))
    await waitFor(() => expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0))
    expect(ta.value).toBe('')
  })

  it('lands no held ↑ in a composer that lost focus', async () => {
    const { result } = renderHook(() => useComposer([agent], 'a'), { wrapper })
    press(result, 'ArrowUp')
    ta.blur()
    await act(async () => resolveRead([{ text: 'one', id: 'm1' }]))
    await waitFor(() => expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0))
    expect(ta.value).toBe('')
  })

  it('reads again on the next ↑ after a failed read, and that ↑ lands the server prompt', async () => {
    const { result } = renderHook(() => useComposer([agent, agent], 'a'), { wrapper })
    press(result, 'ArrowUp')
    await act(async () => rejectRead())
    await waitFor(() => expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0))
    expect(ta.value).toBe('')
    // The connection is back: the next ↑ reads again and waits on that read.
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(2)
    expect(ta.value).toBe('')
    await act(async () => resolveRead([{ text: 'one', id: 'm1' }, { text: 'two', id: 'm2' }]))
    await waitFor(() => expect(ta.value).toBe('two'))
  })

  it('starts one read per ↑ after each failed read, and lands the held ↑ on the loaded rows each time', async () => {
    const { result } = renderHook(() => useComposer([user('x1', 'r1'), agent], 'a'), { wrapper })
    press(result, 'ArrowUp')
    expect(ta.value).toBe('x1')
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    await act(async () => rejectRead())
    await waitFor(() => expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0))
    expect(ta.value).toBe('x1')
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(1)
    // The second read: its ↑ is held, and an ↑ pressed meanwhile joins it.
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(2)
    await act(async () => rejectRead())
    await waitFor(() => expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0))
    expect(ta.value).toBe('x1')
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(2)
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(3)
    await act(async () => resolveRead([{ text: 'old', id: 'o1' }, { text: 'x1', id: 'r1' }]))
    await waitFor(() => expect(ta.value).toBe('old'))
  })

  it('holds the next ↑ again after a read that stalled and then failed', async () => {
    const { result } = renderHook(() => useComposer([user('x1', 'r1'), agent], 'a'), { wrapper })
    press(result, 'ArrowUp')
    expect(ta.value).toBe('x1')
    vi.useFakeTimers()
    press(result, 'ArrowUp')
    act(() => { vi.advanceTimersByTime(HELD_RECALL_STALL_MS) })
    expect(ta.value).toBe('x1')
    await act(async () => {
      rejectRead()
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0)
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(2)
    await act(async () => {
      resolveRead([{ text: 'old', id: 'o1' }, { text: 'x1', id: 'r1' }])
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(ta.value).toBe('old')
  })

  it('reads a chat again after a retried read and a switch to another chat and back, and lands that read at once', async () => {
    const rows = [agent]
    const { result, rerender } = renderHook(({ slot }) => useComposer(rows, slot), { wrapper, initialProps: { slot: 'a' } })
    press(result, 'ArrowUp')
    await act(async () => rejectRead())
    await waitFor(() => expect(promptHistoryReads(result.current.sentMessages)).toBeGreaterThanOrEqual(0))
    press(result, 'ArrowUp')
    await act(async () => resolveRead([{ text: 'one', id: 'm1' }, { text: 'two', id: 'm2' }]))
    await waitFor(() => expect(ta.value).toBe('two'))
    // While chat b is open no composer holds chat a, so its reply is dropped.
    rerender({ slot: 'b' })
    await waitFor(() => expect(client.getQueryState(promptHistoryQueryKey('a'))).toBeUndefined())
    rerender({ slot: 'a' })
    type(result, '')
    vi.useFakeTimers()
    expect(press(result, 'ArrowUp')).toHaveBeenCalled()
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(3)
    await act(async () => {
      resolveRead([{ text: 'one', id: 'm1' }, { text: 'three', id: 'm3' }])
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(ta.value).toBe('three')
    press(result, 'ArrowUp')
    expect(ta.value).toBe('one')
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(3)
  })

  it('holds nothing and reads nothing in a composer that keeps no list, after a failed read too', async () => {
    await client.fetchQuery({ queryKey: promptHistoryQueryKey('a'), queryFn: () => Promise.reject(new Error('history_unreadable')) }).catch(() => undefined)
    const { result } = renderHook(() => useHeldPromptRecall('a', undefined, ''), { wrapper })
    expect(result.current.hold('', () => undefined, true)).toBe(false)
    expect(chatHistoryPrompts).not.toHaveBeenCalled()
  })
})
