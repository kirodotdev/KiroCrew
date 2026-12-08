import { useCallback, useEffect, useState } from 'react'

import type { ChatMessage } from '../types'
import { type PromptAbove, usePromptAbove } from '../api/promptAbove'
import { rowOfMessage } from '../chat-core/transcript/rowKeys'
import { useStableMessageKey } from '../chat-core/transcript/useStableMessageKey'
import { supersededSuccessorIdx } from '../pages/chat/groupDisplayItems'
import type { usePinnedPrompt } from '../pages/chat/usePinnedPrompt'
import { PROMPT_ABOVE_IDX } from '../utils/pinnedPrompt'

type Pin = ReturnType<typeof usePinnedPrompt>

const hasIdentity = (m: ChatMessage): boolean => !!m.ts || typeof m.meta?.mid === 'string'

/** The loaded row the list draws for `msg`: the successor of a superseded steer, as pin and quote jumps land. */
function drawnTarget(messages: readonly ChatMessage[], msg: ChatMessage, key: (m: ChatMessage) => string): ChatMessage {
  const k = key(msg)
  const at = messages.findIndex((m) => key(m) === k)
  const next = at >= 0 ? supersededSuccessorIdx(messages as ChatMessage[], at) : -1
  return next >= 0 ? messages[next] : msg
}

type Steer = Parameters<Pin['jumpToPinnedPromptInPlace']>[1]

export interface PanePromptAboveOptions {
  slotKey: string
  pin: Pin
  /** The index the pane's loaded rows start at while older history remains,
   *  else null: the page start its prompt above was recorded under. */
  pageStart: number | null
  /** The pane's own older-page walk, the one its "earlier" bar uses. */
  older: { hasMore: boolean; loading: boolean; failed: boolean; load: (() => void) | null }
  /** The pane's rows, so a pending jump looks again once a page lands. */
  messages: readonly ChatMessage[]
  steer: Steer
}

/**
 * A split-view pane's half of the prompt above its loaded rows (api/promptAbove).
 *
 * It hands the page read's prompt to the pinned-prompt hook, which pins it when
 * no loaded prompt is above the fold (`PROMPT_ABOVE_IDX`). That prompt has no
 * row, so the banner's jump pages older history in, one page at a time through
 * the pane's own walk, until the prompt's row is loaded, then glides to it. The
 * walk stops when history runs out or a page fails, as the "earlier" bar does.
 */
export function useChatPanePromptAbove({ slotKey, pin, pageStart, older, messages, steer }: PanePromptAboveOptions) {
  const { promptAboveRef, updatePinnedPrompt, displayItemsRef, jumpToPinnedPromptInPlace } = pin
  const promptAbove = usePromptAbove(slotKey, pageStart)
  useEffect(() => {
    promptAboveRef.current = promptAbove?.message ?? null
    updatePinnedPrompt()
  }, [promptAbove, promptAboveRef, updatePinnedPrompt])

  const msgKey = useStableMessageKey()
  const [pending, setPending] = useState<{ slot: string; above: PromptAbove; looks: number } | null>(null)
  const jump = useCallback((idx: number) => {
    if (idx !== PROMPT_ABOVE_IDX) { jumpToPinnedPromptInPlace(idx, steer); return }
    // A row with neither `ts` nor `mid` (an import) cannot be told from its
    // neighbours once loaded, so there is nothing to walk to.
    if (promptAbove && hasIdentity(promptAbove.message)) setPending({ slot: slotKey, above: promptAbove, looks: 0 })
  }, [jumpToPinnedPromptInPlace, steer, promptAbove, slotKey])

  const { hasMore, loading, failed, load } = older
  useEffect(() => {
    if (!pending) return
    if (pending.slot !== slotKey) { setPending(null); return }
    // By `mid` first: two imported prompts can share a `ts`, and the row key
    // alone would land on the older one.
    const byMid = (m: ChatMessage) => (typeof m.meta?.mid === 'string' ? `mid:${m.meta.mid}` : msgKey(m))
    const at = rowOfMessage(displayItemsRef.current, drawnTarget(messages, pending.above.message, byMid), byMid)
    if (at >= 0) {
      setPending(null)
      jumpToPinnedPromptInPlace(at, steer)
      return
    }
    // The walk is bounded by the prompt's own index: once the loaded rows start
    // at or before it, an older page cannot help. The rows the list draws can
    // trail the page that just landed, so it looks twice more before it stops.
    const reached = pageStart == null || pageStart <= pending.above.index
    if (reached || failed || !hasMore || !load) {
      setPending(reached && pending.looks < 2 ? { ...pending, looks: pending.looks + 1 } : null)
      return
    }
    if (!loading) load()
  }, [pending, slotKey, messages, pageStart, hasMore, loading, failed, load, displayItemsRef, msgKey, jumpToPinnedPromptInPlace, steer])

  return jump
}
