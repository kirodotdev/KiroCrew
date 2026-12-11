import { renderHook, waitFor } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ChatMessage } from '../types'

const chatHistoryPrompts = vi.fn()
vi.mock('../api/client', () => ({
  api: { chatHistoryPrompts: (...args: unknown[]) => chatHistoryPrompts(...args) },
}))
const NO_ATTEMPTS: never[] = []
vi.mock('../store', () => ({ useAppSelector: () => NO_ATTEMPTS }))
vi.mock('../store/chatSlice', () => ({ selectSendAttempts: () => NO_ATTEMPTS }))

import { useSentPromptHistory } from '../components/useSentPromptHistory'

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
  })

  afterEach(() => client.clear())

  it('puts the server prompts in front of the loaded rows when no user row is loaded', async () => {
    chatHistoryPrompts.mockResolvedValue({ prompts: tail })
    const { result } = renderHook(() => useSentPromptHistory([agent, agent], 'a'), { wrapper })
    await waitFor(() => expect(result.current).toEqual(tail))
  })

  it('keeps the loaded rows alone when the server read fails', async () => {
    chatHistoryPrompts.mockRejectedValue(new Error('boom'))
    const { result } = renderHook(() => useSentPromptHistory([agent, four], 'a'), { wrapper })
    await waitFor(() => expect(chatHistoryPrompts).toHaveBeenCalledTimes(1))
    expect(result.current).toEqual([{ text: 'four', id: 'm4' }])
  })

  it('reads a chat again when the composer comes back to it', async () => {
    chatHistoryPrompts.mockResolvedValue({ prompts: tail })
    const { rerender } = renderHook(({ slot }) => useSentPromptHistory([agent], slot), { wrapper, initialProps: { slot: 'a' } })
    await waitFor(() => expect(chatHistoryPrompts).toHaveBeenCalledTimes(1))
    rerender({ slot: 'b' })
    await waitFor(() => expect(chatHistoryPrompts).toHaveBeenCalledTimes(2))
    rerender({ slot: 'a' })
    await waitFor(() => expect(chatHistoryPrompts).toHaveBeenCalledTimes(3))
    expect(chatHistoryPrompts.mock.calls.map(c => c[0])).toEqual(['a', 'b', 'a'])
  })

  it('reads nothing with no chat', () => {
    const { result } = renderHook(() => useSentPromptHistory([four], null), { wrapper })
    expect(chatHistoryPrompts).not.toHaveBeenCalled()
    expect(result.current).toEqual([{ text: 'four', id: 'm4' }])
  })
})
