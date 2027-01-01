import type { ChatMessage } from '../../types'
import { isHiddenReplyAt } from '../../app-sdk/turnPolicyBlock'
import { isHiddenInvisibleAssistantRow, isRetractedSteerRow } from '../../utils/invisibleText'
import type { TurnStats } from './AssistantMessage'
import { isSystemNoticeRow } from '../../lib/systemNotice'
import { opensTurn } from './RecoveryCard'
import { isSubagentCompletionMessage } from '../../lib/subagentCompletion'
import { isWorkflowCompletionMessage } from '../../lib/workflowCompletion'

/**
 * Whether the reply at `index` draws its end-of-turn footer: the stats line
 * (model, credits, elapsed) and the action row under the bubble (Copy, Fork,
 * More). The one rule for every surface that draws a reply -- the single-chat
 * page's row and the SDK's `renderAssistantBubble` -- so the two cannot drift.
 *
 * A reply carrying positive `meta.turn_stats` always draws it. The runner
 * stamps them on the last reply row of a turn however the turn ended
 * (`_attach_turn_stats` for a completed turn, `_persist_partial_reply` for any
 * other end), so whatever is drawn below that row -- an auto-nudge cycle, the
 * recovery after an error or a capacity retry, a cron run, a turn another tab
 * started -- belongs to a later turn and must not take the reply's footer
 * away. Taking it away also costs a reader parked at the bottom their place:
 * the stats line and the action row leave the bottom edge, the engine clamps
 * the reader down, and nothing pushes them back up when the footer returns.
 *
 * A reply without stats waits for its turn to be over: a user row follows (a
 * steer too), or a row that opens a turn of its own (`opensTurn`: an auto-nudge
 * cycle, a sub-agent completion, a cron, synthesis or app inject), or nothing
 * follows and the session is idle. Another reply first means the turn goes on.
 * A hidden say-nothing row (`isHiddenReplyAt`: a steering-note-only reply in a
 * policy-block turn included) and a system notice draw no reply, so the walk
 * passes over both. A streaming row never draws a footer.
 *
 * `m` is the row being drawn and `messages` the list the walk reads after
 * `index`. They are separate because a page draws a deferred snapshot of its
 * rows while handing the walk the live list, so `messages[index]` is not always
 * the row on screen.
 */
export function replyShowsFooter(m: ChatMessage, messages: readonly ChatMessage[], index: number, running: boolean): boolean {
  if (m.role === 'streaming') return false
  const stats = replyTurnStats(m, messages, index)
  if (typeof stats?.elapsed_ms === 'number' && stats.elapsed_ms > 0) return true
  for (let j = index + 1; j < messages.length; j++) {
    const later = messages[j]
    if (later.role === 'user' || opensTurn(later)) return true
    if (isHiddenReplyAt(later, messages, j) || isSystemNoticeRow(later)) continue
    if (later.role === 'assistant' || later.role === 'streaming') return false
  }
  return !running
}

/**
 * The newest reply in `messages` that draws a footer, or null: the row a
 * live status line under the latest reply belongs to (`CrewReplyStatus`). The
 * walk goes back from the end, past rows that draw no reply bubble (a hidden
 * or invisible reply, and the assistant-role cards: a system notice such as a
 * compaction, a workflow or sub-agent completion), to the newest drawn reply. A streaming row there means the reply is still being written,
 * and a finished one whose turn goes on (`replyShowsFooter` false) is not done
 * either: both answer null, so no older reply is picked in their place.
 */
export function latestFooterReply(messages: readonly ChatMessage[], running: boolean): ChatMessage | null {
  for (let j = messages.length - 1; j >= 0; j--) {
    const row = messages[j]
    if (row.role === 'streaming') return null
    if (row.role !== 'assistant') continue
    if (isHiddenReplyAt(row, messages, j) || isHiddenInvisibleAssistantRow(row)) continue
    if (isSystemNoticeRow(row) || isWorkflowCompletionMessage(row) || isSubagentCompletionMessage(row)) continue
    return replyShowsFooter(row, messages, j, running) ? row : null
  }
  return null
}

/**
 * The `turn_stats` the reply drawn at `index` shows. Its own when it carries
 * them; otherwise those of a steering-note-only reply hidden right after it in
 * the same turn (`isHiddenReplyAt` in a policy-block turn). The runner stamps
 * the turn's last reply, so when that row draws nothing the turn's elapsed time
 * and cost would show nowhere; they move up with the footer instead. An
 * invisible-only row keeps its stats to itself, as before. A turn whose only
 * reply is the hidden note has no drawn row to carry them. The walk steps past
 * a steer taken back before the turn read it, as `turnHadPolicyBlock` does, and
 * ends at any other user row.
 */
export function replyTurnStats(m: ChatMessage, messages: readonly ChatMessage[], index: number): TurnStats | undefined {
  const own = m.meta?.turn_stats as TurnStats | undefined
  if (own || m.role === 'streaming') return own
  for (let j = index + 1; j < messages.length; j++) {
    const later = messages[j]
    if (isRetractedSteerRow(later)) continue
    if (later.role === 'user' || opensTurn(later)) return undefined
    if (isSystemNoticeRow(later)) continue
    if (later.role === 'assistant' && isHiddenReplyAt(later, messages, j)) {
      const stats = later.meta?.turn_stats as TurnStats | undefined
      // A stamp ends the attempt that wrote it: stats further on are another run's.
      if (stats) return isHiddenInvisibleAssistantRow(later) ? undefined : stats
      continue
    }
    if (later.role === 'assistant' || later.role === 'streaming') return undefined
  }
  return undefined
}
