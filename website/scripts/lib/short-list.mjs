/**
 * How a harness's session rows reach the chat page, as from a gateway: the short list its
 * head script asks for (`src/store/shortList.ts`), then the list its socket sends on connect.
 * The page reads `GET /api/chat/slots` when the first is no list, or the second does not come
 * within 8 s.
 */

/** The `GET /api/chat/short-list` body for *slots*. */
export const shortList = (slots, folders = []) =>
  ({ v: 1, rows: Array.isArray(slots) ? slots : [], folders, foldersGeneration: 1, partial: false })

/**
 * Send *slots* on a mocked `/api/ws` as the connect snapshot. Nothing for an empty list: a
 * complete list with no chat makes the page open a new one, which no harness asked for.
 */
export function sendSlotList(ws, slots, folders = []) {
  if (!Array.isArray(slots) || !slots.length) return
  ws.send(JSON.stringify({ type: 'slots', data: slots, folders, foldersGeneration: 1, slotsPartial: false }))
}
