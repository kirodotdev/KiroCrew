/** The conductor mode chat's Crew tab: a Status | List switch. Status = Overview
 *  (the goal and "Done when" in one sentence each), Needs your input (the main
 *  chat's question as one row pointing at its card, the approval cards compact), Milestones (one row per
 *  work-ledger item) and a one-line Recap. List = the crew as one indented tree,
 *  each lead foldable, trees finished all through folded away; a click opens the member in the main pane. Every
 *  number comes from reads the dashboard already makes: the crew list route,
 *  the work-ledger board, the session summary (GET only), the live slot rows
 *  and the pending question cards. No model call. */
import { sliceCodePoints } from '../../../utils/codePoints'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, ArrowDown, ArrowUpDown, Check, ChevronLeft, ChevronRight, Loader, Loader2, MessageCircleQuestionMark, MessageSquare, Pause, PencilLine, CircleStop, EyeOff, X } from 'lucide-react'
import { safeGetItem, safeSetItem } from '../../../utils/safeStorage'
import { CREW_PANEL_VIEW_EVENT, takeCrewPanelView, useCrewPanelView } from './crewPanelView'
import { useCrewBack, type CrewBack } from '../../../components/crew/useCrewBack'
import { api } from '../../../api/client'
import type { CrewWorker, ConductorModeRun } from '../../../types'
import type { SessionSummary } from '../../../types/sessionSummary'
import { timedPoll, usePollRule } from '../../../lib/pollRule'
import { crewBoardQueryKey, CREW_BOARD_GC_MS, CREW_BOARD_POLL_MS, type WorkBoardItem, type WorkBoardResponse, type WorkDiscussion } from '../../../api/crewBoard'
import { artifactEntries } from '../../crewBoardRows'
import { compareText, fmtList, fmtRelative } from '../../../i18n/format'
import { fmtMinutes } from '../../../lib/crewWork'
import ErrorNotice from '../../../components/ErrorNotice'
import TruncatedText from '../../../components/TruncatedText'
import { isNotFoundError, isPermissionRefusal } from '../../../api/apiError'
import { errMessage } from '../../../utils/thunkError'
import { reportForError } from '../../../utils/errorReport'
import { closeActivityPanel, pendingQuestionFor } from '../../../store/chatSlice'
import { useAppDispatch, useAppSelector, useAppStore } from '../../../store'
import { useInterruptedRowLabel, type Slot } from '../../ChatSidebar'
import { useIsMobile } from '../../../hooks/useIsMobile'
import { i18nT } from '../../../i18n/t'
import { registerModuleStateReset } from '../../../lib/moduleStateReset'
import { CrewStatusDot } from '../../../components/crew/CrewModeMarks'
import CrewApprovalCards, { crewApprovalRequests } from '../../../components/crew/CrewApprovalCards'
import { crewRouteNotServed, crewSubDispatcher, crewWorkerGroup, foldForSearch, mergeCrewWorkers, searchCrewWorkers } from '../../../lib/crewWorkers'
import { fmtRelativeTime } from '../sessionOrder'
import { CREW_FINISHED_OPEN_KEY, CREW_WORKER_SEARCH_MIN, CrewPanelBack, CrewShowOlder, CrewWorkerSearch, CrewWorkerSortSwitch, openCrewSession, reopenCrewWorker, useCrewWorkerQuery, useCrewWorkerSort, useCrewWorkers, type CrewWorkerSort, useLiveCrewWorkers } from './CrewWorkerList'
import { usePersistedBool } from '../../../hooks/usePersistedBool'
import { DropdownMenu, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuTrigger } from '../../../components/ui/dropdown-menu'
import { FilterMenuContent, FilterMenuLabel } from '../../../components/SearchFilterBar'
import { IconButton } from '../../../components/ui'
import { RadioChipGroup, radioChip } from '../../../components/RadioChipGroup'
import { useCrewMode } from '../../../hooks/usePreviewFlag'
import { CrewMemberContinue, CrewPauseRow } from './CrewPauseControl'
import { ownStartWait, turnRunning } from '../sessionLane'
import { startWaitText } from '../startWait'
import { conductorModeRunState, type ConductorModeRunState } from '../../../lib/conductorModeRun'
import { ItemGuidanceChip, WorkerGuidanceChip } from '../../../components/crew/WorkerGuidanceChip'

export interface ConductorModeCounts {
  total: number; done: number; running: number; approvals: number; questions: number
  /** Workers whose turn waits to start (`start_wait`); absent for none. */
  starting?: number
}

/** `closedOmitted`: the closed workers the list answer left out, all done. */
export function conductorModeCounts(workers: readonly CrewWorker[], approvals: number, questions: number, closedOmitted = 0): ConductorModeCounts {
  const g = workers.map(crewWorkerGroup)
  return {
    total: workers.length + closedOmitted,
    done: g.filter(x => x === 'done').length + closedOmitted,
    running: g.filter(x => x === 'working').length,
    approvals,
    questions,
    starting: workers.filter(w => w.start_wait).length || undefined,
  }
}

/** "N waiting": the workers whose turn has not started, beside the running count. */
function waitingCount(count: number): string {
  return i18nT('components.crewMode.conductor_mode_row_count_waiting', { count })
}

/** Names joined for a sentence, in the active locale ("A, B and C"). */
/** Whether the lead's own turn runs (the Pause row's "Lead working"): a turn
 *  waiting in fair admission or for its start's resources has not started. */
export function leadTurnRunning(slots: readonly { key: string; running?: boolean; admission_queued?: boolean; start_wait?: string }[], root: string): boolean {
  return turnRunning(slots.find(s => s.key === root))
}

function joinNames(names: string[]): string {
  return fmtList(names)
}

/** The recap: ONE plain sentence from the counts and the names that wait. */
export function conductorModeRecap(c: ConductorModeCounts, waitingNames: string[], hasQuestion: boolean): string {
  if (c.total === 0 && waitingNames.length === 0 && !hasQuestion) return i18nT('components.crewMode.conductor_mode_recap_empty')
  const head = i18nT('components.crewMode.conductor_mode_recap_head', { done: c.done, total: c.total })
  const names = [...waitingNames]
  if (hasQuestion) names.push(i18nT('components.crewMode.conductor_mode_recap_main_chat'))
  if (names.length > 0) {
    return i18nT(names.length === 1 ? 'components.crewMode.conductor_mode_recap_waiting_one' : 'components.crewMode.conductor_mode_recap_waiting_many', { head, names: joinNames(names) })
  }
  if (c.starting) return `${[head, ...(c.running > 0 ? [i18nT('components.crewMode.conductor_mode_row_count_running', { count: c.running })] : []), waitingCount(c.starting)].join('; ')}.`
  if (c.running > 0) return i18nT('components.crewMode.conductor_mode_recap_running', { head, n: c.running })
  return i18nT('components.crewMode.conductor_mode_recap_quiet', { head })
}

/** Context for a Recap with no live milestone state or ask: the first goal's
 *  latest progress line from the cached session summary (GET only, no generation).
 *  The caller keeps authoritative state wording ahead of this prose. */
export function summaryRecap(summary: SessionSummary | undefined, milestoneTitles: readonly string[]): string {
  // A stale summary may name a state the milestones have moved past.
  if (!summary?.enabled || summary.stale || !summary.intents?.length) return ''
  // The FIRST goal, in the summary's own order (the panel's lead goal).
  const goal = summary.intents[0]
  const line = firstSentence((goal.progress?.[goal.progress.length - 1] || '').trim())
  // Only a line about the goal's progress: one that names a milestone, and none
  // of the crew's own bookkeeping (limits, caps, ledger, sessions, retries).
  if (!line || BOOKKEEPING.test(line)) return ''
  const lower = line.toLowerCase()
  return milestoneTitles.some(t => t && lower.includes(t.toLowerCase())) ? line : ''
}

const BOOKKEEPING = /\b(task limit|open-task|tasks used|cap|ledger|item id|session|dispatch|worker|round|retry|try|timed out|approval|auto-nudge|monitor|patrol)\b/i

/** The milestone sentence: "4 of 8 done; A and B wait on you; C is stuck; E has gone quiet; D is running." */
export function milestoneSentence(done: number, total: number, waiting: string[], running: string[], stuck: string[] = [], quiet: string[] = [], starting = 0): string {
  if (total === 0) return i18nT('components.crewMode.conductor_mode_recap_empty')
  const parts = [i18nT('components.crewMode.conductor_mode_recap_head', { done, total })]
  if (waiting.length) parts.push(i18nT(waiting.length === 1 ? 'components.crewMode.conductor_mode_recap_wait_one' : 'components.crewMode.conductor_mode_recap_wait', { names: joinNames(waiting) }))
  if (stuck.length) parts.push(i18nT(stuck.length === 1 ? 'components.crewMode.conductor_mode_recap_stuck_one' : 'components.crewMode.conductor_mode_recap_stuck_many', { names: joinNames(stuck) }))
  if (quiet.length) parts.push(i18nT(quiet.length === 1 ? 'components.crewMode.conductor_mode_recap_gone_quiet_one' : 'components.crewMode.conductor_mode_recap_gone_quiet_many', { names: joinNames(quiet) }))
  // Running milestones are listed right above the Recap, so it counts them, never repeats their titles.
  if (running.length) parts.push(i18nT('components.crewMode.conductor_mode_row_count_running', { count: running.length }))
  if (starting > 0) parts.push(waitingCount(starting))
  return `${parts.join('; ')}.`
}

/** One member in the Workers tree, with what its subtree holds: the members
 *  waiting on an approval (`needsYou`), running (`running`) and whose last turn
 *  got no reply (`interrupted`, the List's own group) below it, its size
 *  counting itself, and whether all of it is finished. */
export interface CrewTreeNode {
  w: CrewWorker
  depth: number
  kids: CrewTreeNode[]
  needsYou: number
  running: number
  interrupted: number
  size: number
  allDone: boolean
}

/** The crew as ONE tree, finished and unfinished members together, each lead
 *  followed by its own crew in the given order. A member whose lead is not in
 *  the list is a top-level row, never indented under nothing. Cycle safe: a
 *  member only reachable through a cycle starts a tree of its own.
 *  `sort` orders every set of siblings by creation time (`default` keeps the
 *  list's order); a member with no creation time follows the ones that have one. */
export function crewTree(workers: readonly CrewWorker[], root: string, sort: CrewWorkerSort = 'default'): CrewTreeNode[] {
  if (sort !== 'default') {
    const sign = sort === 'newest' ? -1 : 1
    // Array#sort is stable: equal and unknown times keep the list's order.
    workers = [...workers].sort((a, b) => {
      const x = a.created_at || 0, y = b.created_at || 0
      if (!x || !y) return x ? -1 : y ? 1 : 0
      return sign * (x - y)
    })
  }
  const keys = new Set(workers.map(w => w.key))
  const kids = new Map<string, CrewWorker[]>()
  const tops: CrewWorker[] = []
  for (const w of workers) {
    const by = crewSubDispatcher(w, root)
    if (by && keys.has(by)) {
      const list = kids.get(by)
      if (list) list.push(w)
      else kids.set(by, [w])
    } else tops.push(w)
  }
  const seen = new Set<string>()
  const build = (w: CrewWorker, depth: number): CrewTreeNode => {
    seen.add(w.key)
    const below: CrewTreeNode[] = []
    for (const k of kids.get(w.key) ?? []) if (!seen.has(k.key)) below.push(build(k, depth + 1))
    let needsYou = 0, running = 0, interrupted = 0, size = 1, allDone = crewWorkerGroup(w) === 'done'
    for (const c of below) {
      const g = crewWorkerGroup(c.w)
      needsYou += c.needsYou + (g === 'approval' ? 1 : 0)
      running += c.running + (g === 'working' ? 1 : 0)
      interrupted += c.interrupted + (g === 'interrupted' ? 1 : 0)
      size += c.size
      allDone = allDone && c.allDone
    }
    return { w, depth, kids: below, needsYou, running, interrupted, size, allDone }
  }
  const out: CrewTreeNode[] = []
  for (const w of tops) if (!seen.has(w.key)) out.push(build(w, 0))
  for (const w of workers) if (!seen.has(w.key)) out.push(build(w, 0))
  return out
}

/** The rows on screen: every node whose ancestors are all open, in tree order. */
export function visibleCrewRows(nodes: readonly CrewTreeNode[], isOpen: (n: CrewTreeNode) => boolean): CrewTreeNode[] {
  const out: CrewTreeNode[] = []
  const walk = (n: CrewTreeNode) => { out.push(n); if (n.kids.length && isOpen(n)) n.kids.forEach(walk) }
  nodes.forEach(walk)
  return out
}

