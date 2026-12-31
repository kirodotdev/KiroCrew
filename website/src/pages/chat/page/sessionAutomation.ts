import { useState } from 'react'
import { useQuery, type QueryClient } from '@tanstack/react-query'

import { type AutomationRecord } from '../../../monitoring/automation'
import {
  isAutomationServiceStarting,
  readSessionAutomationSnapshot,
  sessionAutomationQueryRetry,
} from '../../../monitoring/sessionAutomationSnapshot'
import { useAppSelector, type AppDispatch } from '../../../store'
import { selectAutomationForSlot, sseAutomation } from '../../../store/chatSlice'

/**
 * The active session's automation (a structured monitor or a legacy goal loop):
 * the live Redux record, the cold REST snapshot that stands in for it, whether
 * the composer may offer to create one, the automation popover's open state,
 * and how the popover's edits land back in both.
 */
export function useSessionAutomation({ activeSlot, queryClient, dispatch }: {
  activeSlot: string | null
  queryClient: QueryClient
  dispatch: AppDispatch
}) {
  const [automationOpen, setAutomationOpen] = useState(false)
  const liveAutomation = useAppSelector(state => activeSlot
    ? selectAutomationForSlot(state, activeSlot)
    : null)
  const automationSnapshot = useQuery({
    queryKey: ['session-automation', activeSlot],
    enabled: !!activeSlot,
    queryFn: () => readSessionAutomationSnapshot(activeSlot!),
    staleTime: 0,
    ...sessionAutomationQueryRetry(queryClient),
  })
  // Redux is the live/list projection; this query is the authoritative cold
  // read for the active slot, including retained terminal evidence that the
  // global collection intentionally does not grow to hold. Writers must
  // invalidate this query before clearing Redux. That ordering keeps creation
  // disabled while absence is being re-proved and prevents a stale snapshot
  // from replacing or resurrecting a live record.
  const automation = liveAutomation ?? automationSnapshot.data ?? null
  const automationId = automation?.id
  const automationCreationReady = !!automation
    || (automationSnapshot.isSuccess && !automationSnapshot.isFetching)
  const automationSnapshotFailed = automationSnapshot.isError
  // Absence is unproven until a read has succeeded, and again while the loop
  // store is still loading (a cached `null` from before a restart proves
  // nothing). An ordinary background re-read of a proven answer does not count.
  const automationAbsenceUnproven = !automation && !automationSnapshot.isError
    && (!automationSnapshot.isSuccess || isAutomationServiceStarting(automationSnapshot.failureReason))
  /** The automation popover's change (ChatInput `onAutomationChange`). */
  const applyAutomationChange = (next: AutomationRecord | null) => {
    if (next) {
      queryClient.setQueryData(['session-automation', next.slotKey], next)
      dispatch(sseAutomation(next))
    }
    else if (automation?.kind === 'legacy_goal_loop') {
      queryClient.setQueryData(['session-automation', automation.slotKey], null)
      dispatch(sseAutomation({ ...automation, active: false }))
    }
  }
  return {
    automationOpen, setAutomationOpen, automation, automationId, automationCreationReady, automationSnapshotFailed,
    automationAbsenceUnproven, applyAutomationChange,
  }
}
