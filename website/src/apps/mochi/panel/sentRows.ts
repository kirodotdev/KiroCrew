/**
 * The server's stamp (`ts`, which an edit needs) for messages this panel sent. Each is
 * drawn before it is stored, so the send carries the drawn row's id as `meta.sendId`.
 * That finds the stored row in the gateway's echo, or in a history read when no echo
 * came: the message waited behind a running turn, or the socket was down.
 */

/** History reads one message may cause. A send that never arrived has no row to find. */
const MAX_READS = 10

/** Ids of drawn messages, with the history reads each has left: none once stamped. An id
 *  stays known, so its stored row is never drawn again, however late or often it comes. */
const sent = new Map<string, number>()

export const trackSent = (id: string): void => { sent.set(id, MAX_READS) }
export const forgetSent = (id: string): void => { sent.delete(id) }
export const sentIds = (): string[] => [...sent.keys()]
/** The turn of a message that waited starts: reads other turns used up do not count. */
export const restartReads = (id: unknown): void => { if (sent.has(id as string)) trackSent(id as string) }

/** The waiting ids a history read made now is for, each using up one read; none: no read. */
export function claimStampRead(): string[] {
  const waiting = [...sent].filter(([, left]) => left > 0)
  for (const [id, left] of waiting) sent.set(id, left - 1)
  return waiting.map(([id]) => id)
}

/** The stamp *row* gives the drawn message `_stamp` names (one of *only*, if given), or null. */
export function takeStamp(row: Record<string, unknown>, only?: string[]): Record<string, unknown> | null {
  const meta = row.meta as { sendId?: unknown; sendIds?: unknown; mid?: unknown } | null | undefined
  // Several waiting messages stored as one row: an edit would replace them all.
  if (Array.isArray(meta?.sendIds)) {
    for (const id of meta.sendIds) sent.delete(String(id))
    return null
  }
  const id = meta?.sendId
  if (typeof id !== 'string' || typeof row.ts !== 'string' || !row.ts || !sent.has(id) || only?.includes(id) === false) return null
  sent.set(id, 0)
  return { _stamp: id, content: String(row.content ?? ''), ts: row.ts, ...(typeof meta?.mid === 'string' && meta.mid ? { mid: meta.mid } : {}) }
}
