/**
 * The rule behind `useChatActivity`. Apart from the hook, whose types the App SDK's
 * declarations carry, because this reads the whole store.
 */
import { createSelector } from '@reduxjs/toolkit'
import { knownChatLaunch } from '../components/appstore/chatLaunch'
import { crewLaneSets, laneExtrasFor, type LaneSignals } from '../pages/chat-sidebar/board'
import { hasRunningWork, inferLane } from '../pages/chat/sessionLane'
import type { RootState } from '../store'
import {
  selectSidebarApprovalCounts, selectSidebarAutomationRunningKeys, selectSidebarStartedSubagentCounts, selectSidebarWorkflowActiveKeys,
} from '../store/chatSlice'
import { slotRowByKey } from '../store/slotIndex'
import type { ChatActivity } from './chatActivity'

interface AppRow {
  name?: string
  enabled?: boolean
  manifest?: { permissions?: object }
}

const declared = (row: AppRow) => knownChatLaunch((row.manifest?.permissions as { chatLaunch?: unknown } | undefined)?.chatLaunch)

/** Whether *app* is on and its `permissions.chatLaunch` covers the chat *key*. A prefix that
 *  another installed app's prefix overlaps covers nothing: the chat can be that app's. */
export function coversChat(apps: readonly AppRow[], app: string, key: string): boolean {
  const row = apps.find(a => a.name === app)
  const launch = row && row.enabled !== false ? declared(row) : undefined
  if (!launch) return false
  const prefix = launch.keyPrefix
  const covered = (launch.ownKey === true && key === app) || (key.length > prefix.length && key.startsWith(prefix))
  return covered && !apps.some(other => {
    const theirs = other === row ? undefined : declared(other)?.keyPrefix
    return !!theirs && (theirs.startsWith(prefix) || prefix.startsWith(theirs))
  })
}

/** The signals the session list files a row by. */
const selectLaneSignals = createSelector(
  [
    (state: RootState) => state.dashboard.slots,
    selectSidebarStartedSubagentCounts,
    selectSidebarApprovalCounts,
    selectSidebarWorkflowActiveKeys,
    selectSidebarAutomationRunningKeys,
  ],
  (slots, subagentStartedCounts, subagentApprovalCounts, workflows, automations): LaneSignals => {
    const crew = crewLaneSets(slots, Date.now())
    return {
      subagentStartedCounts,
      subagentApprovalCounts,
      workflowActiveSet: new Set(workflows),
      automationRunningSet: new Set(automations),
      crewBusySet: crew.busy,
      crewOpenSet: crew.open,
      crewStalledSet: crew.stalled,
      crewPersonSet: crew.person,
      crewApprovalSet: crew.approval,
    }
  },
)

export function selectChatActivity(state: RootState, key: string): ChatActivity {
  const row = slotRowByKey(state.dashboard.slots, key)
  // Held by an app or by another mode, it is not the person's chat the app opens.
  if (!row || row.app || row.mode) return 'idle'
  const extras = laneExtrasFor(key, selectLaneSignals(state))
  // A question, an offer or a card that only the full chat draws. An MCP server's question
  // holds an approval open too, which is not one to give.
  if (row.needs_full_chat) return 'question'
  switch (inferLane(row, extras)) {
    case 'needs_approval': return 'approval'
    // An interrupted turn is filed as waiting when nothing newer is.
    case 'waiting': return row.interrupted && inferLane({ ...row, interrupted: false }, extras) !== 'waiting' ? 'failed' : 'question'
    // Not for a turn that waits to be admitted, nor for a loop between its turns.
    case 'working': return hasRunningWork(row, extras) || extras.crewBusy ? 'running' : 'idle'
    default: return 'idle'
  }
}
