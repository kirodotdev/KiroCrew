/**
 * A chat's "Use workflows" setting (Kiro Agent's `workflowLaunch` option): its value
 * and the values on offer, from the chat's `selection-capabilities` read, and the
 * write that sets it for that chat alone (`POST /api/chat/slots/{slot}/workflow-launch`).
 *
 * The gateway decides what a chat offers: a live Kiro Agent session's own option, or,
 * for a chat with no session yet, the value its first session will be set to (the
 * person's last pick, else `when-asked`). A chat whose saved session is not loaded reads
 * `''`, unknown until it is, unless it has a pick of its own. A chat that offers none reads `null`. The
 * gateway also keeps the person's pick as the value new chats start on; nothing here
 * stores it.
 */
import { useEffect } from 'react'
import { useMutation, useMutationState, useQuery, useQueryClient, type Query } from '@tanstack/react-query'

import { api } from '../../../api/client'
import type { SlotWorkflowLaunch } from '../../../api/client/chatSlotSettings'
import { retryThroughRestart } from '../../../api/queryClient'
import { agentSwitchFailureMessage } from '../../../utils/agentSwitchFeedback'

type SelectionCapabilities = Awaited<ReturnType<typeof api.chatSlotSelectionCapabilities>>

/** The prefix of every chat's `selection-capabilities` read. */
const SELECTION_CAPABILITIES_PREFIX = ['slot-selection-capabilities'] as const

/** The key of a chat's `selection-capabilities` read, which the composer's pickers share. */
function selectionCapabilitiesKey(slot: string | null) {
  return [...SELECTION_CAPABILITIES_PREFIX, slot] as const
}

/** What {@link useKasWorkflowLaunch} gives a surface that draws the choice. */
export interface KasWorkflowLaunch {
  /** The chat's option, or `null` while the chat offers none. */
  setting: SlotWorkflowLaunch | null
  /** The value to show: a pick on its way, else the chat's value (`''` while unknown). */
  shownValue: string | null
  /** Set the chat's value. The agent's read-back then replaces the chat's value. */
  choose: (value: string) => void
  /** Whether a pick is on its way. */
  pending: boolean
  /** What to tell the person about a refused pick, which leaves the chat's value as it was. */
  errorMessage: string | null
  /** The chat took and keeps the last pick, but the gateway could not save it as the
   *  value new chats start on, and none was saved since. No refusal: `errorMessage`
   *  stays `null`. False while the next pick is on its way. */
  notSaved: boolean
}

/** One pick: the chat it is for and the value. */
interface LaunchPick { slot: string; value: string }

/** Names every pick's write in the mutation cache. */
const LAUNCH_WRITE_KEY = ['kas-workflow-launch'] as const

/** The "Use workflows" setting of chat `slot` (`null` reads nothing), and its write. */
export function useKasWorkflowLaunch(slot: string | null): KasWorkflowLaunch {
  const queryClient = useQueryClient()
  const read = useQuery({
    queryKey: selectionCapabilitiesKey(slot),
    queryFn: ({ signal }) => api.chatSlotSelectionCapabilities(slot as string, signal),
    enabled: !!slot,
    // Same key as the composer's pickers and the Context panel, so the same retry:
    // whichever observer fetches decides how a gateway restart is ridden out.
    retry: retryThroughRestart,
  })
  // The pick names its chat: the surface can move to another chat before the answer.
  const write = useMutation({
    mutationKey: LAUNCH_WRITE_KEY,
    gcTime: Infinity, // an unsaved pick stays unsaved for as long as the page is open
    mutationFn: (pick: LaunchPick) => api.chatSlotWorkflowLaunch(pick.slot, pick.value),
    onSuccess: async (answer, pick) => {
      const queryKey = selectionCapabilitiesKey(pick.slot)
      // A read that started before the write must not land on top of the read-back.
      await queryClient.cancelQueries({ queryKey })
      queryClient.setQueryData<SelectionCapabilities>(queryKey, prev => {
        if (!prev) return prev
        const next = { ...prev }
        delete next.workflow_launch
        if (answer.workflow_launch) next.workflow_launch = answer.workflow_launch
        return next
      })
      // A saved pick is what new chats start on, which every other chat with no session
      // yet shows, and any pick, saved or not, is the value of each chat on the same
      // session. A chat no view reads is only marked stale.
      // A first read on its way would answer the earlier value and is not started again
      // by the invalidation, so it is cancelled first.
      const others = {
        queryKey: SELECTION_CAPABILITIES_PREFIX,
        predicate: (query: Query) => query.queryKey[1] !== pick.slot,
      }
      await queryClient.cancelQueries(others)
      void queryClient.invalidateQueries(others)
    },
  })
  // The "+" menu unmounts this hook when it closes, which can be before the answer, so
  // the picks are read from the cache, oldest first, and not from this mount.
  const picks = useMutationState({
    filters: { mutationKey: LAUNCH_WRITE_KEY },
    select: m => ({
      ...(m.state.variables as LaunchPick | undefined),
      status: m.state.status,
      error: m.state.error,
      notSaved: (m.state.data as { not_saved?: boolean } | undefined)?.not_saved === true,
    }),
  })
  // A refusal was on screen while the menu was open, so it goes with it.
  useEffect(() => () => {
    const cache = queryClient.getMutationCache()
    for (const m of cache.findAll({ mutationKey: LAUNCH_WRITE_KEY, status: 'error' })) {
      if ((m.state.variables as LaunchPick | undefined)?.slot === slot) cache.remove(m)
    }
  }, [queryClient, slot])
  const setting = read.data?.workflow_launch ?? null
  const last = picks.findLast(pick => pick.slot === slot)
  const pending = last?.status === 'pending'
  return {
    setting,
    shownValue: (pending && last.value) || (setting?.value ?? null),
    choose: value => { if (slot) write.mutate({ slot, value }) },
    pending,
    errorMessage: last?.status === 'error' ? agentSwitchFailureMessage(last.error) : null,
    // A refused pick after it changed nothing. A pick that was saved after it, in any
    // chat, is what new chats start on, as after every saved pick.
    notSaved: !pending
      && picks.findLastIndex(pick => pick.slot === slot && pick.status === 'success')
        > picks.findLastIndex(pick => pick.status === 'success' && !pick.notSaved),
  }
}
