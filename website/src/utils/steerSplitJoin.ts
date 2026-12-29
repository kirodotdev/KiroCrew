import type { ChatMessage } from '../types'
import { parseBlocks } from '../hooks/useBlockAssembler'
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
 * below. A continuation left with no text is not drawn (`isJoinedAway`).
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

/** Rows a steer cut leaves between the two halves of one reply. */
function liesBetween(m: ChatMessage): boolean {
  return m.role === 'thinking' || (m.role === 'user' && !!m.meta?.steer)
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
    if (head.role !== 'assistant' || typeof head.content !== 'string' || !endsOpen(head.content)) continue
    // The rows that continue the construct, in order, up to the one that closes it.
    const parts: number[] = []
    let text = head.content
    let closedAt = -1
    for (let j = i + 1; j < messages.length; j++) {
      const m = messages[j]
      if (liesBetween(m)) continue
      if ((m.role !== 'assistant' && m.role !== 'streaming') || typeof m.content !== 'string') break
      closedAt = closeOffset(text, m.content)
      if (closedAt === NOT_A_CONTINUATION) break
      parts.push(j)
      if (closedAt >= 0) break
      text += m.content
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
      to.push(rest.trim() ? { ...last, content: rest } : ({ ...last, content: '', [JOINED_AWAY]: true } as Joined))
      joinedCache.set(head, { from, to })
    }
    out ??= messages.slice()
    out[i] = to[0]
    parts.forEach((j, k) => { out![j] = to![k + 1] })
    i = parts[parts.length - 1]
  }
  return out ?? messages
}

/** Whether *m* is a continuation whose whole text was drawn in the row above. */
export function isJoinedAway(m: ChatMessage): boolean {
  return (m as Joined)[JOINED_AWAY] === true
}
