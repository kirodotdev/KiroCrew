import { useMemo, useRef } from 'react'
import { queryOptions, useQuery, type QueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { asFrontRead } from '../api/readGate'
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
 * *slot*'s `history/prompts` read. Opening a chat does not read it: on a long
 * chat it walks thousands of rows, and only ↑ uses it, so the first ↑ that
 * recalls starts it (`loadPromptHistory`), and after a failed read the next
 * one does (`promptHistoryFailed`). The list is dropped once no
 * composer holds the chat, so the first ↑ after the next open reads it
 * again: a prompt sent while the chat was closed arrived on no live row. It
 * runs whatever the browser's network state, so an ↑ waiting on it always
 * gets an answer.
 */
function promptHistoryQuery(slot: string | null | undefined) {
  return queryOptions({
    queryKey: promptHistoryQueryKey(slot),
    queryFn: ({ signal }) => api.chatHistoryPrompts(slot as string, undefined, signal),
    enabled: false,
    retry: false,
    gcTime: 0,
    networkMode: 'always',
  })
}

/** Starts the read of *slot*'s server prompts, or joins the one in flight. A
 *  person's ↑ waits on it, so it goes to the front of the read line. */
export function loadPromptHistory(queryClient: QueryClient, slot: string): void {
  void asFrontRead(() => queryClient.fetchQuery(promptHistoryQuery(slot))).catch(() => undefined)
}

/** Whether *slot*'s last `history/prompts` read failed. Its list is built
 *  from the loaded rows, and the next ↑ that recalls reads again. */
export function promptHistoryFailed(queryClient: QueryClient, slot: string): boolean {
  return queryClient.getQueryState(promptHistoryQueryKey(slot))?.status === 'error'
}

/** Lists built after a read settled (or `/clear` emptied it), and lists of no
 *  chat, each with the count of its chat's reads that had settled then. */
const settledLists = new WeakMap<readonly PromptHistoryItem[], number>()

/**
 * How many of its chat's reads had settled when `list`, from
 * `useSentPromptHistory`, was built: each failed read and the one that
 * answered count. -1 for a list built before any did. The list itself says
 * so, because a composer re-rendered on its own can see the read settle
 * before its host has built the list that carries the reply.
 */
export function promptHistoryReads(list: readonly PromptHistoryItem[]): number {
  return settledLists.get(list) ?? -1
}

/**
 * The ↑/↓ prompt-history list for one slot's composer: the chat's last prompts
 * read from the server, then the transcript's user prompts, then any prompt
 * this tab submitted there that no row carries. The server read lets ↑ reach
 * prompts behind a long agent run whose rows are not loaded; until a composer
 * reads it, and when it fails, the list is built from the loaded rows alone.
 *
 * `messages` gets a new reference on every streaming chunk, so the previous
 * array is kept while the list is unchanged; `sentMessages` then stays
 * referentially stable and does not re-run downstream effects. The cache is
 * reset on a slot change, or two conversations with the same prompts would
 * share one array, and when a read settles, so each settled list is a new one.
 */
export function useSentPromptHistory(messages: readonly ChatMessage[], slot: string | null | undefined): PromptHistoryItem[] {
  const attempts = useAppSelector(s => selectSendAttempts(s, slot))
  const { data, status, errorUpdateCount } = useQuery(promptHistoryQuery(slot))
  const reads = !slot ? 0 : status === 'pending' ? -1 : errorUpdateCount + (data === undefined ? 0 : 1)
  const tail = data?.prompts ?? NO_PROMPTS
  const cacheRef = useRef<PromptHistoryItem[]>([])
  const cacheSlotRef = useRef<string | null>(null)
  const cacheReadsRef = useRef(-1)
  return useMemo(() => {
    const rowPrompts = promptHistoryFromMessages(messages)
    const out = withPromptTail(tail, rowPrompts, promptHistoryWithAttempts(messages, attempts, rowPrompts))
    if (reads >= 0) settledLists.set(out, reads)
    if (cacheSlotRef.current !== (slot ?? null) || cacheReadsRef.current !== reads) {
      cacheSlotRef.current = slot ?? null
      cacheReadsRef.current = reads
      cacheRef.current = out
      return out
    }
    if (samePromptHistory(cacheRef.current, out)) return cacheRef.current
    cacheRef.current = out
    return out
  }, [messages, attempts, slot, tail, reads])
}
