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

/** A wake turn `background_wake_turn` announced, and where the transcript
 *  ended when it did: the turn's rows are the ones after that point. */
export interface LiveWake {
  origin: WakeOrigin
  /** The announcement named the reason itself (a check-in), so the task list
   *  does not decide it. */
  stated?: boolean
  /** The `ts` of the chat's last row when the announcement came; null when
   *  the chat had no rows yet (its history not loaded) or the row had none. */
  afterTs: string | null
}

/** The first row of the announced wake turn, or -1 when a row a prompt, a
 *  cron or another sender opened comes after that point (that turn is not
 *  the agent's). The `ts` finds the point again after a reload rewrote the
 *  rows. Without it (a chat announced before its history loaded), the turn
 *  starts after the newest text row when that is a reply: the turn writes no
 *  reply before its first segment, which carries the origin itself, and the
 *  reply above it need not have its footer yet. */
export function liveWakeStart(messages: readonly ChatMessage[], live: LiveWake, isOpener: (m: ChatMessage) => boolean): number {
  let start = -1
  if (live.afterTs) {
    for (let k = messages.length - 1; k >= 0; k--) if (messages[k].ts === live.afterTs) { start = k + 1; break }
  }
  if (start < 0) {
    // The newest reply that ended a turn is the announced turn's own (its
    // origin names the same task): that turn is over. A send parked behind it
    // took the slot with no `chat_done`, so the announcement was never cleared.
    // shortcut: with no point recorded, an earlier wake turn for the same task
    // and reason (a second check-in) that ended before this one began reads
    // the same, and this one counts only once it replies (main's behaviour);
    // record the point when the gateway sends the turn's first row id with
    // the announcement.
    for (let k = messages.length - 1; k >= 0; k--) {
      const m = messages[k]
      if (m.role !== 'assistant' || !m.meta?.turn_stats || isSystemNoticeRow(m)) continue
      const o = wakeOrigin(m)
      // Same task and same reason: a check-in and the task's end are two turns.
      if (o && o.taskId === live.origin.taskId && o.reason === live.origin.reason) return -1
      break
    }
    // Walk back over this turn's rows, its own origin-stamped reply segments
    // and a steer sent into it included, to the text row before it.
    const ownRow = (m: ChatMessage) => !isTextRow(m)
      || (wakeOrigin(m) !== null && !m.meta?.turn_stats)
      || (m.role === 'user' && !isOpener(m))
    let k = messages.length - 1
    while (k >= 0 && ownRow(messages[k])) k--
    if (k >= 0 && messages[k].role !== 'assistant') return -1
    start = k + 1
  }
  for (let k = start; k < messages.length; k++) {
    // A new opener, or a reply that ended a turn: the announced turn is over
    // (its own last segment carries the origin, which then speaks for it), or
    // another turn runs now, such as a parked send drained with no `chat_done`.
    if (isOpener(messages[k]) || (messages[k].role === 'assistant' && messages[k].meta?.turn_stats)) return -1
  }
  // A steer sent before the turn's first row stays above its divider: the
  // divider goes on a row the turn wrote.
  while (start < messages.length && messages[start].role === 'user') start++
  return start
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
 *
 * *live* is the wake turn running now, as `background_wake_turn` announced it,
 * with its first row (`liveWakeStart`): that row starts it, divider included,
 * before the turn has a reply, and no row after it starts another.
 */
export function wakeTurnStartingAt(messages: readonly ChatMessage[], i: number, live: { origin: WakeOrigin; start: number } | null = null): WakeOrigin | null {
  const m = messages[i]
  if (!m || m.role === 'user') return null
  let k = i
  while (k < messages.length && !isTextRow(messages[k])) k++
  // Only the announced start claims the announced turn: a row before it whose
  // next reply is that turn's (a notice between the replies) starts nothing.
  if (live && live.start >= 0 && i < live.start && k >= live.start) return null
  if (live && live.start >= 0 && i >= live.start) {
    if (i !== live.start) return null
    const own = wakeOrigin(messages[k])
    return own ? { ...own, credits: turnCredits(messages, k, own) } : live.origin
  }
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
