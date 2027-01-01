import type { ChatMessage } from '../../../types'

/** The user row that owns the turn waiting in admission. The row the gateway names as
 *  the one the turn runs on (`rowMid`, its `meta.mid`) wins: a merge that ends in a
 *  requeued steer runs on the steer's own row, which no queue id names. Next, a turn the
 *  drain built from parked sends names them (`queueIds`, each a row's `queuedEntryId`),
 *  and the drain anchors it on the last of their rows, so that row wins. Next, a parked
 *  send's row that names the waiting work (`sharedCrewWork`). Otherwise the turn was
 *  queued at send time: the newest echoed row not parked behind another turn (nor a parked bubble). A
 *  gateway that sends no `queueIds` cannot tell a merged drain from that case, so it
 *  gets no row. A `rowMid` that names a loaded row of another role (a drained
 *  notification) gets no row either: the turn waits on that row, not on a send. */
const cache = new WeakMap<readonly ChatMessage[], { key: string; found: number }>()

/** Whether `rowMid` names a loaded row that is not a user's (a drained notification).
 *  A surface that hides such rows asks this of its full row list. */
export function namesOtherRow(messages: readonly ChatMessage[], rowMid: string): boolean {
  if (!rowMid) return false
  const at = messages.findLastIndex(m => m.meta?.mid === rowMid)
  return at >= 0 && messages[at].role !== 'user'
}

export function queuedAdmissionRow(
  messages: readonly ChatMessage[],
  admissionQueued: boolean,
  workId = '',
  queueIds?: readonly string[],
  rowMid = '',
): number {
  if (!admissionQueued) return -1
  const key = `${workId}\n${rowMid}\n${queueIds ? queueIds.join('\n') : '\0'}`
  const cached = cache.get(messages)
  if (cached !== undefined && cached.key === key) return cached.found
  if (namesOtherRow(messages, rowMid)) {
    cache.set(messages, { key, found: -1 })
    return -1
  }
  let named = rowMid ? messages.findLastIndex(m => m.role === 'user' && m.meta?.mid === rowMid) : -1
  if (named < 0 && queueIds?.length) {
    const ids = new Set(queueIds)
    named = messages.findLastIndex(m => {
      const id = m.meta?.queuedEntryId
      return m.role === 'user' && typeof id === 'string' && ids.has(id)
    })
  }
  if (named < 0 && workId) named = messages.findLastIndex(m => m.role === 'user' && m.meta?.sharedCrewWork === workId)
  const found = named >= 0 || !queueIds ? named : messages.findLastIndex(m => m.role === 'user' && !m.meta?.queuedEntryId && !m.meta?.optimistic && !m.meta?.queuedBubble)
  cache.set(messages, { key, found })
  return found
}

export interface QueuedLabelAnchor { slot: string; ts: string; workId: string }

/** Where the Queued line's label is mounted. While the turn waits it is the
 *  `queuedAdmissionRow`. Once the slot leaves admission the label stays on that
 *  row, so a Cancel that lost the race (409) can still say why, until a newer
 *  send. Returns the row and the anchor to keep for the next render. */
export function queuedLabelRow(
  messages: readonly ChatMessage[],
  slot: string,
  admissionQueued: boolean,
  workId: string,
  prev: QueuedLabelAnchor | null,
  queueIds?: readonly string[],
  rowMid = '',
): { row: number; anchor: QueuedLabelAnchor | null } {
  const live = queuedAdmissionRow(messages, admissionQueued, workId, queueIds, rowMid)
  if (live >= 0) return { row: live, anchor: { slot, ts: messages[live].ts || '', workId } }
  if (admissionQueued && namesOtherRow(messages, rowMid)) return { row: -1, anchor: null }
  if (!prev || prev.slot !== slot || !prev.ts) return { row: -1, anchor: null }
  const row = messages.findLastIndex(m => m.role === 'user' && m.ts === prev.ts)
  if (row < 0) return { row: -1, anchor: null }
  const newer = messages.some((m, k) => k > row && m.role === 'user' && !m.meta?.queuedEntryId)
  return newer ? { row: -1, anchor: null } : { row, anchor: prev }
}
