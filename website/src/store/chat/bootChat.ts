/**
 * The chat this document put back when it loaded.
 *
 * A reload, and a Back or Forward that re-enters the app from another
 * document, load the page again on the chat it was showing. The chat page
 * keeps that chat in the address (`?sid=`, `?slot=` on older links), so the
 * address the document loaded with names it. Any other arrival is a followed
 * link or a typed address: someone asked for that chat, so nothing was put
 * back, and a load on a page with no chat in its address put none back either.
 *
 * `switchSlot` reads this to tell a put-back from a return to the chat: only a
 * return reads a reply marked unread. It holds until the document has shown a
 * chat: until an open loads (`endBootChat`), or one of another chat starts. A
 * retry of a failed first open is therefore still the put-back, and no later
 * open is one, however the reader left the chat (a new chat is not a switch).
 */
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import { navigationArrivalType } from '../../lib/routeHistoryPosition'

let bootChat: string | null = null

/** Record the chat a document that loaded at *search* by *arrival* put back, if any. */
export function primeBootChat(search: string, arrival: string): void {
  const params = new URLSearchParams(search)
  bootChat = arrival === 'reload' || arrival === 'back_forward' ? params.get('sid') || params.get('slot') : null
}

/** Whether opening *key* puts this document's chat back. Opening any other chat ends it. */
export function isBootChat(key: string): boolean {
  if (bootChat !== key) bootChat = null
  return bootChat === key
}

/** The document has shown a chat, so nothing it opens from here on is a put-back. */
export function endBootChat(): void {
  bootChat = null
}
registerModuleStateReset(endBootChat)

if (typeof window !== 'undefined') primeBootChat(window.location.search, navigationArrivalType())
