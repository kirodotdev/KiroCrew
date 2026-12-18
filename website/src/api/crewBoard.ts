import type { ConductorModeRun } from '../types'

/**
 * Types for the Crew page's work-item board (`GET /api/crew-board`).
 *
 * These mirror the server's MASKED projection in
 * `kiro_crew/dashboard/handlers/work_ledger_board.py`, not the conductor's own
 * `work_ledger_read` shape. The difference is deliberate and is the point of the
 * endpoint: `worker_session_key` is absent from every row, and the text of a
 * `bind` event — which IS a session key — arrives blanked. So there is no field
 * here the page could use to address a worker session, which is why a row's
 * actions are keyed by `item_id` and resolved server-side.
 *
 * `alive`, `orphaned`, `stale`, `outstanding`, `terminal` and `acceptance_concrete`
 * are all DERIVED server-side rather than stored, so the page never recomputes
 * them: a second implementation of "is this stale" would drift from the store's.
 */

/** Item lifecycle state — the conductor's column. `open` plus three terminals. */
export type WorkItemState = 'open' | 'accepted' | 'rejected' | 'abandoned'

/** What the worker last said about itself — the worker's column. `null` before
 *  its first report, which is not the same as "fine". `reply` is written only
 *  while the `work_ledger.remote_dispatch` preview is on. */
export type WorkReportStatus = 'progress' | 'done' | 'blocked' | 'question' | 'reply' | null

/** `accept_eval.py`'s own five values, carried through without translation. */
export type WorkVerdict = 'pass' | 'fail' | 'pending' | 'refused' | 'error' | null

/** Whether a session is behind the row. Joined server-side from the slot table
 *  because the key that resolves it is the one field the page may not receive. */
export type AliveState = 'running' | 'idle' | 'closed'

/** One line of an item's append-only event log. */
export interface WorkBoardEvent {
  id: string
  ts: string
  item_id: string
  kind: 'create' | 'bind' | 'report' | 'decision' | 'steer' | 'verdict' | 'close' | 'ask'
  /** Present on a `report` line: the status the worker reported. */
  status: WorkReportStatus
  /** Blanked by the server on a `bind` line, whose text is a session key. */
  text: string
}

/** The conductor's ask record (`work_vocab.coerce_ask`): what it needs from the
 *  person, why only they can decide, the answers with what each leads to, and its
 *  pick (one of the labels, or empty). */
export interface WorkItemAsk {
  what: string
  why: string
  options: { label: string; outcome: string }[]
  pick: string
  pick_why: string
  written_at: string
}

/** One masked row: the conductor's item minus `worker_session_key`, plus joins. */
export interface WorkBoardItem {
  schema: number
  item_id: string
  title: string
  acceptance: Record<string, unknown>
  state: WorkItemState
  verdict: WorkVerdict
  /** The conductor's instruction to the worker. The one field a worker reads. */
  decision: string
  round: number
  fails: number
  status: WorkReportStatus
  /** Who a blocked / question report waits on: `approval` / `needs_human` name a person. */
  reason?: string | null
  /** The worker's own account of where the work is. Rendered as the row's
   *  last line, standing in for the session ledger's `next`, which this store
   *  has no equivalent of. */
  summary: string
  artifacts: Record<string, string>
  pr: number | null
  last_report_at: string | null
  created_at: string
  closed_at: string | null
  /** When the conductor last answered with `decide`. A decision at or after the
   *  last report hands a blocked or question item back to the worker. */
  decided_at: string | null
  /** Nothing is left to read this item's reports. */
  orphaned: boolean
  /** The move is with the worker and it has gone quiet. */
  stale: boolean
  /** Its worker's own loop will wake it (waiting on CI): idle, yet running.
   *  Absent from an older gateway. */
  looping?: boolean
  /** The bar is one `accept_eval.py` can actually evaluate. */
  acceptance_concrete: boolean
  /** The worker's last `work_report` / `work_brief` call never reached the
   *  ledger (the harness could not deliver it) and nothing has landed since.
   *  Derived from the worker's transport, not something it wrote. */
  report_undelivered?: { tool: 'work_report' | 'work_brief'; at: string } | null
  /** A question with no NEWER answering decision. Lifts the row into the band. */
  outstanding: boolean
  /** The item waits on the PERSON: a blocked / question report naming one, not
   *  answered since by the conductor or a steer. Absent on an older gateway. */
  awaits_person?: boolean
  /** The conductor's vetted question for the person (`work_ask_record`), sent only
   *  while no newer report has superseded it. Absent otherwise. */
  ask?: WorkItemAsk
  terminal: boolean
  alive: AliveState
  events: WorkBoardEvent[]
  /** Where a discussion this item's worker hosts stands, from its last report
   *  (`work_vocab.coerce_discussion`). Absent when the worker hosts none. */
  discussion?: WorkDiscussion | null
  /** The worker guidance file the item was dispatched with (the
   *  `conductor_worker_guidance` preview). Absent when it ran with none. */
  guidance?: WorkItemGuidance | null
}

/** Which worker guidance file an item ran with, and its content hash. */
export interface WorkItemGuidance {
  name: string
  path: string
  hash: string
}

