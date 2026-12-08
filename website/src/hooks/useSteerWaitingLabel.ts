import { useContext, useSyncExternalStore } from 'react'
import { ReactReduxContext } from 'react-redux'
import type { RootState } from '../store'
import { pendingQuestionFor, selectSlotPendingApproval, selectSlotStreamState, selectSlotToolLog } from '../store/chatSlice'
import { allToolCallsReturned } from '../pages/chat/ChatFooter'

/** The label a pending mid-turn message wears. `steering` is the default. */
export type SteerLabelKey =
  | 'pages.chat.userMessage.steering'
  | 'pages.chat.userMessage.steering_waiting_answer'
  | 'pages.chat.userMessage.steering_waiting_compaction'
  | 'pages.chat.userMessage.steering_waiting_step'

export const STEER_DEFAULT_KEY: SteerLabelKey = 'pages.chat.userMessage.steering'

/** What a turn that has not read a mid-turn message is waiting for, first match:
 *  the person (an approval or a question card), a compaction, a running tool call.
 *  Display only: it reads the same slot facts the footer and composer read. */
export function steerLabelKey(s: { personPending: boolean; state: string; toolsReturned: boolean }): SteerLabelKey {
  if (s.personPending) return 'pages.chat.userMessage.steering_waiting_answer'
  if (s.state === 'compacting') return 'pages.chat.userMessage.steering_waiting_compaction'
  if (s.state === 'tool_running' && !s.toolsReturned) return 'pages.chat.userMessage.steering_waiting_step'
  return STEER_DEFAULT_KEY
}

const noSubscription = () => () => {}

/** The pending row's label key for `slot`. A row that is not pending, has no
 *  slot, or renders without the dashboard store keeps the default label and
 *  subscribes to nothing; a pending row re-renders only when its own key changes. */
export function useSteerLabelKey(slot: string | undefined, enabled: boolean): SteerLabelKey {
  const store = useContext(ReactReduxContext)?.store
  const live = enabled && !!slot && !!store
  return useSyncExternalStore(
    live ? store.subscribe : noSubscription,
    () => {
      if (!live || !slot) return STEER_DEFAULT_KEY
      const s = store.getState() as RootState
      return steerLabelKey({
        personPending: !!selectSlotPendingApproval(s, slot) || !!pendingQuestionFor(s.chat.pendingQuestions, slot),
        state: selectSlotStreamState(s, slot),
        toolsReturned: allToolCallsReturned(selectSlotToolLog(s, slot)),
      })
    },
  )
}
