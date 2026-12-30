import { ApiError } from './apiError'
import { parseErrorCode } from '../utils/errorReport'

/**
 * A non-2xx this endpoint's caller handles itself, identified by the denial it
 * IS rather than by the status it arrives with.
 *
 * Status alone is not enough to identify a denial, and on the motivating
 * endpoint it is actively wrong: `/api/instances` answers 403 for a disabled
 * feature, for a non-owner caller, and for a Slack-origin request, and only the
 * first is routine. `code` is the machine-readable discriminator the gateway
 * emits for exactly that case, so both must match before anything is opted out.
 */
export type BenignDenial = { readonly status: number; readonly code: string }

/**
 * The hub's routine answers to the sidebar's two polls of a crew it still calls
 * connected, the folder poll (`GET /api/instances/{id}/proxy/api/chat/folders`, every minute)
 * and the session poll (`GET /api/instances/{id}/chat-slots`, every 15 seconds):
 * `proxy_peer_not_connected` for a crew whose host or tunnel just went down, until the hub's
 * status catches up, and `proxy_peer_restarting` while the hub itself restarts that crew (its
 * Update or Restart). The sidebar says a folder poll's failure in that crew's group and a
 * session poll's in its remote-sessions banner, and each hand-off reads the report `apiFailure`
 * pins to the error, so journaling them would only file a dashboard-wide error report on
 * whatever route was open.
 * Named for the routes, not the denials: those two polls (`crewPeerFolders`, `instanceChatSlots`)
 * and the Channels page's crew room polls (`crewPeerRooms`, which also skip the crew's own
 * `503 channels_unavailable` while it boots, and which `isCrewRoomPollRoutine` keeps polling
 * through exactly that list) use them; `crewPeerGet`,
 * which backs the reads a person starts (opening a crew chat window), keeps `j`. Every other
 * refusal still journals from these polls: `proxy_no_credential` and `proxy_unauthorized` need a
 * person, and `proxy_peer_unreachable` is a crew failing to answer outside a restart the hub runs.
 */
export const CREW_POLL_ROUTINE: readonly BenignDenial[] = [
  { status: 503, code: 'proxy_peer_not_connected' },
  { status: 503, code: 'proxy_peer_restarting' },
]
export const CREW_ROOM_POLL_ROUTINE: readonly BenignDenial[] = [...CREW_POLL_ROUTINE, { status: 503, code: 'channels_unavailable' }]
/** What the hub answers for a crew whose build has no inbox: its plain-text 404 is a reply the proxy does not forward. */
const CREW_WITHOUT_INBOX: BenignDenial = { status: 502, code: 'proxy_content_type_refused' }
/** The bell's poll of each crew's inbox (`crewPeerInbox`): the folder poll's two routine answers, an older crew's, and that of
 *  a crew that has just started and still brings its chats back. */
export const CREW_INBOX_POLL_ROUTINE: readonly BenignDenial[] = [...CREW_POLL_ROUTINE, CREW_WITHOUT_INBOX, { status: 409, code: 'session_loading' }]
const isDenial = (e: unknown, denials: readonly BenignDenial[]): boolean =>
  e instanceof ApiError && !e.authRequired && denials.some(b => b.status === e.status && parseErrorCode(e.body) === b.code)
/** Whether an inbox poll failed with an answer `jCrewPeerInbox` did not journal: the poll goes on through exactly these. */
export const isCrewInboxPollRoutine = (e: unknown): boolean => isDenial(e, CREW_INBOX_POLL_ROUTINE)
/** Whether that crew's build is too old to have an inbox. */
export const isCrewWithoutInbox = (e: unknown): boolean => isDenial(e, [CREW_WITHOUT_INBOX])
/** Whether a crew room poll failed with an answer `jCrewPeerRooms` did not journal: the room polls go on through exactly these. */
export const isCrewRoomPollRoutine = (e: unknown): boolean => isDenial(e, CREW_ROOM_POLL_ROUTINE)