/** One worker guidance file, as `GET /api/crew-board/guidance` lists it. */
export interface WorkerGuidanceFile {
  name: string
  description: string
  path: string
  layer: 'global' | 'project'
  /** Frontmatter keys the file sets that guidance ignores (`model`, `tools`...). */
  ignored_keys: string[]
  /** Why the file cannot be used; empty when it can. */
  error: string
  /** For a workspace file, the path of the global file of the same name it
   *  hides; empty otherwise. Absent on an older gateway. */
  hides?: string
}

/** One conductor.md place: `found` when read, `unusable` when there but not read,
 *  `missing` when absent, `no_workspace` (empty path) for a chat with no workspace. */
export interface WorkerGuidanceRulesLayer {
  layer: 'global' | 'project'
  path: string
  state: 'found' | 'unusable' | 'missing' | 'no_workspace'
}

/** A conductor chat's worker guidance: every file it is offered, and its rules files. */
export interface WorkerGuidanceState {
  files: WorkerGuidanceFile[]
  /** Files past the per-layer listing cap: not listed, still usable by name. */
  omitted: number
  /** The conductor.md files the conductor reads (`worker_guidance.rules_paths`). */
  rules: string[]
  /** Both conductor.md places, global then project, read or not (`worker_guidance.rules_layers`). */
  rule_layers: WorkerGuidanceRulesLayer[]
  workspace: string
}

/** A worker-hosted discussion, as its last `work_report` carried it. */
export interface WorkDiscussion {
  phase: 'talking' | 'checking' | 'asking' | 'done'
  round?: number
  minutes?: number
  direction?: string
  /** An http(s) link or an in-app path (`/chat/...`), checked server-side. */
  thread?: string
  agreed?: string[]
  checking?: string[]
  disputed?: { point: string; sides?: string }[]
  recent?: { who: string; text: string }[]
  /** The talk so far, one entry a round, one short line a participant.
   *  Absent from a report written before it existed. */
  rounds?: { round: number; lines: { who: string; text: string }[] }[]
}

/** The conductor's own record. No `worker_session_key` anywhere in it. */
export interface WorkBoardConductor {
  schema: number
  slot_key: string
  goal: string
  round: number
  depth: number
  parent_item: string | null
  created_at: string
}

export interface WorkBoardResponse {
  conductor: WorkBoardConductor
  conductor_alive: AliveState
  /** Session-owned root activity outside the work ledger. */
  conductor_working?: boolean
  items: WorkBoardItem[]
  /**
   * Whether this gateway can take an orphaned item over. False on main: no
   * server-side primitive exists to delegate to, so the page renders no
   * take-over button.
   *
   * The only capability field here, because it is the only one the page reads.
   * `stop_available`, `channels_available` and a reason code were sent too, so
   * Phase 5 and a future take-over could switch features on server-side -- but
   * nothing read them, and a field with no reader is a claim the payload makes and
   * the page ignores. Each belongs in the change that adds its reader.
   */
  take_over_available: boolean
  /** The conductor's offered answers per open item (goal-board's agentic `asks`
   *  field), read by the conductor mode Board's Needs your input. Absent on an older
   *  gateway. */
  asks?: Record<string, string[]>
  /** What the warm welcome's own GitHub read last saw for each open item's pull
   *  request (the `objects` fold), with its read time. Never a network read on
   *  page load. Absent on an older gateway. */
  pr_facts?: Record<string, CrewPrFacts>
  /** Done or stopped, from the item states and the conductor's patrol, read by
   *  the conductor mode Board's run line. Absent on an older gateway. */
  run?: ConductorModeRun
}

export interface CrewPrRead {
  facts: Record<string, unknown>
  /** Seconds since the epoch. */
  observed_at: number
}

export interface CrewPrFacts {
  label: string
  url: string
  reads: { warm_brief?: CrewPrRead }
}

/** The two affordances Phase 4 names for an orphaned item, and the person's
 *  dismiss of an ask that waits on them (until a newer report asks again). */
export type CrewBoardAction = 'stop' | 'take_over' | 'dismiss'

/**
 * What an action answers. Deliberately narrow: the server allow-lists its reply
 * rather than passing the stop primitive's own body through, so nothing here can
 * name the session that was acted on.
 */
export interface CrewBoardActionResult {
  ok: boolean
  action: CrewBoardAction
  item_id: string
}

/** How often the browser re-reads the board. The RFC's figure: slow enough to
 *  cost nothing, fast enough that a decision request is noticed while the human is
 *  still at the desk. No websocket in this PR. */
export const CREW_BOARD_POLL_MS = 10_000

/** How long a board nobody shows stays cached, so going back to a session paints
 *  its last board at once instead of an empty one while the read runs. React
 *  Query's 5-minute default is shorter than an ordinary stay in another session.
 *  The same 30 minutes as `APP_CACHE_RETENTION_MS`, and bounded for its reason: a
 *  long-lived tab keeps only the boards shown in the last 30 minutes. */
export const CREW_BOARD_GC_MS = 30 * 60_000

/** React Query key. A board belongs to ONE conductor, so the key carries it —
 *  two conductors open in two tabs must not share a cache entry. */
export function crewBoardQueryKey(conductor: string): readonly unknown[] {
  return ['crew-board', conductor]
}
