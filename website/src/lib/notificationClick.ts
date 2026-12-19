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
 * No React and no store imports: the app shell registers the handler and this
 * module only carries the request.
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

let handler: Handler | null = null

/**
 * Register the one handler that opens what a clicked banner is about. Returns
 * the unset function, which clears the slot only while this handler still holds
 * it, so a later registration is never cleared by an earlier one's cleanup.
 */
export function setNotificationClickHandler(next: Handler | null): () => void {
  handler = next
  return () => {
    if (handler === next) handler = null
  }
}

/** Ask the dashboard to open what a clicked banner is about. A request with
 *  neither a slot nor a url asks for nothing and is dropped. */
export function emitNotificationClick(target: NotificationClickTarget): void {
  const slot = typeof target.slot === 'string' && target.slot ? target.slot : undefined
  const url = typeof target.url === 'string' && target.url ? target.url : undefined
  if (!slot && !url) return
  try {
    handler?.({ slot, url })
  } catch {
    /* a failing handler must not break the click */
  }
}

/**
 * The dashboard path a banner click opens, or null when it asks for none. A
 * note's own deep link goes first, as the service worker does for a cold open.
 * A note with a session and no link opens that session through its chat
 * address (`/chat?sid=<slot>`). "/" is the stamp of a note with no link, so a
 * click on it leaves the page where it is. `safeLink` is the
 * dashboard-internal path check. The path opens through the shell's in-app
 * link opener, which selects the session, leaves Split View, brings the local
 * Crew forward over a Remote Crew and asks the page on screen first.
 */
export function bannerClickPath(
  { slot, url }: NotificationClickTarget,
  safeLink: (url: string | undefined) => string | null,
  slotPage: (slot: string) => string | null = () => null,
): string | null {
  const link = safeLink(url)
  if (link && link !== '/') return link
  if (!slot) return null
  // A session the chat page does not render (a Bot's DM thread) opens on its own
  // page, where its sidebar row opens it (`opensElsewhereOf`).
  return slotPage(slot) ?? `/chat?sid=${encodeURIComponent(slot)}`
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

/** Forward the service worker's banner-click messages to the handler above.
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
