import type { ChatMessage } from '../types'
import { parseBlocks } from '../hooks/useBlockAssembler'
import { isSystemNoticeRow } from '../lib/systemNotice'
import { findLastOptionMarker, optionMarkerOpenAtEnd } from '../app-sdk/protocol/optionMarker'

/**
 * Draw a widget, code fence or options marker whole when a steer cut the reply inside it.
 *
 * The gateway cuts a reply's segment where a steer lands, so a steer sent while
 * an `<mcwidget>`, a fence or an `[OPTIONS: ...]` marker streams saves the
 * reply as two rows: one ending
 * inside the construct, then the steer, then one that finishes it (#41438).
 * Either half alone parses to a broken block. The rows stay as they are saved;
 * this view moves the continuation's text up to where the construct closes, so
 * the construct renders whole above the steer and only the text after it stays
 * below. A middle continuation left with no text is not drawn (`isJoinedAway`);
 * the closing one stays drawn for the controls it carries.
 *
 * Indices are kept: the result has one row per input row, so a caller's row
 * index still names the same saved row. The input array comes back unchanged
 * when nothing is split, and a joined pair keeps its copies while its rows do,
 * so a settled transcript hands the grouping the same objects on every flush.
 */

const JOINED_AWAY = Symbol('joinedAway')
type Joined = ChatMessage & { [JOINED_AWAY]?: true }

/** Whether *text* ends inside an options marker still being written
 *  (`optionMarkerOpenAtEnd`): a finished one, or one only named in prose, is not. */
const endsInOptions = optionMarkerOpenAtEnd

/** Whether the renderer reads *text* as ending inside a widget, fence or options marker. */
function endsOpen(text: string): boolean {
  if (endsInOptions(text)) return true
  if (!text.includes('<mcwidget') && !text.includes('```')) return false
  const last = parseBlocks(text, true).at(-1)
  return !!last && !last.complete
}

/** A steer: the person's (a user row marked `steer`) or automation's (`nudge`). */
function isSteer(m: ChatMessage): boolean {
  return (m.role === 'user' && !!m.meta?.steer) || m.role === 'nudge'
}

/** Rows a steer cut leaves between the two halves of one reply. */
function liesBetween(m: ChatMessage): boolean {
  return m.role === 'thinking' || isSteer(m)
}

/** Whether a steer follows row *i* before the next row that is not a steer or reasoning. */
function steerFollows(messages: ChatMessage[], i: number): boolean {
  for (let j = i + 1; j < messages.length && liesBetween(messages[j]); j++) {
    if (isSteer(messages[j])) return true
  }
  return false
}

/** Whether *m* can be moved up as a continuation: a settled reply row, not a
 *  notice, whose server records cannot be moved with its text. A streaming row
 *  is still waiting on its link decisions, and a row with blocked links or
 *  credential placeholders keeps them only on itself, so both are left as they
 *  are; the join is drawn once such a row settles with no records. */
function movable(m: ChatMessage): boolean {
  if (m.role !== 'assistant' || typeof m.content !== 'string' || isSystemNoticeRow(m)) return false
  const meta = m.meta as Record<string, unknown> | undefined
  const filled = (v: unknown) => Array.isArray(v) && v.length > 0
  return !filled(meta?.link_blocks) && !filled(meta?.redactions)
}

/** `closeOffset`'s answer when *next* does not continue *head*'s construct. */
const NOT_A_CONTINUATION = -2

/** The offset in *next* where the construct open at the end of *head* closes,
 *  -1 when it stays open, or `NOT_A_CONTINUATION`. Only lines that can close
 *  one are checked, so the usual reply costs one parse per closer line rather
 *  than one per line. */
function closeOffset(head: string, next: string): number {
  // An options marker is one line: the continuation's first line must finish it
  // into a marker the renderer accepts, or the two rows are left as they are.
  if (endsInOptions(head)) {
    const nl = next.indexOf('\n')
    const end = nl < 0 ? next.length : nl + 1
    const marker = findLastOptionMarker(head + next.slice(0, nl < 0 ? next.length : nl))
    return marker && (marker.index ?? 0) >= head.lastIndexOf('\n') + 1 ? end : NOT_A_CONTINUATION
  }
  let start = 0
  while (start < next.length) {
    const nl = next.indexOf('\n', start)
    const end = nl < 0 ? next.length : nl + 1
    const line = next.slice(start, end)
    const tag = line.indexOf('</mcwidget>')
    if (tag >= 0 && !endsOpen(head + next.slice(0, start + tag + '</mcwidget>'.length))) {
      return start + tag + '</mcwidget>'.length
    }
    if (line.includes('```') && !endsOpen(head + next.slice(0, end))) return end
    start = end
  }
  return -1
}

const joinedCache = new WeakMap<ChatMessage, { from: ChatMessage[]; to: ChatMessage[] }>()

/** Join the rows of each construct a steer split, as described above. */
export function joinSteerSplitConstructs(messages: ChatMessage[]): ChatMessage[] {
  let out: ChatMessage[] | null = null
  for (let i = 0; i < messages.length; i++) {
    const head = messages[i]
    // The steer is checked first, so a transcript with no steer parses nothing.
    if (head.role !== 'assistant' || typeof head.content !== 'string' || !steerFollows(messages, i)) continue
    if (!endsOpen(head.content)) continue
    // The rows that continue the construct, in order, up to the one that closes it.
    const parts: number[] = []
    let text = head.content
    let closedAt = -1
    let steered = false
    for (let j = i + 1; j < messages.length; j++) {
      const m = messages[j]
      if (liesBetween(m)) {
        steered ||= isSteer(m)
        continue
      }
      // Every part must follow its own steer: a row the gateway cut for another
      // reason (a tool call, a compaction) is not a steer's split.
      if (!steered || !movable(m)) break
      steered = false
      closedAt = closeOffset(text, m.content as string)
      if (closedAt === NOT_A_CONTINUATION) break
      parts.push(j)
      if (closedAt >= 0) break
      text += m.content as string
      // Closed exactly at this part's end: the rows after it are not ours.
      if (!endsOpen(text)) break
    }
    if (!parts.length) continue
    const from = [head, ...parts.map(j => messages[j])]
    const cached = joinedCache.get(head)
    let to = cached && cached.from.length === from.length && cached.from.every((m, k) => m === from[k]) ? cached.to : null
    if (!to) {
      const last = from[from.length - 1]
      const lastText = last.content as string
      // `text` holds every part but the closing one, which is split at its closer.
      const joined = closedAt >= 0 ? text + lastText.slice(0, closedAt) : text
      const rest = closedAt >= 0 ? lastText.slice(closedAt) : ''
      to = [{ ...head, content: joined }]
      for (const m of from.slice(1, -1)) to.push({ ...m, content: '', [JOINED_AWAY]: true } as Joined)
      // The closing row stays drawn even when nothing is left of its text: it
      // carries the turn's controls (file changes, statistics, Regenerate).
      to.push({ ...last, content: rest.trim() ? rest : '' })
      joinedCache.set(head, { from, to })
    }
    out ??= messages.slice()
    out[i] = to[0]
    parts.forEach((j, k) => { out![j] = to![k + 1] })
    i = parts[parts.length - 1]
  }
  return out ?? messages
}

/** Whether *m* is a middle continuation whose whole text was drawn in the row above. */
export function isJoinedAway(m: ChatMessage): boolean {
  return (m as Joined)[JOINED_AWAY] === true
}
