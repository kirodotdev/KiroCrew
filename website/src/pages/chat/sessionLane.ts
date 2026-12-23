/** Derived board lanes: which live runtime state a session is in.
 *
 *  A tag column answers "what did someone file this session under". A lane
 *  answers "what is this session doing right now", which is the question a
 *  board of agent sessions actually has — and nothing writes a tag when an
 *  agent starts working or stops for an approval, so a tag board of workflow
 *  states never moves on its own.
 *
 *  Two properties make lanes safe to render a whole board from, and both are
 *  load-bearing rather than incidental:
 *
 *  - **Exhaustive.** `idle` is the fallback, so every session lands somewhere.
 *    A card that matched no lane would simply disappear from the board.
 *  - **Mutually exclusive.** The first matching rule wins, so a session appears
 *    in exactly one lane. A multi-tag session renders once per matching tag
 *    column; a lane card has one home, which is what makes the column counts
 *    add up to the session total.
 */

/** Lane ids. Declared with the wire types (the `state_key` field carries one)
 *  and mirrored by `_VALID_STATE_KEYS` in `dashboard/chat_tags.py`, which
 *  refuses a column naming anything outside this set. */
export type { SessionLaneKey } from '../../types'

import type { SessionLaneKey } from '../../types'

/** The slot fields a lane rule reads. A structural subset of `ChatSlot` so the
 *  rules stay testable without constructing a whole slot payload. */
export interface LaneSlotFields {
  pending_approval?: boolean
  needs_input?: boolean
  has_options?: boolean
  interrupted?: boolean
  running?: boolean
  /** The turn `running` names still waits in fair admission: in flight, not started. */
  admission_queued?: boolean
  /** What its start waits for, from a gateway with shared engines ({@link ownStartWait}). */
  start_wait?: string
  subagents_running?: boolean
  /** `subagents_running`, or a child the Subagents panel draws here: a cron
   *  run's (`cron:<job>:<run>`) or a nested one. Read only through
   *  {@link showsSubagentWork}. */
  subagents_running_routed?: boolean
  queue_depth?: number
  /** Of those, the restored cards no drain starts: they wait for the person. */
  queue_held_depth?: number
}

/** Queued entries the gateway starts on its own. A restored card waits for the
 *  person's Send now, edit or delete, so it is not work coming. Absent on an
 *  older gateway, which counts every card, as before. */
export function readyQueueDepth(slot: Pick<LaneSlotFields, 'queue_depth' | 'queue_held_depth'>): number {
  return (slot.queue_depth ?? 0) - (slot.queue_held_depth ?? 0)
}

/** Signals that live outside the slot payload but change which lane is right.
 *
 *  `subagentAwaiting` is the one that matters: a parent session whose sub-agent
 *  is blocked on an approval is not running anything and would otherwise sort
 *  to `idle`, hiding an owed decision on the least-urgent lane. The count is
 *  tracked per slot in the dashboard store, never on the slot payload. */
export interface LaneExtras {
  subagentAwaiting?: number
  /** A dynamic workflow is active for this slot. Unlike an armed goal loop,
   *  this is current execution and supersedes an older interrupted turn. */
  workflowActive?: boolean
  /** An armed goal loop is work while healthy, but not while its last turn is
   *  interrupted — that stalled state remains Waiting until the next cycle. */
  goalLoopActive?: boolean
  /** Detailed child activity can lead or lag the slot snapshot during reconnect.
   *  STARTED children only: a child still queued (for memory or behind the
   *  concurrency cap) has not started, so it is never Working by itself. A
   *  parent blocked waiting on its queued children is Working through its own
   *  `running` turn, and one whose turn has ended is not. */
  detailedSubagentsRunning?: boolean
  /** A session this one opened has a turn or a sub-agent batch running: its crew is working. */
  crewBusy?: boolean
  /** Its ledger has open work still moving (`lib/crewWork.ts`). Nothing runs, but
   *  its own `[OPTIONS:]` line is then a courtesy, not a pause on the person. */
  crewOpenWork?: boolean
  /** Its ledger has open work gone quiet, its next step not taken: the row says
   *  Stalled, and the person is who can unstick it. */
  crewStalled?: boolean
  /** Its ledger has an open item that names a person (approval / needs a person). */
  crewPerson?: boolean
  /** One of the sessions it opened waits on a tool approval: the person owes it. */
  crewApproval?: boolean
}

/** The `start_wait` kinds a chat's own turn waits on before it starts. Not `seat`: those
 *  are the starts a conductor dispatched, waiting while its own turn works. */
const OWN_START_WAITS: ReadonlySet<string> = new Set(['slot', 'memory', 'rate_limit', 'engine'])

/** What a session's own turn waits for before it starts, or '' when it waits for
 *  nothing. The server keeps `running` true meanwhile. A gateway without shared
 *  engines never sends the field, and a kind this build does not know is no wait. */
export function ownStartWait(slot: { running?: boolean; start_wait?: string } | null | undefined): string {
  return slot?.running && slot.start_wait && OWN_START_WAITS.has(slot.start_wait) ? slot.start_wait : ''
}

/** Whether a session's own turn is running now. The server keeps `running` true
 *  for a turn that waits in fair admission (`admission_queued`) or for its start's
 *  resources (`ownStartWait`); that turn has not started, so every place that SHOWS
 *  running reads this, never `running` alone. */
export function turnRunning(slot: { running?: boolean; admission_queued?: boolean; start_wait?: string } | undefined): boolean {
  return !!slot?.running && !slot.admission_queued && !ownStartWait(slot)
}

