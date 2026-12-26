/**
 * The notification center: list, delete, clear, ack/unack/ack-all, the
 * per-channel notification settings and the gateway's Do Not Disturb.
 */

import type { ClientTransport } from './transport'
import type { InboxItemContext, InboxServerBrief } from '../../types/questionBrief'

/** One item of `GET /api/notifications/inbox`, the fields the web inbox reads:
 *  the dashboard keeps its own live list and takes only the brief from here. */
export interface NotificationInboxServerItem {
  id: string
  kind?: string
  slot?: string
  brief?: InboxServerBrief
  context?: InboxItemContext
  /** The existing routes that answer the item for this caller, or null when it
   *  may not answer it here (a collaborator cannot mark the owner's note done). */
  answer?: unknown[] | null
}

/** `GET /api/notifications/inbox`: every item waiting on the person (Smart notification). */
export interface NotificationInboxRead {
  enabled: boolean
  items: NotificationInboxServerItem[]
}

export function createNotificationsEndpoints({ post, put, del, j, jfetch: fetch }: ClientTransport) {
  const inbox = {
    // Notifications
    notifications: () => fetch('/api/notifications').then(j),
    deleteNotification: (ts: string) => del('/api/notifications', { ts }).then(j),
    // `listed`: the stored notes shown at the press (Smart notification on); the gateway
    // acts on those only and names them back. With none, the whole feed, as before.
    clearNotifications: (listed?: readonly string[]) => (listed ? post('/api/notifications/clear', { listed }) : post('/api/notifications/clear')).then(j),
    ackNotification: (ts: string) => post('/api/notifications/ack', { ts }).then(j),
    unackNotification: (ts: string) => post('/api/notifications/unack', { ts }).then(j),
    ackAllNotifications: (listed?: readonly string[]) => (listed ? post('/api/notifications/ack-all', { listed }) : post('/api/notifications/ack-all')).then(j),
    notificationChannels: () => fetch('/api/notifications/channels').then(j),
    // Smart notification: the waiting items as the gateway builds them, read by
    // the web inbox for each item's brief and chat context.
    notificationInbox: () => fetch('/api/notifications/inbox').then(j) as Promise<NotificationInboxRead>,
    updateNotificationChannelSettings: (channel: string, settings: { muted?: boolean; priority?: string | null; deliver_to?: string[]; deliver_min_priority?: string }) =>
      put('/api/notifications/channels/settings', { channel, ...settings }).then(j),
    // The gateway's Do Not Disturb: `until` is a timed end in epoch seconds (null
    // when off or manual); `manual` is on until someone turns it off.
    notificationDnd: () => fetch('/api/notifications/dnd').then(j) as Promise<{ until: number | null; manual: boolean }>,
    setNotificationDnd: (body: { until: number | null } | { manual: true }) =>
      put('/api/notifications/dnd', body).then(j) as Promise<{ until: number | null; manual: boolean }>,
    // Web Push (browser subscription lifecycle)
    vapidPublicKey: () => fetch('/api/notifications/push/vapid-public-key').then(j) as Promise<{ publicKey: string }>,
    subscribePush: (subscription: PushSubscriptionJSON) =>
      post('/api/notifications/push/subscribe', subscription as unknown as object).then(j),
    unsubscribePush: (endpoint: string) =>
      post('/api/notifications/push/unsubscribe', { endpoint }).then(j),
  }

  return { inbox }
}