/** The keys on the path down to `key` (its ancestors), so the row on screen
 *  is never folded out of sight. Empty when `key` is not in the tree. */
export function crewAncestors(nodes: readonly CrewTreeNode[], key: string | null): Set<string> {
  const path: string[] = []
  const find = (n: CrewTreeNode): boolean => {
    if (n.w.key === key) return true
    path.push(n.w.key)
    if (n.kids.some(find)) return true
    path.pop()
    return false
  }
  return key && nodes.some(find) ? new Set(path) : new Set()
}

/** Where the Workers tree's fold choices are kept: `{ key: open }` for the rows
 *  the person toggled. A row absent from it uses the default (top-level rows
 *  open, deeper ones folded). Its own key, never shared with the sidebar's. */
export const CREW_BOARD_EXPANDED_KEY = 'mc-crew-board-expanded'

/** Past this depth the rows stop stepping right and carry the level as `·N`, as the sidebar does. */
export const CREW_MAX_INDENT_DEPTH = 6

/** The stored fold choices, or none when the value is unusable. */
export function readCrewBoardExpanded(): Record<string, boolean> {
  try {
    const raw = safeGetItem(CREW_BOARD_EXPANDED_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    return Object.fromEntries(Object.entries(parsed).filter(([k, v]) => k !== '' && typeof v === 'boolean')) as Record<string, boolean>
  } catch {
    return {}
  }
}

/** Where the milestones the person hid from the Status list are kept:
 *  `{ root: [item_id, ...] }`, per browser. Only the list forgets them: the work
 *  ledger keeps every item, a closed one is never written again. */
export const CONDUCTOR_MILESTONES_REMOVED_KEY = 'mc-conductor-milestones-removed'

/** The stored hidden ids per root, or none when the value is unusable. */
export function readRemovedMilestones(): Record<string, string[]> {
  try {
    const raw = safeGetItem(CONDUCTOR_MILESTONES_REMOVED_KEY)
    if (!raw) return {}
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    return Object.fromEntries(Object.entries(parsed)
      .filter(([k, v]) => k !== '' && Array.isArray(v))
      .map(([k, v]) => [k, (v as unknown[]).filter((id): id is string => typeof id === 'string' && id !== '')]))
  } catch {
    return {}
  }
}

/** Only a milestone closed without being accepted can be hidden from the list. */
export function milestoneRemovable(item: WorkBoardItem): boolean {
  return item.terminal && item.state !== 'accepted'
}

/** A row's open state: the person's choice, else open at the top level or on
 *  the path to the member on screen (`onPath`). */
export function crewRowOpen(choices: Readonly<Record<string, boolean>>, n: CrewTreeNode, onPath = false): boolean {
  return choices[n.w.key] ?? (n.depth === 0 || onPath)
}

/** First sentence of a long text, for one-line headers. Remembered per text:
 *  the panel asks again for every board item on every live update, and a
 *  summary rarely changes. Dropped whole past `FIRST_SENTENCE_CACHE_MAX`. */
export function firstSentence(text: string): string {
  const key = text || ''
  const cached = firstSentenceCache.get(key)
  if (cached !== undefined) return cached
  const t = key.replace(/\s+/g, ' ').trim()
  const m = t.match(/^(.+?[.!?。！？])(\s|$)/)
  const sentence = m ? m[1] : t
  if (firstSentenceCache.size >= FIRST_SENTENCE_CACHE_MAX) firstSentenceCache.clear()
  firstSentenceCache.set(key, sentence)
  return sentence
}
const FIRST_SENTENCE_CACHE_MAX = 2000
const firstSentenceCache = new Map<string, string>()
registerModuleStateReset(() => firstSentenceCache.clear())

/** "Done when": ONE checkable sentence from the items' acceptance. A single
 *  machine-checkable kind (PRs merged, PR checks, files) names it, with the
 *  person's approval for the rest; anything else is the approval sentence. */
export function doneWhen(items: readonly WorkBoardItem[]): string {
  const count = new Map<string, number>()
  for (const i of items) {
    const k = String(i.acceptance?.kind || '')
    if (k) count.set(k, (count.get(k) ?? 0) + 1)
  }
  const checkable = [...count.keys()].filter(k => k === 'pr_merged' || k === 'pr_checks' || k === 'file')
  if (checkable.length !== 1) return i18nT('components.crewMode.conductor_mode_done_line_approval')
  const kind = checkable[0]
  const n = count.get(kind) ?? 0
  // "and you approve the rest" only while such an item is still open.
  const rest = items.some(i => String(i.acceptance?.kind || '') !== kind && i.state !== 'accepted' && !i.terminal)
  return i18nT(DONE_LINE_KEY[kind as keyof typeof DONE_LINE_KEY][rest ? 1 : 0], { count: n })
}

/** Full literal keys per acceptance kind: [alone, with "you approve the rest"]. */
const DONE_LINE_KEY = {
  pr_merged: ['components.crewMode.conductor_mode_done_line_merged', 'components.crewMode.conductor_mode_done_line_merged_rest'],
  pr_checks: ['components.crewMode.conductor_mode_done_line_green', 'components.crewMode.conductor_mode_done_line_green_rest'],
  file: ['components.crewMode.conductor_mode_done_line_files', 'components.crewMode.conductor_mode_done_line_files_rest'],
} as const

/** The goal in the user's own words: the ledger goal's first sentence with
 *  parentheticals removed, whole: the Overview wraps it, never cuts it. */
export function goalSentence(text: string): string {
  return firstSentence(text.replace(/\s*\([^)]*\)/g, '')).replace(/\s+([:,.;])/g, '$1').trim()
}

/** The goal's own "Done when ..." sentence and where it starts, or null. It ends at
 *  a sentence end, never inside a number ("0.63 s"), or where the Plan begins. */
export function goalDoneWhen(text: string): { at: number; what: string } | null {
  const m = text.match(/\bdone when:?\s*(.+?)(?:[.。](?=\s|$)|(?=\s*\b(?:plan|changed)\s*:)|$)/i)
  return m ? { at: m.index ?? 0, what: m[1].trim() } : null
}

/** Scope: a limits line, only when the goal states one ("Scope: ..." / "Limits: ..."). */
export function goalScope(text: string): string {
  const m = text.match(/\b(?:scope|limits?|constraints?)\s*:\s*([^.。\n]+)/i)
  return m ? m[1].trim() : ''
}

/** The goal text's latest re-plan: the last entry of its "Changed:" part, or null
 *  when the goal has none. An entry starts with its time ("10:20", "2026-11-14 10:20")
 *  at the start of the part, a line or after a ";"; with no time, the whole part.
 *  `at` is that time when the entry carries a date (optional seconds and fraction;
 *  a "Z", "+08:00" or "+0800" zone is honoured, none reads as local time), null for
 *  a bare time, no time, or a stamp not followed by a space or the end, so a zone
 *  it cannot read gives no age instead of a wrong one.
 *  shortcut: assumes entries are appended, newest last, as the conductor skill writes them. */
export function latestChange(text: string): { text: string; stamp: string; at: number | null } | null {
  const m = text.match(/\bchanged\s*:\s*([\s\S]+)$/i)
  if (!m) return null
  const part = m[1]
  let from = 0
  for (const t of part.matchAll(/(?:^|[;\n]\s*)((?:\d{4}-\d{2}-\d{2}[ T])?\d{1,2}:\d{2})/g)) from = (t.index ?? 0) + t[0].length - t[1].length
  const entry = part.slice(from).replace(/\s+/g, ' ').trim().replace(/[.。]$/, '')
  if (!entry) return null
  const s = entry.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})(?::(\d{2})(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?(?=\s|$)/)
  const zone = (s?.[6] ?? '').replace(/^([+-]\d{2})(\d{2})$/, '$1:$2')
  const at = s ? Date.parse(`${s[1]}T${s[2].padStart(2, '0')}:${s[3]}:${s[4] ?? '00'}${s[5] ?? ''}${zone}`) : NaN
  return { text: entry, stamp: s ? s[0] : '', at: Number.isFinite(at) ? at : null }
}

type MilestoneState = 'done' | 'not_done' | 'needs_you' | 'discussing' | 'running' | 'waiting' | 'quiet' | 'stuck' | 'next'

/** A report a worker said only a person can move (`reason` approval / needs_human). */
const PERSON_REASONS = new Set(['approval', 'needs_human'])

/** The item's last blocked / question report has its answer: for a question the
 *  board's own `outstanding` (a newer decision or person's steer), for a blocked
 *  report the conductor's `decide`, or a decision / steer after the newest report
 *  on the event tail, as `answered_since_report` reads it on the server. */
export function reportAnswered(item: WorkBoardItem): boolean {
  if (item.status === 'question') return !item.outstanding
  // Stamps may carry different offsets (a remote peer keeps its own), so they
  // are compared as instants; one that does not parse answers nothing.
  const reported = item.last_report_at ? Date.parse(item.last_report_at) : NaN
  const atOrAfterReport = (ts: string | null | undefined) => {
    const t = ts ? Date.parse(ts) : NaN
    return Number.isFinite(t) && (!item.last_report_at || (Number.isFinite(reported) && t >= reported))
  }
  if (atOrAfterReport(item.decided_at)) return true
  const events = item.events || []
  let last = -1
  events.forEach((e, n) => { if (e.kind === 'report') last = n })
  if (last >= 0) return events.slice(last + 1).some(e => e.kind === 'decision' || e.kind === 'steer')
  return events.some(e => (e.kind === 'decision' || e.kind === 'steer') && atOrAfterReport(e.ts))
}

export function milestoneState(item: WorkBoardItem, waiting: boolean): MilestoneState {
  // A closed item is finished whatever its last report said: done when
  // accepted, not done when rejected or abandoned. Then the person; then a
  // session working again reads as running even after an earlier "done"
  // report. A report counts only until the conductor decides on it
  // (`decided_at` at or after the report hands it back).
  // A comment on a doc an accepted milestone made wakes its session again; while
  // that session works or waits on an approval, the row says so instead of done.
  if (item.state === 'accepted') return waiting ? 'needs_you' : item.alive === 'running' ? 'running' : 'done'
  if (item.terminal) return 'not_done'
  const open = item.status === 'progress' || item.status === 'blocked' || item.status === 'question'
  // Needs you only when the person must act: a pending approval of the item's
  // member (`waiting`), or an unanswered blocked / question report whose reason
  // names a person. The board's own `awaits_person` decides the report: it read
  // the answers, the worker's model turn and the conductor's current ask record (a
  // worker question the conductor has not relayed stays the conductor's), while its
  // `alive` also counts background work, which never answers the person. An older
  // board has no `awaits_person`, and its `alive` running was the model turn.
  const asksPerson = item.awaits_person ?? ((item.status === 'blocked' || item.status === 'question') && PERSON_REASONS.has(item.reason || '') && hasAsk(item) && !reportAnswered(item) && item.alive !== 'running')
  if (waiting || asksPerson) return 'needs_you'
  // A discussion its worker hosts, while that worker is still there and not
  // quiet (the goal-board template's rule); a stalled host falls through below.
  if (discussionOf(item) && item.alive !== 'closed' && !item.orphaned && !item.stale) return 'discussing'
  if (item.alive === 'running') return 'running'
  // Stuck only when nothing is left to move it: its session closed on an open
  // report, or the board is orphaned (no main chat reads its reports). A done
  // report or an unstarted item keeps its own state even on an orphaned board.
  if (open && (item.alive === 'closed' || item.orphaned)) return 'stuck'
  // Quiet: the board's `stale` flag with the chat still there. Its worker is
  // idle with no loop to wake it and the next move is its own, so it stays
  // visible, but calmer than stuck: the chat can still be resumed. An item
  // with no report yet stays Not started (it may have no worker bound at all),
  // and raises only the quiet pulse below.
  if (open && item.stale) return 'quiet'
  // Idle, but its own loop will wake it (waiting on CI, the server's `looping`):
  // the flow still runs. A report the conductor still owes an answer stays waiting.
  if (open && item.looping === true && item.alive === 'idle' && !onConductor(item)) return 'running'
  // An idle session after progress, or a question / blocked report the
  // conductor still owns, is waiting, as the List shows it.
  if (open) return 'waiting'
  if (item.status === 'done') return 'done'
  return 'next'
}

