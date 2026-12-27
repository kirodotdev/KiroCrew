/** The events an app's page hears through the SDK's `useAppEvents`.
 *
 *  Two kinds reach it: the dashboard's signals in {@link DASHBOARD_SIGNALS}, and what the
 *  app itself published on its backend (`ctx.events`). The gateway sends the second kind
 *  to every dashboard socket as an `app_event` frame that names the publisher, so a
 *  listener is told only of frames of its own app, as the gateway's gate does for an app's
 *  token (`ws_event_scope`, `_APP_EVENT_WS_TYPE`).
 *
 *  Each frame asks the shared app list (`['apps']`) whether the app is on and holds the
 *  event's grant. A page reads its own app once, but that list is read again whenever the
 *  gateway says that an app was turned on, turned off or approved (`mc:apps-changed`). */
import { queryClient } from '../api/queryClient'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { grantedEvents } from './appSlotPush'

type Listener = (data: unknown) => void

/** Sent as the window event `mc:app:<name>`. Other names of that form carry another
 *  app's data (`mc:app:badge`). */
const DASHBOARD_SIGNALS: ReadonlySet<string> = new Set(['slots'])

interface AppRow {
  name?: string
  enabled?: boolean
  manifest?: { permissions?: { events?: string[] } }
  approvedGrants?: { events?: string[] }
}

/** The events *app* holds now, or *fallback* in a tab that has no app list. */
function eventsHeld(app: string, fallback: readonly string[]): readonly string[] {
  const rows = queryClient.getQueryData<AppRow[]>(['apps'])
  if (!Array.isArray(rows)) return fallback
  const row = rows.find(a => a?.name === app)
  if (!row || row.enabled === false) return []
  return grantedEvents(row.manifest?.permissions?.events, row.approvedGrants ? (row.approvedGrants.events ?? []) : null)
}

/** `<app>\n<event>` -> who listens. */
const listeners = new Map<string, Set<Listener>>()

const keyOf = (app: string, event: string): string => `${app}\n${event}`

/** Hand *data* of an `app_event` frame to its app's listeners. */
export function noteAppEventFrame(type: string, data: unknown): void {
  if (type !== 'app_event' || typeof data !== 'object' || data == null) return
  const { app, event, data: payload } = data as { app?: unknown; event?: unknown; data?: unknown }
  if (typeof app !== 'string' || typeof event !== 'string') return
  for (const listener of [...(listeners.get(keyOf(app, event)) ?? [])]) {
    try {
      listener(payload)
    } catch (err) {
      // eslint-disable-next-line no-console -- the app's own error, for its author
      console.error('[app-sdk] App %s failed on its event %s:', app, event, err)
    }
  }
}

/** The host side of `useAppEvents` for *app*. *held* is what the host's own record of the
 *  app grants, for a tab without the app list. Returns the unsubscribe. */
export function subscribeAppEvent(app: string, event: string, cb: Listener, held: readonly string[]): () => void {
  const key = keyOf(app, event)
  const own = listeners.get(key) ?? new Set<Listener>()
  listeners.set(key, own)
  const listener: Listener = (data) => {
    const events = eventsHeld(app, held)
    if (events.includes(event) || events.includes('*')) cb(data)
  }
  own.add(listener)
  const signal = DASHBOARD_SIGNALS.has(event) ? `mc:app:${event}` : null
  const onSignal = (e: Event) => cb((e as CustomEvent).detail)
  if (signal) window.addEventListener(signal, onSignal)
  return () => {
    if (signal) window.removeEventListener(signal, onSignal)
    own.delete(listener)
    if (own.size === 0 && listeners.get(key) === own) listeners.delete(key)
  }
}

registerModuleStateReset(() => listeners.clear())
