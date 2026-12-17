/**
 * The chat page's reads through the Crew API, behind the `crew_api_data` preview.
 *
 * Two reads, each a raw `fetch` (not `jfetch`): neither may take a place
 * among the dashboard's gated reads, journal an error the person never sees, or
 * run auth recovery, because the page never depends on them.
 *
 * - The chat-id probe: `GET /api/chat/slots/{slot}?limit=1&crew_chat_id=1`. Only the
 *   machine owner's own dashboard gets the `crew_chat_id` key back; a Shared Crew
 *   teammate, the pane relay and an app get no key, and a chat the chat list leaves
 *   out (incognito, temporary) gets `null`. The answer is kept per slot key for the
 *   tab's life (a slot key keeps its chat id); a failed probe counts as "not
 *   eligible" until reload. It is its own request so the held page, its cursor and
 *   its ETag (`readNewestPage`) stay as they are.
 * - The items read: the newest page of `GET /v1/crew/chats/{chat_id}/items`.
 */
import { chatSlotDetailPath } from '../chatSlotPaths'
import { isLookPreviewFrame } from '../../utils/lookPreview'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

/** One Crew API chat item, as `crew_api_chat_items._items` writes it. */
export interface CrewChatItem {
  type: string
  role?: string
  content?: { text?: unknown }[]
  server_label?: unknown
  name?: unknown
  arguments?: unknown
  output?: unknown
  error?: unknown
}

/** The newest page of a chat's items, oldest first, and whether older ones exist. */
export interface CrewChatItemsPage {
  items: CrewChatItem[]
  hasMore: boolean
}

/** One page only, so a read never costs more than the page the person sees. */
export const CREW_ITEMS_PAGE = 100

const chatIds = new Map<string, string | null>()
const probes = new Map<string, Promise<string | null>>()
const itemReads = new Map<string, Promise<CrewChatItemsPage | null>>()

registerModuleStateReset(() => {
  chatIds.clear()
  probes.clear()
  itemReads.clear()
})

/** The slot's Crew API chat id: a string when the owner's own dashboard may read the
 *  chat through the Crew API, `null` when it may not, `undefined` while unknown. */
export function knownCrewChatId(slot: string): string | null | undefined {
  return chatIds.get(slot)
}

/** The slot's chat id, probing once per slot key. Never rejects. */
export function probeCrewChatId(slot: string): Promise<string | null> {
  if (chatIds.has(slot)) return Promise.resolve(chatIds.get(slot) ?? null)
  if (isLookPreviewFrame()) return Promise.resolve(null)
  const held = probes.get(slot)
  if (held) return held
  const probe = (async () => {
    let id: string | null = null
    try {
      const r = await fetch(`${chatSlotDetailPath(slot)}?limit=1&crew_chat_id=1`)
      if (r.ok) {
        const body = await r.json() as { crew_chat_id?: unknown } | null
        id = typeof body?.crew_chat_id === 'string' && body.crew_chat_id ? body.crew_chat_id : null
      }
    } catch {
      id = null
    }
    chatIds.set(slot, id)
    probes.delete(slot)
    return id
  })()
  probes.set(slot, probe)
  return probe
}

/** The newest page of the chat's items, or `null` on any refusal (403, 404,
 *  409 `chat_busy`, 5xx) or a network error. Nothing waits for it: the page is
 *  drawn from `/api` before it lands. One read in flight per chat. Never rejects. */
export function readCrewChatItems(chatId: string): Promise<CrewChatItemsPage | null> {
  const held = itemReads.get(chatId)
  if (held) return held
  const read = (async () => {
    try {
      const r = await fetch(`/v1/crew/chats/${encodeURIComponent(chatId)}/items?order=desc&limit=${CREW_ITEMS_PAGE}`)
      if (!r.ok) return null
      const body = await r.json() as { data?: unknown; has_more?: unknown } | null
      if (!Array.isArray(body?.data)) return null
      return { items: (body.data as CrewChatItem[]).slice().reverse(), hasMore: body.has_more === true }
    } catch {
      return null
    } finally {
      itemReads.delete(chatId)
    }
  })()
  itemReads.set(chatId, read)
  return read
}
