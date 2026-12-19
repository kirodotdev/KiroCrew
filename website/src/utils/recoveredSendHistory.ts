/** Whether the server already holds sends an earlier page load warned about. The loaded transcript
 *  is a bounded window, so the check reads the server's history, newest page first. */
import { api } from '../api/client'
import { SLOT_DETAIL_MAX_LIMIT } from '../store/chatSlice'
import type { ChatMessage } from '../types'
import { rowSendIds } from './rowSendIds'

/** Most pages one check reads; a send not found within them counts as not delivered. */
export const RECOVERY_HISTORY_MAX_PAGES = 8

const sendIdsOf = (v: unknown): string[] => {
  const meta = v && typeof v === 'object' ? (v as { meta?: unknown }).meta : undefined
  return meta && typeof meta === 'object' ? rowSendIds(meta as Record<string, unknown>) : []
}

const acceptingRow = (m: ChatMessage): boolean => (m.role === 'user' || m.role === 'queued') && !m.meta?.optimistic

/** What one read of the chat's history found: the ids among the wanted ones the server accepted,
 *  which of those it holds only as a queue entry (no stored `user` row), and whether its newest
 *  page said the chat is running. */
export interface SlotHistoryCheck {
  found: Set<string>
  queuedOnly: Set<string>
  running: boolean | undefined
}

/** The ids among `sendIds` the server accepted, or `null` when a failed or malformed read leaves
 *  the rest unproven. Row times never stop it early: gateway and browser clocks can disagree. */
export async function acceptedInHistory(slot: string, sendIds: readonly string[]): Promise<Set<string> | null> {
  return (await checkSlotHistory(slot, sendIds))?.found ?? null
}

/** `acceptedInHistory`, plus which ids are only queued and the newest page's `running`. An aborted `signal` fails the read (`null`). */
export async function checkSlotHistory(slot: string, sendIds: readonly string[], signal?: AbortSignal): Promise<SlotHistoryCheck | null> {
  const wanted = new Set(sendIds)
  const found = new Set<string>()
  const stored = new Set<string>()
  let running: boolean | undefined
  const result = (): SlotHistoryCheck => ({ found, queuedOnly: new Set([...found].filter(id => !stored.has(id))), running })
  let before: number | undefined
  try {
    for (let page = 0; page < RECOVERY_HISTORY_MAX_PAGES; page++) {
      const d = await (signal ? api.chatSlotPage(slot, SLOT_DETAIL_MAX_LIMIT, before, signal) : api.chatSlotPage(slot, SLOT_DETAIL_MAX_LIMIT, before))
      if (signal?.aborted) return null
      for (const m of d.messages ?? []) {
        if (acceptingRow(m)) for (const id of sendIdsOf(m)) if (wanted.has(id)) { found.add(id); if (m.role === 'user') stored.add(id) }
      }
      if (page === 0) {
        running = typeof d.running === 'boolean' ? d.running : undefined
        for (const q of d.queue ?? []) {
          for (const id of sendIdsOf(q)) if (wanted.has(id)) found.add(id)
        }
      }
      if (found.size === wanted.size || !d.has_more) return result()
      const next = d.next_before
      if (typeof next !== 'number' || next <= 0 || (before !== undefined && next >= before)) return null
      before = next
    }
  } catch {
    return null
  }
  return result()
}
