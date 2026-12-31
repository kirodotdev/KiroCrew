import { coverJoinedCredentials } from '../../utils/sanitize'
import { GATEWAY_SPACE_CLASS, gatewayIgnoreCase, isGatewaySpace } from './gatewayText'

// kiro-cli emits a steering acknowledgment inline in the model's output when it
// consumes a mid-turn steer: `[STEERING steer-<id>: <what it did in response>]`.
// Showing that raw marker is ugly; instead we pull it out and render it as a
// distinct "Steered" chip (mirrors KiRoom's stripSteeringTag display-parity).
// The frame grammar is the gateway's `find_steering_acks`, so both read the same reply as
// only a steering note. A summary ends at the ']' balancing the frame's '[', else the first.
// A frame nothing closes is one the turn was stopped in: it goes to the end of its line, and
// what it says so far is its summary, empty when it was stopped before its words.
const TAG = 'STEERING'
const ID = 'STEER'
const STEER_PREFIX_RE = new RegExp(`\\[${gatewayIgnoreCase(TAG)}`, 'gu')
const STEER_HEAD_RE = new RegExp(
  `\\[${gatewayIgnoreCase(TAG)}[${GATEWAY_SPACE_CLASS}]+${gatewayIgnoreCase(ID)}-[0-9a-fA-F-]+`,
  'uy',
)

/** Where the summary of the frame at `content[start..close]` starts, or null when it is
 *  no frame. A frame with no summary returns `close`. */
function summaryStart(content: string, start: number, close: number): number | null {
  STEER_HEAD_RE.lastIndex = start
  const head = STEER_HEAD_RE.exec(content)
  if (head === null) return null
  let at = start + head[0].length
  if (at === close) return close
  while (at < close && isGatewaySpace(content[at])) at++
  return at < close && content[at] === ':' ? at + 1 : null
}

const OPENER = `[${TAG} ${ID}-`

/** How much of a frame's opener the whole of `tail` spells: OPENER.length for all of it, 0 for
 *  text that is none. Blanks between the two words count as one. */
function openerLength(tail: string): number {
  let at = 0
  for (let i = 0; i < tail.length; i++, at++) {
    if (OPENER[at] === ' ' && isGatewaySpace(tail[i])) {
      while (i + 1 < tail.length && isGatewaySpace(tail[i + 1])) i++
    } else if (tail[i].toUpperCase() !== OPENER[at]) return 0
  }
  return at
}

/** Where a frame that starts at `start` and is not closed ends, or null when it is no frame:
 *  after the id comes a ':' or nothing. While `streaming`, all that follows can still be its
 *  summary. */
function openEnd(content: string, start: number, streaming: boolean): number | null {
  STEER_HEAD_RE.lastIndex = start
  const head = STEER_HEAD_RE.exec(content)
  if (head === null) {
    return content.length - start < 64 && openerLength(content.slice(start)) === OPENER.length ? content.length : null
  }
  let at = start + head[0].length
  while (at < content.length && isGatewaySpace(content[at])) at++
  if (at < content.length && content[at] !== ':') return null
  while (at < content.length && (streaming || !'\r\n'.includes(content[at]))) at++
  return at
}

/** The index of the ']' that balances each '[' that has one. One pass, so a reply
 *  full of brackets stays linear. */
function balancedClosers(content: string): Map<number, number> {
  const closers = new Map<number, number>()
  const open: number[] = []
  for (let i = 0; i < content.length; i++) {
    if (content[i] === '[') open.push(i)
    else if (content[i] === ']') {
      const opener = open.pop()
      if (opener !== undefined) closers.set(opener, i)
    }
  }
  return closers
}

/** Append `slice`, which follows a removed marker, without its leading newlines beyond the
 *  one blank line the seam needs. Text elsewhere is never touched, so a code block keeps
 *  every blank line it was written with. */
function joinAtSeam(kept: string, slice: string): string {
  let trailing = 0
  while (trailing < 2 && kept[kept.length - 1 - trailing] === '\n') trailing++
  let leading = 0
  while (slice[leading] === '\n') leading++
  const keep = Math.min(leading, 2 - trailing)
  return kept + slice.slice(leading - keep)
}

/** `content` without its steering notes, and the summary of each one that has ended.
 *
 *  A credential that a note stood in the middle of is covered: the gateway saw its halves.
 *
 *  `hidePartial` is for a reply that is still streaming: a note is left out from its first
 *  character on, and one whose brackets do not balance yet is still being written. */
export function extractSteeringAcks(
  content: string,
  { hidePartial = false }: { hidePartial?: boolean } = {},
): { cleaned: string; acks: string[] } {
  const { said, acks, joins } = cutSteeringNotes(content, hidePartial)
  return { cleaned: coverJoinedCredentials(said, joins).trimEnd(), acks }
}

/** As `extractSteeringAcks`, with the blanks at the end kept and nothing covered, for a
 *  reader that keeps its place in a growing text: a blank is what ends a sentence. What it
 *  reads goes to the gateway, which covers it. `joins` is where in `said` a note stood. */
export function cutSteeringNotes(content: string, hidePartial: boolean): { said: string; acks: string[]; joins: number[] } {
  const acks: string[] = []
  const joins: number[] = []
  const lastClose = content.lastIndexOf(']')
  let closers: Map<number, number> | undefined
  let cleaned = ''
  let pos = 0
  let afterMarker = false
  // The first ']' at or after the last unbalanced head, searched again only once a head
  // passes it, so a run of rejected heads stays linear.
  let nextClose = -1
  for (const head of content.matchAll(STEER_PREFIX_RE)) {
    const start = head.index
    // A head inside a marker already removed is part of that marker's summary.
    if (start < pos) continue
    let end: number | null
    let close = (closers ??= balancedClosers(content)).get(start)
    if (close === undefined && (hidePartial || start > lastClose)) {
      end = openEnd(content, start, hidePartial)
      if (end !== null && !hidePartial) acks.push(content.slice(summaryStart(content, start, end) ?? end, end).trim())
    } else {
      if (close === undefined) {
        if (nextClose < start) nextClose = content.indexOf(']', start)
        close = nextClose
      }
      const from = summaryStart(content, start, close)
      end = from === null ? null : close + 1
      const s = from === null ? '' : content.slice(from, close).trim()
      if (s) acks.push(s)
    }
    if (end === null) continue
    const before = content.slice(pos, start)
    cleaned = afterMarker ? joinAtSeam(cleaned, before) : cleaned + before
    joins.push(cleaned.length)
    afterMarker = true
    pos = end
  }
  let rest = content.slice(pos)
  if (hidePartial) {
    const open = rest.lastIndexOf('[')
    if (open >= 0 && openerLength(rest.slice(open)) > 0) rest = rest.slice(0, open)
  }
  cleaned = afterMarker ? joinAtSeam(cleaned, rest) : cleaned + rest
  return { said: cleaned, acks, joins }
}
