/**
 * Request paths for the chat-slot API, owned in ONE place.
 *
 * `api/client/chat.ts` builds the request from these; a caller that must NAME
 * the request without making it — `switchSlotFailureReport` journaling a REJECTED
 * slot-detail fetch, for which no Response exists — reads the same helper, so a
 * route change cannot leave the journal naming a path that was never requested.
 *
 * Deliberately not exported from `client.ts`: ~600 test files replace that module
 * wholesale with `vi.mock('../api/client', () => ({ api: {...} }))`, and vitest
 * throws on any export the factory omits. A named export there would turn every
 * such test's failure path into a throw inside the very catch that records the
 * failure (see `utils/agentSwitchFeedback.ts` for the precedent).
 */
import { PREVIEW_CREW_API_DATA, readPreviewFlag } from '../utils/previewFlags'

/** Set once an Owner twin answered this page `owner_only`: the caller is not one
 *  the Owner tier admits, so every later chat read goes straight to `/api/*`
 *  until the page reloads, instead of being refused first each time. */
let ownerTwinRefused = false

/** Whether the chat reads go to the Crew API's Owner twins: the
 *  "Load data through the Crew API" preview is on, and no twin has refused this
 *  page. Off, every path below is the one `main` sends. */
export function chatReadsUseCrewApi(): boolean {
  return readPreviewFlag(PREVIEW_CREW_API_DATA) && !ownerTwinRefused
}

/** Record that an Owner twin refused this page `owner_only` (see {@link ownerTwinRefused}). */
export function noteChatOwnerTwinRefused(): void {
  ownerTwinRefused = true
}

/** Forget a recorded refusal. For tests, which share one module across cases. */
export function resetChatOwnerTwinRefusal(): void {
  ownerTwinRefused = false
}

/** Path of the chat list read: `GET /api/chat/slots`, or its Owner twin
 *  `GET /v1/crew/owner/chats` when *crewApi*. Query string excluded. */
export const chatSlotListPath = (crewApi: boolean = chatReadsUseCrewApi()): string =>
  crewApi ? '/v1/crew/owner/chats' : '/api/chat/slots'

/** Path of `GET /api/chat/slots/{slot}` (the slot-detail request), or of its Owner
 *  twin `GET /v1/crew/owner/chats/{slot}` when *crewApi*, with the key encoded
 *  exactly as the request sends it. Query string excluded — the journal stores
 *  paths only. */
export const chatSlotDetailPath = (slot: string, crewApi: boolean = chatReadsUseCrewApi()): string =>
  (crewApi ? '/v1/crew/owner/chats/' : '/api/chat/slots/') + encodeURIComponent(slot)