/** Current execution that makes an older `interrupted` flag stale. Shared by
 *  the sidebar row and board lane so Resume and Working cannot disagree. An
 *  armed goal loop is deliberately excluded: it is future work, not execution. */
export function hasLiveSessionWork(slot: LaneSlotFields, extras: LaneExtras = {}): boolean {
  return !!slot.running || hasOtherLiveWork(slot, extras)
}

/** {@link hasLiveSessionWork} for a place that SHOWS the session as working: a
 *  turn still waiting in fair admission is in flight, but not running, and the
 *  children only {@link showsSubagentWork} names count unless the row is interrupted. */
export function hasRunningWork(slot: LaneSlotFields, extras: LaneExtras = {}): boolean {
  // Routed children never show over an interruption, as in `inferLane`.
  return turnRunning(slot) || hasOtherLiveWork(slot, extras) || (!slot.interrupted && showsSubagentWork(slot))
}

/** Whether the row SHOWS sub-agents running: `subagents_running_routed`, which adds
 *  a cron run's (`cron:<job>:<run>`) and a nested child the Subagents panel draws
 *  on this tab. An older gateway sends no such field, so its exact-key
 *  `subagents_running` answers. Never read by a prediction of what the server
 *  does (close, broadcast, Resume all): those keep the exact-key answer the
 *  server's own gates give, through {@link hasLiveSessionWork}. */
export function showsSubagentWork(slot: Pick<LaneSlotFields, 'subagents_running' | 'subagents_running_routed'> | undefined): boolean {
  return !!(slot?.subagents_running_routed ?? slot?.subagents_running)
}

/** In flight only because its turn waits in fair admission or to start: a reader of the
 *  sidebar's wider running set (which keeps such a row active, In progress and
 *  out of the stale fold) does not SHOW it as running. shortcut: a workflow or
 *  loop on that same row is not known here, so it is not shown then either. */
export function onlyWaitsForAdmission(slot: LaneSlotFields): boolean {
  return !!slot.running && !turnRunning(slot) && !hasOtherLiveWork(slot, {})
}

function hasOtherLiveWork(slot: LaneSlotFields, extras: LaneExtras): boolean {
  return !!(
    slot.subagents_running ||
    readyQueueDepth(slot) > 0 ||
    extras.workflowActive ||
    extras.detailedSubagentsRunning
  )
}

export interface SessionLaneDef {
  key: SessionLaneKey
  /** i18n key for the column header. */
  labelKey: string
  /** Theme variable for the lane's accent dot and count. */
  color: string
}

/** Board order, most urgent first: the lanes that owe the user something come
 *  before the ones that do not, so the left edge of the board is the work that
 *  cannot advance without them. */
export const SESSION_LANES: readonly SessionLaneDef[] = [
  { key: 'needs_approval', labelKey: 'pages.chatSidebar.lane_needs_approval', color: 'var(--warn)' },
  { key: 'waiting', labelKey: 'pages.chatSidebar.lane_waiting', color: 'var(--info)' },
  { key: 'working', labelKey: 'pages.chatSidebar.lane_working', color: 'var(--accent)' },
  { key: 'idle', labelKey: 'pages.chatSidebar.lane_idle', color: 'var(--muted)' },
] as const

/** Which lane a session belongs to.
 *
 *  Precedence mirrors the row status chain in `chat-sidebar/SessionRow.tsx`: an owed approval or question
 *  outranks every "working" signal, because a blocking approval or question
 *  card leaves `running` true while nothing can actually advance. Ranking
 *  `working` first would file those sessions under a spinner and bury the very
 *  thing the board exists to surface.
 */
export function inferLane(slot: LaneSlotFields, extras: LaneExtras = {}): SessionLaneKey {
  // A tool gate the user owes, or a sub-agent's gate the parent owes.
  if (slot.pending_approval || (extras.subagentAwaiting ?? 0) > 0 || extras.crewApproval) return 'needs_approval'
  // Parked on a human answer. Deliberately NOT `waiting_for_input`, which is
  // true of every finished turn and would swallow the whole idle lane: only an
  // explicit unanswered question, or an options card once its turn has ended,
  // outranks live work.
  // An options line is read only while the session's own turn is not running,
  // as the sidebar row and the Command Center read it: nothing is parked on it
  // while a turn runs, whatever started that turn, and once the turn ends the
  // newest reply decides again.
  // A conductor ends most replies with a courtesy `[OPTIONS:]` line; while its
  // crew still moves, that line is not a pause on the person (the row's rule).
  if (slot.needs_input || extras.crewPerson
    || (extras.crewStalled && !extras.crewBusy && !hasLiveSessionWork(slot, extras))
    || (slot.has_options && !slot.running && !extras.crewBusy && !extras.crewOpenWork)) return 'waiting'
  if (hasLiveSessionWork(slot, extras) || extras.crewBusy) return 'working'
  // An interrupted turn waits on the user only when no newer work supersedes
  // it. An armed goal loop does not supersede its own stalled turn.
  if (slot.interrupted) return 'waiting'
  // Routed children (a cron run's, a nested one) show as work, but never over an
  // interruption: Resume all still offers that row, so it stays in Waiting.
  if (showsSubagentWork(slot)) return 'working'
  // An armed loop is work, except a conductor whose ledger work sits between
  // checks: nothing runs, and its row says Waiting.
  if (extras.goalLoopActive && !extras.crewOpenWork) return 'working'
  return 'idle'
}
