/**
 * Which transcript rows a turn the agent started for a background task wrote,
 * and the row each such turn starts at. It imports only two row tests
 * (`lib/stopEvent`, `lib/systemNotice`), so the display grouping
 * (`groupDisplayItems`) can split a transcript at those rows.
 *
 * A turn the agent starts has no prompt. Its reply segments carry
 * `meta.origin = {kind: "agent", reason, task_id}` (`agent_origin_meta` in the
 * gateway): `reason` is `job_end` when a task ended, `check_in` when the agent
 * looks at one that still runs. Only its last segment carries `turn_stats`.
 */
import type { ChatMessage } from '../../../types'
import { isStopEvent } from '../../../lib/stopEvent'
import { isSystemNoticeRow } from '../../../lib/systemNotice'

export interface WakeOrigin {
  reason: 'job_end' | 'check_in'
  taskId: string | null
  /** Credits the turn used, once its reply carries them. */
  credits: number | null
}

/** The origin of an assistant row a turn the agent started for a background
 *  task wrote, else null. A turn the agent started for anything else (a Claude
 *  Code task notification names no reason) is not one of these. */
export function wakeOrigin(m: ChatMessage | undefined): WakeOrigin | null {
  if (!m || m.role !== 'assistant') return null
  const o = m.meta?.origin
  if (!o || typeof o !== 'object' || (o as Record<string, unknown>).kind !== 'agent') return null
  const r = o as Record<string, unknown>
  const reason = r.reason === 'job_end' || r.reason === 'check_in' ? r.reason : null
  if (!reason) return null
  const stats = m.meta?.turn_stats
  const c = stats && typeof stats === 'object' ? (stats as Record<string, unknown>).credits : undefined
  const credits = typeof c === 'number' && Number.isFinite(c) && c > 0 ? c : null
  return { reason, taskId: typeof r.task_id === 'string' && r.task_id ? r.task_id : null, credits }
}

/** A prompt or a reply segment: the rows between them belong to one turn. A
 *  system notice (a compaction report, say) is assistant-role but no segment. */
function isTextRow(m: ChatMessage): boolean {
  return m.role === 'user' || (m.role === 'assistant' && !isSystemNoticeRow(m))
}

/** Whether text row *prev* ends the turn it belongs to, so the rows after it
 *  start another turn. An agent-started turn stamps its origin on every reply
 *  segment, and only its last segment carries the turn's stats, so a segment
 *  without stats inside such a turn does not end it. */
function endsTurn(prev: ChatMessage, next: WakeOrigin): boolean {
  if (prev.role === 'user') return true
  const o = wakeOrigin(prev)
  if (!o) return true
  if (prev.meta?.turn_stats) return true
  return !!(o.taskId && next.taskId && o.taskId !== next.taskId)
}

/** Credits of the agent-started turn whose first reply segment is at *k*: the
 *  ones its last segment carries. */
function turnCredits(messages: readonly ChatMessage[], k: number, origin: WakeOrigin): number | null {
  for (let j = k; j < messages.length; j++) {
    const m = messages[j]
    if (!isTextRow(m)) continue
    const o = wakeOrigin(m)
    if (!o || (o.taskId && origin.taskId && o.taskId !== origin.taskId)) return null
    if (m.meta?.turn_stats) return o.credits
  }
  return null
}

/**
 * The origin of the agent-started turn whose FIRST row is `messages[i]`, else
 * null. That turn's tool and approval rows can come before its first reply
 * segment, so the divider goes above the first of them: row `i` starts the
 * turn when the text row before it ended the previous turn and the first text
 * row at or after `i` is the agent's.
 */
export function wakeTurnStartingAt(messages: readonly ChatMessage[], i: number): WakeOrigin | null {
  const m = messages[i]
  if (!m || m.role === 'user') return null
  let k = i
  while (k < messages.length && !isTextRow(messages[k])) k++
  const origin = wakeOrigin(messages[k])
  if (!origin) return null
  let p = i - 1
  while (p >= 0 && !isTextRow(messages[p])) p--
  if (wakeStart(messages, p, k, origin) !== i) return null
  return { ...origin, credits: turnCredits(messages, k, origin) }
}

/** The first row of the agent-started turn whose first reply segment is at
 *  *k*, when the text row before it is at *p*; -1 when that row did not end
 *  its turn. Tool or stop rows between the two belong to the agent's turn only
 *  when *p* is a reply whose turn surely ended; after a prompt, or a reply
 *  that did not finish (stopped, failed), they are that earlier turn's. A
 *  window with no text row before *k* starts the turn at its first row. */
function wakeStart(messages: readonly ChatMessage[], p: number, k: number, origin: WakeOrigin): number {
  if (p < 0) return 0
  const prev = messages[p]
  if (replyEndedTurn(prev, origin)) {
    // A stopped or failed turn puts its stats on its last reply and still
    // writes rows after it, up to its stop or error card: those stay its own.
    for (let j = k - 1; j > p; j--) if (endsWithCard(messages[j])) return j + 1
    return p + 1
  }
  return endsTurn(prev, origin) ? k : -1
}

/** The card a turn that was stopped or failed ends with. */
function endsWithCard(m: ChatMessage): boolean {
  return m.role === 'error' || isStopEvent(m)
}

/** Whether reply *prev* closed its turn: it carries the turn's stats, or it
 *  belongs to another agent-started turn. */
function replyEndedTurn(prev: ChatMessage, next: WakeOrigin): boolean {
  if (prev.role !== 'assistant') return false
  if (prev.meta?.turn_stats) return true
  const o = wakeOrigin(prev)
  return !!(o && o.taskId && next.taskId && o.taskId !== next.taskId)
}
