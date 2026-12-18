import { GATEWAY_SPACE_CLASS, gatewayIgnoreCase, isGatewaySpace } from './gatewayText'

// kiro-cli emits a steering acknowledgment inline in the model's output when it
// consumes a mid-turn steer: `[STEERING steer-<id>: <what it did in response>]`.
// Showing that raw marker is ugly; instead we pull it out and render it as a
// distinct "Steered" chip (mirrors KiRoom's stripSteeringTag display-parity).
// The frame grammar is the gateway's `find_steering_acks`, so both read the same reply as
// only a steering note. A summary ends at the ']' balancing the frame's '[', else the first.
const STEER_PREFIX_RE = new RegExp(`\\[${gatewayIgnoreCase('STEERING')}`, 'gu')
const STEER_HEAD_RE = new RegExp(
  `\\[${gatewayIgnoreCase('STEERING')}[${GATEWAY_SPACE_CLASS}]+${gatewayIgnoreCase('steer')}-[0-9a-fA-F-]+`,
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

export function extractSteeringAcks(content: string): { cleaned: string; acks: string[] } {
  const acks: string[] = []
  const lastClose = content.lastIndexOf(']')
  const closers = balancedClosers(content)
  let cleaned = ''
  let pos = 0
  let afterMarker = false
  // The first ']' at or after the last unbalanced head, searched again only once a head
  // passes it, so a run of rejected heads stays linear.
  let nextClose = -1
  for (const head of content.matchAll(STEER_PREFIX_RE)) {
    const start = head.index
    if (start > lastClose) break
    // A head inside a marker already removed is part of that marker's summary.
    if (start < pos) continue
    let close = closers.get(start)
    if (close === undefined) {
      if (nextClose < start) nextClose = content.indexOf(']', start)
      close = nextClose
    }
    const from = summaryStart(content, start, close)
    if (from === null) continue
    const s = content.slice(from, close).trim()
    if (s) acks.push(s)
    const before = content.slice(pos, start)
    cleaned = afterMarker ? joinAtSeam(cleaned, before) : cleaned + before
    afterMarker = true
    pos = close + 1
  }
  const rest = content.slice(pos)
  cleaned = afterMarker ? joinAtSeam(cleaned, rest) : cleaned + rest
  return { cleaned: cleaned.trimEnd(), acks }
}
