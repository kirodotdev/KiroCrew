/** The live signals behind a session's lane. Apart from the sidebar, because an app's
 *  `useChatActivity` files a chat by them too. */
import { normalizeRunSessionKey } from '../components/workflows/runModel'
import { crewRootOf } from './crewMode'
import { crewWorkCounts } from './crewWork'
import type { ChatSlot } from '../types'
import { hasRunningWork, type LaneExtras } from '../pages/chat/sessionLane'

/** The row fields `crewLaneSets` reads. */
type CrewLaneRow = Pick<ChatSlot, 'key' | 'running' | 'admission_queued' | 'subagents_running' | 'subagents_running_routed' | 'interrupted' | 'queue_depth' | 'queue_held_depth' | 'pending_approval' | 'created_by' | 'crew_root' | 'crew_work'>

/** The live signals that file a session into a lane, read from the sidebar's
 *  store-backed sets. One builder for every caller, so the board and any other
 *  surface that classifies sessions by lane (the broadcast panel) agree. */
export interface LaneSignals {
  /** STARTED children only (`selectSidebarStartedSubagentCounts`): a queued
   *  child is not work, so it must never be what files a session as Working. */
  subagentStartedCounts: Record<string, number>
  subagentApprovalCounts: Record<string, number>
  workflowActiveSet: Set<string>
  automationRunningSet: Set<string>
  /** Sessions one of whose opened sessions has a turn or a sub-agent batch running (`crewLaneSets`). Absent: none. */
  crewBusySet?: Set<string>
  /** Sessions whose ledger has open work still moving (`crewLaneSets`). Absent: none. */
  crewOpenSet?: Set<string>
  /** Sessions whose ledger has open work gone quiet (`crewLaneSets`). Absent: none. */
  crewStalledSet?: Set<string>
  /** Sessions whose ledger has an item on a person (`crewLaneSets`). Absent: none. */
  crewPersonSet?: Set<string>
  /** Sessions one of whose opened sessions waits on a tool approval (`crewLaneSets`). */
  crewApprovalSet?: Set<string>
}

/** Key sets for the lane signals, from the live rows at `now`: busy is a session
 *  one of whose opened sessions is working (`hasRunningWork`), or whose ledger has a remote
 *  worker running and no work gone quiet; open is one whose ledger has open
 *  work not on a person (moving or gone quiet); person is one whose ledger has an
 *  item on a person. Only rows that opened a session or carry `crew_work` can land
 *  in any. */
export function crewLaneSets(slots: readonly CrewLaneRow[], now: number): { busy: Set<string>; open: Set<string>; stalled: Set<string>; person: Set<string>; approval: Set<string> } {
  const approval = new Set<string>()
  for (const s of slots) {
    if (!s.pending_approval) continue
    if (s.created_by) approval.add(s.created_by)
    const root = crewRootOf(s)
    if (root) approval.add(root)
  }
  const busy = new Set<string>()
  const open = new Set<string>()
  const stalled = new Set<string>()
  const person = new Set<string>()
  for (const s of slots) {
    // A started or queued turn, as before, or a sub-agent batch between its turns
    // (`hasRunningWork`): the worker's own card is Working in each of these.
    if (!s.running && !hasRunningWork(s)) continue
    if (s.created_by) busy.add(s.created_by)
    const root = crewRootOf(s)
    if (root) busy.add(root)
  }
  for (const s of slots) {
    if (!s.crew_work) continue
    const counts = crewWorkCounts(s.crew_work, slots, now)
    if (!counts) continue
    if (counts.moving > 0) open.add(s.key)
    if (counts.remoteRunning > 0 && counts.stalled === 0) busy.add(s.key)
    if (counts.stalled > 0) stalled.add(s.key)
    if (counts.person > 0) person.add(s.key)
  }
  return { busy, open, stalled, person, approval }
}

export function laneExtrasFor(slotKey: string, sig: LaneSignals): LaneExtras {
  // Clamped against the running count exactly as the row status chain does:
  // an approval count above the live agent count is stale, and unclamped it
  // would pin an otherwise-idle session to Needs Approval indefinitely.
  const running = sig.subagentStartedCounts[slotKey] || 0
  // The raw payload's `running` covers only the slot's own turn. A dynamic
  // workflow and a goal loop are both live work that outlive that flag, and
  // the row status chain already reads them from the store — so the lane must
  // too, or a session renders a workflow spinner while sitting in Idle.
  return {
    subagentAwaiting: Math.min(sig.subagentApprovalCounts[slotKey] || 0, running),
    workflowActive: sig.workflowActiveSet.has(normalizeRunSessionKey(slotKey)),
    goalLoopActive: sig.automationRunningSet.has(slotKey),
    detailedSubagentsRunning: running > 0,
    crewBusy: !!sig.crewBusySet?.has(slotKey),
    crewOpenWork: !!sig.crewOpenSet?.has(slotKey),
    crewStalled: !!sig.crewStalledSet?.has(slotKey),
    crewPerson: !!sig.crewPersonSet?.has(slotKey),
    crewApproval: !!sig.crewApprovalSet?.has(slotKey),
  }
}
