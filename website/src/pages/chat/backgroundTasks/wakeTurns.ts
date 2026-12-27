/**
 * The transcript facts the background-task surfaces read: which rows a turn
 * the agent started for a finished task wrote, the approval such a turn waits
 * on, and the prompt of the turn that started a task.
 *
 * Which rows such a turn wrote is `wakeRows.ts`'s; this module reads the turn
 * now running and its approval.
 */
import type { ChatMessage } from '../../../types'
import type { BackgroundTask } from '../../../api/client/backgroundTasks'
import { isTurnEnd, opensRunTurn } from '../groupDisplayItems'
import { liveWakeStart, wakeOrigin, type LiveWake, type WakeOrigin } from './wakeRows'
import { isSystemNoticeRow } from '../../../lib/systemNotice'

export { wakeOrigin, wakeTurnStartingAt, type LiveWake, type WakeOrigin } from './wakeRows'

/** The newest row before *before* that opens a turn: a prompt, or a row a
 *  cron, a sub-agent delivery or a nudge opened its turn with. A steer joins
 *  the turn already running, so it opens none. */
function lastOpenerIndex(messages: readonly ChatMessage[], before = messages.length): number {
  for (let k = Math.min(before, messages.length) - 1; k >= 0; k--) if (opensRunTurn(messages[k])) return k
  return -1
}

/** The newest reply segment of the turn now open, when it is an agent-started
 *  turn's that has not ended: the positive sign that the turn running is one.
 *  A turn another row opened, or one with no segment yet, is not. */
function currentWake(messages: readonly ChatMessage[], before = messages.length): WakeOrigin | null {
  const u = lastOpenerIndex(messages, before)
  for (let k = Math.min(before, messages.length) - 1; k > u; k--) {
    const m = messages[k]
    // A system notice (compaction) mid-turn is not the turn's reply segment.
    if (m.role !== 'assistant' || isSystemNoticeRow(m)) continue
    if (m.meta?.turn_stats) return null
    return wakeOrigin(m)
  }
  return null
}

/** The announced wake turn (*live*) when row *at* is one of its rows: after
 *  the point the announcement recorded, with no opener since. */
function announcedWake(messages: readonly ChatMessage[], live: LiveWake | null, at = messages.length): WakeOrigin | null {
  if (!live) return null
  const start = liveWakeStart(messages, live, opensRunTurn)
  return start >= 0 && at >= start ? live.origin : null
}

/**
 * The approval a turn the agent started for a finished task waits on: an
 * unresolved approval row after the last prompt whose newest reply segment
 * before it is that turn's. Null without that sign, so a person's own turn is
 * never taken for one; the task row then links to the card instead of saying
 * the same again.
 */
export function pendingWakeApproval(messages: readonly ChatMessage[], tasks: readonly BackgroundTask[], live: LiveWake | null = null): { taskId: string; toolCallId: string } | null {
  const u = lastOpenerIndex(messages)
  for (let k = messages.length - 1; k > u; k--) {
    const m = messages[k]
    if (m.role !== 'permission' || m.meta?.resolved) continue
    const id = m.meta?.tool_call_id
    if (typeof id !== 'string' || !id) continue
    const wake = currentWake(messages, k) ?? announcedWake(messages, live, k)
    if (!wake) return null
    const named = wake.taskId ? tasks.find(t => t.id === wake.taskId) : undefined
    // A check-in names no task (its job still runs), so no ended task is its own.
    if (!named && wake.reason === 'check_in') return null
    const task = named ?? [...tasks].filter(t => t.status !== 'running' && t.ended_at)
      // ISO-8601 UTC stamps: a byte compare orders them by time (no locale collation).
      .sort((a, b) => { const x = b.ended_at ?? '', y = a.ended_at ?? ''; return x < y ? -1 : x > y ? 1 : 0 })[0]
    return task ? { taskId: task.id, toolCallId: id } : null
  }
  return null
}

/** Whether the turn now running is one the agent started for a task: its
 *  newest reply segment says so, or, before it has one, *live* (the wake turn
 *  `background_wake_turn` announced). Never a turn a prompt or other row opened. */
export function turnIsWake(messages: readonly ChatMessage[], live: LiveWake | null = null): boolean {
  return currentWake(messages) !== null || announcedWake(messages, live) !== null
}

const PROMPT_MAX = 80

/** The start of the prompt whose turn ran the tool row *toolCallId*, else null
 *  (the row is not loaded, or no person's prompt opened that turn). The turns
 *  are replayed in order: a row that opens a run turn starts one; a send
 *  parked while a turn runs (`queuedEntryId`, a queued bubble) starts its turn
 *  only when the running one ends, and a steer joins the running turn. */
export function promptBeforeTool(messages: readonly ChatMessage[], toolCallId: string | null): string | null {
  if (!toolCallId) return null
  const at = messages.findIndex(m => m.meta?.tool_call_id === toolCallId)
  if (at < 0) return null
  let opener: ChatMessage | null = null
  const parked: ChatMessage[] = []
  for (let k = 0; k < at; k++) {
    const m = messages[k]
    if (opensRunTurn(m)) opener = m
    else if (m.role === 'user' && !m.meta?.steer && (m.meta?.queuedEntryId || m.meta?.queuedBubble)) parked.push(m)
    else if (isTurnEnd(m)) opener = parked.shift() ?? null
  }
  if (!opener || opener.role !== 'user') return null
  const text = (opener.content || '').replace(/\s+/g, ' ').trim()
  return text ? (text.length > PROMPT_MAX ? text.slice(0, PROMPT_MAX) + '…' : text) : null
}
