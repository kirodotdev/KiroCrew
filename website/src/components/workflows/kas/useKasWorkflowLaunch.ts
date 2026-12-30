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
import { useMutation, useQuery, useQueryClient, type Query } from '@tanstack/react-query'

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
   *  value new chats start on. No refusal: `errorMessage` stays `null`. */
  notSaved: boolean
}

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
    mutationFn: (pick: { slot: string; value: string }) => api.chatSlotWorkflowLaunch(pick.slot, pick.value),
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
  const setting = read.data?.workflow_launch ?? null
  const own = write.variables?.slot === slot
  return {
    setting,
    shownValue: own && write.isPending ? write.variables.value : (setting?.value ?? null),
    choose: value => { if (slot) write.mutate({ slot, value }) },
    pending: own && write.isPending,
    errorMessage: own && write.isError ? agentSwitchFailureMessage(write.error) : null,
    notSaved: own && write.data?.not_saved === true,
  }
}
