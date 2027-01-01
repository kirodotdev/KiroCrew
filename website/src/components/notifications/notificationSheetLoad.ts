/**
 * Loads the notification sheet's feed and detail card, which the dashboard's
 * first load leaves out. The sheet warms both at idle once it mounts, so its
 * first opening slides in with the feed already drawn; opening the sheet is
 * the demanded load, and a failed warm-up does not reload the page (main.tsx
 * asks `isSpeculativeNotificationSheetChunkError`).
 */
import { speculativeChunkLoad } from '../../lib/speculativeChunkLoad'

const feed = speculativeChunkLoad(() => import('./NotificationFeed'), {
  chunk: /\/assets\/NotificationFeed-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('notification feed chunk failed to load'),
})

const detail = speculativeChunkLoad(() => import('./NotificationDetailPanel'), {
  chunk: /\/assets\/NotificationDetailPanel-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('notification detail chunk failed to load'),
})

const inbox = speculativeChunkLoad(() => import('./NotificationInbox'), {
  chunk: /\/assets\/NotificationInbox-[^/\s]*\.(?:js|css)\b/,
  loadError: () => new Error('notification inbox chunk failed to load'),
})

export const loadNotificationFeed = (opts?: { demanded?: boolean }) => feed.load(opts)

/** The bell's inbox, drawn in the feed's place while Smart notification is on. */
export const loadNotificationInbox = (opts?: { demanded?: boolean }) => inbox.load(opts)

export const loadNotificationDetail = (opts?: { demanded?: boolean }) => detail.load(opts)

export function isSpeculativeNotificationSheetChunkError(error: unknown): boolean {
  return feed.isSpeculativeChunkError(error) || detail.isSpeculativeChunkError(error) || inbox.isSpeculativeChunkError(error)
}
