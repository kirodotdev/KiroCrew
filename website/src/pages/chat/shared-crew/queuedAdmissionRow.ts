import type { ChatMessage } from '../../../types'

/** The user row that owns the turn waiting in admission. A turn the drain built from
 *  parked sends names them (`queueIds`, each a row's `queuedEntryId`), and the drain
 *  anchors it on the last of their rows, so that row wins. Next, a parked send's row
 *  that names the waiting work (`sharedCrewWork`). Otherwise the turn was queued at
 *  send time: the newest row that was not parked behind another turn. A gateway that
 *  sends no `queueIds` cannot tell a merged drain from that case, so it gets no row. */
const cache = new WeakMap<readonly ChatMessage[], { key: string; found: number }>()

export function queuedAdmissionRow(
  messages: readonly ChatMessage[],
  admissionQueued: boolean,
  workId = '',
  queueIds?: readonly string[],
): number {
  if (!admissionQueued) return -1
  const key = `${workId}\n${queueIds ? queueIds.join('\n') : '\0'}`
  const cached = cache.get(messages)
  if (cached !== undefined && cached.key === key) return cached.found
  let named = -1
  if (queueIds?.length) {
    const ids = new Set(queueIds)
    named = messages.findLastIndex(m => {
      const id = m.meta?.queuedEntryId
      return m.role === 'user' && typeof id === 'string' && ids.has(id)
    })
  }
  if (named < 0 && workId) named = messages.findLastIndex(m => m.role === 'user' && m.meta?.sharedCrewWork === workId)
  const found = named >= 0 || !queueIds ? named : messages.findLastIndex(m => m.role === 'user' && !m.meta?.queuedEntryId)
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
): { row: number; anchor: QueuedLabelAnchor | null } {
  const live = queuedAdmissionRow(messages, admissionQueued, workId, queueIds)
  if (live >= 0) return { row: live, anchor: { slot, ts: messages[live].ts || '', workId } }
  if (!prev || prev.slot !== slot || !prev.ts) return { row: -1, anchor: null }
  const row = messages.findLastIndex(m => m.role === 'user' && m.ts === prev.ts)
  if (row < 0) return { row: -1, anchor: null }
  const newer = messages.some((m, k) => k > row && m.role === 'user' && !m.meta?.queuedEntryId)
  return newer ? { row: -1, anchor: null } : { row, anchor: prev }
}
