import { afterEach, describe, it, expect, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClientProvider, focusManager, onlineManager } from '@tanstack/react-query'
import type { ReactNode } from 'react'

import { api } from '../../api/client'
import { newQueryClient } from '../../api/queryClient'
import { useKnowledgeFetch, type KnowledgeResult } from './useKnowledgeFetch'

vi.mock('../../api/client', () => ({ api: { knowledgeSearch: vi.fn() } }))

const knowledgeSearch = vi.mocked(api.knowledgeSearch)

afterEach(() => {
  knowledgeSearch.mockReset()
  focusManager.setFocused(undefined)
  onlineManager.setOnline(true)
})

function card(id: string): KnowledgeResult {
  return { id, title: `T ${id}`, source: null, match_type: 'keyword', tokens: 5, summary: id, content: id }
}

function reply(results: KnowledgeResult[]) {
  return { query: 'deploy', results, total_tokens: 5, max_tokens: 4096 }
}

function renderPicker() {
  // The dashboard client never marks a query stale (staleTime: Infinity), so the
  // picker's own key must opt out or the second @kb reads the first answer.
  const client = newQueryClient()
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  )
  return renderHook(() => useKnowledgeFetch('slot'), { wrapper })
}

describe('useKnowledgeFetch freshness', () => {
  it('asks the gateway again when the same query is sent a second time', async () => {
    knowledgeSearch.mockResolvedValueOnce(reply([]))
    knowledgeSearch.mockResolvedValueOnce(reply([card('new-doc')]))

    const { result } = renderPicker()

    act(() => result.current.searchKnowledge('deploy'))
    await waitFor(() => expect(knowledgeSearch).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.results).toEqual([])

    // The person closes the picker, adds a document, and sends the same query.
    act(() => result.current.clearResults())
    act(() => result.current.searchKnowledge('deploy'))

    await waitFor(() => expect(knowledgeSearch).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(result.current.results.map(r => r.id)).toEqual(['new-doc']))
  })

  it('keeps an open picker still when the tab regains focus or the network returns', async () => {
    knowledgeSearch.mockResolvedValue(reply([card('doc')]))

    const { result } = renderPicker()

    act(() => result.current.searchKnowledge('deploy'))
    await waitFor(() => expect(result.current.results.map(r => r.id)).toEqual(['doc']))
    await waitFor(() => expect(result.current.loading).toBe(false))

    // The client's focus and online listeners run after a resumed-mutations
    // promise, so the async act flushes them before the checks below.
    await act(async () => {
      focusManager.setFocused(false)
      focusManager.setFocused(true)
      onlineManager.setOnline(false)
      onlineManager.setOnline(true)
    })

    expect(result.current.loading).toBe(false)
    expect(knowledgeSearch).toHaveBeenCalledTimes(1)
  })
})
