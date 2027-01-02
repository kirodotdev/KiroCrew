/**
 * How one crew's inbox is read and answered. A connected SSH or SSM crew goes through the
 * hub's owner-only proxy. A relay Crew goes through the desktop app, which holds that
 * Crew's token and makes the request itself, from a closed list of routes
 * (`electron/relay-crew-inbox.js`): this page never learns the token or the address.
 */
import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import { relayPaneBridge } from '../../lib/relayCrewPanes'
import type { RemoteCrew } from './remoteInboxModel'

type Reply = { ok?: unknown; code?: unknown; stopped?: unknown; dismissed?: unknown } | null | undefined

export interface InboxRead { body: unknown; windowFocused?: boolean }
export interface InboxWire {
  read: () => Promise<InboxRead>
  post: (path: string, body?: object) => Promise<Reply>
  del: (path: string, body: object) => Promise<unknown>
}

async function relayCall(crewId: string, method: string, path: string, body?: object): Promise<InboxRead> {
  const reply = await relayPaneBridge()?.inbox?.(crewId, method, path, body)
  const status = typeof reply?.status === 'number' ? reply.status : 503
  if (status >= 200 && status < 300) return { body: reply?.body, windowFocused: reply?.windowFocused === true }
  const text = JSON.stringify(reply?.body ?? null)
  throw new ApiError(status, text, text)
}

/** Whether a relay crew's read was refused: signed out, access taken away, the pane stopped. */
export const isRelayAccessEnded = (e: unknown): boolean => e instanceof ApiError && (e.status === 401 || e.status === 403)

export function inboxWire(crew: RemoteCrew): InboxWire {
  if (crew.relay) return {
    // Redacted by this gateway before the desktop app answers, as the proxy does an SSH crew's.
    read: () => relayCall(crew.id, 'GET', 'api/notifications/inbox' + '?whole=1'),
    post: async (path, body = {}) => (await relayCall(crew.id, 'POST', path, body)).body as Reply,
    del: async (path, body) => (await relayCall(crew.id, 'DELETE', path, body)).body,
  }
  return {
    read: async () => ({ body: await api.crewPeerInbox(crew.id) }),
    post: (path, body = {}) => api.crewPeerPost(crew.id, path, body),
    del: (path, body) => api.crewPeerDelete(crew.id, path, body),
  }
}
