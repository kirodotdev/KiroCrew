/**
 * Smart notification: the setting `dashboard.smart_notification` (Settings >
 * Notifications, default off). While it is on the bell lists only what waits on
 * the person, across all chats, and each item is answered where it is listed; a
 * note that needs nothing from the person is not shown anywhere and announces
 * nothing (`noteShown`), and shows again once it is off. The gateway reads the
 * same key at each delivery and stamps each note `inbox: "waiting" | "held"`.
 *
 * The value comes from the config the dashboard already loads (the shared
 * `['kirocrewConfig']` query), so the refresh frame the gateway pushes when the
 * key changes (from another tab, the CLI or a hand edit) redraws the bell. The
 * last value read is kept in `localStorage` so the first paint after a reload
 * draws the bell the setting asks for, before the config read lands, and so the
 * selectors and websocket handlers that run outside React read it synchronously.
 * Once this window has read its own config that value is kept in memory and wins:
 * storage is shared by every gateway on the origin, and may refuse the write.
 */
import { useEffect, useSyncExternalStore } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import { safeGetItem, safeSetItem } from './safeStorage'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** The config key, as the Settings toggle and `api.patchConfig` name it. */
export const SMART_NOTIFICATION_KEY = 'dashboard.smart_notification'

/** Where the last value read is kept for the first paint and synchronous readers. */
export const SMART_NOTIFICATION_CACHE_KEY = 'mc-smart-notification'

/** Fired in this window when the kept value changes. */
export const SMART_NOTIFICATION_EVENT = 'mc-smart-notification-changed' as const

/** The last value this window read from its own gateway's config, null before the first read. */
let own: boolean | null = null

/** Test seam: no value held in memory, as at load. */
export function __resetSmartNotificationForTests(): void {
  own = null
}
registerModuleStateReset(__resetSmartNotificationForTests)

/** Whether Smart notification is on, synchronously: the last value read from config. */
export function smartNotificationOn(): boolean {
  return own ?? safeGetItem(SMART_NOTIFICATION_CACHE_KEY) === '1'
}

/** Whether a config body turns it on: only an exact `true` does. */
export function smartNotificationIn(body: unknown): boolean {
  const dashboard = (body as { dashboard?: { smart_notification?: unknown } } | null | undefined)?.dashboard
  return dashboard?.smart_notification === true
}

/** Keep *on* as the value read, telling this window's readers when it changed. */
export function keepSmartNotification(on: boolean): void {
  if (own === on) return
  const changed = smartNotificationOn() !== on
  own = on
  // Storage is only the copy for the next reload.
  if ((safeGetItem(SMART_NOTIFICATION_CACHE_KEY) === '1') !== on) safeSetItem(SMART_NOTIFICATION_CACHE_KEY, on ? '1' : '0')
  if (changed) window.dispatchEvent(new CustomEvent(SMART_NOTIFICATION_EVENT))
}

function subscribe(onChange: () => void): () => void {
  const onStorage = (e: StorageEvent) => { if (e.key === null || e.key === SMART_NOTIFICATION_CACHE_KEY) onChange() }
  window.addEventListener(SMART_NOTIFICATION_EVENT, onChange)
  window.addEventListener('storage', onStorage)
  return () => {
    window.removeEventListener(SMART_NOTIFICATION_EVENT, onChange)
    window.removeEventListener('storage', onStorage)
  }
}

/** The config body's `dashboard` section, or null when the body carries none (a
 *  body that is not the gateway config, such as a failed or partial read). */
function dashboardOf(body: unknown): object | null {
  const dashboard = (body as { dashboard?: unknown } | null | undefined)?.dashboard
  return dashboard !== null && typeof dashboard === 'object' ? dashboard : null
}

/** The kept value alone, for a reader under a host that already follows the
 *  config (the bell's `useSmartNotification`, mounted with the shell): it needs
 *  no query client, so a surface rendered outside one still reads it. */
export function useSmartNotificationKept(): boolean {
  return useSyncExternalStore(subscribe, smartNotificationOn, () => false)
}

/** Whether Smart notification is on, following the shared config query. A config
 *  not read yet, a failed read, or a body with no `dashboard` section keeps the
 *  last value read. */
export function useSmartNotification(): boolean {
  const { data } = useQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const read = dashboardOf(data) !== null
  useEffect(() => { if (read) keepSmartNotification(smartNotificationIn(data)) }, [read, data])
  const kept = useSyncExternalStore(subscribe, smartNotificationOn, () => false)
  // The read value wins as soon as it is here, so this render already follows it.
  return read ? smartNotificationIn(data) : kept
}

/** The config key of its second switch: whether the bell also lists what waits on the
 *  person on their connected crews. On unless turned off, and without effect while Smart
 *  notification itself is off. */
export const SMART_NOTIFICATION_REMOTE_KEY = 'dashboard.smart_notification_remote_crews'

/** Whether the bell gathers the connected crews' waits too: false until the config is read,
 *  so a person who turned it off is never sent a read of a crew. */
export function useSmartNotificationRemoteCrews(): boolean {
  const { data } = useQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const dashboard = dashboardOf(data) as { smart_notification_remote_crews?: unknown } | null
  return smartNotificationIn(data) && dashboard?.smart_notification_remote_crews !== false
}