/** The conductor still owes this item an answer: an open question, or a blocked report it has not decided on. */
function onConductor(item: WorkBoardItem): boolean {
  return (item.status === 'blocked' || item.status === 'question') && !reportAnswered(item)
}

/** The discussion an open item's worker hosts, or null: the one its last
 *  report carried, which the next report replaces. */
export function discussionOf(item: WorkBoardItem): WorkDiscussion | null {
  const d = item.discussion
  return item.state === 'open' && d && typeof d === 'object' && typeof d.phase === 'string' && d.phase ? d : null
}

/** The talk is live: still talking or checking, and its host's turn runs it. A
 *  discussing row is already open, not stale and its worker still there. */
export function talkLive(item: WorkBoardItem, d: WorkDiscussion): boolean {
  return (d.phase === 'talking' || d.phase === 'checking') && item.alive === 'running'
}

type TalkRound = { round: number; lines: [string, string][] }

/** The rounds a report carried, oldest first, each with its non-empty lines. An
 *  older report has none, and the panel then shows its latest lines instead. */
function talkRounds(d: WorkDiscussion): TalkRound[] {
  const raw = Array.isArray(d.rounds) ? d.rounds : []
  return raw
    .filter(r => r && typeof r === 'object' && Number.isFinite(Number(r.round)))
    .map(r => ({
      round: Number(r.round),
      lines: (Array.isArray(r.lines) ? r.lines : [])
        .filter(l => l && typeof l === 'object')
        .map(l => [String(l.who || ''), String(l.text || '')] as [string, string])
        .filter(([who, text]) => who || text),
    }))
    .filter(r => r.lines.length)
    .sort((a, b) => a.round - b.round)
}

function minutesBetween(a: string | null | undefined, b: string | number | null | undefined): number {
  const ta = a ? Date.parse(a) : NaN
  const tb = typeof b === 'number' ? b : b ? Date.parse(b) : NaN
  return Number.isFinite(ta) && Number.isFinite(tb) ? Math.max(0, Math.round((tb - ta) / 60000)) : NaN
}

/** A board stamp as epoch ms; an empty or unparseable one reads as the oldest. */
function stampMs(stamp: string | null | undefined): number {
  const t = stamp ? Date.parse(stamp) : NaN
  return Number.isFinite(t) ? t : 0
}

/**
 * Board items in dispatch order, oldest first, by the instant of `created_at`.
 * Parsed, because the ledger writes stamps in the writing host's own offset, and
 * two offsets order wrongly as text (10:00+02:00 is before 09:30+00:00).
 */
export function milestonesByDispatch(items: readonly WorkBoardItem[]): WorkBoardItem[] {
  return [...items].sort((a, b) => stampMs(a.created_at) - stampMs(b.created_at))
}

/**
 * The Milestones list's sort, in menu order. `auto` keeps open milestones in
 * dispatch order (the plan's order) and lists done and dropped ones by when
 * they finished, newest first. "Updated" is a milestone's latest stamp: its
 * close, else its last report, else its dispatch.
 */
export type MilestoneSort = 'auto' | 'started-asc' | 'started-desc' | 'updated-desc' | 'updated-asc' | 'name-asc' | 'name-desc'
export const MILESTONE_SORTS: readonly MilestoneSort[] = ['auto', 'started-asc', 'started-desc', 'updated-desc', 'updated-asc', 'name-asc', 'name-desc']

/** Catalog key per sort option, the label the sort menu shows for it. */
export const MILESTONE_SORT_LABEL_KEY: Record<MilestoneSort, string> = {
  auto: 'components.crewMode.conductor_mode_ms_sort_auto',
  'started-asc': 'components.crewMode.conductor_mode_ms_sort_started_oldest',
  'started-desc': 'components.crewMode.conductor_mode_ms_sort_started_newest',
  'updated-desc': 'components.crewMode.conductor_mode_ms_sort_updated_newest',
  'updated-asc': 'components.crewMode.conductor_mode_ms_sort_updated_oldest',
  'name-asc': 'components.crewMode.conductor_mode_ms_sort_name_asc',
  'name-desc': 'components.crewMode.conductor_mode_ms_sort_name_desc',
}

/** Where the chosen sort is kept: one choice per browser, like the session sort. */
export const CONDUCTOR_MILESTONES_SORT_KEY = 'mc-conductor-milestones-sort'

export function readMilestoneSort(): MilestoneSort {
  const raw = safeGetItem(CONDUCTOR_MILESTONES_SORT_KEY)
  return (MILESTONE_SORTS as readonly string[]).includes(raw || '') ? raw as MilestoneSort : 'auto'
}

const updatedMs = (item: WorkBoardItem) => stampMs(item.closed_at || item.last_report_at || item.created_at)

/**
 * One group of milestone rows (`open`, or a `closed` fold) in the chosen sort.
 * Every order is computed here, so a caller may pass rows in any order; the sort
 * is stable, so ties keep the order they arrived in.
 */
export function sortMilestones<T extends { item: WorkBoardItem }>(rows: readonly T[], sort: MilestoneSort, group: 'open' | 'closed'): T[] {
  const key = sort === 'auto' ? (group === 'open' ? 'started-asc' : 'updated-desc') : sort
  const by = (cmp: (a: WorkBoardItem, b: WorkBoardItem) => number) => [...rows].sort((a, b) => cmp(a.item, b.item))
  switch (key) {
    case 'started-asc': return by((a, b) => stampMs(a.created_at) - stampMs(b.created_at))
    case 'started-desc': return by((a, b) => stampMs(b.created_at) - stampMs(a.created_at))
    case 'updated-desc': return by((a, b) => updatedMs(b) - updatedMs(a))
    case 'updated-asc': return by((a, b) => updatedMs(a) - updatedMs(b))
    case 'name-asc': return by((a, b) => compareText(a.title, b.title))
    case 'name-desc': return by((a, b) => compareText(b.title, a.title))
  }
}

/**
 * The rows whose title, summary or pull request number holds `query`, in their
 * given order. "#62" and "62" both find PR 62. A blank query matches every row.
 */
