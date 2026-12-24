import { useState, useCallback, useRef, useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'

export interface KnowledgeResult {
  id: string
  title: string
  source: string | null
  match_type: string
  tokens: number
  summary: string
  content: string
  /** For a hit an agent wrote: its whole prompt entry, heading included, inside an
   *  untrusted-data fence. Sent instead of a heading plus `content`; the chip keeps
   *  showing `content`. */
  prompt?: string | null
}

export interface KnowledgeBlock {
  items: KnowledgeResult[]
  totalTokens: number
}

interface SearchResponse {
  query: string
  results: KnowledgeResult[]
  total_tokens: number
  max_tokens: number
}

const PREFIXES = ['@knowledge ', '@kb ', '/kb '] as const

/** Split a message that starts with a knowledge fetch prefix into the query (the
 *  rest of that first line) and the lines after it, which are the person's own
 *  draft: a palette knowledge row puts its prefix in front of it. Null without a prefix. */
export function splitKnowledgeQuery(text: string): { query: string; rest: string } | null {
  const lower = text.toLowerCase()
  const p = PREFIXES.find(prefix => lower.startsWith(prefix))
  if (p === undefined) return null
  const end = text.indexOf('\n')
  if (end < 0) return { query: text.slice(p.length).trim(), rest: '' }
  return { query: text.slice(p.length, end).trim(), rest: text.slice(end + 1).replace(/^\r?\n/, '') }
}

/** Detect if message starts with a knowledge fetch prefix. Returns stripped query or null. */
export function extractKnowledgeQuery(text: string): string | null {
  return splitKnowledgeQuery(text)?.query ?? null
}

const KNOWLEDGE_OPEN = '[KNOWLEDGE CONTEXT — injected by user from knowledge library]'
const KNOWLEDGE_CLOSE = '[END KNOWLEDGE CONTEXT]'

/** Format knowledge block for LLM context (expanded at send time). */
export function expandKnowledgeBlock(block: KnowledgeBlock): string {
  return [
    KNOWLEDGE_OPEN + '\n',
    ...block.items.map(item =>
      item.prompt
        ? `${item.prompt}\n`
        : `## ${item.title}${item.source ? ` (${item.source})` : ''}\n${item.content}\n`
    ),
    KNOWLEDGE_CLOSE + '\n',
  ].join('\n')
}

/**
 * Hook for knowledge fetch (Option B: frontend-driven prefix intercept).
 *
 * Uses React Query useMutation for the imperative search operation.
 */
export function useKnowledgeFetch(slotKey?: string | null) {
  const [pendingKnowledge, setPendingKnowledge] = useState<KnowledgeBlock | null>(null)
  const [query, setQuery] = useState('')
  const slotMapRef = useRef<Map<string, KnowledgeBlock>>(new Map())

  // Save/restore pendingKnowledge per slot
  const prevSlotRef = useRef<string | null>(null)
  useEffect(() => {
    const prev = prevSlotRef.current
    const cur = slotKey ?? null
    if (prev === cur) return
    // Save outgoing slot's pending
    if (prev && pendingKnowledge) slotMapRef.current.set(prev, pendingKnowledge)
    else if (prev) slotMapRef.current.delete(prev)
    // Restore incoming slot's pending
    prevSlotRef.current = cur
    setPendingKnowledge(cur ? slotMapRef.current.get(cur) ?? null : null)
  }, [slotKey]) // eslint-disable-line react-hooks/exhaustive-deps

  const [searchQuery, setSearchQuery] = useState<string | null>(null)

  const { data: searchData, isFetching: loading, error: searchError, refetch } = useQuery<SearchResponse>({
    // Keyed by the chat too: the same query reads another bot's documents in another chat.
    queryKey: ['knowledge-search', searchQuery, slotKey ?? null],
    queryFn: () => api.knowledgeSearch(searchQuery!, slotKey ?? null) as Promise<SearchResponse>,
    enabled: !!searchQuery,
    // The client default never goes stale and no server event invalidates this
    // key, so sending the same `@kb` query again would show the first answer:
    // an edited document's old text, a deleted one, or no hit for one added
    // since. Stale at once, so each send asks the gateway. A stale open picker
    // would also refetch on tab focus or reconnect and swap its list for the
    // Searching state under the person's selection; it searches on send only.
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  // A refused search used to fall through to the picker's "no knowledge found"
  // empty state, which is a claim the failed request cannot back. Exposed as the
  // backend's own message so the picker can render it through ErrorNotice.
  const error = searchQuery && searchError
    ? (searchError instanceof Error && searchError.message ? searchError.message : String(searchError))
    : null
  // Same key, so `searchKnowledge(query)` again would just re-read the cached
  // rejection; this is the real re-request the picker's Retry needs.
  const retrySearch = useCallback(() => { void refetch() }, [refetch])

  const searchKnowledge = useCallback((q: string) => {
    setQuery(q)
    setSearchQuery(q)
  }, [])

  const results = searchData?.results ?? []

  const inject = useCallback((selectedItems: KnowledgeResult[]) => {
    if (selectedItems.length > 0) {
      setPendingKnowledge({
        items: selectedItems,
        totalTokens: selectedItems.reduce((sum, r) => sum + r.tokens, 0),
      })
    }
    setSearchQuery(null)
    setQuery('')
  }, [])

  const clearPending = useCallback(() => setPendingKnowledge(null), [])
  const clearResults = useCallback(() => { setSearchQuery(null); setQuery('') }, [])
  // What `slot` has staged: the live selection while it is shown, else the one kept for it.
  const pendingFor = useCallback((slot: string) => (slot === prevSlotRef.current ? pendingKnowledge : slotMapRef.current.get(slot) ?? null), [pendingKnowledge])

  return { results, query, loading, error, retrySearch, pendingKnowledge, pendingFor, searchKnowledge, inject, clearPending, clearResults }
}
