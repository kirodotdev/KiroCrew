import { useMemo } from 'react'
import { useAppSelector } from '../../store'
import { isLocalApprovalRow, shownNotes } from '../../store/notificationsSlice'
import type { Notification } from '../../types'
import { noteCountsUnread } from './notificationInboxCount'
import { useSmartNotificationKept } from '../../utils/smartNotification'

/** The notes the dashboard lists (`noteShown`), for every component that lists,
 *  counts, searches, clears or marks them. With Smart notification off it is the
 *  slice's own `items`, so nothing changes; with it on, only what waits on the person. */
export function useShownNotes(): readonly Notification[] {
  const items = useAppSelector(s => s.notifications.items)
  const smart = useSmartNotificationKept()
  return useMemo(() => shownNotes(items, smart), [items, smart])
}

/** How many of the listed notes count as unread: every unread note with Smart
 *  notification off, as before; with it on, the bell's rule (`noteCountsUnread`),
 *  so a silenced waiting note is listed and counted nowhere, and an approval row this tab
 *  raised counts until it is read. */
export function shownUnreadCount(items: readonly Notification[], smart: boolean): number {
  return smart ? items.filter(n => isLocalApprovalRow(n) ? !n.acked : noteCountsUnread(n, true)).length : items.filter(n => !n.acked).length
}

export function useShownUnreadCount(items: readonly Notification[]): number {
  const smart = useSmartNotificationKept()
  return useMemo(() => shownUnreadCount(items, smart), [items, smart])
}
