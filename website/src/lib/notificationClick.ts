/**
 * What a click on an OS notification banner asks the dashboard to do.
 *
 * A banner is about a session (a slot), and a session has no URL the service
 * worker can match against an open tab: the dashboard switches sessions in its
 * own state. So the worker's `notificationclick` handler (public/sw.js) focuses
 * a dashboard tab and posts it this message, and the page switches to the slot.
 * A banner the page made itself with `new Notification(...)` has no worker in
 * between, so its `onclick` emits the same request locally.
 *
 * No React and no store imports: the shell wires the handler
 * (`hooks/useNotificationClickRouting.ts`) and this module only carries the
 * request.
 */

export const NOTIFICATION_CLICK_MESSAGE = 'kc-notification-click'

/** Bound on a relayed slot key or path; a longer value is not one of ours. */
const MAX_TARGET_CHARS = 512

export interface NotificationClickTarget {
  /** The session the note belongs to. */
  slot?: string
  /** The note's own deep link, a dashboard path. Validated by the handler. */
  url?: string
}

type Handler = (target: NotificationClickTarget) => void

const handlers = new Set<Handler>()

/** Listen for banner clicks. Returns the unsubscribe function. */
export function onNotificationClick(handler: Handler): () => void {
  handlers.add(handler)
  return () => {
    handlers.delete(handler)
  }
}

/** Ask the dashboard to open what a clicked banner is about. A request with
 *  neither a slot nor a url asks for nothing and is dropped. */
export function emitNotificationClick(target: NotificationClickTarget): void {
  const slot = typeof target.slot === 'string' && target.slot ? target.slot : undefined
  const url = typeof target.url === 'string' && target.url ? target.url : undefined
  if (!slot && !url) return
  for (const handler of Array.from(handlers)) {
    try {
      handler({ slot, url })
    } catch {
      /* one handler's failure must not stop the others or the click */
    }
  }
}

/**
 * Read an untrusted `postMessage` payload as a banner click. Null unless it is
 * the worker's message with a string slot and/or url of a sane length.
 */
export function parseNotificationClickMessage(data: unknown): NotificationClickTarget | null {
  if (!data || typeof data !== 'object') return null
  const d = data as Record<string, unknown>
  if (d.type !== NOTIFICATION_CLICK_MESSAGE) return null
  const slot = typeof d.slot === 'string' && d.slot.length <= MAX_TARGET_CHARS ? d.slot : undefined
  const url = typeof d.url === 'string' && d.url.length <= MAX_TARGET_CHARS ? d.url : undefined
  if (!slot && !url) return null
  return { slot, url }
}

/** Forward the service worker's banner-click messages to the handlers above.
 *  Returns the uninstall function. */
export function installSwNotificationClick(): () => void {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return () => {}
  const container = navigator.serviceWorker
  const onMessage = (event: MessageEvent) => {
    const target = parseNotificationClickMessage(event.data)
    if (target) emitNotificationClick(target)
  }
  container.addEventListener('message', onMessage)
  return () => container.removeEventListener('message', onMessage)
}
