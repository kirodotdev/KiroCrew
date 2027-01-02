/**
 * The `desktop_agent_open` frame: the gateway asks the desktop agent's panel
 * to bring up a session or a place in the app (`open_in_app`). The frame
 * reaches every owner socket; only the panel registers a listener
 * (`useDesktopAgentOpen`), so every other window drops it.
 */

export const DESKTOP_AGENT_OPEN_FRAME = 'desktop_agent_open'

/** One open request: `id` is the gateway's answer key, `route` a page of the dashboard
 *  or a session's own, `expiresAt` (epoch ms, the gateway's
 *  clock, this computer's own) when the open is over. */
export interface DesktopAgentOpenRequest {
  id: string
  route: string
  expiresAt: number
  /** A scheduled routine is about to start: is the panel there to show it? No page opens. */
  run?: true
}

type Listener = (request: DesktopAgentOpenRequest) => void

const listeners = new Set<Listener>()

/** The request in a frame's `data`, or null when any field is missing or wrong. */
export function readDesktopAgentOpen(data: unknown): DesktopAgentOpenRequest | null {
  if (!data || typeof data !== 'object') return null
  const { id, route, run, expires_at: expiresAt } = data as Record<string, unknown>
  if (typeof id !== 'string' || !id || typeof expiresAt !== 'number') return null
  if (run === true) return { id, route: '', expiresAt, run }
  if (typeof route !== 'string' || !route) return null
  return { id, route, expiresAt }
}

/** Route one frame's `data` to the listeners. Without a listener it does nothing. */
export function handleDesktopAgentOpenFrame(data: unknown): void {
  const request = readDesktopAgentOpen(data)
  if (!request) return
  for (const listener of [...listeners]) listener(request)
}

/** Take the open requests; returns the unsubscribe. */
export function listenDesktopAgentOpen(listener: Listener): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}