export function searchMilestones<T extends { item: WorkBoardItem }>(rows: readonly T[], query: string): T[] {
  const q = foldForSearch(query.trim())
  if (!q) return [...rows]
  // A query of digits also matches the PR number: anywhere in it, or from its
  // first digit when the query starts with "#" ("#12" finds PR 12 and 120, not 112).
  const digits = q.replace(/^#/, '')
  const prQuery = /^\d+$/.test(digits) ? digits : ''
  const anchored = digits !== q
  const prMatches = (pr: number) => (anchored ? String(pr).startsWith(prQuery) : String(pr).includes(prQuery))
  return rows.filter(({ item }) => foldForSearch(`${item.title}\n${item.summary || ''}`).includes(q)
    || (prQuery !== '' && item.pr != null && prMatches(item.pr)))
}

/** Where a root's milestone query is kept for this tab, as the Workers query is. */
export const milestoneQueryKey = (root: string) => `mc-conductor-milestones-search:${root}`


const STATE_ICON: Record<MilestoneState, JSX.Element> = {
  done: <span className="w-5 h-5 rounded-full grid place-items-center bg-[color-mix(in_srgb,var(--ok)_18%,transparent)] crew-tone-ok"><Check size={12} strokeWidth={3} /></span>,
  // Closed without being accepted: finished, so calm, but never the done check.
  not_done: <span className="w-5 h-5 rounded-full grid place-items-center bg-[color-mix(in_srgb,var(--muted)_18%,transparent)] text-muted"><X size={12} strokeWidth={2.5} /></span>,
  needs_you: <span className="w-5 h-5 rounded-full grid place-items-center bg-[color-mix(in_srgb,var(--warn)_20%,transparent)] crew-tone-warn"><AlertTriangle size={11} strokeWidth={2.5} /></span>,
  running: <span className="w-5 h-5 rounded-full grid place-items-center bg-[color-mix(in_srgb,var(--aim)_18%,transparent)] conductor-mode-accent"><Loader size={12} className="motion-safe:animate-spin" /></span>,
  discussing: <span className="w-5 h-5 rounded-full grid place-items-center bg-[color-mix(in_srgb,var(--aim)_18%,transparent)] conductor-mode-accent"><MessageSquare size={11} strokeWidth={2.5} /></span>,
  waiting: <span className="block w-5 h-5 rounded-full border-[1.5px] border-[color-mix(in_srgb,var(--muted)_70%,transparent)]" />,
  // Quiet and stuck are the conductor's to pick up, so they are muted: only
  // needs_you takes the warm colour.
  quiet: <span className="w-5 h-5 rounded-full grid place-items-center bg-[color-mix(in_srgb,var(--muted)_18%,transparent)] text-muted"><Pause size={11} strokeWidth={2.5} /></span>,
  stuck: <span className="w-5 h-5 rounded-full grid place-items-center bg-[color-mix(in_srgb,var(--muted)_18%,transparent)] text-muted"><AlertTriangle size={11} strokeWidth={2.5} /></span>,
  next: <span className="block w-5 h-5 rounded-full border-[1.5px] border-dashed border-[color-mix(in_srgb,var(--muted)_70%,transparent)]" />,
}

/** A text that wraps, a long word (a SHA, a path) included, instead of being cut. */
const WRAP = 'min-w-0 [overflow-wrap:anywhere]'

/** The Milestones heading's sort menu, the session list's Sort by rows in a smaller trigger.
 *  `pushRight` when no pulse sits before it to take the heading's free space. */
function MilestoneSortMenu({ sort, onChange, pushRight }: { sort: MilestoneSort; onChange: (sort: MilestoneSort) => void; pushRight: boolean }) {
  const label = i18nT('components.crewMode.conductor_mode_ms_sort_label')
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <IconButton aria-label={label} title={`${label}: ${i18nT(MILESTONE_SORT_LABEL_KEY[sort])}`} data-testid="conductor-mode-milestones-sort" data-sort={sort}
          variant={sort === 'auto' ? 'default' : 'active'}
          className={`${pushRight ? 'ml-auto ' : ''}shrink-0 inline-grid place-items-center w-6 h-6 p-0 rounded-md${sort === 'auto' ? '' : ' conductor-mode-accent'}`}>
          <ArrowUpDown size={13} aria-hidden="true" />
        </IconButton>
      </DropdownMenuTrigger>
      <FilterMenuContent align="end">
        <FilterMenuLabel>{label}</FilterMenuLabel>
        {/* `onSelect` per item, as the session list's menu does, so a re-pick still lands. */}
        <DropdownMenuRadioGroup value={sort}>
          {MILESTONE_SORTS.map(s => (
            <DropdownMenuRadioItem key={s} value={s} onSelect={() => onChange(s)} data-testid={`conductor-mode-milestones-sort-${s}`}>
              <span className="flex-1">{i18nT(MILESTONE_SORT_LABEL_KEY[s])}</span>
              {sort === s && <Check size={14} className="text-accent shrink-0" aria-hidden="true" />}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </FilterMenuContent>
    </DropdownMenu>
  )
}

function MilestoneRow({ item, state, waitingOn, startWait, interrupted, now, onOpen, onRemove }: { item: WorkBoardItem; state: MilestoneState; waitingOn: string
  /** What its worker's turn waits for before it starts (`start_wait`). */
  startWait?: string
  /** The key of the item's member when its last turn got no reply. */
  interrupted?: string; now: number; onOpen?: () => void; onRemove?: () => void }) {
  let sub: JSX.Element | string = ''
  const talk = state === 'discussing' ? discussionOf(item) : null
  if (interrupted && (state === 'waiting' || state === 'quiet' || state === 'next')) {
    // Its member's last turn got no reply (the List's Turn interrupted group): an
    // idle row says so, what moves it and the PR it named, ahead of the worker's
    // own last words. The words wrap (a locale's longer line in a narrow panel);
    // only the PR number never shrinks, as on a quiet row.
    const said = firstSentence(item.summary)
    sub = <>
      <span className={WRAP} data-testid="conductor-mode-interrupted"><InterruptedMark worker={interrupted} /></span>
      {item.pr != null && <span className="shrink-0">{i18nT('components.crewMode.conductor_mode_ms_pr', { n: item.pr })}</span>}
      {said && <span className={WRAP} title={said}>· {said}</span>}
    </>
  } else if (talk) {
    const mins = Number(talk.minutes) || 0
    const live = talkLive(item, talk)
    const text = [
      i18nT(talk.phase === 'done' ? 'components.crewMode.conductor_mode_ms_talk_done' : 'components.crewMode.conductor_mode_ms_discussing'),
      i18nT('components.crewMode.conductor_mode_ms_discussing_round', { round: Number(talk.round) || 0 }),
      ...(mins > 0 ? [fmtMinutes(mins)] : []),
    ].join(' · ')
    sub = <>
      {/* Live only while its host's turn runs the talk: a done, idle or stale one shows no dot. */}
      {live && <span role="img" aria-label={i18nT('components.crewMode.conductor_mode_ms_talk_live')} title={i18nT('components.crewMode.conductor_mode_ms_talk_live')} className="shrink-0 self-center inline-block w-2 h-2 rounded-full bg-[var(--aim)] motion-safe:animate-pulse" data-testid="conductor-mode-talk-live" />}
      <span className={WRAP} title={text} data-testid="conductor-mode-discussing">{text}</span>
    </>
  } else if (state === 'done') {
    const link = artifactEntries(item).find(([, v]) => /^https?:\/\//.test(v))
    sub = <>
      <span className={WRAP}>{firstSentence(item.summary)}</span>
      {item.pr != null && <span className="shrink-0 conductor-mode-accent">{i18nT('components.crewMode.conductor_mode_ms_pr', { n: item.pr })}</span>}
      {link && <a className="shrink-0 conductor-mode-accent hover:underline" href={link[1]} target="_blank" rel="noreferrer">· {link[0]}</a>}
    </>
  } else if (state === 'not_done') {
    const text = i18nT(item.state === 'rejected' ? 'components.crewMode.conductor_mode_ms_not_done_rejected' : 'components.crewMode.conductor_mode_ms_not_done_abandoned')
    sub = <span className={WRAP} title={firstSentence(item.summary) || text}>{text}</span>
  } else if (state === 'stuck' || (state === 'waiting' && onConductor(item))) {
    // Who acts next, not the worker's own words: a stuck row says why and how to
    // restart it, and a row the conductor owns says the main chat is on it.
    const said = firstSentence(item.summary)
    const text = i18nT(state === 'waiting' ? 'components.crewMode.conductor_mode_ms_main_chat_answering'
      : item.alive === 'closed' ? 'components.crewMode.conductor_mode_ms_stuck_chat_closed' : 'components.crewMode.conductor_mode_ms_stuck_unread')
    sub = <span className={WRAP} title={said || text}>{text}</span>
  } else if (state === 'quiet') {
    // Why it is quiet and the PR it named on one line, the worker's own last
    // words on the next, so a narrow panel keeps both: the PR number never
    // shrinks, the reason and the words wrap.
    const said = firstSentence(item.summary)
    const why = i18nT('components.crewMode.conductor_mode_ms_quiet')
    sub = <span className="flex flex-col min-w-0 w-full">
      <span className="flex flex-wrap items-baseline gap-x-1 min-w-0">
        <span className={WRAP} title={why} data-testid="conductor-mode-quiet-reason">{why}</span>
        {item.pr != null && <span className="shrink-0">{i18nT('components.crewMode.conductor_mode_ms_pr', { n: item.pr })}</span>}
      </span>
      {said && <span className={WRAP} title={said} data-testid="conductor-mode-quiet-said">{said}</span>}
    </span>
  } else if (startWait) {
    sub = <span className={WRAP} data-testid="conductor-mode-milestone-start-wait">{startWaitText(startWait)}</span>
  } else if (state === 'waiting') {
    // What it waits on, only as far as the board knows: the PR it reported, then
    // the worker's own words; with neither, a calm "no reason given".
    const said = firstSentence(item.summary)
    const head = item.pr != null ? i18nT('components.crewMode.conductor_mode_ms_waiting_pr', { n: item.pr })
      : said ? i18nT('commandCenter.worker_group_waiting') : i18nT('components.crewMode.conductor_mode_ms_waiting_no_reason')
    sub = <>
      <span className="shrink-0">{head}</span>
      {said && <span className={WRAP} title={said}>· {said}</span>}
    </>
  } else {
    // A worker idle inside its own loop reads one way, typed: "In progress · PR #N".
    const text = state === 'needs_you' ? waitingOn
      : state === 'running' && item.alive !== 'running' && item.pr != null ? `${i18nT('components.crewMode.conductor_mode_ms_running')} ${i18nT('components.crewMode.conductor_mode_ms_pr', { n: item.pr })}`
      // An accepted milestone's summary is its done report, so a woken one says only Running.
      : state === 'running' && item.state === 'accepted' ? i18nT('components.crewMode.conductor_mode_ms_running')
      : state === 'running' ? (firstSentence(item.summary) || i18nT('components.crewMode.conductor_mode_ms_running'))
        : i18nT('components.crewMode.conductor_mode_ms_not_started')
    sub = <span className={WRAP} title={text}>{text}</span>
  }
  // The time since its last report, a running turn's too (the spinner says it runs).
  const right = state === 'next' ? i18nT('components.crewMode.conductor_mode_ms_next')
    : state === 'done' || state === 'not_done' ? fmtMinutes(minutesBetween(item.created_at, item.closed_at || item.last_report_at))
      : fmtMinutes(minutesBetween(item.last_report_at || item.created_at, now))
  return (
    <li className="flex items-start gap-2.5 py-1.5" data-testid="conductor-mode-milestone" data-state={state}>
      <span className="mt-0.5 shrink-0">{STATE_ICON[state]}</span>
      <div className="flex-1 min-w-0">
        {/* A milestone with a crew member opens it, so a blocked one is one click from where it is decided. */}
        {onOpen
          ? <button type="button" onClick={onOpen} data-testid="conductor-mode-milestone-open" className={`block max-w-full text-left text-[13px] font-medium [overflow-wrap:anywhere] hover:underline ${state === 'next' ? 'text-muted' : 'text-text'}`}>{item.title}</button>
          : <span className={`block text-[13px] font-medium [overflow-wrap:anywhere] ${state === 'next' ? 'text-muted' : 'text-text'}`}>{item.title}</span>}
        <ItemGuidanceChip guidance={item.guidance} />
        <span className={`flex flex-wrap items-baseline gap-x-1 min-w-0 text-[12px] ${state === 'needs_you' ? 'crew-tone-warn' : 'text-muted'}`}>{sub}</span>
        {talk && <DiscussionDetail id={item.item_id} d={talk} />}
      </div>
      <span className={`shrink-0 text-[11px] tabular-nums mt-0.5 ${state === 'running' ? 'conductor-mode-accent font-medium' : 'text-muted'}`}>{right}</span>
      {/* A milestone that was not done can be hidden from the list; the ledger keeps it.
          The visible word says it only hides, so it never reads as a delete. */}
      {onRemove && (
        <button type="button" onClick={onRemove} data-testid="conductor-mode-milestone-remove"
          aria-label={i18nT('components.crewMode.conductor_mode_ms_hide_hint', { t: clip(item.title, 70) })} title={i18nT('components.crewMode.conductor_mode_ms_hide_hint', { t: clip(item.title, 70) })}
          className="shrink-0 inline-flex items-center gap-1 h-6 px-1.5 -my-0.5 rounded-md text-[11px] text-muted hover:text-text hover:bg-bg-hover">
          <EyeOff size={12} aria-hidden="true" />{i18nT('components.crewMode.conductor_mode_ms_hide')}
        </button>
      )}
    </li>
  )
}

/** One titled list in the discussion panel. A row is text, or [bold, rest]. */
function TalkSection({ label, rows }: { label: string; rows: (string | [string, string])[] }) {
  const shown = rows.filter(r => (Array.isArray(r) ? r[0] || r[1] : r))
  if (!shown.length) return null
  return (
    <div className="mt-1.5 first:mt-0">
      <div className="text-[10.5px] font-semibold text-muted">{label}</div>
      <ul className="list-disc pl-4 text-text">
        {shown.map((r, n) => <li key={n} className={WRAP}>{Array.isArray(r)
          ? <>{r[0] && <b className="font-semibold">{r[0]}</b>}{r[0] && r[1] ? ': ' : ''}{r[1]}</>
          : r}</li>)}
      </ul>
    </div>
  )
}

/** The talk round by round, in place: each round's one short line a participant. */
function TalkRounds({ rounds }: { rounds: TalkRound[] }) {
  return (
    <div className="mt-1.5 first:mt-0" data-testid="conductor-mode-talk-rounds">
      <div className="text-[10.5px] font-semibold text-muted">{i18nT('components.crewMode.conductor_mode_talk_rounds')}</div>
      <ol className="text-text">
        {rounds.map(r => (
          <li key={r.round} className="mt-1 first:mt-0.5" data-testid="conductor-mode-talk-round">
            <div className="text-[11px] font-medium text-muted">{i18nT('components.crewMode.conductor_mode_ms_discussing_round', { round: r.round })}</div>
            <ul className="pl-2.5 border-l border-[color-mix(in_srgb,var(--muted)_35%,transparent)]">
              {r.lines.map(([who, text], n) => <li key={n} className={WRAP}>{who && <b className="font-semibold">{who}</b>}{who && text ? ': ' : ''}{text}</li>)}
            </ul>
          </li>
        ))}
      </ol>
    </div>
  )
}

/** The discussing row's counts and, behind a toggle, what the discussion holds:
 *  direction, agreed, disputed with each side, being checked, and the talk round by
 *  round (an older report's latest lines instead). It opens in place: no new page.
 *  A question for the person is the Needs your input card's, not this. */
function DiscussionDetail({ id, d }: { id: string; d: WorkDiscussion }) {
  const [open, setOpen] = useState(false)
  const list = <T,>(v: T[] | undefined): T[] => (Array.isArray(v) ? v : [])
  const agreed = list(d.agreed).filter(x => typeof x === 'string')
  const checking = list(d.checking).filter(x => typeof x === 'string')
  const disputed = list(d.disputed).filter(x => x && typeof x === 'object')
  const recent = list(d.recent).filter(x => x && typeof x === 'object')
  const rounds = talkRounds(d)
  const panelId = `conductor-mode-talk-${id.replace(/[^A-Za-z0-9_-]/g, '_')}`
  return (
    <div className="text-[12px]" data-testid="conductor-mode-talk">
      <div className="text-muted" data-testid="conductor-mode-talk-counts">{i18nT('components.crewMode.conductor_mode_talk_counts', { agreed: agreed.length, disputed: disputed.length, checking: checking.length })}</div>
      <button type="button" className="mt-0.5 text-[11px] conductor-mode-accent hover:underline" aria-expanded={open} aria-controls={panelId} onClick={() => setOpen(v => !v)} data-testid="conductor-mode-talk-toggle">
        {i18nT(open ? 'components.crewMode.conductor_mode_talk_hide' : 'components.crewMode.conductor_mode_talk_show')}
      </button>
      <div id={panelId} hidden={!open} className="mt-1 rounded border-l-2 border-[var(--aim)] bg-bg-hover/40 px-2 py-1.5" data-testid="conductor-mode-talk-panel">
        <TalkSection label={i18nT('components.crewMode.conductor_mode_talk_direction')} rows={typeof d.direction === 'string' && d.direction ? [d.direction] : []} />
        <TalkSection label={i18nT('components.crewMode.conductor_mode_talk_agreed')} rows={agreed} />
        <TalkSection label={i18nT('components.crewMode.conductor_mode_talk_disputed')} rows={disputed.map(x => [String(x.point || ''), String(x.sides || '')] as [string, string])} />
        <TalkSection label={i18nT('components.crewMode.conductor_mode_talk_checking')} rows={checking} />
        {rounds.length
          ? <TalkRounds rounds={rounds} />
          : <TalkSection label={i18nT('components.crewMode.conductor_mode_talk_recent')} rows={recent.map(x => [String(x.who || ''), String(x.text || '')] as [string, string])} />}
      </div>
    </div>
  )
}

const RUN_ICON: Record<ConductorModeRunState, JSX.Element> = {
  paused: <Pause size={12} aria-hidden="true" className="shrink-0 crew-tone-paused" />,
  waiting: <AlertTriangle size={12} aria-hidden="true" className="shrink-0 crew-tone-warn" />,
  working: <Loader size={12} aria-hidden="true" className="shrink-0 conductor-mode-accent motion-safe:animate-spin" />,
  done: <Check size={12} strokeWidth={3} aria-hidden="true" className="shrink-0 crew-tone-ok" />,
  // A stop sign, never a hollow square that reads as a checkbox.
  stopped: <CircleStop size={12} aria-hidden="true" className="shrink-0 text-muted" />,
}

const RUN_WORD: Record<ConductorModeRunState, string> = {
  paused: 'components.crewMode.conductor_mode_paused',
  waiting: 'components.crewMode.conductor_mode_run_waiting',
  working: 'components.crewMode.conductor_mode_run_working',
  done: 'components.crewMode.conductor_mode_run_done',
  stopped: 'components.crewMode.conductor_mode_run_stopped',
}

/** The run's state in one line at the top of Overview: the word, then for a
 *  settled run one plain sentence with no numbers. The way back to the main chat
 *  is the panel's own Back row. No line says a final report exists: a stop at a
 *  limit or by a person sends none, and the board cannot tell. */
function RunLine({ state, run }: { state: ConductorModeRunState; run: ConductorModeRun | undefined }) {
  const detail = state === 'done'
    ? [i18nT((run?.not_done ?? 0) > 0 ? 'components.crewMode.conductor_mode_run_done_some' : 'components.crewMode.conductor_mode_run_done_all')]
    : state === 'stopped'
      ? [i18nT(run?.at_limit ? 'components.crewMode.conductor_mode_run_stopped_limit' : 'components.crewMode.conductor_mode_run_stopped_detail'), i18nT('components.crewMode.conductor_mode_run_continue')]
      : []
  return (
    <div className="space-y-0.5" data-testid="conductor-mode-run" data-state={state}>
      {/* Done with milestones not done keeps the check but not its green: the run ended, not everything landed. */}
      <p className="flex items-center gap-1.5 text-[13px] font-semibold text-text">{state === 'done' && (run?.not_done ?? 0) > 0
        ? <Check size={12} strokeWidth={3} aria-hidden="true" className="shrink-0 text-muted" /> : RUN_ICON[state]}{i18nT(RUN_WORD[state])}</p>
      {detail.length > 0 && <p className="text-[12px] text-text/85" data-testid="conductor-mode-run-detail">{detail.join(' ')}</p>}
    </div>
  )
}

/** One member card. A member with a crew of its own gets a chevron (`onToggle`;
 *  absent while a search unfolds everything); folded, the card carries its child
 *  count and its subtree's needs-you, running and turn-interrupted counts, the
 *  first two with the sidebar's glyphs.
 *  `gutter` keeps childless rows aligned beside rows that have a chevron.
 *  `pausedIn` (the paused root) marks a member Pause all stopped: its card shows
 *  "Paused" and its own Continue instead of the status dot. Under a Newest or
 *  Oldest `sort` the card's time is when the member started, the time the list is
 *  ordered by; otherwise, or with no creation time, its last activity. */
function MemberRow({ node, open, gutter, onToggle, onOpen, current, pausedIn, sort }: {
  node: CrewTreeNode; open: boolean; gutter: boolean; onToggle?: () => void
  /** Absent on a remote crew's row: its key names no session here to open. */
  onOpen?: () => void
  current: boolean; pausedIn?: string; sort: CrewWorkerSort
}) {
  const { w, depth } = node
  // `created_at` is epoch milliseconds; `fmtRelativeTime` reads a number as seconds.
  const started = sort !== 'default' && w.created_at ? fmtRelativeTime(w.created_at / 1000) : ''
  const time = started ? i18nT('commandCenter.worker_started_at', { time: started }) : w.last_activity && fmtRelativeTime(w.last_activity)
  const title = w.title || i18nT('commandCenter.worker_untitled')
  const indent = Math.min(depth, CREW_MAX_INDENT_DEPTH) * 16
  const done = crewWorkerGroup(w) === 'done'
  const kids = node.kids.length
  const folded = kids > 0 && !open
  const toggleLabel = i18nT(open ? 'pages.chatSidebar.collapse_sessions_this_one_opened' : 'pages.chatSidebar.expand_sessions_this_one_opened')
  return (
    <li data-testid="conductor-mode-member" data-depth={depth} data-done={done ? 'true' : undefined} data-paused={pausedIn ? 'true' : undefined} style={{ paddingLeft: indent }} className="relative flex items-start gap-0.5">
      {depth > 0 && <span aria-hidden="true" className="absolute top-0 bottom-0 border-l border-border" style={{ left: indent - 9 }} />}
      {kids > 0 && onToggle ? (
        <button type="button" onClick={onToggle} aria-expanded={open} aria-label={toggleLabel} title={toggleLabel} data-testid="conductor-mode-member-chevron"
          className="mt-2.5 w-4 h-4 shrink-0 rounded flex items-center justify-center text-muted hover:text-text">
          <ChevronRight size={12} aria-hidden="true" className={`shrink-0 transition-transform duration-200 ${open ? 'rotate-90' : ''}`} />
        </button>
      ) : gutter && <span aria-hidden="true" className="mt-2.5 w-4 h-4 shrink-0" />}
      <button type="button" onClick={onOpen} disabled={!onOpen} aria-current={current ? 'true' : undefined}
        className={`flex-1 min-w-0 text-left rounded-lg border px-3 py-2 text-sm transition-colors ${current ? 'crew-card' : onOpen ? 'border-border bg-bg-elevated/40 hover:bg-bg-hover' : 'border-border bg-bg-elevated/40 cursor-default'}`}>
        <span className="flex items-center gap-2 min-w-0">
          <span className={`font-medium truncate ${done ? 'text-muted' : 'text-text'}`} data-testid="conductor-mode-member-title">{title}</span>
          <span className="ml-auto flex items-center gap-1.5 shrink-0 text-[11px]">
            {depth > CREW_MAX_INDENT_DEPTH && (
              <span className="text-muted tabular-nums" title={i18nT('pages.chatSidebar.nesting_depth', { depth })} data-testid="conductor-mode-member-depth">&middot;{depth}</span>
            )}
            {kids > 0 && (
              <span className="text-muted tabular-nums" role="img" aria-label={i18nT('pages.chatSidebar.opened_sessions_count', { count: kids })}
                title={i18nT('pages.chatSidebar.opened_sessions_count', { count: kids })} data-testid="conductor-mode-member-kids">{kids}</span>
            )}
            {folded && node.needsYou > 0 && (
              <span className="inline-flex items-center gap-0.5 px-1 rounded bg-accent-subtle text-accent tabular-nums"
                title={i18nT('components.crewMode.conductor_mode_needs_you')} data-testid="conductor-mode-member-needs-you">
                <MessageCircleQuestionMark size={10} className="lucide-inline shrink-0" aria-hidden />{node.needsYou}
              </span>
            )}
            {folded && node.running > 0 && (
              <span className="inline-flex items-center gap-0.5 px-1 rounded bg-bg-hover text-muted tabular-nums"
                title={i18nT('pages.chatSidebar.running_session', { count: node.running })} data-testid="conductor-mode-member-running">
                <Loader2 size={10} className="lucide-inline shrink-0 motion-safe:animate-spin" aria-hidden />{node.running}
              </span>
            )}
            {folded && node.interrupted > 0 && (
              <span className="inline-flex items-center gap-0.5 px-1 rounded bg-bg-hover text-muted tabular-nums"
                title={i18nT('pages.chat.recoveryCard.turn_interrupted')} data-testid="conductor-mode-member-interrupted">
                <AlertTriangle size={10} className="lucide-inline shrink-0" aria-hidden />{node.interrupted}
              </span>
            )}
            {!pausedIn && <CrewStatusDot group={crewWorkerGroup(w)} />}
          </span>
        </span>
        {w.summary && <span className="block text-[12px] text-text/80 truncate mt-0.5">{w.summary}</span>}
        {!pausedIn && w.start_wait && <span className="block text-[12px] text-muted truncate mt-0.5" data-testid="conductor-mode-member-start-wait">{startWaitText(w.start_wait)}</span>}
        <span className="block text-[11px] text-muted truncate mt-0.5">
          <span data-testid="conductor-mode-member-location">{w.remote_crew || i18nT('sessionEnvironments.picker.thisMachine')}</span>
          {time && <> &middot; {time}</>}
        </span>
      </button>
      {pausedIn && <span className="pt-2 pl-1 shrink-0"><CrewMemberContinue root={pausedIn} worker={w.key} /></span>}
    </li>
  )
}

/** A Board row's mark for a member whose last turn got no reply (the List's
 *  `interrupted` group): the sidebar's interrupted line for the member's own
 *  slot row (`useInterruptedRowLabel`: Turn interrupted, then what moves it,
 *  with no instruction where the composer offers no Resume). A member whose slot
 *  row the store does not hold gets the words alone. */
function InterruptedMark({ worker }: { worker: string }) {
  const slot = useAppSelector(s => s.dashboard.slots.find(x => x.key === worker))
  return slot ? <SlotInterruptedLabel slot={slot} /> : <>{i18nT('pages.chat.recoveryCard.turn_interrupted')}</>
}

function SlotInterruptedLabel({ slot }: { slot: Slot }) {
  return <>{useInterruptedRowLabel(slot)}</>
}

/** The open ledger items that wait on the PERSON: the board read's own
 *  `awaits_person`, which already needs the conductor's current ask record (a
 *  worker question the conductor has not relayed is the conductor's), the same test
 *  as the sidebar's count. Less an item whose tool approval already has its own
 *  card (`covered`). An item with no `ask` (an older gateway) is not listed: there
 *  is no question to show. Exported for tests. */
export function personAsks(items: readonly WorkBoardItem[], covered: ReadonlySet<string> = new Set()): WorkBoardItem[] {
  return items.filter(item => !!item.awaits_person && hasAsk(item) && !covered.has(item.item_id))
}

/** The conductor recorded a current ask for the person (the board sends `ask` only then). */
function hasAsk(item: WorkBoardItem): boolean {
  return !!item.ask?.what
}

function clip(text: string, n: number): string {
  return text.length > n ? `${sliceCodePoints(text, 0, n - 1)}…` : text
}

/** One item that waits on the person, from the conductor's current ask record
 *  (`item.ask`, sent only while no newer report superseded it): what it needs, why
 *  only the person can decide, one button per answer with what it leads to, the
 *  conductor's pick marked, and Write a reply as the secondary way. A record with no
 *  options borrows goal-board's `asks` labels. Every button only FILLS the chat box
 *  (`onAct`); the person still presses send, and the line above the buttons says so.
 *  The worker's own prose is never shown here: it is a status line, not a question.
 *  With a crew member on screen (`onAct` absent) the answers are listed and the row offers
 *  the way back to the main chat (`back`), the same as the panel's Back row. */
function PersonAskRow({ root, item, options, onAct, back }: { root: string; item: WorkBoardItem; options: readonly string[]; onAct?: (text: string) => void; back: CrewBack }) {
  const draft = (answer: string) => i18nT('components.crewMode.conductor_mode_reply_draft', { t: clip(item.title, 70), id: item.item_id, answer })
  // Dismiss: the server writes a person steer on the item, so every surface drops
  // the ask until a newer report asks again. The board is re-read either way.
  // It names the report on screen, so a newer ask filed since the last poll is
  // refused rather than hidden unseen. No report in the tail: no button.
  const queryClient = useQueryClient()
  const reportId = [...(item.events || [])].reverse().find(e => e.kind === 'report')?.id || ''
  const dismiss = useMutation({
    mutationFn: () => api.crewBoardAction(root, item.item_id, 'dismiss', reportId),
    onSettled: () => { void queryClient.invalidateQueries({ queryKey: crewBoardQueryKey(root) }) },
  })
  const dismissHint = i18nT('components.crewMode.conductor_mode_dismiss_hint', { t: clip(item.title, 70) })
  const ask = item.ask
  if (!ask?.what) return null
  const answers = ask.options.length ? ask.options : options.map(label => ({ label, outcome: '' }))
  const answerBody = (a: { label: string; outcome: string }) => (
    <>
      <span className="flex items-center gap-1.5 min-w-0">
        <span className="font-medium break-words">{a.label}</span>
        {a.label === ask?.pick && <span className="shrink-0 px-1 rounded bg-accent-subtle text-accent text-[11px]" data-testid="conductor-mode-person-ask-pick">{i18nT('components.crewMode.conductor_mode_ask_pick')}</span>}
      </span>
      {a.outcome && <span className="block text-[11px] text-muted break-words">{a.outcome}</span>}
    </>
  )
  return (
    <article className="rounded-lg border border-warn bg-card px-2.5 py-2 space-y-1 text-text" data-testid="conductor-mode-person-ask" data-item={item.item_id}>
      <div className="flex items-center gap-2 min-w-0">
        <MessageSquare size={14} aria-hidden="true" className="shrink-0 text-warn" />
        <h4 className="flex-1 min-w-0 text-[13px] font-semibold truncate" title={item.title}>{item.title}</h4>
        {reportId && (
          <button type="button" onClick={() => dismiss.mutate()} disabled={dismiss.isPending} aria-label={dismissHint} title={dismissHint} data-testid="conductor-mode-person-ask-dismiss"
            className="shrink-0 inline-flex items-center gap-1 h-6 px-1.5 rounded-md text-[12px] text-muted hover:text-text hover:bg-bg-hover disabled:opacity-50">
            <X size={12} aria-hidden="true" />{i18nT('components.crewMode.conductor_mode_dismiss')}
          </button>
        )}
      </div>
      {/* The row holds no unsaved input (every button only fills the chat box), so the hand-off loses nothing. */}
      {dismiss.isError && <ErrorNotice variant="inline" message={errMessage(dismiss.error)} askAgent />}
      <div className="pl-[22px] space-y-0.5">
        <p className="text-[12px] text-text break-words" data-testid="conductor-mode-person-ask-what">{ask.what}</p>
        {ask.why && <p className="text-[12px] text-text/80 break-words" data-testid="conductor-mode-person-ask-why">{i18nT('components.crewMode.conductor_mode_ask_why', { why: ask.why })}</p>}
      </div>
      <div className="pl-[22px] space-y-1">
          {/* Above the answers, so it reads as theirs: a click drafts, it never acts. */}
          {onAct && answers.length > 0 && <p className="text-[11px] text-muted" data-testid="conductor-mode-person-ask-hint">{i18nT('components.crewMode.conductor_mode_option_title')}</p>}
          {answers.length > 0 && (
            <ul className="space-y-1" data-testid="conductor-mode-person-ask-actions">
              {answers.map(a => (
                <li key={a.label}>
                  {onAct ? (
                    <button type="button" onClick={() => onAct(draft(clip(a.label, 200)))} data-testid="conductor-mode-person-ask-option" data-pick={a.label === ask.pick ? 'yes' : undefined}
                      className="w-full flex items-start gap-1.5 text-left px-2 py-1 rounded-md text-[12px] border border-border hover:bg-bg-hover">
                      <PencilLine size={12} aria-hidden="true" className="shrink-0 mt-0.5 text-muted" />
                      <span className="min-w-0">{answerBody(a)}</span>
                    </button>
                  ) : (
                    <div className="px-2 py-1 text-[12px]" data-testid="conductor-mode-person-ask-option" data-pick={a.label === ask.pick ? 'yes' : undefined}>{answerBody(a)}</div>
                  )}
                </li>
              ))}
            </ul>
          )}
          {ask.pick && ask.pick_why && <p className="text-[11px] text-muted break-words" data-testid="conductor-mode-person-ask-pick-why">{i18nT('components.crewMode.conductor_mode_ask_pick_why', { why: ask.pick_why })}</p>}
          {onAct && <button type="button" className="text-[12px] text-muted underline underline-offset-2 hover:text-text" onClick={() => onAct(draft(''))} data-testid="conductor-mode-person-ask-reply">{i18nT('components.crewMode.conductor_mode_reply')}</button>}
      </div>
      {reportId && <p className="pl-[22px] text-[11px] text-muted" data-testid="conductor-mode-person-ask-dismiss-note">{i18nT('components.crewMode.conductor_mode_dismiss_note')}</p>}
      {!onAct && (
        <div className="pl-[22px] space-y-1">
          <button type="button" onClick={back.back} data-testid="conductor-mode-person-ask-open-main"
            className="inline-flex items-center gap-1 h-7 px-2 rounded-md text-[12px] font-medium conductor-mode-accent hover:bg-bg-hover">
            <ChevronLeft size={12} aria-hidden="true" />{back.label}
          </button>
          {back.reopenFailed && <ErrorNotice variant="inline" message={i18nT('commandCenter.worker_reopen_failed')} askAgent />}
        </div>
      )}
    </article>
  )
}

export default function ConductorModeCrewPanel({ root, viewing, active, onAct, onOpenSteering }: {
  root: string
  viewing: string | null
  active: boolean
  /** Put a reply into the main chat's composer (the side panel's composer insert). */
  onAct?: (text: string) => void
  /** Open this chat's "Steering in this chat" list (the side panel's Context breakdown tab). */
  onOpenSteering?: () => void
}) {
  const dispatch = useAppDispatch()
  const store = useAppStore()
  const isMobile = useIsMobile()
  const listed = useCrewWorkers(root, active)
  const live = useLiveCrewWorkers(root)
  const workers = useMemo(() => mergeCrewWorkers(listed.data?.workers, live), [listed.data, live])
  // Pause all stops this gateway's turns only, so its counts leave remote rows out.
  const localWorkers = workers.filter(w => !w.remote_crew)
  // Pause all is offered only where conductor mode is, like the rest of this panel's crew surfaces.
  const crewModeOn = useCrewMode()
  const pause = crewModeOn ? listed.data?.paused : undefined
  const slots = useAppSelector(s => s.dashboard.slots)
  const approvals = crewApprovalRequests(slots, root, new Map())
  // The same pending-question record the chat's own card reads.
  const pendingQuestion = useAppSelector(st => pendingQuestionFor(st.chat.pendingQuestions, root))
  const questionCount = pendingQuestion?.questions?.length ? 1 : 0
  const closedOmitted = listed.data?.closed_omitted ?? 0
  const c = conductorModeCounts(workers, approvals.length, questionCount, closedOmitted)
  const waitingNames = [...new Set(approvals.map(a => a.title))]
  // Same query key and read as the side panel's Summary tab, so one cache serves both.
  const summary = useQuery({ queryKey: ['session-summary', root], queryFn: ({ signal }) => api.sessionSummary(root, signal), enabled: !!root, staleTime: 30_000, retry: false })
  const [reopenFailed, setReopenFailed] = useState(false)
  // The main chat's own question is answered on its card in the chat: bring
  // the main chat on screen if a crew member is, then scroll to that card.
  const answerInChat = useCallback(() => {
    if (store.getState().chat.activeSlot !== root) openCrewSession(dispatch, root, !isMobile)
    // On a phone the panel is a sheet over the chat: close it so the card shows.
    else if (isMobile) dispatch(closeActivityPanel())
    let tries = 0
    const reach = () => {
      // The main chat's own card: the single chat's composer or its Split View pane.
      const card = document.querySelector<HTMLElement>(`[data-question-slot="${CSS.escape(root)}"]`)
      if (card) {
        card.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
        card.querySelector<HTMLElement>('button, input, textarea')?.focus({ preventScroll: true })
      } else if (++tries < 20) window.setTimeout(reach, 50)
    }
    reach()
  }, [dispatch, store, root, isMobile])
  const open = useCallback((w: CrewWorker) => {
    setReopenFailed(false)
    if (w.status !== 'closed') { openCrewSession(dispatch, w.key, !isMobile); return }
    void reopenCrewWorker(dispatch, store.getState, w.key, w.title, !isMobile).then(ok => { if (!ok) setReopenFailed(true) })
  }, [dispatch, store, isMobile])
  // The List's search (from CREW_WORKER_SEARCH_MIN members up) filters live and
  // finished members alike; while it is on, finished matches show unfolded.
  const [query, setQuery] = useCrewWorkerQuery(root)
  const searching = query.trim() !== ''
  const showSearch = searching || workers.length >= CREW_WORKER_SEARCH_MIN
  const [finishedOpen, setFinishedOpen] = usePersistedBool(CREW_FINISHED_OPEN_KEY, false)
  const shown = searching ? searchCrewWorkers(workers, query) : workers
  // ONE tree: a finished member keeps its place under its lead and is only
  // styled. A top-level tree that is finished all through folds into Finished.
  // The sort switch shows with the search box; a saved Newest or Oldest does not
  // reorder a list too short to show the switch that would undo it.
  const [chosenSort, setSort] = useCrewWorkerSort()
  const sort = showSearch ? chosenSort : 'default'
  const tree = useMemo(() => crewTree(shown, root, sort), [shown, root, sort])
  const unfinishedTops = tree.filter(n => !n.allDone)
  const finishedTops = tree.filter(n => n.allDone)
  const finishedCount = finishedTops.reduce((s, n) => s + n.size, 0)
  // The closed members the answer left out are finished, but a search never read them.
  const finishedOmitted = searching ? 0 : closedOmitted
  // Only a top-level row can have a crew when any row has one.
  const gutter = tree.some(n => n.kids.length > 0)
  const [foldChoices, setFoldChoices] = useState(readCrewBoardExpanded)
  // The row on screen starts visible: its leads default to open (a stored choice still wins).
  const pathToViewing = useMemo(() => crewAncestors(tree, viewing), [tree, viewing])
  // A search unfolds every match's lead; the stored choices come back after.
  const isOpen = (n: CrewTreeNode) => searching || crewRowOpen(foldChoices, n, pathToViewing.has(n.w.key))
  const toggleRow = useCallback((n: CrewTreeNode, onPath: boolean) => setFoldChoices(prev => {
    // shortcut: choices are never pruned (keys of long-closed sessions stay), a few
    // bytes per toggle; prune to the listed keys if the value ever grows large.
    const next = { ...prev, [n.w.key]: !crewRowOpen(prev, n, onPath) }
    safeSetItem(CREW_BOARD_EXPANDED_KEY, JSON.stringify(next))
    return next
  }), [])
  const unfinished = visibleCrewRows(unfinishedTops, isOpen)
  const finished = visibleCrewRows(finishedTops, isOpen)
  const memberRow = (n: CrewTreeNode) => (
    <MemberRow key={n.w.key} node={n} open={isOpen(n)} gutter={gutter} current={n.w.key === viewing}
      onToggle={searching ? undefined : () => toggleRow(n, pathToViewing.has(n.w.key))} onOpen={n.w.remote_crew ? undefined : () => open(n.w)}
      pausedIn={pause?.stopped.includes(n.w.key) ? root : undefined} sort={sort} />
  )
  // Kept per root for this browser tab: opening a worker remounts the Board.
  const [view, setView] = useCrewPanelView(root)
  // A request to show the Workers list (`requestCrewPanelList`): one left before
  // this panel mounted, taken in the effect (a state initializer runs twice under
  // StrictMode and would drop it), and one sent while the panel is on screen.
  // Only the conductor's own Board takes it: a worker's Board shows the same crew
  // and is on screen while the click switches to the conductor, so it leaves the
  // request for the Board that mounts there.
  useEffect(() => {
    if (viewing !== root) return
    const pendingView = takeCrewPanelView(root)
    if (pendingView) setView(pendingView)
    const onRequest = (e: Event) => {
      if ((e as CustomEvent<string>).detail !== root) return
      const next = takeCrewPanelView(root)
      if (next) setView(next)
    }
    window.addEventListener(CREW_PANEL_VIEW_EVENT, onRequest)
    return () => window.removeEventListener(CREW_PANEL_VIEW_EVENT, onRequest)
  }, [root, viewing, setView])
  const [doneOpen, setDoneOpen] = useState(false)
  const [droppedOpen, setDroppedOpen] = useState(false)
  // The Milestones list's sort (per browser) and search (per root, this tab), as the session list keeps them.
  const [msSort, setMsSortState] = useState(readMilestoneSort)
  const setMsSort = useCallback((next: MilestoneSort) => { setMsSortState(next); safeSetItem(CONDUCTOR_MILESTONES_SORT_KEY, next) }, [])
  const [msQuery, setMsQueryRaw] = useCrewWorkerQuery(root, milestoneQueryKey)
  const msSearching = msQuery.trim() !== ''
  // While a search holds text the folds follow their own open state, opened when
  // the search starts and toggled by the summary as usual; the person's own
  // choice (`doneOpen`, `droppedOpen`) is untouched and comes back after.
  const [searchFoldOpen, setSearchFoldOpen] = useState({ done: true, dropped: true })
  const setMsQuery = useCallback((next: string) => {
    if (!msQuery.trim() && next.trim()) setSearchFoldOpen({ done: true, dropped: true })
    setMsQueryRaw(next)
  }, [msQuery, setMsQueryRaw])
  // The work ledger through the Crew page's own read (GET /api/crew-board), same key and cadence.
  // A board shown in the last CREW_BOARD_GC_MS paints at once on entry, and every
  // entry still reads it again (`refetchOnMount: 'always'`), so the cached copy is
  // replaced as soon as the read answers.
  const boardInterval = usePollRule(`crew-board:${root}`, CREW_BOARD_POLL_MS, active, crewBoardQueryKey(root))
  const board = useQuery({ queryKey: crewBoardQueryKey(root), queryFn: ({ signal }) => timedPoll(`crew-board:${root}`, () => api.crewBoard(root, signal)) as Promise<WorkBoardResponse>, enabled: !!root && active, refetchInterval: boardInterval, gcTime: CREW_BOARD_GC_MS, refetchOnMount: 'always', retry: false })
  const items = useMemo(() => milestonesByDispatch(board.data?.items ?? []), [board.data])
  // The not-done milestones the person hid from this list (kept per browser).
  // Only their rows go: the count, the Recap and the Overview still read every
  // item, so hiding a row never makes the run read better than it went.
  const [removedByRoot, setRemovedByRoot] = useState(readRemovedMilestones)
  const hidden = useMemo(() => {
    const removed = new Set(removedByRoot[root] ?? [])
    return new Set(items.filter(i => removed.has(i.item_id) && milestoneRemovable(i)).map(i => i.item_id))
  }, [items, removedByRoot, root])
  // Where focus goes once the pressed control is gone: the row's Hide leaves
  // with its row, so focus moves to "Show again" (the undo, never another row's
  // Hide); "Show again" leaves with its line, so focus moves to the heading.
  const milestonesHeading = useRef<HTMLHeadingElement>(null)
  const restoreButton = useRef<HTMLButtonElement>(null)
  const focusAfter = useRef<'restore' | 'heading' | null>(null)
  const setRemoved = useCallback((change: (ids: string[]) => string[], focus: 'restore' | 'heading') => {
    // Pruned to the items still on the board, so the stored list stays bounded.
    const onBoard = new Set(items.map(i => i.item_id))
    const apply = (from: Record<string, string[]>) => {
      const next = { ...from }
      const ids = change(next[root] ?? []).filter(id => onBoard.has(id))
      if (ids.length) next[root] = ids
      else delete next[root]
      return next
    }
    // From what is stored now, not this mount's copy, so another tab's hidden rows are kept.
    const stored = apply(readRemovedMilestones())
    const saved = safeSetItem(CONDUCTOR_MILESTONES_REMOVED_KEY, JSON.stringify(stored))
    focusAfter.current = focus
    // A write that did not land (no usable storage) left nothing to read back,
    // so the change builds on what this panel already holds instead.
    setRemovedByRoot(prev => saved ? stored : apply(prev))
  }, [items, root])
  useEffect(() => {
    const target = focusAfter.current
    focusAfter.current = null
    if (target === 'restore') (restoreButton.current ?? milestonesHeading.current)?.focus()
    else if (target === 'heading') milestonesHeading.current?.focus()
  }, [removedByRoot])
  const goalText = (board.data?.conductor?.goal || '').replace(/\s+/g, ' ').trim()
  // A goal that says its own "Done when ..." wins over the acceptance kinds.
  const doneMatch = goalDoneWhen(goalText)
  const goalFull = goalSentence((doneMatch ? goalText.slice(0, doneMatch.at) : '') || goalText)
  const doneText = doneMatch ? i18nT('components.crewMode.conductor_mode_done_when', { what: doneMatch.what }) : doneWhen(items)
  const scope = goalScope(goalText)
  // The raw goal: its Changed entries may be one per line, which collapsing would lose.
  const changed = latestChange(board.data?.conductor?.goal || '')
  const now = Date.now()
  // Which ledger item each pending approval belongs to: the crew list's own join.
  const approvalByItem = new Map<string, string>()
  for (const a of approvals) {
    const w = workers.find(x => x.key === a.worker)
    if (w?.ledger_item) approvalByItem.set(w.ledger_item, i18nT('components.crewMode.conductor_mode_ms_waiting_approval'))
  }
  // The ledger items a worker said wait on the person, with the conductor's offered answers.
  const forYou = personAsks(items, new Set(approvalByItem.keys()))
  // Its milestone says it waits on the person too, not on the main chat.
  for (const item of forYou) approvalByItem.set(item.item_id, i18nT('components.crewMode.conductor_mode_ms_waiting_answer'))
  // Only while the main chat is on screen: the side panel's insert fills the
  // composer on screen, and a reply belongs in the main chat's.
  const replyInto = !viewing || viewing === root ? onAct : undefined
  const crewBack = useCrewBack(root)
  const milestones = items.map(item => {
    const itsState = milestoneState(item, approvalByItem.has(item.item_id))
    const waitingOn = approvalByItem.get(item.item_id) || firstSentence(item.summary) || i18nT('components.crewMode.conductor_mode_needs_you')
    const member = workers.find(w => w.ledger_item === item.item_id)
    // The milestone follows its worker's session: a turn that has not started is not in progress.
    const startWait = itsState === 'running' ? member?.start_wait : undefined
    const state: MilestoneState = startWait ? 'waiting' : itsState
    return { item, state, waitingOn, startWait, interrupted: member && crewWorkerGroup(member) === 'interrupted' ? member.key : undefined }
  })
  const doneMs = milestones.filter(m => m.state === 'done')
  // Needs-you milestones with no approval card of their own count too (an
  // approval row's card is already in `c.approvals`), so the header and the
  // rows agree on whether the person must act.
  const needsYouRows = milestones.filter(m => m.state === 'needs_you' && !approvalByItem.has(m.item.item_id)).map(m => m.item.title)
  const needYou = c.approvals + c.questions + needsYouRows.length
  // Plus the rows below that wait on the person (kept out of `needsYouRows`).
  const needCount = needYou + forYou.length
  const openMs = milestones.filter(m => m.state !== 'done')
  // Dropped milestones (closed as abandoned) fold into one row below the open
  // ones, as done ones do above, so a goal that changed course keeps live work on screen.
  const droppedMs = openMs.filter(m => m.state === 'not_done' && m.item.state === 'abandoned')
  const listMs = openMs.filter(m => !droppedMs.includes(m))
  const msDone = doneMs.length
  const lastReport = items.map(i => i.last_report_at).filter(Boolean).sort().pop() || null
  // Stuck: a milestone with nothing left to move it. Quiet: one idle with
  // nothing scheduled to wake it, whose chat can still be resumed. Both muted.
  const stuck = openMs.some(m => m.state === 'stuck')
  // Any stale open item raises it, a not-started one included, as main's pulse did.
  const quiet = openMs.some(m => m.state === 'quiet' || (m.state === 'next' && m.item.stale))
  // "moving" only while a milestone runs; with nothing running, stuck or quiet
  // (waiting or next only) there is no pulse.
  // A discussion pulses only while its host is mid-turn.
  const moving = openMs.some(m => m.state === 'running' || (m.state === 'discussing' && m.item.alive === 'running'))
  // The run's one state: what is live here first, then the gateway's verdict.
  // The main chat's own tool approval waits on the person too, though its turn still runs.
  const rootSlot = slots.find(s => s.key === root)
  // A turn waiting to start keeps the run going: it starts on its own.
  const working = moving || c.running > 0 || !!c.starting || !!board.data?.conductor_working
    || !!rootSlot?.running || !!rootSlot?.subagents_running || !!rootSlot?.preparing || !!rootSlot?.compacting
  const runState = conductorModeRunState({
    paused: !!pause, needsYou: needCount > 0 || !!rootSlot?.pending_approval, hasGoal: !!goalText, items: items.length, run: board.data?.run,
    working,
  })
  const openItem = (item: WorkBoardItem) => {
    const w = workers.find(x => x.ledger_item === item.item_id)
    return w && !w.remote_crew ? () => open(w) : undefined
  }
  // One folded row for a closed group: done milestones above the open ones,
  // dropped ones below, so what is open stays on screen. No rows, no fold.
  // Search and sort change only the rows on screen: the Recap and the Overview
  // still read every milestone, and a search makes the header read "3 of 12 shown".
  const shownRows = (rows: typeof milestones, group: 'open' | 'closed') => sortMilestones(searchMilestones(rows, msQuery), msSort, group)
  const shownListMs = shownRows(listMs.filter(m => !hidden.has(m.item.item_id)), 'open')
  const shownDoneMs = shownRows(doneMs, 'closed')
  const shownDroppedMs = shownRows(droppedMs.filter(m => !hidden.has(m.item.item_id)), 'closed')
  // Read at render, never copied into a module-level constant: CrewWorkerList
  // imports this module before it defines the value.
  const showMsSearch = msSearching || items.length >= CREW_WORKER_SEARCH_MIN
  const shownMsCount = shownListMs.length + shownDoneMs.length + shownDroppedMs.length
  const noMsMatch = msSearching && shownMsCount === 0
  // The done fold's bottom rule already divides it from the dropped fold when no open row sits between them.
  const dropTopRule = shownListMs.length > 0 || shownDoneMs.length === 0
  // A search opens both folds so every match is on screen; the person's own fold choice comes back after.
  // `open` always mirrors state that `onToggle` writes, so React and the element never disagree.
  const milestoneFold = (kind: 'done' | 'dropped', rows: typeof milestones, isOpenFold: boolean, setOpenFold: (open: boolean) => void) => rows.length > 0 && (
    <details className={`group border-border ${kind === 'done' ? 'mt-0.5 border-b' : dropTopRule ? 'border-t' : ''}`} data-testid={`conductor-mode-milestones-${kind}`} open={msSearching ? searchFoldOpen[kind] : isOpenFold}
      onToggle={e => {
        const open = (e.currentTarget as HTMLDetailsElement).open
        if (msSearching) setSearchFoldOpen(prev => (prev[kind] === open ? prev : { ...prev, [kind]: open }))
        else setOpenFold(open)
      }}>
      <summary className="flex items-center gap-2.5 py-1.5 cursor-pointer list-none">
        <span className="shrink-0">{STATE_ICON[kind === 'done' ? 'done' : 'not_done']}</span>
        <span className={`flex-1 min-w-0 text-[13px] ${kind === 'done' ? 'text-text' : 'text-muted'}`}>{i18nT(kind === 'done' ? 'components.crewMode.conductor_mode_ms_done_fold' : 'components.crewMode.conductor_mode_ms_dropped_fold', { n: rows.length })}</span>
        <ChevronRight size={14} aria-hidden="true" className="shrink-0 text-muted transition-transform group-open:rotate-90" />
      </summary>
      <ol className="divide-y divide-border pl-2">{rows.map(m => <MilestoneRow key={m.item.item_id} {...m} now={now} onOpen={openItem(m.item)}
        onRemove={kind === 'dropped' && milestoneRemovable(m.item) ? () => setRemoved(ids => [...ids, m.item.item_id], 'restore') : undefined} />)}</ol>
    </details>
  )
  const waitingMs = milestones.filter(m => m.state === 'needs_you')
  // An approval already named by its milestone is not repeated as a worker.
  // Unbound approvals and the main chat's own asks still belong in the Recap.
  const rootApprovalName = rootSlot?.pending_approval ? rootSlot.title || goalFull || i18nT('components.crewMode.conductor_mode_needs_you') : ''
  const recapWaiting = [...new Set([
    ...waitingMs.map(m => m.item.title),
    ...approvals.filter(a => !waitingMs.some(m => m.item.item_id === workers.find(w => w.key === a.worker)?.ledger_item)).map(a => a.title),
    ...(rootApprovalName ? [rootApprovalName] : []),
  ])]
  if (questionCount > 0) recapWaiting.push(i18nT('components.crewMode.conductor_mode_recap_main_chat'))
  const factsRecap = items.length
    ? milestoneSentence(msDone, items.length, recapWaiting, milestones.filter(m => m.state === 'running' || m.state === 'discussing').map(m => m.item.title), milestones.filter(m => m.state === 'stuck').map(m => m.item.title), milestones.filter(m => m.state === 'quiet').map(m => m.item.title), milestones.filter(m => m.startWait).length)
    : conductorModeRecap(c, [...waitingNames, ...(rootApprovalName ? [rootApprovalName] : [])], questionCount > 0)
  // Cached prose supplies context only when there is no live state to contradict.
  const recap = recapWaiting.length || working || stuck || quiet || runState === 'working'
    ? factsRecap
    : summaryRecap(summary.data, items.map(i => i.title)) || factsRecap

  return (
    <div className="h-full flex flex-col min-h-0" data-testid="conductor-mode-crew-panel" data-view={view}>
      {/* A crew member on screen: one click back to its root. */}
      {viewing && viewing !== root && <CrewPanelBack root={root} />}
      {/* A failed crew read, shown in both views; a gateway that does not serve
          the route is not a failure (the live rows stand in). */}
      {listed.isError && !crewRouteNotServed(listed.error) && <div className="shrink-0 px-3 pt-3"><ErrorNotice variant="inline" impact={live.length ? 'partial' : 'blocking'} message={i18nT(live.length ? 'commandCenter.workers_error_live' : 'commandCenter.workers_error')} askAgent /></div>}
      <div className="shrink-0 px-3 pt-3">
        <RadioChipGroup ariaLabel={i18nT('commandCenter.workers_view_label')} className="flex gap-1 rounded-lg border border-border bg-bg-hover/40 p-0.5" data-testid="conductor-mode-view-switch">
          {(['status', 'list'] as const).map(v => (
            <button key={v} type="button" {...radioChip(view === v)} data-testid={`conductor-mode-view-${v}`} onClick={() => setView(v)}
              className={`flex-1 rounded-md px-2 py-1 text-[12px] font-medium transition-colors ${view === v ? 'bg-bg-elevated text-text shadow-sm' : 'text-muted hover:text-text'}`}>
              {i18nT(v === 'status' ? 'components.crewMode.conductor_mode_view_status' : 'components.crewMode.conductor_mode_view_list')}
            </button>
          ))}
        </RadioChipGroup>
      </div>
      {view === 'status' ? (
        <div className="flex-1 min-h-0 overflow-y-auto p-3 space-y-4" data-testid="conductor-mode-status">
          {/* (1) Overview: the ledger's goal in one line, and what "done" means. */}
          <section data-testid="conductor-mode-overview" className="space-y-0.5">
            {/* The chat's worker guidance chip; nothing while its preview is off. */}
            {(!viewing || viewing === root) && <WorkerGuidanceChip conductor={root} onOpenSteering={onOpenSteering} />}
            <h3 className="text-[11px] font-semibold uppercase tracking-[1px] text-muted">{i18nT('components.crewMode.conductor_mode_overview')}</h3>
            {runState && <RunLine state={runState} run={board.data?.run} />}
            <p className="text-[14px] font-semibold text-text [overflow-wrap:anywhere]" data-testid="conductor-mode-goal">{goalFull || i18nT('components.crewMode.conductor_mode_goal_none')}</p>
            {/* "Done when" needs something to finish: no goal and no milestone, no line. */}
            {(goalText || items.length > 0) && <p className="text-[12px] text-text/85 [overflow-wrap:anywhere]" data-testid="conductor-mode-done-when">{doneText}</p>}
            {scope && <p className="text-[11px] text-muted [overflow-wrap:anywhere]">{scope}</p>}
            {/* The goal's own Changed line: the conductor's latest re-plan and how old it
                is, so a rewrite shows here and a goal nobody rewrote reads as old. */}
            {changed && <p className="text-[12px] text-muted [overflow-wrap:anywhere]" data-testid="conductor-mode-changed" title={changed.stamp || undefined}>{changed.at != null
              ? i18nT('components.crewMode.conductor_mode_changed_when', { when: fmtRelative(Math.min(changed.at, now)), what: changed.text })
              : i18nT('components.crewMode.conductor_mode_changed', { what: changed.text })}</p>}
          </section>
          {/* (2) Needs your input: the chat's own ask_question card and the crew's
              approval cards, both compact. */}
          <section data-testid="conductor-mode-needs-you" className="space-y-1.5">
            <h3 className="text-[11px] font-semibold uppercase tracking-[1px] text-muted">{`${i18nT('components.crewMode.conductor_mode_needs_input')} · ${needCount}`}</h3>
            {/* A milestone that needs the person without an approval card, or one
                that is stuck or quiet, is not counted here, but the line does not claim
                nothing is wrong: it points at the rows below. */}
            {(needCount === 0 || needsYouRows.length > 0) && <p className="text-[12px] text-muted" data-testid="conductor-mode-needs-you-none">{needsYouRows.length
              ? i18nT(needsYouRows.length === 1 ? 'components.crewMode.conductor_mode_needs_you_rows_one' : 'components.crewMode.conductor_mode_needs_you_rows_many', { names: joinNames(needsYouRows) })
              : i18nT(stuck || quiet ? 'components.crewMode.conductor_mode_needs_you_none_stuck' : 'components.crewMode.conductor_mode_needs_you_none')}</p>}
            {pendingQuestion?.questions?.length ? (
              <div className="flex items-center gap-2 rounded-lg border border-border bg-bg-elevated/40 px-2.5 py-2" data-testid="conductor-mode-main-question">
                <TruncatedText full={pendingQuestion.questions[0].question} className="flex-1 min-w-0 text-[13px] text-text" />
                <button type="button" onClick={answerInChat} data-testid="conductor-mode-answer-in-chat"
                  className="shrink-0 inline-flex items-center gap-1 h-7 px-2 rounded-md text-[12px] font-medium conductor-mode-accent hover:bg-bg-hover">
                  {i18nT('components.crewMode.conductor_mode_answer_in_chat')}<ArrowDown size={12} aria-hidden="true" />
                </button>
              </div>
            ) : null}
            {forYou.map(item => <PersonAskRow key={item.item_id} root={root} item={item} options={board.data?.asks?.[item.item_id] ?? []} onAct={replyInto} back={crewBack} />)}
            <CrewApprovalCards root={root} compact />
          </section>
          {/* (3) Milestones: one row per ledger item, as outcomes. */}
          <section data-testid="conductor-mode-milestones">
            <div className="flex items-center gap-2">
              <h3 ref={milestonesHeading} tabIndex={-1} className="text-[11px] font-semibold uppercase tracking-[1px] text-muted focus:outline-none" data-testid="conductor-mode-milestones-count">{msSearching
                ? i18nT('components.crewMode.conductor_mode_ms_search_count', { shown: shownMsCount, total: items.length })
                : i18nT('components.crewMode.conductor_mode_milestones', { done: msDone, total: items.length })}</h3>
              {(stuck || quiet || (moving && lastReport)) && (
                <span className={`ml-auto text-[11px] inline-flex items-center gap-1 ${stuck || quiet ? 'text-muted' : 'crew-tone-ok'}`} data-testid="conductor-mode-pulse">
                  <span aria-hidden="true" className="w-1.5 h-1.5 rounded-full bg-current" />
                  {stuck ? i18nT('components.crewMode.conductor_mode_stuck') : quiet ? i18nT('components.crewMode.conductor_mode_quiet') : i18nT('components.crewMode.conductor_mode_moving', { when: fmtRelative(lastReport || '') })}
                </span>
              )}
              {items.length > 1 && <MilestoneSortMenu sort={msSort} onChange={setMsSort} pushRight={!(stuck || quiet || (moving && lastReport))} />}
            </div>
            {/* A ledger the root never opened (404) is the empty state; any
                other failure says so and offers the agent hand-off. */}
            {board.isError && !isNotFoundError(board.error) && <div className="mt-1"><ErrorNotice variant="inline" message={isPermissionRefusal(board.error) ? errMessage(board.error) || i18nT('pages.crewBoard.error_title') : i18nT('components.crewMode.conductor_mode_milestones_error')} report={reportForError(board.error)} askAgent testId="conductor-mode-milestones-error" /></div>}
            {board.isError && !isNotFoundError(board.error) ? null : items.length === 0
              ? <p className="text-[12px] text-muted mt-1">{i18nT('components.crewMode.conductor_mode_milestones_none')}</p>
              : <>
                {/* Finished milestones fold into one row, so what is open stays on screen. */}
                {showMsSearch && <CrewWorkerSearch query={msQuery} onChange={setMsQuery} placeholder={i18nT('components.crewMode.conductor_mode_ms_search_placeholder')}
                  label={i18nT('components.crewMode.conductor_mode_ms_search_label')} testId="conductor-mode-milestones-search" className="pt-1 pb-1" />}
                {noMsMatch && <p role="status" className="text-[12px] text-muted mt-1" data-testid="conductor-mode-milestones-no-match">{i18nT('components.crewMode.conductor_mode_ms_search_none')}</p>}
                {milestoneFold('done', shownDoneMs, doneOpen, setDoneOpen)}
                <ol className="divide-y divide-border">
                  {/* A hidden milestone loses only its row here; the count and the Recap keep it. */}
                  {shownListMs.map(m => <MilestoneRow key={m.item.item_id} {...m} now={now} onOpen={openItem(m.item)}
                    onRemove={milestoneRemovable(m.item) ? () => setRemoved(ids => [...ids, m.item.item_id], 'restore') : undefined} />)}
                </ol>
                {milestoneFold('dropped', shownDroppedMs, droppedOpen, setDroppedOpen)}
              </>}
            {hidden.size > 0 && (
              <p role="status" className="mt-1 flex flex-wrap items-baseline gap-x-1.5 text-[11px] text-muted" data-testid="conductor-mode-milestones-removed">
                <span>{i18nT('components.crewMode.conductor_mode_ms_hidden', { n: hidden.size })}</span>
                <button type="button" ref={restoreButton} onClick={() => setRemoved(() => [], 'heading')} data-testid="conductor-mode-milestones-restore" className="conductor-mode-accent hover:underline">{i18nT('components.crewMode.conductor_mode_ms_restore')}</button>
              </p>
            )}
          </section>
          {/* (4) Recap: live facts, else descriptive session context. */}
          <section data-testid="conductor-mode-recap-section" className="space-y-0.5">
            <h3 className="text-[11px] font-semibold uppercase tracking-[1px] text-muted">{i18nT('components.crewMode.conductor_mode_recap_title')}</h3>
            <p className="text-[13px] leading-snug text-text [overflow-wrap:anywhere]" data-testid="conductor-mode-recap">{recap}</p>
            {summary.isError && !isNotFoundError(summary.error) && <ErrorNotice variant="inline" message={errMessage(summary.error) || i18nT('components.errorBoundary.something_went_wrong')} askAgent />}
          </section>
        </div>
      ) : (
        <div className="relative flex-1 min-h-0 flex flex-col">
        {showSearch && <CrewWorkerSearch query={query} onChange={setQuery} trailing={<CrewWorkerSortSwitch sort={sort} onChange={setSort} />} />}
        {/* A paused crew can always be resumed, its root's tab closed or not; only Pause all needs a live root. */}
        {crewModeOn && (pause || !listed.data?.root_closed) && <CrewPauseRow root={root} paused={pause} running={localWorkers.filter(w => crewWorkerGroup(w) === 'working').length} starting={localWorkers.filter(w => w.start_wait).length} stops={localWorkers.filter(w => !!w.start_wait || (w.pause_stops ?? crewWorkerGroup(w) === 'working')).length} leadRunning={leadTurnRunning(slots, root)} leadWait={ownStartWait(slots.find(s => s.key === root))} needsYou={localWorkers.filter(w => crewWorkerGroup(w) === 'approval').length} />}
        <div className="flex-1 min-h-0 overflow-y-auto p-3 space-y-1.5" data-testid="conductor-mode-list">
          {reopenFailed && <ErrorNotice variant="inline" message={i18nT('commandCenter.worker_reopen_failed')} askAgent />}
          {searching && shown.length === 0 && <p role="status" className="text-sm text-muted" data-testid="crew-search-empty">{i18nT('commandCenter.workers_search_empty', { query: query.trim() })}</p>}
          <h3 className="text-[11px] font-semibold uppercase tracking-[1px] text-muted">{`${i18nT('components.crewMode.conductor_mode_crew')} · ${i18nT('components.crewMode.conductor_mode_row_sessions', { count: c.total, running: c.running })}${c.starting ? ` · ${waitingCount(c.starting)}` : ''}`}</h3>
          <ul className="space-y-1.5">
            {unfinished.map(memberRow)}
          </ul>
          {(finishedTops.length > 0 || finishedOmitted > 0) && (
            <details className="group" data-testid="conductor-mode-finished" open={searching || finishedOpen}
              onToggle={e => { if (!searching) setFinishedOpen((e.currentTarget as HTMLDetailsElement).open) }}>
              <summary className="flex items-center gap-1 cursor-pointer list-none text-[12px] text-muted hover:text-text py-1">
                <ChevronRight size={14} className="transition-transform group-open:rotate-90" aria-hidden="true" />
                {i18nT('components.crewMode.conductor_mode_finished', { n: finishedCount + finishedOmitted })}
              </summary>
              <ul className="space-y-1.5 mt-1">
                {finished.map(memberRow)}
              </ul>
              <CrewShowOlder root={root} omitted={closedOmitted} />
            </details>
          )}
        </div>
        </div>
      )}
    </div>
  )
}
