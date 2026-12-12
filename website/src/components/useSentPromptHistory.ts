import { useMemo, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { useAppSelector } from '../store'
import { selectSendAttempts } from '../store/chatSlice'
import type { ChatMessage } from '../types'
import {
  type PromptHistoryItem,
  promptHistoryFromMessages,
  promptHistoryWithAttempts,
  samePromptHistory,
  withPromptTail,
} from './composerPromptHistory'

const NO_PROMPTS: PromptHistoryItem[] = []

/** The react-query key of *slot*'s `history/prompts` read. */
export function promptHistoryQueryKey(slot: string | null | undefined): readonly unknown[] {
  return ['chat-history-prompts', slot ?? null]
}

/**
 * The ↑/↓ prompt-history list for one slot's composer: the chat's last prompts
 * read from the server, then the transcript's user prompts, then any prompt
 * this tab submitted there that no row carries. The server read lets ↑ reach
 * prompts behind a long agent run whose rows are not loaded; when it fails
 * the list is built from the loaded rows alone.
 *
 * `messages` gets a new reference on every streaming chunk, so the previous
 * array is kept while the list is unchanged; `sentMessages` then stays
 * referentially stable and does not re-run downstream effects. The cache is
 * reset on a slot change, or two conversations with the same prompts would
 * share one array.
 */
export function useSentPromptHistory(messages: readonly ChatMessage[], slot: string | null | undefined): PromptHistoryItem[] {
  const attempts = useAppSelector(s => selectSendAttempts(s, slot))
  const { data } = useQuery({
    queryKey: promptHistoryQueryKey(slot),
    queryFn: ({ signal }) => api.chatHistoryPrompts(slot as string, undefined, signal),
    enabled: !!slot,
    retry: false,
    // Stale at once (the app default is never), so a composer that mounts or
    // switches to the chat reads it again; not on focus or reconnect, since a
    // prompt sent while the chat is open arrives on a live row.
    staleTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const tail = data?.prompts ?? NO_PROMPTS
  const cacheRef = useRef<PromptHistoryItem[]>([])
  const cacheSlotRef = useRef<string | null>(null)
  return useMemo(() => {
    const rowPrompts = promptHistoryFromMessages(messages)
    const out = withPromptTail(tail, rowPrompts, promptHistoryWithAttempts(messages, attempts, rowPrompts))
    if (cacheSlotRef.current !== (slot ?? null)) {
      cacheSlotRef.current = slot ?? null
      cacheRef.current = out
      return out
    }
    if (samePromptHistory(cacheRef.current, out)) return cacheRef.current
    cacheRef.current = out
    return out
  }, [messages, attempts, slot, tail])
}
