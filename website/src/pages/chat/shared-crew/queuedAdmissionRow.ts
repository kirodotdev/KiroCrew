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
