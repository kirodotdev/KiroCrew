import type { ChatMessage } from '../../../types'
import { isTurnEnd } from '../groupDisplayItems'

/** The user row that owns the turn waiting in admission. A parked send's row names
 *  its work (`sharedCrewWork`), and the drain admits that work as the turn, so that
 *  row wins. Otherwise the turn was queued at send time: the newest row that was not
 *  parked behind another turn (`queuedEntryId`), unless that row's turn has already
 *  ended. Then the waiting turn is the follow-ups parked before that turn end, merged
 *  under a new work id, and the drain anchors a merged turn on the last of their rows;
 *  a send parked after the turn end is not part of it. */
const cache = new WeakMap<readonly ChatMessage[], { workId: string; found: number }>()

export function queuedAdmissionRow(messages: readonly ChatMessage[], admissionQueued: boolean, workId = ''): number {
  if (!admissionQueued) return -1
  const cached = cache.get(messages)
  if (cached !== undefined && cached.workId === workId) return cached.found
  let found = -1
  if (workId) found = messages.findLastIndex(m => m.role === 'user' && m.meta?.sharedCrewWork === workId)
  if (found < 0) {
    const sent = messages.findLastIndex(m => m.role === 'user' && !m.meta?.queuedEntryId)
    const end = sent < 0 ? -1 : messages.findIndex((m, k) => k > sent && isTurnEnd(m))
    const drained = end < 0 ? -1 : messages.findLastIndex((m, k) => k > sent && k < end && m.role === 'user' && !!m.meta?.queuedEntryId)
    found = drained >= 0 ? drained : sent
  }
  cache.set(messages, { workId, found })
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
): { row: number; anchor: QueuedLabelAnchor | null } {
  const live = queuedAdmissionRow(messages, admissionQueued, workId)
  if (live >= 0) return { row: live, anchor: { slot, ts: messages[live].ts || '', workId } }
  if (!prev || prev.slot !== slot || !prev.ts) return { row: -1, anchor: null }
  const row = messages.findLastIndex(m => m.role === 'user' && m.ts === prev.ts)
  if (row < 0) return { row: -1, anchor: null }
  const newer = messages.some((m, k) => k > row && m.role === 'user' && !m.meta?.queuedEntryId)
  return newer ? { row: -1, anchor: null } : { row, anchor: prev }
}
