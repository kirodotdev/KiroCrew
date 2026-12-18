import type { Notification } from '../../types'

/** The channel `POST /v1/crew/notifications` publishes on (backend
 *  `crew_api_notifications.CHANNEL`). */
export const CREW_API_CHANNEL = 'system.crew_api'

/** The app a Crew API note came from, or '' for any other note.
 *
 *  Read only from a note on the Crew API channel under a `crew-api:` source:
 *  the gateway stamps both, while any producer's meta can carry a
 *  `crew_api_app` field. Persisted rows are untrusted, so strings only. */
export function crewApiAppOf(n: Notification): string {
  if (n.channel !== CREW_API_CHANNEL) return ''
  if (typeof n.source !== 'string' || !n.source.startsWith('crew-api:')) return ''
  return typeof n.crew_api_app === 'string' ? n.crew_api_app : ''
}
