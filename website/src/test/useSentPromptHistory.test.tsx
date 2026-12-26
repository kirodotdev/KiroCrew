import { act, renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ChatMessage } from '../types'

const chatHistoryPrompts = vi.fn()
vi.mock('../api/client', () => ({
  api: { chatHistoryPrompts: (...args: unknown[]) => chatHistoryPrompts(...args) },
}))
const asFrontRead = vi.fn(<T,>(read: () => T): T => read())
vi.mock('../api/readGate', () => ({ asFrontRead: <T,>(read: () => T): T => asFrontRead(read) }))
const NO_ATTEMPTS: never[] = []
vi.mock('../store', () => ({ useAppSelector: () => NO_ATTEMPTS }))
vi.mock('../store/chatSlice', () => ({ selectSendAttempts: () => NO_ATTEMPTS }))

import { loadPromptHistory, promptHistoryReads, useSentPromptHistory } from '../components/useSentPromptHistory'

const agent: ChatMessage = { role: 'assistant', content: 'step', cls: 'msg msg-a' }
const four: ChatMessage = { role: 'user', content: 'four', cls: 'msg msg-u', meta: { mid: 'm4' } }
const tail = [{ text: 'one', id: 'm1' }, { text: 'two', id: 'm2' }, { text: 'four', id: 'm4' }]

describe('useSentPromptHistory', () => {
  let client: QueryClient
  const wrapper = ({ children }: { children: ReactNode }) => createElement(QueryClientProvider, { client }, children)

  beforeEach(() => {
    // The app's own client never marks a query stale on its own; so does this one.
    client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
    chatHistoryPrompts.mockReset()
    asFrontRead.mockClear()
  })

  afterEach(() => {
    client.clear()
    onlineManager.setOnline(true)
  })

  it('reads nothing when a chat opens', async () => {
    chatHistoryPrompts.mockResolvedValue({ prompts: tail })
    const { result } = renderHook(() => useSentPromptHistory([agent, four], 'a'), { wrapper })
    // Let any read the mount would start reach the mock.
    await act(async () => {})
    expect(chatHistoryPrompts).not.toHaveBeenCalled()
    expect(promptHistoryReads(result.current)).toBe(-1)
    expect(result.current).toEqual([{ text: 'four', id: 'm4' }])
  })

  it('puts the server prompts in front of the loaded rows once a composer reads them', async () => {
    chatHistoryPrompts.mockResolvedValue({ prompts: tail })
    const { result } = renderHook(() => useSentPromptHistory([agent, agent], 'a'), { wrapper })
    act(() => loadPromptHistory(client, 'a'))
    await waitFor(() => expect(promptHistoryReads(result.current)).toBeGreaterThanOrEqual(0))
    expect(result.current).toEqual(tail)
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(1)
    // A person's ↑ waits on this read: it goes to the front of the read line.
    expect(asFrontRead).toHaveBeenCalledTimes(1)
  })

  it('joins the read in flight instead of starting a second one', async () => {
    let resolve: (v: { prompts: typeof tail }) => void = () => {}
    chatHistoryPrompts.mockReturnValue(new Promise(r => { resolve = r }))
    const { result } = renderHook(() => useSentPromptHistory([agent], 'a'), { wrapper })
    act(() => loadPromptHistory(client, 'a'))
    act(() => loadPromptHistory(client, 'a'))
    await act(async () => resolve({ prompts: tail }))
    await waitFor(() => expect(promptHistoryReads(result.current)).toBeGreaterThanOrEqual(0))
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(1)
  })

  it('reads while the browser reports no network', async () => {
    chatHistoryPrompts.mockResolvedValue({ prompts: tail })
    onlineManager.setOnline(false)
    const { result } = renderHook(() => useSentPromptHistory([agent], 'a'), { wrapper })
    act(() => loadPromptHistory(client, 'a'))
    await waitFor(() => expect(promptHistoryReads(result.current)).toBeGreaterThanOrEqual(0))
    expect(result.current).toEqual(tail)
  })

  it('settles on the loaded rows alone when the server read fails', async () => {
    chatHistoryPrompts.mockRejectedValue(new Error('boom'))
    const { result } = renderHook(() => useSentPromptHistory([agent, four], 'a'), { wrapper })
    act(() => loadPromptHistory(client, 'a'))
    await waitFor(() => expect(promptHistoryReads(result.current)).toBeGreaterThanOrEqual(0))
    expect(chatHistoryPrompts).toHaveBeenCalledTimes(1)
    expect(result.current).toEqual([{ text: 'four', id: 'm4' }])
  })

  it('reads a chat again when the composer comes back to it', async () => {
    chatHistoryPrompts.mockResolvedValue({ prompts: tail })
    const { result, rerender } = renderHook(({ slot }) => useSentPromptHistory([agent], slot), { wrapper, initialProps: { slot: 'a' } })
    act(() => loadPromptHistory(client, 'a'))
    await waitFor(() => expect(result.current).toEqual(tail))
    rerender({ slot: 'b' })
    // The list read while the chat was open goes once no composer holds it.
    await waitFor(() => expect(client.getQueryCache().find({ queryKey: ['chat-history-prompts', 'a'] })).toBeUndefined())
    rerender({ slot: 'a' })
    expect(promptHistoryReads(result.current)).toBe(-1)
    expect(result.current).toEqual([])
    act(() => loadPromptHistory(client, 'a'))
    await waitFor(() => expect(result.current).toEqual(tail))
    expect(chatHistoryPrompts.mock.calls.map(c => c[0])).toEqual(['a', 'a'])
  })

  it('counts a chat-less list as settled and reads nothing for it', () => {
    const { result } = renderHook(() => useSentPromptHistory([four], null), { wrapper })
    expect(chatHistoryPrompts).not.toHaveBeenCalled()
    expect(promptHistoryReads(result.current)).toBeGreaterThanOrEqual(0)
    expect(result.current).toEqual([{ text: 'four', id: 'm4' }])
  })
})
